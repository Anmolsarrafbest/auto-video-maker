"""Author, motion-audit, and render animated HTML/SVG/GSAP scenes with HyperFrames."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

import imageio_ffmpeg
from PIL import Image, ImageChops, ImageStat

from src.core.local_secrets import local_gpu_enabled
from src.core.paths import HYPERFRAMES_DIR, ROOT

ASPECT_DIMENSIONS = {"9:16": (1080, 1920), "16:9": (1920, 1080)}
DEFAULT_BRAND_PATH = ROOT / "config" / "brand_system.json"
_UNSAFE_HTML_PATTERNS = (
    r"https?://",
    r"wss?://",
    r"\bfetch\s*\(",
    r"\bXMLHttpRequest\b",
    r"\bWebSocket\b",
    r"\beval\s*\(",
    r"\bFunction\s*\(",
    r"\blocalStorage\b",
    r"\bsessionStorage\b",
    r"\bdocument\s*\.\s*cookie\b",
    r"\bwindow\s*\.\s*open\b",
)


def load_brand_system(path=None):
    target = Path(path) if path else DEFAULT_BRAND_PATH
    if not target.is_file():
        return {
            "brand_name": "Animated Chronicles",
            "default_aspect": "9:16",
            "palette": {"background": "#181410", "parchment": "#F2E6D0", "accent": "#E09A42", "ink": "#1A1510"},
            "typography": {"heading_font": "Georgia, serif", "body_font": "Arial, sans-serif"},
            "motion_rules": {"min_frame_diff": 1.5, "camera_drift": True, "svg_draw_on": True},
        }
    return json.loads(target.read_text(encoding="utf-8"))


def validate_hyperframes_html(html):
    """Verify that an AI-authored HyperFrames HTML composition is self-contained, animated, and safe."""
    if not isinstance(html, str):
        raise ValueError("HyperFrames composition must be a string.")
    cleaned = html.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", cleaned)
        cleaned = re.sub(r"\n?```$", "", cleaned).strip()
    if not 120 <= len(cleaned) <= 60_000:
        raise ValueError("HyperFrames HTML size is outside allowed bounds.")
    for pattern in _UNSAFE_HTML_PATTERNS:
        if re.search(pattern, cleaned, flags=re.IGNORECASE):
            raise ValueError(f"HyperFrames HTML contains forbidden syntax ({pattern}).")
    if "data-composition-id" not in cleaned:
        raise ValueError("HyperFrames HTML must declare data-composition-id.")
    if not any(token in cleaned for token in ("gsap", "@keyframes", "requestAnimationFrame", "data-hf-seek", "<svg")):
        raise ValueError("HyperFrames HTML must include explicit animation primitives (GSAP/CSS/SVG).")
    return cleaned + "\n"


def probe_hyperframes_motion(image_paths, *, min_diff=1.5):
    """Verify sampled frames are non-blank and visually change over time (no static slideshow)."""
    if len(image_paths) < 2:
        raise ValueError("Motion QA requires at least 2 timestamped frames.")
    frames = []
    for path in image_paths:
        with Image.open(path) as img:
            sample = img.convert("RGB").resize((160, 90 if img.width >= img.height else 284))
            if max(ImageStat.Stat(sample).stddev) < 3.0:
                raise ValueError(f"HyperFrames frame {Path(path).name} rendered blank.")
            frames.append(sample)
    diffs = []
    for prev, nxt in zip(frames, frames[1:]):
        delta = ImageChops.difference(prev, nxt)
        mean_diff = sum(ImageStat.Stat(delta).mean) / 3.0
        diffs.append(mean_diff)
    if max(diffs) < min_diff:
        raise ValueError(f"Static slideshow detected (max frame delta {max(diffs):.2f} < {min_diff}).")
    return max(diffs)


def _hyperframes_cli():
    cli = HYPERFRAMES_DIR / "node_modules" / "hyperframes" / "bin" / "hyperframes.mjs"
    node = shutil.which("node")
    if not node or not cli.is_file():
        raise ValueError("Install HyperFrames first with: npm install --prefix hyperframes")
    return [node, str(cli)]


def _hyperframes_env(scratch):
    ffmpeg_dir = str(Path(imageio_ffmpeg.get_ffmpeg_exe()).parent)
    path_sep = os.pathsep
    existing_path = os.environ.get("PATH", "")
    return {
        **os.environ,
        "PATH": f"{ffmpeg_dir}{path_sep}{existing_path}",
        "TEMP": str(scratch),
        "TMP": str(scratch),
        "TMPDIR": str(scratch),
    }


def _link_gsap(work_dir):
    gsap_src = HYPERFRAMES_DIR / "node_modules" / "gsap" / "dist" / "gsap.min.js"
    assets_dir = work_dir / "vendor"
    assets_dir.mkdir(parents=True, exist_ok=True)
    if gsap_src.is_file():
        shutil.copyfile(gsap_src, assets_dir / "gsap.min.js")


def build_fallback_composition(title, segments, duration_sec, brand, *, aspect="9:16"):
    """Build a deterministic animated HTML/SVG/GSAP documentary composition with zero static slides."""
    width, height = ASPECT_DIMENSIONS[aspect]
    palette = brand.get("palette", {})
    bg = palette.get("background", "#181410")
    parchment = palette.get("parchment", "#F2E6D0")
    accent = palette.get("accent", "#E09A42")
    secondary = palette.get("secondary_accent", "#5CA8C9")
    heading_font = brand.get("typography", {}).get("heading_font", "Georgia, serif")
    body_font = brand.get("typography", {}).get("body_font", "Arial, sans-serif")
    beats_json = json.dumps(segments, ensure_ascii=False)
    safe_title = json.dumps(str(title))
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<style>
  html, body {{ margin: 0; padding: 0; width: {width}px; height: {height}px; overflow: hidden;
    background: {bg}; color: {parchment}; font-family: {body_font}; }}
  #root {{ position: relative; width: 100%; height: 100%;
    background: radial-gradient(circle at 50% 35%, rgba(224,154,66,.16), {bg} 72%); }}
  #backdrop-grid {{ position: absolute; inset: -10%; opacity: .18;
    background-image: linear-gradient({accent} 1px, transparent 1px), linear-gradient(90deg, {accent} 1px, transparent 1px);
    background-size: 72px 72px; }}
  .panel {{ position: absolute; inset: {12 if aspect == '9:16' else 8}% 8% {20 if aspect == '9:16' else 12}% 8%;
    display: flex; flex-direction: column; justify-content: space-between; pointer-events: none; }}
  .tag {{ display: inline-block; padding: 8px 18px; border: 1.5px solid {accent}; border-radius: 999px;
    color: {accent}; font-size: {22 if aspect == '9:16' else 20}px; letter-spacing: .12em; text-transform: uppercase; }}
  h1 {{ margin: 14px 0 0; font-family: {heading_font}; font-size: {54 if aspect == '9:16' else 58}px;
    line-height: 1.12; color: {parchment}; }}
  #beat-line {{ font-size: {34 if aspect == '9:16' else 36}px; line-height: 1.35; color: {parchment};
    background: rgba(24,20,16,.72); padding: 20px 26px; border-left: 4px solid {accent}; border-radius: 10px; }}
  #map-svg {{ position: absolute; inset: 0; width: 100%; height: 100%; }}
</style>
<script src="./vendor/gsap.min.js"></script>
</head>
<body>
  <div id="root" data-composition-id="root" data-width="{width}" data-height="{height}"
       data-duration="{duration_sec:.2f}" data-fps="30">
    <div id="backdrop-grid"></div>
    <svg id="map-svg" viewBox="0 0 {width} {height}">
      <circle id="halo" cx="{width//2}" cy="{int(height*0.48)}" r="{min(width,height)*0.22:.0f}"
              fill="none" stroke="{secondary}" stroke-width="3" stroke-dasharray="14 10" opacity="0.65"/>
      <path id="route-arc" d="M {int(width*0.18)} {int(height*0.58)} Q {width//2} {int(height*0.32)} {int(width*0.82)} {int(height*0.56)}"
            fill="none" stroke="{accent}" stroke-width="6" stroke-linecap="round"/>
      <circle id="marker" cx="{int(width*0.18)}" cy="{int(height*0.58)}" r="14" fill="{accent}"/>
    </svg>
    <div class="panel">
      <div><span class="tag">Animated Chronicle</span><h1 id="title"></h1></div>
      <div id="beats-wrap"></div>
    </div>
  </div>
  <script>
    const BEATS = {beats_json};
    document.getElementById('title').textContent = {safe_title};
    const wrap = document.getElementById('beats-wrap');
    const arc = document.getElementById('route-arc');
    const arcLen = arc.getTotalLength();
    arc.style.strokeDasharray = String(arcLen);
    arc.style.strokeDashoffset = String(arcLen);
    const tl = gsap.timeline({{ paused: true }});
    tl.to('#backdrop-grid', {{ x: -64, y: -48, scale: 1.12, duration: {duration_sec:.2f}, ease: 'none' }}, 0);
    tl.to('#halo', {{ rotation: 180, transformOrigin: '50% 50%', duration: {duration_sec:.2f}, ease: 'none' }}, 0);
    tl.to('#marker', {{ x: {int(width*0.64)}, y: -24, duration: {duration_sec:.2f}, ease: 'power1.inOut' }}, 0);
    tl.to(arc, {{ strokeDashoffset: 0, duration: {duration_sec:.2f}, ease: 'power1.inOut' }}, 0);
    BEATS.forEach((b, idx) => {{
      const el = document.createElement('div');
      el.className = 'clip';
      el.id = 'beat-card-' + idx;
      el.setAttribute('data-start', String(b.start ?? 0));
      el.setAttribute('data-duration', String(Math.max(0.2, (b.end ?? {duration_sec:.2f}) - (b.start ?? 0))));
      el.textContent = b.text || '';
      el.style.cssText = 'position:absolute;left:0;right:0;bottom:0;opacity:0;font-size:{34 if aspect == "9:16" else 36}px;'
        + 'line-height:1.35;color:{parchment};background:rgba(24,20,16,.76);padding:20px 26px;'
        + 'border-left:4px solid {accent};border-radius:10px;';
      wrap.style.position = 'relative';
      wrap.style.minHeight = '140px';
      wrap.appendChild(el);
      const st = Number(b.start ?? 0);
      const dur = Math.max(0.4, Number(b.end ?? {duration_sec:.2f}) - st);
      tl.fromTo(el, {{ opacity: 0, y: 18 }}, {{ opacity: 1, y: 0, duration: Math.min(0.35, dur * 0.3) }}, st);
      tl.to(el, {{ opacity: 0, y: -10, duration: 0.2 }}, st + dur - 0.2);
    }});
    window.__timelines = window.__timelines || {{}};
    window.__timelines['root'] = tl;
  </script>
</body>
</html>
"""


def generate_composition_html(api_key, title, segments, duration_sec, brand, *, aspect="9:16", audit=None):
    """Ask Gemini code_3d to author a bespoke animated HTML/SVG/GSAP composition, with deterministic fallback."""
    if audit is None:
        audit = []
    width, height = ASPECT_DIMENSIONS[aspect]
    if api_key:
        from src.pipeline import visual_director

        prompt = (
            'Return JSON {"html": "<complete self-contained index.html string>"} using HyperFrames + GSAP.\n'
            f"Target canvas: {width}x{height} ({aspect}), duration={duration_sec:.2f}s, fps=30.\n"
            f"Brand system JSON: {json.dumps(brand)}\n"
            f"Title: {title}\n"
            f"Narration beats (exact timings in seconds): {json.dumps(segments[:16])}\n"
            "Rules:\n"
            '- Root div must have data-composition-id="root" data-width="' + str(width) + '" '
            'data-height="' + str(height) + '" data-duration="' + f"{duration_sec:.2f}" + '" data-fps="30".\n'
            "- Include local GSAP via <script src=\"./vendor/gsap.min.js\"></script> (NO external https:// URLs or fetch).\n"
            "- Build an illustrated SVG/HTML motion scene matching the historical/educational story: animate camera pan/zoom, "
            "SVG paths/maps/diagrams, parallax foreground/background layers continuously with gsap.timeline({paused:true}).\n"
            "- Supported GSAP properties: opacity, x, y, scale, scaleX, scaleY, rotation, width, height, visibility.\n"
            "- Register timeline strictly via `window.__timelines = window.__timelines || {}; window.__timelines['root'] = tl;` "
            "and use class=\"clip\" data-start / data-duration on timed beat panels so no frame looks static."
        )
        try:
            reply, model = visual_director.json_prompt("code_3d", api_key, prompt)
            html = validate_hyperframes_html(reply["html"])
            audit.append({"task": "hyperframes_compose", "model": model, "aspect": aspect, "custom": True})
            return html
        except Exception as error:
            audit.append({"task": "hyperframes_compose", "fallback": type(error).__name__, "aspect": aspect})
    return validate_hyperframes_html(build_fallback_composition(title, segments, duration_sec, brand, aspect=aspect))


def render_hyperframes_video(html, out_mp4, *, duration_sec, preview_seconds=None):
    """Validate, check motion across frames, and render a HyperFrames HTML composition to MP4."""
    clean_html = validate_hyperframes_html(html)
    out_path = Path(out_mp4)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cli = _hyperframes_cli()
    with TemporaryDirectory(dir=out_path.parent, prefix="hf-work-") as folder:
        work = Path(folder)
        _link_gsap(work)
        assets_src = ROOT / "tmp_runs" / "assets"
        if assets_src.is_dir():
            shutil.copytree(assets_src, work / "assets", dirs_exist_ok=True)
        index_html = work / "index.html"
        index_html.write_text(clean_html, encoding="utf-8")
        env = _hyperframes_env(work)
        gpu_flag = "--browser-gpu" if local_gpu_enabled() else "--no-browser-gpu"
        # Motion QA: snapshot 3 keyframes across the clip and reject static slideshows.
        snap_dir = work / "snaps"
        mid = round(max(0.4, (preview_seconds or duration_sec) * 0.5), 2)
        end_t = round(max(0.8, (preview_seconds or duration_sec) - 0.2), 2)
        subprocess.run(
            [*cli, "snapshot", str(work), "--at", f"0.2,{mid},{end_t}", "--no-end", gpu_flag, "-o", str(snap_dir)],
            check=True, env=env, capture_output=True, text=True, timeout=180,
        )
        snaps = sorted(snap_dir.glob("*.png"))
        probe_hyperframes_motion(snaps)
        cmd = [*cli, "render", str(work), "-o", str(out_path), "--fps", "30", "--low-memory-mode", gpu_flag,
               "--frames-cache-dir", "off"]
        if preview_seconds is not None:
            cmd.extend(["--start", "0", "--end", f"{min(duration_sec, preview_seconds):.2f}"])
        subprocess.run(cmd, check=True, env=env, capture_output=True, text=True, timeout=max(3600, int(duration_sec * 60)))
    if not out_path.is_file() or not out_path.stat().st_size:
        raise ValueError("HyperFrames did not produce an MP4 file.")
    return out_path


def render_animated_composition(api_key, title, segments, duration_sec, brand, out_mp4, *, aspect="9:16",
                                preview_seconds=None, audit=None):
    """Author, motion-verify, auto-repair once if static/broken, and render via HyperFrames."""
    if audit is None:
        audit = []
    html = generate_composition_html(api_key, title, segments, duration_sec, brand, aspect=aspect, audit=audit)
    try:
        return render_hyperframes_video(html, out_mp4, duration_sec=duration_sec, preview_seconds=preview_seconds)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as first_error:
        audit.append({"task": "hyperframes_motion_retry", "error": str(first_error)[:240]})
        if api_key:
            from src.pipeline import visual_director

            repair_prompt = (
                'Return JSON {"html": "<fixed self-contained index.html string>"} fixing this HyperFrames composition.\n'
                f"Error reported: {str(first_error)[:350]}\n"
                "Ensure GSAP timeline is registered at window.__timelines['root'] = tl with real x/y/scale/rotation motion "
                "across the entire duration so sampled frames differ clearly.\n"
                f"Previous HTML:\n{html[:12000]}"
            )
            try:
                repaired_json, model = visual_director.json_prompt("code_3d", api_key, repair_prompt)
                repaired = validate_hyperframes_html(repaired_json["html"])
                out = render_hyperframes_video(repaired, out_mp4, duration_sec=duration_sec, preview_seconds=preview_seconds)
                audit.append({"task": "hyperframes_repair_ok", "model": model})
                return out
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as repair_err:
                audit.append({"task": "hyperframes_repair_failed", "fallback": type(repair_err).__name__})
        fallback_html = validate_hyperframes_html(
            build_fallback_composition(title, segments, duration_sec, brand, aspect=aspect)
        )
        return render_hyperframes_video(fallback_html, out_mp4, duration_sec=duration_sec, preview_seconds=preview_seconds)
