"""Answers "which zones is this person in, and what PPE do they need right now?" for one box.

Two different membership tests, because the two requirements are about different body parts:

* hairnet zones - by the ground point (feet), the same rule as garment_cv: a person's box centre is
  at chest height and can sit outside a floor zone they're standing in.
* gloves zones - by the HANDS: a prep-table zone is drawn on the table top, and a person working at
  it has their feet in front of the table and their hands over it. When the pose model found the
  person's hands, their positions are used (`hand_points`); otherwise the hand band of the box
  (35-75% of its height, full width) stands in, which errs towards "at the table" for someone
  standing right beside one.

Every matching zone counts (not just the first), and the requirement is the union.

Wash-basin (`sink`) zones are not part of a placement: nobody "needs" anything there. `sinks()`
hands them to the hand-wash timer instead.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .geometry import band_points, ground_point, point_in_polygon
from .store import PPE_ITEMS, Zone, ZoneStore

HAND_BAND = (0.35, 0.75)  # fraction of person-box height where hands usually are, standing at a counter

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class Placement:
    zones: tuple[str, ...]      # names of every zone this person counts as inside, in zone-id order
    requires: tuple[str, ...]   # union of those zones' required PPE, in PPE_ITEMS order
    zone_for: dict[str, str] = field(default_factory=dict)  # item -> the (first) zone that requires it


def _feet_in(z: Zone, box: Box, frame_w: int, frame_h: int) -> bool:
    gx, gy = ground_point(box, frame_w, frame_h)
    return point_in_polygon(gx, gy, z.points)


def _hands_in(z: Zone, box: Box, frame_w: int, frame_h: int, hand_points) -> bool:
    if hand_points is not None:
        if frame_w <= 0 or frame_h <= 0:
            return False
        return any(point_in_polygon(x / frame_w, y / frame_h, z.points) for x, y in hand_points)
    return any(point_in_polygon(x, y, z.points) for x, y in band_points(box, frame_w, frame_h, *HAND_BAND))


class ZoneResolver:
    def __init__(self, store: ZoneStore) -> None:
        self.store = store

    def placement(self, camera_id: str, box: Box, frame_w: int, frame_h: int,
                  hand_points: list[tuple[float, float]] | None = None) -> Placement:
        """`hand_points`: the person's hand positions in pixels, from the pose model. None = unknown
        (use the hand band of the box); an empty list = no hand visible (no gloves zone entered)."""
        names: list[str] = []
        zone_for: dict[str, str] = {}
        for z in self.store.list_zones(camera_id):
            if z.kind != "ppe":
                continue
            hit = False
            if "hairnet" in z.requires or not z.requires:  # entered by the feet
                if _feet_in(z, box, frame_w, frame_h):
                    hit = True
                    if "hairnet" in z.requires:
                        zone_for.setdefault("hairnet", z.name)
            if "gloves" in z.requires and _hands_in(z, box, frame_w, frame_h, hand_points):
                hit = True
                zone_for.setdefault("gloves", z.name)
            if hit:
                names.append(z.name)
        return Placement(zones=tuple(names), requires=tuple(i for i in PPE_ITEMS if i in zone_for), zone_for=zone_for)

    def sinks(self, camera_id: str) -> list[list[list[float]]]:
        """The points (0-1 fractions) of every wash-basin zone on this camera."""
        return [z.points for z in self.store.list_zones(camera_id) if z.kind == "sink"]

    def entry_lines(self, camera_id: str) -> list[tuple[str, list[list[float]]]]:
        """(name, [first, second]) of every entry line on this camera; the way in is to the right
        of first -> second."""
        return [(z.name, z.points) for z in self.store.list_zones(camera_id) if z.kind == "entry"]

    def ways(self, camera_id: str, kind: str) -> list[list[list[float]]]:
        """The points (0-1 fractions) of every `way_out` or `way_in` zone on this camera (plan H2)."""
        return [z.points for z in self.store.list_zones(camera_id) if z.kind == kind]

    def zones_for_drawing(self, camera_id: str) -> list[tuple[str, list[list[float]], list[str]]]:
        """(name, points, label words): the required items, or ["wash basin"] for a sink zone
        (left out when its name already says basin or sink)."""
        def words(z: Zone) -> list[str]:
            if z.kind == "entry":
                return [] if any(k in z.name.lower() for k in ("entr", "door")) else ["entry line"]
            if z.kind in ("way_out", "way_in"):
                return [] if "way" in z.name.lower() else ["way out" if z.kind == "way_out" else "way in"]
            if z.kind != "sink":
                return list(z.requires)
            return [] if any(k in z.name.lower() for k in ("basin", "sink")) else ["wash basin"]
        return [(z.name, z.points, words(z)) for z in self.store.list_zones(camera_id)]
