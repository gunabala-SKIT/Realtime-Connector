"""What a person looks like, to recognise them when they come back (plan docs/HANDWASH_TRACKING_PLAN.md
§2.1c). Pure image maths - no extra model.

The tracker forgets a person as soon as they leave the picture, so whoever walks back in gets a new
number. To link the two visits we keep a colour signature of each person's **shirt**: an HSV
hue/saturation histogram of the area between their shoulders and hips, found by the pose model the
PPE check already runs. Only the shirt, because the person's box is mostly wall, shelves and door,
and that background made whole-box colours useless (measured on the 2026-12-11 test clip: same
person and different people overlapped). Shirt-only on that clip: the same person on two visits
0.37-0.48 apart from only 3 looks, two different people 0.77-0.91 (Bhattacharyya distance: 0 = the
same colours, 1 = nothing in common).

A signature is only taken when the person is clearly visible: both shoulders found, shoulders at
least `MIN_SHOULDER_PX` apart, and their box not overlapping anyone else's (a half-hidden person
mixes in the other one's colours).

Limit: it tells people apart by clothes. Staff in identical uniforms look the same to it; the
matching rule (`wash.py`) then refuses to choose between two similar people, but one person in the
same uniform as someone who left can still be taken for them.
"""
from __future__ import annotations

import cv2
import numpy as np

H_BINS, S_BINS = 16, 8
MIN_SHOULDER_PX = 15
MIN_PIXELS = 80          # fewer usable shirt pixels than this: no signature
MAX_OVERLAP = 0.3        # box overlapping another person's by more than this: no signature
SHRINK = 0.8             # pull the shoulder-hip quad in by 20% so it stays on the shirt


def overlap(a, b) -> float:
    """How much of box `a` is covered by box `b` (0-1)."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return ix * iy / max(1.0, (a[2] - a[0]) * (a[3] - a[1]))


def shirt_signature(hsv, keypoints, box=None, others=(), min_conf: float = 0.5):
    """The shirt's colour histogram (float32, sums to 1), or None if this isn't a clean look.
    `hsv` is the frame in HSV; `keypoints` the person's 17 COCO keypoints (x, y, conf) in pixels."""
    if box is not None and any(overlap(box, o) > MAX_OVERLAP for o in others):
        return None
    if len(keypoints) < 13:
        return None
    ls, rs, lh, rh = keypoints[5], keypoints[6], keypoints[11], keypoints[12]
    if ls[2] < min_conf or rs[2] < min_conf:
        return None
    sw = abs(ls[0] - rs[0])
    if sw < MIN_SHOULDER_PX:
        return None
    l_s, r_s = np.array(ls[:2], np.float32), np.array(rs[:2], np.float32)
    if lh[2] >= min_conf and rh[2] >= min_conf:
        quad = np.array([l_s, r_s, rh[:2], lh[:2]], np.float32)
    else:   # hips hidden (close to the camera): the shirt below the shoulders, 1.2 shoulder widths down
        down = np.array([0, 1.2 * sw], np.float32)
        quad = np.array([l_s, r_s, r_s + down, l_s + down], np.float32)
    c = quad.mean(axis=0)
    quad = (c + (quad - c) * SHRINK).astype(np.int32)
    mask = np.zeros(hsv.shape[:2], np.uint8)
    cv2.fillConvexPoly(mask, quad, 255)
    mask &= cv2.inRange(hsv, (0, 0, 30), (180, 255, 245))      # drop near-black and blown-out pixels
    hist = cv2.calcHist([hsv], [0, 1], mask, [H_BINS, S_BINS], [0, 180, 0, 256])
    # Hue is a circle: red sits at both ends (0 and 180). Share each bin with its neighbours, round
    # the circle, so a red shirt that drifts across the seam (lighting) still lands in the same bins.
    hist = (0.5 * hist + 0.25 * np.roll(hist, 1, axis=0) + 0.25 * np.roll(hist, -1, axis=0)).flatten()
    total = float(hist.sum())
    return (hist / total).astype(np.float32) if total >= MIN_PIXELS else None


def distance(a, b) -> float:
    """0 = the same colours, 1 = nothing in common."""
    return float(cv2.compareHist(np.asarray(a, np.float32), np.asarray(b, np.float32), cv2.HISTCMP_BHATTACHARYYA))
