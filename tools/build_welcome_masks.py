"""One-time helper: builds the avatar/ring masks for assets/welcome_bg.webp.

Run again only if the welcome background changes:  python tools/build_welcome_masks.py
Needs numpy (not needed by the bot itself).
"""
import json
import os

import numpy as np
from PIL import Image, ImageFilter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "assets")
CX, CY = 672.0, 460.0       # ring centre (measured)
R_OUT = 126                  # outer limit of the ring
EDGE_MIN, EDGE_MAX, EDGE_DEFAULT = 98.5, 106.0, 99.5  # inner-edge search band
SS = 4                       # supersampling for smooth edges

img = np.asarray(Image.open(os.path.join(ASSETS, "welcome_bg.webp")).convert("RGB")).astype(float)
lum = img.mean(2)
sat = img.max(2) - img.min(2)
silver = np.clip((lum - 95) / 50, 0, 1) * np.clip((70 - sat) / 30, 0, 1)

# Inner edge of the silver ring for each angle: walk outward from just inside
# the ring and stop at the first pixel that stays silver for 2px. The placeholder
# figure touches the ring near the bottom, so the result is clamped to a band.
angles = 720
edge = np.zeros(angles)


def _silver_at(r, t):
    return silver[int(round(CY + r * np.sin(t))), int(round(CX + r * np.cos(t)))]


for i in range(angles):
    t = 2 * np.pi * i / angles
    r, found = EDGE_MIN, EDGE_DEFAULT
    while r < EDGE_MAX:
        if _silver_at(r, t) >= 0.5 and _silver_at(r + 1, t) >= 0.5:
            found = r
            break
        r += 0.5
    edge[i] = found
# Smooth outliers (median over neighbouring angles)
k = 7
pad = np.concatenate([edge[-k:], edge, edge[:k]])
edge = np.array([np.median(pad[i:i + 2 * k + 1]) for i in range(angles)])

box = int(R_OUT + 4)
x0, y0 = int(CX) - box, int(CY) - box
size = box * 2
yy, xx = np.mgrid[0:size * SS, 0:size * SS] / SS
dx, dy = xx + x0 - CX, yy + y0 - CY
rr = np.hypot(dx, dy)
ai = ((np.arctan2(dy, dx) % (2 * np.pi)) / (2 * np.pi) * angles).astype(int) % angles
local_edge = edge[ai]

# Avatar fills everything inside the ring and tucks 1.5px under it (no gap).
avatar = (rr < local_edge + 1.5).astype(np.uint8) * 255
avatar_mask = Image.fromarray(avatar).resize((size, size), Image.Resampling.LANCZOS)

# Ring overlay: original silver pixels drawn back on top of the avatar.
crop = img[y0:y0 + size, x0:x0 + size]
sil = silver[y0:y0 + size, x0:x0 + size]
yy1, xx1 = np.mgrid[0:size, 0:size]
r1 = np.hypot(xx1 + x0 - CX, yy1 + y0 - CY)
a1 = ((np.arctan2(yy1 + y0 - CY, xx1 + x0 - CX) % (2 * np.pi)) / (2 * np.pi) * angles).astype(int) % angles
band = (r1 >= edge[a1] - 0.5).astype(float)
alpha = np.clip(sil * 1.4, 0, 1) * band
alpha = np.maximum(alpha, (r1 >= edge[a1] + 1.5).astype(float))  # fully original outside avatar
ring = np.dstack([crop, alpha * 255]).astype(np.uint8)
ring_img = Image.fromarray(ring, "RGBA")

avatar_mask.save(os.path.join(ASSETS, "welcome_avatar_mask.png"))
ring_img.save(os.path.join(ASSETS, "welcome_ring_overlay.png"))
with open(os.path.join(ASSETS, "welcome_layout.json"), "w") as f:
    json.dump({"ring_box": [x0, y0, size, size],
               "inner_radius_min": float(edge.min()), "inner_radius_max": float(edge.max())}, f, indent=2)
print("box", x0, y0, size, "inner radius", edge.min(), edge.max())
