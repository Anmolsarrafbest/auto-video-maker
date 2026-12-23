from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from src.core.interactive_bridge import InteractiveSession
from src.core.paths import ROOT
from src.media import hyperframes_scenes as hf
from src.pipeline import queue_loader


class QueueAndHyperFramesTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(dir=ROOT)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_xlsx_and_csv_queue_roundtrip_and_excel_lock_sidecar(self):
        xlsx = self.root / "topics_queue.xlsx"
        row = queue_loader.append_row(xlsx, {
            "niche": "Animated History",
            "title": "How Egypt Moved Stone Blocks",
            "aspect": "16:9",
            "duration_sec": 90,
            "script_text": "More than four thousand years ago builders hauled stone along the Nile.",
        })
        self.assertEqual(row["status"], "pending")
        self.assertEqual(queue_loader.next_pending(xlsx)["title"], "How Egypt Moved Stone Blocks")

        # Simulate Windows Excel lock holding the .xlsx file while updating status
        with patch.object(queue_loader, "_write_xlsx", return_value=False):
            updated = queue_loader.update_row(xlsx, row["row_id"], status="draft_ready", run_id="abc123")
            self.assertEqual(updated["status"], "draft_ready")
            self.assertTrue(queue_loader._sidecar_path(xlsx).is_file())
        # Sidecar flushes cleanly once unlocked
        rows = queue_loader.load_rows(xlsx)
        self.assertEqual(rows[0]["status"], "draft_ready")
        self.assertEqual(rows[0]["run_id"], "abc123")

    def test_interactive_bridge_locks_onto_first_responder(self):
        msg1 = Mock(ok=True, text='{"id":"msg1","event":"message","time":9999999999,"message":"2"}\n')
        msg2 = Mock(ok=True, text='{"id":"msg2","event":"message","time":9999999999,"message":"3"}\n')
        with patch("src.core.interactive_bridge.notify.send_ntfy"), \
                patch("src.core.interactive_bridge.secret", side_effect=lambda k: {
                    "NTFY_TOPIC": "avm-topic",
                    "NTFY_REPLY_TOPIC": "avm-topic-reply",
                }.get(k, "")), \
                patch("src.core.interactive_bridge.requests.get", side_effect=[msg1, msg2]) as get_req:
            with InteractiveSession(mode="auto", timeout_sec=5, lock_dir=self.root,
                                    input_fn=lambda _: __import__("time").sleep(1) or "1") as session:
                choice = session.ask("Step 1", "Pick 1-5")
                self.assertEqual(choice, "2")
                self.assertEqual(session.active_channel, "ntfy")
                # Subsequent prompts stick strictly to active_channel ("ntfy") without prompting PC again
                self.assertEqual(session.ask("Step 2", "Pick Topic"), "3")
                self.assertEqual(get_req.call_count, 2)

    def test_animated_video_prompt_relay_and_helpers(self):
        from scripts import run_animated_video as rav

        self.assertEqual(rav.parse_duration_seconds("C"), 90)
        self.assertEqual(rav.parse_duration_seconds("3 minutes"), 180)
        narration, notes = rav.extract_approved_script(
            "Opening hook line.\n\nMain story line.\n\nActual script word count: 8\nWould you like to approve?"
        )
        self.assertEqual(narration, "Opening hook line.\n\nMain story line.")
        self.assertIn("Actual script word count", notes)

        def make_reply(txt):
            resp = Mock(ok=True, status_code=200)
            resp.json.return_value = {"candidates": [{"content": {"parts": [{"text": txt}]}}]}
            return resp

        turns = [
            (make_reply("1. History\n2. Space\n3. Ocean\n4. Physics\n5. Design"), "gemini-4-hydrogen"),
            (make_reply("1. Great Pyramid Mystery\n2. Roman Concrete\n3. Antikythera\n4. Silk Road\n5. Bronze Age"), "gemini-4-hydrogen"),
            (make_reply("How long would you like your animated video to be? A. 30s B. 60s C. 90s"), "gemini-4-hydrogen"),
            (make_reply("Four thousand years ago.\n\nBuilders moved limestone blocks.\n\nActual script word count: 9"), "gemini-4-hydrogen"),
        ]
        session = Mock()
        session.ask.side_effect = ["1", "2", "C", "approve"]
        with patch.object(rav.rate_limiter, "call_model", side_effect=turns):
            picked = rav.run_interactive_prompt(session, "fake-key")
        self.assertEqual(picked["niche"], "1")
        self.assertEqual(picked["title"], "Roman Concrete")
        self.assertEqual(picked["duration_sec"], 90)
        self.assertIn("Four thousand years ago.", picked["script_text"])

    def test_hyperframes_safety_and_slideshow_motion_qa(self):
        with self.assertRaises(ValueError):
            hf.validate_hyperframes_html('<div data-composition-id="root"><script>fetch("https://x")</script></div>')
        brand = hf.load_brand_system(ROOT / "config" / "brand_system.json")
        html_916 = hf.build_fallback_composition("Pyramid", [{"text": "Hook", "start": 0, "end": 4}], 4, brand, aspect="9:16")
        html_169 = hf.build_fallback_composition("Pyramid", [{"text": "Hook", "start": 0, "end": 4}], 4, brand, aspect="16:9")
        self.assertIn('data-width="1080"', hf.validate_hyperframes_html(html_916))
        self.assertIn('data-width="1920"', hf.validate_hyperframes_html(html_169))
        self.assertIn("window.__timelines['root'] = tl", html_169)

        # Static frames must fail motion QA
        f1 = self.root / "f1.png"
        f2 = self.root / "f2.png"
        img = Image.new("RGB", (320, 180), (20, 20, 20))
        ImageDraw.Draw(img).rectangle((40, 40, 140, 120), fill=(220, 150, 50))
        img.save(f1)
        img.save(f2)
        with self.assertRaisesRegex(ValueError, "Static slideshow"):
            hf.probe_hyperframes_motion([f1, f2])

        # Moving frames pass motion QA
        img2 = Image.new("RGB", (320, 180), (20, 20, 20))
        ImageDraw.Draw(img2).rectangle((160, 40, 260, 120), fill=(220, 150, 50))
        img2.save(f2)
        self.assertGreater(hf.probe_hyperframes_motion([f1, f2]), 1.5)

    def test_cli_helpers_and_preauthored_html_file(self):
        import io
        import sys
        from scripts import run_animated_video as rav
        from src.core import interactive_bridge

        script_path = self.root / "script.txt"
        script_path.write_text("Long ago engineers carved canals in stone.\n\nWater flowed for miles.", encoding="utf-8")
        queue_csv = self.root / "queue.csv"
        with patch.object(sys, "argv", [
            "queue_loader", "append",
            "--queue-file", str(queue_csv),
            "--niche", "Ancient Engineering",
            "--title", "Roman Aqueducts",
            "--aspect", "9:16",
            "--duration", "60",
            "--script-file", str(script_path),
        ]):
            queue_loader.main()
        rows = queue_loader.load_rows(queue_csv)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "Roman Aqueducts")
        self.assertEqual(rows[0]["aspect"], "9:16")

        stdout = io.StringIO()
        with patch.object(sys, "argv", [
            "interactive_bridge", "ask", "--mode", "ntfy", "--title", "Pick", "--message", "Choose 1", "--option", "1:Niche One",
        ]), patch("src.core.interactive_bridge.InteractiveSession.ask", return_value="1"), \
                patch("src.core.interactive_bridge.InteractiveSession._prime_cursors"), \
                patch("sys.stdout", stdout):
            interactive_bridge.main()
        self.assertEqual(stdout.getvalue().strip(), "1")

        brand = hf.load_brand_system(ROOT / "config" / "brand_system.json")
        valid_html = hf.build_fallback_composition("Roman Aqueducts", [{"text": "Hook", "start": 0, "end": 4}], 4, brand, aspect="9:16")
        html_file = self.root / "comp.html"
        html_file.write_text(valid_html, encoding="utf-8")
        bad_html = self.root / "bad.html"
        bad_html.write_text('<div data-composition-id="root"><script>fetch("https://x")</script></div>', encoding="utf-8")

        fake_mp4 = self.root / "stub.mp4"
        fake_mp4.write_bytes(b"mp4")
        with patch.object(rav, "_synthesize_segments", return_value=(fake_mp4, 4.0, [{"text": "Hook", "start": 0, "end": 4}], [], {"format": "story"}, None)), \
                patch.object(rav.audio_master, "master", return_value=(fake_mp4, None)), \
                patch.object(rav, "_mux_video_and_audio"), \
                patch.object(rav.publish_lock, "register"), \
                patch.object(hf, "generate_composition_html") as gen_html, \
                patch.object(hf, "render_hyperframes_video"):
            res = rav.render_row_to_draft(
                rows[0], brand, aspect="9:16", queue_path=queue_csv, html_file=html_file,
            )
            self.assertEqual(res["status"], "draft_ready")
            gen_html.assert_not_called()
            with self.assertRaises(ValueError):
                rav.render_row_to_draft(rows[0], brand, aspect="9:16", queue_path=queue_csv, html_file=bad_html)

    def test_approve_both_promotes_draft_to_pending_for_yt_and_ig(self):
        from src.publishing import publish_lock

        run_id = "0123456789abcdef0123456789abcdef"
        ws = self.root / "tmp_runs" / run_id
        job = ws / "job"
        job.mkdir(parents=True)
        (job / "short.mp4").write_bytes(b"mp4")
        db_path = self.root / "analytics.sqlite"

        with patch.object(publish_lock, "TMP_RUNS", self.root / "tmp_runs"):
            publish_lock.register(run_id, "draft", database=db_path)
            row = publish_lock.run_row(run_id, db_path)
            self.assertEqual(row["yt_state"], "not_requested")
            self.assertEqual(row["ig_state"], "not_requested")

            promoted = publish_lock.approve_both(run_id, database=db_path)
            self.assertEqual(promoted["yt_state"], "pending")
            self.assertEqual(promoted["ig_state"], "pending")
            self.assertFalse(publish_lock.cleanup_if_both_verified(run_id, database=db_path))
