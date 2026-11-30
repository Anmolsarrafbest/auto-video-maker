"""Refresh an owner-only snapshot of recent publishing metrics."""

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials
import requests

from local_secrets import secret
from youtube import API, read_json, read_token, save_json

ROOT = Path(__file__).resolve().parent
SNAPSHOT = ROOT / "state" / "analytics_history.json"
ANALYTICS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
IG_METRICS = ("views", "reach", "likes", "comments", "shares", "saved")


class InsightsAccessDenied(Exception):
    """The current Meta authorization cannot read Reel insights."""


def timestamp(value):
    try:
        date = datetime.fromisoformat(value)
        # Old rows are dated in India. Use the end of that day conservatively.
        if date.tzinfo is None:
            if len(value) == 10:
                date += timedelta(days=1)
            date = date.replace(tzinfo=ZoneInfo("Asia/Kolkata"))
        return date.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def count(value):
    try:
        return max(0, int(value)) if value is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def warn(message):
    print(f"Analytics: {message}", file=sys.stderr)


def fetch_youtube_stats(session, ids):
    result = {}
    for offset in range(0, len(ids), 50):
        response = session.get(f"{API}/videos", params={
            "part": "statistics,snippet", "id": ",".join(ids[offset:offset + 50]),
            "fields": "items(id,snippet(publishedAt,channelId),statistics(viewCount,likeCount,commentCount))",
        }, timeout=15)
        if not response.ok:
            warn(f"YouTube statistics returned HTTP {response.status_code}.")
            continue
        for item in response.json().get("items", []):
            stats = item.get("statistics", {})
            info = item.get("snippet", {})
            result[item["id"]] = {"yt_views": count(stats.get("viewCount")), "yt_likes": count(stats.get("likeCount")),
                                  "yt_comments": count(stats.get("commentCount")), "yt_published_at": info.get("publishedAt"),
                                  "yt_channel_id": info.get("channelId")}
    return result


def fetch_youtube_retention(session, ids, start, end):
    if not ids:
        return {}
    response = session.get("https://youtubeanalytics.googleapis.com/v2/reports", params={
        "ids": "channel==MINE", "startDate": start.date().isoformat(), "endDate": end.date().isoformat(),
        "metrics": "engagedViews,averageViewPercentage,shares", "dimensions": "video",
        "filters": "video==" + ",".join(ids), "sort": "-engagedViews", "maxResults": len(ids),
    }, timeout=15)
    if not response.ok:
        warn(f"YouTube retention unavailable (HTTP {response.status_code}).")
        return {}
    data = response.json()
    headers = [column["name"] for column in data.get("columnHeaders", [])]
    result = {}
    for row in data.get("rows", []):
        values = dict(zip(headers, row))
        if values.get("video") in ids:
            result[values["video"]] = {f"yt_{key}": values.get(key)
                                       for key in ("engagedViews", "averageViewPercentage", "shares")}
    return result


def instagram_key(url):
    parts = urlsplit(url or "")
    match = re.fullmatch(r"/(?:reel|p)/([A-Za-z0-9_-]+)/?", parts.path)
    return match[1] if parts.hostname in {"instagram.com", "www.instagram.com"} and match else ""


def list_instagram_media(session, graph, account, wanted):
    found = {}
    params = {"fields": "id,permalink,timestamp,caption", "limit": 50}
    for _ in range(8):
        response = session.get(f"{graph}/{account}/media", params=params, timeout=12)
        if not response.ok:
            warn(f"Instagram media lookup returned HTTP {response.status_code}.")
            break
        data = response.json()
        for row in data.get("data", []):
            if (key := instagram_key(row.get("permalink"))) in wanted:
                found[key] = row
        cursor = data.get("paging", {}).get("cursors", {}).get("after")
        if not cursor or not data.get("paging", {}).get("next") or wanted <= found.keys():
            break
        params["after"] = cursor
    return found


def fetch_instagram_insights(session, graph, media_id):
    response = session.get(f"{graph}/{media_id}/insights", params={"metric": ",".join(IG_METRICS)}, timeout=12)
    if response.status_code == 400 and response.json().get("error", {}).get("code") == 100:
        response = session.get(f"{graph}/{media_id}/insights", params={"metric": "views,likes,shares"}, timeout=12)
    if not response.ok:
        error = response.json().get("error", {})
        code = error.get("code")
        if response.status_code in (401, 403) or code in (10, 190, 200):
            raise InsightsAccessDenied(f"Instagram Insights access denied (HTTP {response.status_code}, Meta code {code}). "
                                       "Check the app's access and the Page token's instagram_manage_insights permission.")
        warn(f"Instagram insights unavailable for one reel (HTTP {response.status_code}).")
        return {}
    result = {}
    for stat in response.json().get("data", []):
        name = stat.get("name")
        if name not in IG_METRICS:
            continue
        values = stat.get("values") or []
        value = stat.get("total_value", {}).get("value")
        if value is None and values:
            value = values[-1].get("value")
        if (numeric := count(value)) is not None:
            result[f"ig_{name}"] = numeric
    return result


def youtube_id(row):
    value = row.get("video_id")
    if not value:
        url = urlsplit(row.get("youtube_url") or "")
        if url.hostname == "youtu.be":
            value = url.path.strip("/")
        elif url.hostname in {"www.youtube.com", "youtube.com", "m.youtube.com"}:
            value = parse_qs(url.query).get("v", [None])[0] or url.path.removeprefix("/shorts/")
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{11}", value) else None


def hashtags(text):
    return list(dict.fromkeys(tag.casefold() for tag in re.findall(r"(?<!\w)#[\w]{2,45}\b", text or "")))


def sync_history(history, destination=SNAPSHOT, *, now=None, days=60):
    import instagram_publish as instagram
    import shorts

    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    rows = []
    library = {entry["id"]: entry.get("category", "") for entry in read_json(shorts.ROOT / "topics.json")}
    jobs = {}
    for job in shorts.completed_jobs():
        try:
            metadata = read_json(job / "metadata.json")
            upload = read_json(job / "upload.json") if (job / "upload.json").is_file() else {}
            reel = read_json(job / "instagram.json") if (job / "instagram.json").is_file() else {}
            jobs[(metadata.get("topic_id"), upload.get("video_id"), reel.get("permalink"))] = (job, metadata, reel)
        except (OSError, ValueError):
            continue
    for entry in history:
        published = timestamp(entry.get("published_at") or entry.get("date"))
        if not published or published < cutoff:
            continue
        vid, link = youtube_id(entry), entry.get("instagram_url")
        local = next((value for (topic, yt, ig), value in jobs.items()
                      if topic == entry.get("topic_id") and (vid and vid == yt or link and link == ig)), None)
        job, meta, reel = local or (None, {}, {})
        media = entry.get("ig_media_id") or reel.get("media_id")
        if not media and isinstance(link, str) and link.startswith("instagram:media:"):
            media = link.rsplit(":", 1)[-1]
        rows.append({
            "title": entry.get("title", ""), "category": entry.get("category") or meta.get("category")
            or (meta.get("discovery") or {}).get("category") or library.get(entry.get("topic_id"), ""),
            "hashtags": entry.get("instagram_hashtags") or (hashtags(instagram.caption(job)) if job and link else []),
            "youtube_hashtags": entry.get("youtube_hashtags") or [],
            "video_id": vid, "ig_media_id": str(media) if media and str(media).isdigit() else None,
            "instagram_key": instagram_key(link), "published_at": published.isoformat(),
            "ig_published_at": entry.get("ig_published_at"),
            "last_synced_at": now.isoformat(),
        })
    ids = list(dict.fromkeys(row["video_id"] for row in rows if row["video_id"]))
    if ids:
        try:
            auth = read_token(shorts.TOKEN)
            credentials = Credentials.from_authorized_user_info(auth["credentials"])
            with AuthorizedSession(credentials) as session:
                stats = fetch_youtube_stats(session, ids)
                channel_id = auth["channel"]["id"]
                for row in rows:
                    values = stats.get(row["video_id"], {})
                    if values.get("yt_channel_id") == channel_id:
                        row.update(values)
                if ANALYTICS_SCOPE in (credentials.scopes or []):
                    for offset in range(0, len(ids), 50):
                        detail = fetch_youtube_retention(session, ids[offset:offset + 50], cutoff, now)
                        for row in rows:
                            if row.get("yt_channel_id") == channel_id:
                                row.update(detail.get(row["video_id"], {}))
        except (OSError, ValueError, KeyError, GoogleAuthError, requests.RequestException):
            warn("YouTube stats unavailable for this run.")
    try:
        token = (secret("INSTAGRAM_PAGE_ACCESS_TOKEN") or
                 (read_json(instagram.CONFIG).get("token", "") if instagram.CONFIG.is_file() else "")).strip()
        if token and any(row["ig_media_id"] or row["instagram_key"] for row in rows):
            with requests.Session() as session:
                session.headers["Authorization"] = f"Bearer {token}"
                account = instagram.resolve_config(session, token)["account_id"]
                wanted = {row["instagram_key"] for row in rows if row["instagram_key"]
                          and (not row["ig_media_id"] or not row["hashtags"])}
                found = list_instagram_media(session, instagram.GRAPH, account, wanted) if wanted else {}
                for row in rows:
                    media = found.get(row["instagram_key"], {})
                    if media:
                        row["ig_media_id"] = str(media["id"])
                        row["ig_published_at"] = media.get("timestamp")
                        row["hashtags"] = row["hashtags"] or hashtags(media.get("caption"))
                for row in rows:
                    if row["ig_media_id"] and row["ig_media_id"].isdigit():
                        try:
                            row.update(fetch_instagram_insights(session, instagram.GRAPH, row["ig_media_id"]))
                        except InsightsAccessDenied as error:
                            warn(str(error))
                            break
                        except (ValueError, requests.RequestException):
                            warn("One Instagram reel could not be synced.")
    except (OSError, ValueError, KeyError, requests.RequestException):
        warn("Instagram insights unavailable for this run.")
    for row in rows:
        row.pop("instagram_key")
    save_json(destination, rows)
    return rows


def main():
    from shorts import HISTORY_FILE, load_published_history

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, choices=range(1, 61), default=60)
    args = parser.parse_args()
    rows = sync_history(load_published_history(HISTORY_FILE), days=args.days)
    youtube_count = sum(row.get("yt_views") is not None for row in rows)
    reels_count = sum(row.get("ig_views") is not None for row in rows)
    print(f"Analytics snapshot refreshed for {len(rows)} tracked posts "
          f"({youtube_count} with YouTube stats, {reels_count} with Instagram Insights).")


if __name__ == "__main__":
    main()
