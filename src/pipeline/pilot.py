"""Run the finite cloud pilot, keeping its non-secret upload receipts in Git."""

import json
import os
from pathlib import Path
import subprocess
import sys

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.core.paths import DATA_DIR, ensure_repo_paths

ensure_repo_paths()

from src.pipeline import shorts

PLAN = ("coral-animals", "saturn-rings", "rainbow-split", "moon-distance", "mars-sunset")
PROGRESS = DATA_DIR / "pilot-progress.json"
AUDIENCE = "public"


def checkpoint(receipts, message):
    shorts.save_json(PROGRESS, receipts)
    subprocess.run(["git", "add", "--", str(PROGRESS.relative_to(shorts.ROOT))], cwd=shorts.ROOT, check=True)
    subprocess.run(["git", "commit", "-m", message], cwd=shorts.ROOT, check=True)
    subprocess.run(["git", "push", "origin", "HEAD:main"], cwd=shorts.ROOT, check=True)


def run():
    receipts = shorts.read_json(PROGRESS) if PROGRESS.is_file() else {}
    if any(not entry.get("video_id") for entry in receipts.values()):
        raise SystemExit("A previous upload needs reconciliation in YouTube Studio before this pilot can continue.")
    pending = [topic_id for topic_id in PLAN if topic_id not in receipts]
    date = shorts.today("Asia/Kolkata")
    remaining = 2 - sum(entry["date"] == date for entry in receipts.values())
    if not pending or remaining <= 0:
        print(f"{len(receipts)}/{len(PLAN)} pilot Shorts uploaded.")
        return

    raw_token = os.environ.pop("YOUTUBE_TOKEN_JSON", "")
    if not raw_token:
        raise SystemExit("The repository needs its YOUTUBE_TOKEN_JSON Actions secret.")
    token = json.loads(raw_token)
    expected_channel = os.getenv("PILOT_YOUTUBE_CHANNEL_ID")
    if not expected_channel or token.get("channel", {}).get("id") != expected_channel:
        raise SystemExit("The OAuth secret is for a different YouTube channel.")
    shorts.save_json(shorts.TOKEN, token)
    shorts.OUTPUT.mkdir(exist_ok=True)
    shorts.STATE.mkdir(exist_ok=True)
    shorts.setup_voice()
    topics = {topic["id"]: topic for topic in shorts.read_json(DATA_DIR / "topics.json")}
    trends = {region: shorts.fetch_trends(region) for region in ("IN", "US")}
    batch = shorts.new_output_batch()
    for topic_id in pending[:remaining]:
        job = batch / topic_id
        shorts.render_job(topics[topic_id], "Cloud pilot", 15, job, trends=trends)
        receipts[topic_id] = {"date": date}
        checkpoint(receipts, f"Reserve pilot upload for {topic_id}")
        shorts.publish(job, AUDIENCE, date, 2)
        receipts[topic_id]["video_id"] = shorts.read_json(job / "upload.json")["video_id"]
        checkpoint(receipts, f"Record pilot upload for {topic_id}")
    print(f"{len(receipts)}/{len(PLAN)} pilot Shorts uploaded.")


if __name__ == "__main__":
    run()
