"""Animated "Voice Command Center — Soul Society" banner (GIF) for the temp voice panel.

Background: assets/voice_panel_bg.png (design with the [PLACEHOLDERS] removed),
built by tools/build_punishment_backgrounds.py.

Static: owner avatar, channel name, created time and the 9 info boxes
(Owner, Channel, Privacy, Members, Limit, Region, Bitrate, Visibility, 18+ Mode).
Animated (loop):
  * the eclipse moon breathes (glow pulse)
  * the LIVE dot blinks
  * the red frame around the avatar pulses
  * a light sweep runs over the "SOUL SOCIETY" watermark
  * embers rise on the right of the main card and along the sword side
"""

import asyncio
import io
import math
import os
import random
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from level_up_gif import FRAME_COUNT, FRAME_MS, _Ember, _add_light, _draw_embers, _encode_gif
from soul_society_card import (
    ASSETS_DIR,
    _avatar_image,
    _draw_text,
    _ellipsize,
    _fit_size,
    _measure,
    _prepare_text,
    _size_for_cap,
)

BACKGROUND_PATH = os.path.join(ASSETS_DIR, "voice_panel_bg.png")

# --- layout (pixels of the 1344x768 design) ---
AVATAR_BOX = (101, 347, 327, 573)        # inside the red rounded frame
AVATAR_CORNER = 20

VALUE_CAP = 14.5                         # white values in the info boxes
VALUE_MIN_CAP = 9
VALUE_FILL = (250, 248, 248)
TOP_VALUES = {                           # key: (left x, centre y, max width)
    "owner": (124, 240, 210),
    "channel": (438, 240, 210),
    "privacy": (753, 240, 210),
    "members": (1067, 240, 210),
}
BOTTOM_VALUES = {
    "limit": (123, 701, 150),
    "region": (375, 701, 150),
    "bitrate": (627, 701, 150),
    "visibility": (878, 701, 150),
    "nsfw": (1130, 701, 150),
}

TITLE_LEFT = 377                         # big channel name
TITLE_CENTER_Y = 428
TITLE_CAP = 33
TITLE_MIN_CAP = 18
TITLE_MAX_WIDTH = 880
TITLE_FILL = (255, 250, 250)
TITLE_GLOW = (225, 30, 45)

TIME_LEFT = 494                          # after "Created" in the pill
TIME_CENTER_Y = 539
TIME_CAP = 13.5
TIME_MAX_WIDTH = 62
TIME_FILL = (240, 238, 238)

# --- animated areas ---
MOON_BOX = (935, 40, 1215, 300)
UI_BOXES_NEAR_MOON = [(996, 184, 1292, 270), (1106, 66, 1294, 106)]  # Members box, LIVE/READY pills
LIVE_DOT = (1129, 86)
LIVE_BOX = (1112, 70, 1146, 102)
FRAME_BOX = (80, 326, 348, 594)          # red frame around the avatar
WATERMARK_BOX = (722, 508, 1280, 600)
EMBER_ZONES = [(965, 300, 1275, 505), (4, 300, 74, 760)]


def _background() -> Image.Image:
    return Image.open(BACKGROUND_PATH).convert("RGBA")


def _phase(i: int, cycles: int = 1) -> float:
    return 2 * math.pi * cycles * i / FRAME_COUNT


# --------------------------------------------------
# Static content
# --------------------------------------------------
def _paste_avatar(image: Image.Image, avatar: Image.Image) -> None:
    x0, y0, x1, y1 = AVATAR_BOX
    w, h = x1 - x0, y1 - y0
    avatar = ImageOps.fit(avatar.convert("RGBA"), (w, h), method=Image.Resampling.LANCZOS)
    big = Image.new("L", (w * 4, h * 4), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, w * 4 - 1, h * 4 - 1), radius=AVATAR_CORNER * 4, fill=255)
    shape = big.resize((w, h), Image.Resampling.LANCZOS)
    avatar.putalpha(ImageChops.multiply(avatar.getchannel("A"), shape))
    image.alpha_composite(avatar, (x0, y0))


def _fitted(text: str, cap: float, min_cap: float, max_width: int):
    text = _prepare_text(text) or "—"
    size = _fit_size(text, cap, min_cap, max_width)
    if size is None:
        size = _size_for_cap(min_cap)
        text = _ellipsize(text, size, max_width)
    return text, size


def _draw_left(image, text: str, left: int, center_y: int, cap: float, min_cap: float, max_width: int,
               fill, glow=None) -> None:
    text, size = _fitted(text, cap, min_cap, max_width)
    _draw_text(image, text, (left + _measure(text, size) / 2, center_y), size, fill, glow)


def _draw_static(base: Image.Image, avatar: Image.Image, info: dict) -> None:
    _paste_avatar(base, avatar)
    for key, (left, y, width) in {**TOP_VALUES, **BOTTOM_VALUES}.items():
        _draw_left(base, str(info.get(key, "—")), left, y, VALUE_CAP, VALUE_MIN_CAP, width, VALUE_FILL)
    _draw_left(base, str(info.get("channel_name", "Voice Room")), TITLE_LEFT, TITLE_CENTER_Y,
               TITLE_CAP, TITLE_MIN_CAP, TITLE_MAX_WIDTH, TITLE_FILL, TITLE_GLOW)
    _draw_left(base, str(info.get("created", "")), TIME_LEFT, TIME_CENTER_Y,
               TIME_CAP, 8, TIME_MAX_WIDTH, TIME_FILL)


# --------------------------------------------------
# Animation masks (built once from the background)
# --------------------------------------------------
@lru_cache(maxsize=1)
def _masks():
    bg = _background().convert("RGB")

    # Moon: its bright rim/rays, but not the UI boxes in front of it.
    moon = bg.crop(MOON_BOX).convert("L").point(lambda v: 255 if v > 120 else 0)
    cut = Image.new("L", moon.size, 255)
    for x0, y0, x1, y1 in UI_BOXES_NEAR_MOON:
        ImageDraw.Draw(cut).rectangle((x0 - MOON_BOX[0], y0 - MOON_BOX[1], x1 - MOON_BOX[0], y1 - MOON_BOX[1]), fill=0)
    moon = ImageChops.multiply(moon.filter(ImageFilter.GaussianBlur(4)), cut)

    # Avatar frame: the strong red border pixels (the avatar inside is excluded).
    region = bg.crop(FRAME_BOX)
    r, g, _ = region.split()
    red = ImageChops.subtract(r, g).point(lambda v: 255 if v > 70 else 0)
    inner = Image.new("L", region.size, 255)
    ax0, ay0, ax1, ay1 = AVATAR_BOX
    ImageDraw.Draw(inner).rectangle((ax0 - FRAME_BOX[0], ay0 - FRAME_BOX[1], ax1 - FRAME_BOX[0], ay1 - FRAME_BOX[1]), fill=0)
    frame = ImageChops.multiply(red.filter(ImageFilter.GaussianBlur(3)), inner)

    # Watermark: the pinkish letters of "SOUL SOCIETY".
    wm = bg.crop(WATERMARK_BOX)
    r, g, _ = wm.split()
    letters = ImageChops.multiply(
        r.point(lambda v: 255 if v > 100 else 0),
        ImageChops.subtract(r, g).point(lambda v: 255 if v > 25 else 0),
    ).filter(ImageFilter.GaussianBlur(1))
    return moon, frame, letters


@lru_cache(maxsize=1)
def _live_glow() -> Image.Image:
    w, h = LIVE_BOX[2] - LIVE_BOX[0], LIVE_BOX[3] - LIVE_BOX[1]
    mask = Image.new("L", (w, h), 0)
    cx, cy = LIVE_DOT[0] - LIVE_BOX[0], LIVE_DOT[1] - LIVE_BOX[1]
    ImageDraw.Draw(mask).ellipse((cx - 9, cy - 9, cx + 9, cy + 9), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(4))
    core = Image.new("L", (w, h), 0)
    ImageDraw.Draw(core).ellipse((cx - 4, cy - 4, cx + 4, cy + 4), fill=255)
    return ImageChops.lighter(mask, core)


def _draw_watermark_sweep(frame: Image.Image, letters: Image.Image, i: int) -> None:
    w, h = letters.size
    t = i / FRAME_COUNT
    # one pass per loop, with a pause: the band crosses during the first 60 % of the loop
    x = -120 + (w + 240) * min(1.0, t / 0.6)
    band = Image.new("L", (w, h), 0)
    ImageDraw.Draw(band).polygon([(x - 30, h), (x + 10, h), (x + 50, 0), (x + 10, 0)], fill=255)
    band = band.filter(ImageFilter.GaussianBlur(12))
    _add_light(frame, WATERMARK_BOX, ImageChops.multiply(band, letters), (255, 205, 205), 0.85)


def _render_frames(avatar: Image.Image, info: dict):
    bg = _background()
    base = bg.copy()
    _draw_static(base, avatar, info)
    moon, frame_mask, letters = _masks()
    live = _live_glow()
    rng = random.Random(hash(info.get("channel_name", "")) & 0xFFFF)
    embers = [_Ember(rng, zone) for zone in EMBER_ZONES for _ in range(9)]

    frames = []
    for i in range(FRAME_COUNT):
        frame = base.copy()
        pulse = 0.5 + 0.5 * math.sin(_phase(i))
        _add_light(frame, MOON_BOX, moon, (255, 225, 225), 0.10 + 0.30 * pulse)
        _add_light(frame, FRAME_BOX, frame_mask, (255, 70, 80), 0.15 + 0.55 * (0.5 + 0.5 * math.sin(_phase(i, 2))))
        blink = 1.0 if (i // 4) % 2 == 0 else 0.25
        _add_light(frame, LIVE_BOX, live, (255, 60, 70), blink)
        _draw_watermark_sweep(frame, letters, i)
        _draw_embers(frame, embers, i)
        frames.append(frame.convert("RGB"))
    return base.convert("RGB"), frames


def render_voice_panel_gif(avatar: Image.Image, info: dict) -> io.BytesIO:
    base, frames = _render_frames(avatar, info)
    dynamic = [MOON_BOX, FRAME_BOX, LIVE_BOX, WATERMARK_BOX, *EMBER_ZONES]
    return _encode_gif(base, frames, dynamic=dynamic, frame_ms=FRAME_MS)


def render_voice_panel_png(avatar: Image.Image, info: dict) -> io.BytesIO:
    base = _background()
    _draw_static(base, avatar, info)
    out = io.BytesIO()
    base.convert("RGB").save(out, format="PNG")
    out.seek(0)
    return out


async def build_voice_panel_gif(owner, info: dict) -> io.BytesIO:
    """info keys: owner, channel, privacy, members, channel_name, created,
    limit, region, bitrate, visibility, nsfw (all strings)."""
    avatar = await _avatar_image(owner)
    return await asyncio.to_thread(render_voice_panel_gif, avatar, info)
