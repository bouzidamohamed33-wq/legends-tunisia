import io
import os
import unicodedata
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

try:  # Arabic letter joining + right-to-left order (optional but recommended)
    import arabic_reshaper
    from bidi.algorithm import get_display
except ImportError:  # pragma: no cover
    arabic_reshaper = None
    get_display = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(BASE_DIR, "assets")

BACKGROUND_PATH = os.path.join(ASSETS_DIR, "welcome_bg.webp")
AVATAR_MASK_PATH = os.path.join(ASSETS_DIR, "welcome_avatar_mask.png")
RING_OVERLAY_PATH = os.path.join(ASSETS_DIR, "welcome_ring_overlay.png")

# Fonts tried in order for every character (first one that has the glyph wins).
FONT_PATHS = [
    os.path.join(ASSETS_DIR, "Cinzel.ttf"),              # main style (Latin)
    os.path.join(ASSETS_DIR, "NotoSans-Bold.ttf"),       # other Latin/Greek/Cyrillic
    os.path.join(ASSETS_DIR, "NotoSansArabic-Bold.ttf"),  # Arabic
]

# Layout, in pixels of the 1344x768 background (measured from the design).
RING_BOX = (542, 330, 260, 260)         # x, y, w, h of the avatar/ring masks
RING_CENTER = (672, 460)
AVATAR_DIAMETER = 216                   # covers the ring's inner edge + overlap

NAME_CENTER = (672, 627)
NAME_CAP_HEIGHT = 41                    # height of capital letters
NAME_MAX_WIDTH = 560

MEMBER_CENTER = (671, 681)              # between the two flourishes
MEMBER_CAP_HEIGHT = 21
MEMBER_MAX_WIDTH = 228                  # flourish tips are at x=544 and x=798

# Kept for the debug line in bot.py
AVATAR_SIZE = (AVATAR_DIAMETER, AVATAR_DIAMETER)
AVATAR_POSITION = RING_CENTER
FONT_SIZE = NAME_CAP_HEIGHT


# --------------------------------------------------
# Assets
# --------------------------------------------------
@lru_cache(maxsize=1)
def _assets():
    background = Image.open(BACKGROUND_PATH).convert("RGBA")
    avatar_mask = Image.open(AVATAR_MASK_PATH).convert("L")
    ring_overlay = Image.open(RING_OVERLAY_PATH).convert("RGBA")
    return background, avatar_mask, ring_overlay


@lru_cache(maxsize=64)
def _font(index: int, size: int):
    font = ImageFont.truetype(FONT_PATHS[index], size, layout_engine=ImageFont.Layout.BASIC)
    if index == 0:
        try:
            font.set_variation_by_name("Bold")
        except Exception:
            pass
    return font


@lru_cache(maxsize=8)
def _notdef_mask(index: int):
    return bytes(_font(index, 48).getmask("\U000F0000"))


@lru_cache(maxsize=4096)
def _has_glyph(index: int, ch: str) -> bool:
    font = _font(index, 48)
    mask = font.getmask(ch)
    if mask.size[0] == 0 or mask.size[1] == 0:
        return font.getlength(ch) > 0  # spaces etc.
    return bytes(mask) != _notdef_mask(index)


def _font_index_for(ch: str):
    if ch.isspace():
        return 0
    for i in range(len(FONT_PATHS)):
        if _has_glyph(i, ch):
            return i
    return None


@lru_cache(maxsize=1)
def _cap_ratio():
    """Cap height / font size for the main font."""
    font = _font(0, 200)
    bbox = font.getbbox("H")
    return (bbox[3] - bbox[1]) / 200


# --------------------------------------------------
# Text
# --------------------------------------------------
def _prepare_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text).strip()
    if arabic_reshaper and any("؀" <= c <= "ۿ" or "ݐ" <= c <= "ݿ" for c in text):
        text = get_display(arabic_reshaper.reshape(text))
    # Keep only characters that one of our fonts can draw (emojis are dropped).
    kept = "".join(c for c in text if _font_index_for(c) is not None)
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


def _draw_styled_text(image: Image.Image, text: str, center, cap_height: int, max_width: int):
    """Silver text with a dark outline and a red glow, like the design."""
    size = max(8, round(cap_height / _cap_ratio()))
    while size > 10 and _measure(text, size) > max_width:
        size -= 1

    width = _measure(text, size)
    cap = _cap_ratio() * size
    pad = int(size * 0.8)
    layer_w, layer_h = int(width) + pad * 2, int(size * 1.6) + pad * 2
    baseline = pad + int(size * 1.05)

    mask = Image.new("L", (layer_w, layer_h), 0)
    draw = ImageDraw.Draw(mask)
    x = pad
    for idx, chunk in _runs(text):
        font = _font(idx, size)
        draw.text((x, baseline), chunk, font=font, fill=255, anchor="ls")
        x += font.getlength(chunk)

    stroke_w = max(1, round(size / 26))
    outline = mask.filter(ImageFilter.MaxFilter(stroke_w * 2 + 1))

    # Red glow
    glow_alpha = mask.filter(ImageFilter.MaxFilter(max(3, (stroke_w * 2 + 1) | 1)))
    glow_alpha = glow_alpha.filter(ImageFilter.GaussianBlur(size * 0.28))
    glow_alpha = glow_alpha.point(lambda v: int(v * 0.85))
    glow = Image.new("RGBA", (layer_w, layer_h), (200, 18, 38, 0))
    glow.putalpha(glow_alpha)

    # Dark outline
    dark = Image.new("RGBA", (layer_w, layer_h), (28, 8, 12, 0))
    dark.putalpha(outline.point(lambda v: int(v * 0.9)))

    # Silver gradient fill: bright white at the top of the letters, soft grey below
    top = baseline - cap
    gradient = Image.new("RGBA", (1, layer_h))
    for y in range(layer_h):
        t = min(1.0, max(0.0, (y - top) / max(1.0, cap)))
        r = int(250 - 62 * t)
        g = int(246 - 66 * t)
        b = int(246 - 64 * t)
        gradient.putpixel((0, y), (r, g, b, 255))
    fill = gradient.resize((layer_w, layer_h))
    fill.putalpha(mask)

    layer = Image.new("RGBA", (layer_w, layer_h), (0, 0, 0, 0))
    layer.alpha_composite(glow)
    layer.alpha_composite(dark)
    layer.alpha_composite(fill)

    # Centre on the capital letters (not on descenders)
    left = int(center[0] - width / 2 - pad)
    top_y = int(center[1] + cap / 2 - baseline)
    image.alpha_composite(layer, (left, top_y))


# --------------------------------------------------
# Card
# --------------------------------------------------
async def _avatar_image(member) -> Image.Image:
    avatar_bytes = await member.display_avatar.replace(size=512, format="png").read()
    return Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")


def render_welcome_card(avatar: Image.Image, username: str, member_number: int) -> io.BytesIO:
    background, avatar_mask, ring_overlay = _assets()
    image = background.copy()

    # 1. Avatar, filling the ring right up to its inner edge
    box_x, box_y, box_w, box_h = RING_BOX
    avatar = ImageOps.fit(avatar.convert("RGBA"), (AVATAR_DIAMETER, AVATAR_DIAMETER),
                          method=Image.Resampling.LANCZOS)
    avatar_layer = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
    avatar_layer.paste(avatar, (RING_CENTER[0] - box_x - AVATAR_DIAMETER // 2,
                                RING_CENTER[1] - box_y - AVATAR_DIAMETER // 2))
    avatar_layer.putalpha(ImageChops.multiply(avatar_layer.getchannel("A"), avatar_mask))
    image.alpha_composite(avatar_layer, (box_x, box_y))
    # Original ring drawn back on top, so it shows fully with no gap
    image.alpha_composite(ring_overlay, (box_x, box_y))

    # 2. Username
    name = _prepare_text(username) or "NEW MEMBER"
    _draw_styled_text(image, name, NAME_CENTER, NAME_CAP_HEIGHT, NAME_MAX_WIDTH)

    # 3. Member number
    _draw_styled_text(image, f"MEMBER #{member_number:04d}", MEMBER_CENTER,
                      MEMBER_CAP_HEIGHT, MEMBER_MAX_WIDTH)

    output = io.BytesIO()
    image.convert("RGB").save(output, format="PNG")
    output.seek(0)
    return output


async def build_welcome_card(member, background_url: str = None) -> io.BytesIO:
    try:
        avatar = await _avatar_image(member)
    except Exception as e:
        print(f"⚠️ Error loading avatar: {e}")
        avatar = Image.new("RGBA", (512, 512), (40, 40, 48, 255))

    username = member.display_name
    if not _prepare_text(username):
        username = member.name

    member_number = member.guild.member_count or 0
    return render_welcome_card(avatar, username, member_number)
