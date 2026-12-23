"""PPE violations: who (track), where (camera, zone), what was missing, and the review state.
The "missing item" is a PPE item, or `hand_wash`: came in over an entry line and didn't wash in time.

Review states: `open` (new) -> `ack` (someone is dealing with it) -> `closed`. `false_alarm` is
its own state on purpose: it is the training signal of plan §5 step 3 - every snapshot a reviewer
marks as a false alarm is a hard negative for the next model, so it must not be lost inside
`closed`.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from ..database.db import Database
from ..zones.store import PPE_ITEMS

STATUSES = ("open", "ack", "closed", "false_alarm")
ITEMS = PPE_ITEMS + ("hand_wash",)   # what a violation can be for


class ViolationError(ValueError):
    """Bad input - the API turns these into 400s."""


@dataclass(frozen=True)
class Violation:
    id: int
    camera_id: str
    track_id: int | None
    zone: str | None
    items: tuple[str, ...]
    status: str
    snapshot: str | None
    created_at: float
    updated_at: float

    def to_dict(self) -> dict:
        return {"id": self.id, "camera_id": self.camera_id, "track_id": self.track_id, "zone": self.zone,
                "items": list(self.items), "status": self.status, "has_snapshot": bool(self.snapshot),
                "created_at": self.created_at, "updated_at": self.updated_at}


def _row(r) -> Violation:
    return Violation(id=r["id"], camera_id=r["camera_id"], track_id=r["track_id"], zone=r["zone"],
                     items=tuple(i for i in r["items"].split(",") if i), status=r["status"],
                     snapshot=r["snapshot"], created_at=r["created_at"], updated_at=r["updated_at"])


def start_of_today(now: float | None = None) -> float:
    t = time.localtime(now if now is not None else time.time())
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


class ViolationStore:
    def __init__(self, db: Database, snapshot_dir: str | Path) -> None:
        self.db = db
        self.snapshot_dir = Path(snapshot_dir)

    def record(self, *, camera_id: str, track_id: int | None, zone: str | None, items,
               snapshot_jpeg: bytes | None = None, now: float | None = None) -> Violation:
        missing = [i for i in ITEMS if i in set(items)]
        if not missing:
            raise ViolationError(f"a violation needs at least one missing item from {', '.join(ITEMS)}")
        ts = now if now is not None else time.time()
        snap = None
        if snapshot_jpeg:
            self.snapshot_dir.mkdir(parents=True, exist_ok=True)
            snap = f"{int(ts * 1000)}_{camera_id}_{track_id if track_id is not None else 'x'}.jpg"
            (self.snapshot_dir / snap).write_bytes(snapshot_jpeg)
        cur = self.db.execute(
            "INSERT INTO violations (camera_id, track_id, zone, items, status, snapshot, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'open', ?, ?, ?)",
            (camera_id, track_id, zone, ",".join(missing), snap, ts, ts))
        return Violation(id=int(cur.lastrowid), camera_id=camera_id, track_id=track_id, zone=zone,
                         items=tuple(missing), status="open", snapshot=snap, created_at=ts, updated_at=ts)

    def get(self, violation_id: int) -> Violation | None:
        rows = self.db.query("SELECT * FROM violations WHERE id = ?", (violation_id,))
        return _row(rows[0]) if rows else None

    def list(self, *, status: str | None = None, since_ts: float | None = None, item: str | None = None,
             limit: int = 100) -> list[Violation]:
        where, params = [], []
        if status is not None:
            if status not in STATUSES:
                raise ViolationError(f"status must be one of {', '.join(STATUSES)}")
            where.append("status = ?"); params.append(status)
        if since_ts is not None:
            where.append("created_at >= ?"); params.append(since_ts)
        if item is not None:
            if item not in ITEMS:
                raise ViolationError(f"item must be one of {', '.join(ITEMS)}")
            where.append("(',' || items || ',') LIKE ?"); params.append(f"%,{item},%")
        sql = "SELECT * FROM violations" + (" WHERE " + " AND ".join(where) if where else "")
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 1000)))
        return [_row(r) for r in self.db.query(sql, tuple(params))]

    def set_status(self, violation_id: int, status: str, now: float | None = None) -> Violation:
        if status not in STATUSES:
            raise ViolationError(f"status must be one of {', '.join(STATUSES)}")
        cur = self.db.execute("UPDATE violations SET status = ?, updated_at = ? WHERE id = ?",
                              (status, now if now is not None else time.time(), violation_id))
        if cur.rowcount == 0:
            raise ViolationError("no such violation")
        return self.get(violation_id)

    def snapshot_path(self, violation_id: int) -> Path | None:
        v = self.get(violation_id)
        if v is None or not v.snapshot:
            return None
        p = self.snapshot_dir / v.snapshot
        return p if p.is_file() else None

    def summary(self, since_ts: float | None = None) -> dict:
        """Counts for the dashboard header: total, per status, and per missing item."""
        rows = self.db.query("SELECT items, status FROM violations" + (" WHERE created_at >= ?" if since_ts is not None else ""),
                             (since_ts,) if since_ts is not None else ())
        by_status = {s: 0 for s in STATUSES}
        by_item = {i: 0 for i in ITEMS}
        for r in rows:
            by_status[r["status"]] = by_status.get(r["status"], 0) + 1
            for i in r["items"].split(","):
                if i in by_item:
                    by_item[i] += 1
        return {"total": len(rows), "by_status": by_status, "by_item": by_item}
