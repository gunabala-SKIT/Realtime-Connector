"""Zone storage - a JSON file, the same write-through design as garment_cv's `ZoneStore`.

What's different for kitchens is what a zone *means*. A zone says which PPE is required inside it:

* `hairnet` - typically drawn over the whole kitchen floor. A person is in it when their feet
  (bottom-centre of their box) are inside.
* `gloves` - typically drawn over a prep table top, where ready-to-eat food is handled. A person
  is in it when their HANDS are over it, not their feet - see `geometry.band_points` and
  `resolver.py`. Gloves are not required at the stove or the dish pit, so they're a per-zone rule.

A zone has a `kind`. Every zone above is a `ppe` zone (the default, and what older zone files hold).
A `sink` zone is drawn over a wash basin: it requires nothing, and nobody counts as "in" it for the
PPE checks. The hand-wash timer (`ppe/wash.py`) runs while a person's hands are inside it.
An `entry` zone is a line, not an area: exactly 2 points across a doorway. The way in is to the
right of first point -> second point (in picture coordinates, y down), so turning it round is just
swapping the points. A person whose feet cross it inwards must wash their hands (`ppe/entry.py`).
A `way_out` zone is the floor where people leave this camera's view towards another camera, and a
`way_in` zone the floor where people come into view from another camera (plan H2, §2.2): someone
last seen in a way out is handed to the other cameras, and someone who first appears in a way in is
matched with them (`ppe/handoff.py`). Both are areas, by the feet, and require nothing.

A zone may require both, and zones may overlap: a person at a prep table is usually inside the
kitchen-wide hairnet zone too, and needs the union of both requirements.

Points are fractions of the frame (0-1), so a zone still lines up if the camera resolution changes.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path


class ZoneError(ValueError):
    """Bad input - the API turns these into 400s."""


# PPE items a zone can require, in display order. Masks/aprons/beard nets come later (plan §6).
PPE_ITEMS = ("hairnet", "gloves")
ZONE_KINDS = ("ppe", "sink", "entry", "way_out", "way_in")   # sink = a wash basin (hand-wash timer); entry =
# a line people come in over; way_out / way_in = where people leave to / arrive from another camera (H2)
WAY_KINDS = ("way_out", "way_in")


@dataclass
class Zone:
    id: int
    camera_id: str
    name: str
    points: list[list[float]]           # >= 3 points (an entry line: exactly 2), each [x, y] as a fraction (0-1) of the frame
    requires: list[str] = field(default_factory=list)  # subset of PPE_ITEMS, in PPE_ITEMS order
    kind: str = "ppe"                   # one of ZONE_KINDS
    created_at: float = field(default_factory=time.time)


def validate_requires(requires) -> list[str]:
    """['gloves', 'Hairnet'] or 'gloves,hairnet' -> ['hairnet', 'gloves'] (fixed order, so equal
    sets compare equal). An empty list is allowed: an area that's only tracked, nothing required."""
    if requires in (None, ""):
        return []
    parts = requires.split(",") if isinstance(requires, str) else list(requires)
    wanted = set()
    for p in parts:
        item = str(p).strip().lower()
        if not item:
            continue
        if item not in PPE_ITEMS:
            raise ZoneError(f"unknown PPE item '{item}' - must be one of {', '.join(PPE_ITEMS)}")
        wanted.add(item)
    return [i for i in PPE_ITEMS if i in wanted]


def validate_kind(kind, requires: list[str]) -> str:
    kind = str(kind or "ppe").strip().lower()
    if kind not in ZONE_KINDS:
        raise ZoneError(f"unknown zone kind '{kind}' - must be one of {', '.join(ZONE_KINDS)}")
    if kind == "sink" and requires:
        raise ZoneError("a wash basin zone can't require PPE - draw a separate zone for that")
    if kind == "entry" and requires:
        raise ZoneError("an entry line can't require PPE - draw a separate zone for that")
    if kind in WAY_KINDS and requires:
        raise ZoneError("a way out / way in zone can't require PPE - draw a separate zone for that")
    return kind


def check_shape(kind: str, points: list) -> None:
    """An entry line is exactly 2 points; every other zone is an area of at least 3."""
    if kind == "entry":
        if len(points) != 2:
            raise ZoneError("an entry line needs exactly 2 points")
        if points[0] == points[1]:
            raise ZoneError("an entry line needs 2 different points")
    elif len(points) < 3:
        raise ZoneError("a zone needs at least 3 points")


def validate_points(points) -> list[list[float]]:
    """Each point checked; how many are needed depends on the kind (`check_shape`)."""
    if not isinstance(points, list) or len(points) < 2:
        raise ZoneError("a zone needs at least 3 points")
    out = []
    for p in points:
        try:
            x, y = float(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError, KeyError):
            raise ZoneError("zone points must be [x, y] pairs") from None
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise ZoneError("zone points must be between 0 and 1 (fractions of the frame)")
        out.append([round(x, 4), round(y, 4)])
    return out


class ZoneStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._zones: list[Zone] = []
        self._next_id = 1
        self._load()

    # ------------------------------------------------------------------- I/O
    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self._zones = [Zone(**z) for z in raw.get("zones", [])]
        except (json.JSONDecodeError, OSError, TypeError):
            self._zones = []
            return  # a corrupt or unreadable file just means "start empty", not a crash
        self._next_id = raw.get("next_id", (max((z.id for z in self._zones), default=0) + 1))

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"zones": [asdict(z) for z in self._zones], "next_id": self._next_id}, indent=1),
                       encoding="utf-8")
        tmp.replace(self.path)  # atomic on both Windows and POSIX for same-directory renames

    # ---------------------------------------------------------------------- CRUD
    def list_zones(self, camera_id: str | None = None) -> list[Zone]:
        with self._lock:
            zones = list(self._zones)
        return [z for z in zones if camera_id is None or z.camera_id == camera_id]

    def get_zone(self, zone_id: int) -> Zone | None:
        with self._lock:
            return next((z for z in self._zones if z.id == zone_id), None)

    def add_zone(self, camera_id: str, name: str, points, requires=None, kind: str = "ppe") -> Zone:
        name = (name or "").strip()
        if not name:
            raise ZoneError("a zone needs a name")
        if not camera_id or not str(camera_id).strip():
            raise ZoneError("a zone needs a camera_id")
        pts = validate_points(points)
        req = validate_requires(requires)
        kind = validate_kind(kind, req)
        check_shape(kind, pts)
        with self._lock:
            if any(z.camera_id == camera_id and z.name.lower() == name.lower() for z in self._zones):
                raise ZoneError(f"a zone named '{name}' already exists on this camera")
            z = Zone(id=self._next_id, camera_id=camera_id, name=name, points=pts, requires=req, kind=kind)
            self._next_id += 1
            self._zones.append(z)
            self._save()
        return z

    def update_zone(self, zone_id: int, name: str | None = None, points=None, requires=None,
                    kind: str | None = None) -> Zone:
        """`None` means "leave as is"; pass `requires=[]` to require nothing."""
        with self._lock:
            z = next((z for z in self._zones if z.id == zone_id), None)
            if z is None:
                raise ZoneError("no such zone")
            if name is not None:
                name = name.strip()
                if not name:
                    raise ZoneError("a zone needs a name")
                if any(o.id != zone_id and o.camera_id == z.camera_id and o.name.lower() == name.lower()
                       for o in self._zones):
                    raise ZoneError(f"a zone named '{name}' already exists on this camera")
            pts = validate_points(points) if points is not None else None
            req = validate_requires(requires) if requires is not None else None
            new_kind = validate_kind(kind if kind is not None else z.kind, req if req is not None else z.requires)
            check_shape(new_kind, pts if pts is not None else z.points)
            # validate everything before changing anything, so a bad field never half-applies
            if name is not None:
                z.name = name
            if pts is not None:
                z.points = pts
            if req is not None:
                z.requires = req
            z.kind = new_kind
            self._save()
            return z

    def delete_zone(self, zone_id: int) -> None:
        with self._lock:
            before = len(self._zones)
            self._zones = [z for z in self._zones if z.id != zone_id]
            if len(self._zones) == before:
                raise ZoneError("no such zone")
            self._save()
