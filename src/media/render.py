"""Draw original science illustrations and encode narrated portrait video."""

import base64
import io
import math
from bisect import bisect_right
from functools import lru_cache
from importlib.util import find_spec
import os
import random
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path
import wave

from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageFont, ImageOps

from src.core import rate_limiter
from src.core.local_secrets import secret
from src.core.paths import ASSETS_DIR
from src.media import footage, remotion_overlays, threejs_scenes
from src.media.audio_master import master
from src.media.hindi_captions import ass_filter, build_word_timeline, cue_timestamp, topic_badge
from src.media.local_voices import windows_pcm
from src.media.visuals import keywords
from src.pipeline.production import HINDI, INDIAN_ENGLISH, SCORES, treatment
from src.pipeline import visual_director
from src.pipeline.storyboard import CLIPS, MIN_DURATION_SEC, anchor_tokens, episode, resolve_evidence_edit, resolve_visual_timeline, validate_threejs_spec

WIDTH, HEIGHT = 720, 1280
OUTPUT_SIZE = (1080, 1920)
FPS = int(secret("SHORTS_FPS") or "30")
OVERLAY_DIR = ASSETS_DIR / "overlays"
if FPS not in (30, 60):
    raise ValueError("SHORTS_FPS must be 30 or 60.")
END_CARD = "Follow and subscribe"
OUTRO_SECONDS = 2
ANSWER_PAUSE = 1.5
PALETTES = {
    "observatory": ((9, 14, 29), (10, 12, 21), "#405273", "#0D1527", 30),
    "archive": ((27, 19, 20), (25, 17, 12), "#705040", "#251B1B", 8),
    "lab": ((8, 26, 26), (9, 20, 15), "#376761", "#102824", 13),
    "ocean": ((6, 20, 34), (6, 28, 29), "#37657B", "#0B2537", 42),
    "copper": ((37, 20, 16), (66, 36, 23), "#C68458", "#44271C", 10),
    "paper": ((52, 36, 32), (89, 67, 49), "#C9A880", "#49362B", 4),
}

DELIVERY = {
    "documentary": (.50, .36),
    "precise": (.42, .23),
    "curious": (.57, .42),
    "gentle": (.46, .32),
}


def think_line(topic):
    prompts = ("Think about it.", "Take a guess.", "What’s your hunch?", "Any guesses?")
    return random.Random(topic.get("id", "") + ":prompt").choice(prompts)


def spoken_plan(topic, beats):
    """Share the audio and caption schedule for a topic's editorial format."""
    style = topic.get("format", "quiz")
    # A stable choice keeps the audio, captions and export in sync.
    natural = topic.get("id") == "jupiter-spin" or (
        style in {"quiz", "myth"} and random.Random(topic.get("id", "") + ":hook").random() < .4
    )
    episode_plan = topic.get("episode_plan")
    plan = [] if natural and not episode_plan else [("hook", beats[0], .14)]
    question = episode_plan["opening"] == "question" if episode_plan else style == "quiz" and not natural
    if question:
        plan.append(("pause", think_line(topic), .18))
    parts = re.split(r"(?<=[a-z0-9]\.)(?=\s+[A-Z])\s+|(?<=।)\s+", beats[1])
    # Keep brief replies such as “No.” attached to the explanation.
    if len(parts) > 1 and len(parts[0].split()) < 4:
        parts[:2] = [" ".join(parts[:2])]
    reveal_gap = ANSWER_PAUSE if question else .25
    return plan + [("answer", text, reveal_gap if i == 0 else .20) for i, text in enumerate(parts)]


def font(size, bold=False, serif=False):
    names = ("arialbd.ttf", "DejaVuSans-Bold.ttf") if bold else ("arial.ttf", "DejaVuSans.ttf")
    if serif:
        names = ("timesbd.ttf", "DejaVuSerif-Bold.ttf") + names
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


def motion_cues(topic, beats, timings, seconds):
    reveal = next(start for (role, _, _), (start, _) in zip(spoken_plan(topic, beats), timings)
                  if role == "answer")
    return (reveal, seconds if topic.get("loop") else seconds - OUTRO_SECONDS)


def wrap(text, face, width):
    lines = [""]
    for word in text.split():
        line = (lines[-1] + " " + word).strip()
        if lines[-1] and face.getlength(line) > width:
            lines.append(word)
        else:
            lines[-1] = line
    return "\n".join(lines)


def circle(draw, x, y, radius, fill=None, outline=None, width=1):
    draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill, outline, width)


def ease_cubic(value):
    value = max(0, min(1, value))
    return 4 * value ** 3 if value < .5 else 1 - (-2 * value + 2) ** 3 / 2


@lru_cache(maxsize=8)
def _radial_canvas(size, color):
    import numpy as np

    width, height = size
    rgb = ImageColor.getrgb(color) if isinstance(color, str) else color
    y = np.linspace(-1.0, 1.0, height, dtype=np.float32)[:, None]
    x = np.linspace(-1.0, 1.0, width, dtype=np.float32)[None, :]
    glow = np.clip(1.0 - np.hypot(x * 0.9, (y + 0.08) * 1.1), 0.0, 1.0) ** 1.6
    lift = np.array([18.0, 22.0, 30.0], dtype=np.float32)
    pixels = np.clip(np.array(rgb, dtype=np.float32) + glow[..., None] * lift, 0, 255).astype(np.uint8)
    return Image.fromarray(pixels, mode="RGB")


@lru_cache(maxsize=8)
def _rounded_mask(size, radius=32):
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
    return mask


@lru_cache(maxsize=8)
def _frame_shadow(size):
    inset = 30
    shadow = Image.new("L", (size[0] + 2 * inset, size[1] + 2 * inset))
    shadow.paste(_rounded_mask(size).point(lambda value: value * .6), (inset, inset))
    return shadow.filter(ImageFilter.GaussianBlur(10)), inset


class SupersampledShapes:
    """Scale the existing illustration coordinates onto an antialiased art plane."""

    scale = 3
    top = 280

    def __init__(self, color):
        self.image = _radial_canvas((WIDTH * self.scale, 520 * self.scale), color).copy()
        self.draw = ImageDraw.Draw(self.image)

    def points(self, coords):
        if isinstance(coords[0], (tuple, list)):
            return [tuple(self.points(point)) for point in coords]
        return tuple(round((value - (self.top if i % 2 else 0)) * self.scale)
                     for i, value in enumerate(coords))

    def ellipse(self, box, fill=None, outline=None, width=1):
        self.draw.ellipse(self.points(box), fill, outline, width * self.scale)

    def arc(self, box, start, end, *, fill, width=1):
        self.draw.arc(self.points(box), start, end, fill, width * self.scale)

    def polygon(self, points, *, fill):
        self.draw.polygon(self.points(points), fill)

    def line(self, points, *, fill, width=1):
        self.draw.line(self.points(points), fill, width * self.scale, joint="curve")


def camera_shot(image, size, time, duration, zoom=.12, *, reframe=0, zoom_in=True, drift=False):
    motion = ease_cubic(time / max(.1, duration))
    zoom_progress = .58 if drift else motion if zoom_in else 1.0 - motion
    aspect = size[0] / size[1]
    width = min(image.width, image.height * aspect) / (1 + .16 * bool(reframe) + zoom * zoom_progress)
    height = width / aspect
    x = (image.width - width) * (.65 - .3 * motion if reframe % 2 else .35 + .3 * motion)
    y = (image.height - height) * (.58 - .16 * motion if drift else .58 if reframe % 2 else .42)
    return image.transform(size, Image.Transform.EXTENT, (x, y, x + width, y + height),
                           Image.Resampling.BICUBIC)


@lru_cache(maxsize=4)
def visual_shade(size):
    mask = Image.new("L", (1, size[1]))
    height = max(1, size[1] - 1)
    values = []
    for row in range(size[1]):
        frac = row / height
        top_vignette = round(68 * max(0.0, (.18 - frac) / .18) ** 1.6)
        bottom_vignette = round(92 * max(0.0, (frac - .52) / .48) ** 1.8)
        values.append(min(255, max(top_vignette, bottom_vignette)))
    mask.putdata(values)
    return mask.resize(size)


def native_coordinates(coords):
    scale = OUTPUT_SIZE[0] / WIDTH
    if isinstance(coords[0], (tuple, list)):
        return [native_coordinates(point) for point in coords]
    return tuple(round(value * scale) for value in coords)


def native_font(size, bold=False):
    return font(round(size * OUTPUT_SIZE[0] / WIDTH), bold)


class NativeOverlay:
    """Draw UI coordinates directly on the output canvas."""

    def __init__(self, image):
        self.draw = ImageDraw.Draw(image)

    def text(self, point, text, **kwargs):
        self.draw.text(native_coordinates(point), text, **kwargs)

    def multiline_text(self, point, text, **kwargs):
        self.draw.multiline_text(native_coordinates(point), text, **kwargs)

    def rectangle(self, coords, **kwargs):
        self.draw.rectangle(native_coordinates(coords), **kwargs)

    def polygon(self, points, *, fill):
        self.draw.polygon(native_coordinates(points), fill=fill)

    def rounded_rectangle(self, coords, *, radius, width=1, **kwargs):
        scale = OUTPUT_SIZE[0] / WIDTH
        self.draw.rounded_rectangle(native_coordinates(coords), radius=round(radius * scale),
                                    width=round(width * scale), **kwargs)

    def line(self, coords, *, fill, width=1):
        self.draw.line(native_coordinates(coords), fill=fill, width=round(width * OUTPUT_SIZE[0] / WIDTH))

    def ellipse(self, coords, *, outline, width=1):
        self.draw.ellipse(native_coordinates(coords), outline=outline,
                          width=round(width * OUTPUT_SIZE[0] / WIDTH))


def draw_evidence_edit(draw, edit, time, accent, *, comparison=True):
    """Keep a subject marker across cuts and reveal the comparison with the narration."""
    draw.rounded_rectangle((487, 124, 645, 173), radius=16, fill="#101A2B", outline=accent)
    if edit["symbol"] == "planet":
        draw.ellipse((502, 140, 520, 158), outline=accent, width=2)
        draw.line(((499, 155), (523, 144)), fill=accent, width=2)
    else:
        draw.line(((499, 151), (523, 151)), fill=accent, width=2)
        draw.line(((511, 141), (511, 159)), fill=accent, width=2)
        draw.line(((507, 159), (515, 159)), fill=accent, width=2)
    draw.text((530, 149), edit["anchor_label"], font=native_font(13, True), fill=accent, anchor="lm")
    if not comparison or time < edit["rows"][0]["start_time"] or time >= edit["end_time"]:
        return
    draw.rounded_rectangle((74, 193, 646, 321), radius=16, fill="#101A2B", outline="#33455C")
    draw.text((93, 214), edit["heading"], font=native_font(14, True), fill="#F7F3EA", anchor="lm")
    draw.text((625, 214), edit["source_label"], font=native_font(11, True), fill=accent, anchor="rm")
    maximum = max(row["value"] for row in edit["rows"])
    for index, row in enumerate(edit["rows"]):
        if time < row["start_time"]:
            continue
        y = 249 + 41 * index
        progress = ease_cubic((time - row["start_time"]) / .35)
        draw.text((93, y), row["label"], font=native_font(18, True), fill="#F7F3EA", anchor="lm")
        draw.rounded_rectangle((237, y - 5, 536, y + 5), radius=5, fill="#283850")
        width = round(299 * row["value"] / maximum * progress)
        if width:
            draw.rounded_rectangle((237, y - 5, 237 + width, y + 5), radius=5, fill=accent)
        draw.text((625, y), f'{row["value"]} {edit["unit"]}', font=native_font(20, True), fill=accent, anchor="rm")


def place_visual(shot, position, time, *, portrait=False, full_bleed=False):
    opening_scale = ease_cubic(time / .075) if time < .075 else 1 - ease_cubic((time - .075) / .225)
    punch = .09 * opening_scale
    if portrait or full_bleed:
        if shot.size != OUTPUT_SIZE:
            shot = ImageOps.fit(shot, OUTPUT_SIZE, Image.Resampling.LANCZOS)
        img = camera_shot(shot, OUTPUT_SIZE, 1, 1, zoom=punch) if punch else shot.copy()
        img.paste((8, 12, 23), (0, 0, *OUTPUT_SIZE), visual_shade(OUTPUT_SIZE))
        return img
    small = ImageOps.fit(shot, (270, 480), Image.Resampling.BILINEAR)
    blur = small.filter(ImageFilter.GaussianBlur(18))
    backdrop = Image.blend(blur, Image.new("RGB", blur.size, (8, 12, 23)), .55)
    img = backdrop.resize(OUTPUT_SIZE, Image.Resampling.BILINEAR)
    if punch:
        shot = camera_shot(shot, shot.size, 1, 1, zoom=punch)
    framed_size = (round(shot.width * .92), round(shot.height * .92))
    x = position[0] + (shot.width - framed_size[0]) // 2
    y = position[1] + (shot.height - framed_size[1]) // 2
    shot = shot.resize(framed_size, Image.Resampling.LANCZOS)
    shadow, inset = _frame_shadow(framed_size)
    img.paste((0, 0, 0), (x - inset, y - inset + 10, x - inset + shadow.width, y - inset + 10 + shadow.height), shadow)
    img.paste(shot, (x, y), _rounded_mask(framed_size))
    return img


def place_photo(source):
    """Fit the entire photo over a soft background without cropping its edges."""
    small = ImageOps.fit(source, (270, 480), Image.Resampling.BILINEAR)
    blur = small.filter(ImageFilter.GaussianBlur(18))
    backdrop = Image.blend(blur, Image.new("RGB", blur.size, (8, 12, 23)), .55)
    frame = backdrop.resize(OUTPUT_SIZE, Image.Resampling.BILINEAR)
    photo = ImageOps.contain(source, OUTPUT_SIZE, Image.Resampling.LANCZOS)
    frame.paste(photo, ((frame.width - photo.width) // 2, (frame.height - photo.height) // 2))
    return frame


@lru_cache(maxsize=72)
def lunar_sphere(phase):
    """Project a lit, rotating procedural sphere. This is a diagram, not a lunar map."""
    image = Image.new("RGBA", (84, 84))
    pixels = image.load()
    for row in range(84):
        ny = (row - 41.5) / 40
        for column in range(84):
            nx = (column - 41.5) / 40
            radius_squared = nx * nx + ny * ny
            if radius_squared <= 1:
                nz = math.sqrt(1 - radius_squared)
                longitude = math.atan2(nx, nz) + phase * .08
                texture = 10 * math.sin(longitude * 8 + ny * 9) + 5 * math.cos(longitude * 19 - ny * 16)
                illumination = max(0, -.56 * nx - .28 * ny + .76 * nz)
                gray = round(52 + 156 * illumination + texture)
                pixels[column, row] = (gray, gray, min(255, gray + 11), 255)
    return image


def illustration(draw, scene, accent, time, beat):
    x, y = 348, 542
    muted = "#33496C"
    if scene == "orbit":
        draw.ellipse((121, y - 105, 575, y + 105), outline=muted, width=3)
        circle(draw, x, y, 56, "#FFB65C")
        circle(draw, x - 12, y - 14, 24, "#FFD98C")
        theta = time * .82 - 1
        px, py = x + 226 * math.cos(theta), y + 105 * math.sin(theta)
        circle(draw, px, py, 32, "#D99164")
        draw.arc((px - 32, py - 32, px + 32, py + 32), 110, 250, fill=accent, width=5)
    elif scene in {"eclipse", "distance"}:
        offset = (30 * (1 - math.cos(time * .4))) if scene == "distance" else 36 * (1 - beat)
        if scene == "eclipse":
            draw.polygon([(255, y - 65), (546, y - 27), (546, y + 27), (255, y + 65)], fill="#291D37")
            for dy in (-64, 64):
                draw.line((130, y + dy, 244, y + dy, 531, y + dy * .18), fill="#B36560", width=3)
            circle(draw, 125, y, 42, "#FFBD69")
        else:
            draw.line((248, y, 477 + offset, y), fill=muted, width=4)
        circle(draw, 255 if scene == "eclipse" else 198, y, 66, "#3976B3", "#85CEF1", 3)
        earth_x = 255 if scene == "eclipse" else 198
        draw.arc((earth_x - 48, y - 54, earth_x + 46, y + 53), 105, 284, fill="#63CEBA", width=10)
        circle(draw, 477 + offset, y, 40, accent)
        circle(draw, 466 + offset, y - 9, 11, "#8A709C" if scene == "distance" else "#B9574D")
    elif scene == "white-dwarf":
        radius = 89 - 15 * min(1, time / 7)
        for glow in range(5, 0, -1):
            circle(draw, x, y, radius + glow * 10, (30 + (5 - glow) * 13, 27 + (5 - glow) * 14, 58 + (5 - glow) * 17))
        circle(draw, x, y, radius, "#E9E8FF", accent, 4)
        if beat:
            for angle in (0, math.pi / 2, math.pi, math.pi * 1.5):
                dx, dy = math.cos(angle), math.sin(angle)
                ax, ay = x + dx * (radius + 20), y + dy * (radius + 20)
                draw.line((x + dx * 151, y + dy * 151, ax, ay), fill=accent, width=5)
                draw.polygon([(ax, ay), (ax + dx * 15 - dy * 8, ay + dy * 15 + dx * 8),
                              (ax + dx * 15 + dy * 8, ay + dy * 15 - dx * 8)], fill=accent)
    elif scene == "trajectory":
        draw.ellipse((143, y - 116, 553, y + 116), outline="#587294", width=3)
        circle(draw, x, y, 75, "#295887", "#8ABCCD", 3)
        draw.arc((x - 53, y - 53, x + 50, y + 51), 24, 157, fill="#6FC0A6", width=12)
        angle = time * .7
        px, py = x + 205 * math.cos(angle), y + 116 * math.sin(angle)
        draw.polygon([(px, py - 13), (px + 13, py + 10), (px - 13, py + 10)], fill=accent)
        if beat:
            for dx in (-178, 172):
                draw.line((x + dx, y + 85, x + dx + 10, y + 94, x + dx + 24, y + 74),
                          fill="#75E2C1", width=4)
    elif scene == "flight":
        draw.line((107, 638, 595, 638), fill="#9A8068", width=5)
        for step in range(118, 594, 32):
            draw.line((step, 638, step, 650), fill="#9A8068", width=3)
        px = 150 + min(1, time / 6) * 370
        py = 588 - 105 * math.sin(math.pi * min(1, time / 6))
        for offset in (-21, 13):
            draw.line((px - 56, py + offset, px + 57, py + offset), fill=accent, width=8)
        for offset in (-41, 36):
            draw.line((px + offset, py - 22, px + offset, py + 15), fill="#D59E73", width=4)
        draw.line((px - 22, py + 17, px + 45, py + 17, px + 64, py + 5), fill="#F2E0C0", width=4)
    elif scene == "cepheid":
        for center, cycle, size in ((211, 1.8, 39), (480, 3.5, 56)):
            phase = math.sin(time * math.tau / cycle)
            circle(draw, center, y - 38, size + phase * 13, "#403865")
            circle(draw, center, y - 38, size * .61 + phase * 10, accent if center == 480 else "#A391D2")
            points = [(center - 84 + i, y + 105 - 23 * math.sin((time + i / 58) * math.tau / cycle))
                      for i in range(169)]
            draw.line(points, fill=accent, width=3)
    elif scene == "raman":
        draw.line((100, y, x - 35, y), fill=accent, width=6)
        for dx, dy in ((-23, 12), (0, -18), (25, 11)):
            circle(draw, x + dx, y + dy, 16, "#28697D", "#D6FFF7", 2)
        for ray in (-1, 1):
            draw.line((x + 39, y, 584, y + ray * 95),
                      fill="#F8B475" if beat and ray == 1 else accent, width=4)
            phase = (time * 1.4) % 1
            circle(draw, x + 39 + phase * 197, y + ray * 95 * phase, 5, "#F8F3D5")
    elif scene == "coral":
        draw.ellipse((128, 628, 569, 672), fill="#233654")
        for i, (dx, height) in enumerate(((-150, 72), (-92, 169), (-42, 121), (20, 203), (76, 156), (134, 95))):
            color = ("#D47D7C", "#FF9B8D", "#E26480")[i % 3]
            tail = (x + dx * .35, 647)
            tip = (x + dx + math.sin(time * 1.5 + i) * 5, 647 - height)
            mid = ((tail[0] + tip[0]) / 2, (tail[1] + tip[1]) / 2)
            for point, width in ((tip, 15), ((mid[0] + 37, mid[1] - 51), 10),
                                 ((mid[0] - 41, mid[1] - 34), 9)):
                draw.line((tail, mid, point), fill=color, width=width)
                circle(draw, *point, width / 2, accent if beat else color)
    elif scene == "hearts":
        for i, px in enumerate((195, 348, 501)):
            pulse = 1 + .09 * math.sin(time * 7 - i)
            color = accent if beat else muted
            points = []
            for j in range(65):
                t = math.tau * j / 64
                points.append((px + pulse * 3.5 * 16 * math.sin(t) ** 3,
                               y - pulse * 3.5 * (13 * math.cos(t) - 5 * math.cos(2 * t)
                                                  - 2 * math.cos(3 * t) - math.cos(4 * t))))
            draw.polygon(points, fill=color)
            draw.line((px, y + 69, px, y + 113), fill=color, width=3)
    elif scene == "double":
        colors = ("#F68082", "#FFC17D", "#F9E98D", "#75DFC5", "#73ABFF", "#B199FF")
        for index, color in enumerate(colors):
            for radius, tone in ((219 - index * 9, color), (301 - index * 9, colors[-index - 1])):
                draw.arc((x - radius, y + 112 - radius, x + radius, y + 112 + radius),
                         195, min(347, 274 + int(time * 26)), fill=tone, width=7)
    elif scene == "scatter":
        circle(draw, 137, y, 42, "#FFCB79")
        draw.line((179, y, x, y), fill="#FFD8A1", width=5)
        for i in range(10):
            angle = (i - 4.5) * .42
            for distance in range(25, 177, 18):
                radius = distance + (time * 28 + i * 3) % 18
                circle(draw, x + math.cos(angle) * radius, y + math.sin(angle) * radius,
                       3, accent if beat or i % 3 else "#F59480")
        circle(draw, x, y, 14, "#C0E2FF", muted, 2)
    elif scene == "rings":
        for i in range(5):
            radius = 198 - i * 15
            draw.ellipse((x - radius, y - 60 + i * 5, x + radius, y + 60 - i * 5),
                         outline=("#816D69", "#D0A888", "#EDD6A8")[i % 3], width=4)
            theta = (i + 2) * time * .26
            circle(draw, x + radius * math.cos(theta), y + (60 - i * 5) * math.sin(theta), 4, "#FFF0BB")
        circle(draw, x, y, 88, "#D6A06D", accent, 3)
        for i in range(5):
            radius = 198 - i * 15
            draw.arc((x - radius, y - 60 + i * 5, x + radius, y + 60 - i * 5),
                     0, 180, fill=("#816D69", "#D0A888", "#EDD6A8")[i % 3], width=4)
    elif scene in {"tilt", "sideways"}:
        sideways = scene == "sideways"
        circle(draw, x, y, 101, "#294B63" if sideways else "#966348", accent, 3)
        dx, dy = (126, -18) if sideways else (7, -128)
        draw.line((x - dx, y - dy, x + dx, y + dy), fill=accent, width=4)
        for index in range(4):
            offset = index * 17 - 26 + 5 * math.sin(time * 2 + index)
            if sideways:
                draw.arc((x - 28 + offset, y - 89, x + 28 + offset, y + 89), 95, 270, fill="#6EC9D6", width=3)
            else:
                draw.arc((x - 89, y - 38 + offset, x + 89, y + 38 + offset), 10, 170, fill="#E5B48B", width=4)
    elif scene == "sunset":
        sun_y = y - 69 + 80 * ease_cubic(time / 11)
        for layer in range(10, 0, -1):
            tone = (40 + (10 - layer) * 6, 54 + (10 - layer) * 8, 83 + (10 - layer) * 12)
            circle(draw, x, sun_y, 30 + layer * 9, tone)
        circle(draw, x, sun_y, 28, "#DCEAFF")
        draw.polygon([(75, 637), (170, 584), (226, 599), (317, 570), (419, 601),
                      (501, 582), (622, 633), (622, 673), (75, 673)], fill="#9B5B4E")
        draw.polygon([(75, 656), (206, 623), (343, 659), (483, 622), (622, 644),
                      (622, 677), (75, 677)], fill="#4D3748")
    else:
        circle(draw, x, y, 118, "#1B3153", "#80AFE7", 3)
        draw.line((103, y - 94, x - 104, y - 52, x + 102, y + 51), fill="#FFE5AC", width=6)
        for i, color in enumerate(("#FF8188", "#FFC878", "#F6E890", "#76E2C5", "#75AAFF", "#BF99FF")):
            end_x = 135 + int(10 * math.sin(time * 2))
            draw.line((x + 102, y + 51, x - 17, y + 116, end_x, y + 104 + i * 14),
                      fill=color, width=3)


def discovery_canvas(style, base, accent, time, label, phase, icon=None):
    img = Image.new("RGB", OUTPUT_SIZE, base)
    draw = NativeOverlay(img)
    ink = tuple(round(a * .22 + b * .78) for a, b in zip(accent, base))
    enter = ease_cubic(phase / .55)
    y = 530 + round(30 * (1 - enter))
    if style == "field-notes":
        for row in range(230, 810, 34):
            draw.line((90, row, 630, row), fill=ink, width=1)
        draw.line((95, 210, 95, 806), fill=accent, width=3)
        draw.rectangle((116, y - 94, 624, y + 98), fill=base)
    elif style == "waveform":
        for band in range(5):
            points = [(x, 345 + band * 90 + math.sin(x / 105 + time * 1.4 + band) * 32)
                      for x in range(0, 721, 12)]
            draw.line(points, fill=ink, width=3)
        draw.rectangle((70, y - 84, 650, y + 84), fill=base)
    elif style == "cut-paper":
        offset = round(18 * math.sin(time * .9))
        draw.polygon(((0, 290), (720, 220 + offset), (720, 413), (0, 500)), fill=ink)
        draw.polygon(((0, 633), (720, 545), (720, 740 + offset), (0, 810)), fill=ink)
        draw.rectangle((58, y - 98, 662, y + 98), fill=base)
    elif style == "spotlight":
        for radius in range(304, 110, -22):
            level = (304 - radius) / 194
            fill = tuple(round(a * level + b * (1 - level)) for a, b in zip(ink, base))
            draw.ellipse((360 - radius, y - radius, 360 + radius, y + radius), outline=fill, width=18)
        draw.rectangle((90, y - 82, 630, y + 82), fill=base)
    else:
        for column in range(70, 651, 48):
            for row in range(225, 807, 48):
                size = 2 + 2 * (1 + math.sin(time * 2 - column / 90 - row / 120))
                draw.ellipse((column - size, row - size, column + size, row + size), outline=ink, width=3)
        draw.rounded_rectangle((64, y - 105, 656, y + 105), radius=24, fill=base, outline=ink, width=3)
    face = native_font(round(54 + 8 * math.sin(math.pi * enter)), True)
    if icon is not None:
        x, top = native_coordinates((360, 225 + round(22 * (1 - enter))))
        img.paste(accent, (x - icon.width // 2, top, x - icon.width // 2 + icon.width, top + icon.height), icon)
    draw.multiline_text((360, y), wrap(label, face, 720), font=face, anchor="mm",
                        align="center", fill=accent)
    return img


def frames(topic, beats, timings, seconds, archive_path=None, clip=(), diagram=(),
           *, visual_timeline=(), storyboard=None, load_visual=None, load_diagram=None, icon=None, credit_icon=None,
           animate_flux=None, transition_frames=None, ffmpeg_overlays=False, archive_counts=None,
               evidence_edit=None, fps=None):
    fps = FPS if fps is None else fps
    accent = ImageColor.getrgb(topic["color"])
    theme = treatment(topic)["theme"]
    base, _, border, caption_fill, radius = PALETTES[theme]
    hindi = topic.get("language") == "hi"
    plan = spoken_plan(topic, beats)
    badge = topic_badge(topic)
    badge_font = native_font(25, True)
    badge_width = badge_font.getlength(badge) / 1.5
    photograph = None
    if archive_path:
        with Image.open(archive_path) as source:
            photograph = ImageOps.contain(source.convert("RGB"), (1080, 1080), Image.Resampling.LANCZOS)
    layout = episode(topic)[1]
    starts = [start for start, _ in timings]
    takeaway_font = native_font(35, True)
    label_font = native_font(23, True)
    reveal, outro = motion_cues(topic, beats, timings, seconds)
    answer_gap = next(gap for role, _, gap in plan if role == "answer")
    pause_start = reveal - answer_gap
    recap_start = timings[-1][1] + .15
    recap_steps = ("Light bends as it enters", "It reflects once inside",
                   "The colors exit at different angles")
    motion = topic.get("episode_plan", {}).get("motion", "underline")
    archive_duration = seconds * topic.get("archive_fraction", .73)
    contextual_clip = bool(clip and CLIPS.get(topic["id"], {}).get("start_on_last_line"))
    clip_start = timings[-1][0] if contextual_clip else 0
    coordinate_scale = OUTPUT_SIZE[0] / WIDTH
    discovery_style = (topic.get("discovery_style") or "field-notes") if visual_timeline else None
    storyboard = storyboard or {}
    shot_starts = [segment["start_time"] for segment in visual_timeline]
    card_styles = ("field-notes", "waveform", "cut-paper", "spotlight", "grid")
    starting_style = card_styles.index(discovery_style) if discovery_style in card_styles else 0
    previous_photos, labels = [], []
    previous_photo = None
    photo_toggle = {}
    photo_count = 0
    seen_photo_beats = set()
    for segment in visual_timeline:
        key = segment["beat_id"]
        previous_photos.append(previous_photo)
        if storyboard.get(key, {}).get("kind") == "image":
            previous_photo = key
            if key not in seen_photo_beats:
                seen_photo_beats.add(key)
                photo_toggle[key] = ("in", "out", "drift")[photo_count % 3]
                photo_count += 1
        labels.append(segment.get("callout_stat") or segment.get("search_query")
                      or " ".join(segment["anchor_text"].split()[:5]))

    def native_size(width, height):
        return round(width * coordinate_scale), round(height * coordinate_scale)

    photo_frames = {}

    def discovery_shot(slot, time):
        segment = visual_timeline[slot]
        elapsed = time - segment["start_time"]
        duration = segment["end_time"] - segment["start_time"]
        key, subpart = segment["beat_id"], segment["part"]
        record = load_visual(key) if key in storyboard else None
        diagram_frames = ()
        if not record and segment.get("visual_type") == "diagram":
            diagram_frames = load_diagram(key) if segment.get("diagram") and load_diagram else ()
            if diagram_frames:
                segment["diagram_template"] = segment["diagram"]["template"]
            diagram_frames = diagram_frames or diagram
        use_diagram = bool(diagram_frames)
        classification = record["kind"] if record else ""
        if classification == "video":
            offset = record.get("window_start", 0)
            origin = record.get("timeline_start", segment["start_time"])
            source_start = offset + segment["start_time"] - origin
            source_end = min(record.get("window_end", float("inf")), offset + segment["end_time"] - origin)
            source = None
            if "stream" in record:
                frame_time = time if time < segment["end_time"] else (math.ceil(segment["end_time"] * fps) - 1) / fps
                source = record["stream"].frame_at(max(0, frame_time - origin))
                if record.get("hold_last"):
                    if source is None:
                        source = record.get("last_source")
                    else:
                        record["last_source"] = source
            elif record.get("images"):
                source = record["images"][min(len(record["images"]) - 1, int(max(0, time - origin) * fps))]
            if source is not None:
                segment["rendered_as"] = "threejs" if record.get("threejs_template") else "video"
                if record.get("threejs_template"):
                    segment["threejs_template"] = record["threejs_template"]
                segment["source_start_time"] = round(source_start, 6)
                segment["source_end_time"] = round(source_end, 6)
                if time < segment["end_time"]:
                    segment["last_moving_frame"] = max(segment.get("last_moving_frame", -1), round(time * fps))
                segment["visual_provider"] = record.get("provider", "video")
                segment["full_bleed"] = True
                if record.get("threejs_template"):
                    segment["source_fps"] = record.get("capture_fps", fps)
                    return source, None
                return place_visual(source, (0, 0), time, portrait=True, full_bleed=True), record.get("context_label")
            record, classification = None, ""
        if use_diagram:
            sequence, portrait, classification = diagram_frames, False, "diagram"
        elif not record:
            same_label = slot and labels[slot].casefold() == labels[slot - 1].casefold()
            if icon and credit_icon:
                credit_icon()
            style = card_styles[(starting_style + slot) % len(card_styles)]
            label = labels[slot]
            if same_label and not segment.get("callout_stat"):
                label = " ".join(segment["anchor_text"].split()[:5])
            segment.setdefault("rendered_as", "callout_card")
            return discovery_canvas(style, base, accent, time, label, elapsed, icon), None
        else:
            sequence, portrait = record["images"], record["portrait"]
        segment["rendered_as"] = classification
        if record:
            segment["visual_provider"] = record.get("provider", classification)
        framing = subpart if classification != "image" else 0
        if framing and not use_diagram:
            segment["reframed"] = True
        position = min(1, max(0, elapsed / max(.1, duration))) * (len(sequence) - 1)
        index = int(position)
        source = sequence[index]
        if index + 1 < len(sequence) and position > index:
            source = Image.blend(source, sequence[index + 1], position - index)
        if use_diagram:
            shot = camera_shot(source, native_size(WIDTH, 405), elapsed, duration, zoom=0, reframe=0)
            return (place_visual(shot, native_size(0, 294), time, portrait=False, full_bleed=False),
                    record.get("context_label") if record else None)
        if classification == "image" and not record.get("synthetic"):
            segment["photo_framing"] = "contain"
            if key not in photo_frames:
                photo_frames[key] = place_photo(source)
            return photo_frames[key].copy(), record.get("context_label")
        move = photo_toggle.get(key, "in" if slot % 2 == 0 else "out")
        zoom = .12 if classification == "image" else .04
        segment["full_bleed"] = True
        if classification == "image":
            segment["ken_burns"] = {"in": "zoom_in", "out": "zoom_out", "drift": "drift"}[move]
        shot = None
        if animate_flux and record and record.get("provider") == "cloudflare_flux":
            if motion_paths := animate_flux(record["path"], slot, duration, move):
                frame = min(len(motion_paths) - 1, max(0, round(elapsed * fps)))
                with Image.open(motion_paths[frame]) as animated:
                    shot = animated.convert("RGB")
        if shot is None:
            shot = camera_shot(source, OUTPUT_SIZE, elapsed, duration, zoom=zoom, reframe=framing,
                               zoom_in=move == "in", drift=move == "drift")
        return (place_visual(shot, (0, 0), time, portrait=True, full_bleed=True),
                record.get("context_label") if record else None)

    total_frames = max(1, round(seconds * fps))
    transition_slot, window, outgoing_context = None, [], None
    for index in range(total_frames):
        time = index / fps
        recap = time >= recap_start
        replay = topic["id"] == "rainbow-split" and bool(diagram) and outro - recap_start >= 2.4 and recap
        replay_progress = min(1, max(0, (time - recap_start) / max(.1, outro - recap_start)))
        part = max(0, bisect_right(starts, time) - 1)
        beat = int(plan[part][0] == "answer")
        show_clip = (bool(clip) and clip_start <= time < clip_start + len(clip) / fps
                     and (contextual_clip or time < archive_duration))
        archive_shot = show_clip or (photograph is not None and time < archive_duration)
        opacity = (ease_cubic((time - clip_start) / .45) if contextual_clip and show_clip
                   else ease_cubic((archive_duration - time) / .65) if archive_shot else 0)
        active_segment = None
        visual_context = None
        if opacity < 1 and discovery_style:
            slot = bisect_right(shot_starts, time) - 1
            active_segment = visual_timeline[slot]
            img, visual_context = discovery_shot(slot, time)
            transition = min(.24, (active_segment["end_time"] - active_segment["start_time"]) / 2)
            blend = ease_cubic((time - shot_starts[slot]) / transition)
            if (slot and blend < 1 and visual_timeline[slot - 1]["beat_id"] != active_segment["beat_id"]
                    and not storyboard.get(active_segment["beat_id"], {}).get("continues_previous_clip")):
                first = math.ceil(shot_starts[slot] * fps)
                if transition_frames and transition_slot != slot:
                    transition_slot = slot
                    count = math.ceil((shot_starts[slot] + transition) * fps) - first
                    outgoing, outgoing_context = discovery_shot(slot - 1, shot_starts[slot])
                    if count > 1:
                        inputs = (discovery_shot(slot, (first + step) / fps)[0] for step in range(count))
                        window = transition_frames(outgoing, inputs, count, slot)
                    else:
                        window = []
                if transition_slot == slot and 0 <= index - first < len(window):
                    img = window[index - first]
                else:
                    outgoing, outgoing_context = discovery_shot(slot - 1, time)
                    img = Image.blend(outgoing, img, blend)
                if blend < .5:
                    active_segment, visual_context = visual_timeline[slot - 1], outgoing_context
            elif window:
                window = []
        elif opacity < 1 and diagram and beat and not evidence_edit:
            diagram_frame = min(len(diagram) - 1, max(0, round((time - reveal) * fps)))
            if replay:
                diagram_frame = round(replay_progress * (len(diagram) - 1))
            shot = camera_shot(diagram[diagram_frame], native_size(WIDTH, 456),
                               time - reveal, max(1, seconds - reveal), zoom=.07)
            img = place_visual(shot, native_size(0, 300), time)
        elif opacity < 1:
            if layout in {"space film", "experiment"}:
                stage = SupersampledShapes(base)
                illustration(stage, topic["scene"], accent, time, beat)
                if topic["scene"] == "distance":
                    moon = lunar_sphere(time * 4)
                    offset = 30 * (1 - math.cos(time * .4))
                    moon = moon.resize((252, 252), Image.Resampling.LANCZOS)
                    stage.image.paste(moon, stage.points((477 + offset - 42, 500)), moon)
                push_start = min(recap_start, seconds - 3)
                progress = min(1, max(0, (time - push_start) / max(1.2, outro - push_start)))
                ease = ease_cubic(progress)
                wide = (62, 364 if beat else 315, 645, 715 if beat else 750)
                bounds = tuple(a + (b - a) * ease for a, b in zip(wide, (96, 384, 625, 689)))
                shot = ImageOps.fit(stage.image.crop(stage.points(bounds)),
                                    native_size(WIDTH, 490), Image.Resampling.LANCZOS)
                img = place_visual(shot, native_size(0, 313 if layout == "space film" else 330), time)
            else:
                stage = SupersampledShapes(base)
                illustration(stage, topic["scene"], accent, time, beat)
                shot = ImageOps.fit(stage.image.crop(stage.points((54, 319, 646, 752))),
                                    native_size(WIDTH, 490), Image.Resampling.LANCZOS)
                img = place_visual(shot, native_size(0, 306), time)
        if archive_shot:
            if show_clip:
                frame = min(len(clip) - 1, int((time - clip_start) * fps + 1e-7))
                source = clip[frame]
            else:
                source = photograph
            portrait = source.height > source.width
            size = OUTPUT_SIZE if portrait else native_size(WIDTH, 405)
            shot = camera_shot(source, size, time, archive_duration, zoom=.08) if show_clip else None
            if show_clip:
                archive_canvas = place_visual(shot, native_size(0, 310), time, portrait=portrait)
            else:
                if "archive" not in photo_frames:
                    photo_frames["archive"] = place_photo(source)
                archive_canvas = photo_frames["archive"].copy()
            img = archive_canvas if opacity == 1 else Image.blend(img, archive_canvas, opacity)
        if archive_counts is not None and show_clip and opacity >= .5 and time - clip_start < len(clip) / fps:
            archive_counts.append(time)
        elif (active_segment and active_segment.get("rendered_as") == "video"
              and index <= active_segment.get("last_moving_frame", -1)
              and time < active_segment.get("source_end_time", float("inf"))
              - active_segment.get("source_start_time", 0) + active_segment["start_time"]):
            active_segment["actual_video_clip_sec"] = active_segment.get("actual_video_clip_sec", 0) + 1 / fps
            if archive_counts is not None:
                archive_counts.append(time)
        draw = NativeOverlay(img)
        if not hindi and (not active_segment or active_segment.get("rendered_as") != "threejs"):
            draw.rounded_rectangle((52, 124, 86 + badge_width, 173), radius=20, fill="#101A2B", outline=accent)
            draw.text((69, 149), badge, font=badge_font, fill=accent, anchor="lm")
        if evidence_edit:
            draw_evidence_edit(draw, evidence_edit, time, accent)
        if visual_context and visual_context.strip().casefold() != "illustrative stock":
            draw.text((360, 748), visual_context, font=label_font,
                      fill="#F7F3EA", anchor="mm", stroke_width=2, stroke_fill="#121827")
        if (active_segment and active_segment["rendered_as"] != "callout_card"
                and active_segment["rendered_as"] != "threejs"
                and active_segment.get("callout_stat") and not active_segment.get("stat_callout")
                and not active_segment.get("rendered_motion_graphic")):
            draw.text((360, 232), active_segment["callout_stat"], font=takeaway_font,
                      fill="#F7F3EA", anchor="mm", stroke_width=2, stroke_fill="#121827")
        if contextual_clip and show_clip and opacity > .5:
            draw.text((360, 748), CLIPS[topic["id"]]["label"], font=label_font,
                      fill="#F7F3EA", anchor="mm", stroke_width=2, stroke_fill="#121827")
        if (beat and not discovery_style and not recap and not hindi and not evidence_edit
                and not (archive_shot and (clip or photograph is not None))):
            label = topic["labels"][1]
            draw.text((348, 710), label, font=label_font if label_font.getlength(label) < 825 else native_font(20, True),
                      fill=accent, anchor="mm", stroke_width=2, stroke_fill="#121827")
            if topic["scene"] == "distance":
                draw.text((348, 755), "ILLUSTRATION · NOT TO SCALE", font=native_font(17, True), fill=accent, anchor="mm")
        caption, face = "", takeaway_font
        if recap:
            takeaway = topic["labels"][1]
            if replay:
                step = bisect_right((1.4, 2.2), diagram_frame / fps)
                takeaway = recap_steps[step]
            caption = wrap(takeaway, face, 789)
        if caption:
            if layout in {"space film", "experiment"} and not hindi:
                draw.rectangle((53, 820, 60, 905), fill=accent)
            else:
                draw.rounded_rectangle((54, 810, 642, 916), radius=radius, fill=caption_fill, outline=border, width=2)
            if not hindi:
                draw.multiline_text((348, 865), caption, font=face,
                                    fill="#F7F3EA", anchor="mm", align="center", spacing=7)
        if answer_gap == ANSWER_PAUSE and pause_start <= time < reveal:
            remaining = (reveal - time) / answer_gap
            draw.rounded_rectangle((172, 922, 548, 929), radius=3, fill="#243348")
            draw.rectangle((172, 922, 172 + 376 * remaining, 929), fill=accent)
        if reveal <= time < reveal + .9 and not hindi:
            progress = min(1, (time - reveal) / .4)
            span = round(185 * (1 - (1 - progress) ** 3))
            if motion == "pulse":
                radius = 4 + round(19 * progress)
                draw.ellipse((360 - radius, 790 - radius, 360 + radius, 790 + radius),
                             outline=accent, width=3)
            elif motion == "brackets":
                for side in (-1, 1):
                    x = 360 + side * (245 - span / 5)
                    draw.line(((x + side * 24, 776), (x, 776), (x, 803),
                               (x + side * 24, 803)), fill=accent, width=3)
            else:
                draw.line((360 - span, 791, 360 + span, 791), fill=accent, width=3)
        if not topic.get("loop") and time >= outro:
            progress = min(1, (time - outro) / .35)
            y = 930 + round(8 * (1 - progress) ** 3)
            draw.rounded_rectangle((145, y, 575, y + 60), radius=30, fill=base, outline=accent, width=2)
            draw.text((360, y + 30), END_CARD, font=native_font(27, True), fill="#F7F3EA", anchor="mm")
        if not ffmpeg_overlays:
            draw.rectangle((0, 0, WIDTH, 3), fill=base)
            draw.rectangle((0, 0, WIDTH * (index + 1) / total_frames, 3), fill=accent)
        yield img


def _trim_pcm_silence(pcm, rate, threshold=320, pad_ms=45):
    import numpy as np

    samples = np.frombuffer(pcm, dtype="<i2")
    active = np.flatnonzero(np.abs(samples) > threshold)
    if active.size == 0:
        return pcm
    pad = round(rate * pad_ms / 1000)
    start = max(0, int(active[0]) - pad)
    end = min(len(samples), int(active[-1]) + 1 + pad)
    return samples[start:end].tobytes()


def narration_speed():
    raw = secret("NARRATION_SPEED").strip() or "1.0"
    try:
        speed = float(raw)
    except ValueError:
        speed = 0
    if not .5 <= speed <= 2:
        raise ValueError("NARRATION_SPEED must be a number from 0.5 to 2.0.")
    return speed


def _gemini_tts_pcm(line, voice_name="Puck"):
    key = secret("GEMINI_FREE_API_KEY").strip()
    if not key:
        raise ValueError("GEMINI_FREE_API_KEY is empty.")
    response, _ = rate_limiter.call_model("tts", key, {
        "contents": [{"parts": [{"text": line}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice_name}}},
        },
    }, timeout=30)
    if not response.ok:
        raise ValueError(f"Gemini TTS returned HTTP {response.status_code}.")
    parts = response.json()["candidates"][0]["content"]["parts"]
    encoded = next((part["inlineData"]["data"] for part in parts if isinstance(part, dict) and "inlineData" in part), "")
    if not encoded:
        raise ValueError("Gemini TTS returned no inline audio.")
    return 24000, base64.b64decode(encoded)


def narration(beats, seconds, voice_path, destination, *, topic=None):
    topic = topic or {}
    plan = spoken_plan(topic, beats)
    gaps = [gap for _, _, gap in plan]
    direction = treatment(topic)
    expression, rhythm = DELIVERY[direction["delivery"]]
    speed = narration_speed()
    kokoro_voice = direction.get("kokoro_voice")

    def synthesize_plan(use_gemini_tts=False):
        if use_gemini_tts:
            print("Preparing narration with gemini-3.8-flash-tts.", flush=True)
            clips = []
            for index, (_, line, _) in enumerate(plan, 1):
                print(f"Synthesizing Gemini TTS {index}/{len(plan)}.", flush=True)
                rate, pcm = _gemini_tts_pcm(line)
                pad_ms = 15 if (topic.get("loop") and index == len(plan)) else 45
                clips.append(_trim_pcm_silence(pcm, rate, pad_ms=pad_ms))
            return 24000, tuple(clips)
        print(f'Preparing narration with {"Kokoro" if kokoro_voice else direction["voice"]}.', flush=True)
        if kokoro_voice:
            from src.media.local_voices import kokoro_pcm, load_kokoro

            kokoro_dir = voice_path.parent / "kokoro"
            voice = load_kokoro(kokoro_dir)
        elif direction["voice"] not in {HINDI, INDIAN_ENGLISH}:
            from piper import PiperVoice, SynthesisConfig

            if not voice_path.is_file():
                raise ValueError("Piper voice is missing. Run python shorts.py setup-voice first.")
            voice = PiperVoice.load(voice_path, use_cuda=False)

        def synthesize(index, role, line):
            print(f"Synthesizing narration {index}/{len(plan)}.", flush=True)
            if direction["voice"] == HINDI:
                recording = voice_path.parent.parent / "voiceovers" / topic["id"] / f"{index:02}.wav"
                if not recording.is_file():
                    raise ValueError(f"Record the spoken line as {recording} before rendering Hindi.")
                with wave.open(str(recording), "rb") as wav:
                    if wav.getnchannels() != 1 or wav.getsampwidth() != 2:
                        raise ValueError("Use mono, 16-bit PCM WAV recordings.")
                    return wav.getframerate(), wav.readframes(wav.getnframes())
            if direction["voice"] == INDIAN_ENGLISH:
                return windows_pcm(line, INDIAN_ENGLISH, speed, destination.parent)
            pad_ms = 15 if (topic.get("loop") and index == len(plan)) else 45
            if kokoro_voice:
                rate, pcm = kokoro_pcm(voice, line, kokoro_voice, speed, kokoro_dir)
                return rate, _trim_pcm_silence(pcm, rate, pad_ms=pad_ms)
            config = SynthesisConfig(length_scale=1.03 / speed, noise_scale=expression + (.07 if role == "hook" else 0), noise_w_scale=rhythm,
                                     volume=.90 if role == "pause" else 1)
            chunks = voice.synthesize(line, syn_config=config)
            rate = voice.config.sample_rate
            pcm = b"".join(chunk.audio_int16_bytes for chunk in chunks)
            return rate, _trim_pcm_silence(pcm, rate, pad_ms=pad_ms)

        rates, clips = zip(*(synthesize(i, role, line) for i, (role, line, _) in enumerate(plan, 1)))
        if not all(clips) or len(set(rates)) != 1:
            raise ValueError("Narration has empty chunks or inconsistent sample rates.")
        return rates[0], clips

    if topic.get("voice_backend") == "gemini" and secret("GEMINI_FREE_API_KEY").strip():
        try:
            rate, clips = synthesize_plan(use_gemini_tts=True)
        except Exception as error:
            print(f"Gemini TTS unavailable ({type(error).__name__}); falling back to local voice.", file=sys.stderr)
            rate, clips = synthesize_plan()
    else:
        rate, clips = synthesize_plan()
    audio = bytearray()
    timings = []
    end = 0
    for gap, clip in zip(gaps, clips):
        start = end + round(gap * rate)
        end = start + len(clip) // 2
        audio.extend(bytes(2 * round(gap * rate)))
        audio.extend(clip)
        timings.append((start / rate, end / rate))
    reserve = .04 if topic.get("loop") else OUTRO_SECONDS
    audio_seconds = end / rate + reserve
    measured_seconds = round(audio_seconds, 3) if topic.get("loop") else math.ceil(audio_seconds)
    if seconds is None:
        padded_seconds = max(MIN_DURATION_SEC if topic.get("discovery") else 1, measured_seconds)
    else:
        padded_seconds = max(seconds, measured_seconds)
    audio.extend(bytes(max(0, 2 * round(padded_seconds * rate) - len(audio))))
    with wave.open(str(destination), "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(audio)
    return timings


def plan_video_windows(storyboard, timeline, duration_for):
    """Assign non-overlapping windows, extending a relevant clip through adjacent gaps."""
    planned = dict(storyboard)
    specs = {segment["beat_id"]: segment for segment in timeline}
    spans = {}
    for segment in timeline:
        if "start_time" in segment and "end_time" in segment:
            first, _ = spans.get(segment["beat_id"], (segment["start_time"], None))
            spans[segment["beat_id"]] = (first, segment["end_time"])
    ordered_ids = list(dict.fromkeys(segment["beat_id"] for segment in timeline)) or sorted(planned)
    used_until, durations = {}, {}
    video_counts, last_video_pos = {}, {}
    used_image_paths = set()
    videos = {}

    for beat_pos, key in enumerate(ordered_ids):
        asset = planned.get(key)
        if not asset:
            continue
        if asset["kind"] == "image":
            img_path = str(asset["path"])
            if img_path in used_image_paths:
                planned.pop(key, None)
            else:
                used_image_paths.add(img_path)
            continue
        if asset["kind"] != "video":
            continue
        path = asset["path"]
        if path not in durations:
            durations[path] = duration_for(path)
        duration = durations[path]
        prev_pos = last_video_pos.get(path)
        if video_counts.get(path, 0) >= 2 or (prev_pos is not None and beat_pos - prev_pos < 3):
            planned.pop(key, None)
            continue
        start = used_until.get(path, 0)
        first, last = spans.get(key, (0, 4))
        position = {"early": .10, "middle": .50, "late": .85}.get(asset.get("source_position"))
        offset = asset.get("source_start_sec")
        if offset is None and position is not None:
            offset = duration * position
        if offset is not None and duration:
            proposed = min(max(0, duration - (last - first)), offset)
            start = max(start, proposed)
        end = min(start + last - first, duration) if duration else start + last - first
        if end <= start:
            planned.pop(key, None)
            continue
        planned[key] = dict(asset, window_start=start, window_end=end, timeline_start=first)
        used_until[path] = end
        video_counts[path] = video_counts.get(path, 0) + 1
        last_video_pos[path] = beat_pos
        videos.setdefault(key, asset)

    for beat_pos, key in enumerate(ordered_ids):
        spec = specs.get(key, {})
        previous = planned.get(key)
        if previous or spec.get("visual_type") in {"diagram", "callout_card"}:
            continue
        queries = [set(keywords(spec.get(field, ""))) for field in ("search_query", "fallback_video_query")]
        first, last = spans.get(key, (0, 4))
        window = last - first
        prior_key = ordered_ids[beat_pos - 1] if beat_pos else None
        prior = planned.get(prior_key, {})
        if key in spans and prior_key in spans and prior.get("kind") == "video" and not prior.get("threejs_template"):
            path = prior["path"]
            start = prior["window_end"]
            next_start = min((record["window_start"] for record in planned.values()
                              if record.get("path") == path and record.get("window_start", -1) >= start
                              and "window_start" in record), default=durations[path])
            match_text = set(keywords(prior.get("match_text") or specs.get(prior_key, {}).get("search_query", "")))
            same_source = storyboard.get(key, {}).get("path") == path
            relevant = same_source or any(query and len(query & match_text) >= min(2, len(query)) for query in queries)
            prior_covers_boundary = abs(prior["timeline_start"] + start - prior["window_start"] - first) < 1e-6
            if relevant and prior_covers_boundary and abs(spans[prior_key][1] - first) < 1e-6 and start + window <= next_start:
                planned[key] = dict(prior, window_start=start, window_end=start + window, timeline_start=first,
                                    continues_previous_clip=True)
                used_until[path] = max(used_until[path], start + window)
                last_video_pos[path] = beat_pos
                continue
        for source_id, asset in videos.items():
            path = asset["path"]
            prev_pos = last_video_pos.get(path)
            if video_counts.get(path, 0) >= 2 or (prev_pos is not None and beat_pos - prev_pos < 3):
                continue
            if durations[path] <= 8 or used_until[path] + window > durations[path]:
                continue
            match_text = set(keywords(asset.get("match_text", "") or specs.get(source_id, {}).get("search_query", "")))
            if not any(query and len(query & match_text) >= min(2, len(query)) for query in queries):
                continue
            start = used_until[path]
            planned[key] = dict(asset, window_start=start, window_end=start + window, timeline_start=first)
            used_until[path] += window
            video_counts[path] = video_counts.get(path, 0) + 1
            last_video_pos[path] = beat_pos
            break
    return planned


def flux_motion_filter(count, move, *, fps=None):
    """Render a single still to full-length subpixel Ken Burns frames."""
    fps = FPS if fps is None else fps
    width, height = OUTPUT_SIZE
    position = f"on/{max(1, count - 1)}"
    ease = f"({position})*({position})*(3-2*({position}))"
    zoom = {"in": f"1+0.12*({ease})", "out": f"1.12-0.12*({ease})", "drift": "1.07"}[move]
    x, y = (f".35+.30*({ease})", f".58-.16*({ease})") if move == "drift" else (".5", ".5")
    return (
        f"scale={width * 2}:{height * 2}:force_original_aspect_ratio=increase,"
        f"crop={width * 2}:{height * 2},"
        f"zoompan=z='{zoom}':x='(iw-iw/zoom)*({x})':y='(ih-ih/zoom)*({y})':"
        f"d={count}:s={width}x{height}:fps={fps},setsar=1"
    )


def render_flux_motion(ffmpeg, image, scratch, slot, duration, move, *, fps=None):
    fps = FPS if fps is None else fps
    directory = scratch / f"flux-motion-{slot}"
    directory.mkdir(exist_ok=True)
    count = max(2, math.ceil(duration * fps) + 1)
    result = subprocess.run(
        [ffmpeg, "-v", "error", "-y", "-filter_threads", "2", "-i", str(image),
         "-vf", flux_motion_filter(count, move, fps=fps), "-frames:v", str(count), "-q:v", "3",
         "-threads:v", "2", str(directory / "%04d.jpg")],
        capture_output=True,
    )
    paths = sorted(directory.glob("*.jpg"))
    return paths if result.returncode == 0 and len(paths) == count else ()


def xfade_frames(ffmpeg, outgoing, incoming, count, slot, scratch, *, fps=None):
    """Compose just the overlap, so narration timestamps and total runtime stay fixed."""
    fps = FPS if fps is None else fps
    width, height = OUTPUT_SIZE
    transition = ("fade", "smoothleft", "dissolve")[(slot - 1) % 3]
    with TemporaryDirectory(dir=scratch, prefix="xfade-") as folder:
        still = os.path.join(folder, "out.png")
        incoming_path = os.path.join(folder, "in.rgb")
        outgoing.save(still, compress_level=1)
        with open(incoming_path, "wb") as stream:
            for image in incoming:
                stream.write(image.tobytes())
        result = subprocess.run(
            [ffmpeg, "-v", "error", "-filter_complex_threads", "2", "-loop", "1", "-framerate", str(fps),
             "-i", still, "-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{width}x{height}",
             "-framerate", str(fps), "-i", incoming_path, "-filter_complex",
             f"[0:v]format=yuv444p,setsar=1[a];[1:v]format=yuv444p,setsar=1[b];"
             f"[a][b]xfade=transition={transition}:duration={(count - 1) / fps:.6f}:offset=0",
             "-frames:v", str(count), "-f", "rawvideo", "-pix_fmt", "rgb24", "-threads:v", "1", "-"],
            capture_output=True,
        )
    stride = width * height * 3
    if result.returncode or len(result.stdout) != count * stride:
        return []
    data = result.stdout
    return [Image.frombytes("RGB", OUTPUT_SIZE, data[offset:offset + stride]) for offset in range(0, len(data), stride)]


def local_overlay_decoder(ffmpeg, path):
    """Choose an alpha-aware WebM decoder and reject files without video."""
    try:
        info = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True,
                              text=True, errors="replace", timeout=8).stderr
    except (OSError, subprocess.TimeoutExpired):
        return None
    codec = re.search(r"Stream #.*Video: (\w+)", info)
    if not codec:
        return None
    return {"vp8": "libvpx", "vp9": "libvpx-vp9"}.get(codec[1], "") if path.suffix.lower() == ".webm" else ""


def prepare_motion_layers(ffmpeg, topic, timeline, storyboard, seconds, *, remotion=False):
    cutoff = seconds if topic.get("loop") else seconds - OUTRO_SECONDS
    source = timeline
    if remotion and not source:
        source = [{"beat_id": 0, "start_time": 0, "end_time": min(2.5, cutoff),
                   "motion_graphic": {"template": "HookTitle", "props": {"title": topic["title"][:64]}}}]
    layers, used_beats = [], set()
    alpha_folder = (OVERLAY_DIR / "alpha").resolve()
    for segment in source:
        key = segment["beat_id"]
        if key in used_beats or len(layers) == 2 or storyboard.get(key, {}).get("threejs_template"):
            continue
        start, end = segment["start_time"], min(segment["end_time"], cutoff)
        if end - start < .4:
            continue
        path, decoder, graphic_name = None, "", None
        if remotion and (graphic := segment.get("motion_graphic")):
            path = remotion_overlays.render_overlay(graphic, end - start, active=True)
            if path:
                graphic_name = graphic["template"]
                decoder = "libvpx"
        if not path and (filename := segment.get("overlay_asset")):
            candidate = (alpha_folder / filename).resolve()
            if (candidate.parent == alpha_folder and candidate.suffix.lower() in {".webm", ".mov"}
                    and candidate.is_file() and (decoder := local_overlay_decoder(ffmpeg, candidate)) is not None):
                path = candidate
                graphic_name = candidate.name
        if not path:
            continue
        used_beats.add(key)
        layers.append({"kind": "alpha", "path": path, "decoder": decoder, "start": start, "end": end})
        segment["rendered_motion_graphic"] = graphic_name

    screen_folder = (OVERLAY_DIR / "screen").resolve()
    screen = sorted(path for path in screen_folder.glob("*.mp4")
                    if path.is_file() and path.resolve().parent == screen_folder)
    still_ranges = [(seg["start_time"], min(seg["end_time"], cutoff)) for seg in timeline
                    if storyboard.get(seg["beat_id"], {}).get("kind") == "image"
                    and seg["start_time"] < cutoff]
    if screen and still_ranges:
        ambient = random.Random(topic["id"]).choice(screen)
        if local_overlay_decoder(ffmpeg, ambient) is not None:
            layers.insert(0, {"kind": "screen", "path": ambient, "ranges": still_ranges})
    return layers


def motion_layer_inputs(layers):
    args = []
    for layer in layers:
        if layer["kind"] == "screen":
            args.extend(("-stream_loop", "-1"))
        if decoder := layer.get("decoder"):
            args.extend(("-c:v", decoder))
        args.extend(("-i", str(layer["path"])))
    return args


def motion_overlay_filter(scratch, timeline, seconds, color, captions, *, loop=False, layers=(), fps=None,
                          bt709=False):
    fps = FPS if fps is None else fps
    width, height = OUTPUT_SIZE
    accent = "%02x%02x%02x" % ImageColor.getrgb(color)
    total = max(2, round(seconds * fps))
    filters = []
    base_stream = "0:v"
    for index, layer in enumerate(layers, 2):
        asset, base, composed = f"motion{index}", f"base{index}", f"composed{index}"
        if layer["kind"] == "alpha":
            start, end = layer["start"], layer["end"]
            filters.append(
                f"[{index}:v]trim=duration={end - start:.6f},setpts=PTS-STARTPTS+{start:.6f}/TB,"
                f"scale={width}:{height}:force_original_aspect_ratio=decrease,format=yuva444p,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black@0,setsar=1[{asset}]")
            filters.append(
                f"[{base_stream}][{asset}]overlay=0:0:format=auto:eof_action=pass:repeatlast=0:"
                f"enable='gte(t,{start:.6f})*lt(t,{end:.6f})'[{composed}]")
        else:
            enable = "+".join(f"gte(t,{start:.6f})*lt(t,{end:.6f})" for start, end in layer["ranges"])
            filters.extend((
                f"[{index}:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},setsar=1,setpts=PTS-STARTPTS,format=gbrp[{asset}]",
                f"[{base_stream}]format=gbrp[{base}]",
                f"[{base}][{asset}]blend=all_mode=screen:all_opacity=0.30:eof_action=pass:"
                f"repeatlast=0:enable='{enable}'[{composed}]",
            ))
        base_stream = composed
    filters.extend([
        f"color=c=0x{accent}:s={width}x6:r={fps}:d={seconds}[progress]",
        f"[{base_stream}]drawbox=x=0:y=ih-6:w=iw:h=6:c=0x121827:t=fill[track]",
        f"[track][progress]overlay=x='-w+w*clip((n-1)/{total - 1},0,1)':y=H-h:"
        "eval=frame:shortest=1[overlaid]",
    ])
    overlays = []
    seen = set()
    covered = {segment["beat_id"] for segment in timeline
               if segment.get("rendered_motion_graphic") or "threejs_cue_time_seconds" in segment}
    for segment in timeline:
        stat = segment.get("stat_callout")
        key = segment["beat_id"]
        if not stat or key in covered or key in seen or len(seen) == 2:
            continue
        start = segment["start_time"]
        end = min(segment["end_time"], start + 2.6, seconds if loop else seconds - OUTRO_SECONDS)
        if end - start < .35:
            continue
        seen.add(key)
        index = len(seen)
        enable = f"enable='between(t,{start:.6f},{end:.6f})'"
        alpha = f"alpha='clip((t-{start:.6f})/.3,0,1)*clip(({end:.6f}-t)/.18,0,1)'"
        # Layer a few faint bands for a scrim confined to the upper left.
        for band in range(5):
            overlays.append(f"drawbox=x=56:y={326 + band * 25}:w=744:h=25:"
                            f"c=0x0d1522@{.65 - band * .12:.2f}:t=fill:{enable}")
        for field, y, size, fill in (("value", 330, 63, "0xf7f3ea"), ("label", 407, 28, "0xb6c5d0")):
            value = stat[field] if field == "value" else stat[field].upper()
            name = f"stat-{index}-{field}.txt"
            (scratch / name).write_text(value, encoding="utf-8")
            face = font(size, bold=True)
            length = face.getlength(value)
            size = max(14, round(size * min(1, 690 / max(1, length))))
            path = getattr(face, "path", None)
            font_arg = ""
            if path and os.path.isfile(path):
                local_font = scratch / ("stat-font" + os.path.splitext(path)[1])
                if not local_font.exists():
                    shutil.copyfile(path, local_font)
                font_arg = f"fontfile={local_font.name}:"
            overlays.append(f"drawtext={font_arg}textfile={name}:expansion=none:x=76:y={y}:"
                            f"fontsize={size}:fontcolor={fill}:{alpha}:{enable}")
    grade = ["scale=in_color_matrix=bt601:out_color_matrix=bt709", "format=yuv420p",
             threejs_scenes.REC709_TAGS] if bt709 else []
    filters.append("[overlaid]" + ",".join([*overlays, captions, *grade]) + "[finished]")
    return ";".join(filters)


def _fallback_threejs_spec(segment, word_lines, start, end):
    """Build a valid fallback 3D spec for rejected footage when no preset Three.js spec exists."""
    tokens = [token for line in word_lines for word, at, _ in line
              if start - 1e-6 <= at < end for token in anchor_tokens(word)]
    if not tokens:
        return None
    title_words = " ".join(str(segment.get("search_query") or segment.get("anchor_text") or "3D mechanism").split())
    title = (title_words[:42].strip() or "3D mechanism")
    return validate_threejs_spec({
        "template": "orbital_mechanism",
        "subject": "planet",
        "effect": "radial_pulse",
        "cue_word": " ".join(tokens[:2]),
        "camera_punch": False,
        "props": {"title": title, "subject": "Procedural 3D visual", "labels": ["Primary element", "Motion field"]},
    }, require_effect=True)


def encode(topic, beats, timings, seconds, wav_path, destination, poster=None, *,
           archive_path=None, use_clip=False, visual=None, storyboard=None, icon=None,
           source_visuals=None, scene_directory=None, director_key=None, caption_timeline=None):
    import imageio_ffmpeg

    ffmpeg = os.getenv("SHORTS_FFMPEG") or imageio_ffmpeg.get_ffmpeg_exe()
    visual_credits = []
    credited = set()
    storyboard = dict(storyboard or {})
    threejs_enabled = threejs_scenes.enabled(bool(topic.get("enable_threejs")))
    has_cgi = threejs_enabled and any(beat.get("visual_mode") == "threejs"
                                     for beat in topic.get("discovery", {}).get("beats", ()))
    fps = FPS
    director = scene_directory is not None or bool(director_key)
    audit = []
    plan = spoken_plan(topic, beats)
    if caption_timeline is None:
        print("Aligning captions to narration.", flush=True)
        caption_timeline = build_word_timeline(wav_path, topic.get("language", "en"), plan, timings)
    word_lines, caption_timing = caption_timeline
    visual_timeline = resolve_visual_timeline(topic, word_lines, plan, timings, seconds)
    if source_visuals:
        sourced, sourced_icon = source_visuals(topic)
        storyboard.update(sourced)
        icon = sourced_icon or icon

    def credit(record, shot):
        key = (record["source"], shot)
        if key in credited:
            return
        credited.add(key)
        visual_credits.append({"shot": shot, **{key: record.get(key, False)
                                                for key in ("credit", "source", "synthetic", "automatic")},
                               **{key: record[key] for key in ("provider", "rights_status", "context_label")
                                  if key in record}})

    failed_assets = set()

    readers = {}

    @lru_cache(maxsize=2)
    def load_visual(beat_id):
        if beat_id in failed_assets:
            return None
        record = storyboard[beat_id]
        try:
            if record["kind"] == "video":
                portrait = footage.is_portrait(ffmpeg, record["path"])
                offset = record.get("window_start", 0)
                duration = record.get("window_end", offset + 4) - offset
                if len(readers) >= 2:
                    readers.pop(next(iter(readers))).close()
                reader = footage.ClipFrames(ffmpeg, record["path"], fps, offset, duration)
                try:
                    if reader.frame_at(0) is None:
                        raise ValueError("Empty clip")
                except (OSError, ValueError):
                    reader.close()
                    raise
                readers[beat_id] = reader
                credit(record, f"beat-{beat_id}")
                return dict(record, stream=reader, portrait=portrait)
            else:
                with Image.open(record["path"]) as original:
                    images = [original.convert("RGB")]
                portrait = images[0].height > images[0].width
        except (OSError, ValueError):
            if fallback := record.get("fallback_asset"):
                storyboard[beat_id] = fallback
                return load_visual(beat_id)
            failed_assets.add(beat_id)
            print(f"Could not decode visual beat {beat_id}; using motion graphics.")
            return None
        credit(record, f"beat-{beat_id}")
        return dict(record, images=images, portrait=portrait)

    icon_mask = None
    if icon:
        try:
            from resvg_py import svg_to_bytes

            with Image.open(io.BytesIO(svg_to_bytes(svg_path=str(icon["path"]), width=220))) as raster:
                icon_mask = raster.convert("RGBA").getchannel("A")
                icon_mask.thumbnail((220, 220), Image.Resampling.LANCZOS)
        except (ImportError, OSError, ValueError, RuntimeError):
            print("Could not rasterize the cached topic icon; using motion graphics.")
    clip = footage.decode(ffmpeg, topic["id"], fps) if use_clip else ()
    if visual:
        if visual["kind"] == "video":
            clip = footage.decode_frames(ffmpeg, visual["path"], fps,
                                         portrait=footage.is_portrait(ffmpeg, visual["path"]))
            if not clip:
                raise ValueError("The selected stock clip could not be decoded.")
        else:
            archive_path = visual["path"]
        credit(visual, "archive")
    if use_clip and not clip:
        raise ValueError("The reviewed footage did not decode. Check the cached file.")
    _, outro = motion_cues(topic, beats, timings, seconds)
    evidence_edit = resolve_evidence_edit(topic, word_lines, outro)
    diagram, render_template = (), None
    if find_spec("manim") is not None:
        try:
            from src.media.manim_diagrams import DIAGRAMS, render_diagram, render_template

            diagram_id = topic["id"].removeprefix("discovered-").removeprefix("spark-")
            if diagram_id in DIAGRAMS and not evidence_edit:
                diagram = footage.decode_frames(ffmpeg, render_diagram(diagram_id, wav_path.parent, fps), fps)
        except (ImportError, OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
            print(f"Manim unavailable for the curated insert ({type(error).__name__}); using graphics.")
    for segment in visual_timeline:
        if segment.get("desired_threejs_subject") or segment.get("desired_threejs_effect"):
            anchor = segment["anchor_time"]
            segment["threejs_request_narration"] = next(
                (text for (_, text, _), (start, end) in zip(plan, timings) if start - 1e-6 <= anchor <= end),
                segment["anchor_text"],
            )
    cgi_layers = []
    capture_fps = min(fps, threejs_scenes.MAX_CAPTURE_FPS)
    if has_cgi or director:
        spans = {}
        for segment in visual_timeline:
            if not director and segment.get("visual_mode") != "threejs":
                continue
            key = segment["beat_id"]
            spans.setdefault(key, [segment, segment["end_time"]])[1] = segment["end_time"]
        ephemeral = director and topic.get("threejs_mode") == "ephemeral"
        profile = topic.get("discovery", {}).get("visual_profile")
        edit_routes = {}
        if director and director_key:
            print("Planning the edit with Gemini.", flush=True)
            narration = [{"text": text, "start": round(start, 2), "end": round(end, 2)}
                         for (_, text, _), (start, end) in zip(plan, timings)]
            edit_routes = visual_director.plan_edit(
                ffmpeg, director_key, topic, narration, spans, storyboard, audit,
                outro=outro, can_render_3d=has_cgi and ephemeral,
            )
            if edit_routes:
                print(f'{audit[-1]["model"]} planned {len(edit_routes)} visual beats.', flush=True)
            else:
                print("No Gemini edit decisions available. Using the existing visual selection.", flush=True)
        routes = {}
        specs = {}
        cues = {}
        assets_by_beat = {}
        for key, (segment, end) in spans.items():
            start = segment["start_time"]
            clipped_end = min(end, outro)
            duration = clipped_end - start
            asset = storyboard.get(key)
            spec = segment.get("threejs_spec") if has_cgi else None
            edit = edit_routes.get(key, {})
            route = edit.get("route")
            if asset:
                storyboard[key] = asset = {
                    **asset, **{field: edit[field] for field in ("source_position", "source_start_sec") if field in edit}
                }
            if route is None:
                route = (visual_director.decision(ffmpeg, director_key, segment, asset, audit)
                         if director else "pure_3d_scene")
                if route != "reject" and asset and profile in ("living", "history"):
                    route = "original_clean"
            if route == "reject":
                storyboard.pop(key, None)
                asset = None
                if ephemeral and not spec and duration > 0:
                    spec = _fallback_threejs_spec(segment, word_lines, start, clipped_end)
                route = "pure_3d_scene" if spec else "original_clean"
                segment["visual_director_rejected_asset"] = True
            if "director_route" in segment and director and not director_key:
                route = segment["director_route"]
            if director and not ephemeral and route in ("original_in_3d_stage", "original_with_3d_overlay"):
                route = "original_clean"
            if ephemeral and not asset and not spec and duration > 0:
                spec = _fallback_threejs_spec(segment, word_lines, start, clipped_end)
                if spec:
                    route = "pure_3d_scene"
            if director:
                segment["director_route"] = route
            if not spec or route == "original_clean" or duration <= 0:
                continue
            cue = cue_timestamp(word_lines, spec["cue_word"], start, clipped_end)
            if cue is None:
                segment["threejs_fallback_reason"] = "cue unavailable in rendered narration"
                continue
            routes[key] = route
            specs[key] = spec
            cues[key] = cue
            assets_by_beat[key] = asset
        templates = [dict(spans[key][0], threejs_spec=specs[key]) for key in specs]
        recipes = visual_director.scene_recipes(director_key, templates, audit) if ephemeral else {}
        for key, refined in recipes.items():
            specs[key] = refined
        module_briefs = [
            {
                "beat_id": key,
                "route": routes[key],
                "duration": min(spans[key][1], outro) - spans[key][0]["start_time"],
                "cue_time": max(0, cues[key] - spans[key][0]["start_time"]),
                "narration": spans[key][0].get("threejs_request_narration") or spans[key][0].get("anchor_text", ""),
                "search_query": spans[key][0].get("search_query", ""),
                "spec": specs[key],
            }
            for key in specs
        ]
        modules = visual_director.ephemeral_modules(director_key, module_briefs, audit) if ephemeral and director_key else {}
        brief_by_key = {item["beat_id"]: item for item in module_briefs}
        contact_sheets = {}
        pending = {}
        ai_beats = set()
        for key, spec in specs.items():
            segment, end = spans[key]
            start = segment["start_time"]
            duration = min(end, outro) - start
            route = routes[key]
            asset = assets_by_beat[key]
            cue = cues[key]
            cue_offset = max(0, cue - start)
            photo = asset["path"] if asset and route == "original_in_3d_stage" else None
            path = None
            if ephemeral:
                code = modules.get(key)
                if code is not None:
                    try:
                        path = threejs_scenes.render_ephemeral(
                            spec, duration, directory=scene_directory, beat_id=key, route=route, fps=capture_fps,
                            cue_time=cue_offset, photo=photo,
                            review=lambda sheet, beat_id=key: contact_sheets.update({beat_id: sheet}),
                            module_code=code)
                        ai_beats.add(key)
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                        repaired = visual_director.repair_ephemeral_module(
                            director_key, brief_by_key[key], code, str(error), audit)
                        if repaired:
                            try:
                                path = threejs_scenes.render_ephemeral(
                                    spec, duration, directory=scene_directory, beat_id=key, route=route, fps=capture_fps,
                                    cue_time=cue_offset, photo=photo,
                                    review=lambda sheet, beat_id=key: contact_sheets.update({beat_id: sheet}),
                                    module_code=repaired)
                                ai_beats.add(key)
                            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as repair_error:
                                print(f"Scene {key} repaired module fell back to preset: {repair_error}", flush=True)
                        else:
                            print(f"Scene {key} custom module fell back to preset: {error}", flush=True)
                if not path:
                    try:
                        path = threejs_scenes.render_ephemeral(
                            spec, duration, directory=scene_directory, beat_id=key, route=route, fps=capture_fps,
                            cue_time=cue_offset, photo=photo,
                            review=lambda sheet, beat_id=key: contact_sheets.update({beat_id: sheet}))
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                        print(f"Scene {key} fell back to original media: {error}", flush=True)
            else:
                try:
                    path = threejs_scenes.render_threejs_beat(spec, duration, width=OUTPUT_SIZE[0],
                                                              height=OUTPUT_SIZE[1], fps=capture_fps, cue_time=cue_offset)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    print(f"Scene {key} fell back to original media: {error}", flush=True)
            if not path and ephemeral and not asset:
                path = threejs_scenes.render_threejs_beat(spec, duration, width=OUTPUT_SIZE[0],
                                                          height=OUTPUT_SIZE[1], fps=capture_fps, cue_time=cue_offset)
            if path:
                pending[key] = (path, segment, route, spec, asset, cue, start, min(end, outro))
            else:
                segment["threejs_fallback_reason"] = "scene renderer unavailable"
        rejected = visual_director.review_scenes(director_key, contact_sheets, audit)
        for key in sorted(rejected & ai_beats):
            path, segment, route, spec, asset, cue, start, clipped_end = pending[key]
            photo = asset["path"] if asset and route == "original_in_3d_stage" else None
            try:
                fallback_path = threejs_scenes.render_ephemeral(
                    spec, clipped_end - start, directory=scene_directory, beat_id=key, route=route, fps=capture_fps,
                    cue_time=max(0, cue - start), photo=photo)
                pending[key] = (fallback_path, segment, route, spec, asset, cue, start, clipped_end)
                rejected.discard(key)
                audit.append({"task": "scene_preset_recovery", "beat_id": key, "route": route})
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                pass
        for key, (path, segment, route, spec, asset, cue, start, end) in pending.items():
            if key in rejected:
                segment["threejs_fallback_reason"] = "contact sheet rejected"
                continue
            segment["threejs_cue_time_seconds"] = cue
            cgi = {
                    "kind": "video", "path": path, "provider": "threejs", "threejs_template": spec["template"],
                    "capture_fps": capture_fps,
                    "credit": f'Auto Video Maker · procedural {spec["template"].replace("_", " ")}',
                    "source": topic["source"], "synthetic": True, "automatic": True, "hold_last": True,
                    **({"fallback_asset": asset} if asset else {}),
            }
            if route == "original_with_3d_overlay":
                cgi_layers.append({"kind": "alpha", "path": path, "decoder": "", "start": start, "end": end})
                credit(cgi, f"overlay-{key}")
            else:
                if asset and route == "original_in_3d_stage":
                    credit(asset, f"stage-{key}")
                storyboard[key] = cgi
        if director:
            for key, (segment, _) in spans.items():
                rendered = key in pending and key not in rejected
                route = segment["director_route"] if rendered else "original_clean"
                audit.append({"task": "render_route", "beat_id": key, "start_time": segment["start_time"],
                              "route": route, "requested": segment["director_route"],
                              "fallback": segment.get("threejs_fallback_reason")})
    storyboard = plan_video_windows(
        storyboard, visual_timeline, lambda path: footage.video_duration(ffmpeg, path))
    specs = {item["beat_id"]: item["diagram"] for item in visual_timeline if item.get("diagram")}
    failed_diagrams = set()

    @lru_cache(maxsize=2)
    def load_diagram(beat_id):
        if render_template is None or beat_id in failed_diagrams:
            return ()
        try:
            path = wav_path.parent / f"diagram-beat-{beat_id}.mp4"
            if not path.is_file():
                render_template(specs[beat_id], wav_path.parent, beat_id, 15)
            decoded = footage.decode_frames(ffmpeg, path, 15)
            if not decoded:
                raise ValueError("No diagram frames decoded.")
            return decoded
        except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
            failed_diagrams.add(beat_id)
            print(f"Diagram beat {beat_id} unavailable ({type(error).__name__}); using its fallback.")
            return ()
    caption_filter = ass_filter(wav_path.parent, topic, plan, timings, seconds, word_lines)
    shutil.copyfile(wav_path.parent / "captions.ass", destination.with_name("captions.ass"))
    theme = treatment(topic)["soundtrack"]
    mastered, audio = master(ffmpeg, wav_path, seconds, topic, theme, SCORES[theme],
                             motion_cues(topic, beats, timings, seconds), visual_timeline=visual_timeline,
                             **({"online_music": True} if director_key else {}))
    remotion = remotion_overlays.enabled(bool(topic.get("enable_remotion")))
    layers = [*cgi_layers, *prepare_motion_layers(ffmpeg, topic, visual_timeline, storyboard, seconds, remotion=remotion)]
    graphics_filter = motion_overlay_filter(wav_path.parent, visual_timeline, seconds, topic["color"],
                                            caption_filter, loop=bool(topic.get("loop")), layers=layers, fps=fps,
                                            bt709=has_cgi)

    @lru_cache(maxsize=None)
    def animate_flux(path, slot, duration, move):
        return render_flux_motion(ffmpeg, path, wav_path.parent, slot, duration, move, fps=fps)

    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-filter_complex_threads", "2",
           "-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{OUTPUT_SIZE[0]}x{OUTPUT_SIZE[1]}",
           "-framerate", str(fps), "-i", "-", "-i", str(mastered), *motion_layer_inputs(layers),
           "-filter_complex", graphics_filter,
           "-map", "[finished]", "-map", "1:a", *threejs_scenes.encode_options(cgi=has_cgi),
           "-pix_fmt", "yuv420p",
           *(["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"] if has_cgi else []),
           "-threads:v", "4", "-c:a", "aac", "-b:a", "192k", "-ac", "2",
           "-movflags", "+faststart", "-t", str(seconds), str(destination)]
    print(f"Encoding {seconds:g}s of video at {fps} fps on CPU.", flush=True)
    archive_counts = []
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, cwd=wav_path.parent) as process:
        try:
            images = frames(topic, beats, timings, seconds, archive_path, clip, diagram,
                            visual_timeline=visual_timeline, storyboard=storyboard, load_visual=load_visual,
                            load_diagram=load_diagram, animate_flux=animate_flux, ffmpeg_overlays=True,
                            transition_frames=lambda outgoing, incoming, count, slot: xfade_frames(
                                ffmpeg, outgoing, incoming, count, slot, wav_path.parent, fps=fps),
                            icon=icon_mask, credit_icon=lambda: credit(icon, "fallback"), archive_counts=archive_counts,
                            evidence_edit=evidence_edit, fps=fps)
            milestones = {round(seconds * fps * step / 4): step * 25 for step in (1, 2, 3)}
            for index, image in enumerate(images, 1):
                process.stdin.write(image.tobytes())
                if index in milestones:
                    print(f"Encoding {milestones[index]}%.", flush=True)
        except BrokenPipeError:
            pass
        finally:
            process.stdin.close()
            for reader in readers.values():
                reader.close()
        if process.wait():
            raise ValueError("FFmpeg could not encode the Short.")
    if poster:
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", "1",
                        "-i", str(destination), "-frames:v", "1", str(poster)], check=True)
    used_manim = bool(diagram or any(item.get("diagram_template") for item in visual_timeline))
    explanation_start = next((start for (role, _, _), (start, _) in zip(plan, timings) if role == "answer"), 0)
    explanation_end = timings[-1][1]
    total_video = len(archive_counts) / fps
    explanation_video = sum(explanation_start <= time < explanation_end for time in archive_counts) / fps
    for item in visual_timeline:
        item.pop("last_moving_frame", None)
        if "actual_video_clip_sec" in item:
            item["actual_video_clip_sec"] = round(item["actual_video_clip_sec"], 3)
    return {"diagram_renderer": "manim" if used_manim else "pillow",
            "caption_timing": caption_timing,
            **({"evidence_edit": evidence_edit} if evidence_edit else {}),
            "resolution": list(OUTPUT_SIZE), "fps": fps, "audio": audio, "visual_credits": visual_credits,
            **({"visual_director": audit} if director else {}),
            **({"threejs_master_profile": threejs_scenes.ENCODE_PROFILE} if has_cgi else {}),
            "visual_timeline": visual_timeline, "actual_video_clip_sec": round(total_video, 3),
            "actual_video_clip_pct": round(100 * total_video / seconds, 2),
            "explanation_video_clip_sec": round(explanation_video, 3),
            "explanation_video_clip_pct": round(100 * explanation_video /
                                               max(1 / fps, explanation_end - explanation_start), 2),
            **({"motion_overlays": [layer["path"].name for layer in layers]} if layers else {})}
