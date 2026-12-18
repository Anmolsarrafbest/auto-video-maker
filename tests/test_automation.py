from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from google.auth.exceptions import RefreshError

from src.core import notify
from src.media import footage, render, visuals
from src.pipeline import shorts, storyboard
from src.publishing import instagram_publish, queue_publish, youtube
from PIL import Image


class AutomationTests(unittest.TestCase):
    def test_topic_repeat_matches_subject_and_claim(self):
        self.assertEqual(shorts.find_topic_repeat("The Pantone Matching System Invention",
                                                 ["The Pantone Color Matching System"]),
                         "The Pantone Color Matching System")
        self.assertIsNone(shorts.find_topic_repeat("How Cephalopods Change Colors",
                                                  ["The Pantone Color Matching System"]))
        self.assertEqual(shorts.find_topic_repeat(
            {"title": "The Color Catalog", "subject_keywords": ["Pantone"],
             "core_claim": "Pantone numbered ink colors to standardize printing."},
            [{"title": "Why Every Printer Needed a Swatch", "subject_keywords": ["Pantone"],
              "core_claim": "Pantone numbered ink colors to standardize printing."}]),
             "Why Every Printer Needed a Swatch")

    def test_unresolved_editorial_flags_hold_even_when_flag_is_off(self):
        payload = {"title": "Draft", "needs_review": True,
                   "editorial_flags": ["Core claim needs supporting evidence.", "Rights need review."]}
        with TemporaryDirectory(dir=shorts.ROOT) as folder_off:
            job_off = Path(folder_off)
            shorts.save_json(job_off / "metadata.json", payload)
            with (
                patch.dict("os.environ", {"ENABLE_EDITORIAL_GATE": "false"}),
                patch.object(shorts, "record_published_history"),
                patch.object(shorts.analytics_store, "store_path", return_value=job_off / "performance.db"),
                patch.object(shorts, "publish") as youtube_upload,
                patch.object(instagram_publish, "publish_reels") as instagram_upload,
            ):
                result = instagram_publish.publish_batch([job_off], "both", raise_on_incomplete=False)[job_off]
                self.assertEqual([item["status"] for item in result.values()], ["failed", "failed"])
                youtube_upload.assert_not_called()
                instagram_upload.assert_not_called()

        with TemporaryDirectory(dir=shorts.ROOT) as folder_on:
            job_on = Path(folder_on)
            shorts.save_json(job_on / "metadata.json", payload)
            with (
                patch.dict("os.environ", {"ENABLE_EDITORIAL_GATE": "true"}),
                patch.object(shorts, "record_published_history"),
                patch.object(shorts.analytics_store, "store_path", return_value=job_on / "performance.db"),
                patch.object(shorts, "publish") as youtube_upload,
                patch.object(instagram_publish, "publish_reels") as instagram_upload,
            ):
                result = instagram_publish.publish_batch([job_on], "both", raise_on_incomplete=False)[job_on]
                self.assertEqual([item["status"] for item in result.values()], ["failed", "failed"])
                self.assertTrue(all("Rights need review" in item["error"] for item in result.values()))
                youtube_upload.assert_not_called()
                instagram_upload.assert_not_called()

    def test_publish_payload_uses_topic_category_and_an_explicit_reel_cover(self):
        for category, category_id in (("Invention history", "27"), ("Wildlife", "15"), ("Space science", "28")):
            body = youtube.build_upload_body({"title": "Draft", "description": "Source", "category": category},
                                             "private")
            self.assertEqual(body["snippet"]["categoryId"], category_id)
        with patch.object(queue_publish, "editorial_gate"), \
                patch.object(queue_publish, "review_signature", return_value={}), \
                patch.object(instagram_publish, "caption", return_value="Draft"), \
                patch.object(instagram_publish, "request", side_effect=ValueError("fixture captured")) as request:
            with self.assertRaisesRegex(ValueError, "fixture captured"):
                instagram_publish.publish(None, {"account_id": "1"}, Path("fixture"),
                                          {"account_id": "1", "review": {}}, "2026-12-03")
        self.assertEqual(request.call_args.kwargs["data"]["thumb_offset"], "1000")

    def test_instagram_caption_leads_with_topic_and_uses_only_instagram_tags(self):
        meta = {
            "title": "How Aryabhata reached orbit #Shorts #Space",
            "description": "India built the spacecraft. #Viral\n\nSource: https://example.org/page#history\n#YouTubeTag",
            "discovery": {"trend": "Football Finals", "instagram_tags": [
                "#Aryabhata", "#aryabhata", "#Viral", "#ISRO", "#SpaceHistory",
                "#IndianSpaceHistory", "#Satellites", "#SpaceMissions",
            ]},
            "suggested_platform_copy": {"approved": True, "instagram_hook": "Why a Soviet rocket?"},
        }
        with patch.object(shorts, "read_json", return_value=meta):
            caption = instagram_publish.caption(Path("fixture"))
        self.assertTrue(caption.startswith("How Aryabhata reached orbit\n\nWhy a Soviet rocket?"))
        self.assertIn("Source: https://example.org/page#history", caption)
        self.assertEqual(caption.splitlines()[-1], "#Aryabhata #ISRO #SpaceHistory #IndianSpaceHistory #Satellites")
        for tag in ("#FootballFinals", "#Viral", "#YouTubeTag", "#Shorts"):
            self.assertNotIn(tag, caption)

    def test_long_instagram_caption_keeps_attribution(self):
        meta = {"title": "A short history", "description": "A story " * 400 +
                "\nSource: https://example.org/source\nVisual: Creator One https://example.org/one" +
                "\nVisual: Creator Two https://example.org/two" +
                "\nNarration synthesized with Piper, CC BY 4.0.",
                "instagram_tags": ["#History"]}
        with patch.object(shorts, "read_json", return_value=meta):
            result = instagram_publish.caption(Path("fixture"))
        self.assertLessEqual(len(result), 2200)
        self.assertIn("Source: https://example.org/source", result)
        self.assertIn("Creator One https://example.org/one", result)
        self.assertIn("Creator Two https://example.org/two", result)
        self.assertIn("Narration synthesized with Piper, CC BY 4.0.", result)
        self.assertTrue(result.endswith("#History"))

    def test_invalid_instagram_upload_container_is_recreated_once(self):
        with TemporaryDirectory(dir=shorts.ROOT) as folder:
            job = Path(folder)
            (job / "short.mp4").write_bytes(b"video")
            record = {"account_id": "1", "review": {}}
            replies = [{"id": "101"}, ValueError("The ig container is not in the status to upload a video"),
                       {"id": "102"}, {"success": True}, {"status_code": "FINISHED"}, {"id": "103"}]
            def respond(*args, **kwargs):
                reply = replies.pop(0)
                if isinstance(reply, Exception):
                    raise reply
                return reply
            with patch.object(queue_publish, "editorial_gate"), \
                    patch.object(queue_publish, "review_signature", return_value={}), \
                    patch.object(instagram_publish, "caption", return_value="Caption"), \
                    patch.object(instagram_publish, "request", side_effect=respond) as request:
                instagram_publish.publish(Mock(), {"account_id": "1", "token": "test"}, job, record,
                                          "2026-12-18", write_history=False)
            self.assertFalse(replies)
            self.assertEqual(record["container"], "102")
            self.assertEqual(record["media_id"], "103")
            self.assertEqual(sum(call.args[2].endswith("/media") for call in request.call_args_list), 2)

    def test_youtube_refresh_failure_explains_secret_rotation(self):
        with TemporaryDirectory(dir=shorts.ROOT) as folder, \
                patch.object(shorts, "platform_receipt", return_value=None), \
                patch.object(shorts, "record_platform_state"), \
                patch.object(queue_publish, "editorial_gate"), \
                patch.object(shorts, "publish", side_effect=RefreshError("invalid_grant")):
            result = instagram_publish.publish_destination(Path(folder), "youtube", "2026-12-18", 2)
        self.assertEqual(result["status"], "failed")
        self.assertIn("YOUTUBE_TOKEN_JSON GitHub secret", result["error"])

    def test_partial_discovery_persists_youtube_and_retries_instagram_only(self):
        with TemporaryDirectory(dir=shorts.ROOT) as folder:
            root = Path(folder)
            summary = root / "summary.json"
            history_path = root / "history.json"
            history_writer = shorts.record_published_history
            topic = {"id": "discovered-test", "title": "A test story",
                     "source": "https://example.org/source", "core_claim": "The test story has evidence."}
            rejected_topic = {"id": "discovered-rejected", "title": "Rejected story",
                              "editorial_flags": ["Missing source evidence."]}

            def fake_render(topic, provenance, seconds, job, **kwargs):
                shorts.save_json(job / "metadata.json", {"topic_id": topic["id"], "title": topic["title"]})

            def fake_youtube(job, *args, **kwargs):
                shorts.save_json(job / "upload.json", {"video_id": "abcdefghijk", "visibility": "public"})

            with (
                patch.object(shorts, "new_output_batch", return_value=root),
                patch.object(shorts, "discover_topic", side_effect=[rejected_topic, topic]),
                patch.object(shorts.visuals, "verify_claim_evidence", return_value=True),
                patch.object(shorts, "render_job", side_effect=fake_render) as renderer,
                patch.object(shorts, "discovery_avoid_titles", return_value=[]),
                patch.object(shorts, "record_published_history",
                             side_effect=lambda job, **kw: history_writer(job, path=history_path, **kw)),
                patch.object(shorts.analytics_store, "store_path", return_value=root / "performance.db"),
                patch.object(shorts, "publish", side_effect=fake_youtube) as youtube_upload,
                patch.object(instagram_publish, "publish_reels", side_effect=ValueError("Meta unavailable")) as reels,
                patch("src.publishing.queue_publish.qa_gate", return_value={"passed": True, "errors": [], "warnings": []}),
                patch("sys.argv", ["src/pipeline/shorts.py", "discover-batch", "--count", "1", "--platform", "both",
                                   "--no-auto-visuals", "--summary-file", str(summary)]),
            ):
                with self.assertRaisesRegex(ValueError, "YouTube 1/1, Instagram 0/1"):
                    shorts.run_discover_batch(shorts.cli(), [], lambda: {})
                renderer.assert_called_once()
                self.assertEqual(renderer.call_args.args[0]["id"], topic["id"])
                job = next(root.glob("discovered-test-*"))
                self.assertEqual(shorts.platform_receipt(job, "youtube")["platform_id"], "abcdefghijk")
                self.assertEqual(shorts.platform_receipt(job, "instagram")["status"], "failed")
                run = shorts.read_json(summary)
                self.assertEqual(run["published"], 0)
                self.assertIn("Instagram 0/1", notify.format_summary(run, status="failure"))
                (job / "upload.json").unlink()
                reels.side_effect = lambda jobs, day: shorts.save_json(
                    jobs[0] / "instagram.json", {"media_id": "12345"})
                result = instagram_publish.publish_batch([job], "both")[job]
                self.assertEqual(result["instagram"]["status"], "published")
                youtube_upload.assert_called_once()
                self.assertEqual(reels.call_count, 2)

    def test_published_history_dedup_and_merge(self):
        with TemporaryDirectory(dir=shorts.ROOT) as directory:
            root = Path(directory)
            history_path = root / "published_history.json"
            job = root / "discovered-moon-123"
            job.mkdir()
            shorts.save_json(job / "metadata.json", {
                "topic_id": "discovered-moon",
                "title": "Why the Moon drifts away",
                "qa": {"warnings": ["Exported runtime 14s differs from target."]},
            })
            shorts.record_published_history(job, youtube_url="https://youtu.be/abc123", path=history_path)
            shorts.record_published_history(job, instagram_url="https://www.instagram.com/reel/xyz/", path=history_path)

            entries = shorts.load_published_history(history_path)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["title"], "Why the Moon drifts away")
            self.assertEqual(entries[0]["topic_id"], "discovered-moon")
            self.assertEqual(entries[0]["youtube_url"], "https://youtu.be/abc123")
            self.assertEqual(entries[0]["instagram_url"], "https://www.instagram.com/reel/xyz/")
            self.assertEqual(entries[0]["qa_warnings"], ["Exported runtime 14s differs from target."])

            with patch.object(shorts, "completed_jobs", return_value=[]):
                avoid = shorts.discovery_avoid_titles(
                    [{"title": "Why the Moon drifts away"}, {"title": "Saturn rings"}],
                    history_path=history_path,
                )
            self.assertEqual(avoid, ["Why the Moon drifts away", "Saturn rings"])

    def test_youtube_contains_synthetic_media_mapping(self):
        base = {"title": "Test", "description": "Desc", "made_for_kids": False}
        self.assertTrue(youtube.build_upload_body({**base, "synthetic_media": True}, "public")["status"]["containsSyntheticMedia"])
        self.assertFalse(youtube.build_upload_body({**base, "synthetic_media": False}, "public")["status"]["containsSyntheticMedia"])
        self.assertFalse(youtube.build_upload_body(base, "public")["status"]["containsSyntheticMedia"])

    def test_qa_gate_blocks_hard_failures_only(self):
        with TemporaryDirectory(dir=shorts.ROOT) as directory:
            root = Path(directory)
            soft_job = root / "soft-job"
            soft_job.mkdir()
            (soft_job / "short.mp4").write_bytes(b"mp4-bytes")
            shorts.save_json(soft_job / "metadata.json", {
                "qa": {
                    "duration_seconds": 15.0,
                    "integrated_lufs": -14.2,
                    "warnings": ["Exported runtime 15s differs from the 24s target by more than 25%."],
                }
            })
            soft = queue_publish.qa_gate(soft_job)
            self.assertTrue(soft["passed"])
            self.assertEqual(len(soft["warnings"]), 1)

            hard_job = root / "hard-job"
            hard_job.mkdir()
            (hard_job / "short.mp4").write_bytes(b"mp4-bytes")
            shorts.save_json(hard_job / "metadata.json", {
                "qa": {
                    "duration_seconds": 15.0,
                    "integrated_lufs": None,
                    "warnings": ["Visual beat 0 holds for 6.10s (limit 5.0s)."],
                }
            })
            hard = queue_publish.qa_gate(hard_job)
            self.assertFalse(hard["passed"])
            self.assertGreaterEqual(len(hard["errors"]), 2)

    def test_instagram_token_expiry_warnings(self):
        now = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
        with patch.object(instagram_publish, "secret", return_value="2026-12-02"):
            warn = instagram_publish.check_token_expiry(now=now)
        self.assertIn("expires in", warn)

        with patch.object(instagram_publish, "secret", return_value="2027-01-15"):
            self.assertIsNone(instagram_publish.check_token_expiry(now=now))

        future_ts = int((now + timedelta(days=3)).timestamp())
        mock_resp = Mock(ok=True)
        mock_resp.json.return_value = {"data": {"expires_at": future_ts}}
        with patch.object(instagram_publish, "secret", side_effect=lambda name: "" if name == "INSTAGRAM_TOKEN_EXPIRES_AT" else "tok"), \
                patch.object(instagram_publish.shorts.requests, "get", return_value=mock_resp):
            warn = instagram_publish.check_token_expiry(now=now)
        self.assertIn("expires in 3 day(s)", warn)

    def test_notify_formatter_and_silent_noop(self):
        msg = notify.format_summary(
            {
                "attempted": 2,
                "completed_renders": 2,
                "published": 1,
                "items": [
                    {
                        "title": "Wombat Cubes",
                        "youtube_url": "https://youtu.be/111",
                        "instagram_url": "https://instagram.com/reel/222",
                        "qa_warnings": ["Loudness -16.5 LUFS"],
                    },
                    {
                        "title": "Broken Short",
                        "qa_skipped": True,
                        "error": "Rendered video file is missing or empty.",
                    },
                ],
            },
            status="success",
            token_warnings=["Instagram token expires in 4 day(s)."],
            run_url="https://github.com/example/runs/1",
        )
        self.assertIn("Auto Video Maker (SUCCESS)", msg)
        self.assertIn("https://youtu.be/111", msg)
        self.assertIn("QA skipped:", msg)
        self.assertIn("Token warning: Instagram token expires in 4 day(s).", msg)

        with patch.object(notify, "secret", return_value=""), patch.object(notify.requests, "post") as post:
            self.assertEqual(notify.send_notifications(msg), [])
        post.assert_not_called()

        ok_resp = Mock()
        ok_resp.raise_for_status = Mock()
        with patch.object(notify, "secret", return_value=""), patch.object(notify.requests, "post", return_value=ok_resp) as post:
            sent = notify.send_notifications(msg, discord_url="https://discord.example/hook", telegram_token="bot1", telegram_chat_id="99")
        self.assertEqual(sent, ["discord", "telegram"])
        self.assertEqual(post.call_count, 2)

    def test_ntfy_priority_actions_and_unset_skip(self):
        with patch.object(notify, "secret", return_value=""), patch.object(notify.requests, "post") as post:
            sent = notify.notify_run(
                status="success",
                summary={"attempted": 1, "completed_renders": 1, "published": 1, "items": [
                    {"title": "Wombat Cubes", "youtube_url": "https://youtu.be/abc"}
                ]},
                run_url="https://github.com/org/repo/actions/runs/42",
            )
        self.assertEqual(sent, [])
        post.assert_not_called()

        ok_resp = Mock()
        ok_resp.raise_for_status = Mock()
        with patch.object(notify, "secret", side_effect=lambda name: "my-secret-topic" if name == "NTFY_TOPIC" else ""), \
                patch.object(notify.requests, "post", return_value=ok_resp) as post:
            sent = notify.notify_run(
                status="success",
                summary={"attempted": 2, "completed_renders": 2, "published": 2, "items": [
                    {"title": "Wombat Cubes", "youtube_url": "https://youtu.be/abc"}
                ]},
                run_url="https://github.com/org/repo/actions/runs/42",
            )
        self.assertEqual(sent, ["ntfy"])
        url, kwargs = post.call_args.args[0], post.call_args.kwargs
        self.assertEqual(url, "https://ntfy.sh/my-secret-topic")
        self.assertEqual(kwargs["headers"]["Priority"], "3")
        self.assertEqual(kwargs["headers"]["Title"], "Auto Video Maker: 2 video(s) uploaded")
        self.assertEqual(kwargs["headers"]["Tags"], "white_check_mark,clapper")
        self.assertEqual(kwargs["headers"]["Actions"], "view, Open Video, https://youtu.be/abc, clear=true")

        with patch.object(notify, "secret", side_effect=lambda name: "my-secret-topic" if name == "NTFY_TOPIC" else ""), \
                patch.object(notify.requests, "post", return_value=ok_resp) as post:
            notify.notify_run(
                status="failure",
                summary={"attempted": 1, "completed_renders": 0, "published": 0, "items": [
                    {"title": "Broken", "qa_skipped": True, "error": "Missing audio"}
                ]},
                run_url="https://github.com/org/repo/actions/runs/99",
            )
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["headers"]["Priority"], "5")
        self.assertEqual(kwargs["headers"]["Title"], "Auto Video Maker: Run Failed")
        self.assertEqual(kwargs["headers"]["Tags"], "rotating_light,warning")
        self.assertEqual(kwargs["headers"]["Actions"], "view, Open Run Logs, https://github.com/org/repo/actions/runs/99, clear=true")

        summary, summary_text = notify._resolve_summary_input("Uploaded 1 draft cleanly")
        self.assertEqual(summary, {})
        self.assertEqual(summary_text, "Uploaded 1 draft cleanly")

    def test_discovery_locks_the_script_before_planning_beats(self):
        prompt = (shorts.ROOT / "prompts" / "script_v2.md").read_text(encoding="utf-8")
        hook, explanation = prompt.split("\n\n")[4:6]
        short_explanation = explanation.split(" He won a Nobel Prize")[0]
        body = {
            "title": "How bees share directions", "category": "Animal behavior",
            "hook": hook, "explanation": explanation,
            "opening_label": "Bee dance", "payoff_label": "Just a dance",
            "instagram_tags": ["#Bees"], "subject_keywords": ["bee"], "icon_query": "bee",
            "visual_profile": "living", "real_event": True, "event_year": "1973", "core_claim": "She just found fresh flowers far away.",
            "evidence_excerpt": "She just found fresh flowers far away.",
        }
        source = {"title": "Bee dance", "url": "https://example.org/bees", "kind": "primary",
                  "text": f"{hook} {explanation} The field observations came from research at the hive in 1973."}
        pitch = {"topic": "Bee dance", "angle": "How a bee gives directions", "category": "Animal behavior", "trend": "Bee research",
                 "source_search_query": "honey bee dance"}
        words = (hook + " " + explanation).split()
        for case in ("normal", "revised", "manual_review"):
            final_explanation = short_explanation if case == "manual_review" else explanation
            beats = [{"beat_id": window["beat_id"], "anchor_text": window["anchor_text"],
                      "visual_type": "stock_video", "search_query": f"bee {detail}",
                      **({"callout_stat": "fresh flowers"} if not window["beat_id"] else {})}
                     for detail, window in zip("dance hive wings pollen flower trail antennae flight food".split(),
                                               shorts.discovery_beat_windows([hook, final_explanation], 9))]
            answers = [pitch, body]
            if case != "normal":
                answers[-1] = {**body, "explanation": short_explanation}
                answers.append({"hook": hook, "explanation": final_explanation, "core_claim": body["core_claim"],
                                "source": "https://example.org/wrong"})
            if case == "revised":
                answers.append({"beats": [{**beats[0], "anchor_text": "look at"}, *beats[1:]]})
            answers.append({"beats": beats})
            responses = [Mock(ok=True, status_code=200, **{
                "json.return_value": {"candidates": [{"content": {"parts": [{"text": json.dumps(answer)}]}}]},
            }) for answer in answers]
            sent = []
            with patch.object(shorts, "secret", return_value="test-key"), \
                    patch.object(shorts.research, "find_source", return_value=source), \
                    patch.object(shorts.rate_limiter, "reserve_model", return_value=True), \
                    patch.object(shorts.requests, "post", side_effect=responses) as post:
                topic = shorts.discover_topic(52, {"US": ["Bee research"]}, [], requests_sent=sent, managed=True)
            self.assertEqual(len(words), 115)
            self.assertEqual(topic["beats"], [hook, final_explanation])
            self.assertEqual(post.call_count, len(answers))
            self.assertIn("gemini-3.5-flash-lite", post.call_args_list[0].args[0])
            self.assertIn("gemini-4-hydrogen", post.call_args_list[1].args[0])
            self.assertIn("gemini-3.5-flash-lite", post.call_args_list[-1].args[0])
            self.assertEqual([sent[i]["generationConfig"]["temperature"] for i in (0, 1, -1)], [.4, .7, .15])
            script_context = json.loads(sent[1]["contents"][0]["parts"][0]["text"].rsplit("\n", 1)[1])
            self.assertEqual(set(script_context), {"topic", "angle", "trend", "source_text"})
            self.assertEqual(topic["prompt_version"], "v2")
            self.assertIn(source["text"], sent[1]["contents"][0]["parts"][0]["text"])
            self.assertIn(final_explanation, sent[-1]["contents"][0]["parts"][0]["text"])
            self.assertEqual(topic["source"], source["url"])
            self.assertEqual(topic["discovery"]["event_year"], "1973")
            self.assertEqual(topic["discovery"]["trend"], "Bee research")
            self.assertEqual(bool(topic["editorial_flags"]), case == "manual_review")
            self.assertEqual("revision" in topic["gemini_exchange"], case != "normal")
            if case == "revised":
                self.assertIn("violations", sent[2]["contents"][0]["parts"][0]["text"])
                self.assertEqual(sent[2]["generationConfig"]["responseSchema"]["required"],
                                 ["hook", "explanation", "core_claim"])
                self.assertIn("Correct the storyboard only", sent[-1]["contents"][0]["parts"][0]["text"])

    def test_discovery_rejects_a_long_tail_without_an_anchor(self):
        with self.assertRaisesRegex(ValueError, "at most 16"):
            shorts.validate_discovery_anchors(
                [{"anchor_text": "Look here."}, {"anchor_text": "the long"}],
                ["Look here.", "the long tail has far more than fourteen spoken words with no other visual cue at all"],
            )

    def test_off_target_narration_requires_approval_even_with_editorial_gate_off(self):
        with TemporaryDirectory(dir=shorts.ROOT) as folder:
            job = Path(folder)
            (job / "short.mp4").write_bytes(b"fixture")
            shorts.save_json(job / "metadata.json", {"needs_review": True, "production": {"production_revision": 2},
                             "discovery": {"narration_length_review": True},
                             "editorial_flags": ["Narration still too short."],
                             "qa": {"duration_seconds": 48, "integrated_lufs": -14}})
            with patch.dict("os.environ", {"ENABLE_EDITORIAL_GATE": "false"}):
                with self.assertRaisesRegex(ValueError, "Narration still too short"):
                    queue_publish.editorial_gate(job)
                self.assertFalse(queue_publish.qa_gate(job)["passed"])
                shorts.save_json(job / "review.json", queue_publish.review_signature(job))
                queue_publish.editorial_gate(job)
                self.assertTrue(queue_publish.qa_gate(job)["passed"])

    def test_audio_driven_render_job_and_post_tts_85s_trim(self):
        with TemporaryDirectory(dir=shorts.ROOT) as directory:
            root = Path(directory)
            voices_dir = root / "voices"
            voices_dir.mkdir()
            (voices_dir / "en_US-lessac-medium.onnx").write_bytes(b"stub")
            topic = {
                "id": "discovered-audio-test", "title": "Dynamic duration", "category": "Physics",
                "format": "story", "opening": "statement", "scene": "discovery", "color": "#91DFDA",
                "beats": [
                    "Watch this pendulum.",
                    "First sentence moves slowly across the room. Second sentence extends far beyond eighty five seconds.",
                ],
                "source": "https://example.org/pendulum", "aliases": [],
                "labels": ["Pendulum", "Gravity"],
                "discovery": {
                    "trend": "", "instagram_tags": [], "icon_query": "clock", "real_event": False, "event_year": "",
                    "beats": [
                        {"beat_id": 0, "anchor_text": "Watch this pendulum", "visual_type": "callout_card", "search_query": "pendulum swing"},
                        {"beat_id": 1, "anchor_text": "First sentence moves", "visual_type": "stock_video", "search_query": "metal pendulum"},
                        {"beat_id": 2, "anchor_text": "Second sentence extends", "visual_type": "stock_video", "search_query": "clock pendulum"},
                    ],
                },
            }
            def create_fake_encode(t, beats, timings, secs, wav, mp4, *a, **kw):
                mp4.write_bytes(b"mp4")
                (wav.parent / "captions.ass").write_text("", encoding="utf-8")
                return {
                    "visual_credits": [], "visual_timeline": [], "caption_timing": "estimated", "diagram_renderer": "pillow",
                }

            with patch.object(shorts, "VOICE_DIR", voices_dir), \
                    patch.object(shorts, "encode", side_effect=create_fake_encode), \
                    patch.object(shorts, "narration", return_value=[(0.14, 2.0), (2.25, 36.4)]), \
                    patch("src.publishing.queue_publish.inspect_draft", return_value={"duration_seconds": 39.0, "integrated_lufs": -14.0, "warnings": []}), \
                    patch("src.media.visuals.selected_storyboard", return_value=({}, None)):
                job1 = root / "job1"
                shorts.render_job(topic, "Discovery", None, job1)
                meta1 = shorts.read_json(job1 / "metadata.json")
                self.assertEqual(meta1["duration_seconds"], 39)
                self.assertIsNone(meta1["target_duration_seconds"])

            long_tts = [(0.14, 2.0), (2.25, 58.0), (58.2, 90.5)]
            short_tts = [(0.14, 2.0), (2.25, 58.0)]
            with patch.object(shorts, "VOICE_DIR", voices_dir), \
                    patch.object(shorts, "encode", side_effect=create_fake_encode), \
                    patch.object(shorts, "narration", side_effect=[long_tts, short_tts]), \
                    patch("src.publishing.queue_publish.inspect_draft", return_value={"duration_seconds": 60.0, "integrated_lufs": -14.0, "warnings": []}), \
                    patch("src.media.visuals.selected_storyboard", return_value=({}, None)):
                job2 = root / "job2"
                shorts.render_job(topic, "Discovery", None, job2)
                meta2 = shorts.read_json(job2 / "metadata.json")
                self.assertEqual(meta2["duration_seconds"], 60)
                self.assertTrue(any("85s" in w for w in meta2["qa"]["warnings"]))
                self.assertEqual(len(meta2["discovery"]["beats"]), 2)

    def test_qa_gate_allows_audio_driven_48s_and_blocks_over_85s(self):
        with TemporaryDirectory(dir=shorts.ROOT) as directory:
            root = Path(directory)
            ok_job = root / "discovered-dynamic"
            ok_job.mkdir()
            (ok_job / "short.mp4").write_bytes(b"mp4")
            meta = {"topic_id": "discovered-dynamic", "target_duration_seconds": None, "visual_timeline": []}
            with patch("src.publishing.queue_publish.subprocess.run", return_value=Mock(stderr="  Duration: 00:00:48.00, start: 0\n Summary:\n     I: -14.0 LUFS\n")):
                qa = queue_publish.inspect_draft(ok_job / "short.mp4", meta)
            self.assertEqual(qa["warnings"], [])
            shorts.save_json(ok_job / "metadata.json", {**meta, "qa": qa})
            self.assertTrue(queue_publish.qa_gate(ok_job)["passed"])

            over_job = root / "discovered-too-long"
            over_job.mkdir()
            (over_job / "short.mp4").write_bytes(b"mp4")
            shorts.save_json(over_job / "metadata.json", {
                "qa": {"duration_seconds": 87.0, "integrated_lufs": -14.0, "warnings": []}
            })
            self.assertFalse(queue_publish.qa_gate(over_job)["passed"])

    def test_discovery_replaces_idea_when_render_lacks_visual_coverage(self):
        first = {"id": "first-option", "title": "First idea"}
        second = {"id": "next-option", "title": "Next idea"}
        with TemporaryDirectory(dir=shorts.ROOT) as folder, \
                patch.object(shorts, "new_output_batch", return_value=Path(folder)), \
                patch.object(shorts, "discovery_avoid_titles", return_value=[]), \
                patch.object(shorts.analytics_engine, "get_generation_guidance", return_value={}), \
                patch.object(shorts.visuals, "cache_storyboard"), \
                patch.object(shorts, "discovery_treatment", side_effect=lambda topic, _: topic), \
                patch.object(shorts, "discover_topic", side_effect=[first, second]) as discover, \
                patch.object(shorts, "render_job", side_effect=[
                    shorts.DiscoveryVisualCoverageError("Missing footage"), None,
                ]) as render, \
                patch("src.publishing.queue_publish.qa_gate", return_value={"passed": True, "errors": [], "warnings": []}), \
                patch("sys.argv", ["shorts.py", "discover-batch", "--count", "1", "--platform", "draft"]):
            shorts.run_discover_batch(shorts.cli(), [], lambda: {})
        self.assertEqual(discover.call_args_list[1].args[2], [first])
        self.assertEqual(render.call_count, 2)
        self.assertTrue(render.call_args.kwargs["require_visual_coverage"])

    def test_managed_discovery_passes_threejs_once(self):
        with TemporaryDirectory(dir=shorts.ROOT) as directory, \
                patch.object(shorts, "new_output_batch", return_value=Path(directory)), \
                patch.object(shorts, "discovery_avoid_titles", return_value=[]), \
                patch.object(shorts.analytics_engine, "get_generation_guidance", return_value={}), \
                patch.object(shorts, "discover_topic", side_effect=RuntimeError("Reached discovery")) as discover, \
                patch("sys.argv", ["shorts.py", "discover-batch", "--platform", "draft", "--offline",
                                   "--threejs-mode", "ephemeral"]):
            with self.assertRaisesRegex(ValueError, "No discovery Shorts were rendered"):
                shorts.run_discover_batch(shorts.cli(), [], lambda: {})
        discover.assert_called_once()
        self.assertTrue(discover.call_args.kwargs["use_threejs"])
        self.assertTrue(discover.call_args.kwargs["managed"])

    def test_unexpected_slot_failure_is_logged_and_next_slot_is_rendered(self):
        topic = {"id": "next-topic", "title": "Bee flight"}
        with TemporaryDirectory(dir=shorts.ROOT) as directory, \
                patch.object(shorts, "new_output_batch", return_value=Path(directory)), \
                patch.object(shorts, "discovery_avoid_titles", return_value=[]), \
                patch.object(shorts.analytics_engine, "get_generation_guidance", return_value={}), \
                patch.object(shorts, "discover_topic", side_effect=[RuntimeError("first slot crash"), topic]), \
                patch.object(shorts, "discovery_treatment", return_value=topic), \
                patch.object(shorts, "render_job") as render, \
                patch.object(notify, "notify_discovery_slot") as alert, \
                patch.object(queue_publish, "qa_gate", return_value={"passed": True, "warnings": []}), \
                patch("sys.argv", ["shorts.py", "discover-batch", "--count", "2", "--platform", "draft",
                                   "--offline", "--delay-seconds", "0"]):
            shorts.run_discover_batch(shorts.cli(), [], lambda: {})
            summary = shorts.read_json(Path(directory) / "run_summary.json")
        self.assertEqual(summary["completed_renders"], 1)
        self.assertIn("RuntimeError: first slot crash", summary["items"][0]["traceback_snippet"])
        alert.assert_called_once()
        render.assert_called_once()

    def test_generate_discover_uses_the_batch_entrypoint(self):
        with patch.object(shorts, "run_discover_batch") as batch, \
                patch.object(shorts, "completed_jobs", return_value=[]), \
                patch("sys.argv", ["shorts.py", "generate", "--discover", "--count", "2", "--publish-both"]):
            shorts.run(shorts.cli())
        self.assertEqual(batch.call_args.args[0].platform, "both")
        self.assertEqual(batch.call_args.args[0].count, 2)
        self.assertEqual(batch.call_args.args[0].delay_seconds, 0)

    def test_discover_batch_runs_audio_driven_without_preset_seconds(self):
        seen_seconds = []

        def fake_discover(seconds, *a, **kw):
            seen_seconds.append(seconds)
            return {
                "id": f"discovered-slot-{len(seen_seconds)}", "title": f"Topic {len(seen_seconds)}",
                "category": "Physics", "format": "story", "opening": "statement", "scene": "discovery",
                "color": "#91DFDA", "beats": ["Hook line.", "Answer line."], "source": "https://example.org/p",
                "aliases": [], "labels": ["Hook", "Answer"],
                "discovery": {"trend": "", "instagram_tags": [], "beats": [], "icon_query": "atom", "real_event": False, "event_year": ""},
            }

        with TemporaryDirectory(dir=shorts.ROOT) as directory, \
                patch.object(shorts, "new_output_batch", return_value=Path(directory)), \
                patch.object(shorts, "discover_topic", side_effect=fake_discover), \
                patch.object(shorts, "discovery_treatment", side_effect=lambda t, s: t), \
                patch.object(shorts, "render_job") as render_mock, \
                patch.object(shorts.visuals, "cache_storyboard"), \
                patch.object(shorts, "completed_jobs", return_value=[]), \
                patch.object(shorts, "load_published_history", return_value=[]), \
                patch("src.publishing.queue_publish.qa_gate", return_value={"passed": True, "errors": [], "warnings": []}), \
                patch("sys.argv", ["src/pipeline/shorts.py", "discover-batch", "--count", "2", "--platform", "draft", "--delay-seconds", "0"]):
            parsed = shorts.cli()
            shorts.run_discover_batch(parsed, [], lambda: {})
        self.assertEqual(seen_seconds, [None, None])
        self.assertEqual([call.args[2] for call in render_mock.call_args_list], [None, None])

    def test_render_full_bleed_videos_and_uncropped_photos_vs_inset_diagram(self):
        topic = {
            "id": "visual-fullbleed", "title": "Blue light", "color": "#8DE8F7", "category": "Physics",
            "format": "story", "opening": "statement", "scene": "discovery",
            "discovery": {"beats": []}, "discovery_style": "field-notes", "labels": ["Blue light", "Scattering"],
        }
        beats = ["Watch closely.", "Blue light scatters across the sky."]
        timings = [(0, 1), (1, 4)]
        timeline = [
            {"beat_id": 0, "anchor_text": "Watch closely", "search_query": "sky clip", "visual_type": "stock_video", "part": 0, "start_time": 0, "end_time": 1},
            {"beat_id": 1, "anchor_text": "Blue light", "search_query": "sky photo one", "visual_type": "stock_video", "part": 0, "start_time": 1, "end_time": 2},
            {"beat_id": 2, "anchor_text": "scatters across", "search_query": "sky photo two", "visual_type": "stock_video", "part": 0, "start_time": 2, "end_time": 3},
            {"beat_id": 3, "anchor_text": "the sky", "search_query": "scatter chart", "visual_type": "diagram", "diagram": {"template": "process", "title": "Scatter", "items": [{"label": "A"}, {"label": "B"}]}, "part": 0, "start_time": 3, "end_time": 4},
        ]
        landscape_video = {"kind": "video", "images": [Image.new("RGB", (1920, 1080), (200, 120, 40))], "portrait": False, "path": Path("v.mp4")}
        photo1 = {"kind": "image", "images": [Image.new("RGB", (1920, 1080), (40, 160, 220))], "portrait": False, "path": Path("p1.jpg")}
        photo2 = {"kind": "image", "images": [Image.new("RGB", (1920, 1080), (80, 200, 140))], "portrait": False, "path": Path("p2.jpg")}
        diagram_frame = (Image.new("RGB", (1080, 608), (240, 240, 240)),)
        assets = {0: landscape_video, 1: photo1, 2: photo2}

        with patch("src.media.render.FPS", 4):
            out = list(render.frames(
                topic, beats, timings, 4, visual_timeline=timeline,
                storyboard=assets, load_visual=lambda k: assets[k], load_diagram=lambda _: diagram_frame,
            ))
        self.assertEqual([t["rendered_as"] for t in timeline], ["video", "image", "image", "diagram"])
        self.assertTrue(timeline[0]["full_bleed"])
        self.assertEqual(timeline[1]["photo_framing"], "contain")
        self.assertEqual(timeline[2]["photo_framing"], "contain")
        self.assertNotIn("full_bleed", timeline[3])
        # Full-bleed edges at frame left/right fill 1080x1920 without blurred/dark inset borders
        self.assertGreater(out[1].getpixel((5, 900))[0], 120)
        self.assertGreater(out[6].getpixel((5, 900))[2], 120)
        self.assertGreater(out[10].getpixel((5, 900))[1], 120)

        # Verify footage.decode_frames builds exact 1080:1920 full-bleed filter
        proc = Mock()
        proc.stdout.read.side_effect = [b""]
        proc.wait.return_value = 0
        cm = Mock(__enter__=Mock(return_value=proc), __exit__=Mock(return_value=False))
        with patch.object(footage.subprocess, "Popen", return_value=cm) as popen:
            footage.decode_frames("ffmpeg", "clip.mp4", 30, full_bleed=True)
        cmd = popen.call_args.args[0]
        self.assertIn("scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920", " ".join(cmd))

    def test_multi_image_fallback_fills_beats_instead_of_looping_one_video(self):
        beats = [
            {"beat_id": i, "anchor_text": f"word {i}", "visual_type": "stock_video", "search_query": f"sloth tree {i}"}
            for i in range(5)
        ]
        topic = {
            "id": "sloth-multi", "title": "Why sloths move slowly", "category": "Nature",
            "beats": ["Hook line.", "Explanation line."],
            "discovery": {"subject_keywords": ["sloth", "rainforest"], "beats": beats},
        }
        one_video = {"id": "v1", "kind": "video", "title": "Sloth climbing", "keywords": "sloth tree", "source": "https://ex/v1", "credit": "c"}
        photos = [
            {"id": f"p{i}", "kind": "image", "title": f"Sloth photo {i}", "keywords": "sloth rainforest", "source": f"https://ex/p{i}", "credit": "c"}
            for i in range(1, 6)
        ]

        def fake_rank(query, providers, *, media_type=None, **kw):
            if media_type == "video":
                return [one_video] if query == "sloth tree 0" else []
            return photos

        def fake_cache(_tid, record):
            return {"file": f"{record['id']}.mp4" if record["kind"] == "video" else f"{record['id']}.jpg", **record}

        with TemporaryDirectory(dir=shorts.ROOT) as directory:
            root = Path(directory)
            with patch.object(visuals, "CACHE", root), patch.object(visuals, "secret", return_value=""), \
                    patch.object(visuals, "pexels_enabled", return_value=False), \
                    patch.object(visuals, "ranked_matches", side_effect=fake_rank), \
                    patch.object(visuals, "cloudflare_credentials", return_value=None), \
                    patch.object(visuals, "select_relevant_candidates", return_value={0: 0}), \
                    patch.object(visuals, "cache", side_effect=fake_cache), \
                    patch.object(visuals, "cache_icon", return_value=None):
                visuals.cache_storyboard(topic)
                manifest = visuals.read_manifest("sloth-multi")
        assigned = [b["asset"] for b in manifest["beats"]]
        self.assertEqual(assigned[0]["kind"], "video")
        self.assertEqual([a["kind"] for a in assigned[1:]], ["image", "image", "image", "image"])
        self.assertEqual(len({a["source"] for a in assigned}), 5)

    def test_storyboard_caps_beat_duration_at_5_5_seconds(self):
        words = " ".join(f"word{i}" for i in range(1, 78))
        narration_lines = ["Start hook here.", words + "."]
        sparse_beats = [
            {"beat_id": 0, "anchor_text": "Start hook", "visual_type": "stock_video", "search_query": "sloth branch"},
            {"beat_id": 1, "anchor_text": "word1 word2", "visual_type": "stock_video", "search_query": "sloth climbing"},
        ]
        expanded = storyboard.split_sparse_beats(sparse_beats, narration_lines, 36.0, subject_keywords=["sloth"])
        self.assertGreaterEqual(len(expanded), 6)
        validated = storyboard.validate_visual_beats(expanded, narration_lines, 36)
        plan = [("hook", narration_lines[0], .14), ("answer", narration_lines[1], .25)]
        timings = [(.14, 2.0), (2.25, 34.0)]
        from src.media.hindi_captions import build_word_timeline
        with patch("src.media.hindi_captions.recognized_words", return_value=[]):
            word_lines, _ = build_word_timeline(Path("unused.wav"), "en", plan, timings)
        timeline = storyboard.resolve_visual_timeline({"discovery": {"beats": validated}}, word_lines, plan, timings, 36)
        for segment in timeline:
            self.assertLessEqual(segment["end_time"] - segment["start_time"], 5.5 + 1e-8)

    def test_off_topic_human_eye_rejected_for_sloth_subject(self):
        bad_clip = {"id": "eye", "kind": "video", "title": "Human eye iris closeup", "keywords": "woman face portrait", "width": 1920, "height": 1080}
        good_clip = {"id": "sloth", "kind": "video", "title": "Sloth resting in rainforest canopy", "keywords": "sloth wildlife eye", "width": 1080, "height": 1920}
        with patch.object(visuals, "candidates", return_value=[bad_clip, good_clip]):
            matches = visuals.ranked_matches(
                "sloth eye", ["pixabay"], strict=False,
                subject_keywords=["sloth", "rainforest"], title="How sloths see the rainforest", category="Nature",
            )
        self.assertEqual(matches, [good_clip])
        anchored = shorts.normalize_discovery_beats(
            [{"beat_id": 0, "anchor_text": "Look close", "visual_type": "stock_video", "search_query": "eye vision", "fallback_video_query": "eye"}],
            "How sloths see", "Nature", subject_keywords=["sloth", "rainforest"],
        )
        self.assertIn("sloth", anchored[0]["search_query"].casefold())
        self.assertIn("sloth", anchored[0]["fallback_video_query"].casefold())

    def test_youtube_title_hashtags_fit_within_100_chars_without_truncating_words(self):
        long_title = "This surprising ancient deep ocean hydrothermal discovery explains how bizarre ecosystems survive"
        topic = {
            "id": "discovered-vents",
            "title": long_title,
            "category": "Ocean",
            "format": "story",
            "beats": ["Hook sentence.", "Explanation sentence."],
            "source": "https://example.org/ocean",
            "aliases": ["ocean vents"],
            "discovery": {"instagram_tags": ["#OceanScience", "#MarineBiology"], "subject_keywords": ["vents"]},
        }
        meta = shorts.youtube_metadata(topic)
        self.assertLessEqual(len(meta["title"]), 100)
        self.assertIn("#shorts", meta["title"].casefold())
        tokens = meta["title"].split()
        hashtags_in_title = [t for t in tokens if t.startswith("#")]
        self.assertGreaterEqual(len(hashtags_in_title), 2)
        for tag in hashtags_in_title:
            self.assertGreaterEqual(len(tag), 4)
        # Never cuts mid-word on original title prefix
        non_tag_words = [t for t in tokens if not t.startswith("#")]
        self.assertEqual(non_tag_words, long_title.split()[:len(non_tag_words)])
        # Already has #shorts -> no duplicate
        deduped = shorts.format_youtube_title("Amazing sloth facts #Shorts", ["#shorts", "#Wildlife", "#Nature"], max_len=100)
        self.assertEqual(deduped.lower().count("#shorts"), 1)

    def test_gemini_read_timeout_falls_back_to_flash_lite_and_loc_provider_registered(self):
        from src.core import rate_limiter
        import requests

        self.assertIn("loc", rate_limiter.PROVIDER_LIMITS)
        ok_resp = Mock(status_code=200)
        with patch.object(rate_limiter, "reserve_slot", side_effect=["gemini-4-hydrogen", "gemini-3.1-flash-lite"]), \
                patch.object(rate_limiter.time, "sleep"), \
                patch.object(rate_limiter.requests, "post", side_effect=[requests.ReadTimeout("slow"), ok_resp]) as post:
            resp, active = rate_limiter.call_gemini(
                "key", {"contents": []}, model="gemini-4-hydrogen", fallback_model="gemini-3.1-flash-lite", timeout=90,
            )
        self.assertIs(resp, ok_resp)
        self.assertEqual(active, "gemini-3.1-flash-lite")
        self.assertIn("gemini-3.1-flash-lite", post.call_args_list[1].args[0])

    def test_hydrogen_503_switches_immediately_to_flash_lite(self):
        from src.core import rate_limiter

        busy = Mock(status_code=503, headers={"Retry-After": "60"})
        ok = Mock(status_code=200)
        with (
            patch.object(rate_limiter, "reserve_slot", side_effect=["gemini-4-hydrogen", "gemini-3.1-flash-lite"]),
            patch.object(rate_limiter.time, "sleep") as sleep,
            patch.object(rate_limiter.requests, "post", side_effect=[busy, ok]) as post,
        ):
            result, active = rate_limiter.call_gemini(
                "key", {}, model="gemini-4-hydrogen", fallback_model="gemini-3.1-flash-lite", timeout=50,
            )
        self.assertIs(result, ok)
        self.assertEqual(active, "gemini-3.1-flash-lite")
        self.assertIn("gemini-3.1-flash-lite", post.call_args_list[1].args[0])
        self.assertEqual(post.call_args_list[1].kwargs["timeout"], (8, 35))
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
