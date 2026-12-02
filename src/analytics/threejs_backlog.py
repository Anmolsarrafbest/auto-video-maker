"""Rank missing Three.js capabilities from local demand and reviewed editorial signals."""

import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile

from filelock import FileLock

from src.analytics import analytics_store as store
from src.core.paths import STATE_DIR
from src.pipeline.storyboard import THREEJS_EFFECTS, THREEJS_SUBJECTS, threejs_name

REPORT = STATE_DIR / "threejs_backlog.json"
KNOWN = {"subject": THREEJS_SUBJECTS, "effect": THREEJS_EFFECTS}


def record_requests(metadata, path=None, *, now=None):
    timeline = metadata["visual_timeline"]
    requests = {}
    for beat in timeline:
        for kind in KNOWN:
            name = beat.get("desired_threejs_" + kind)
            if name and name not in KNOWN[kind]:
                requests.setdefault((beat["beat_id"], kind, name), beat)
    if not requests:
        return
    now = (now or datetime.now(timezone.utc)).isoformat()
    video_id = metadata["performance_id"]
    with store.open_store(path) as db:
        store.upsert_video(db, video_id, metadata, now)
        for (beat_id, kind, name), beat in requests.items():
            parts = [part for part in timeline if part["beat_id"] == beat_id]
            fallback = ", ".join(dict.fromkeys(
                part.get("rendered_as", "unknown") + (f' ({part["visual_provider"]})' if part.get("visual_provider") else "")
                for part in parts
            ))
            db.execute("""
                INSERT INTO threejs_requests VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(video_id, beat_id, kind, name) DO UPDATE SET fallback=excluded.fallback
            """, (video_id, beat_id, kind, name, metadata["topic_id"],
                  beat.get("threejs_request_narration") or beat["anchor_text"], fallback, now))


def record_review(kind, name, boost, mentions, path=None):
    name = threejs_name(name)
    if kind not in KNOWN or not -10 <= boost <= 10 or not 0 <= mentions <= 1000:
        raise ValueError("Use subject/effect, an editorial boost from -10 to 10, and 0 to 1000 reviewed mentions.")
    with store.open_store(path) as db:
        db.execute("INSERT OR REPLACE INTO threejs_reviews VALUES (?, ?, ?, ?)", (kind, name, boost, mentions))


def rank_requests(rows, reviews):
    grouped = defaultdict(list)
    for row in rows:
        if row["name"] not in KNOWN[row["kind"]]:
            grouped[row["kind"], row["name"]].append(row)
    ranked = []
    for (kind, name), items in grouped.items():
        boost, mentions = reviews.get((kind, name), (0, 0))
        topics = list(dict.fromkeys(item["topic_id"] for item in items))
        reuse = min(2, max(0, len(topics) - 1) * .5)
        score = len(items) * 2 + boost + mentions * 1.5 + reuse
        ranked.append({"kind": kind, "name": name, "priority_score": round(score, 2), "topics": topics,
                       "request_frequency": len(items), "reviewed_performance_boost": boost,
                       "reviewed_comment_mentions": mentions, "cross_topic_reusability_bonus": reuse,
                       "sample_beats": [dict(item) for item in items[:3]],
                       "video_ids": list(dict.fromkeys(item["video_id"] for item in items))})
    return sorted(ranked, key=lambda item: (-item["priority_score"], -item["request_frequency"], item["name"], item["kind"]))


def private_evidence(db, ids, cutoff):
    stats, comments = [], []
    for key in ids[:5]:
        for platform, names in (("youtube", ("yt_views", "yt_averageViewPercentage")), ("instagram", ("ig_views",))):
            rows = db.execute("""SELECT o.metrics_json, o.observed_at, v.raw_category
                                 FROM observations o JOIN videos v USING(video_id)
                                 WHERE o.video_id=? AND o.platform=? AND o.observed_at>?
                                 ORDER BY o.observed_at DESC, o.checkpoint DESC LIMIT 12""", (key, platform, cutoff))
            newest = {}
            for row in rows:
                metrics = json.loads(row["metrics_json"])
                for name in names:
                    if name in metrics and name not in newest:
                        newest[name] = {"value": metrics[name], "observed_at": row["observed_at"]}
                if newest.keys() >= set(names):
                    break
            if newest:
                stats.append({"video_id": key, "platform": platform, "category": row["raw_category"], "metrics": newest})
        comments.extend(dict(row) for row in db.execute("""
            SELECT platform, body AS text FROM platform_comments
            WHERE video_id=? AND observed_at>?
            ORDER BY CASE WHEN lower(body) LIKE '%how does %' OR lower(body) LIKE '%how do %'
                OR lower(body) LIKE '%show %' OR lower(body) LIKE '%please explain %' THEN 0 ELSE 1 END,
                observed_at DESC, comment_id LIMIT 3
        """, (key, cutoff)))
    return {"platform_observations": stats, "comment_samples": comments[:3]}


def write_report(path=None, destination=REPORT, *, now=None):
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=30)).isoformat()
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(destination.with_suffix(".lock"), timeout=10):
        with store.open_store(path) as db:
            db.execute("DELETE FROM platform_comments WHERE observed_at<=?", (cutoff,))
            rows = db.execute("""SELECT r.*, v.title FROM threejs_requests r JOIN videos v USING(video_id)
                                 ORDER BY r.created_at DESC, r.video_id, r.beat_id""")
            reviews = {(r["kind"], r["name"]): (r["performance_boost"], r["comment_mentions"])
                       for r in db.execute("SELECT * FROM threejs_reviews")}
            ranked = rank_requests(rows, reviews)
            for entry in ranked[:5]:
                entry["viewer_evidence"] = private_evidence(db, entry["video_ids"], cutoff)
        report = {"generated_at": now.isoformat(),
                  "score_source": "Auto Video Maker editorial score; platform observations are displayed separately.",
                  "top_5": ranked[:5], "total_missing_capabilities": len(ranked)}
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, delete=False) as output:
            temp = Path(output.name)
            json.dump(report, output, ensure_ascii=False, indent=2)
        temp.replace(destination)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", metavar="KIND:NAME")
    parser.add_argument("--boost", type=float, default=0, help="Editorial performance boost")
    parser.add_argument("--mentions", type=int, default=0, help="Viewer requests counted during editorial review")
    parser.add_argument("--clear-comments", action="store_true")
    args = parser.parse_args()
    if args.review:
        try:
            kind, name = args.review.split(":", 1)
            record_review(kind, name, args.boost, args.mentions)
        except ValueError as error:
            parser.error(str(error))
    if args.clear_comments:
        with store.open_store() as db:
            db.execute("DELETE FROM platform_comments")
    report = write_report()
    print(report["score_source"])
    if not report["top_5"]:
        print("No missing Three.js capabilities recorded yet.")
    for i, item in enumerate(report["top_5"], 1):
        print(f'{i}. {item["kind"]} {item["name"]} — {item["priority_score"]:g} | {item["request_frequency"]} requests')
        print("   Topics: " + ", ".join(item["topics"]))
        print("   Narration: " + item["sample_beats"][0]["narration"])
        for comment in item["viewer_evidence"]["comment_samples"]:
            print(f'   {comment["platform"]} comment: {" ".join(comment["text"].split())[:180]}')
    print(REPORT)


if __name__ == "__main__":
    main()
