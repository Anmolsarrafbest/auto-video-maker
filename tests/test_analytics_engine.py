from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import analytics_engine as engine
import shorts
from youtube import save_json


NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


def post(title, category, views, *, hours=72, **fields):
    return {"title": title, "category": category, "ig_views": views,
            "published_at": (NOW - timedelta(hours=hours)).isoformat(),
            "last_synced_at": NOW.isoformat(), **fields}


class AnalyticsEngineTests(unittest.TestCase):
    def test_category_and_hashtag_ranking_excludes_immature_and_youtube_metrics(self):
        board = engine.build_leaderboard([
            post("An orbit", "Space", 100, hours=48, ig_likes=6, ig_shares=2, hashtags=["#Orbit", "#orbit"]),
            post("A planet", "space", 90, hashtags=["#orbit"]),
            post("An animal", "Nature", 120, yt_views=999999),
            post("Recent", "Art", 5000, hours=47),
            post("Unavailable", "Art", None),
        ], now=NOW)
        self.assertEqual(board["mature_count"], 3)
        self.assertEqual(board["winning_categories"][0], {"name": "Space", "average_score": 150, "sample_count": 2})
        self.assertEqual(board["winning_hashtags"][0]["sample_count"], 2)
        self.assertEqual(board["top_titles"], ["An orbit", "An animal", "A planet"])

    def test_explore_cold_start_and_approximately_seventy_percent_exploitation(self):
        with TemporaryDirectory(dir=shorts.ROOT) as folder:
            path = Path(folder) / "snapshot.json"
            rows = [post(f"Space {i}", "Space", 100 + i) for i in range(5)]
            save_json(path, rows[:4])
            self.assertEqual(engine.get_generation_guidance(0, path=path, now=NOW)["mode"], "EXPLORE")
            save_json(path, rows)
            modes = [engine.get_generation_guidance(i, path=path, now=NOW)["mode"] for i in range(200)]
            self.assertTrue(115 <= modes.count("EXPLOIT") <= 160)
            self.assertEqual(engine.get_generation_guidance(0, path=path,
                             now=NOW + timedelta(days=4))["mode"], "EXPLORE")

    def test_gemini_prompt_injects_editorial_guidance_without_raw_analytics(self):
        guidance = {"mode": "EXPLOIT", "winning_categories": ["Space"], "winning_hashtags": ["#orbit"],
                    "underperforming_categories": ["Art"], "top_example_titles": ["A planet spins"]}
        response = Mock(ok=False, status_code=503)
        response.json.return_value = {}
        sent = []
        with patch.object(shorts, "secret", return_value="test-key"), \
                patch.object(shorts, "call_gemini", return_value=(response, shorts.GEMINI_DEFAULT_MODEL)):
            with self.assertRaisesRegex(ValueError, "HTTP 503"):
                shorts.discover_topic(18, {}, ["A planet spins"], subject_area="history", requests_sent=sent,
                                      analytics_guidance=guidance)
        prompt = sent[0]["contents"][0]["parts"][0]["text"]
        context = json.loads(prompt.rsplit("\n", 1)[-1])
        self.assertEqual(context["performance_guidance"], guidance)
        self.assertEqual(context["avoid_repeating"], ["A planet spins"])
        self.assertNotIn("subject_area", context)
        self.assertIn("only if they directly describe", prompt)
        self.assertNotIn("yt_views", prompt)
