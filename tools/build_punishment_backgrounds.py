"""Build the clean backgrounds for the Soul Society punishment banners.

Removes the placeholder texts ([USER_NAME], [PUNISHER_NAME], [REASON HERE], ...)
by inpainting, so the bot can draw the real values on a clean image.
The hollow-person icons are left in: the avatars are pasted over them.

Run once after changing a design (needs opencv-python + numpy, only on your PC):
    python tools/build_punishment_backgrounds.py
"""

import json
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent

# x0, y0, x1, y1 of each placeholder (pixels of each design), glow included.
DESIGNS = {
    "warn": {
        "source": ROOT / "punshmentimg" / "warn_banner_template.png",
        "output": ROOT / "assets" / "warn_bg.png",
        "boxes": [
            (430, 526, 620, 572),   # [USER_NAME]  (ring glow ends just above y=526)
            (696, 526, 944, 572),   # [PUNISHER_NAME]
            (548, 630, 796, 663),   # [ENTER REASON HERE]
        ],
    },
    "timeout": {
        "source": ROOT / "punshmentimg" / "timeout_banner_template.png",
        "output": ROOT / "assets" / "timeout_bg.png",
        "boxes": [
            (430, 526, 620, 572),   # [USER_NAME]
            (680, 526, 958, 572),   # [MODERATOR_NAME]
            (528, 628, 816, 655),   # REASON: [REASON HERE]        (redrawn whole)
            (528, 655, 816, 682),   # DURATION: [DURATION HERE]    (redrawn whole)
        ],
    },
    "voicemute": {
        "source": ROOT / "punshmentimg" / "voicemute_banner_template.png",
        "output": ROOT / "assets" / "voicemute_bg.png",
        "boxes": [  # same layout as the timeout banner
            (430, 526, 620, 572),   # [USER_NAME]
            (680, 526, 958, 572),   # [MODERATOR_NAME]
            (528, 628, 816, 655),   # REASON: [REASON HERE]
            (528, 655, 816, 682),   # DURATION: [DURATION HERE]
        ],
    },
    "ban": {
        "source": ROOT / "punshmentimg" / "ban_banner_template.png",
        "output": ROOT / "assets" / "ban_bg.png",
        "boxes": [  # 1344x756 design, everything ~8 px higher than the timeout one
            (430, 519, 620, 563),   # [USER_NAME]
            (680, 519, 958, 563),   # [MODERATOR_NAME]
            (528, 618, 816, 644),   # REASON: [REASON HERE]
            (528, 644, 816, 671),   # DURATION: [DURATION HERE]
        ],
    },
    "levelup": {
        "source": ROOT / "punshmentimg" / "levelup_banner_template.png",
        "output": ROOT / "assets" / "levelup_bg.png",
        "boxes": [
            (585, 469, 758, 506),          # [USER_NAME]
            (452, 554, 594, 592, "white"),  # LEVL 14  (inside the OLD badge: keep the red)
            (743, 556, 902, 596, "white"),  # LEVL 15  (inside the NEW badge)
            (530, 650, 814, 673),          # CURRENT RANK: [RANK_NAME]        (redrawn whole)
            (505, 673, 838, 697),          # NEXT MILESTONE: [NEXT_LEVEL_INFO] (redrawn whole)
        ],
        # Paper ribbon on the sword handle: cut out (animated by level_up_gif.py)
        # and removed from the background.
        "ribbon": {
            "polygon": [(84, 138), (160, 103), (177, 103), (187, 109), (185, 124), (173, 150),
                        (160, 185), (151, 215), (141, 285), (115, 285), (100, 240), (84, 175)],
            "output": ROOT / "assets" / "levelup_ribbon.png",
            "info": ROOT / "assets" / "levelup_ribbon.json",
        },
    },
    "rank": {
        "source": ROOT / "punshmentimg" / "rank_banner_template.png",
        "output": ROOT / "assets" / "rank_bg.png",
        "boxes": [
            (575, 469, 770, 506),           # [USER_NAME]
            (442, 548, 495, 580, "white"),  # [00] in the LEVEL hexagon ("LEVEL" word stays)
            (755, 512, 912, 538),           # [LEVEL_PROGRESS]
            (826, 575, 906, 595, "white"),  # RANK #[0]  (redrawn whole)
            (530, 651, 812, 675),           # TOTAL VOICE TIME: [TIME_HERE]  (redrawn whole)
            (535, 674, 808, 697),           # CURRENT RANK: [RANK_NAME]      (redrawn whole)
        ],
        "ribbon": {  # same sword as the level-up design
            "polygon": [(84, 138), (160, 103), (177, 103), (187, 109), (185, 124), (173, 150),
                        (160, 185), (151, 215), (141, 285), (115, 285), (100, 240), (84, 175)],
            "output": ROOT / "assets" / "rank_ribbon.png",
            "info": ROOT / "assets" / "rank_ribbon.json",
        },
    },
    "voicepanel": {  # temp voice control panel banner (voice_panel_gif.py)
        "source": ROOT / "punshmentimg" / "voice_panel_template.jpg",
        "output": ROOT / "assets" / "voice_panel_bg.png",
        "boxes": [
            (119, 226, 226, 255),    # [OWNER]
            (433, 226, 564, 255),    # [CHANNEL]
            (748, 226, 868, 255),    # [PRIVACY]
            (1062, 226, 1196, 255),  # [MEMBERS]
            (362, 383, 1000, 466, "full"),  # [CHANNEL_NAME]  (red glow: refill the whole box)
            (489, 527, 553, 552),    # [TIME]  (inside the "Created" pill)
            (118, 687, 202, 715),    # [LIMIT]
            (370, 687, 478, 715),    # [REGION]
            (622, 687, 738, 715),    # [BITRATE]
            (873, 687, 1009, 715),   # [VISIBILITY]
            (1125, 687, 1214, 715),  # [NSFW]
        ],
    },
    "chatmute": {
        "source": ROOT / "punshmentimg" / "chatmute_banner_template.png",
        "output": ROOT / "assets" / "chatmute_bg.png",
        "boxes": [  # same layout as the timeout banner
            (430, 526, 620, 572),   # [USER_NAME]
            (680, 526, 958, 572),   # [MODERATOR_NAME]
            (528, 628, 816, 655),   # REASON: [REASON HERE]
            (528, 655, 816, 682),   # DURATION: [DURATION HERE]
        ],
    },
}


def _cut_ribbon(image, ribbon: dict):
    """Save the ribbon as a transparent PNG (+ its position) and return its mask."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    region = np.zeros_like(gray)
    cv2.fillPoly(region, [np.array(ribbon["polygon"], np.int32)], 255)
    mask = ((gray > 62) & (region > 0)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    keep = np.zeros_like(mask)
    for k in range(1, count):
        if stats[k, cv2.CC_STAT_AREA] > 150:  # drop rain specks
            keep[labels == k] = 255
    # Include the dark ink outline, with a soft edge.
    alpha = cv2.GaussianBlur(cv2.dilate(keep, np.ones((5, 5), np.uint8)), (0, 0), 0.8)
    ys, xs = np.nonzero(alpha)
    x0, y0, x1, y1 = xs.min(), ys.min(), xs.max() + 1, ys.max() + 1
    rgba = cv2.cvtColor(image, cv2.COLOR_BGR2BGRA)
    rgba[..., 3] = alpha
    cv2.imwrite(str(ribbon["output"]), rgba[y0:y1, x0:x1])
    ribbon["info"].write_text(json.dumps({"x": int(x0), "y": int(y0)}))
    print(f"ribbon: saved {ribbon['output']} at ({x0}, {y0})")
    return keep


def build(name: str, design: dict) -> None:
    image = cv2.imread(str(design["source"]), cv2.IMREAD_COLOR)
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    mask = np.zeros(image.shape[:2], np.uint8)
    for x0, y0, x1, y1, *mode in design["boxes"]:
        box = hsv[y0:y1, x0:x1]
        bgr = image[y0:y1, x0:x1].astype(int)
        if mode == ["full"]:
            # Plain area (e.g. a glowing title on a flat card): refill the whole box.
            text = np.full(box.shape[:2], 255, np.uint8)
        elif mode == ["white"]:
            # Text on a red badge: only the whitish letters (green channel high).
            text = (bgr[..., 1] > 120).astype(np.uint8) * 255
        else:
            # Text = bright pixels; glow = pixels clearly redder than the grey/purple sky.
            red_glow = (bgr[..., 2] - bgr[..., 1]) > 22
            text = ((box[..., 2] > 120) | red_glow).astype(np.uint8) * 255
        text = cv2.dilate(text, np.ones((7, 7), np.uint8))
        mask[y0:y1, x0:x1] = np.maximum(mask[y0:y1, x0:x1], text)
    if "ribbon" in design:
        ribbon_mask = _cut_ribbon(image, design["ribbon"])
        mask = np.maximum(mask, cv2.dilate(ribbon_mask, np.ones((9, 9), np.uint8)))
    result = cv2.inpaint(image, mask, 6, cv2.INPAINT_TELEA)
    # Soften the filled areas a little so no streaks show.
    blurred = cv2.GaussianBlur(result, (0, 0), 3)
    soft = cv2.GaussianBlur(mask, (0, 0), 3).astype(np.float32)[..., None] / 255.0
    result = (result * (1 - soft) + blurred * soft).astype(np.uint8)
    design["output"].parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(design["output"]), result)
    print(f"{name}: saved {design['output']}")


def main() -> None:
    for name, design in DESIGNS.items():
        build(name, design)


if __name__ == "__main__":
    main()
