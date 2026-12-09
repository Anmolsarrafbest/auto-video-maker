from io import BytesIO
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from src.core.gemini_models import MODEL_POOLS
from src.media.threejs_scenes import probe_images
from src.pipeline import visual_director as director


class VisualDirectorTests(unittest.TestCase):
    def test_semantic_dedup_and_prefilter(self):
        with patch.object(director, "vectors", return_value=([[1, 0], [0, 1], [.99, .01]], "embedding")):
            audit = []
            self.assertIn("second", director.duplicate_topic("test", "topic", ["first", "second"], audit))
            ordered = director.rank_candidates("test", "topic", [{"title": "first"}, {"title": "second"}])
            self.assertEqual(ordered[0]["title"], "second")
            self.assertEqual(audit[0]["model"], "embedding")
        with patch.object(director, "vectors", return_value=([[1, 0], [0, 1]], "gemini-embedding-2")) as vec:
            director.duplicate_topic("test", "planet", ["other"], [])
            self.assertTrue(vec.call_args.args[1][0].startswith("task: sentence similarity | query: "))
            director.rank_candidates("test", "planet", [{"title": "a"}, {"title": "b"}])
            self.assertFalse(vec.call_args.args[1][0].startswith("task: "))

    def test_whole_edit_uses_timed_narration_and_rejects_unavailable_routes(self):
        spans = {
            0: ({"start_time": 0, "anchor_text": "see the shrimp"}, 3),
            1: ({"start_time": 3, "anchor_text": "watch the spring", "threejs_spec": {"template": "cutaway_diagram"}}, 6),
        }
        storyboard = {0: {"kind": "video", "path": "shrimp.mp4"}}
        model_reply = {"cuts": [
            {"beat_id": 0, "route": "original_clean", "reason": "Shows the strike", "source_start_sec": 4.25},
            {"beat_id": 0, "route": "pure_3d_scene"},
            {"beat_id": 1, "route": "pure_3d_scene"},
            {"beat_id": 999, "route": "original_clean"},
        ]}
        audit = []
        with patch.object(director.footage, "video_duration", return_value=10), \
                patch.object(director, "thumbnail", return_value=Image.new("RGB", (16, 16))), \
                patch.object(director, "json_prompt", return_value=(model_reply, "flash-lite")) as prompt:
            cuts = director.plan_edit("ffmpeg", "test", {"title": "Shrimp strike"},
                                      [{"text": "Watch how the spring releases", "start": 3, "end": 6}],
                                      spans, storyboard, audit, outro=6, can_render_3d=True)
        self.assertEqual(cuts, {0: {"route": "original_clean", "source_start_sec": 4.25},
                                1: {"route": "pure_3d_scene"}})
        self.assertEqual(prompt.call_args.args[0], "edit_plan")
        self.assertEqual(MODEL_POOLS["edit_plan"][0], "gemini-3.1-flash-lite")
        self.assertIn("Watch how the spring releases", prompt.call_args.args[2])
        self.assertIn('"sample_times": [1.0, 5.0, 8.5]', prompt.call_args.args[2])
        self.assertEqual(len(prompt.call_args.kwargs["parts"]), 2)
        self.assertEqual(audit[0]["reason"], "Shows the strike")

    def test_all_visual_routes_and_decision_rejection(self):
        beat = {"beat_id": 1, "visual_mode": "threejs", "threejs_spec": {"effect": "orbit_highlight"}}
        routes = [director.decision("ffmpeg", None, b, asset, []) for b, asset in (
            ({}, {"kind": "video"}), (beat, {"kind": "video"}), (beat, {"kind": "image"}), (beat, None))]
        self.assertEqual(tuple(routes), director.MODES)
        response = Mock(ok=True)
        response.json.return_value = {"answers": {"route": {"choice": "reject"}}}
        audit = []
        with patch.object(director, "thumbnail", return_value=Image.new("RGB", (16, 16))), \
                patch.object(director, "call_model", return_value=(response, "gemini-decision-1")) as call:
            self.assertEqual(director.decision("ffmpeg", "key", beat, {"kind": "video"}, audit), "reject")
            self.assertEqual(call.call_args.args[0], "decide")
            self.assertEqual(call.call_args.args[2]["input"][1]["type"], "image")
            self.assertEqual(audit[0]["selection"], "reject")

    def test_probe_refuses_blank_and_preserves_alpha(self):
        frame = Image.new("RGBA", (32, 32))
        frame.paste((200, 20, 120, 255), (4, 4, 28, 28))
        buffer = BytesIO()
        frame.save(buffer, format="PNG")
        self.assertEqual(probe_images(buffer.getvalue() * 3, alpha=True).size, (540, 320))
        blank = BytesIO()
        Image.new("RGB", (32, 32)).save(blank, format="PNG")
        with self.assertRaisesRegex(ValueError, "blank"):
            probe_images(blank.getvalue() * 3, alpha=False)

    def test_recipe_repair_never_executes_untrusted_source(self):
        spec = {"template": "orbital_mechanism", "subject": "planet", "effect": "orbit_highlight",
                "cue_word": "orbits", "props": {"title": "Orbit", "labels": ["Moon"]}}
        calls = [({"beats": {"1": {"javascript": "unexpected"}}}, "code"),
                 ({"beats": {"1": {"speed": 1.2}}}, "patch")]
        with patch.object(director, "json_prompt", side_effect=calls) as prompt:
            audit = []
            recipes = director.scene_recipes("test", [{"beat_id": 1, "threejs_spec": spec}], audit)
            self.assertEqual(recipes[1]["props"]["speed"], 1.2)
            self.assertEqual([call.args[0] for call in prompt.call_args_list], ["code_3d", "patch_small"])
            self.assertEqual(audit[-1]["attempt"], 2)
        with patch.object(director, "json_prompt", return_value=({"reject": [1, 999]}, "workhorse")):
            self.assertEqual(director.review_scenes("test", {1: Image.new("RGB", (16, 16))}, []), {1})

    def test_ephemeral_modules_validate_repair_and_copy(self):
        good_js = (
            "let T, env;\n"
            "export async function init(THREE, scene, camera, renderer, coreLib, assets) {\n"
            "  T = THREE; env = await coreLib.configure(assets);\n"
            "  env.stage.add(new T.Mesh(new T.BoxGeometry(1, 1, 1)));\n"
            "}\n"
            "export function renderAt(tSec, durationSec) { env.renderFrame?.(tSec, [], 1); }\n"
        )
        unsafe_js = "export async function init(){ fetch('https://evil.test'); } export function renderAt(){}"
        with patch.object(director, "json_prompt",
                          return_value=({"modules": {"1": good_js, "2": unsafe_js}}, "gemini-4-hydrogen")):
            audit = []
            out = director.ephemeral_modules("key", [
                {"beat_id": 1, "route": "pure_3d_scene", "duration": 4, "cue_time": 1, "spec": {}},
                {"beat_id": 2, "route": "pure_3d_scene", "duration": 4, "cue_time": 1, "spec": {}},
            ], audit)
            self.assertIn(1, out)
            self.assertNotIn(2, out)
            self.assertEqual(audit[-1]["generated"], [1])
        with patch.object(director, "json_prompt", return_value=({"code": good_js}, "gemini-3.8-flash")):
            repaired = director.repair_ephemeral_module("key", {"beat_id": 2}, unsafe_js, "SyntaxError", [])
            self.assertIn("export function renderAt", repaired)
        with patch.object(director, "json_prompt", return_value=(
            {"youtube_title": "How Planets Orbit Stars", "instagram_hook": "Watch how gravity bends motion."},
            "gemini-3.5-flash-lite",
        )) as copy_prompt:
            copy_audit = []
            copy = director.review_copy("key", "Orbits", "Gravity pulls planets.", copy_audit)
            self.assertEqual(copy_prompt.call_args.args[0], "workhorse")
            self.assertTrue(copy["approved"])
            self.assertTrue(copy_audit[-1]["approved"])

    def test_video_thumbnail_stitches_three_frames(self):
        strip = Image.new("RGB", (960, 180), color=(40, 120, 200))
        buf = BytesIO()
        strip.save(buf, format="JPEG")
        proc = Mock(stdout=buf.getvalue())
        with patch.object(director.footage, "video_duration", return_value=4.0), \
                patch.object(director.subprocess, "run", return_value=proc) as run:
            img = director.thumbnail("ffmpeg", {"kind": "video", "path": "clip.mp4"})
            self.assertEqual(img.size, (960, 180))
            self.assertIn("hstack=inputs=3", " ".join(run.call_args.args[0]))

    def test_fallback_threejs_spec_builds_valid_scene_for_rejected_beat(self):
        from src.media.render import _fallback_threejs_spec

        word_lines = [[("Whales", 0.2, 0.5), ("sing", 0.55, 0.9), ("deep", 1.0, 1.3)]]
        spec = _fallback_threejs_spec({"search_query": "whale ocean sound", "anchor_text": "Whales sing deep"},
                                      word_lines, 0.0, 2.0)
        self.assertEqual(spec["template"], "orbital_mechanism")
        self.assertEqual(spec["cue_word"], "whales sing")
