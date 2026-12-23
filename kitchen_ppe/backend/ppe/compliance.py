"""Per-person hairnet/glove decisions and the multi-check confirmation that turns them into
violations. Pure logic - no model, camera or database - so it is tested on hand-built boxes and
will score labelled images with exactly the same code (plan §5).

Ported from phase14_ppe/compliance.py, which already solved the false-alarm problems of this kind
of system. What changed for kitchens: evidence is judged at the head and at each HAND found by the
pose model (regions.py), not in fixed bands of the body box. When the pose model missed a person,
fixed bands are the fallback, but then only explicit evidence counts.

Statuses per item:
  worn     - the item was seen where it belongs
  missing  - explicit evidence it isn't worn (a bare head / bare hand detection)
  not_seen - the head was clearly visible and no hairnet was seen (fails only if absence counts)
  unknown  - can't tell: too small, cut off, hidden, or no hand visible. Never a violation.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .regions import BodyParts, Box

WORN, MISSING, NOT_SEEN, UNKNOWN = "worn", "missing", "not_seen", "unknown"

# Detector class name (normalised: lowercase, spaces/hyphens -> "_") -> (item, is_negative).
# Covers the label spellings of every dataset in plan §2, so a model trained on any mix of them
# works without renaming: Kitchen Hygiene Gear (glove, no_glove, hairnet, no_hairnet), the
# restaurant set (glove, no_glove, ...), and the cheese-plant set (cofia = hairnet, guante = glove).
CLASS_MAP: dict[str, tuple[str, bool]] = {
    "hairnet": ("hairnet", False), "hair_net": ("hairnet", False), "cofia": ("hairnet", False),
    "no_hairnet": ("hairnet", True), "no_hair_net": ("hairnet", True), "nohairnet": ("hairnet", True),
    "glove": ("gloves", False), "gloves": ("gloves", False), "guante": ("gloves", False),
    "no_glove": ("gloves", True), "no_gloves": ("gloves", True), "noglove": ("gloves", True),
    "bare_hand": ("gloves", True),
}


def normalise(name: str) -> str:
    return name.strip().lower().replace("-", "_").replace(" ", "_")


def item_of(cls: str) -> tuple[str, bool] | None:
    return CLASS_MAP.get(normalise(cls))


@dataclass(frozen=True)
class Detection:
    cls: str
    conf: float
    box: Box


@dataclass
class Assessment:
    status: dict[str, str]                                    # item -> worn | missing | not_seen | unknown
    hands: list[tuple[str, str]] = field(default_factory=list)  # (side, worn|missing|unknown) per visible hand
    evidence: list[Detection] = field(default_factory=list)   # detections that decided it, for the snapshot


# Fallback regions (fractions of the person box: x1, y1, x2, y2) when the pose model found no
# keypoints for this person. Hands reach out sideways and down.
FALLBACK_HEAD = (0.1, -0.1, 0.9, 0.25)
FALLBACK_HANDS = (-0.25, 0.25, 1.25, 0.85)

HEAD_MARGIN = 0.3   # a hairnet box centre may sit this far (fraction of head size) outside the head box
HAND_MARGIN = 0.5   # same for a glove around the estimated hand
OCCLUDED_FRACTION = 0.4


def _centre(box: Box) -> tuple[float, float]:
    return (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0


def _grow(box: Box, frac: float) -> Box:
    w, h = box[2] - box[0], box[3] - box[1]
    return (box[0] - frac * w, box[1] - frac * h, box[2] + frac * w, box[3] + frac * h)


def _region(person: Box, rel: tuple[float, float, float, float]) -> Box:
    x1, y1, x2, y2 = person
    w, h = max(x2 - x1, 1.0), max(y2 - y1, 1.0)
    return (x1 + rel[0] * w, y1 + rel[1] * h, x1 + rel[2] * w, y1 + rel[3] * h)


def _inside(det: Detection, box: Box) -> bool:
    cx, cy = _centre(det.box)
    return box[0] <= cx <= box[2] and box[1] <= cy <= box[3]


def covered_fraction(person: Box, others: list[Box]) -> float:
    """Largest share of `person`'s box covered by any one other person's box."""
    area = max((person[2] - person[0]) * (person[3] - person[1]), 1.0)
    best = 0.0
    for o in others:
        ix = max(0.0, min(person[2], o[2]) - max(person[0], o[0]))
        iy = max(0.0, min(person[3], o[3]) - max(person[1], o[1]))
        best = max(best, ix * iy / area)
    return best


def _evidence(dets: list[Detection], item: str, box: Box) -> tuple[Detection | None, Detection | None]:
    """Best positive and best negative detection for `item` whose centre lies in `box`."""
    pos = neg = None
    for d in dets:
        m = item_of(d.cls)
        if m is None or m[0] != item or not _inside(d, box):
            continue
        if m[1]:
            neg = d if neg is None or d.conf > neg.conf else neg
        else:
            pos = d if pos is None or d.conf > pos.conf else pos
    return pos, neg


def _decide(pos: Detection | None, neg: Detection | None) -> str | None:
    if pos is not None and (neg is None or pos.conf >= neg.conf):
        return WORN
    if neg is not None:
        return MISSING
    return None


def assess_person(person: Box, parts: BodyParts | None, detections: list[Detection], required,
                  min_person_px: int = 80, others: list[Box] = ()) -> Assessment:
    """Status of each required item for one person. `parts` is the pose model's head/hands for this
    person, or None if it found none (fixed fallback regions; only explicit evidence counts then).
    `others` = the other people's boxes, for occlusion."""
    out = Assessment(status={})
    too_small = (person[3] - person[1]) < min_person_px
    occluded = covered_fraction(person, list(others)) > OCCLUDED_FRACTION
    for item in required:
        if too_small:
            out.status[item] = UNKNOWN
            continue
        if item == "hairnet":
            out.status[item] = _hairnet(person, parts, detections, occluded, out)
        elif item == "gloves":
            out.status[item] = _gloves(person, parts, detections, out)
        else:
            out.status[item] = UNKNOWN
    return out


def _hairnet(person: Box, parts: BodyParts | None, dets: list[Detection], occluded: bool, out: Assessment) -> str:
    if parts is not None and parts.head is not None:
        head, from_pose = parts.head, parts.head_seen   # inferred from shoulders: explicit evidence only
    else:
        head, from_pose = _region(person, FALLBACK_HEAD), False
    pos, neg = _evidence(dets, "hairnet", _grow(head, HEAD_MARGIN))
    decided = _decide(pos, neg)
    if decided is not None:
        out.evidence.append(pos if decided == WORN else neg)
        return decided
    head_cut = head[1] <= 2  # touches the top edge of the frame
    # absence is only meaningful for a head we actually located, fully in frame and not hidden
    return NOT_SEEN if from_pose and not head_cut and not occluded else UNKNOWN


def _gloves(person: Box, parts: BodyParts | None, dets: list[Detection], out: Assessment) -> str:
    if parts is not None and parts.hands:
        for h in parts.hands:
            pos, neg = _evidence(dets, "gloves", _grow(h.box, HAND_MARGIN))
            decided = _decide(pos, neg) or UNKNOWN
            out.hands.append((h.side, decided))
            if decided != UNKNOWN:
                out.evidence.append(pos if decided == WORN else neg)
        states = [s for _, s in out.hands]
    else:
        pos, neg = _evidence(dets, "gloves", _region(person, FALLBACK_HANDS))
        decided = _decide(pos, neg)
        if decided is not None:
            out.evidence.append(pos if decided == WORN else neg)
        states = [decided] if decided else []
    if MISSING in states:      # one bare hand handling food is a violation
        return MISSING
    if WORN in states:
        return WORN
    return UNKNOWN             # hands hidden or nothing detected: never a violation on its own


def failing_items(status: dict[str, str], absence_is_evidence: set[str] = frozenset({"hairnet"})) -> tuple[list[str], list[str]]:
    """-> (items failing this check, items passing this check). Items with no evidence either way
    are in neither list, so they neither advance nor reset the confirmation count."""
    fail, ok = [], []
    for item, s in status.items():
        if s == MISSING or (s == NOT_SEEN and item in absence_is_evidence):
            fail.append(item)
        elif s == WORN:
            ok.append(item)
    return fail, ok


@dataclass
class _TrackState:
    streak: dict[str, int] = field(default_factory=dict)
    ok_streak: dict[str, int] = field(default_factory=dict)
    last_logged: dict[str, float] = field(default_factory=dict)
    last_seen: float = 0.0


class ViolationTracker:
    """A violation is confirmed only after an item fails `confirm_checks` consecutive checks for the
    same tracked person - one frame where a hand is blurred must not raise an alarm. The same
    person/item isn't logged again within `cooldown_s` - unless they wore it for `confirm_checks`
    checks in between (put the hairnet back on, took it off again = a new incident; also covers a
    track id being reused by someone else). Unchanged from phase14_ppe."""

    def __init__(self, confirm_checks: int = 3, cooldown_s: float = 300.0, stale_s: float = 30.0,
                 absence_is_evidence: set[str] = frozenset({"hairnet"})) -> None:
        self.confirm_checks = confirm_checks
        self.cooldown_s = cooldown_s
        self.stale_s = stale_s
        self.absence_is_evidence = set(absence_is_evidence)
        self._tracks: dict[int, _TrackState] = {}

    def update(self, track_id: int, status: dict[str, str], now: float) -> list[str]:
        """Record one check for one person; returns the items that just became a confirmed violation."""
        st = self._tracks.setdefault(track_id, _TrackState())
        st.last_seen = now
        fail, ok = failing_items(status, self.absence_is_evidence)
        for item in ok:
            st.streak[item] = 0
            st.ok_streak[item] = st.ok_streak.get(item, 0) + 1
            if st.ok_streak[item] >= self.confirm_checks:
                st.last_logged.pop(item, None)
        confirmed = []
        for item in fail:
            st.ok_streak[item] = 0
            st.streak[item] = st.streak.get(item, 0) + 1
            recently = now - st.last_logged.get(item, float("-inf")) < self.cooldown_s
            if st.streak[item] >= self.confirm_checks and not recently:
                confirmed.append(item)
        for item in confirmed:
            st.last_logged[item] = now
        return confirmed

    def absorb(self, old_key: int, new_key: int) -> None:
        """`old_key` turned out to be the person counted under `new_key` (renumbered, or back):
        add its failed checks to theirs, so the count goes on across numbers and visits."""
        if old_key == new_key or old_key not in self._tracks:
            return
        o = self._tracks.pop(old_key)
        st = self._tracks.setdefault(new_key, _TrackState())
        st.last_seen = max(st.last_seen, o.last_seen)
        for item, n in o.streak.items():
            st.streak[item] = st.streak.get(item, 0) + n
        for item, t in o.last_logged.items():
            st.last_logged[item] = max(st.last_logged.get(item, float("-inf")), t)

    def reset_streak(self, track_id: int, item: str) -> None:
        """Start this item's failing count again (e.g. gloves while the person washes their hands)."""
        st = self._tracks.get(track_id)
        if st is not None:
            st.streak[item] = 0

    def streak(self, track_id: int, item: str) -> int:
        st = self._tracks.get(track_id)
        return st.streak.get(item, 0) if st else 0

    def prune(self, now: float) -> None:
        for tid in [t for t, st in self._tracks.items() if now - st.last_seen > self.stale_s]:
            del self._tracks[tid]
