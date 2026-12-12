import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import requests

from src.analytics import analytics_store
from src.core import gemini_models, rate_limiter
from src.pipeline import shorts, storyboard
from src.publishing import publish_lock, queue_publish


def visual_beat(index, anchor, query, **fields):
    return {"beat_id": index, "anchor_text": anchor, "search_query": query, "visual_type": "stock_video", **fields}


def scene(**overrides):
    return {"template": "orbital_mechanism", "subject": "planet", "effect": "orbit_highlight",
            "cue_word": "the moon", "props": {"title": "The orbit", "labels": ["Moon"]}, **overrides}


def response(payload):
    return Mock(ok=True, status_code=200, **{"json.return_value": {
        "candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}],
    }})


class DiscoveryRecoveryTests(unittest.TestCase):
    def test_footage_ignores_even_a_malformed_threejs_spec(self):
        beats = [visual_beat(0, "The earth", "earth orbit", visual_mode="footage", threejs_spec={"template": []}),
                 visual_beat(1, "The moon", "moon orbit", threejs_spec=None)]
        with patch.object(storyboard, "validate_threejs_spec") as validation:
            cleaned = storyboard.validate_visual_beats(beats, ["The earth turns. The moon moves."])
        validation.assert_not_called()
        self.assertEqual(cleaned[0]["visual_mode"], "footage")
        self.assertTrue(all("threejs_spec" not in beat and "threejs_downgraded" not in beat for beat in cleaned))

    def test_invalid_scene_fields_and_cues_downgrade_to_stock_or_archival(self):
        invalid = [(scene(template="meteor_explosion"), "meteor_explosion"),
                   (scene(subject="comet"), "comet"), (scene(effect=None), "effect: None"),
                   (scene(cue_word="missing phrase"), "missing phrase"),
                   ({key: value for key, value in scene().items() if key != "cue_word"}, "cue_word: None")]
        for archival in (False, True):
            for spec, reason in invalid:
                with self.subTest(spec=spec, archival=archival):
                    records = [visual_beat(0, "The earth", "earth orbit"),
                               {**visual_beat(1, "The moon", "moon orbit", visual_mode="threejs", threejs_spec=spec),
                                "visual_type": "3d_render"}]
                    issues = []
                    result = storyboard.validate_visual_beats(records, ["The earth turns. The moon moves."],
                                                              archival_fallback=archival, on_threejs_downgrade=issues.append)
                    self.assertTrue(result[1]["threejs_downgraded"])
                    self.assertEqual(result[1]["visual_mode"], "footage")
                    self.assertEqual(result[1]["visual_type"], "archival" if archival else "stock_video")
                    self.assertEqual(result[1]["search_query"], "moon orbit")
                    self.assertNotIn("threejs_spec", result[1])
                    self.assertIn(reason, issues[0])
        schema = shorts.discovery_beat_schema(True, False)["properties"]["beats"]["items"]
        spec = schema["properties"]["threejs_spec"]
        self.assertTrue(spec["nullable"])
        self.assertNotIn("threejs_spec", schema["required"])
        for field in ("template", "subject", "effect"):
            self.assertIsInstance(spec["properties"][field]["enum"], list)

    def test_source_normalized_opening_and_one_beat_repair(self):
        source = "This kiln reaches 1,200 degrees Celsius. The measurement was made in 1956."
        numbers = shorts.article_numbers(source)
        self.assertEqual(shorts.opening_callout_error("KILN: 1 200 ℃", source, numbers), "")
        self.assertIn("missing", shorts.opening_callout_error("Kiln: 1201 °C", source, numbers))
        self.assertIn("1957", shorts.opening_callout_error("Kiln measurement 1957", source, numbers))
        self.assertIn("1.5", shorts.opening_callout_error("Kiln: 1.5 °C", source, numbers))
        self.assertIn("source-supported", shorts.opening_callout_error("Fastest ever recorded", source, numbers))
        narration = ["This kiln glows brightly.", "The measured heat rises inside."]
        beats = [visual_beat(0, "This kiln", "kiln glow", callout_stat="Fastest ever recorded"),
                 visual_beat(1, "The measured", "kiln heat")]
        raw = {"model": gemini_models.FLASH_LITE_ALTERNATE, "response": {"beats": beats}}
        topic = {"title": "Kiln heat", "category": "Science", "opening_label": "A hot kiln"}
        for reply, expected in (("Kiln: 1,200 °C", "Kiln: 1,200 °C"), ("Kiln: 1,201 °C", "A hot kiln")):
            with self.subTest(reply=reply), TemporaryDirectory(dir=shorts.ROOT) as folder:
                run = Path(folder)
                requests_sent = []
                with patch.object(rate_limiter, "call_model", return_value=(response({"callout_stat": reply}),
                                                                             gemini_models.FLASH_LITE_ALTERNATE)) as api:
                    repaired = shorts.check_discovery_storyboard(
                        raw, topic, narration, beats, 18, ["kiln"], "general", source, numbers, failure_dir=run,
                        repair_opening=lambda error: shorts.repair_beat_zero("key", source, requests_sent, run, error))
                api.assert_called_once()
                self.assertEqual(api.call_args.kwargs["stage"], "beat0_repair")
                prompt = requests_sent[0]["contents"][0]["parts"][0]["text"]
                self.assertIn(source, prompt)
                self.assertIn("source-supported words and claims", prompt)
                self.assertEqual(repaired[0]["callout_stat"], expected)
                self.assertEqual(repaired[1]["anchor_text"], beats[1]["anchor_text"])
                self.assertEqual(repaired[1]["search_query"], beats[1]["search_query"])
                self.assertEqual(len(list((run / "storyboard-rejections").glob("*.json"))), 1 if reply == expected else 2)

    def test_hydrogen_narration_can_wait_two_minutes(self):
        for stage in ("script", "revise"):
            with self.subTest(stage=stage), patch.object(rate_limiter, "reserve_model", return_value=True):
                budget = rate_limiter.DiscoveryGeminiBudget(clock=lambda: 100, sleep=Mock())
                send = Mock(side_effect=[Mock(status_code=404), Mock(status_code=200)])
                budget.request(stage, (gemini_models.HYDROGEN, gemini_models.FLASH_LITE), send, 100, timeout=22)
                hydrogen, fallback = [call.args[1] for call in send.call_args_list]
                self.assertEqual(hydrogen.read_timeout, 120)
                self.assertGreaterEqual(hydrogen.total, hydrogen.connect_timeout + hydrogen.read_timeout)
                self.assertEqual(fallback.read_timeout, 22)

    def test_bounded_retries_circuit_breaker_and_stage_quota(self):
        now = 100.0
        delays = []

        def sleep(seconds):
            nonlocal now
            delays.append(seconds)
            now += seconds

        def send_receiving_timeout(model, timeout):
            nonlocal now
            now += timeout.read_timeout
            raise requests.ReadTimeout

        budget = rate_limiter.DiscoveryGeminiBudget(clock=lambda: now, sleep=sleep)
        accepted = Mock(status_code=200)
        old, new = gemini_models.FLASH_LITE, gemini_models.FLASH_LITE_ALTERNATE
        sender = Mock(side_effect=[requests.ReadTimeout, Mock(status_code=503), accepted, accepted])
        with patch.object(rate_limiter, "reserve_model", return_value=True) as reserve:
            result = budget.request("beats", (new, old), sender, 100, timeout=50)
            self.assertEqual(result, (accepted, old))
            self.assertEqual([call.args[0] for call in sender.call_args_list], [new, new, old])
            self.assertEqual(delays, [5, 15])
            self.assertTrue(all(call.args[1].read_timeout == 22 for call in sender.call_args_list))
            self.assertEqual(budget.request("beat0_repair", (new, old), sender, 100, timeout=22), (accepted, old))
            self.assertEqual([call.kwargs["stage"] for call in reserve.call_args_list], ["beats"] * 3 + ["beat0_repair"])
            self.assertEqual(sender.call_count, 4)
        self.assertEqual({(row["stage"], row["model_id"]): row["calls_used"] for row in budget.usage()},
                         {("beats", new): 2, ("beats", old): 1, ("beat0_repair", old): 1})

        strict = rate_limiter.DiscoveryGeminiBudget(clock=lambda: now, sleep=sleep)
        start = now

        def reserve_after_wait(model, tokens, stage, wait_seconds, sleep):
            if wait_seconds < 61:
                return False
            sleep(61)
            return True

        with patch.object(rate_limiter, "reserve_model", side_effect=reserve_after_wait):
            bounded = Mock(side_effect=send_receiving_timeout)
            self.assertIsNone(strict.request("topic", (new, old), bounded, 100, timeout=50))
            self.assertEqual(bounded.call_count, 1)
            self.assertLessEqual(now - start, 90)
        with patch.object(rate_limiter, "reserve_model", return_value=True):
            missing = Mock(side_effect=[Mock(status_code=404), accepted])
            start = now
            self.assertEqual(strict.request("topic", (new, old), missing, 100, timeout=22), (accepted, old))
            self.assertEqual(now, start)
        self.assertTrue(all(model in gemini_models.MODEL_BUDGETS for pool in gemini_models.MODEL_POOLS.values()
                            for model in pool))

        with TemporaryDirectory(dir=shorts.ROOT) as folder:
            db_path = Path(folder) / "usage.db"
            with sqlite3.connect(db_path) as db:
                db.execute("""CREATE TABLE api_usage (utc_date TEXT, model_id TEXT, calls_used INTEGER,
                              tokens_est INTEGER, PRIMARY KEY(utc_date, model_id))""")
                db.execute("INSERT INTO api_usage VALUES ('1970-01-01', ?, 15, 200)", (gemini_models.FLASH_PREVIEW,))
            db.close()
            self.assertTrue(rate_limiter.reserve_model(gemini_models.FLASH_PREVIEW, 10, path=db_path,
                                                       clock=lambda: 20, stage="script"))
            self.assertFalse(rate_limiter.reserve_model(gemini_models.FLASH_PREVIEW, 10, path=db_path,
                                                        clock=lambda: 40, stage="revise"))
            with analytics_store.open_store(db_path) as db:
                self.assertEqual([tuple(row) for row in db.execute("SELECT stage, calls_used FROM api_usage ORDER BY stage")],
                                 [("other", 15), ("script", 1)])

    def test_ephemeral_batch_retries_repeated_script_and_saves_downgraded_scenes(self):
        prompt = (shorts.ROOT / "prompts" / "script_v2.md").read_text(encoding="utf-8")
        hook, explanation = prompt.split("\n\n")[4:6]
        source = {"title": "Bee dance", "url": "https://example.org/bees", "kind": "primary",
                  "text": f"{hook} {explanation} Field research described this behavior at the hive in 1973."}
        pitch = {"topic": "Bee dance", "angle": "How a bee gives directions", "category": "Biology",
                 "trend": "", "source_search_query": "honey bee dance"}
        claim = "She just found fresh flowers far away."
        script = {"title": "How bees share directions", "hook": hook, "explanation": explanation, "opening_label": "Bee dance",
                  "payoff_label": "Just a dance", "instagram_tags": [], "subject_keywords": ["bee"], "icon_query": "bee",
                  "visual_profile": "general", "real_event": False, "event_year": "", "core_claim": claim,
                  "evidence_excerpt": claim}
        windows = shorts.discovery_beat_windows([hook, explanation], 9)
        beats = [visual_beat(i, window["anchor_text"], f"bee {detail}")
                 for i, (window, detail) in enumerate(zip(windows, "dance hive wings pollen flower trail antennae flight food".split()))]
        beats[0]["callout_stat"] = "fresh flowers"
        beats[1].update(visual_mode="threejs", visual_type="3d_render", threejs_spec=scene(template="meteor_fireball"))
        beats[2].update(visual_mode="threejs", visual_type="3d_render", threejs_spec=scene(cue_word="words never spoken"))
        raw = {"beats": beats}
        repeated_pitch = {**pitch, "topic": "Saturn's rings"}
        repeated_script = {**script, "title": "A map made of motion", "hook": hook.replace("pitch dark", "dark"),
                           "core_claim": "Other bees crowd close and feel every buzz with their antennae.",
                           "evidence_excerpt": "Other bees crowd close and feel every buzz with their antennae."}
        history = [{"title": "An older story", "narration_sha256": shorts.narration_fingerprint(
            [repeated_script["hook"].upper(), explanation])}]
        replies = [(response(payload), model) for payload, model in (
            (repeated_pitch, gemini_models.FLASH_LITE_ALTERNATE), (repeated_script, gemini_models.FLASH_PREVIEW),
            (pitch, gemini_models.FLASH_LITE_ALTERNATE), (script, gemini_models.FLASH_PREVIEW),
            (raw, gemini_models.FLASH_LITE_ALTERNATE))]
        with TemporaryDirectory(dir=shorts.ROOT) as folder:
            batch = Path(folder)
            job = batch / "managed" / "job"
            with patch.object(shorts, "secret", return_value="key"), \
                    patch.object(shorts, "new_output_batch", return_value=batch), \
                    patch.object(shorts, "discovery_avoid_titles", return_value=history), \
                    patch.object(shorts.analytics_engine, "get_generation_guidance", return_value={"mode": "EXPLOIT"}), \
                    patch.object(shorts.research, "find_source", return_value=source), \
                    patch.object(rate_limiter, "call_model", side_effect=replies) as api, \
                    patch.object(rate_limiter, "model_usage", return_value=[]), \
                    patch.object(publish_lock, "new_run", return_value=("fixture", job)), \
                    patch.object(publish_lock, "register"), \
                    patch.object(queue_publish, "qa_gate", return_value={"passed": True, "warnings": []}), \
                    patch.object(shorts, "render_job") as render, \
                    patch("sys.argv", ["shorts.py", "discover-batch", "--offline", "--platform", "draft",
                                       "--threejs-mode", "ephemeral", "--delay-seconds", "0"]):
                shorts.run_discover_batch(shorts.cli(), [], lambda: {})
            render.assert_called_once()
            self.assertEqual(render.call_args.kwargs["threejs_mode"], "ephemeral")
            output = render.call_args.args[0]["discovery"]["beats"]
            self.assertEqual([row["beat_id"] for row in output if row.get("threejs_downgraded")], [1, 2])
            self.assertTrue(all(row["visual_mode"] == "footage" for row in output))
            self.assertEqual([call.kwargs["stage"] for call in api.call_args_list],
                             ["topic", "script", "topic", "script", "beats"])
            retry_prompt = json.dumps(api.call_args_list[2].args[2])
            self.assertIn("Saturn's rings", retry_prompt)
            self.assertIn("A map made of motion", retry_prompt)
            self.assertIn("animal behavior", retry_prompt)
            self.assertNotIn("EXPLOIT", retry_prompt)
            dumps = list((batch / "storyboard-rejections").glob("*.json"))
            self.assertEqual(len(dumps), 1)
            rejected = shorts.read_json(dumps[0])
            self.assertEqual(rejected["response"], raw)
            self.assertIn("meteor_fireball", rejected["reasons"][0])
            self.assertIn("words never spoken", rejected["reasons"][1])
