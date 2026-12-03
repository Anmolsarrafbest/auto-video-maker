from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src.analytics import analytics_engine as engine
from src.analytics import analytics_store as store
from src.pipeline import shorts


NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


class AnalyticsEngineTests(unittest.TestCase):
    def test_prompt_version_survives_analytics_backfill(self):
        with TemporaryDirectory(dir=shorts.ROOT) as directory:
            path = Path(directory) / "analytics.db"
            with store.open_store(path) as db:
                store.upsert_video(db, "one", {"title": "Bee dance", "prompt_version": "v2"}, NOW.isoformat())
                store.upsert_video(db, "one", {"title": "Bee dance"}, NOW.isoformat())
                self.assertEqual(db.execute("SELECT prompt_version FROM videos WHERE video_id='one'").fetchone()[0], "v2")

    def test_editing_brief_requires_repeated_dips_in_same_visual_type(self):
        rows = [
            {"video_id": str(i), "runtime_sec": 30, "yt_curve": [[0.3, 0.8], [0.4, 0.6]],
             "visual_timeline_json": json.dumps([
                 {"start_time": 9, "end_time": 12, "rendered_as": "callout_card"}
             ])}
            for i in range(3)
        ]
        self.assertEqual(engine.retention_note(rows[:2]), [])
        self.assertEqual(engine.retention_note(rows), [
            "Test a clearer visual demonstration during mid-video callout card segments (n=3)."
        ])

    def test_category_aliases_and_minimum_sample_guardrail(self):
        self.assertEqual(engine.normalize_category("Technology History"), engine.normalize_category("History of Technology"))
        with TemporaryDirectory(dir=shorts.ROOT) as folder:
            path = Path(folder) / "performance.db"
            with store.open_store(path) as db:
                for index, category in enumerate(["Technology History", "History of Technology", "Nature", "Nature", "Nature"]):
                    key = str(index)
                    store.upsert_video(db, key, {"title": key, "category": category, "duration_seconds": 32},
                                       (NOW - timedelta(days=8)).isoformat())
                    store.save_receipt(db, key, "youtube", "published")
                    store.save_observation(db, key, "youtube", NOW.isoformat(), 7,
                                           {"yt_engagedViews": 100, "yt_averageViewPercentage": 70})
            guidance = engine.get_generation_guidance(0, path=path, now=NOW)
            self.assertEqual(guidance["mode"], "EXPLORE")
            youtube = guidance["platform_guidance"]["youtube"]
            self.assertEqual(youtube["qualified_categories"], ["nature (n=3, Day 7, 30–45s)"])
            self.assertEqual(guidance["platform_guidance"]["instagram"]["qualified_categories"], [])
            with store.open_store(path) as db:
                store.upsert_video(db, "5", {"title": "Sixth video", "category": "History of Technology",
                                             "duration_seconds": 33}, NOW.isoformat())
                store.save_receipt(db, "5", "youtube", "published")
                store.save_observation(db, "5", "youtube", NOW.isoformat(), 7,
                                       {"yt_engagedViews": 100, "yt_averageViewPercentage": 99})
                for key in ("0", "1"):
                    store.save_observation(db, key, "youtube", NOW.isoformat(), 7,
                                           {"yt_averageViewPercentage": 90})
            modes = [engine.get_generation_guidance(i, path=path, now=NOW) for i in range(20)]
            self.assertTrue(any(item["mode"] == "EXPLOIT" for item in modes))
            self.assertEqual(modes[0]["winning_categories"], ["technology history (n=3, Day 7, 30–45s)"])

    def test_gemini_prompt_injects_editorial_guidance_without_raw_analytics(self):
        guidance = {"mode": "EXPLOIT", "winning_categories": ["Space"], "winning_hashtags": ["#orbit"],
                    "underperforming_categories": ["Art"], "top_example_titles": ["A planet spins"]}
        response = Mock(ok=False, status_code=503)
        response.json.return_value = {}
        sent = []
        with patch.object(shorts, "secret", return_value="test-key"), \
                patch.object(shorts.research, "find_source", return_value={
                    "title": "Moon", "url": "https://example.org/moon", "text": "Source text", "kind": "primary",
                }), \
                patch.object(shorts.rate_limiter, "call_model", return_value=(response, shorts.GEMINI_DEFAULT_MODEL)):
            with self.assertRaisesRegex(ValueError, "HTTP 503"):
                shorts.discover_topic(18, {}, ["A planet spins"], subject_area="history", requests_sent=sent,
                                      analytics_guidance=guidance)
        prompt = sent[0]["contents"][0]["parts"][0]["text"]
        context = json.loads(prompt.rsplit("\n", 1)[-1])
        self.assertEqual(context["performance_guidance"], guidance)
        self.assertEqual(context["avoid_list"], ["A planet spins"])
        self.assertIsNone(context["subject_area"])
        self.assertIn("only if it has a direct educational link", prompt)
        self.assertNotIn("yt_views", prompt)
