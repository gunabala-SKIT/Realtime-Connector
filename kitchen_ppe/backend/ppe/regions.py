"""Where a person's head and hands are, from pose keypoints. Pure geometry - no model.

The pose model (COCO-17 keypoints, e.g. yolo11n-pose) gives each person's nose, eyes, ears,
shoulders, elbows and wrists. From those:

* head box - centred on the visible face keypoints, sized from the shoulder width (or the eye/ear
  spread when shoulders aren't visible). Hairnet evidence is judged inside it. For someone with
  their back to the camera (no face keypoints - common at a counter), the head is estimated above
  the shoulders instead, and marked as not seen (`head_seen=False`): a hairnet or bare head
  detected there still counts, but "no hairnet seen" doesn't, since we only inferred the head.
* hands - one per visible wrist, pushed a little past the wrist along the forearm (the hand is
  beyond the wrist joint), with a box sized from the forearm length. Glove evidence is judged per
  hand, and the gloves-zone test uses these points instead of guessing from the body box.

Anything not confidently visible is left out (None / missing hand) rather than guessed: an
invisible head or hand is "can't tell", never "not wearing it".
"""
from __future__ import annotations

from dataclasses import dataclass

Box = tuple[float, float, float, float]
Point = tuple[float, float]

# COCO-17 keypoint indices
NOSE, L_EYE, R_EYE, L_EAR, R_EAR = 0, 1, 2, 3, 4
L_SHOULDER, R_SHOULDER, L_ELBOW, R_ELBOW, L_WRIST, R_WRIST = 5, 6, 7, 8, 9, 10
FACE = (NOSE, L_EYE, R_EYE, L_EAR, R_EAR)

HAND_REACH = 0.35   # hand centre = wrist + this * (wrist - elbow)
HAND_SIZE = 0.6     # hand box side = this * forearm length
HEAD_SIZE = 0.9     # head box side = this * shoulder width
MIN_HAND_PX = 16
MIN_HEAD_PX = 16


@dataclass(frozen=True)
class Pose:
    box: Box
    keypoints: list[tuple[float, float, float]]   # 17 x (x, y, confidence) in pixels


@dataclass(frozen=True)
class Hand:
    side: str      # "left" | "right" (the person's own left/right)
    point: Point   # estimated hand centre, pixels
    box: Box


@dataclass(frozen=True)
class BodyParts:
    head: Box | None
    hands: tuple[Hand, ...]
    head_seen: bool = True   # False: head position inferred from the shoulders, the face wasn't visible


def _kp(pose: Pose, i: int, min_conf: float) -> Point | None:
    if i >= len(pose.keypoints):
        return None
    x, y, c = pose.keypoints[i]
    return (x, y) if c >= min_conf else None


def _dist(a: Point, b: Point) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def _square(cx: float, cy: float, side: float) -> Box:
    h = side / 2.0
    return (cx - h, cy - h, cx + h, cy + h)


def head_from_shoulders(pose: Pose, min_conf: float = 0.5) -> Box | None:
    """Back-of-head estimate: centred above the shoulder midpoint, one shoulder-width up."""
    ls, rs = _kp(pose, L_SHOULDER, min_conf), _kp(pose, R_SHOULDER, min_conf)
    if not (ls and rs) or _dist(ls, rs) <= 1:
        return None
    width = _dist(ls, rs)
    side = max(HEAD_SIZE * width, MIN_HEAD_PX)
    mx, my = (ls[0] + rs[0]) / 2, (ls[1] + rs[1]) / 2
    return _square(mx, my - 0.75 * width, side)


def head_box(pose: Pose, min_conf: float = 0.5) -> Box | None:
    face = [p for p in (_kp(pose, i, min_conf) for i in FACE) if p is not None]
    if not face:
        return None
    ls, rs = _kp(pose, L_SHOULDER, min_conf), _kp(pose, R_SHOULDER, min_conf)
    if ls and rs and _dist(ls, rs) > 1:
        side = HEAD_SIZE * _dist(ls, rs)
    elif len(face) >= 2:
        xs, ys = [p[0] for p in face], [p[1] for p in face]
        side = 2.2 * max(max(xs) - min(xs), max(ys) - min(ys), 1.0)
    else:
        side = 0.2 * (pose.box[3] - pose.box[1])  # one face point: a fifth of body height
    side = max(side, MIN_HEAD_PX)
    cx = sum(p[0] for p in face) / len(face)
    cy = sum(p[1] for p in face) / len(face)
    # face keypoints sit at eye level; hair (and the hairnet) is above them
    return _square(cx, cy - 0.15 * side, side)


def hands(pose: Pose, min_conf: float = 0.5) -> tuple[Hand, ...]:
    out = []
    for side, wi, ei in (("left", L_WRIST, L_ELBOW), ("right", R_WRIST, R_ELBOW)):
        w = _kp(pose, wi, min_conf)
        if w is None:
            continue
        e = _kp(pose, ei, min_conf)
        if e is not None and _dist(w, e) > 1:
            forearm = _dist(w, e)
            cx, cy = w[0] + HAND_REACH * (w[0] - e[0]), w[1] + HAND_REACH * (w[1] - e[1])
        else:  # no elbow: centre on the wrist, size from the body height
            forearm = 0.15 * (pose.box[3] - pose.box[1])
            cx, cy = w
        out.append(Hand(side=side, point=(cx, cy), box=_square(cx, cy, max(HAND_SIZE * forearm, MIN_HAND_PX))))
    return tuple(out)


def body_parts(pose: Pose, min_conf: float = 0.5) -> BodyParts:
    head = head_box(pose, min_conf)
    if head is not None:
        return BodyParts(head=head, hands=hands(pose, min_conf), head_seen=True)
    return BodyParts(head=head_from_shoulders(pose, min_conf), hands=hands(pose, min_conf), head_seen=False)


def iou(a: Box, b: Box) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def match_poses(people: list[Box], poses: list[Pose], min_iou: float = 0.3) -> list[Pose | None]:
    """Pair each tracked person box with the pose detection that best overlaps it (greedy by IoU,
    each pose used once). The tracker and the pose model run separately, so their boxes for the
    same person are close but not identical."""
    pairs = sorted(((iou(pb, po.box), i, j) for i, pb in enumerate(people) for j, po in enumerate(poses)), reverse=True)
    out: list[Pose | None] = [None] * len(people)
    used: set[int] = set()
    for score, i, j in pairs:
        if score < min_iou:
            break
        if out[i] is None and j not in used:
            out[i] = poses[j]
            used.add(j)
    return out
