import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from src.core.paths import ROOT, THREEJS_DIR
from src.media.hindi_captions import cue_timestamp
from src.media import render, threejs_scenes as scenes
from src.pipeline.storyboard import validate_threejs_spec, validate_visual_beats


class ThreeJSScenesTests(unittest.TestCase):
    def setUp(self):
        self.spec = {"template": "orbital_mechanism", "subject": "planet", "effect": "orbit_highlight",
                     "cue_word": "the moon", "props": {"title": "An orbit", "labels": ["Moon"]}}

    def test_existing_and_hybrid_beat_schemas(self):
        footage = {"beat_id": 0, "anchor_text": "Cassini filmed", "search_query": "Cassini Jupiter",
                   "visual_type": "archival"}
        model = {"beat_id": 1, "anchor_text": "Follow the moon", "search_query": "Jupiter moon orbit",
                 "visual_type": "diagram", "visual_mode": "threejs", "threejs_spec": self.spec}
        beats = validate_visual_beats([footage, model], ["Cassini filmed Jupiter. Follow the moon in its orbit."])
        self.assertEqual(beats[0], footage)
        self.assertEqual(beats[1]["threejs_spec"]["props"]["density"], 1)
        downgraded = validate_visual_beats([footage, dict(model, visual_mode="footage")],
                                          ["Cassini filmed Jupiter. Follow the moon in its orbit."])
        self.assertNotIn("threejs_spec", downgraded[1])

    def test_rejects_unknown_or_unbounded_scene_data(self):
        invalid = [
            dict(self.spec, template="custom.js"),
            dict(self.spec, props={"title": "Run", "asset": "https://example.test/model.js"}),
            dict(self.spec, props={"title": "Frame", "speed": 3}),
            dict(self.spec, props={"title": "X" * 43}),
            {"template": "telemetry_card", "props": {"title": "Numbers", "labels": ["Speed"], "values": []}},
        ]
        for spec in invalid:
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                validate_threejs_spec(spec)

    def test_cache_changes_with_scene_size_and_revision(self):
        class CaptionTimestamp(float):
            pass

        with patch.object(scenes, "secret", return_value=""):
            job = scenes.scene_job(self.spec, CaptionTimestamp(2.01), 1080, 1920, 30, cue_time=.5)
        self.assertIs(type(job["spec"]["duration"]), float)
        self.assertEqual(job["frames"], 61)
        key = scenes.cache_key(job, "a")
        self.assertRegex(key, r"^[0-9a-f]{64}$")
        self.assertEqual(key, scenes.cache_key(dict(reversed(list(job.items()))), "a"))
        self.assertNotEqual(key, scenes.cache_key(job, "b"))
        self.assertNotEqual(key, scenes.cache_key(dict(job, width=1920, height=1080), "a"))

    def test_cache_hit_skips_browser_and_failed_capture_does_not_publish_a_file(self):
        with TemporaryDirectory(dir=ROOT) as folder, patch.object(scenes, "CACHE", Path(folder)), \
                patch.object(scenes, "secret", return_value=""), patch.object(scenes, "source_hash", return_value="a"), \
                patch.object(scenes, "ensure_build", return_value=Path(folder)), \
                patch.object(scenes, "capture", side_effect=ValueError("Chromium unavailable")) as capture, \
                patch.object(scenes.imageio_ffmpeg, "get_ffmpeg_exe", return_value="ffmpeg"), \
                patch.object(scenes.subprocess, "Popen") as popen:
            encoder = popen.return_value.__enter__.return_value
            encoder.stdin = MagicMock()
            encoder.poll.return_value = None
            self.assertIsNone(scenes.render_threejs_beat(self.spec, 2, cue_time=.5))
            encoder.kill.assert_called_once()
            self.assertEqual(list(Path(folder).glob("*.mp4")), [])
            job = scenes.scene_job(self.spec, 2, 1080, 1920, scenes.CGI_FPS, cue_time=.5)
            self.assertEqual(job["frames"], 60)
            path = Path(folder) / (scenes.cache_key(job, f"a:{scenes.ENCODE_PROFILE}") + ".mp4")
            path.write_bytes(b"fixture")
            self.assertEqual(scenes.render_threejs_beat(self.spec, 2, cue_time=.5), path)
            capture.assert_called_once()

    def test_browser_backend_defaults_to_software(self):
        with patch.object(scenes, "secret", return_value=""):
            job = scenes.scene_job(self.spec, 2, 1080, 1920, 30, cue_time=.5)
        self.assertIn("--use-angle=swiftshader", job["browserArgs"])
        self.assertIn("--enable-unsafe-swiftshader", job["browserArgs"])
        self.assertEqual(scenes.browser_args("d3d11"), ["--use-gl=angle", "--use-angle=d3d11"])
        with self.assertRaises(ValueError):
            scenes.browser_args("automatic")

    def test_hybrid_final_filter_preserves_60fps_and_rec709(self):
        import imageio_ffmpeg

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        with TemporaryDirectory(dir=ROOT) as folder, patch.object(render, "OUTPUT_SIZE", (64, 96)):
            path = Path(folder) / "hybrid.mp4"
            graph = render.motion_overlay_filter(Path(folder), [], .2, "#ffffff", "null", fps=60, bt709=True)
            subprocess.run([ffmpeg, "-v", "error", "-filter_complex_threads", "2", "-f", "lavfi", "-i",
                            "testsrc2=size=64x96:rate=60:d=0.2", "-filter_complex", graph, "-map", "[finished]",
                            "-c:v", "libx264", str(path)], check=True, capture_output=True)
            inspected = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path), "-f", "null", "-"],
                                       check=True, capture_output=True, text=True)
        stream = next(line for line in inspected.stderr.splitlines() if "Video: h264" in line)
        self.assertIn("60 fps", stream)
        self.assertIn("yuv420p(tv, bt709, progressive)", stream)

    @unittest.skipUnless(shutil.which("node"), "Node is optional for Python-only installations")
    def test_svg_anchors_clamp_in_both_aspect_ratios(self):
        command = ("import {safeAnchor} from './src/layout.mjs'; "
                   "console.log(JSON.stringify([safeAnchor(-500, 9999, 1080, 1920), "
                   "safeAnchor(5000, -999, 1920, 1080)]));")
        result = subprocess.run(["node", "--input-type=module", "-e", command], cwd=THREEJS_DIR,
                                check=True, capture_output=True, text=True, timeout=10)
        portrait, landscape = json.loads(result.stdout)
        self.assertAlmostEqual(portrait[0], 1080 * .06)
        self.assertAlmostEqual(portrait[1], 1920 * .64)
        self.assertAlmostEqual(landscape[0], 1920 * .84)
        self.assertAlmostEqual(landscape[1], 1080 * .32)

    def test_phrase_is_scoped_to_beat_and_injected_into_capture(self):
        timeline = [[("the", .1, .2), ("moon", .3, .5)],
                    [("The", 4.2, 4.3), ("moon!", 4.36, 4.8)]]
        at = cue_timestamp(timeline, "the moon", 4, 6)
        self.assertAlmostEqual(at, 4.2)
        self.assertIsNone(cue_timestamp(timeline, "the moon", 4.25, 6))
        with patch.object(scenes, "secret", return_value=""):
            job = scenes.scene_job(self.spec, 2, 1080, 1920, 30, cue_time=at - 4)
        self.assertAlmostEqual(job["spec"]["cueTime"], .2)
        self.assertNotEqual(scenes.cache_key(job, "x"), scenes.cache_key(
            dict(job, spec=dict(job["spec"], cueTime=.7)), "x"))

    def test_missing_registry_entry_routes_to_stock(self):
        beats = validate_visual_beats([
            {"beat_id": 0, "anchor_text": "Cassini filmed", "search_query": "Cassini Jupiter", "visual_type": "archival"},
            {"beat_id": 1, "anchor_text": "Watch the rings", "visual_type": "stock_video",
             "search_query": "Saturn rings", "visual_mode": "threejs",
             "threejs_spec": dict(self.spec, subject="ringed moon", effect="fragment swarm")},
        ], ["Cassini filmed Saturn. Watch the rings fragment."])
        self.assertEqual(beats[1]["visual_mode"], "footage")
        self.assertEqual(beats[1]["desired_threejs_subject"], "ringed_moon")
        self.assertEqual(beats[1]["desired_threejs_effect"], "fragment_swarm")
        self.assertNotIn("threejs_spec", beats[1])

    def test_validate_ephemeral_module_rejects_unsafe_and_writes_valid(self):
        with self.assertRaises(ValueError):
            scenes.validate_ephemeral_module("export async function init(){ eval('1'); } export function renderAt(){}")
        valid = ("let T;\nexport async function init(THREE, scene, camera, renderer, coreLib, assets) {\n"
                 "  T = THREE; await coreLib.configure(assets);\n}\nexport function renderAt(tSec, durationSec) {}\n")
        cleaned = scenes.validate_ephemeral_module(valid)
        self.assertIn("export function renderAt", cleaned)
