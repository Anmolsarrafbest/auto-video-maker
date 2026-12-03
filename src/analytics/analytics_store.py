"""Private SQLite storage for publishing receipts and analytics observations."""

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from src.core.local_secrets import secret
from src.core.paths import STATE_DIR

API_USAGE_SCHEMA = """
    CREATE TABLE IF NOT EXISTS api_usage (
        utc_date TEXT NOT NULL, model_id TEXT NOT NULL, stage TEXT NOT NULL DEFAULT 'other',
        calls_used INTEGER NOT NULL DEFAULT 0, tokens_est INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (utc_date, model_id, stage)
    )
"""


def store_path():
    configured = secret("PERFORMANCE_DB_PATH").strip()
    return Path(configured) if configured else STATE_DIR / "performance.db"


def normalize_category(value):
    key = "_".join(re.findall(r"[a-z0-9]+", (value or "").casefold()))
    return {"history_of_technology": "technology_history",
            "history_of_invention": "invention_history",
            "history_of_inventions": "invention_history"}.get(key, key)


@contextmanager
def open_store(path=None, *, timeout=20):
    path = Path(path) if path is not None else store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=timeout)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")
        db.executescript(API_USAGE_SCHEMA + ";" + """
            CREATE TABLE IF NOT EXISTS api_usage_events (
                model_id TEXT NOT NULL, started_at REAL NOT NULL, tokens_est INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS api_events_model_time ON api_usage_events(model_id, started_at);
            CREATE TABLE IF NOT EXISTS publish_jobs (
                run_id TEXT PRIMARY KEY, workspace_path TEXT NOT NULL, video_path TEXT NOT NULL,
                yt_state TEXT NOT NULL, yt_video_id TEXT, yt_verified_at TEXT,
                ig_state TEXT NOT NULL, ig_container_id TEXT, ig_media_id TEXT, ig_permalink TEXT,
                ig_verified_at TEXT, cleaned_at TEXT, last_error TEXT
            );
            CREATE TABLE IF NOT EXISTS videos (
                video_id TEXT PRIMARY KEY, title TEXT NOT NULL, raw_category TEXT,
                normalized_category TEXT, voice_preset TEXT, hook_text TEXT,
                runtime_sec REAL, visual_timeline_json TEXT, actual_video_clip_sec REAL,
                created_at TEXT NOT NULL, prompt_version TEXT
            );
            CREATE TABLE IF NOT EXISTS platform_receipts (
                video_id TEXT REFERENCES videos, platform TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('published', 'pending', 'failed')),
                platform_id TEXT, published_at TEXT, last_error TEXT,
                PRIMARY KEY (video_id, platform), UNIQUE (platform, platform_id)
            );
            CREATE TABLE IF NOT EXISTS observations (
                video_id TEXT, platform TEXT, observed_at TEXT, checkpoint INTEGER NOT NULL,
                metrics_json TEXT NOT NULL, PRIMARY KEY (video_id, platform, observed_at, checkpoint),
                FOREIGN KEY (video_id, platform) REFERENCES platform_receipts
            );
            CREATE TABLE IF NOT EXISTS sync_attempts (
                id INTEGER PRIMARY KEY, platform TEXT, attempted_at TEXT,
                status TEXT, detail TEXT
            );
            CREATE TABLE IF NOT EXISTS threejs_requests (
                video_id TEXT REFERENCES videos, beat_id INTEGER, kind TEXT CHECK(kind IN ('subject','effect')),
                name TEXT NOT NULL, topic_id TEXT NOT NULL, narration TEXT NOT NULL,
                fallback TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY (video_id, beat_id, kind, name)
            );
            CREATE TABLE IF NOT EXISTS threejs_reviews (
                kind TEXT, name TEXT, performance_boost REAL NOT NULL, comment_mentions INTEGER NOT NULL,
                PRIMARY KEY (kind, name)
            );
            CREATE TABLE IF NOT EXISTS platform_comments (
                platform TEXT, comment_id TEXT, video_id TEXT, body TEXT NOT NULL, observed_at TEXT NOT NULL,
                PRIMARY KEY (platform, comment_id),
                FOREIGN KEY (video_id, platform) REFERENCES platform_receipts
            );
        """)
        if "stage" not in {row["name"] for row in db.execute("PRAGMA table_info(api_usage)")}:
            db.execute("BEGIN IMMEDIATE")
            if "stage" not in {row["name"] for row in db.execute("PRAGMA table_info(api_usage)")}:
                db.execute("ALTER TABLE api_usage RENAME TO api_usage_legacy")
                db.execute(API_USAGE_SCHEMA)
                db.execute("""INSERT INTO api_usage (utc_date, model_id, calls_used, tokens_est)
                              SELECT utc_date, model_id, calls_used, tokens_est FROM api_usage_legacy""")
                db.execute("DROP TABLE api_usage_legacy")
            db.commit()
        columns = {row["name"] for row in db.execute("PRAGMA table_info(videos)")}
        for name, sql_type in {"actual_video_clip_pct": "REAL", "explanation_video_clip_sec": "REAL",
                               "explanation_video_clip_pct": "REAL", "prompt_version": "TEXT"}.items():
            if name not in columns:
                try:
                    db.execute(f"ALTER TABLE videos ADD COLUMN {name} {sql_type}")
                except sqlite3.OperationalError:
                    if name not in {row["name"] for row in db.execute("PRAGMA table_info(videos)")}:
                        raise
        yield db


def upsert_video(db, video_id, metadata, created_at):
    production = metadata.get("production") or {}
    timeline = metadata.get("visual_timeline") or []
    category = metadata.get("category") or None
    clip_sec = metadata.get("actual_video_clip_sec")
    if clip_sec is None and timeline:
        clip_sec = sum(beat.get("actual_video_clip_sec", beat["end_time"] - beat["start_time"])
                       for beat in timeline if beat.get("rendered_as") == "video")
    db.execute("""
        INSERT INTO videos (video_id, title, raw_category, normalized_category, voice_preset, hook_text,
                            runtime_sec, visual_timeline_json, actual_video_clip_sec, created_at,
                            actual_video_clip_pct, explanation_video_clip_sec, explanation_video_clip_pct, prompt_version)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(video_id) DO UPDATE SET
            title=COALESCE(NULLIF(excluded.title, ''), videos.title),
            raw_category=COALESCE(excluded.raw_category, videos.raw_category),
            normalized_category=COALESCE(excluded.normalized_category, videos.normalized_category),
            voice_preset=COALESCE(excluded.voice_preset, videos.voice_preset),
            hook_text=COALESCE(excluded.hook_text, videos.hook_text),
            runtime_sec=COALESCE(excluded.runtime_sec, videos.runtime_sec),
            visual_timeline_json=COALESCE(excluded.visual_timeline_json, videos.visual_timeline_json),
            actual_video_clip_sec=COALESCE(excluded.actual_video_clip_sec, videos.actual_video_clip_sec),
            actual_video_clip_pct=COALESCE(excluded.actual_video_clip_pct, videos.actual_video_clip_pct),
            explanation_video_clip_sec=COALESCE(excluded.explanation_video_clip_sec, videos.explanation_video_clip_sec),
            explanation_video_clip_pct=COALESCE(excluded.explanation_video_clip_pct, videos.explanation_video_clip_pct),
            prompt_version=COALESCE(excluded.prompt_version, videos.prompt_version)
    """, (video_id, metadata.get("title") or "", category, normalize_category(category) or None,
          production.get("kokoro_voice") or production.get("voice"),
          (metadata.get("narration") or [None])[0], metadata.get("duration_seconds"),
          json.dumps(timeline) if timeline else None, clip_sec, created_at,
          metadata.get("actual_video_clip_pct"), metadata.get("explanation_video_clip_sec"),
          metadata.get("explanation_video_clip_pct"), metadata.get("prompt_version")))


def video_key(topic_id, title, date):
    identity = json.dumps([topic_id or title, date], ensure_ascii=False)
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]


def save_receipt(db, video_id, platform, status, *, platform_id=None, published_at=None, error=None):
    existing = db.execute("SELECT video_id FROM platform_receipts WHERE platform=? AND platform_id=?",
                          (platform, platform_id)).fetchone() if platform_id else None
    if existing:
        video_id = existing["video_id"]
    db.execute("""
        INSERT INTO platform_receipts VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(video_id, platform) DO UPDATE SET
            status=excluded.status, platform_id=COALESCE(excluded.platform_id, platform_receipts.platform_id),
            published_at=COALESCE(platform_receipts.published_at, excluded.published_at),
            last_error=excluded.last_error
        WHERE platform_receipts.status != 'published' OR excluded.status = 'published'
    """, (video_id, platform, status, platform_id, published_at, error))
    return video_id


def save_observation(db, video_id, platform, observed_at, checkpoint, metrics):
    checkpoint = checkpoint or 0
    metrics = {key: value for key, value in metrics.items() if value is not None}
    if metrics:
        existing = db.execute("""
            SELECT metrics_json FROM observations WHERE video_id=? AND platform=? AND observed_at=? AND checkpoint=?
        """, (video_id, platform, observed_at, checkpoint)).fetchone()
        if existing:
            metrics = {**json.loads(existing["metrics_json"]), **metrics}
        db.execute("INSERT OR REPLACE INTO observations VALUES (?, ?, ?, ?, ?)",
                   (video_id, platform, observed_at, checkpoint, json.dumps(metrics)))


def record_sync_attempt(db, platform, now, status, detail):
    db.execute("INSERT INTO sync_attempts(platform, attempted_at, status, detail) VALUES (?, ?, ?, ?)",
               (platform, now, status, detail))


def purge_expired_youtube(db, now):
    cutoff = (now - timedelta(days=30)).isoformat()
    db.execute("DELETE FROM observations WHERE platform='youtube' AND observed_at<=?", (cutoff,))


def guidance_rows(path, now=None):
    now = now or datetime.now(timezone.utc)
    if not Path(path).is_file():
        return []
    with open_store(path) as db:
        return [dict(row, **json.loads(row["metrics_json"])) for row in db.execute("""
            SELECT v.*, o.platform, o.checkpoint, o.observed_at, o.metrics_json, p.published_at
            FROM observations o JOIN videos v USING(video_id)
            JOIN platform_receipts p USING(video_id, platform)
            WHERE o.checkpoint IN (2, 7) AND o.observed_at > ?
            ORDER BY o.observed_at DESC
        """, ((now - timedelta(days=30)).isoformat(),))]
