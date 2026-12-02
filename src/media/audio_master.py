"""Build and master a CPU-only soundtrack from local media or a MIDI score."""

import argparse
import asyncio
import hashlib
import io
from pathlib import Path
import random
import re
import shutil
import subprocess
import struct
import sys
import wave

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.core.local_secrets import flag, secret
from src.core.paths import CACHE_DIR, ensure_repo_paths

ensure_repo_paths()
CACHE = CACHE_DIR
PROGRAMS = {
    "ambient synth": (89, 81, 38), "felt piano": (0, 46, 32), "syncopated marimba": (12, 11, 32),
    "slow instrumental swell": (48, 10, 33), "orbital groove": (89, 4, 38),
}

EFFECTS = {"pop": (7680, 490, 800, 0), "whoosh": (14400, 140, 120, 1),
           "chime": (31200, 740, 150, 0), "shutter": (8640, 200, 350, 1)}
EFFECT_HASHES = {
    "pop": "d57415753774b3c40ebcb02160c26cdff4f1588e2dcdd747ca4dbd68cc92bb72",
    "whoosh": "df07b82602ff96984af22ded49193cd11cae92271c728df8049770453f3e33b6",
    "chime": "5eecdc4c6cde1699dee1ce2c55438d03d99720e5fa83966703c36a5628f5e113",
    "shutter": "db93210ee05ae49984eb6b677413025595217fe36769a479a110f312c66b5354",
}


def effect_wav(name):
    """Build the original repository SFX pack with platform-independent PCM."""
    length, pitch, sweep, noise = EFFECTS[name]
    data = bytearray()
    rng = 49
    for index in range(length):
        rng = (1664525 * rng + 1013904223) & 0xffffffff
        phase = (index * (pitch * length + index * sweep // 2) // length) % 48000
        triangle = 24000 - 2 * abs(phase - 24000)
        if noise:
            triangle = (triangle + ((rng >> 16) - 32768) * 2) // 3
        envelope = min(index * 10, length - index)
        sample = triangle * envelope * envelope // (length * length * 3)
        data.extend(struct.pack("<h", sample))
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        wav.writeframes(data)
    return output.getvalue()


def setup_audio_assets(soundfont):
    if not soundfont.is_file():
        raise ValueError("Install the verified FluidR3 SoundFont first.")
    with soundfont.open("rb") as source:
        header = source.read(12)
    if header[:4] != b"RIFF" or header[8:] != b"sfbk":
        raise ValueError("The audio bank is not an SF2 SoundFont.")
    (CACHE / "sfx").mkdir(parents=True, exist_ok=True)
    bank = CACHE / "soundfont.sf2"
    if soundfont.resolve() != bank.resolve():
        shutil.copyfile(soundfont, bank)
    for name, expected in EFFECT_HASHES.items():
        data = effect_wav(name)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"Audio pack checksum mismatch for {name}.wav")
        destination = CACHE / "sfx" / f"{name}.wav"
        if not destination.exists():
            destination.write_bytes(data)
        if hashlib.sha256(destination.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Existing {destination} differs from the verified SFX pack.")
    print("Audio pack ready. Original MIDI music scores, FluidR3 SoundFont, and four verified effects.")


def midi_music(destination, theme, score, topic_id, seconds):
    soundfont = CACHE / "soundfont.sf2"
    if not soundfont.is_file():
        return False
    import mido

    beat, chords, motif, percussion, _ = score
    rng = random.Random(topic_id)
    root_shift = rng.choice((-2, 0, 2))
    midi = mido.MidiFile()
    track = midi.add_track()
    track.append(mido.MetaMessage("set_tempo", tempo=round(beat * 1_000_000)))
    for channel, program in enumerate(PROGRAMS[theme]):
        track.append(mido.Message("program_change", channel=channel, program=program))
    ticks = midi.ticks_per_beat
    events = []
    groove_gain = .65 + .35 * percussion

    def add_note(position, channel, note, velocity, duration):
        start = round(position * ticks)
        vel = max(1, min(127, round(velocity)))
        events.extend(((start, channel, note, vel),
                       (start + round(duration * ticks), channel, note, 0)))

    for index in range(int(seconds / beat) + 1):
        bar_idx = (index // 4) % len(chords)
        chord = chords[bar_idx]
        beat_in_bar = index % 4
        melody_idx = (1 + motif[beat_in_bar]) % len(chord)
        melody_note = chord[melody_idx] + 12
        if bar_idx == len(chords) - 1 and beat_in_bar == 3:
            melody_note = chord[min(len(chord) - 1, melody_idx + 1)] + 12
        notes = [(1, melody_note, 68 + rng.randint(-6, 6), .65)]
        if beat_in_bar in (1, 3) and rng.random() < .75:
            passing = chord[(melody_idx + 1) % len(chord)] + 12
            add_note(index + .5, 1, passing + root_shift, 50 + rng.randint(-5, 5), .38)
        if beat_in_bar == 0:
            notes += [(0, note, 48 + rng.randint(-4, 4), 3.8) for note in chord]
        for channel, note, velocity, duration in notes:
            add_note(index, channel, note + root_shift, velocity, duration)
        backbeat = index % 2
        drum = (37 if theme in {"felt piano", "slow instrumental swell"} else 38) if backbeat else 36
        add_note(index, 9, drum, (49 if backbeat else 75) * groove_gain + rng.randint(-4, 4), .16)
        if index % 8 == 0:
            add_note(index, 9, 46, 34 * groove_gain, .35)
        for offset, velocity in ((0, 43), (.5, 29)):
            add_note(index + offset, 9, 42, (velocity + rng.randint(-5, 5)) * groove_gain, .10)
        if beat_in_bar in (0, 1, 3):
            offset = 0 if beat_in_bar == 0 else .5
            bass = chord[0] + root_shift - (12 if chord[0] > 47 else 0)
            add_note(index + offset, 2, bass + (7 if beat_in_bar == 3 else 0), 62 + rng.randint(-4, 4), .42)
    previous = 0
    for position, channel, note, velocity in sorted(events):
        track.append(mido.Message("note_on", channel=channel, note=note, velocity=velocity,
                                  time=position - previous))
        previous = position
    native = secret("FLUIDSYNTH_EXE") or shutil.which("fluidsynth") or next(
        (str(path) for path in (CACHE / "fluidsynth").rglob("fluidsynth.exe")), "")
    if native:
        midi_path = destination.with_suffix(".mid")
        midi.save(midi_path)
        subprocess.run([native, "-ni", "-F", str(destination), "-r", "44100",
                        str(soundfont), str(midi_path)], check=True, capture_output=True)
        return True

    import fluidsynth

    synth = fluidsynth.Synth(samplerate=44100)
    try:
        bank = synth.sfload(str(soundfont))
        if bank < 0:
            raise ValueError("Unable to load the configured SoundFont.")
        for channel, program in enumerate(PROGRAMS[theme]):
            synth.program_select(channel, bank, 0, program)
        synth.program_select(9, bank, 128, 0)
        with wave.open(str(destination), "wb") as output:
            output.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
            for message in midi:
                count = round(message.time * 44100)
                if count:
                    output.writeframes(synth.get_samples(count).tobytes())
                if message.type == "note_on":
                    if message.velocity:
                        synth.noteon(message.channel, message.note, message.velocity)
                    else:
                        synth.noteoff(message.channel, message.note)
    finally:
        synth.delete()
    return True


def transition_cues(visual_timeline, outro):
    """Place low-peak accents while leaving room around the opening and outro."""
    cues = []
    for segment in visual_timeline:
        time = segment["start_time"]
        if time < .45 or time >= outro - .45:
            continue
        callout = not segment["part"] and (segment.get("callout_stat") or segment.get("visual_type") == "callout_card")
        if callout:
            cue = (time, "pop", .16, -27, True)
        elif segment.get("visual_type") == "archival" and not segment["part"] and (CACHE / "sfx" / "shutter.wav").is_file():
            cue = (time, "shutter", .18, -30, False)
        else:
            cue = (time, "whoosh", .24, -31, False)
        if cues and time - cues[-1][0] < .45:
            if callout and not cues[-1][-1] and (len(cues) == 1 or time - cues[-2][0] >= .45):
                cues[-1] = cue
            continue
        cues.append(cue)
    return [cue[:4] for cue in cues]


def lyria_track(destination, seconds, theme):
    from google import genai
    from google.genai import types
    from src.core.rate_limiter import MODEL_POOLS, reserve_model

    model = MODEL_POOLS["music"][0]
    key = secret("GEMINI_FREE_API_KEY").strip()
    if not key or not reserve_model(model, 180):
        return False
    byte_count = round(seconds * 48000) * 4

    async def collect():
        audio = bytearray()
        async with genai.Client(api_key=key, http_options={"api_version": "v1beta"}).aio as client:
            async with client.live.music.connect(model=f"models/{model}") as session:
                await session.set_weighted_prompts(prompts=[types.WeightedPrompt(
                    text=f"Instrumental documentary underscore. {theme}. Calm under narration. No voices.", weight=1)])
                await session.play()
                while len(audio) < byte_count:
                    async for message in session.receive():
                        content = message.server_content
                        for chunk in (content.audio_chunks or ()) if content else ():
                            audio.extend(chunk.data or b"")
                        if len(audio) >= byte_count:
                            break
                    await asyncio.sleep(.02)
        return audio

    async def collect_bounded():
        return await asyncio.wait_for(collect(), timeout=seconds * 1.5 + 25)

    pcm = asyncio.run(collect_bounded())
    with wave.open(str(destination), "wb") as track:
        track.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
        track.writeframes(pcm[:byte_count])
    return True


def master(ffmpeg, narration, seconds, topic, theme, score, cues, *, visual_timeline=(), online_music=False):
    folder = CACHE / "music" / theme
    tracks = sorted(path for path in folder.glob("*") if path.suffix.lower() in {".mp3", ".wav"})
    if not tracks:
        tracks = sorted(path for path in (CACHE / "music").rglob("*")
                        if path.is_file() and path.suffix.lower() in {".mp3", ".wav"})
    source = random.Random(topic["id"]).choice(tracks) if tracks else None
    music = "local track" if source else "narration only"
    if online_music and flag("ENABLE_LYRIA_REALTIME"):
        try:
            target = narration.with_name("lyria.wav")
            if lyria_track(target, seconds, theme):
                source, music = target, "Lyria RealTime"
        except Exception as error:
            print(f"Lyria unavailable ({type(error).__name__}); using local music.", file=sys.stderr)
    if not source:
        target = narration.with_name("score.wav")
        try:
            if midi_music(target, theme, score, topic["id"], seconds):
                source, music = target, "SoundFont MIDI"
        except (ImportError, ValueError, OSError, subprocess.CalledProcessError) as error:
            print(f"SoundFont unavailable ({type(error).__name__}); continuing with narration.", file=sys.stderr)
    require_pack = secret("SHORTS_REQUIRE_AUDIO") == "true"
    if require_pack and not source:
        raise ValueError("The hosted renderer could not produce its configured music.")
    cmd = [ffmpeg, "-v", "error", "-y", "-i", str(narration)]
    graph = ["[0:a]aformat=sample_rates=48000:channel_layouts=stereo[voice]"]
    mix = ["[voice]"]
    next_input = 1
    if source:
        cmd += ["-stream_loop", "-1", "-i", str(source)]
        graph[0] = graph[0].replace("[voice]", ",asplit=2[voice][key]")
        space = "aecho=0.8:0.88:55:0.22," if music == "SoundFont MIDI" else ""
        fade_in, fade_out = (.04, .04) if topic.get("loop") else (.25, .6)
        graph += [
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=0:{seconds},"
            f"highpass=f=65,{space}volume=0.47,afade=t=in:d={fade_in},afade=t=out:st={max(0, seconds - fade_out)}:d={fade_out}[bed]",
            "[bed][key]sidechaincompress=threshold=0.025:ratio=5:attack=25:release=330[duck]",
        ]
        mix.append("[duck]")
        next_input += 1
    effect = topic.get("episode_plan", {}).get("sound", "sweep")
    cue_count = 0
    reveal, outro = cues
    accents = transition_cues(visual_timeline, outro)
    opening_pop = visual_timeline and visual_timeline[0].get("callout_stat")
    cue_plan = [(0, "pop", .16, -27) if opening_pop else (0, "whoosh", .30, -21)]
    if not topic.get("loop"):
        cue_plan.append((outro, "chime", .65, -16))
    if not any(abs(time - reveal) < .45 for time, *_ in accents):
        cue_plan.append((reveal, {"sweep": "whoosh", "pop": "pop", "chime": "chime"}[effect], .65, -19))
    peaks = {}
    placed_accents = []
    for (time, filename, duration, target), transition in sorted(
        [(cue, False) for cue in cue_plan] + [(cue, True) for cue in accents]
    ):
        path = CACHE / "sfx" / f"{filename}.wav"
        if path.is_file():
            key = (path, duration)
            if key not in peaks:
                analysis = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path), "-t", str(duration),
                                           "-af", "volumedetect", "-f", "null", "-"],
                                          capture_output=True, text=True, check=True)
                peak = re.search(r"max_volume:\s*(-?[\d.]+) dB", analysis.stderr)
                peaks[key] = float(peak[1]) if peak else 0
            gain = min(9, target - peaks[key])
            cmd += ["-i", str(path)]
            label = f"[cue{next_input}]"
            graph.append(f"[{next_input}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                         f"atrim=0:{duration},volume={gain:.2f}dB,"
                         f"afade=t=out:st={duration - .08}:d=0.08,"
                         f"adelay={round(time * 1000)}:all=1{label}")
            mix.append(label)
            next_input += 1
            cue_count += 1
            if transition:
                placed_accents.append({"time": round(time, 3), "effect": filename})
    graph.append("".join(mix) + f"amix=inputs={len(mix)}:duration=first:normalize=0,"
                 "loudnorm=I=-14:TP=-1.5:LRA=11[out]")
    destination = narration.with_name("master.wav")
    if require_pack and not cue_count:
        raise ValueError("The hosted renderer found no usable sound effects.")
    subprocess.run(cmd + ["-filter_complex", ";".join(graph), "-map", "[out]", "-ar", "48000",
                          "-ac", "2", "-t", str(seconds), str(destination)], check=True)
    return destination, {"music": music, "sfx_cues": cue_count, "transition_sfx": placed_accents,
                         "track": source.name if music == "local track" else None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Prepare the verified local audio pack.")
    parser.add_argument("--soundfont", type=Path, required=True)
    setup_audio_assets(parser.parse_args().soundfont)
