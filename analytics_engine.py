"""Turn mature Instagram performance into editorial guidance."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import re

from analytics_sync import SNAPSHOT, count, timestamp
from youtube import read_json


def build_leaderboard(rows, *, now=None):
    now = now or datetime.now(timezone.utc)
    categories, tags = defaultdict(list), defaultdict(list)
    mature = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        published = timestamp(row.get("ig_published_at") or row.get("published_at"))
        views = count(row.get("ig_views"))
        if views is None or not published or now - published < timedelta(hours=48):
            continue
        media = row.get("ig_media_id")
        if media and media in seen:
            continue
        if media:
            seen.add(media)
        score = views + 10 * (count(row.get("ig_likes")) or 0) + 25 * (count(row.get("ig_shares")) or 0)
        mature.append((score, str(row.get("title") or "").strip()))
        category = str(row.get("category") or "").strip()
        if category:
            categories[category.casefold()].append((category, score))
        for tag in {tag.casefold() for tag in row.get("hashtags") or ()
                    if isinstance(tag, str) and re.fullmatch(r"#[\w]{2,45}", tag)}:
            tags[tag].append((tag, score))

    def rank(groups):
        entries = [{"name": samples[0][0], "average_score": sum(score for _, score in samples) / len(samples),
                    "sample_count": len(samples)} for samples in groups.values()]
        return sorted(entries, key=lambda item: (-item["average_score"], -item["sample_count"], item["name"].casefold()))

    category_ranks, hashtag_ranks = rank(categories), rank(tags)
    return {
        "mature_count": len(mature), "category_leaderboard": category_ranks, "hashtag_leaderboard": hashtag_ranks,
        "winning_categories": category_ranks[:3], "winning_hashtags": hashtag_ranks[:5],
        "underperforming_categories": list(reversed(category_ranks[-2:])),
        "top_titles": [title for _, title in sorted(mature, key=lambda row: (-row[0], row[1])) if title][:3],
    }


def get_generation_guidance(slot_index, *, path=SNAPSHOT, now=None):
    now = now or datetime.now(timezone.utc)
    try:
        rows = read_json(path)
    except (OSError, ValueError):
        rows = []
    # A stale snapshot must not keep steering drafts after an analytics sync stops.
    recent = [row for row in rows if isinstance(row, dict) and
              (synced := timestamp(row.get("last_synced_at"))) and timedelta(0) <= now - synced <= timedelta(days=3)
              ] if isinstance(rows, list) else []
    board = build_leaderboard(recent, now=now)
    winners = [entry["name"] for entry in board["winning_categories"]]
    seed = f"{now.date()}:{slot_index}".encode()
    bucket = int.from_bytes(hashlib.sha256(seed).digest()[:4], "big") % 10
    exploit = board["mature_count"] >= 5 and bool(board["winning_categories"]) and bucket < 7
    return {
        "mode": "EXPLOIT" if exploit else "EXPLORE",
        "winning_categories": winners,
        "winning_hashtags": [entry["name"] for entry in board["winning_hashtags"]],
        "underperforming_categories": [entry["name"] for entry in board["underperforming_categories"]
                                       if entry["name"] not in winners],
        "top_example_titles": board["top_titles"],
    }
