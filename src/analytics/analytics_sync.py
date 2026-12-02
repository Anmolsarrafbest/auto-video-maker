"""Collect publishing metrics and save successful observations privately."""

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import sys
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.core.paths import DATA_DIR, ROOT, ensure_repo_paths

ensure_repo_paths()

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials
import requests

from src.core.local_secrets import flag, secret
from src.core.rate_limiter import reserve_slot
from src.analytics import analytics_store as store
from src.publishing.youtube import ANALYTICS_SCOPE, API, read_json, read_token

REPORTS = "https://youtubeanalytics.googleapis.com/v2/reports"
YOUTUBE_ZONE = ZoneInfo("America/Los_Angeles")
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


def video_runtime(value):
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value or "")
    if not match:
        return None
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds or None


def fetch_youtube_stats(session, ids):
    result = {}
    for offset in range(0, len(ids), 50):
        response = session.get(f"{API}/videos", params={
            "part": "statistics,snippet,contentDetails,status", "id": ",".join(ids[offset:offset + 50]),
            "fields": "items(id,snippet(publishedAt,channelId),statistics(viewCount,likeCount,commentCount),"
                      "contentDetails(duration),status(privacyStatus))",
        }, timeout=15)
        if not response.ok:
            warn(f"YouTube statistics returned HTTP {response.status_code}.")
            continue
        for item in response.json().get("items", []):
            stats = item.get("statistics", {})
            info = item.get("snippet", {})
            result[item["id"]] = {"yt_views": count(stats.get("viewCount")), "yt_likes": count(stats.get("likeCount")),
                                  "yt_comments": count(stats.get("commentCount")), "yt_published_at": info.get("publishedAt"),
                                  "yt_channel_id": info.get("channelId"),
                                  "yt_runtime": video_runtime(item.get("contentDetails", {}).get("duration")),
                                  "yt_privacy": item.get("status", {}).get("privacyStatus")}
    return result


def fetch_youtube_retention(session, ids, start, end):
    if not ids:
        return {}
    response = session.get(REPORTS, params={
        "ids": "channel==MINE", "startDate": start.date().isoformat(), "endDate": end.date().isoformat(),
        "metrics": "views,engagedViews,averageViewPercentage,shares", "dimensions": "video",
        "filters": "video==" + ",".join(ids), "sort": "-views", "maxResults": len(ids),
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
            result[values["video"]] = {"yt_report_views" if key == "views" else f"yt_{key}": values[key]
                                       for key in ("views", "engagedViews", "averageViewPercentage", "shares")
                                       if values.get(key) is not None}
    return result


def fetch_youtube_retention_curve(session, video_id, start, end):
    response = session.get(REPORTS, params={
        "ids": "channel==MINE", "startDate": start.date().isoformat(), "endDate": end.date().isoformat(),
        "metrics": "audienceWatchRatio", "dimensions": "elapsedVideoTimeRatio",
        "filters": f"video=={video_id}",
    }, timeout=15)
    if not response.ok:
        return []
    data = response.json()
    headers = [column["name"] for column in data.get("columnHeaders", [])]
    points = [dict(zip(headers, row)) for row in data.get("rows", [])]
    return sorted([[point["elapsedVideoTimeRatio"], point["audienceWatchRatio"]] for point in points
                   if isinstance(point.get("elapsedVideoTimeRatio"), (int, float))
                   and isinstance(point.get("audienceWatchRatio"), (int, float))])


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


def fetch_viewer_comments(session, rows, platform, *, graph=None):
    """Sample one bounded page per recent owned video, using the active authorized session."""
    identifier = "video_id" if platform == "youtube" else "ig_media_id"
    selected = {}
    for row in sorted(rows, key=lambda item: item["published_at"], reverse=True):
        if row.get(identifier):
            selected.setdefault(row[identifier], row)
    for remote_id, row in list(selected.items())[:5]:
        try:
            reserve_slot(platform + "_comments")
            if platform == "youtube":
                response = session.get(f"{API}/commentThreads", params={
                    "part": "snippet", "videoId": remote_id, "maxResults": 8, "order": "relevance",
                    "textFormat": "plainText", "fields": "items(snippet(topLevelComment(id,snippet(textDisplay))))",
                }, timeout=8)
            else:
                response = session.get(f"{graph}/{remote_id}/comments",
                                       params={"fields": "id,text,like_count", "limit": 12}, timeout=8)
            if response.status_code == 429:
                warn(f"{platform} comments rate limited; skipping remaining comments.")
                break
            if response.status_code != 200:
                warn(f"{platform} comments unavailable for one video (HTTP {response.status_code}).")
                continue
            data = response.json()
            if platform == "youtube":
                comments = [(thread.get("id"), (thread.get("snippet") or {}).get("textDisplay"))
                            for item in data.get("items", [])
                            if (thread := (item.get("snippet") or {}).get("topLevelComment"))]
            else:
                page = sorted(data.get("data", []), key=lambda comment: count(comment.get("like_count")) or 0,
                              reverse=True)
                comments = [(comment.get("id"), comment.get("text")) for comment in page]
            row.setdefault("viewer_comments", {})[platform] = [
                (key, body[:1000]) for key, body in comments[:5]
                if isinstance(key, str) and isinstance(body, str) and body.strip()
            ]
        except (ValueError, requests.RequestException):
            warn(f"{platform} comment sampling paused. Other analytics are unaffected.")
            break


def sync_history(history, destination=None, *, now=None, days=60, include_comments=False):
    from src.publishing import instagram_publish as instagram
    from src.pipeline import shorts

    now = now or datetime.now(timezone.utc)
    destination = Path(destination) if destination is not None else store.store_path()
    cutoff = now - timedelta(days=days)
    rows = []
    library = {entry["id"]: entry.get("category", "") for entry in read_json(DATA_DIR / "topics.json")}
    jobs = {}
    for job in shorts.completed_jobs():
        try:
            metadata = read_json(job / "metadata.json")
            upload = read_json(job / "upload.json") if (job / "upload.json").is_file() else {}
            reel = read_json(job / "instagram.json") if (job / "instagram.json").is_file() else {}
            for platform, remote_key in (("youtube", upload.get("video_id")), ("instagram", reel.get("permalink")),
                                         ("instagram", reel.get("media_id"))):
                if remote_key:
                    jobs[platform, remote_key] = (job, metadata, reel)
        except (OSError, ValueError):
            continue
    for entry in history:
        published = timestamp(entry.get("published_at") or entry.get("date"))
        if not published or published < cutoff:
            continue
        vid, link = youtube_id(entry), entry.get("instagram_url")
        local = (jobs.get(("youtube", vid)) or jobs.get(("instagram", link))
                 or jobs.get(("instagram", entry.get("ig_media_id"))))
        job, meta, reel = local or (None, {}, {})
        media = entry.get("ig_media_id") or reel.get("media_id")
        if not media and isinstance(link, str) and link.startswith("instagram:media:"):
            media = link.rsplit(":", 1)[-1]
        rows.append({
            "performance_id": entry.get("performance_id") or store.video_key(
                entry.get("topic_id"), vid or media or entry.get("title"), entry.get("date") or entry.get("published_at")),
            "metadata": meta,
            "title": entry.get("title", ""), "category": entry.get("category") or meta.get("category")
            or (meta.get("discovery") or {}).get("category") or library.get(entry.get("topic_id"), ""),
            "hashtags": entry.get("instagram_hashtags") or (hashtags(instagram.caption(job)) if job and link else []),
            "youtube_hashtags": entry.get("youtube_hashtags") or [],
            "video_id": vid, "ig_media_id": str(media) if media and str(media).isdigit() else None,
            "instagram_key": instagram_key(link), "published_at": published.isoformat(),
            "ig_published_at": entry.get("ig_published_at"),
            "yt_published_at": entry.get("yt_published_at"),
            "last_synced_at": now.isoformat(),
        })
    ids = list(dict.fromkeys(row["video_id"] for row in rows if row["video_id"]))
    youtube_status = "no tracked videos"
    instagram_status = "no tracked reels"
    checkpoint_rows = []
    if ids:
        youtube_status = "credentials or API unavailable"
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
                    youtube_status = "no analytics rows"
                    for offset in range(0, len(ids), 50):
                        detail = fetch_youtube_retention(session, ids[offset:offset + 50],
                                                         cutoff.astimezone(YOUTUBE_ZONE), now.astimezone(YOUTUBE_ZONE))
                        for row in rows:
                            if row.get("yt_channel_id") == channel_id:
                                row.update(detail.get(row["video_id"], {}))
                    if any(row.get("yt_averageViewPercentage") is not None for row in rows):
                        youtube_status = "analytics available"
                    checkpoint_rows = fetch_checkpoints(session, rows, now, destination)
                else:
                    youtube_status = "missing yt-analytics.readonly"
                    warn("YouTube Analytics scope missing. Basic stats are still available.")
                if include_comments:
                    fetch_viewer_comments(session, [row for row in rows if row.get("yt_channel_id") == channel_id
                                                    and row.get("yt_privacy") == "public"], "youtube")
        except (OSError, ValueError, KeyError, GoogleAuthError, requests.RequestException):
            warn("YouTube stats unavailable for this run.")
    try:
        token = (secret("INSTAGRAM_PAGE_ACCESS_TOKEN") or
                 (read_json(instagram.CONFIG).get("token", "") if instagram.CONFIG.is_file() else "")).strip()
        if token and any(row["ig_media_id"] or row["instagram_key"] for row in rows):
            instagram_status = "no insights returned"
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
                deadline = monotonic() + 75
                for row in rows:
                    if monotonic() >= deadline:
                        instagram_status = "sync deadline reached"
                        break
                    if row["ig_media_id"] and row["ig_media_id"].isdigit():
                        try:
                            row.update(fetch_instagram_insights(session, instagram.GRAPH, row["ig_media_id"]))
                        except InsightsAccessDenied as error:
                            warn(str(error))
                            instagram_status = "access denied"
                            break
                        except (ValueError, requests.RequestException):
                            warn("One Instagram reel could not be synced.")
                if include_comments:
                    fetch_viewer_comments(session, rows, "instagram", graph=instagram.GRAPH)
    except (OSError, ValueError, KeyError, requests.RequestException):
        warn("Instagram insights unavailable for this run.")
        instagram_status = "API unavailable"
    if any(row.get("ig_views") is not None for row in rows) and instagram_status == "no insights returned":
        instagram_status = "insights available"
    persist_observations(destination, rows, checkpoint_rows, now, youtube_status, instagram_status)
    curves = {row["video_id"] for row, _, metrics in checkpoint_rows if metrics.get("yt_curve")}
    for row in rows:
        row.pop("instagram_key")
        row.pop("metadata")
        row.pop("viewer_comments", None)
        row["yt_curve_collected"] = row["video_id"] in curves
    return rows


def fetch_checkpoints(session, rows, now, path):
    """Fetch closed YouTube calendar windows after two days of reporting lag."""
    from collections import defaultdict

    windows = defaultdict(dict)
    end_limit = now.astimezone(YOUTUBE_ZONE).date() - timedelta(days=2)
    existing = {}
    if path.is_file():
        with store.open_store(path) as db:
            existing = {(row["platform_id"], row["checkpoint"]): "yt_curve" in row["metrics_json"]
                        for row in db.execute("""
                SELECT p.platform_id, o.checkpoint, o.metrics_json
                FROM observations o JOIN platform_receipts p USING(video_id, platform)
                WHERE o.platform='youtube' AND o.checkpoint IN (2, 7)
                ORDER BY o.observed_at
            """)}
    for row in rows:
        published = timestamp(row.get("yt_published_at"))
        if (not row.get("yt_channel_id") or not published
                or row.get("yt_privacy") in ("private", "unlisted")):
            continue
        start = published.astimezone(YOUTUBE_ZONE).date()
        for day in (2, 7):
            end = start + timedelta(days=day - 1)
            if end <= end_limit and not existing.get((row["video_id"], day)):
                windows[start, end, day][row["video_id"]] = row
    result = []
    deadline = monotonic() + 75
    for (start, end, day), videos in sorted(windows.items(), reverse=True)[:12]:
        if monotonic() >= deadline:
            break
        start = datetime.combine(start, datetime.min.time(), YOUTUBE_ZONE)
        end = datetime.combine(end, datetime.min.time(), YOUTUBE_ZONE)
        try:
            detail = {}
            ids = list(videos)
            for offset in range(0, len(ids), 50):
                detail.update(fetch_youtube_retention(session, ids[offset:offset+50], start, end))
        except (ValueError, requests.RequestException):
            warn("A YouTube checkpoint report was unavailable.")
            continue
        for video_id, metrics in detail.items():
            result.append((videos[video_id], day, metrics))
    # Bound per-video HTTP calls on a fresh runner and prioritize Day 7.
    for row, day, metrics in sorted(result, key=lambda item: item[1], reverse=True)[:8]:
        if monotonic() >= deadline:
            break
        try:
            curve = fetch_youtube_retention_curve(session, row["video_id"],
                                                 timestamp(row["yt_published_at"]).astimezone(YOUTUBE_ZONE),
                                                 timestamp(row["yt_published_at"]).astimezone(YOUTUBE_ZONE)
                                                 + timedelta(days=day - 1))
        except (ValueError, requests.RequestException):
            continue
        if curve:
            metrics["yt_curve"] = curve
    return result


def persist_observations(path, rows, checkpoint_rows, now, youtube_status, instagram_status):
    observed = now.isoformat()
    with store.open_store(path) as db:
        store.purge_expired_youtube(db, now)
        db.execute("DELETE FROM platform_comments WHERE observed_at<=?", ((now - timedelta(days=30)).isoformat(),))
        keys = {}
        for row in rows:
            key = row["performance_id"]
            store.upsert_video(db, key, {**row["metadata"], "title": row["title"], "category": row["category"],
                                         "duration_seconds": row["metadata"].get("duration_seconds") or row.get("yt_runtime")},
                               row["published_at"])
            for platform, prefix, id_field in (("youtube", "yt_", "video_id"),
                                                ("instagram", "ig_", "ig_media_id")):
                if not row[id_field] or (platform == "youtube" and row.get("yt_privacy") in ("private", "unlisted")):
                    continue
                published = row.get(prefix + "published_at") or row["published_at"]
                key_for_platform = store.save_receipt(db, key, platform, "published", platform_id=row[id_field],
                                                      published_at=published)
                keys[key, platform] = key_for_platform
                if platform in row.get("viewer_comments", {}):
                    db.execute("DELETE FROM platform_comments WHERE video_id=? AND platform=?", (key_for_platform, platform))
                    db.executemany("INSERT OR REPLACE INTO platform_comments VALUES (?, ?, ?, ?, ?)", [
                        (platform, comment_id, key_for_platform, body, observed)
                        for comment_id, body in row["viewer_comments"][platform]
                    ])
                metrics = {name: value for name, value in row.items()
                           if name.startswith(prefix) and name not in
                           ("ig_media_id", "ig_published_at", "yt_published_at", "yt_channel_id",
                            "yt_runtime", "yt_privacy")}
                age = now - timestamp(published) if timestamp(published) else timedelta(0)
                checkpoint = next((day for day in (2, 7) if timedelta(days=day) <= age < timedelta(days=day+1)),
                                  None) if platform == "instagram" else None
                store.save_observation(db, key_for_platform, platform, observed, checkpoint, metrics)
        for row, day, metrics in checkpoint_rows:
            store.save_observation(db, keys[row["performance_id"], "youtube"], "youtube",
                                   observed, day, metrics)
        for platform, detail in (("youtube", youtube_status), ("instagram", instagram_status)):
            status = "ok" if detail in ("analytics available", "insights available") else "unavailable"
            store.record_sync_attempt(db, platform, observed, status, detail)


def main():
    from src.pipeline.shorts import HISTORY_FILE, load_published_history

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, choices=range(1, 61), default=60)
    parser.add_argument("--comments", action="store_true", help="Collect a private sample of viewer comments")
    args = parser.parse_args()
    comments = args.comments or flag("THREEJS_SYNC_COMMENTS")
    rows = sync_history(load_published_history(HISTORY_FILE), days=args.days, include_comments=comments)
    if comments:
        from src.analytics.threejs_backlog import write_report

        write_report()
    youtube_count = sum(row.get("yt_views") is not None for row in rows)
    reels_count = sum(row.get("ig_views") is not None for row in rows)
    retention_count = sum(row.get("yt_averageViewPercentage") is not None for row in rows)
    curve_count = sum(row["yt_curve_collected"] for row in rows)
    print(f"YouTube basic stats: {youtube_count}, retention stats: {retention_count}, new curves: {curve_count}; "
          f"Instagram Insights: {reels_count}.")


if __name__ == "__main__":
    main()
