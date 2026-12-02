"""A draft-only hybrid example using two reviewed NASA camera sequences."""

from uuid import uuid4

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
