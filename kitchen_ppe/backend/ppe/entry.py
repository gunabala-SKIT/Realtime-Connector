"""Entry lines (plan docs/HANDWASH_TRACKING_PLAN.md §2.1b). Pure geometry - no camera or model.

An entry line is 2 points (0-1 fractions of the frame) across a doorway. The way in is to the
RIGHT of first -> second point as seen on screen (picture coordinates, y down): for a line drawn
left to right, the way in is down the picture.

`EntryWatcher.update()` is called on every tracker update with each person's feet point
(bottom-centre of their box). A person is on a side only once their feet are more than `margin`
past the line, so someone standing on it doesn't flicker in and out. Changing side from out to in,
with the step between the two points passing through the line itself (not round its end), is an
entry; in to out is an exit. A person first seen already on one side gives no event.
"""
from __future__ import annotations

MARGIN = 0.015    # fraction of the frame a foot must be past the line to count as on that side
KEEP_S = 30.0     # forget a person's side after this long unseen


def _cross(ax, ay, bx, by, px, py) -> float:
    return (bx - ax) * (py - ay) - (by - ay) * (px - ax)


def signed_distance(a, b, p) -> float:
    """How far `p` is from the line a-b, positive on the way-in side (right of a -> b on screen)."""
    length = ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5
    return _cross(a[0], a[1], b[0], b[1], p[0], p[1]) / length if length else 0.0


def passes_through(a, b, p0, p1) -> bool:
    """Does the step p0 -> p1 cross the segment a-b (not just the infinite line)?"""
    d1 = _cross(a[0], a[1], b[0], b[1], p0[0], p0[1])
    d2 = _cross(a[0], a[1], b[0], b[1], p1[0], p1[1])
    d3 = _cross(p0[0], p0[1], p1[0], p1[1], a[0], a[1])
    d4 = _cross(p0[0], p0[1], p1[0], p1[1], b[0], b[1])
    return d1 * d2 < 0 and d3 * d4 < 0


def feet(box, frame_w: float, frame_h: float) -> tuple[float, float]:
    """Bottom-centre of a pixel box, as 0-1 fractions of the frame."""
    x1, _, x2, y2 = box
    return ((x1 + x2) / 2 / frame_w, y2 / frame_h)


class EntryWatcher:
    def __init__(self, margin: float = MARGIN, keep_s: float = KEEP_S) -> None:
        self.margin, self.keep_s = float(margin), float(keep_s)
        self._side: dict[tuple, tuple[int, tuple, float]] = {}   # (track, line) -> (side, point, ts)

    def update(self, lines, points, ts: float) -> list[tuple[int, str, str]]:
        """`lines`: [(name, [a, b])]; `points`: [(track_id, (x, y))]. Returns [(track_id, "in" | "out",
        line name)] for every crossing since the last update."""
        events = []
        for name, (a, b) in lines:
            for tid, p in points:
                d = signed_distance(a, b, p)
                side = 1 if d > self.margin else -1 if d < -self.margin else 0
                key = (tid, name)
                prev = self._side.get(key)
                if side == 0:
                    if prev is not None:
                        self._side[key] = (prev[0], prev[1], ts)   # on the line: keep the last side
                    continue
                if prev is not None and prev[0] != side and passes_through(a, b, prev[1], p):
                    events.append((tid, "in" if side > 0 else "out", name))
                self._side[key] = (side, tuple(p), ts)
        for key in [k for k, v in self._side.items() if ts - v[2] > self.keep_s]:
            del self._side[key]
        return events
