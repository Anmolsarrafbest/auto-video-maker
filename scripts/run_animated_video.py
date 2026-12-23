"""Interactive 6:45 PM animated video relay: AI Maskman prompt -> Excel queue -> HyperFrames/Kokoro draft."""

import argparse
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.core import rate_limiter
from src.core.interactive_bridge import InteractiveSession
from src.core.local_secrets import secret
from src.core.paths import DATA_DIR, OUTPUT_DIR, ROOT, VOICES_DIR
from src.media import audio_master, hindi_captions, hyperframes_scenes, render
from src.pipeline import production, queue_loader
from src.publishing import publish_lock

import imageio_ffmpeg

PROMPT_PATH = ROOT / "prompts" / "animated_video_interactive.md"
DEFAULT_QUEUE_PATH = DATA_DIR / "topics_queue.xlsx"
DURATION_MAP = {"a": 30, "b": 60, "c": 90, "d": 180, "e": 300, "f": 600}


def parse_duration_seconds(reply):
    text = str(reply).strip().casefold()
    if text in DURATION_MAP:
        return DURATION_MAP[text]
    minutes = re.search(r"(\d+(?:\.\d+)?)\s*(?:min|minute|minutes|m\b)", text)
    if minutes:
        return max(15, round(float(minutes.group(1)) * 60))
    seconds = re.search(r"(\d+(?:\.\d+)?)\s*(?:sec|second|seconds|s\b)?", text)
    if seconds:
        return max(15, round(float(seconds.group(1))))
    return 60


def extract_approved_script(reply_text):
    """Separate pure voiceover paragraphs from the trailing word-count / verification footer."""
    text = str(reply_text).strip()
    footer = re.search(
        r"\n+(?:#+\s*)?(?:\*\*)?(?:Actual script word count|Estimated voiceover duration|Important factual claims|Would you like to approve)",
        text,
        flags=re.IGNORECASE,
    )
    narration = text[:footer.start()].strip() if footer else text
    narration = re.sub(r"\n{2,}(?:Would you like to approve.*)$", "", narration, flags=re.IGNORECASE | re.DOTALL).strip()
    notes = text[footer.start():].strip() if footer else ""
    return narration, notes


def infer_title(topic_reply, topics_text, fallback="Animated Chronicle"):
    idx_match = re.match(r"^\s*([1-5])\s*$", str(topic_reply).strip())
    if idx_match:
        idx = idx_match.group(1)
        hit = re.search(rf"(?:^|\n)\s*{idx}[.)\]]\s*(?:\*\*)?([^\n*]+)", topics_text)
        if hit:
            return hit.group(1).strip(" :-")[:90]
    cleaned = " ".join(str(topic_reply).split())
    return (cleaned[:90] if cleaned and len(cleaned) > 3 else fallback)


def _call_prompt_turn(api_key, history):
    response, model = rate_limiter.call_model(
        "script_narration",
        api_key,
        {"contents": history, "generationConfig": {"temperature": 0.7}},
        timeout=50,
    )
    if not response.ok:
        raise RuntimeError(f"Gemini script turn failed (HTTP {response.status_code} on {model}).")
    parts = response.json()["candidates"][0]["content"]["parts"]
    text = "".join(part.get("text", "") for part in parts if not part.get("thought")).strip()
    history.append({"role": "model", "parts": [{"text": text}]})
    return text, model


def run_interactive_prompt(session, api_key):
    """Run the verbatim 5-step AI Maskman prompt interactively over PC / ntfy / Telegram."""
    base_prompt = PROMPT_PATH.read_text(encoding="utf-8")
    history = [{"role": "user", "parts": [{"text": f"{base_prompt}\n\nSTART"}]}]

    # Step 1: 5 Niches
    niches_text, _ = _call_prompt_turn(api_key, history)
    niche_reply = session.ask(
        "Step 1/5: Select YouTube Niche",
        niches_text,
        options=[(str(i), f"Niche {i}") for i in range(1, 6)],
    )
    history.append({"role": "user", "parts": [{"text": niche_reply}]})

    # Step 2: 5 Topics
    topics_text, _ = _call_prompt_turn(api_key, history)
    topic_reply = session.ask(
        "Step 2/5: Select Video Topic",
        topics_text,
        options=[(str(i), f"Topic {i}") for i in range(1, 6)],
    )
    title = infer_title(topic_reply, topics_text)
    history.append({"role": "user", "parts": [{"text": topic_reply}]})

    # Step 3: Duration (A..G or custom)
    duration_text, _ = _call_prompt_turn(api_key, history)
    duration_reply = session.ask(
        "Step 3/5: Select Duration (A-G or custom e.g. 90s)",
        duration_text,
        options=[("A", "30s"), ("B", "60s"), ("C", "90s"), ("D", "3m"), ("E", "5m"), ("F", "10m")],
    )
    duration_sec = parse_duration_seconds(duration_reply)
    history.append({"role": "user", "parts": [{"text": duration_reply}]})

    # Steps 4 & 5: Generate Script & Wait for Approval (with revision loop)
    while True:
        script_reply, _ = _call_prompt_turn(api_key, history)
        approval = session.ask(
            "Step 5/5: Review & Approve Script",
            script_reply,
            options=[("approve", "Approve & Save to Excel"), ("revise", "Request Changes")],
        )
        norm = approval.strip().casefold()
        if norm in {"approve", "approved", "yes", "y", "ok"}:
            narration, notes = extract_approved_script(script_reply)
            return {
                "niche": niche_reply.strip(),
                "title": title,
                "duration_sec": duration_sec,
                "script_text": narration,
                "source_notes": notes,
                "visual_direction": topics_text[:500],
            }
        revision_note = approval
        if norm == "revise":
            revision_note = session.ask("Revise Script", "Describe the changes you want for the script:")
        history.append({"role": "user", "parts": [{"text": revision_note}]})


def _synthesize_segments(script_text, destination, *, voice_backend="kokoro"):
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", script_text) if p.strip()]
    if len(paragraphs) == 1:
        paragraphs = [s.strip() for s in re.split(r"(?<=[.!?])\s+", paragraphs[0]) if s.strip()]
    beats_text = [paragraphs[0], " ".join(paragraphs[1:]) if len(paragraphs) > 1 else paragraphs[0]]
    topic = {
        "id": "animated-chronicle",
        "title": "Animated Chronicle",
        "category": "History",
        "format": "story",
        "beats": beats_text,
        **({"voice_backend": "gemini"} if voice_backend == "gemini" else {}),
    }
    voice_path = VOICES_DIR / f'{production.treatment(topic)["voice"]}.onnx'
    wav_path = destination.parent / "narration.wav"
    timings = render.narration(beats_text, None, voice_path, wav_path, topic=topic)
    plan = render.spoken_plan(topic, beats_text)
    segments = [
        {"text": text, "start": round(start, 2), "end": round(end, 2)}
        for (_, text, _), (start, end) in zip(plan, timings)
    ]
    total_sec = max(timings[-1][1] + 2.0, 4.0)
    word_lines, _ = hindi_captions.build_word_timeline(wav_path, "en", plan, timings)
    ass_expr = hindi_captions.ass_filter(destination.parent, topic, plan, timings, total_sec, word_lines)
    return wav_path, total_sec, segments, word_lines, topic, ass_expr


def _mux_video_and_audio(ffmpeg, video_mp4, audio_wav, out_mp4, *, limit_seconds=None, ass_filter_expr=None):
    cmd = [ffmpeg, "-v", "error", "-y", "-i", str(video_mp4), "-i", str(audio_wav),
           "-map", "0:v:0", "-map", "1:a:0"]
    if ass_filter_expr:
        from src.core.local_secrets import local_gpu_enabled
        vcodec = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "20"] if local_gpu_enabled() else [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18"]
        cmd.extend(["-vf", ass_filter_expr, *vcodec, "-pix_fmt", "yuv420p"])
    else:
        cmd.extend(["-c:v", "copy"])
    cmd.extend(["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"])
    if limit_seconds is not None:
        cmd.extend(["-t", f"{limit_seconds:.2f}"])
    cmd.append(str(out_mp4))
    subprocess.run(cmd, check=True, capture_output=True, cwd=str(audio_wav.parent))


def render_row_to_draft(row, brand, *, aspect=None, voice_backend="kokoro", api_key="",
                        session=None, queue_path=DEFAULT_QUEUE_PATH, html_file=None, auto_approve=False):
    """Render a 10s preview + full draft for a queued/approved script and wait for approval."""
    chosen_aspect = aspect or row.get("aspect") or ("9:16" if int(row.get("duration_sec") or 60) <= 60 else "16:9")
    if chosen_aspect not in hyperframes_scenes.ASPECT_DIMENSIONS:
        chosen_aspect = "9:16"
    run_id, job_dir = publish_lock.new_run()
    job_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = secret("SHORTS_FFMPEG").strip() or imageio_ffmpeg.get_ffmpeg_exe()
    audit = []

    with TemporaryDirectory(dir=job_dir.parent, prefix="anim-build-") as scratch_str:
        scratch = Path(scratch_str)
        wav_path, total_sec, segments, _, topic, ass_expr = _synthesize_segments(
            row["script_text"], scratch / "narration.wav", voice_backend=voice_backend,
        )
        theme = production.treatment(topic)["soundtrack"]
        mastered, _ = audio_master.master(
            ffmpeg, wav_path, total_sec, topic, theme, production.SCORES[theme],
            (0.5, max(1.0, total_sec - 2.0)), visual_timeline=(),
        )
        if html_file and Path(html_file).is_file():
            html = hyperframes_scenes.validate_hyperframes_html(Path(html_file).read_text(encoding="utf-8"))
        else:
            html = hyperframes_scenes.generate_composition_html(
                api_key, row["title"], segments, total_sec, brand, aspect=chosen_aspect, audit=audit,
            )

        # Render 10-second preview first
        preview_raw = scratch / "preview_raw.mp4"
        preview_mp4 = job_dir / "preview_10s.mp4"
        preview_dur = min(10.0, total_sec)
        hyperframes_scenes.render_hyperframes_video(html, preview_raw, duration_sec=total_sec, preview_seconds=preview_dur)
        _mux_video_and_audio(ffmpeg, preview_raw, mastered, preview_mp4, limit_seconds=preview_dur, ass_filter_expr=ass_expr)

        if session is not None and not auto_approve:
            session.send_video_preview(
                preview_mp4,
                f"10s Preview ready for '{row['title']}' ({chosen_aspect}, ~{round(total_sec)}s).",
            )
            decision = session.ask(
                "Approve 10s Preview?",
                "Reply 'approve' to render the full draft MP4, or 'stop' to pause after preview.",
                options=[("approve", "Render Full Draft"), ("stop", "Stop Here")],
            ).strip().casefold()
            if decision not in {"approve", "yes", "y", "ok"}:
                queue_loader.update_row(queue_path, row["row_id"], status="preview_only",
                                        run_id=run_id, preview_path=str(preview_mp4))
                return {"run_id": run_id, "preview_path": str(preview_mp4), "draft_path": "", "status": "preview_only"}

        # Full render
        full_raw = scratch / "full_raw.mp4"
        draft_mp4 = job_dir / "short.mp4"
        hyperframes_scenes.render_hyperframes_video(html, full_raw, duration_sec=total_sec)
        _mux_video_and_audio(ffmpeg, full_raw, mastered, draft_mp4, limit_seconds=total_sec, ass_filter_expr=ass_expr)

    publish_lock.register(run_id, "draft")
    meta_path = job_dir / "metadata.json"
    if not meta_path.is_file():
        import json
        first_para = next((p.strip() for p in re.split(r"\n{2,}", row["script_text"]) if p.strip()), row["title"])
        meta_path.write_text(json.dumps({
            "title": row["title"],
            "description": f"{first_para}\n\n#{re.sub(r'[^A-Za-z0-9]+', '', row.get('niche') or 'AnimatedChronicles')}",
            "category": row.get("niche") or "Education",
            "language": "en",
            "duration_seconds": round(total_sec, 2),
            "tags": [w.lower() for w in re.findall(r"[A-Za-z0-9]+", row["title"])[:6]],
            "instagram_tags": [f"#{re.sub(r'[^A-Za-z0-9]+', '', row.get('niche') or 'AnimatedChronicles')}", "#AnimatedShorts"],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    queue_loader.update_row(
        queue_path, row["row_id"], status="draft_ready", run_id=run_id,
        preview_path=str(preview_mp4), draft_path=str(draft_mp4),
    )
    msg = (f"Full draft ready for approval!\nTitle: {row['title']}\nAspect: {chosen_aspect}\n"
           f"File: {draft_mp4}\nRun ID: {run_id}\n"
           f"Publish manually after checking with:\npython scripts/run_animated_video.py --approve-run {run_id}")
    if session is not None:
        session.send_alert("Animated Draft Ready (Waiting Approval)", msg, priority="4")
    else:
        print(msg, flush=True)
    return {"run_id": run_id, "preview_path": str(preview_mp4), "draft_path": str(draft_mp4), "status": "draft_ready"}


def main():
    parser = argparse.ArgumentParser(description="Interactive & queued animated video automation.")
    parser.add_argument("--mode", choices=("pc", "ntfy", "telegram", "auto"), default="auto")
    parser.add_argument("--aspect", choices=("9:16", "16:9"), default=None)
    parser.add_argument("--brand", type=Path, default=ROOT / "config" / "brand_system.json")
    parser.add_argument("--queue-file", type=Path, default=DEFAULT_QUEUE_PATH)
    parser.add_argument("--voice", choices=("kokoro", "gemini"), default="kokoro")
    parser.add_argument("--render-pending", action="store_true", help="Render the next pending row from Excel/CSV")
    parser.add_argument("--html-file", type=Path, default=None, help="Pre-authored HyperFrames HTML composition")
    parser.add_argument("--auto-approve", action="store_true", help="Skip interactive 10s preview confirmation")
    parser.add_argument("--approve-run", help="Publish an approved draft run_id via publish_lock")
    args = parser.parse_args()

    if args.approve_run:
        import json
        from src.publishing import instagram_publish, queue_publish
        job = publish_lock.workspace(args.approve_run) / "job"
        review_path = job / "review.json"
        if not review_path.is_file():
            review_path.write_text(json.dumps({"approved": True}, indent=2), encoding="utf-8")
        ig_path = job / "instagram.json"
        if not ig_path.is_file() and instagram_publish.CONFIG.is_file():
            ig_cfg = json.loads(instagram_publish.CONFIG.read_text(encoding="utf-8-sig"))
            ig_path.write_text(json.dumps({
                "account_id": ig_cfg.get("account_id", ""),
                "review": queue_publish.review_signature(job),
            }, indent=2), encoding="utf-8")
        publish_lock.approve_both(args.approve_run)
        state = publish_lock.publish_run(args.approve_run)
        print(f"Published run {args.approve_run}: YT={state['yt_state']} IG={state['ig_state']}")
        return

    api_key = secret("GEMINI_FREE_API_KEY").strip()
    brand = hyperframes_scenes.load_brand_system(args.brand)

    with InteractiveSession(mode=args.mode) as session:
        session.send_alert("Video Automation Started", "Interactive video workflow kicked off.", priority="3")
        try:
            if args.render_pending:
                row = queue_loader.next_pending(args.queue_file)
                if not row:
                    session.send_alert("Video Queue Empty", f"No pending rows in {args.queue_file}.")
                    return
                queue_loader.update_row(args.queue_file, row["row_id"], status="rendering")
            else:
                if not api_key:
                    raise ValueError("GEMINI_FREE_API_KEY is required for interactive script generation.")
                picked = run_interactive_prompt(session, api_key)
                aspect = args.aspect or ("9:16" if picked["duration_sec"] <= 60 else "16:9")
                row = queue_loader.append_row(args.queue_file, {**picked, "aspect": aspect, "status": "rendering"})
                session.send_alert("Saved to Excel Queue", f"Saved '{row['title']}' ({row['aspect']}) to {args.queue_file.name}. Rendering 10s preview next.")
            render_row_to_draft(
                row, brand, aspect=args.aspect, voice_backend=args.voice,
                api_key=api_key, session=session, queue_path=args.queue_file,
                html_file=args.html_file, auto_approve=args.auto_approve,
            )
        except Exception as error:
            session.send_alert("Video Automation Failed", str(error), priority="5")
            raise


if __name__ == "__main__":
    main()
