"""Build assets/warn_bg.png from the original warn banner design.

Removes the placeholder texts ([USER_NAME], [PUNISHER_NAME], [ENTER REASON HERE])
by inpainting, so the bot can draw the real values on a clean background.
The hollow-person icons are left in: the avatars are pasted over them.

Run once (needs opencv-python + numpy, only on your PC, not on the bot server):
    python tools/build_warn_background.py
"""

from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "punshmentimg" / "warn_banner_template.png"
OUTPUT = ROOT / "assets" / "warn_bg.png"

# x0, y0, x1, y1 of each placeholder (pixels of the 1344x768 design), glow included
PLACEHOLDERS = [
    (430, 526, 620, 572),   # [USER_NAME]  (ring glow ends just above y=526)
    (696, 526, 944, 572),   # [PUNISHER_NAME]
    (548, 630, 796, 663),   # [ENTER REASON HERE]
]


def main() -> None:
    image = cv2.imread(str(SOURCE), cv2.IMREAD_COLOR)
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    mask = np.zeros(image.shape[:2], np.uint8)
    for x0, y0, x1, y1 in PLACEHOLDERS:
        box = hsv[y0:y1, x0:x1]
        # Text = bright pixels; glow = pixels clearly redder than the grey/purple sky.
        bgr = image[y0:y1, x0:x1].astype(int)
        red_glow = (bgr[..., 2] - bgr[..., 1]) > 22
        text = ((box[..., 2] > 120) | red_glow).astype(np.uint8) * 255
        text = cv2.dilate(text, np.ones((7, 7), np.uint8))
        mask[y0:y1, x0:x1] = np.maximum(mask[y0:y1, x0:x1], text)
    result = cv2.inpaint(image, mask, 6, cv2.INPAINT_TELEA)
    # Soften the filled areas a little so no streaks show.
    blurred = cv2.GaussianBlur(result, (0, 0), 3)
    soft = cv2.GaussianBlur(mask, (0, 0), 3).astype(np.float32)[..., None] / 255.0
    result = (result * (1 - soft) + blurred * soft).astype(np.uint8)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(OUTPUT), result)
    print(f"Saved {OUTPUT}")


if __name__ == "__main__":
    main()
