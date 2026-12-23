"""Pure geometry for zones (copied from garment_cv, plus `band_points`). No camera, model or storage code here, so
it's trivial to test on its own and to reuse from anything that needs "is this point inside that
polygon" - the resolver, tests, and the PPE compliance checks alike.
"""
from __future__ import annotations

Point = tuple[float, float]


def point_in_polygon(x: float, y: float, polygon: list[Point]) -> bool:
    """Standard ray-casting test. `polygon` is a list of (x, y) points in the same units as
    `x`/`y` - callers decide whether that's pixels or the 0-1 fractions `ZoneStore` persists."""
    inside = False
    n = len(polygon)
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if (yi > y) != (yj > y):
            x_at_y = (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi
            if x < x_at_y:
                inside = not inside
        j = i
    return inside


WAY_NEAR = 0.05    # feet this close to a way zone (fraction of the frame) count as at it
THIN = 0.02        # a zone whose area / perimeter is under this (about 4 % wide) was drawn as a line


def _outline(polygon: list[Point]) -> list[tuple[Point, Point]]:
    pts = [(float(x), float(y)) for x, y in polygon]
    if len(pts) < 2:
        return []
    return list(zip(pts, pts[1:] + pts[:1])) if len(pts) > 2 else [(pts[0], pts[1])]


def _point_segment(px: float, py: float, a: Point, b: Point) -> float:
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    t = ((px - ax) * dx + (py - ay) * dy) / ((dx * dx + dy * dy) or 1e-12)
    t = max(0.0, min(1.0, t))
    return ((px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2) ** 0.5


def _segment_hits_box(a: Point, b: Point, box: tuple[float, float, float, float]) -> bool:
    """Liang-Barsky: does the segment a-b pass through the box (x1, y1, x2, y2)?"""
    (ax, ay), (bx, by) = a, b
    x1, y1, x2, y2 = box
    t0, t1 = 0.0, 1.0
    for p, q in ((ax - bx, ax - x1), (bx - ax, x2 - ax), (ay - by, ay - y1), (by - ay, y2 - ay)):
        if p == 0:
            if q < 0:
                return False
            continue
        t = q / p
        if p < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 > t1:
            return False
    return True


def is_thin(polygon: list[Point]) -> bool:
    """Drawn as a line (two points, or a sliver of a few clicks along one edge) rather than an area."""
    sides = _outline(polygon)
    if len(polygon) < 3:
        return True
    area = abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in sides)) / 2
    perimeter = sum(((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5 for (x1, y1), (x2, y2) in sides)
    return area < THIN * perimeter


def at_way(polygon: list[Point], feet: Point, box: tuple[float, float, float, float] | None = None,
           near: float = WAY_NEAR) -> bool:
    """Is a person at a way in / way out zone (all 0-1 fractions)? Their feet inside it or within
    `near` of it - feet cut off by the frame edge sit just outside a zone drawn along that edge - or,
    for a zone drawn as a line, their box crossing the line (people walk through a line; their feet
    rarely land on it)."""
    fx, fy = feet
    if len(polygon) >= 3 and point_in_polygon(fx, fy, polygon):
        return True
    sides = _outline(polygon)
    if any(_point_segment(fx, fy, a, b) <= near for a, b in sides):
        return True
    return box is not None and is_thin(polygon) and any(_segment_hits_box(a, b, box) for a, b in sides)


def ground_point(box: tuple[float, float, float, float], frame_w: int, frame_h: int) -> Point:
    """Where an object "stands", as a fraction (0-1) of the frame: the bottom-centre of its box.

    Not the box centre - a person's box centre is around their chest, which can sit outside a
    zone drawn around the floor/table area they're actually standing at, while their feet (the
    bottom-centre) are correctly inside it. Applied the same way to every detected class here,
    including static objects like a table, for one consistent rule."""
    x1, y1, x2, y2 = box
    if frame_w <= 0 or frame_h <= 0:
        return 0.0, 0.0
    gx = ((x1 + x2) / 2.0) / frame_w
    gy = y2 / frame_h
    return max(0.0, min(1.0, gx)), max(0.0, min(1.0, gy))


def band_points(box: tuple[float, float, float, float], frame_w: int, frame_h: int,
                top: float, bottom: float, cols: int = 5, rows: int = 3) -> list[Point]:
    """A grid of sample points (fractions of the frame) across a horizontal band of a box - e.g. the
    band where a person's hands are (`top=0.35, bottom=0.75` of their height).

    Used to decide whether a person is working AT a prep table: a table zone is drawn on the table
    top, so the person's feet are outside it while their hands are over it. The ground point can't
    answer that; "does any part of the hand band overlap the table" can. This is the stand-in until
    the pose model gives real wrist positions (plan phase P2)."""
    x1, y1, x2, y2 = box
    if frame_w <= 0 or frame_h <= 0:
        return []
    h = y2 - y1
    by1, by2 = y1 + top * h, y1 + bottom * h
    out: list[Point] = []
    for r in range(rows):
        y = by1 + (by2 - by1) * (r / (rows - 1) if rows > 1 else 0.5)
        for c in range(cols):
            x = x1 + (x2 - x1) * (c / (cols - 1) if cols > 1 else 0.5)
            out.append((max(0.0, min(1.0, x / frame_w)), max(0.0, min(1.0, y / frame_h))))
    return out
