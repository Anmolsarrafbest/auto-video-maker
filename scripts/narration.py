"""Create narration, word captions, and scene timings for an episode."""
import argparse
import asyncio
import json
from pathlib import Path
import re
import subprocess
import sys
import wave

import imageio_ffmpeg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.core.paths import ROOT
from src.media.hindi_captions import build_word_timeline
from src.media.local_voices import kokoro_pcm, load_kokoro
from src.media.render import narration_speed
from src.pipeline.production import DEFAULT_KOKORO_VOICE

VOICES = {
    "en-US": ("en-US-AndrewNeural", "en-US-ChristopherNeural"),
    "en-IN": ("en-IN-PrabhatNeural", "en-IN-NeerjaNeural"),
    "en-GB": ("en-GB-RyanNeural", "en-GB-SoniaNeural"),
}
SAMPLE_RATE = 24000
RATE = "-5%"


async def speak(text, voice):
    import edge_tts

    audio, words = bytearray(), []
    request = edge_tts.Communicate(text, voice=voice, rate=RATE, boundary="WordBoundary")
    async for chunk in request.stream():
        if chunk["type"] == "audio":
            audio.extend(chunk["data"])
        elif chunk["type"] == "WordBoundary":
            start = chunk["offset"] / 10_000_000
            words.append((start, start + chunk["duration"] / 10_000_000, chunk["text"]))
    if not audio or not words:
        raise ValueError("Edge returned incomplete audio or timing.")
    return audio, words


def captions(words, limit):
    buffer = []
    for word in words:
        buffer.append(word)
        if len(buffer) == limit or word[2].endswith((".", "?", "!")):
            yield [buffer[0][0], buffer[-1][1], " ".join(w[2] for w in buffer)]
            buffer.clear()
    if buffer:
        yield [buffer[0][0], buffer[-1][1], " ".join(w[2] for w in buffer)]


def narrate_kokoro(chapters, voice, version, wav_path):
    voice_dir = ROOT / "voices" / "kokoro"
    engine = load_kokoro(voice_dir)
    speed = narration_speed()
    pcm, spans, timeline = bytearray(), [], []
    for index, (scene, title, text) in enumerate(chapters):
        print(f"{version} narration {index + 1}/{len(chapters)}: {title}", flush=True)
        start = len(pcm) / (2 * SAMPLE_RATE)
        sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", text.strip())
        for sentence in sentences:
            rate, data = kokoro_pcm(engine, sentence, voice, speed, voice_dir)
            if rate != SAMPLE_RATE or not data:
                raise ValueError("Kokoro returned invalid narration audio.")
            pcm.extend(data)
        spans.append((start, len(pcm) / (2 * SAMPLE_RATE)))
        pcm.extend(bytes(2 * round(SAMPLE_RATE * (.95 if index == len(chapters) - 1 else .2))))
        timeline.append(dict(scene=scene, title=title, start=start, end=len(pcm) / (2 * SAMPLE_RATE)))
    save_wav(wav_path, pcm)
    plan = [("narration", chapter[2], 0) for chapter in chapters]
    lines, timing_source = build_word_timeline(wav_path, "en", plan, spans)
    for row, line in zip(timeline, lines):
        words = [(start, end, text) for text, start, end in line]
        row.update(words=words, captions=list(captions(words, 4 if version == "teaser" else 8)))
    return timeline, timing_source


def save_wav(path, pcm):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)


async def narrate(chapters, voice, version, ffmpeg):
    pcm, timeline = bytearray(), []
    for index, (scene, title, text) in enumerate(chapters):
        print(f"{version} narration {index + 1}/{len(chapters)}: {title}", flush=True)
        audio, words = await speak(text, voice)
        decoded = subprocess.run(
            [ffmpeg, "-v", "error", "-i", "pipe:0", "-ac", "1", "-ar", str(SAMPLE_RATE),
             "-f", "s16le", "pipe:1"], input=audio, stdout=subprocess.PIPE, check=True,
        ).stdout
        # Keep the natural ending of the final word and remove trailing service silence.
        tail_samples = round((words[-1][1] + .16) * SAMPLE_RATE)
        decoded = decoded[:2 * tail_samples]
        start = len(pcm) / (2 * SAMPLE_RATE)
        pcm.extend(decoded)
        voice_end = len(pcm) / (2 * SAMPLE_RATE)
        pcm.extend(bytes(2 * round(SAMPLE_RATE * (.95 if index == len(chapters) - 1 else .2))))
        words = [(start + a, min(start + b, voice_end), word) for a, b, word in words if start + a < voice_end]
        timeline.append(dict(scene=scene, title=title, start=start, end=len(pcm) / (2 * SAMPLE_RATE),
                             words=words, captions=list(captions(words, 4 if version == "teaser" else 8))))
    return pcm, timeline


async def main(args):
    episode = args.episode.resolve()
    script_path = args.script or episode / "script.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    versions = ("teaser", "long") if args.version == "both" else (args.version,)
    if args.locale:
        import aiohttp
        import edge_tts

        output = episode / "edge-review"
        output.mkdir(exist_ok=True)
        for voice in VOICES[args.locale]:
            try:
                print(f"Narrator: {voice} at {RATE}", flush=True)
                tracks = {version: await narrate(script[version], voice, version, ffmpeg) for version in versions}
                break
            except (edge_tts.exceptions.EdgeTTSException, aiohttp.ClientError, OSError, ValueError,
                    asyncio.TimeoutError) as error:
                print(f"{voice} unavailable ({type(error).__name__}).", flush=True)
        else:
            raise SystemExit("No configured Edge narrator was available.")
        rate = RATE
        sources = dict.fromkeys(versions, "Edge WordBoundary")
        edits = {}
        for version, (pcm, timeline) in tracks.items():
            save_wav(output / f"{version}-voice.wav", pcm)
            edits[version] = timeline
    else:
        output = episode / "kokoro-review"
        output.mkdir(exist_ok=True)
        voice = DEFAULT_KOKORO_VOICE
        rate = narration_speed()
        print(f"Narrator: Kokoro {voice}", flush=True)
        edits, sources = {}, {}
        for version in versions:
            edits[version], sources[version] = narrate_kokoro(
                script[version], voice, version, output / f"{version}-voice.wav",
            )
    for version, timeline in edits.items():
        (output / f"{version}-timeline.json").write_text(
            json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8")
        subprocess.run([ffmpeg, "-v", "error", "-y", "-stream_loop", "-1",
                        "-i", str(episode / f"{version}-music.wav"), "-t", str(timeline[-1]["end"]),
                        str(output / f"{version}-music.wav")], check=True)
    (output / "timings.json").write_text(json.dumps({
        "voice": voice, "rate": rate, "source": next(iter(sources.values())) if len(set(sources.values())) == 1 else "mixed",
        "timing_sources": sources, "edits": edits,
    }, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("episode", type=Path)
    parser.add_argument("--locale", choices=VOICES, help="Use an explicitly requested Edge voice locale.")
    parser.add_argument("--version", choices=("long", "teaser", "both"), default="both")
    parser.add_argument("--script", type=Path)
    asyncio.run(main(parser.parse_args()))
