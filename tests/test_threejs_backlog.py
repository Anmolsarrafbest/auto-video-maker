from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src.analytics import analytics_store as store, analytics_sync, threejs_backlog as backlog
from src.core.paths import ROOT


class ThreeJSBacklogTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "performance.db"
        self.report = Path(self.temp.name) / "threejs_backlog.json"
        self.now = datetime(2026, 12, 2, tzinfo=timezone.utc)

    def add_request(self, topic, key, name, *, kind="subject"):
        segment = {"beat_id": 1, "anchor_text": "See the plume", "start_time": 0, "end_time": 2,
                   "threejs_request_narration": "See the plume move away from the source.",
                   "desired_threejs_" + kind: name, "rendered_as": "video", "visual_provider": "nasa"}
        meta = {"topic_id": topic, "performance_id": key, "category": "Space", "title": topic,
                "duration_seconds": 5, "visual_timeline": [segment, dict(segment, start_time=2, end_time=5)]}
        backlog.record_requests(meta, self.db, now=self.now)
        backlog.record_requests(meta, self.db, now=self.now)

    def test_database_and_report_record_actual_stock_fallback_once(self):
        self.add_request("solar winds", "a", "magnetosphere")
        result = backlog.write_report(self.db, self.report, now=self.now)
        item = result["top_5"][0]
        self.assertEqual(item["request_frequency"], 1)
        self.assertEqual(item["sample_beats"][0]["fallback"], "video (nasa)")
        self.assertEqual(item["sample_beats"][0]["narration"], "See the plume move away from the source.")
        self.assertEqual(json.loads(self.report.read_text(encoding="utf-8")), result)

    def test_score_uses_reviewed_signals_and_keeps_platform_observations_separate(self):
        self.add_request("solar winds", "a", "magnetosphere")
        self.add_request("auroras", "b", "magnetosphere")
        self.add_request("particle physics", "c", "magnetic_lensing", kind="effect")
        backlog.record_review("effect", "magnetic_lensing", 2, 2, self.db)
        with store.open_store(self.db) as db:
            store.save_receipt(db, "a", "youtube", "published", platform_id="short-1")
            store.save_observation(db, "a", "youtube", self.now.isoformat(), 2,
                                   {"yt_views": 4000000, "yt_averageViewPercentage": 118})
            db.execute("INSERT INTO platform_comments VALUES (?,?,?,?,?)",
                       ("youtube", "sample", "a", "How does a magnetosphere work?", self.now.isoformat()))
        first, second = backlog.write_report(self.db, self.report, now=self.now)["top_5"]
        self.assertEqual((first["name"], first["priority_score"]), ("magnetic_lensing", 7))
        self.assertEqual(second["priority_score"], 4.5)
        evidence = second["viewer_evidence"]
        self.assertEqual(evidence["platform_observations"][0]["metrics"]["yt_views"]["value"], 4000000)
        self.assertEqual(evidence["comment_samples"][0]["text"], "How does a magnetosphere work?")

    @patch.object(analytics_sync, "reserve_slot")
    def test_comments_are_quota_limited_and_top_level(self, reserve):
        session = Mock()
        response = session.get.return_value
        response.status_code = 200
        response.json.return_value = {"items": [{"snippet": {"topLevelComment": {
            "id": "s", "snippet": {"textDisplay": "Show the plume"}
        }}}]}
        rows = [{"video_id": str(i), "published_at": str(i)} for i in range(7)]
        analytics_sync.fetch_viewer_comments(session, rows, "youtube")
        self.assertEqual(reserve.call_count, 5)
        self.assertEqual(session.get.call_args.kwargs["params"]["order"], "relevance")
        self.assertEqual(rows[6]["viewer_comments"]["youtube"], [("s", "Show the plume")])
