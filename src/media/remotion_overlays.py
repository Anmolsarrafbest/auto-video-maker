"""Render optional transparent Remotion graphics using the installed local CLI."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from filelock import FileLock, Timeout

from src.core.local_secrets import flag
from src.core.paths import CACHE_DIR, REMOTION_DIR, ROOT
from src.pipeline.storyboard import validate_motion_graphic

PROJECT = REMOTION_DIR
CACHE = CACHE_DIR / "remotion"
FPS = 30
RENDER_TIMEOUT = 180


def enabled(cli=False):
    return cli or flag("ENABLE_REMOTION")


def overlay_command(npx, template, output, props_path):
    return [npx, "--no", "remotion", "render", "src/index.ts", template, str(output),
            f"--props={props_path}", "--image-format=png", "--pixel-format=yuva420p", "--codec=vp8",
            "--gl=swangle", "--concurrency=2", "--muted", "--log=error"]


def render_overlay(spec, duration, *, active=False):
    if not active:
        return None
    return _render_overlay(spec, duration, validate=True)


def render_venus_explanation(evidence, start):
    orbit, spin = evidence["rows"]
    duration = evidence["end_time"] - start
    return _render_overlay({
        "template": "VenusMotion",
        "duration_sec": duration,
        "props": {"orbitDays": orbit["value"], "spinDays": spin["value"],
                  "orbitCue": orbit["start_time"] - start, "spinCue": spin["start_time"] - start},
    }, duration)


def _render_overlay(spec, duration, *, validate=False):
    try:
        graphic = validate_motion_graphic(spec) if validate else spec
        count = int(min(duration, graphic["duration_sec"]) * FPS + 1e-6)
        if count < 12:
            return None
        props = {**graphic["props"], "durationInFrames": count}
        template = graphic["template"]
        payload = json.dumps(props, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        cache_key = hashlib.sha256(f"{template}\n{payload}".encode("utf-8"))
        for path in [PROJECT / "package-lock.json", PROJECT / "remotion.config.ts", *sorted((PROJECT / "src").glob("*.*"))]:
            if path.is_file():
                cache_key.update(path.read_bytes())
        CACHE.mkdir(parents=True, exist_ok=True)
        destination = CACHE / f"{cache_key.hexdigest()}.webm"
        if destination.is_file() and destination.stat().st_size > 0:
            return destination
        npx = shutil.which("npx.cmd") or shutil.which("npx")
        if not npx or not shutil.which("node") or not (PROJECT / "node_modules" / "@remotion" / "cli").is_dir():
            print("Remotion dependencies are unavailable. Using the existing graphics.", file=sys.stderr)
            return None
        with FileLock(destination.with_suffix(".lock"), timeout=RENDER_TIMEOUT):
            if destination.is_file() and destination.stat().st_size > 0:
                return destination
            with TemporaryDirectory(dir=CACHE, prefix="render-") as folder:
                temp = Path(folder)
                props_path = temp / "props.json"
                props_path.write_text(payload, encoding="utf-8")
                output = temp / "overlay.webm"
                result = subprocess.run(overlay_command(npx, template, output, props_path), cwd=PROJECT,
                                        capture_output=True, timeout=RENDER_TIMEOUT,
                                        env={**os.environ, "TMP": str(temp), "TEMP": str(temp),
                                             "TMPDIR": str(temp)})
                if result.returncode or not output.is_file() or not output.stat().st_size:
                    raise ValueError("Remotion did not produce an overlay")
                output.replace(destination)
        return destination
    except (OSError, ValueError, Timeout, subprocess.SubprocessError) as error:
        print(f"Remotion overlay unavailable ({error}). Using the existing graphics.", file=sys.stderr)
        return None
