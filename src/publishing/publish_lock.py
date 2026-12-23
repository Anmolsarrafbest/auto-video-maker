"""Durable verification and cleanup for managed vertical Shorts runs."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED

from filelock import FileLock
import imageio_ffmpeg
import requests

from src.analytics.analytics_store import open_store
from src.core.paths import OUTPUT_DIR, ROOT, STATE_DIR

TMP_RUNS = ROOT / "tmp_runs"
PLATFORMS = {"youtube": ("yt_state", "yt_video_id", "yt_verified_at"),
             "instagram": ("ig_state", "ig_media_id", "ig_verified_at")}
RETRY_FILES = frozenset({"short.mp4", "metadata.json", "upload.json", "instagram.json",
                        "captions.ass", "preview.png", "flow-prompt.txt", "research-prompt.txt"})


def workspace(run_id):
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise ValueError("Invalid managed run ID.")
    path = TMP_RUNS / run_id
    if path.resolve() != TMP_RUNS.resolve() / run_id:
        raise ValueError("The managed workspace resolves outside its own directory.")
    return path.resolve()


def new_run():
    run_id = uuid4().hex
    root = workspace(run_id)
    root.mkdir(parents=True, exist_ok=False)
    return run_id, root / "job"


def register(run_id, target, *, database=None):
    root = workspace(run_id)
    targets = {"both": tuple(PLATFORMS), "youtube": ("youtube",), "instagram": ("instagram",), "draft": ()}[target]
    states = ["pending" if name in targets else "not_requested" for name in PLATFORMS]
    video = root / "job" / "short.mp4"
    if not video.is_file():
        raise ValueError("The managed run has no finished video.")
    with open_store(database) as db:
        db.execute("""INSERT OR IGNORE INTO publish_jobs (run_id,workspace_path,video_path,yt_state,ig_state)
                    VALUES (?,?,?,?,?)""", (run_id, str(root), str(video), *states))


def approve_both(run_id, *, database=None):
    """Promote not_requested platform states to pending so publish_run uploads to both YouTube and Instagram."""
    row = run_row(run_id, database)
    updates = {}
    for _, (state, _, _) in PLATFORMS.items():
        if row[state] == "not_requested":
            updates[state] = "pending"
    if not updates:
        return row
    assignments = ", ".join(f"{col}=?" for col in updates)
    with open_store(database) as db:
        db.execute(f"UPDATE publish_jobs SET {assignments} WHERE run_id=?", (*updates.values(), run_id))
    return run_row(run_id, database)


def run_row(run_id, database):
    with open_store(database) as db:
        row = db.execute("SELECT * FROM publish_jobs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError("No managed run has that ID.")
        return dict(row)


def _preserve(root, run_id):
    source = root / "job"
    destination = OUTPUT_DIR / "verified" / run_id
    destination.mkdir(parents=True, exist_ok=True)
    if (destination / "metadata.json").is_file() and len(list(destination.glob("qa-*.jpg"))) == 5:
        return
    metadata = json.loads((source / "metadata.json").read_text(encoding="utf-8-sig"))
    encoded = json.dumps(metadata, ensure_ascii=False).encode()
    if len(encoded) >= 150_000:
        metadata.pop("discovery", None)
        metadata.pop("visual_timeline", None)
        encoded = json.dumps(metadata, ensure_ascii=False).encode()
    if len(encoded) >= 150_000:
        raise ValueError("Managed QA metadata exceeds the 150 KB retention limit.")
    duration = metadata["duration_seconds"]
    ffmpeg = os.getenv("SHORTS_FFMPEG") or imageio_ffmpeg.get_ffmpeg_exe()
    for number, portion in enumerate((.09, .25, .48, .71, .90), 1):
        subprocess.run([ffmpeg, "-v", "error", "-y", "-ss", str(duration * portion),
                        "-i", str(source / "short.mp4"), "-frames:v", "1", "-vf", "scale=360:-2",
                        "-q:v", "5", str(destination / f"qa-{number}.jpg")],
                       check=True, capture_output=True, timeout=30)
    (destination / "metadata.json").write_bytes(encoded)


def cleanup_if_both_verified(run_id, *, database=None):
    root = workspace(run_id)
    row = run_row(run_id, database)
    if row["yt_state"] != "published_verified" or row["ig_state"] != "published_verified":
        return False
    if row["cleaned_at"]:
        return True
    if root.is_dir():
        _preserve(root, run_id)
        shutil.rmtree(root)
    elif not (OUTPUT_DIR / "verified" / run_id / "metadata.json").is_file():
        raise ValueError("The managed workspace is missing its retained metadata.")
    with open_store(database) as db:
        db.execute("UPDATE publish_jobs SET cleaned_at=? WHERE run_id=?",
                   (datetime.now(timezone.utc).isoformat(), run_id))
    return True


def publish_run(run_id, *, database=None):
    from src.pipeline import shorts
    from src.publishing import instagram_publish, youtube
    from src.publishing.queue_publish import qa_gate

    root = workspace(run_id)
    job = root / "job"
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with FileLock(STATE_DIR / ("publish-" + run_id + ".lock"), timeout=0):
        row = run_row(run_id, database)
        if row["cleaned_at"]:
            return row
        errors = []
        for name, (state, remote, verified) in PLATFORMS.items():
            if row[state] in ("not_requested", "published_verified"):
                continue
            try:
                remote_id = row[remote]
                if not remote_id:
                    gate = qa_gate(job)
                    if not gate["passed"]:
                        raise ValueError("; ".join(gate["errors"]))
                    day = shorts.today("Asia/Kolkata")
                    outcome = instagram_publish.publish_destination(job, name, day, 2, managed=True)
                    remote_id = outcome.get("id")
                    receipt_path = job / "instagram.json"
                    if name == "instagram" and receipt_path.is_file():
                        with open_store(database) as db:
                            db.execute("UPDATE publish_jobs SET ig_container_id=? WHERE run_id=?",
                                       (shorts.read_json(receipt_path).get("container"), run_id))
                    if not remote_id:
                        raise ValueError(outcome.get("error") or f"{name} upload is still pending.")
                    with open_store(database) as db:
                        db.execute(f"UPDATE publish_jobs SET {remote}=?, {state}='uploaded' WHERE run_id=?",
                                   (remote_id, run_id))
                link = instagram_publish.verify_published(remote_id) if name == "instagram" else None
                confirmed = bool(link) if name == "instagram" else youtube.verify_published(remote_id, shorts.TOKEN)
                if not confirmed:
                    raise ValueError(f"{name} has not confirmed public playback yet.")
                shorts.record_platform_state(job, name, "published", remote_id=remote_id)
                if link:
                    from src.analytics.analytics_sync import hashtags

                    shorts.record_published_history(job, instagram_url=link, ig_media_id=remote_id,
                                                     instagram_hashtags=hashtags(instagram_publish.caption(job).splitlines()[-1]))
                else:
                    shorts.record_published_history(job, youtube_url=f"https://youtu.be/{remote_id}", video_id=remote_id)
                with open_store(database) as db:
                    db.execute(f"UPDATE publish_jobs SET {state}='published_verified', {verified}=? WHERE run_id=?",
                               (datetime.now(timezone.utc).isoformat(), run_id))
                    if link:
                        db.execute("UPDATE publish_jobs SET ig_permalink=? WHERE run_id=?", (link, run_id))
            except (ValueError, OSError, requests.RequestException, shorts.RefreshError) as error:
                if isinstance(error, shorts.RefreshError):
                    detail = ("YouTube authorization could not be refreshed. Run connect-youtube again "
                              "and update the YOUTUBE_TOKEN_JSON GitHub secret.")
                elif isinstance(error, ValueError):
                    detail = str(error)
                else:
                    detail = type(error).__name__
                message = f"{name}: {detail}"
                errors.append(message)
                print(f"Publish failed for {run_id}: {message}", flush=True)
        with open_store(database) as db:
            db.execute("UPDATE publish_jobs SET last_error=? WHERE run_id=?", ("; ".join(errors) or None, run_id))
        cleanup_if_both_verified(run_id, database=database)
        return run_row(run_id, database)


def pack_retry(run_id, archive):
    job = workspace(run_id) / "job"
    if not (job / "short.mp4").is_file():
        raise ValueError("Only a finished managed draft can be backed up.")
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as package:
        for name in sorted(RETRY_FILES):
            path = job / name
            if path.is_file():
                package.write(path, name, compress_type=ZIP_STORED if name == "short.mp4" else ZIP_DEFLATED)


def restore_retry(run_id, archive):
    root = workspace(run_id)
    target = root / "job"
    with ZipFile(archive) as package:
        members = package.infolist()
        names = {item.filename for item in members}
        if (len(members) != len(names) or not {"short.mp4", "metadata.json"} <= names <= RETRY_FILES
                or sum(item.file_size for item in members) > 150_000_000):
            raise ValueError("The private retry archive has unexpected contents.")
        root.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise ValueError("The original managed workspace is already present.")
        with TemporaryDirectory(dir=root, prefix="restore-") as folder:
            stage = Path(folder) / "job"
            stage.mkdir()
            for item in members:
                with package.open(item) as source, (stage / item.filename).open("xb") as output:
                    shutil.copyfileobj(source, output)
            stage.replace(target)


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("pack", "restore"))
    parser.add_argument("run_id")
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    (pack_retry if args.action == "pack" else restore_retry)(args.run_id, args.archive)


if __name__ == "__main__":
    main()
