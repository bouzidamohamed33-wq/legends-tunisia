"""Animated "Voice Rank — Soul Society" card (GIF) for ?rank.

Background: assets/rank_bg.png (design with placeholders removed) and the sword
ribbon cut out to assets/rank_ribbon.png, both built by
tools/build_punishment_backgrounds.py.

Static: avatar, name, level number, progress text, RANK #, the two bottom rows.
Animated (loop):
  * progress bar: filled to the real progress, moving energy stripes,
    a light sweep along the fill and a pulsing glowing tip
  * the red/black flames on both sides flicker and rise
  * embers rising through the flames
  * the paper ribbon on the sword handle swaying
"""

import asyncio
import io
import math
import os
import random
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from level_up_gif import (
    _Ember,
    _draw_embers,
    _draw_ribbon,
    _encode_gif,
    _ribbon_box,
)
from soul_society_card import (
    ASSETS_DIR,
    UPPERCASE_NAMES,
    _avatar_image,
    _draw_text,
    _ellipsize,
    _fit_size,
    _measure,
    _name_of,
    _prepare_text,
    _size_for_cap,
)

BACKGROUND_PATH = os.path.join(ASSETS_DIR, "rank_bg.png")
RIBBON_PATH = os.path.join(ASSETS_DIR, "rank_ribbon.png")
RIBBON_INFO_PATH = os.path.join(ASSETS_DIR, "rank_ribbon.json")

FRAME_COUNT = 32
FRAME_MS = 85                       # ≈ 2.7 s per loop

# ---- Layout (pixels of the 1344x768 design) ----
AVATAR_CENTER = (672, 413)
AVATAR_RADIUS = 47                  # ring inner edge ≈ 46 px

NAME_CENTER = (672, 486)
NAME_CAP, NAME_MIN_CAP, NAME_MAX_WIDTH = 22, 12, 330
NAME_FILL, NAME_GLOW = (255, 249, 251), (225, 30, 45)

LEVEL_CENTER = (468, 563)           # number inside the hexagon, under "LEVEL"
LEVEL_CAP, LEVEL_MAX_WIDTH = 20, 48
LEVEL_FILL, LEVEL_GLOW = (255, 255, 255), (230, 40, 50)

PROGRESS_RIGHT_X, PROGRESS_Y = 905, 525   # text above the bar, right-aligned
PROGRESS_CAP, PROGRESS_MAX_WIDTH = 11, 360
PROGRESS_FILL = (226, 224, 224)

POSITION_CENTER = (866, 584)        # "RANK #4" tab under the bar
POSITION_CAP, POSITION_MAX_WIDTH = 12, 82
POSITION_FILL = (250, 246, 246)

ROW_CENTER_X, TIME_Y, RANKNAME_Y = 671, 662, 684
ROW_CAP, ROW_MIN_CAP, ROW_MAX_WIDTH = 12, 9, 420
ROW_LABEL_FILL, ROW_VALUE_FILL = (238, 236, 236), (214, 212, 212)

# Bar interior (dark channel between the two thin red lines)
BAR_LEFT, BAR_RIGHT = 519, 905      # 0 % .. 100 % (tip of the arrow is at 912)
BAR_TOP, BAR_BOTTOM = 548, 562
BAR_TIP = 7                         # pointed end, px
BAR_BOX = (500, 530, 940, 580)      # area the bar animation can touch

# Flames (x0, y0, x1, y1) and the sword blade to keep still inside the left one
FLAME_ZONES = [(0, 330, 445, 768), (925, 330, 1344, 768)]
SWORD_POLYGON = [(190, 245), (305, 245), (405, 708), (335, 720)]
FLAME_WAVE = 2.6                    # sideways heat-wave, px
FLAME_STRIP = 3                     # row height of the heat-wave, px
FLAME_GLOW = 0.22                   # strength of the rising light ripples (0..1)


@lru_cache(maxsize=1)
def _background() -> Image.Image:
    return Image.open(BACKGROUND_PATH).convert("RGBA")


def _phase(i: int, cycles: int = 1) -> float:
    return 2 * math.pi * cycles * i / FRAME_COUNT


# --------------------------------------------------
# Static text & avatar
# --------------------------------------------------
def _paste_avatar(image: Image.Image, avatar: Image.Image) -> None:
    d = int(round(AVATAR_RADIUS * 2))
    avatar = ImageOps.fit(avatar.convert("RGBA"), (d, d), method=Image.Resampling.LANCZOS)
    big = Image.new("L", (d * 4, d * 4), 0)
    ImageDraw.Draw(big).ellipse((0, 0, d * 4 - 1, d * 4 - 1), fill=255)
    circle = big.resize((d, d), Image.Resampling.LANCZOS)
    avatar.putalpha(ImageChops.multiply(avatar.getchannel("A"), circle))
    image.alpha_composite(avatar, (int(round(AVATAR_CENTER[0] - d / 2)), int(round(AVATAR_CENTER[1] - d / 2))))


def _fitted(text: str, cap: float, max_width: int, min_ratio: float = 0.55):
    size = _fit_size(text, cap, cap * min_ratio, max_width)
    if size is None:
        size = _size_for_cap(cap * min_ratio)
        text = _ellipsize(text, size, max_width)
    return text, size


def _draw_rows(image, rows) -> None:
    size = _size_for_cap(ROW_CAP)
    min_size = _size_for_cap(ROW_MIN_CAP)
    space = lambda sz: _measure(" ", sz)
    width = lambda l, v, sz: _measure(l, sz) + space(sz) + _measure(v, sz)
    while size > min_size and any(width(l, v, size) > ROW_MAX_WIDTH for l, v, _ in rows):
        size -= 1
    for label, value, y in rows:
        if width(label, value, size) > ROW_MAX_WIDTH:
            value = _ellipsize(value, size, int(ROW_MAX_WIDTH - _measure(label, size) - space(size)))
        lw, vw = _measure(label, size), _measure(value, size)
        left = ROW_CENTER_X - (lw + space(size) + vw) / 2
        _draw_text(image, label, (left + lw / 2, y), size, ROW_LABEL_FILL)
        _draw_text(image, value, (left + lw + space(size) + vw / 2, y), size, ROW_VALUE_FILL)


def _draw_static(base, avatar, name, level, progress_text, position_text, total_time, rank_name):
    _paste_avatar(base, avatar)

    text = _prepare_text(name)
    text = (text.upper() if UPPERCASE_NAMES else text) or "UNKNOWN"
    text, size = _fitted(text, NAME_CAP, NAME_MAX_WIDTH)
    _draw_text(base, text, NAME_CENTER, size, NAME_FILL, glow=NAME_GLOW)

    text, size = _fitted(str(level), LEVEL_CAP, LEVEL_MAX_WIDTH)
    _draw_text(base, text, LEVEL_CENTER, size, LEVEL_FILL, glow=LEVEL_GLOW)

    text, size = _fitted(_prepare_text(progress_text), PROGRESS_CAP, PROGRESS_MAX_WIDTH, 0.8)
    width = _measure(text, size)
    _draw_text(base, text, (PROGRESS_RIGHT_X - width / 2, PROGRESS_Y), size, PROGRESS_FILL)

    text, size = _fitted(_prepare_text(position_text), POSITION_CAP, POSITION_MAX_WIDTH)
    _draw_text(base, text, POSITION_CENTER, size, POSITION_FILL)

    _draw_rows(base, [
        ("TOTAL VOICE TIME:", _prepare_text(total_time) or "0m", TIME_Y),
        ("CURRENT RANK:", _prepare_text(rank_name) or "Unranked", RANKNAME_Y),
    ])


# --------------------------------------------------
# Progress bar
# --------------------------------------------------
def _bar_shape(progress: float) -> Image.Image:
    """Mask (size of BAR_BOX) of the filled part of the bar."""
    x0, y0, _, _ = BAR_BOX
    end = BAR_LEFT + max(0.02, min(1.0, progress)) * (BAR_RIGHT - BAR_LEFT)
    mid = (BAR_TOP + BAR_BOTTOM) / 2
    points = [(BAR_LEFT, BAR_TOP), (end, BAR_TOP), (end + BAR_TIP, mid), (end, BAR_BOTTOM + 1), (BAR_LEFT, BAR_BOTTOM + 1)]
    big = Image.new("L", ((BAR_BOX[2] - x0) * 4, (BAR_BOX[3] - y0) * 4), 0)
    ImageDraw.Draw(big).polygon([((x - x0) * 4, (y - y0) * 4) for x, y in points], fill=255)
    return big.resize((BAR_BOX[2] - x0, BAR_BOX[3] - y0), Image.Resampling.LANCZOS)


@lru_cache(maxsize=1)
def _bar_gradient() -> Image.Image:
    """Dark red on the left → bright red → pink-white near the right, lighter on top."""
    w, h = BAR_BOX[2] - BAR_BOX[0], BAR_BOX[3] - BAR_BOX[1]
    stops = [(0.0, (110, 8, 18)), (0.55, (215, 25, 38)), (0.9, (255, 70, 70)), (1.0, (255, 150, 140))]
    row = Image.new("RGB", (w, 1))
    for x in range(w):
        t = x / (w - 1)
        for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
            if t0 <= t <= t1:
                k = (t - t0) / (t1 - t0)
                row.putpixel((x, 0), tuple(int(a + (b - a) * k) for a, b in zip(c0, c1)))
                break
    grad = row.resize((w, h))
    shade = Image.new("L", (1, h))
    for y in range(h):
        mid = (BAR_TOP + BAR_BOTTOM) / 2 - BAR_BOX[1]
        shade.putpixel((0, y), int(255 - 70 * min(1.0, abs(y - mid + 3) / 9)))
    return ImageChops.multiply(grad, Image.merge("RGB", [shade.resize((w, h))] * 3))


@lru_cache(maxsize=1)
def _stripe_pattern() -> Image.Image:
    """Diagonal energy stripes, 32 px period, wide enough to scroll one period."""
    w, h = BAR_BOX[2] - BAR_BOX[0] + 64, BAR_BOX[3] - BAR_BOX[1]
    img = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(img)
    for x in range(-h, w + h, 32):
        d.polygon([(x, h), (x + 12, h), (x + 12 + h, 0), (x + h, 0)], fill=70)
    return img.filter(ImageFilter.GaussianBlur(1.5))


def _draw_bar(frame: Image.Image, fill_mask: Image.Image, progress: float, i: int) -> None:
    box = BAR_BOX
    w, h = box[2] - box[0], box[3] - box[1]
    region = frame.crop(box)

    # glow under/around the fill (pulses)
    pulse = 0.5 + 0.5 * math.sin(_phase(i, 2))
    glow_alpha = fill_mask.filter(ImageFilter.GaussianBlur(6)).point(lambda v: int(v * (0.45 + 0.35 * pulse)))
    glow = Image.new("RGBA", (w, h), (255, 30, 40, 0))
    glow.putalpha(glow_alpha)
    region.alpha_composite(glow)

    # the fill itself + scrolling stripes
    fill = _bar_gradient().convert("RGBA")
    stripes = _stripe_pattern().crop((64 - (2 * 32 * i // FRAME_COUNT) % 32 - 32, 0, 64 - (2 * 32 * i // FRAME_COUNT) % 32 - 32 + w, h))
    fill = Image.composite(Image.new("RGBA", (w, h), (255, 200, 200, 255)), fill, stripes)
    fill.putalpha(fill_mask)
    region.alpha_composite(fill)

    # light sweep along the filled part
    end = BAR_LEFT + max(0.02, min(1.0, progress)) * (BAR_RIGHT - BAR_LEFT) - box[0]
    start = BAR_LEFT - box[0]
    sweep_x = start - 40 + (end - start + 80) * (i / FRAME_COUNT)
    band = Image.new("L", (w, h), 0)
    ImageDraw.Draw(band).rectangle((sweep_x - 10, 0, sweep_x + 10, h), fill=200)
    band = ImageChops.multiply(band.filter(ImageFilter.GaussianBlur(8)), fill_mask)
    light = Image.new("RGBA", (w, h), (255, 245, 240, 0))
    light.putalpha(band)
    region.alpha_composite(light)

    # glowing tip
    tip = Image.new("L", (w, h), 0)
    cy = (BAR_TOP + BAR_BOTTOM) / 2 - box[1]
    r = 7 + 3 * pulse
    ImageDraw.Draw(tip).ellipse((end + BAR_TIP / 2 - r, cy - r, end + BAR_TIP / 2 + r, cy + r), fill=255)
    tip = tip.filter(ImageFilter.GaussianBlur(5)).point(lambda v: int(v * (0.6 + 0.4 * pulse)))
    tip_layer = Image.new("RGBA", (w, h), (255, 220, 210, 0))
    tip_layer.putalpha(tip)
    region.alpha_composite(tip_layer)

    frame.paste(region, box[:2])


# --------------------------------------------------
# Flames
# --------------------------------------------------
@lru_cache(maxsize=2)
def _flame_mask(zone) -> Image.Image:
    """Where the flames are inside a zone: red parts + the black tongues next to them."""
    region = _background().crop(zone).convert("RGB")
    r, g, b = region.split()
    reddish = ImageChops.subtract(r, ImageChops.lighter(g, b)).point(lambda v: 255 if v > 38 else 0)
    near_red = reddish.filter(ImageFilter.MaxFilter(13))
    dark = region.convert("L").point(lambda v: 255 if v < 30 else 0)
    mask = ImageChops.lighter(reddish, ImageChops.multiply(dark, near_red))
    # keep the sword still
    sword = Image.new("L", region.size, 0)
    ImageDraw.Draw(sword).polygon([(x - zone[0], y - zone[1]) for x, y in SWORD_POLYGON], fill=255)
    mask = ImageChops.subtract(mask, sword.filter(ImageFilter.MaxFilter(9)))
    return mask.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.GaussianBlur(2))


@lru_cache(maxsize=2)
def _flicker_pattern(zone) -> Image.Image:
    """Soft wavy light pattern, 2 vertical periods taller than the zone (scrolls upward)."""
    w, h = zone[2] - zone[0], zone[3] - zone[1]
    period = 60
    col_h = h + period
    small = Image.new("L", (w // 4 + 1, col_h // 4 + 1))
    small.putdata([
        int(127 + 127 * math.sin(2 * math.pi * (y * 4) / period + (x * 4) / 45))
        for y in range(small.height) for x in range(small.width)
    ])
    return small.resize((w + 4, col_h + 4), Image.Resampling.BILINEAR), period


def _draw_flames(frame: Image.Image, bg: Image.Image, i: int) -> None:
    """Heat-wave: thin rows of the flames slide sideways in a wave that travels upward,
    plus brightness ripples rising through the red parts. Sky, ground and sword stay still."""
    t = _phase(i, 2)
    for zone in FLAME_ZONES:
        x0, y0, x1, y1 = zone
        w, h = x1 - x0, y1 - y0
        source = bg.crop(zone)
        warped = source.copy()  # gaps at the edges show the original
        for y in range(0, h, FLAME_STRIP):
            ay = y0 + y
            dx = FLAME_WAVE * math.sin(t + ay / 17) + 0.4 * FLAME_WAVE * math.sin(2 * t + ay / 6)
            warped.paste(source.crop((0, y, w, min(h, y + FLAME_STRIP))), (int(round(dx)), y))

        mask = _flame_mask(zone)
        region = frame.crop(zone)
        region.paste(warped, (0, 0), mask)

        pattern, period = _flicker_pattern(zone)
        offset = int(period * (i / FRAME_COUNT) * 2) % period
        ripple = pattern.crop((0, offset, w, offset + h))
        light_alpha = ImageChops.multiply(ripple, mask).point(lambda v: int(v * FLAME_GLOW))
        light = Image.new("RGBA", (w, h), (235, 55, 30, 0))
        light.putalpha(light_alpha)
        region.alpha_composite(light)
        frame.paste(region, zone[:2])


# --------------------------------------------------
# GIF
# --------------------------------------------------
def render_rank_gif(avatar, name, level, progress, progress_text, position_text, total_time, rank_name) -> io.BytesIO:
    bg = _background()
    base = bg.copy()
    _draw_static(base, avatar, name, level, progress_text, position_text, total_time, rank_name)

    fill_mask = _bar_shape(progress)
    rng = random.Random(level * 131 + int(progress * 1000))
    embers = [_Ember(rng, zone) for zone in FLAME_ZONES for _ in range(14)]

    frames = []
    for i in range(FRAME_COUNT):
        frame = base.copy()
        _draw_flames(frame, bg, i)
        _draw_ribbon(frame, i, RIBBON_PATH, RIBBON_INFO_PATH)
        _draw_bar(frame, fill_mask, progress, i)
        _draw_embers(frame, embers, i)
        frames.append(frame.convert("RGB"))

    dynamic = [*FLAME_ZONES, BAR_BOX]
    ribbon_box = _ribbon_box(RIBBON_PATH, RIBBON_INFO_PATH)
    if ribbon_box:
        dynamic.append(ribbon_box)
    return _encode_gif(base.convert("RGB"), frames, dynamic=dynamic, frame_ms=FRAME_MS)


async def build_rank_gif(member, level, progress, progress_text, position_text, total_time, rank_name) -> io.BytesIO:
    avatar = await _avatar_image(member)
    # A few seconds of CPU: run in a thread so the bot keeps responding.
    return await asyncio.to_thread(
        render_rank_gif, avatar, _name_of(member), level, progress,
        progress_text, position_text, total_time, rank_name,
    )
