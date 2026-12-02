"""A draft-only hybrid example using two reviewed NASA camera sequences."""

from uuid import uuid4
import subprocess

import imageio_ffmpeg

from src.media import footage
from src.pipeline import shorts
from src.pipeline.storyboard import CLIPS, validate_visual_beats


def render_pilot():
    hook = "Cassini filmed Jupiter's cloud bands in motion."
    explanation = (
        "Zoom out in a model, and you can follow a moon around a planet. "
        "On Mars, Curiosity filmed sunset. "
        "A cutaway separates the surface from the thin atmosphere sunlight passes through."
    )
    beats = validate_visual_beats([
        {"beat_id": 0, "anchor_text": "Cassini filmed Jupiter's", "visual_type": "archival",
         "visual_mode": "footage", "search_query": "Jupiter Cassini cloud bands"},
        {"beat_id": 1, "anchor_text": "Zoom out in a model", "visual_type": "diagram",
         "visual_mode": "threejs", "search_query": "Jupiter moon orbit",
         "threejs_spec": {"template": "orbital_mechanism", "subject": "planet", "effect": "orbit_highlight",
                          "cue_word": "follow a moon", "props": {
             "title": "A moon in orbit", "subject": "Schematic view · not to scale",
             "labels": ["Orbiting moon", "Planet"], "density": .25, "speed": .67,
         }}},
        {"beat_id": 2, "anchor_text": "On Mars Curiosity", "visual_type": "archival",
         "visual_mode": "footage", "search_query": "Mars Curiosity sunset"},
        {"beat_id": 3, "anchor_text": "A cutaway separates", "visual_type": "diagram",
         "visual_mode": "threejs", "search_query": "Mars atmosphere cutaway",
         "threejs_spec": {"template": "cutaway_diagram", "subject": "planet", "effect": "split_apart",
                          "cue_word": "separates the surface", "props": {
             "title": "Through the atmosphere", "subject": "Schematic layers · not to scale",
             "labels": ["Interior", "Surface", "Atmosphere"],
         }}},
    ], [hook, explanation])
    archive = {}
    for beat_id, clip_id in ((0, "jupiter-spin"), (2, "mars-sunset")):
        path = footage.cache_file(clip_id)
        if not path.is_file():
            raise ValueError(f"Cache the NASA sequence with setup-footage --topic {clip_id}.")
        clip = CLIPS[clip_id]
        archive[beat_id] = {
            "kind": "video", "path": path, "provider": "nasa", "credit": clip["credit"],
            "source": clip["source"], "context_label": clip["label"], "hold_last": True,
        }
    topic = {
        "id": "threejs-planet-camera-pilot", "title": "From Spacecraft Cameras to 3D Models",
        "category": "Space", "scene": "discovery", "color": "#83D5FA", "format": "story",
        "beats": [hook, explanation], "labels": ["CAMERA VIEW", "FOOTAGE + 3D MODELS"], "aliases": [],
        "source": CLIPS["mars-sunset"]["source"],
        "discovery": {"beats": beats, "instagram_tags": [], "subject_keywords": ["Jupiter", "Mars"]},
    }
    job = shorts.new_output_batch() / f'{topic["id"]}-{uuid4().hex[:8]}'
    shorts.render_job(topic, "Offline Three.js pilot", None, job, use_threejs=True, footage_overrides=archive)


def render_managed_pilot():
    from src.publishing import publish_lock

    lines = [
        "The Sun you see setting here isn't on Earth. A camera on NASA's Curiosity rover captured it from Mars.",
        "Now watch Jupiter. Cassini's camera followed cloud bands there, and a stream model shows the direction of the motion.",
        "Freeze a frame and the horizon gives you a fixed reference. Watch where the Sun sits above that line.",
        "An orbit diagram answers a different question. Follow the moon all the way around the planet.",
        "The images can show where something moved. A diagram makes the viewing angle easier to understand.",
        "Time is the other clue. Separate camera frames condense a much longer event into a few seconds of playback.",
        "The next time you see a spacecraft movie, look for the clock and the camera angle. They tell you what changed.",
    ]
    captures = [
        (0, "mars-sunset", None), (1, "jupiter-spin", None), (2, "mars-sunset", .55),
        (4, "jupiter-spin", .5), (5, "jupiter-spin", 2.2), (6, "mars-sunset", 1.15),
    ]
    modes = {1: ("original_with_3d_overlay", "micro_physics", "planet", "stream_flow", "a stream model",
                 "Direction of cloud motion", ["Illustrative flow"]),
             2: ("original_in_3d_stage", "orbital_mechanism", "sun", "radial_pulse", "fixed reference",
                 "Horizon reference", ["Stylized Sun"]),
             3: ("pure_3d_scene", "orbital_mechanism", "planet", "orbit_highlight", "Follow the moon",
                 "Orbit · schematic", ["Moon", "Planet"])}
    queries = ["Mars sunset rover", "Jupiter Cassini clouds", "Mars sunset horizon", "Moon planet orbit",
               "Jupiter camera clouds", "Jupiter Cassini sequence", "Mars rover sunset"]
    raw = []
    for i, (line, query) in enumerate(zip(lines, queries)):
        beat = {"beat_id": i, "anchor_text": " ".join(line.split()[:3]), "visual_type": "archival", "search_query": query}
        if i in modes:
            _, template, subject, effect, cue, title, labels = modes[i]
            beat.update(visual_type="diagram", visual_mode="threejs", threejs_spec={"template": template, "subject": subject,
                        "effect": effect, "cue_word": cue, "props": {"title": title, "labels": labels}})
        raw.append(beat)
    narration = [lines[0], " ".join(lines[1:])]
    beats = validate_visual_beats(raw, narration, 52)
    for beat in beats:
        if beat["beat_id"] in modes:
            beat["director_route"] = modes[beat["beat_id"]][0]
    run_id, job = publish_lock.new_run()
    archive = {}
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    for beat_id, clip_id, timestamp in captures:
        path = footage.cache_file(clip_id)
        if not path.is_file():
            raise ValueError(f"Cache the NASA sequence with setup-footage --topic {clip_id}.")
        clip = CLIPS[clip_id]
        if timestamp is not None:
            target = job.parent / f"archive-{beat_id}.jpg"
            subprocess.run([ffmpeg, "-v", "error", "-ss", str(timestamp), "-i", str(path), "-frames:v", "1",
                            "-y", str(target)], check=True, capture_output=True)
            path = target
        archive[beat_id] = {"kind": "video" if timestamp is None else "image", "path": path, "provider": "nasa",
                            "credit": clip["credit"], "source": clip["source"], "hold_last": True}
    topic = {"id": "space-camera-managed-pilot", "title": "What a Spacecraft Movie Can Tell You",
             "category": "Space", "scene": "discovery", "color": "#83D5FA", "format": "story",
             "beats": narration, "labels": ["CAMERA VIEW", "LOOK FOR THE FIXED REFERENCE"], "aliases": [],
             "source": CLIPS["mars-sunset"]["source"], "discovery": {"beats": beats, "instagram_tags": [],
             "subject_keywords": ["Jupiter", "Mars"]}}
    shorts.render_job(topic, "Offline managed pilot", 52, job, threejs_mode="ephemeral", footage_overrides=archive)
    publish_lock.register(run_id, "draft")
    meta = shorts.read_json(job / "metadata.json")
    print("Director decision table")
    for row in meta["visual_director"]:
        if row["task"] == "render_route":
            print(f'{row["beat_id"]:02d}  {row["start_time"]:5.2f}s  {row["route"]}')
    print("API request usage for this offline draft: 0")
