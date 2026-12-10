"""Builds COCO-17 poses by hand for tests: a standing person facing the camera."""
from kitchen_ppe.backend.ppe.regions import Pose


def make_pose(box, face=True, shoulders=True, left_hand=None, right_hand=None, conf=0.9) -> Pose:
    """`box` x1,y1,x2,y2. Face keypoints sit at ~10% of the height, shoulders at ~20%.
    `left_hand`/`right_hand`: (elbow_xy, wrist_xy) or None for a hidden hand."""
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    cx = (x1 + x2) / 2
    kps = [(0.0, 0.0, 0.0)] * 17
    if face:
        fy = y1 + 0.1 * h
        kps[0] = (cx, fy + 0.01 * h, conf)                  # nose
        kps[1], kps[2] = (cx + 0.05 * w, fy, conf), (cx - 0.05 * w, fy, conf)  # eyes
        kps[3], kps[4] = (cx + 0.1 * w, fy, conf), (cx - 0.1 * w, fy, conf)    # ears
    if shoulders:
        sy = y1 + 0.2 * h
        kps[5], kps[6] = (cx + 0.25 * w, sy, conf), (cx - 0.25 * w, sy, conf)
    for (ei, wi), hand in (((7, 9), left_hand), ((8, 10), right_hand)):
        if hand is not None:
            (ex, ey), (wx, wy) = hand
            kps[ei], kps[wi] = (ex, ey, conf), (wx, wy, conf)
    return Pose(box=tuple(float(v) for v in box), keypoints=kps)
