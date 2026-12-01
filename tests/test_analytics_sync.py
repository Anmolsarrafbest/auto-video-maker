from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src.analytics import analytics_store as store
from src.analytics import analytics_sync as sync
from src.pipeline import shorts
from src.publishing import instagram_publish


def reply(data=None, status=200):
    response = Mock(ok=status == 200, status_code=status)
    response.json.return_value = data or {}
    return response


class AnalyticsSyncTests(unittest.TestCase):
    def test_youtube_batches_ids_and_parses_zeros_and_missing_metrics(self):
        session = Mock()
        ids = [f"vid{index:08d}" for index in range(51)]
        session.get.side_effect = [
            reply({"items": [{"id": ids[0], "snippet": {"channelId": "mine"},
                              "statistics": {"viewCount": "150", "likeCount": "0"}}]}),
            reply(status=403),
        ]
        rows = sync.fetch_youtube_stats(session, ids)
        self.assertEqual([len(call.kwargs["params"]["id"].split(","))
                          for call in session.get.call_args_list], [50, 1])
        self.assertEqual(rows[ids[0]]["yt_views"], 150)
        self.assertEqual(rows[ids[0]]["yt_likes"], 0)
        self.assertIsNone(rows[ids[0]]["yt_comments"])

    def test_meta_views_likes_and_shares_and_missing_permissions(self):
        session = Mock()
        session.get.side_effect = [reply({"data": [
            {"name": "views", "values": [{"value": 230}]},
            {"name": "likes", "total_value": {"value": 8}},
            {"name": "shares", "values": [{"value": 3}]},
        ]}), reply({"error": {"code": 10}}, status=400)]
        self.assertEqual(sync.fetch_instagram_insights(session, "https://graph.facebook.com/v27.0", "123"),
                         {"ig_views": 230, "ig_likes": 8, "ig_shares": 3})
        with self.assertRaisesRegex(sync.InsightsAccessDenied, "Meta code 10"):
            sync.fetch_instagram_insights(session, "https://graph.facebook.com/v27.0", "124")
        metrics = session.get.call_args_list[0].kwargs["params"]["metric"].split(",")
        self.assertIn("views", metrics)
        self.assertNotIn("plays", metrics)

    def test_sync_backfills_numeric_id_and_hashtags_from_account_media(self):
        now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        history = [{"title": "An orbit", "topic_id": "venus-spin", "date": "2026-11-25",
                    "instagram_url": "https://www.instagram.com/reel/sample/?test=1"}]
        with TemporaryDirectory(dir=shorts.ROOT) as folder:
            snapshot = Path(folder) / "performance.db"
            with (
                patch.object(shorts, "completed_jobs", return_value=[]),
                patch.object(sync, "secret", return_value="test-token"),
                patch.object(instagram_publish, "resolve_config", return_value={"account_id": "901"}),
                patch.object(sync.requests, "Session") as session_factory,
            ):
                session = session_factory.return_value.__enter__.return_value
                session.get.side_effect = [
                    reply({"data": [{"id": "456", "permalink": "https://www.instagram.com/reel/sample/",
                                     "timestamp": "2026-11-25T12:00:00+00:00", "caption": "Watch #Orbit"}]}),
                    reply({"data": [{"name": "views", "values": [{"value": 12}]}]}),
                ]
                rows = sync.sync_history(history, snapshot, now=now)
            with store.open_store(snapshot) as db:
                self.assertIn('"ig_views": 12', db.execute("SELECT metrics_json FROM observations").fetchone()[0])
            self.assertEqual(rows[0]["ig_media_id"], "456")
            self.assertEqual(rows[0]["category"], "Space")
            self.assertEqual(rows[0]["hashtags"], ["#orbit"])
            self.assertEqual(rows[0]["ig_views"], 12)
            self.assertNotIn("token", rows[0])

    def test_missing_permissions_stop_repeated_calls_and_keep_snapshot(self):
        now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        history = [{"title": "An orbit", "date": "2026-11-25", "ig_media_id": str(media)}
                   for media in (123, 456)]
        with TemporaryDirectory(dir=shorts.ROOT) as folder:
            snapshot = Path(folder) / "performance.db"
            with (
                patch.object(shorts, "completed_jobs", return_value=[]),
                patch.object(sync, "secret", return_value="test-token"),
                patch.object(instagram_publish, "resolve_config", return_value={"account_id": "901"}),
                patch.object(sync.requests, "Session") as session_factory,
            ):
                session = session_factory.return_value.__enter__.return_value
                session.get.return_value = reply({"error": {"code": 10}}, status=400)
                rows = sync.sync_history(history, snapshot, now=now)
            session.get.assert_called_once()
            self.assertEqual(len(rows), 2)
            self.assertNotIn("ig_views", rows[0])

    def test_legacy_youtube_token_and_failed_sync_preserve_last_observation(self):
        from datetime import timedelta

        now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        history = [{"title": "An orbit", "date": "2026-11-25", "video_id": "abcdefghijk"}]
        with TemporaryDirectory(dir=shorts.ROOT) as folder:
            path = Path(folder) / "performance.db"
            with (
                patch.object(shorts, "completed_jobs", return_value=[]),
                patch.object(sync, "secret", return_value=""),
                patch.object(instagram_publish, "CONFIG", Path(folder) / "no-config"),
                patch.object(sync, "read_token", return_value={"credentials": {}, "channel": {"id": "owner"}}),
                patch.object(sync.Credentials, "from_authorized_user_info", return_value=Mock(scopes=[])),
                patch.object(sync, "AuthorizedSession"),
                patch.object(sync, "fetch_youtube_retention") as retention,
                patch.object(sync, "fetch_youtube_stats", side_effect=[
                    {"abcdefghijk": {"yt_views": 12, "yt_channel_id": "owner"}}, {}
                ]),
            ):
                rows = sync.sync_history(history, path, now=now)
                self.assertEqual(rows[0]["yt_views"], 12)
                sync.sync_history(history, path, now=now + timedelta(days=1))
                retention.assert_not_called()
            with store.open_store(path) as db:
                observations = db.execute("SELECT metrics_json FROM observations").fetchall()
                self.assertEqual([row[0] for row in observations], ['{"yt_views": 12}'])
                attempts = db.execute("SELECT detail FROM sync_attempts WHERE platform='youtube'").fetchall()
                self.assertEqual([row[0] for row in attempts], ["missing yt-analytics.readonly"] * 2)

    def test_detail_and_curve_use_separate_report_shapes(self):
        now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        session = Mock()
        session.get.side_effect = [
            reply({"columnHeaders": [{"name": k} for k in ("video", "views", "engagedViews", "averageViewPercentage")],
                   "rows": [["abc", 400, 100, 80.5]]}),
            reply({"columnHeaders": [{"name": k} for k in ("elapsedVideoTimeRatio", "audienceWatchRatio")],
                   "rows": [[0.02, 0.9], [0.01, 1.1]]}),
        ]
        self.assertEqual(sync.fetch_youtube_retention(session, ["abc"], now, now)["abc"]["yt_engagedViews"], 100)
        self.assertEqual(sync.fetch_youtube_retention_curve(session, "abc", now, now), [[0.01, 1.1], [0.02, 0.9]])
        self.assertEqual(session.get.call_args_list[0].kwargs["params"]["sort"], "-views")
        self.assertEqual(session.get.call_args.kwargs["params"]["filters"], "video==abc")
