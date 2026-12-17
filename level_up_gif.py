"""Animated "Voice Level Up — Soul Society" card (GIF).

Background: assets/levelup_bg.png (the design with its placeholders removed,
built by tools/build_punishment_backgrounds.py).

Static parts (drawn once): avatar in the ring, name, OLD level, the
"CURRENT RANK" / "NEXT MILESTONE" rows.
Animated parts (loop):
  * NEW badge: shows the old level, flashes, then pops to the new level
  * a light sweep running through the arrows
  * pulsing red glow around the avatar ring
  * embers rising on both sides
  * soft pulse on the moon
  * the paper ribbon on the sword handle swaying (assets/levelup_ribbon.png)

Only the animated areas change between frames, so the GIF stays small.
"""

import asyncio
import io
import json
import math
import os
import random
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from soul_society_card import (
    ASSETS_DIR,
    _avatar_image,
    _draw_text,
    _ellipsize,
    _fit_size,
    _measure,
    _name_of,
    _prepare_text,
    _size_for_cap,
    UPPERCASE_NAMES,
)

BACKGROUND_PATH = os.path.join(ASSETS_DIR, "levelup_bg.png")
RIBBON_PATH = os.path.join(ASSETS_DIR, "levelup_ribbon.png")
RIBBON_INFO_PATH = os.path.join(ASSETS_DIR, "levelup_ribbon.json")

# ---- Animation timing ----
FRAME_COUNT = 32
FRAME_MS = 85                 # 32 x 85 ms ≈ 2.7 s per loop
FLIP_FRAME = 7                # NEW badge switches from old to new level here

# ---- Layout (pixels of the 1344x768 design) ----
AVATAR_CENTER = (671, 412)
AVATAR_RADIUS = 45.5          # ring inner edge ≈ 44.5 px

NAME_CENTER = (671, 486)
NAME_CAP = 22
NAME_MIN_CAP = 12
NAME_MAX_WIDTH = 330
NAME_FILL = (255, 249, 251)
NAME_GLOW = (225, 30, 45)

OLD_CENTER = (522, 573)
OLD_CAP = 22
OLD_MAX_WIDTH = 128
OLD_FILL = (226, 218, 218)

NEW_CENTER = (822, 576)
NEW_CAP = 27
NEW_MAX_WIDTH = 150
NEW_FILL = (255, 255, 255)
NEW_GLOW = (255, 120, 130)

ROW_CENTER_X = 671
RANK_Y = 662
MILESTONE_Y = 684
ROW_CAP = 12
ROW_MIN_CAP = 9
ROW_MAX_WIDTH = 420
ROW_LABEL_FILL = (238, 236, 236)
ROW_VALUE_FILL = (214, 212, 212)

# Areas that move (x0, y0, x1, y1); everything else is identical in all frames.
ARROW_BOX = (612, 538, 740, 606)
NEW_BADGE_BOX = (712, 522, 930, 612)
RING_BOX = (600, 341, 742, 483)
MOON_BOX = (945, 45, 1200, 295)
EMBER_ZONES = [(10, 300, 440, 760), (930, 300, 1334, 760)]

# Paper ribbon on the sword handle: pinned at the knot, sways more toward the tips.
RIBBON_ANCHOR = (179, 118)    # the knot on the handle
RIBBON_LENGTH = 155           # knot → farthest tip, px
RIBBON_SWAY = 8.0             # main sway at the tips, px
RIBBON_FLUTTER = 1.8          # small fast flutter, px
RIBBON_PAD = 14               # room around the ribbon for the movement
RIBBON_CELL = 6               # warp grid size, px

# Extra colours guaranteed in the GIF palette (glows, flash, embers).
EXTRA_COLORS = [
    (255, 255, 255), (255, 235, 235), (255, 200, 200), (255, 150, 150),
    (255, 110, 110), (240, 60, 60), (220, 30, 40), (180, 20, 30),
    (255, 170, 80), (255, 120, 40), (255, 210, 140), (140, 15, 20),
    (100, 10, 15), (255, 90, 70), (250, 245, 240), (60, 8, 12),
]


# --------------------------------------------------
# Helpers
# --------------------------------------------------
@lru_cache(maxsize=1)
def _background() -> Image.Image:
    return Image.open(BACKGROUND_PATH).convert("RGBA")


def _ease_out(t: float) -> float:
    return 1 - (1 - t) ** 3


def _pulse(i: int, cycles: int = 1, phase: float = 0.0) -> float:
    """0..1, loops seamlessly over FRAME_COUNT frames."""
    return 0.5 + 0.5 * math.sin(2 * math.pi * (cycles * i / FRAME_COUNT + phase))


def _paste_avatar(image: Image.Image, avatar: Image.Image) -> None:
    d = int(round(AVATAR_RADIUS * 2))
    avatar = ImageOps.fit(avatar.convert("RGBA"), (d, d), method=Image.Resampling.LANCZOS)
    big = Image.new("L", (d * 4, d * 4), 0)
    ImageDraw.Draw(big).ellipse((0, 0, d * 4 - 1, d * 4 - 1), fill=255)
    circle = big.resize((d, d), Image.Resampling.LANCZOS)
    avatar.putalpha(ImageChops.multiply(avatar.getchannel("A"), circle))
    image.alpha_composite(avatar, (int(round(AVATAR_CENTER[0] - d / 2)), int(round(AVATAR_CENTER[1] - d / 2))))


def _level_text(level: int) -> str:
    return f"LEVEL {level}"


def _fit(text: str, cap: float, max_width: int) -> int:
    return _fit_size(text, cap, cap * 0.55, max_width) or _size_for_cap(cap * 0.55)


def _draw_row(image, label: str, value: str, center_y: int, size: int) -> None:
    space = _measure(" ", size)
    if _measure(label, size) + space + _measure(value, size) > ROW_MAX_WIDTH:
        value = _ellipsize(value, size, int(ROW_MAX_WIDTH - _measure(label, size) - space))
    lw, vw = _measure(label, size), _measure(value, size)
    left = ROW_CENTER_X - (lw + space + vw) / 2
    _draw_text(image, label, (left + lw / 2, center_y), size, ROW_LABEL_FILL)
    _draw_text(image, value, (left + lw + space + vw / 2, center_y), size, ROW_VALUE_FILL)


def _rows_size(rows) -> int:
    size = _size_for_cap(ROW_CAP)
    min_size = _size_for_cap(ROW_MIN_CAP)
    while size > min_size and any(
        _measure(l, size) + _measure(" ", size) + _measure(v, size) > ROW_MAX_WIDTH for l, v in rows
    ):
        size -= 1
    return size


def _bright_mask(image: Image.Image, box, threshold: int, blur: float) -> Image.Image:
    """Mask of the bright pixels of the background inside box (same size as box)."""
    gray = image.crop(box).convert("L")
    mask = gray.point(lambda v: 255 if v > threshold else 0)
    return mask.filter(ImageFilter.GaussianBlur(blur)) if blur else mask


def _badge_mask(bg: Image.Image) -> Image.Image:
    """Red/white pixels of the NEW badge only (not the purple sky around it), soft-edged."""
    region = bg.crop(NEW_BADGE_BOX).convert("RGB")
    r, g, b = region.split()
    reddish = ImageChops.subtract(r, b).point(lambda v: 255 if v > 30 else 0)
    whitish = ImageChops.darker(ImageChops.darker(r, g), b).point(lambda v: 255 if v > 185 else 0)
    mask = ImageChops.lighter(reddish, whitish)
    window = Image.new("L", region.size, 0)
    w, h = region.size
    ImageDraw.Draw(window).ellipse((8, 4, w - 8, h - 4), fill=255)
    window = window.filter(ImageFilter.GaussianBlur(10))
    return ImageChops.multiply(mask.filter(ImageFilter.GaussianBlur(2)), window)


def _add_light(frame: Image.Image, box, mask: Image.Image, color, strength: float) -> None:
    if strength <= 0:
        return
    alpha = mask.point(lambda v: int(min(255, v * strength)))
    light = Image.new("RGBA", mask.size, color + (0,))
    light.putalpha(alpha)
    region = frame.crop(box)
    # Screen blend: lighten without going flat white.
    lit = ImageChops.screen(region.convert("RGB"), Image.composite(
        light.convert("RGB"), Image.new("RGB", mask.size, (0, 0, 0)), alpha))
    lit = lit.convert("RGBA")
    frame.paste(lit, box[:2])


class _Ember:
    def __init__(self, rng: random.Random, zone):
        x0, y0, x1, y1 = zone
        self.zone = zone
        self.x = rng.uniform(x0, x1)
        self.y = rng.uniform(y0, y1)
        self.loops = rng.choice((1, 1, 2))        # whole trips per GIF loop → seamless
        self.drift = rng.uniform(4, 14)
        self.phase = rng.random()
        self.size = rng.choice((1.2, 1.6, 2.0, 2.6))
        self.color = rng.choice(((255, 120, 40), (255, 80, 60), (255, 170, 80), (240, 50, 50)))

    def position(self, i: int):
        x0, y0, x1, y1 = self.zone
        h = y1 - y0
        y = y0 + ((self.y - y0) - h * self.loops * i / FRAME_COUNT) % h
        x = self.x + self.drift * math.sin(2 * math.pi * (i / FRAME_COUNT + self.phase))
        flicker = 0.55 + 0.45 * math.sin(2 * math.pi * (3 * i / FRAME_COUNT + self.phase))
        # fade in at the bottom and out at the top of the zone
        edge = min(1.0, (y - y0) / 60, (y1 - y) / 60)
        return x, y, max(0.0, flicker * edge)


@lru_cache(maxsize=32)
def _ember_sprite(color, size: float) -> Image.Image:
    """Glowing dot drawn once and reused (cheaper than blurring every frame)."""
    r = size
    pad = int(r * 3 + 6)
    sprite = Image.new("RGBA", (pad * 2, pad * 2), (0, 0, 0, 0))
    glow = Image.new("RGBA", sprite.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((pad - r * 3, pad - r * 3, pad + r * 3, pad + r * 3), fill=color + (90,))
    sprite.alpha_composite(glow.filter(ImageFilter.GaussianBlur(3)))
    core = Image.new("RGBA", sprite.size, (0, 0, 0, 0))
    ImageDraw.Draw(core).ellipse((pad - r, pad - r, pad + r, pad + r), fill=(255, 220, 170, 255))
    sprite.alpha_composite(core)
    return sprite


@lru_cache(maxsize=512)
def _faded_sprite(color, size: float, level: int) -> Image.Image:
    sprite = _ember_sprite(color, size).copy()
    sprite.putalpha(sprite.getchannel("A").point(lambda v: v * level // 16))
    return sprite


def _draw_embers(frame: Image.Image, embers, i: int) -> None:
    for ember in embers:
        x, y, a = ember.position(i)
        level = int(round(a * 16))
        if level <= 0:
            continue
        sprite = _faded_sprite(ember.color, ember.size, level)
        frame.alpha_composite(sprite, (int(x - sprite.width / 2), int(y - sprite.height / 2)))


@lru_cache(maxsize=4)
def _ribbon(path: str = RIBBON_PATH, info_path: str = RIBBON_INFO_PATH):
    """(padded ribbon image, top-left position on the card) or None if the files are missing."""
    try:
        sprite = Image.open(path).convert("RGBA")
        with open(info_path, encoding="utf-8") as f:
            info = json.load(f)
    except (OSError, ValueError):
        return None
    pad = RIBBON_PAD
    padded = Image.new("RGBA", (sprite.width + pad * 2, sprite.height + pad * 2), (0, 0, 0, 0))
    padded.paste(sprite, (pad, pad))
    return padded, (info["x"] - pad, info["y"] - pad)


def _ribbon_box(path: str = RIBBON_PATH, info_path: str = RIBBON_INFO_PATH):
    ribbon = _ribbon(path, info_path)
    if ribbon is None:
        return None
    padded, (x, y) = ribbon
    return (x, y, x + padded.width, y + padded.height)


def _ribbon_offset(x: float, y: float, i: int):
    """How far the point (card coordinates) moves in frame i. Loops over FRAME_COUNT."""
    dist = math.hypot(x - RIBBON_ANCHOR[0], y - RIBBON_ANCHOR[1])
    s = min(1.0, dist / RIBBON_LENGTH)
    weight = s ** 1.6
    phase = 2 * math.pi * i / FRAME_COUNT
    dx = RIBBON_SWAY * math.sin(phase - 2.4 * s) + RIBBON_FLUTTER * math.sin(3 * phase - 5 * s + 1)
    dy = 0.4 * RIBBON_SWAY * math.sin(phase - 2.4 * s + 1.2)
    return dx * weight, dy * weight


def _draw_ribbon(frame: Image.Image, i: int, path: str = RIBBON_PATH, info_path: str = RIBBON_INFO_PATH) -> None:
    ribbon = _ribbon(path, info_path)
    if ribbon is None:
        return
    padded, (ox, oy) = ribbon
    w, h, c = padded.width, padded.height, RIBBON_CELL
    mesh = []
    for y0 in range(0, h, c):
        for x0 in range(0, w, c):
            x1, y1 = min(w, x0 + c), min(h, y0 + c)

            def src(px, py):
                dx, dy = _ribbon_offset(ox + px, oy + py, i)
                return px - dx, py - dy

            ul, ll, lr, ur = src(x0, y0), src(x0, y1), src(x1, y1), src(x1, y0)
            mesh.append(((x0, y0, x1, y1), (*ul, *ll, *lr, *ur)))
    warped = padded.transform(padded.size, Image.Transform.MESH, mesh, Image.Resampling.BICUBIC)
    frame.alpha_composite(warped, (ox, oy))


# --------------------------------------------------
# Frames
# --------------------------------------------------
def _render_frames(avatar, name: str, old_level: int, new_level: int, rank: str, milestone: str):
    bg = _background()
    base = bg.copy()

    # ---- static parts ----
    _paste_avatar(base, avatar)

    text = _prepare_text(name)
    if UPPERCASE_NAMES:
        text = text.upper()
    text = text or "UNKNOWN"
    size = _fit_size(text, NAME_CAP, NAME_MIN_CAP, NAME_MAX_WIDTH)
    if size is None:
        size = _size_for_cap(NAME_MIN_CAP)
        text = _ellipsize(text, size, NAME_MAX_WIDTH)
    _draw_text(base, text, NAME_CENTER, size, NAME_FILL, glow=NAME_GLOW)

    old_text = _level_text(old_level)
    _draw_text(base, old_text, OLD_CENTER, _fit(old_text, OLD_CAP, OLD_MAX_WIDTH), OLD_FILL)

    rows = [
        ("CURRENT RANK:", _prepare_text(rank) or "Unranked"),
        ("NEXT MILESTONE:", _prepare_text(milestone) or "-"),
    ]
    row_size = _rows_size(rows)
    _draw_row(base, *rows[0], RANK_Y, row_size)
    _draw_row(base, *rows[1], MILESTONE_Y, row_size)

    # ---- precomputed masks ----
    arrow_mask = _bright_mask(bg, ARROW_BOX, 150, 1.2)
    moon_mask = _bright_mask(bg, MOON_BOX, 170, 6)
    ring_mask = Image.new("L", (RING_BOX[2] - RING_BOX[0], RING_BOX[3] - RING_BOX[1]), 0)
    cx, cy = AVATAR_CENTER[0] - RING_BOX[0], AVATAR_CENTER[1] - RING_BOX[1]
    ImageDraw.Draw(ring_mask).ellipse((cx - 56, cy - 56, cx + 56, cy + 56), outline=255, width=9)
    ring_mask = ring_mask.filter(ImageFilter.GaussianBlur(5))
    badge_mask = _badge_mask(bg)

    band_sprite = Image.new("L", (80, arrow_mask.height), 0)
    ImageDraw.Draw(band_sprite).rectangle((26, 0, 54, arrow_mask.height), fill=255)
    band_sprite = band_sprite.filter(ImageFilter.GaussianBlur(10))

    new_text = _level_text(new_level)
    new_size = _fit(new_text, NEW_CAP, NEW_MAX_WIDTH)
    old_in_new = _level_text(old_level)
    old_in_new_size = _fit(old_in_new, NEW_CAP, NEW_MAX_WIDTH)

    rng = random.Random(new_level * 7919 + old_level)
    embers = [_Ember(rng, zone) for zone in EMBER_ZONES for _ in range(16)]

    frames = []
    for i in range(FRAME_COUNT):
        frame = base.copy()

        # moon + ring glow pulse
        _add_light(frame, MOON_BOX, moon_mask, (255, 225, 225), 0.10 + 0.22 * _pulse(i))
        _add_light(frame, RING_BOX, ring_mask, (255, 40, 50), 0.25 + 0.55 * _pulse(i, phase=0.25))

        # light sweep through the arrows (two sweeps per loop)
        sweep = (i % (FRAME_COUNT // 2)) / (FRAME_COUNT // 2)
        centre = int(-30 + sweep * (arrow_mask.width + 60))
        band = Image.new("L", arrow_mask.size, 0)
        band.paste(band_sprite, (centre - band_sprite.width // 2, 0))
        _add_light(frame, ARROW_BOX, ImageChops.multiply(arrow_mask, band), (255, 255, 255), 1.6)

        # NEW badge: old level → flash → new level with a pop, then a soft pulse
        if i < FLIP_FRAME:
            _draw_text(frame, old_in_new, NEW_CENTER, old_in_new_size, (235, 215, 215), glow=None)
        else:
            k = i - FLIP_FRAME
            pop = 1.0 + 0.12 * (1 - _ease_out(min(1.0, k / 5)))
            _draw_text(frame, new_text, NEW_CENTER, max(8, int(round(new_size * pop))), NEW_FILL, glow=NEW_GLOW)
        flash = 0.0
        if FLIP_FRAME - 2 <= i <= FLIP_FRAME + 4:
            flash = [0.35, 0.8, 1.0, 0.7, 0.45, 0.25, 0.1][i - (FLIP_FRAME - 2)]
        badge_glow = flash + (0.15 + 0.25 * _pulse(i, cycles=2) if i >= FLIP_FRAME else 0.0)
        _add_light(frame, NEW_BADGE_BOX, badge_mask, (255, 190, 190), badge_glow)

        _draw_ribbon(frame, i)
        _draw_embers(frame, embers, i)
        frames.append(frame.convert("RGB"))
    # Start the loop on the settled new level, so the still preview shows it.
    start = FLIP_FRAME + 6
    frames = frames[start:] + frames[:start]
    return base.convert("RGB"), frames


TRANSPARENT_INDEX = 255  # palette slot kept free: "pixel same as previous frame"


# Neutral greys always in the palette: titles, small signs and text stay clean even when
# the flames use up most of the 256 colours.
GRAY_RAMP = [(v, v, v) for v in range(16, 256, 12)]


def _palette_image(base: Image.Image, samples=()) -> Image.Image:
    """Palette from the static picture plus a few real frames (so moving colours are in it)."""
    fixed = EXTRA_COLORS + GRAY_RAMP
    own = TRANSPARENT_INDEX - len(fixed)
    source = base
    if samples:
        source = Image.new("RGB", (base.width, base.height * (1 + len(samples))))
        for k, img in enumerate((base, *samples)):
            source.paste(img, (0, base.height * k))
    pal = source.quantize(colors=own, method=Image.Quantize.MEDIANCUT)
    colors = pal.getpalette()[: own * 3]
    for c in fixed:
        colors.extend(c)
    # Only 255 real colours: slot 255 is left out on purpose, so no pixel is ever
    # mapped to it (it is the "transparent / unchanged" slot, added when saving).
    out = Image.new("P", (1, 1))
    out.putpalette(colors, rawmode="RGB")
    return out


def _with_transparent_slot(image: Image.Image, palette: Image.Image) -> Image.Image:
    """Give a quantized frame the full 256-entry palette (slot 255 = transparent)."""
    colors = palette.getpalette()[: TRANSPARENT_INDEX * 3] + [0, 0, 0]
    image.putpalette(colors)
    return image


def _indices(image: Image.Image) -> Image.Image:
    """Palette indices of a P image as an L image (so they can be compared)."""
    return Image.frombytes("L", image.size, image.tobytes())


def _encode_gif(base: Image.Image, frames, dynamic=None, frame_ms: int = FRAME_MS) -> io.BytesIO:
    """frames: RGB images; dynamic: the boxes that can change (everything else is static)."""
    palette = _palette_image(base, samples=(frames[0], frames[len(frames) // 2]))
    base_p = _with_transparent_slot(base.quantize(palette=palette, dither=Image.Dither.FLOYDSTEINBERG), palette)
    if dynamic is None:
        dynamic = [ARROW_BOX, NEW_BADGE_BOX, RING_BOX, MOON_BOX, *EMBER_ZONES]
        if _ribbon_box():
            dynamic.append(_ribbon_box())

    # 1. Full frames: the dithered static picture + the moving areas on top.
    full_frames = []
    for frame in frames:
        frame_p = base_p.copy()
        for box in dynamic:
            region = frame.crop(box)
            changed = ImageChops.difference(region, base.crop(box)).convert("L")
            changed = changed.point(lambda v: 255 if v > 2 else 0)
            if not changed.getbbox():
                continue
            quant = region.quantize(palette=palette, dither=Image.Dither.NONE)
            frame_p.paste(quant, box[:2], changed)
        full_frames.append(frame_p)

    # 2. Every frame after the first only stores what changed since the previous
    #    one; the rest is transparent, so the previous frame shows through.
    out_frames = [full_frames[0]]
    for prev, cur in zip(full_frames, full_frames[1:]):
        same = ImageChops.difference(_indices(prev), _indices(cur)).point(lambda v: 255 if v == 0 else 0)
        delta = cur.copy()
        delta.paste(TRANSPARENT_INDEX, (0, 0), same)
        out_frames.append(delta)

    output = io.BytesIO()
    out_frames[0].save(
        output,
        format="GIF",
        save_all=True,
        append_images=out_frames[1:],
        duration=frame_ms,
        loop=0,
        optimize=False,
        disposal=1,           # keep the previous frame under the next one
        transparency=TRANSPARENT_INDEX,
    )
    output.seek(0)
    return output


def render_level_up_gif(avatar, name, old_level, new_level, rank, milestone) -> io.BytesIO:
    base, frames = _render_frames(avatar, name, old_level, new_level, rank, milestone)
    return _encode_gif(base, frames)


def render_level_up_png(avatar, name, old_level, new_level, rank, milestone) -> io.BytesIO:
    """Still version (last frame), e.g. as a fallback."""
    _, frames = _render_frames(avatar, name, old_level, new_level, rank, milestone)
    output = io.BytesIO()
    frames[-1].save(output, format="PNG")
    output.seek(0)
    return output


async def build_level_up_gif(member, old_level: int, new_level: int, rank: str, milestone: str) -> io.BytesIO:
    avatar = await _avatar_image(member)
    # Rendering takes a few seconds of CPU: do it in a thread so the bot keeps responding.
    return await asyncio.to_thread(
        render_level_up_gif, avatar, _name_of(member), old_level, new_level, rank, milestone
    )
