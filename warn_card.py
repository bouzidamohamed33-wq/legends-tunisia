"""Warn banner ("Warn & Punishment — Soul Society").

Draws on assets/warn_bg.png (the design with its placeholder texts removed,
built by tools/build_warn_background.py):
  * punished member's avatar inside the red ring, name under it
  * moderator's avatar inside the white ring, name under it
  * the reason typed in the panel, in the box at the bottom
"""

import io
import os
import unicodedata
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

try:  # Arabic letter joining + right-to-left order
    import arabic_reshaper
    from bidi.algorithm import get_display
except ImportError:  # pragma: no cover
    arabic_reshaper = None
    get_display = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(BASE_DIR, "assets")
BACKGROUND_PATH = os.path.join(ASSETS_DIR, "warn_bg.png")

# Fonts tried in order for every character (first one that has the glyph wins).
FONT_PATHS = [
    os.path.join(ASSETS_DIR, "NotoSans-Bold.ttf"),
    os.path.join(ASSETS_DIR, "NotoSansArabic-Bold.ttf"),
]

# Layout, in pixels of the 1344x768 design (measured from the original image).
AVATAR_RADIUS = 56.5                 # ring inner edge is at ~56 px
PUNISHED_AVATAR_CENTER = (525, 457)  # red ring
PUNISHER_AVATAR_CENTER = (819, 457)  # white ring

NAME_CAP_HEIGHT = 19
NAME_MIN_CAP_HEIGHT = 11
NAME_MAX_WIDTH = 270
PUNISHED_NAME_CENTER = (525, 544)
PUNISHER_NAME_CENTER = (819, 544)
NAME_FILL = (255, 249, 251)
NAME_GLOW = (225, 30, 45)
UPPERCASE_NAMES = True               # the design writes names in capitals

REASON_CENTER = (672, 646)
REASON_CAP_HEIGHT = 16
REASON_MIN_CAP_HEIGHT = 13           # smallest size for a one-line reason
REASON_TWO_LINE_CAP_HEIGHT = 11
REASON_TWO_LINE_GAP = 17             # baseline to baseline
REASON_MAX_WIDTH = 430
REASON_FILL = (222, 222, 221)


# --------------------------------------------------
# Fonts & text
# --------------------------------------------------
@lru_cache(maxsize=1)
def _background() -> Image.Image:
    return Image.open(BACKGROUND_PATH).convert("RGBA")


@lru_cache(maxsize=64)
def _font(index: int, size: int):
    return ImageFont.truetype(FONT_PATHS[index], size, layout_engine=ImageFont.Layout.BASIC)


@lru_cache(maxsize=8)
def _notdef_mask(index: int):
    return bytes(_font(index, 48).getmask("\U000F0000"))


@lru_cache(maxsize=4096)
def _has_glyph(index: int, ch: str) -> bool:
    font = _font(index, 48)
    mask = font.getmask(ch)
    if mask.size[0] == 0 or mask.size[1] == 0:
        return font.getlength(ch) > 0
    return bytes(mask) != _notdef_mask(index)


def _font_index_for(ch: str):
    if ch.isspace():
        return 0
    for i in range(len(FONT_PATHS)):
        if _has_glyph(i, ch):
            return i
    return None


@lru_cache(maxsize=1)
def _cap_ratio() -> float:
    bbox = _font(0, 200).getbbox("H")
    return (bbox[3] - bbox[1]) / 200


def _size_for_cap(cap_height: float) -> int:
    return max(8, round(cap_height / _cap_ratio()))


def _prepare_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "").strip()
    if arabic_reshaper and any("؀" <= c <= "ۿ" or "ݐ" <= c <= "ݿ" for c in text):
        text = get_display(arabic_reshaper.reshape(text))
    kept = "".join(c for c in text if _font_index_for(c) is not None)  # emojis dropped
    return " ".join(kept.split())


def _runs(text: str):
    runs = []
    for ch in text:
        idx = _font_index_for(ch)
        if runs and (runs[-1][0] == idx or ch.isspace()):
            runs[-1][1] += ch
        else:
            runs.append([idx, ch])
    return runs


def _measure(text: str, size: int) -> float:
    return sum(_font(i, size).getlength(t) for i, t in _runs(text))


def _text_mask(text: str, size: int, pad: int):
    width = _measure(text, size)
    layer_w, layer_h = int(width) + pad * 2, int(size * 1.6) + pad * 2
    baseline = pad + int(size * 1.05)
    mask = Image.new("L", (layer_w, layer_h), 0)
    draw = ImageDraw.Draw(mask)
    x = pad
    for idx, chunk in _runs(text):
        font = _font(idx, size)
        draw.text((x, baseline), chunk, font=font, fill=255, anchor="ls")
        x += font.getlength(chunk)
    return mask, width, baseline


def _draw_text(image, text, center, size, fill, glow=None):
    """Text centred on its capital letters; optional soft coloured glow behind it."""
    pad = int(size * 0.9)
    mask, width, baseline = _text_mask(text, size, pad)
    layer = Image.new("RGBA", mask.size, (0, 0, 0, 0))

    if glow:
        glow_alpha = mask.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.GaussianBlur(size * 0.35))
        glow_alpha = glow_alpha.point(lambda v: min(255, int(v * 1.6)))
        glow_layer = Image.new("RGBA", mask.size, glow + (0,))
        glow_layer.putalpha(glow_alpha)
        layer.alpha_composite(glow_layer)

    text_layer = Image.new("RGBA", mask.size, fill + (0,))
    text_layer.putalpha(mask)
    layer.alpha_composite(text_layer)

    cap = _cap_ratio() * size
    left = int(round(center[0] - width / 2 - pad))
    top = int(round(center[1] + cap / 2 - baseline))
    image.alpha_composite(layer, (left, top))


def _fit_size(text: str, cap_height: float, min_cap: float, max_width: int):
    """Largest size (down to min_cap) at which text fits, or None."""
    size = _size_for_cap(cap_height)
    min_size = _size_for_cap(min_cap)
    while size >= min_size:
        if _measure(text, size) <= max_width:
            return size
        size -= 1
    return None


def _ellipsize(text: str, size: int, max_width: int) -> str:
    if _measure(text, size) <= max_width:
        return text
    while text and _measure(text.rstrip() + "…", size) > max_width:
        text = text[:-1]
    return text.rstrip() + "…"


def _wrap_two_lines(text: str, size: int, max_width: int):
    words = text.split(" ")
    first = ""
    rest_index = len(words)
    for i, word in enumerate(words):
        candidate = f"{first} {word}".strip()
        if _measure(candidate, size) > max_width:
            rest_index = i
            break
        first = candidate
    if not first:  # one huge word: cut by characters
        cut = len(text)
        while cut > 1 and _measure(text[:cut], size) > max_width:
            cut -= 1
        return [text[:cut], _ellipsize(text[cut:], size, max_width)]
    second = " ".join(words[rest_index:])
    return [first, _ellipsize(second, size, max_width)] if second else [first]


# --------------------------------------------------
# Drawing
# --------------------------------------------------
def _paste_avatar(image: Image.Image, avatar: Image.Image, center) -> None:
    diameter = int(round(AVATAR_RADIUS * 2))
    avatar = ImageOps.fit(avatar.convert("RGBA"), (diameter, diameter), method=Image.Resampling.LANCZOS)
    # Smooth circular edge: draw the mask 4x bigger, then shrink it.
    big = Image.new("L", (diameter * 4, diameter * 4), 0)
    ImageDraw.Draw(big).ellipse((0, 0, diameter * 4 - 1, diameter * 4 - 1), fill=255)
    circle = big.resize((diameter, diameter), Image.Resampling.LANCZOS)
    alpha = Image.composite(avatar.getchannel("A"), Image.new("L", circle.size, 0), circle)
    avatar.putalpha(alpha)
    image.alpha_composite(avatar, (int(round(center[0] - diameter / 2)), int(round(center[1] - diameter / 2))))


def _draw_name(image, name: str, center) -> None:
    text = _prepare_text(name)
    if UPPERCASE_NAMES:
        text = text.upper()
    text = text or "UNKNOWN"
    size = _fit_size(text, NAME_CAP_HEIGHT, NAME_MIN_CAP_HEIGHT, NAME_MAX_WIDTH)
    if size is None:
        size = _size_for_cap(NAME_MIN_CAP_HEIGHT)
        text = _ellipsize(text, size, NAME_MAX_WIDTH)
    _draw_text(image, text, center, size, NAME_FILL, glow=NAME_GLOW)


def _draw_reason(image, reason: str) -> None:
    text = _prepare_text(reason) or "No reason provided"
    size = _fit_size(text, REASON_CAP_HEIGHT, REASON_MIN_CAP_HEIGHT, REASON_MAX_WIDTH)
    if size is not None:
        _draw_text(image, text, REASON_CENTER, size, REASON_FILL)
        return
    size = _size_for_cap(REASON_TWO_LINE_CAP_HEIGHT)
    lines = _wrap_two_lines(text, size, REASON_MAX_WIDTH)
    if len(lines) == 1:
        _draw_text(image, lines[0], REASON_CENTER, size, REASON_FILL)
        return
    half = REASON_TWO_LINE_GAP / 2
    cx, cy = REASON_CENTER[0], REASON_CENTER[1] - 3  # keep clear of "PENAL CODE"
    _draw_text(image, lines[0], (cx, cy - half), size, REASON_FILL)
    _draw_text(image, lines[1], (cx, cy + half), size, REASON_FILL)


def render_warn_card(
    punished_avatar: Image.Image,
    punished_name: str,
    punisher_avatar: Image.Image,
    punisher_name: str,
    reason: str,
) -> io.BytesIO:
    image = _background().copy()
    _paste_avatar(image, punished_avatar, PUNISHED_AVATAR_CENTER)
    _paste_avatar(image, punisher_avatar, PUNISHER_AVATAR_CENTER)
    _draw_name(image, punished_name, PUNISHED_NAME_CENTER)
    _draw_name(image, punisher_name, PUNISHER_NAME_CENTER)
    _draw_reason(image, reason)

    output = io.BytesIO()
    image.convert("RGB").save(output, format="PNG")
    output.seek(0)
    return output


# --------------------------------------------------
# Discord side
# --------------------------------------------------
async def _avatar_image(user) -> Image.Image:
    try:
        data = await user.display_avatar.replace(size=256, format="png").read()
        return Image.open(io.BytesIO(data)).convert("RGBA")
    except Exception as exc:
        print(f"Warn card: avatar load failed for {getattr(user, 'id', '?')}: {exc}")
        return Image.new("RGBA", (256, 256), (40, 40, 48, 255))


def _name_of(user) -> str:
    name = getattr(user, "display_name", None) or user.name
    return name if _prepare_text(name) else user.name


async def build_warn_card(member, punisher, reason: str) -> io.BytesIO:
    punished_avatar = await _avatar_image(member)
    punisher_avatar = await _avatar_image(punisher)
    return render_warn_card(
        punished_avatar, _name_of(member), punisher_avatar, _name_of(punisher), reason
    )
