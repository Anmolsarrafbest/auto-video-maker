"""Build separate editorial guidance from comparable platform observations."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
from statistics import median

from src.analytics.analytics_store import guidance_rows, normalize_category, store_path

MIN_SAMPLES = 3


def retention_note(rows):
    recurring = defaultdict(set)
    for row in rows:
        points = row.get("yt_curve") or []
        if len(points) < 2:
            continue
        timeline = json.loads(row.get("visual_timeline_json") or "[]")
        for beat in timeline:
            if not 0.2 <= beat["start_time"] / row["runtime_sec"] <= 0.8:
                continue
            before = min(points, key=lambda p: abs(p[0] - beat["start_time"] / row["runtime_sec"]))
            after = min(points, key=lambda p: abs(p[0] - beat["end_time"] / row["runtime_sec"]))
            kind = beat.get("rendered_as")
            if kind and before[1] - after[1] >= 0.12:
                recurring[kind].add(row["video_id"])
    return [f"Test a clearer visual demonstration during mid-video {kind.replace('_', ' ')} segments (n={len(ids)})."
            for kind, ids in sorted(recurring.items()) if len(ids) >= MIN_SAMPLES]


def build_leaderboard(rows, *, platform="youtube"):
    groups = defaultdict(list)
    seen = set()
    for row in rows:
        if row.get("platform") != platform:
            continue
        category = row.get("normalized_category") or normalize_category(row.get("raw_category"))
        runtime = row.get("runtime_sec")
        checkpoint = row.get("checkpoint")
        if not category or not runtime or checkpoint not in (2, 7):
            continue
        if platform == "youtube":
            if not row.get("yt_engagedViews") or row.get("yt_averageViewPercentage") is None:
                continue
        elif row.get("ig_views") is None:
            continue
        key = (row["video_id"], checkpoint)
        if key in seen:
            continue
        seen.add(key)
        groups[checkpoint, int(runtime // 15), category].append(row)

    cohorts = defaultdict(list)
    editorial = []
    for (day, length, category), samples in groups.items():
        if len(samples) < MIN_SAMPLES:
            continue
        if platform == "youtube":
            quality = median(row["yt_averageViewPercentage"] for row in samples)
            volume = median(row["yt_engagedViews"] for row in samples)
            editorial.extend(retention_note(samples))
        else:
            quality = median(row["ig_views"] for row in samples)
            volume = median(row.get("ig_shares") or 0 for row in samples)
        cohorts[day, length].append((quality, volume, category, len(samples)))

    winners = []
    qualified = []
    selected = set()
    for day, length in sorted(cohorts, reverse=True):
        candidates = sorted(cohorts[day, length], reverse=True)
        # A single eligible category has no like-for-like comparison.
        for _, _, category, n in candidates:
            qualified.append(f"{category.replace('_', ' ')} (n={n}, Day {day}, {length * 15}–{(length + 1) * 15}s)")
        if len(candidates) < 2:
            continue
        quality, volume, category, n = candidates[0]
        if (quality, volume) == candidates[1][:2] or category in selected:
            continue
        selected.add(category)
        winners.append(f"{category.replace('_', ' ')} (n={n}, Day {day}, {length * 15}–{(length + 1) * 15}s)")
    return {"winning_categories": winners[:3], "qualified_categories": qualified,
            "editing_briefs": list(dict.fromkeys(editorial))[:3]}


def get_generation_guidance(slot_index, *, path=None, now=None, platform="youtube"):
    now = now or datetime.now(timezone.utc)
    rows = guidance_rows(path or store_path(), now)
    boards = {name: build_leaderboard(rows, platform=name) for name in ("youtube", "instagram")}
    active = boards[platform]
    seed = f"{now.date()}:{slot_index}".encode()
    bucket = int.from_bytes(hashlib.sha256(seed).digest()[:4], "big") % 10
    exploit = bool(active["winning_categories"]) and bucket < 7
    return {"mode": "EXPLOIT" if exploit else "EXPLORE",
            "platform": platform, "winning_categories": active["winning_categories"],
            "platform_guidance": boards}
