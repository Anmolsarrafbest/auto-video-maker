from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from google.auth.exceptions import RefreshError

from src.analytics.analytics_store import open_store
from src.core import gemini_models, rate_limiter
from src.core.paths import ROOT
from src.publishing import instagram_publish, publish_lock, queue_publish, youtube


class GuardAndPublishTests(unittest.TestCase):
    def test_call_gemini_falls_back_immediately_on_404(self):
        with patch.object(rate_limiter, "reserve_slot", side_effect=lambda name, **kwargs: name), \
                patch.object(rate_limiter.requests, "post", side_effect=[Mock(status_code=404), Mock(status_code=200)]) as post, \
                patch.object(rate_limiter.time, "sleep") as sleep:
            response, model = rate_limiter.call_gemini("test", {}, fallback_model=gemini_models.FLASH_LITE_ALTERNATE)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(model, gemini_models.FLASH_LITE_ALTERNATE)
        self.assertEqual(post.call_count, 2)
        sleep.assert_not_called()

    def setUp(self):
        scratch = TemporaryDirectory(dir=ROOT)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.db = self.root / "performance.db"

    def test_blacklist_and_patch_prompt_guard(self):
        with self.assertRaisesRegex(ValueError, "disabled"):
            rate_limiter.call_model("workhorse", "test", {}, model="models/gemini-3.1-pro")
        with patch.object(rate_limiter, "reserve_model") as reserve:
            with self.assertRaisesRegex(ValueError, "3,500"):
                rate_limiter.call_model("patch_small", "test", {"text": "a" * 11000})
            reserve.assert_not_called()

    def test_utc_usage_and_eighty_percent_rollover(self):
        primary = "gemini-4-hydrogen"
        with open_store(self.db) as db:
            db.execute("INSERT INTO api_usage (utc_date, model_id, calls_used, tokens_est) VALUES ('1970-01-01',?,16,200)",
                       (primary,))
        self.assertFalse(rate_limiter.reserve_model(primary, 100, path=self.db, clock=lambda: 1))
        self.assertTrue(rate_limiter.reserve_model(primary, 100, path=self.db, clock=lambda: 86401))
        with open_store(self.db) as db:
            self.assertEqual(db.execute("SELECT calls_used FROM api_usage WHERE utc_date='1970-01-02'").fetchone()[0], 1)
        with patch.object(rate_limiter, "reserve_model", side_effect=[False, True]), \
                patch.object(rate_limiter.requests, "post") as post:
            post.return_value.status_code = 200
            _, model = rate_limiter.call_model("code_3d", "test", {})
            self.assertEqual(model, rate_limiter.MODEL_POOLS["code_3d"][1])

    def test_default_script_waits_and_retries_without_switching_models(self):
        busy = Mock(status_code=503, headers={})
        cooldown = Mock(status_code=503, headers={"Retry-After": "240"})
        accepted = Mock(status_code=200)
        with patch.object(rate_limiter, "reserve_model", return_value=True) as reserve, \
                patch.object(rate_limiter.time, "sleep") as sleep, \
                patch.object(rate_limiter.requests, "post",
                             side_effect=[busy, busy, busy, cooldown, accepted]):
            response, model = rate_limiter.call_model("script_default", "test", {})
        self.assertIs(response, accepted)
        self.assertEqual(model, "gemini-3.5-flash-lite")
        self.assertEqual([call.args[0] for call in reserve.call_args_list], [model] * 5)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [30, 60, 120, 240])

    def test_script_waits_for_hydrogen_and_reserves_the_retry(self):
        limited = Mock(status_code=429, headers={"Retry-After": "75"})
        accepted = Mock(status_code=200)
        with patch.object(rate_limiter, "reserve_model", return_value=True) as reserve, \
                patch.object(rate_limiter.time, "sleep") as sleep, \
                patch.object(rate_limiter.requests, "post", side_effect=[limited, limited, accepted]):
            response, model = rate_limiter.call_model("script", "test", {})
        self.assertIs(response, accepted)
        self.assertEqual(model, "gemini-4-hydrogen")
        self.assertEqual([call.args[0] for call in reserve.call_args_list],
                         ["gemini-helium", "gemini-4-hydrogen", "gemini-4-hydrogen"])
        sleep.assert_called_once_with(75)

    def test_script_retries_hydrogen_overload_before_fallback(self):
        overloaded = Mock(status_code=503, headers={})
        accepted = Mock(status_code=200)
        with patch.object(rate_limiter, "reserve_model", return_value=True) as reserve, \
                patch.object(rate_limiter.time, "sleep") as sleep, \
                patch.object(rate_limiter.requests, "post", side_effect=[overloaded, overloaded, accepted]):
            response, model = rate_limiter.call_model("script", "test", {})
        self.assertIs(response, accepted)
        self.assertEqual(model, "gemini-4-hydrogen")
        self.assertEqual([call.args[0] for call in reserve.call_args_list],
                         ["gemini-helium", "gemini-4-hydrogen", "gemini-4-hydrogen"])
        sleep.assert_called_once_with(30)

    def test_script_falls_back_to_flash_after_five_hydrogen_attempts(self):
        overloaded = Mock(status_code=503, headers={})
        unavailable = Mock(status_code=404)
        accepted = Mock(status_code=200)
        with patch.object(rate_limiter, "reserve_model", return_value=True) as reserve, \
                patch.object(rate_limiter.time, "sleep") as sleep, \
                patch.object(rate_limiter.requests, "post",
                             side_effect=[overloaded] * 6 + [unavailable, accepted]):
            response, model = rate_limiter.call_model("script", "test", {})
        self.assertIs(response, accepted)
        self.assertEqual(model, "gemini-3.6-flash")
        self.assertEqual([call.args[0] for call in reserve.call_args_list],
                         ["gemini-helium"] + ["gemini-4-hydrogen"] * 5 + ["gemini-3.8-flash", "gemini-3.6-flash"])
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [30, 45, 60, 90])

    def test_script_narration_starts_with_hydrogen_and_cascades_down_the_lane(self):
        self.assertEqual(
            rate_limiter.MODEL_POOLS["script_narration"][:5],
            ("gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"),
        )
        self.assertNotIn("gemini-3.5-flash-lite", rate_limiter.MODEL_POOLS["script"])
        self.assertNotIn("gemini-2.5-flash", rate_limiter.MODEL_POOLS["code_3d"])
        unavailable = Mock(status_code=503, headers={})
        accepted = Mock(status_code=200)
        with patch.object(rate_limiter, "reserve_model", return_value=True) as reserve, \
                patch.object(rate_limiter.requests, "post",
                             side_effect=[unavailable, unavailable, unavailable, unavailable, accepted]):
            response, model = rate_limiter.call_model("script_narration", "test", {})
        self.assertIs(response, accepted)
        self.assertEqual(model, "gemini-3.5-flash-lite")
        self.assertEqual([call.args[0] for call in reserve.call_args_list], [
            "gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite",
        ])

    def test_discovery_budget_cascades_past_hydrogen_and_38_to_flash_lite(self):
        now = [0.0]
        def sleep(delay):
            now[0] += delay
        budget = rate_limiter.DiscoveryGeminiBudget(clock=lambda: now[0], sleep=sleep)
        accepted = Mock(status_code=200)
        pool = rate_limiter.MODEL_POOLS["script_narration"]
        sender = Mock(side_effect=[
            rate_limiter.requests.ReadTimeout,
            rate_limiter.requests.ReadTimeout,
            Mock(status_code=503), Mock(status_code=503),
            Mock(status_code=503), Mock(status_code=503),
            accepted,
        ])
        with patch.object(rate_limiter, "reserve_model", return_value=True):
            result = budget.request("script", pool, sender, 100, timeout=22)
        self.assertEqual(result, (accepted, "gemini-3.5-flash-lite"))
        self.assertEqual([call.args[0] for call in sender.call_args_list], [
            "gemini-helium",
            "gemini-4-hydrogen",
            "gemini-3.8-flash", "gemini-3.8-flash",
            "gemini-3.6-flash", "gemini-3.6-flash",
            "gemini-3.5-flash-lite",
        ])
    def test_code_3d_external_backup_triggers_when_gemini_pool_exhausted(self):
        self.assertIn("gemini-3.5-flash-lite", rate_limiter.MODEL_POOLS["workhorse"])
        self.assertIn("gemini-3.8-flash", rate_limiter.MODEL_POOLS["code_3d"])
        self.assertIn("gemini-3.6-flash", rate_limiter.MODEL_POOLS["code_3d"])
        with patch.object(rate_limiter, "reserve_model", return_value=False), \
                patch.object(rate_limiter, "secret", side_effect=lambda k: "zai-key" if k == "ZAI_API_KEY" else ""), \
                patch.object(rate_limiter.requests, "post") as post:
            post.return_value.ok = True
            post.return_value.json.return_value = {"choices": [{"message": {"content": "{\"ok\":true}"}}]}
            resp, model = rate_limiter.call_model("code_3d", "test", {"contents": [{"parts": [{"text": "hi"}]}]})
            self.assertEqual(model, "zai:glm-4.7-flash")
            self.assertEqual(resp.json()["candidates"][0]["content"]["parts"][0]["text"], '{"ok":true}')

    def test_minute_token_window_delays_even_below_rpm(self):
        model = "gemma-4-31b-it"
        now = [200.0]
        def clock():
            return now[0]
        def sleep(delay):
            now[0] += delay
        with open_store(self.db) as db:
            db.execute("INSERT INTO api_usage_events VALUES (?,?,?)", (model, 170, 10_000))
        self.assertTrue(rate_limiter.reserve_model(model, 3000, path=self.db, clock=clock, sleep=sleep))
        self.assertGreaterEqual(now[0], 230)

    def test_partial_confirmation_is_retained_and_retry_only_verifies_existing_id(self):
        with ExitStack() as stack:
            stack.enter_context(patch.object(publish_lock, "TMP_RUNS", self.root / "runs"))
            stack.enter_context(patch.object(publish_lock, "STATE_DIR", self.root / "state"))
            preserve = stack.enter_context(patch.object(publish_lock, "_preserve"))
            upload = stack.enter_context(patch.object(instagram_publish, "publish_destination",
                                         side_effect=[{"id": "yt-id"}, {"id": "ig-id"}]))
            yt = stack.enter_context(patch.object(youtube, "verify_published", return_value=True))
            ig = stack.enter_context(patch.object(instagram_publish, "verify_published",
                                      side_effect=["", "https://www.instagram.com/reel/test/"]))
            stack.enter_context(patch.object(queue_publish, "qa_gate", return_value={"passed": True}))
            stack.enter_context(patch.object(instagram_publish.shorts, "record_published_history"))
            stack.enter_context(patch.object(instagram_publish.shorts, "record_platform_state"))
            stack.enter_context(patch.object(instagram_publish, "caption", return_value="#shorts"))
            run_id, job = publish_lock.new_run()
            job.mkdir()
            (job / "short.mp4").write_bytes(b"clip")
            publish_lock.register(run_id, "both", database=self.db)
            row = publish_lock.publish_run(run_id, database=self.db)
            self.assertEqual((row["yt_state"], row["ig_state"]), ("published_verified", "uploaded"))
            self.assertTrue(job.exists())
            preserve.assert_not_called()
            row = publish_lock.publish_run(run_id, database=self.db)
            self.assertTrue(row["cleaned_at"])
            self.assertFalse(job.exists())
            self.assertEqual((upload.call_count, yt.call_count, ig.call_count), (2, 1, 2))

    def test_expired_youtube_auth_is_reported_without_losing_retry_state(self):
        with patch.object(publish_lock, "TMP_RUNS", self.root / "runs"), \
                patch.object(publish_lock, "STATE_DIR", self.root / "state"), \
                patch.object(queue_publish, "qa_gate", return_value={"passed": True}), \
                patch.object(instagram_publish, "publish_destination", side_effect=RefreshError("invalid_grant")), \
                patch("builtins.print") as output:
            run_id, job = publish_lock.new_run()
            job.mkdir()
            (job / "short.mp4").write_bytes(b"clip")
            publish_lock.register(run_id, "youtube", database=self.db)
            row = publish_lock.publish_run(run_id, database=self.db)
            self.assertEqual(row["yt_state"], "pending")
            self.assertIn("update the YOUTUBE_TOKEN_JSON GitHub secret", row["last_error"])
            self.assertTrue(any("YouTube authorization" in str(call) for call in output.call_args_list))

    def test_draft_never_auto_cleans_and_private_archive_round_trips(self):
        with patch.object(publish_lock, "TMP_RUNS", self.root / "runs"):
            run_id, job = publish_lock.new_run()
            job.mkdir()
            (job / "short.mp4").write_bytes(b"clip")
            (job / "metadata.json").write_text("{}", encoding="utf-8")
            publish_lock.register(run_id, "draft", database=self.db)
            self.assertFalse(publish_lock.cleanup_if_both_verified(run_id, database=self.db))
            archive = self.root / "backup.zip"
            publish_lock.pack_retry(run_id, archive)
            with patch.object(publish_lock, "TMP_RUNS", self.root / "restored"):
                publish_lock.restore_retry(run_id, archive)
                self.assertEqual((publish_lock.workspace(run_id) / "job" / "short.mp4").read_bytes(), b"clip")
