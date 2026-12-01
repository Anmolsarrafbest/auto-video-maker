import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from src.media import remotion_overlays as remotion
from src.media import render
from src.pipeline import shorts
from src.pipeline.storyboard import validate_visual_beats


HOOK = {"template": "HookTitle", "props": {"title": "Inside a cloud"}}


class RemotionOverlayTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(dir=shorts.ROOT)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(patch.object(remotion, "CACHE", self.root / "cache"))
        self.enterContext(patch.object(remotion, "PROJECT", self.root / "project"))

    def test_disabled_and_missing_node_do_not_render(self):
        with patch.object(remotion.shutil, "which", return_value=None) as which, \
                patch.object(remotion.subprocess, "run") as run:
            self.assertIsNone(remotion.render_overlay(HOOK, 2.5))
            which.assert_not_called()
            self.assertIsNone(remotion.render_overlay(HOOK, 2.5, active=True))
            run.assert_not_called()

    def test_transparent_cli_caches_props_and_duration(self):
        (remotion.PROJECT / "node_modules" / "@remotion" / "cli").mkdir(parents=True)
        captured = []

        def fake_render(command, **options):
            props_file = next(arg.split("=", 1)[1] for arg in command if arg.startswith("--props="))
            captured.append(json.loads(Path(props_file).read_text(encoding="utf-8")))
            Path(command[6]).write_bytes(b"webm")
            return subprocess.CompletedProcess(command, 0)

        with patch.object(remotion.shutil, "which", return_value="npx"), \
                patch.object(remotion.subprocess, "run", side_effect=fake_render) as run:
            path = remotion.render_overlay(HOOK, 2.5, active=True)
            self.assertEqual(remotion.render_overlay(HOOK, 2.5, active=True), path)
            self.assertNotEqual(remotion.render_overlay(HOOK, 1.5, active=True), path)
            different = {"template": "HookTitle", "props": {"title": "Inside a storm"}}
            self.assertNotEqual(remotion.render_overlay(different, 2.5, active=True), path)
        self.assertEqual(run.call_count, 3)
        command = run.call_args_list[0].args[0]
        self.assertTrue({"--image-format=png", "--pixel-format=yuva420p", "--codec=vp8"}.issubset(command))
        self.assertEqual(run.call_args_list[0].kwargs["timeout"], remotion.RENDER_TIMEOUT)
        self.assertEqual([item["durationInFrames"] for item in captured], [75, 45, 75])

    def test_timed_beats_limit_graphics_and_validate_local_asset_names(self):
        anchors = ("Watch this cloud", "Water forms inside", "The droplets fall")
        beats = [
            {"beat_id": index, "anchor_text": anchor, "visual_type": "stock_video", "search_query": "water cloud",
             "motion_graphic": HOOK if index == 0 else {
                 "template": "StatCard", "props": {"value": "40", "label": "Water drops"}}}
            for index, anchor in enumerate(anchors)
        ]
        self.assertEqual(sum("motion_graphic" in beat for beat in validate_visual_beats(beats, anchors)), 2)
        beats[1]["overlay_asset"] = "../malicious.mov"
        with self.assertRaisesRegex(ValueError, "local WebM or MOV"):
            validate_visual_beats(beats, anchors)
        beats[1]["overlay_asset"] = "approved.mov"
        self.assertEqual(validate_visual_beats(beats, anchors)[1]["overlay_asset"], "approved.mov")

    def test_alpha_and_screen_composite_with_real_ffmpeg_without_shortening_video(self):
        import imageio_ffmpeg

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        alpha_image = self.root / "alpha.png"
        graphic = Image.new("RGBA", (64, 96))
        graphic.paste((0, 20, 240, 255), (8, 8, 36, 48))
        graphic.save(alpha_image)
        alpha = self.root / "alpha.webm"
        screen = self.root / "light.mp4"
        subprocess.run(
            [ffmpeg, "-v", "error", "-loop", "1", "-framerate", "10", "-i", str(alpha_image),
             "-t", "0.4", "-pix_fmt", "yuva420p", "-c:v", "libvpx", "-auto-alt-ref", "0", str(alpha)],
            check=True, capture_output=True,
        )
        subprocess.run(
            [ffmpeg, "-v", "error", "-f", "lavfi", "-i",
             "color=c=black:s=64x96:r=10:d=1,drawbox=x=0:y=0:w=32:h=96:c=white:t=fill",
             "-c:v", "libx264", str(screen)], check=True, capture_output=True,
        )
        layers = [
            {"kind": "screen", "path": screen, "ranges": [(0, .4)]},
            {"kind": "alpha", "path": alpha, "decoder": "libvpx", "start": .5, "end": .9},
        ]
        self.assertEqual(render.local_overlay_decoder(ffmpeg, alpha), "libvpx")
        with patch.object(render, "OUTPUT_SIZE", (64, 96)), patch.object(render, "FPS", 10):
            graph = render.motion_overlay_filter(self.root, [], 1.5, "#ffffff", "null", layers=layers)
        self.assertIn("overlay=0:0:format=auto", graph)
        self.assertIn("blend=all_mode=screen:all_opacity=0.30", graph)
        completed = subprocess.run(
            [ffmpeg, "-v", "error", "-filter_complex_threads", "2", "-f", "lavfi", "-i",
             "color=c=0x603030:s=64x96:r=10:d=1.5", "-f", "lavfi", "-i", "anullsrc",
             *render.motion_layer_inputs(layers), "-filter_complex", graph, "-map", "[finished]",
             "-t", "1.5", "-threads:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            check=True, capture_output=True,
        )
        frame_bytes = 64 * 96 * 3
        self.assertEqual(len(completed.stdout), 15 * frame_bytes)

        def frame(index):
            start = index * frame_bytes
            return Image.frombytes("RGB", (64, 96), completed.stdout[start:start + frame_bytes])

        lit, mid, end = frame(2), frame(6), frame(14)
        self.assertGreater(lit.getpixel((16, 28))[0], end.getpixel((16, 28))[0] + 15)
        self.assertAlmostEqual(lit.getpixel((48, 28))[0], end.getpixel((48, 28))[0], delta=5)
        self.assertGreater(mid.getpixel((16, 28))[2], 200)
        self.assertAlmostEqual(mid.getpixel((48, 28))[0], end.getpixel((48, 28))[0], delta=5)
