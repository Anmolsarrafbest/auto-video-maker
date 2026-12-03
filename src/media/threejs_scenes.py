"""Render deterministic local Three.js scenes, with a cached CPU-first browser pipeline."""

import hashlib
from io import BytesIO
import json
import math
from numbers import Real
import os
from pathlib import Path
import re
import shutil
import subprocess
import struct
import sys
from tempfile import TemporaryDirectory

from filelock import FileLock, Timeout
import imageio_ffmpeg
from PIL import Image, ImageStat

from src.core.local_secrets import flag, local_gpu_enabled, secret
from src.core.paths import CACHE_DIR, REMOTION_DIR, ROOT, THREEJS_DIR
from src.pipeline.storyboard import THREEJS_EFFECTS, THREEJS_TEMPLATES, validate_threejs_spec

CACHE = CACHE_DIR / "threejs"
CGI_FPS = 30
ENCODE_PROFILE = "h264-high444-bt709-crf10-v2"
REC709_TAGS = "setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709"
RENDER_TIMEOUT = 480
CAPTURE_TIMEOUT = 900
MAX_CAPTURE_FPS = 30
QA_SPECS = {
    "space_flyby": {"title": "Crossing the boundary", "subject": "Procedural probe · plasma front",
                    "labels": ["High-gain antenna", "Plasma front"]},
    "orbital_mechanism": {"title": "A field in motion", "subject": "Orbital path and deflected particles",
                          "labels": ["Orbiting body", "Protective shell"]},
    "micro_physics": {"title": "Surface impacts", "subject": "Particle motion at an enlarged scale",
                      "labels": ["Impact site", "Incoming particles"]},
    "cutaway_diagram": {"title": "Inside the planet", "subject": "Core, mantle and exterior · schematic",
                        "labels": ["Core", "Mantle", "Outer layer"]},
    "telemetry_card": {"title": "Comparing two orbital periods", "subject": "Illustrative periods in Earth days",
                       "labels": ["Orbital period", "Rotation period"], "values": [225, 243], "unit": "d"},
}


def enabled(cli=False):
    return cli or flag("ENABLE_THREEJS")


def browser_args(backend):
    if backend == "swiftshader":
        return ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
    if backend == "d3d11":
        return ["--use-gl=angle", "--use-angle=d3d11"]
    raise ValueError("THREEJS_GL_BACKEND must be swiftshader or d3d11.")


def backend():
    return "d3d11" if local_gpu_enabled() else "swiftshader"


def encode_options(*, master=False, cgi=False):
    if local_gpu_enabled():
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-rc", "vbr",
                "-cq", "12" if master else "16", "-b:v", "0"]
    return ["-c:v", "libx264", "-preset", "fast" if master or cgi else "veryfast",
            "-crf", "10" if master else "15" if cgi else "19"]


def source_hash():
    paths = [THREEJS_DIR / name for name in ("package.json", "package-lock.json", "index.html", "vite.config.js", "capture.mjs")]
    paths.extend(sorted(path for path in (THREEJS_DIR / "src").rglob("*") if path.is_file()))
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.relative_to(THREEJS_DIR).as_posix().encode())
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def cache_key(job, revision):
    return hashlib.sha256(json.dumps({"job": job, "source": revision}, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def dependency(name):
    executable = shutil.which(name + ".cmd") or shutil.which(name)
    if not executable or not (THREEJS_DIR / "node_modules" / "playwright").is_dir():
        raise ValueError("Install Three.js dependencies with npm ci --prefix threejs.")
    return executable


def capture_environment(folder):
    return {**os.environ, "TEMP": str(folder), "TMP": str(folder), "TMPDIR": str(folder)}


def ensure_build(revision):
    distribution = CACHE / "builds" / revision
    distribution.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(distribution.with_suffix(".lock"), timeout=RENDER_TIMEOUT):
        if not (distribution / "index.html").is_file():
            with TemporaryDirectory(dir=distribution.parent, prefix="build-") as scratch:
                staging = Path(scratch) / "dist"
                result = subprocess.run([dependency("npm"), "run", "build", "--", "--outDir", str(staging)],
                                        cwd=THREEJS_DIR, env=capture_environment(scratch), capture_output=True,
                                        timeout=90)
                if result.returncode or not (staging / "index.html").is_file():
                    raise ValueError("Vite build failed: " + process_error(result.stderr))
                staging.replace(distribution)
    return distribution


def chromium_fallback():
    cache_root = Path.home() / "AppData" / "Local" / "ms-playwright" if os.name == "nt" else Path.home() / ".cache" / "ms-playwright"
    patterns = ("chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell*",
                "chromium-*/chrome-*/chrome.exe")
    for path in [*(p for pattern in patterns for p in sorted(cache_root.glob(pattern), reverse=True)),
                 *(REMOTION_DIR / "node_modules" / ".remotion").glob(
                     "chrome-headless-shell/*/chrome-headless-shell-*/chrome-headless-shell*")]:
        if path.is_file() and path.name in {"chrome-headless-shell", "chrome-headless-shell.exe", "chrome.exe"}:
            return str(path)
    return ""


def process_error(stderr):
    return " ".join(stderr.decode(errors="replace").splitlines()[:4])[:500]


def scene_job(beat_spec, duration_sec, width, height, fps, *, cue_time=None):
    if (isinstance(duration_sec, bool) or not isinstance(duration_sec, Real) or not .1 <= duration_sec <= 90
            or any(type(value) is not int for value in (width, height, fps))
            or not 16 <= width <= 1920 or not 16 <= height <= 1920 or width % 2 or height % 2
            or not 1 <= fps <= 60):
        raise ValueError("Invalid Three.js duration, dimensions, or frame rate.")
    spec = validate_threejs_spec(beat_spec)
    if "effect" in spec:
        if cue_time is None or not 0 <= cue_time < duration_sec:
            raise ValueError("Three.js effect cue falls outside the scene.")
        spec["cueTime"] = float(cue_time)
    return {"spec": {**spec, "duration": float(duration_sec)}, "width": width, "height": height,
            "fps": fps, "frames": math.ceil(duration_sec * fps - 1e-8), "browserArgs": browser_args(backend())}


def capture(job, distribution, scratch, stdout):
    spec_path = scratch / "capture.json"
    spec_path.write_text(json.dumps({**job, "dist": str(distribution), "chromiumFallback": chromium_fallback()}),
                         encoding="utf-8")
    command = [dependency("node"), str(THREEJS_DIR / "capture.mjs"), str(spec_path)]
    if job.get("probe"):
        command.append("--probe")
    # Scene modules run in Chromium. Pass only browser and OS settings to the capture process.
    browser_settings = {"PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "LOCALAPPDATA",
                        "APPDATA", "LANG", "LC_ALL", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
                        "PLAYWRIGHT_BROWSERS_PATH", "TEMP", "TMP", "TMPDIR"}
    environment = {key: value for key, value in capture_environment(scratch).items()
                   if key.upper() in browser_settings}
    result = subprocess.run(command,
                            cwd=THREEJS_DIR, env=environment, stdout=stdout,
                            stderr=subprocess.PIPE, timeout=CAPTURE_TIMEOUT)
    if result.returncode:
        raise ValueError("Playwright capture failed: " + process_error(result.stderr))
    return result.stdout


def render_threejs_beat(beat_spec, duration_sec, *, width=1080, height=1920, fps=CGI_FPS, cue_time=None):
    try:
        job = scene_job(beat_spec, duration_sec, width, height, fps, cue_time=cue_time)
        revision = source_hash()
        CACHE.mkdir(parents=True, exist_ok=True)
        destination = CACHE / (cache_key(job, f"{revision}:{ENCODE_PROFILE}") + ".mp4")
        with FileLock(destination.with_suffix(".lock"), timeout=RENDER_TIMEOUT):
            if destination.is_file() and destination.stat().st_size:
                return destination
            distribution = ensure_build(revision)
            with TemporaryDirectory(dir=CACHE, prefix="capture-") as folder:
                scratch = Path(folder)
                result = scratch / "scene.mp4"
                ffmpeg = os.getenv("SHORTS_FFMPEG") or imageio_ffmpeg.get_ffmpeg_exe()
                command = [ffmpeg, "-loglevel", "error", "-y", "-f", "image2pipe", "-framerate", str(fps),
                           "-c:v", "png", "-i", "-", "-an", *encode_options(master=True), "-threads", "4",
                           "-vf", f"scale=out_color_matrix=bt709,format=yuv444p,{REC709_TAGS}",
                           "-pix_fmt", "yuv444p",
                           "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", str(result)]
                print(f'Rendering Three.js {job["spec"]["template"]} ({job["frames"]} frames).', flush=True)
                with (scratch / "ffmpeg.log").open("wb") as log, subprocess.Popen(
                    command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log
                ) as encoder:
                    try:
                        capture(job, distribution, scratch, encoder.stdin)
                        encoder.stdin.close()
                        if encoder.wait(timeout=45) or not result.is_file() or not result.stat().st_size:
                            raise ValueError("FFmpeg could not encode the Three.js scene.")
                    finally:
                        encoder.stdin.close()
                        if encoder.poll() is None:
                            encoder.kill()
                result.replace(destination)
        return destination
    except (OSError, RuntimeError, ValueError, Timeout, subprocess.SubprocessError) as error:
        print(f"Three.js unavailable ({error}). Using the existing visual fallback.", file=sys.stderr)
        return None


SCENE_MODULE = """let sceneCore;
export async function init(THREE, scene, camera, renderer, coreLib, assets) {
  sceneCore = coreLib;
  await sceneCore.configure(assets);
}
export function renderAt(tSec, durationSec) {
  sceneCore.render(tSec, durationSec);
}
"""


def probe_images(raw, *, alpha):
    frames = []
    offset = 0
    while offset < len(raw):
        start = offset
        if raw[offset:offset + 8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("Browser probe did not emit a PNG.")
        offset += 8
        while offset + 12 <= len(raw):
            length = struct.unpack_from(">I", raw, offset)[0]
            chunk = raw[offset + 4:offset + 8]
            offset += length + 12
            if chunk == b"IEND":
                break
        else:
            raise ValueError("Browser probe returned a truncated frame.")
        with Image.open(BytesIO(raw[start:offset])) as frame:
            if alpha:
                if "A" not in frame.getbands() or frame.getchannel("A").getextrema() != (0, 255):
                    raise ValueError("The CGI overlay lost its transparent background.")
            if max(ImageStat.Stat(frame.convert("RGB").resize((120, 200))).stddev) < 3:
                raise ValueError("The scene probe returned a blank frame.")
            frames.append(frame.convert("RGB").resize((180, 320)))
    if len(frames) != 3:
        raise ValueError("The scene probe requires start, middle and end frames.")
    sheet = Image.new("RGB", (540, 320))
    for i, frame in enumerate(frames):
        sheet.paste(frame, (180 * i, 0))
    return sheet


_UNSAFE_JS_PATTERNS = (
    r"\bfetch\s*\(", r"\bXMLHttpRequest\b", r"\bWebSocket\b", r"\bEventSource\b", r"\bnavigator\b",
    r"\blocalStorage\b", r"\bsessionStorage\b", r"\bindexedDB\b", r"\bcookie\b", r"\bwindow\s*\.\s*open\b",
    r"\bdocument\s*\.\s*(?:write|cookie)\b", r"\beval\s*\(", r"\bFunction\s*\(", r"\bimport\s*\(",
    r"\bimport\s*\.\s*meta\b", r"\brequire\s*\(", r"\bprocess\b", r"https?://", r"wss?://",
    r"\bwhile\s*\(\s*true\b", r"\bfor\s*\(\s*;\s*;\s*\)", r"```",
)


def validate_ephemeral_module(code):
    """Validate that an AI-authored beat module matches the coreLib contract without unsafe APIs."""
    if not isinstance(code, str):
        raise ValueError("Ephemeral scene code must be a string.")
    cleaned = code.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", cleaned)
        cleaned = re.sub(r"\n?```$", "", cleaned).strip()
    if not 80 <= len(cleaned) <= 14000:
        raise ValueError("Ephemeral scene module size is outside allowed bounds.")
    if not re.search(r"\bexport\s+(?:async\s+)?function\s+init\s*\(", cleaned):
        raise ValueError("Ephemeral scene module must export init(...).")
    if not re.search(r"\bexport\s+function\s+renderAt\s*\(", cleaned):
        raise ValueError("Ephemeral scene module must export renderAt(...).")
    for pattern in _UNSAFE_JS_PATTERNS:
        if re.search(pattern, cleaned):
            raise ValueError(f"Ephemeral scene module contains forbidden syntax ({pattern}).")
    return cleaned + "\n"


def render_ephemeral(spec, duration, *, directory, beat_id, route, fps, cue_time, photo=None, review=None, module_code=None):
    """Compile a validated module or recipe into a per-beat ES module and stream rendered PNG frames."""
    alpha = route == "original_with_3d_overlay"
    if type(beat_id) is not int or beat_id < 0:
        raise ValueError("Invalid ephemeral beat ID.")
    if route not in ("original_with_3d_overlay", "original_in_3d_stage", "pure_3d_scene"):
        raise ValueError("Invalid ephemeral scene route.")
    if route == "original_in_3d_stage" and not photo:
        raise ValueError("A staged shot requires a reviewed local still.")
    source = validate_ephemeral_module(module_code) if module_code is not None else SCENE_MODULE
    directory.mkdir(parents=True, exist_ok=True)
    module = directory / f"beat_{beat_id:02}.mjs"
    module.write_text(source, encoding="utf-8")
    job = scene_job(spec, duration, 1080, 1920, fps, cue_time=cue_time)
    job["spec"]["route"] = route
    job["sceneModule"] = str(module.resolve())
    distribution = ensure_build(source_hash())
    destination = directory / f"beat_{beat_id:02}{'.mov' if alpha else '.mp4'}"
    with TemporaryDirectory(dir=directory, prefix="capture-") as folder:
        scratch = Path(folder)
        if photo:
            source = scratch / "photo.jpg"
            with Image.open(photo) as frame:
                frame.convert("RGB").save(source, quality=91)
            job["photo"] = str(source.resolve())
        sheet = probe_images(capture(dict(job, probe=True), distribution, scratch, subprocess.PIPE), alpha=alpha)
        if review:
            review(sheet)
        ffmpeg = os.getenv("SHORTS_FFMPEG") or imageio_ffmpeg.get_ffmpeg_exe()
        result = scratch / destination.name
        codec = ["-c:v", "qtrle", "-pix_fmt", "argb"] if alpha else [
            *encode_options(master=True), "-vf", f"scale=out_color_matrix=bt709,format=yuv444p,{REC709_TAGS}",
            "-pix_fmt", "yuv444p"]
        command = [ffmpeg, "-v", "error", "-y", "-f", "image2pipe", "-framerate", str(fps),
                   "-c:v", "png", "-i", "-", "-an", *codec, "-threads", "4", str(result)]
        print(f"Rendering ephemeral {route} beat {beat_id} at {fps} fps.", flush=True)
        with (scratch / "ffmpeg.log").open("wb") as log, subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log
        ) as encoder:
            try:
                capture(job, distribution, scratch, encoder.stdin)
                encoder.stdin.close()
                if encoder.wait(timeout=45) or not result.is_file() or not result.stat().st_size:
                    raise ValueError("FFmpeg could not encode the ephemeral scene.")
            finally:
                encoder.stdin.close()
                if encoder.poll() is None:
                    encoder.kill()
        result.replace(destination)
    return destination


def qa_frames(output=ROOT / "qa_frames", *, width=1080, height=1920, cme=False, quality=False):
    output.mkdir(parents=True, exist_ok=True)
    distribution = ensure_build(source_hash())
    if cme:
        scene = {"template": "orbital_mechanism", "subject": "sun", "effect": "eruption_arc",
                 "cue_word": "erupts", "props": {"title": "A solar eruption",
                 "subject": "Coronal mass ejection · schematic", "labels": ["Plasma loop", "Sun"]}}
        specs = [("cme_eruption", scene, 1.5, 2.18), ("cme_breakout", scene, 1.5, 2.42)]
    else:
        specs = [(template, {"template": template, "props": QA_SPECS[template]}, None, 2.7)
                 for template in THREEJS_TEMPLATES]
    if quality:
        examples = {
            "eruption_arc": ("orbital_mechanism", "sun", "Solar release", ["Plasma loop", "Sun"]),
            "stream_flow": ("space_flyby", "spacecraft", "Particles sweep past a probe", ["Particle stream", "Probe"]),
            "collision_shock": ("micro_physics", "atom", "Particles collide", ["Impact", "Nucleus"]),
            "radial_pulse": ("cutaway_diagram", "terrain", "A pulse spreads outward", ["Wavefront", "Surface"]),
            "split_apart": ("cutaway_diagram", "planet", "Inside Mars", ["Iron core", "Mantle", "Crust"]),
            "heat_cool_shift": ("micro_physics", "cell", "Heating the sample", ["Cell membrane", "Nucleus"]),
            "orbit_highlight": ("orbital_mechanism", "earth", "A satellite in orbit", ["Satellite", "Earth"]),
            "camera_punch": ("micro_physics", "wave", "A closer look at the wave", ["Crest", "Surface"]),
            "counter_pop": ("telemetry_card", "planet", "Comparing two orbital periods", ["Orbital period", "Rotation period"]),
        }
        for effect in THREEJS_EFFECTS:
            template, subject, title, labels = examples[effect]
            props = {"title": title, "subject": "Illustrative reconstruction", "labels": labels}
            if effect == "counter_pop":
                props.update(values=[225, 243], unit="d", subject="Periods in Earth days")
            specs.append((effect, {"template": template, "subject": subject, "effect": effect,
                                  "cue_word": "now", "props": props}, 1.5,
                          1.78 if effect in {"collision_shock", "camera_punch", "radial_pulse"} else 2.24))
    for name, spec, cue, keyframe in specs:
        job = scene_job(spec, 4, width, height, CGI_FPS, cue_time=cue)
        with TemporaryDirectory(dir=CACHE, prefix="qa-") as folder:
            draft = Path(folder) / "frame.png"
            with draft.open("wb") as frame:
                capture({**job, "keyframe": keyframe}, distribution, Path(folder), frame)
            destination = output / f"{name}.png"
            draft.replace(destination)
            print(destination)
