"""Manual health-check records: what staff fill in by hand, as opposed to what the cameras see.

One table for every module, because they share one shape: a name, a status, the form's answers
(`values`, label -> text, owned by the UI) and, for a failed check, the follow-up (action, owner,
rechecks). Records are never deleted: they are the kitchen's food-safety history.

A record can carry one file. Uploading again points the record at the new file; the earlier file
stays in the folder.
"""
from __future__ import annotations

import json
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from ..database.db import Database
from .menus import MenuStore, RecordError

# The built-in forms. The UI now shows only hygiene, receiving and docs; the others stay valid for records
# made before. Menus the kitchen makes itself are in menus.py.
MODULES = ("hygiene", "receiving", "prep", "cooking", "cooling", "cleaning", "pest", "waste", "equipment", "docs")
STATUSES = ("pending", "compliant", "attention", "verified")
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_JSON_CHARS = 100_000


@dataclass(frozen=True)
class Record:
    id: int
    module: str
    name: str
    status: str
    values: dict
    follow_up: dict | None
    file_name: str | None      # as the user named it
    file_stored: str | None    # as it is on disk
    created_at: float
    updated_at: float

    def to_dict(self) -> dict:
        return {"id": self.id, "module": self.module, "name": self.name, "status": self.status, "values": self.values,
                "follow_up": self.follow_up, "file_name": self.file_name,
                "created_at": self.created_at, "updated_at": self.updated_at}


def _row(r) -> Record:
    return Record(id=r["id"], module=r["module"], name=r["name"], status=r["status"], values=json.loads(r["answers"]),
                  follow_up=json.loads(r["follow_up"]) if r["follow_up"] else None, file_name=r["file_name"],
                  file_stored=r["file_stored"], created_at=r["created_at"], updated_at=r["updated_at"])


def _dump(value, what: str) -> str:
    text = json.dumps(value, ensure_ascii=False)
    if len(text) > MAX_JSON_CHARS:
        raise RecordError(f"the {what} is too long")
    return text


def _check(name: str, status: str) -> str:
    name = name.strip()
    if not name:
        raise RecordError("a record needs a name")
    if status not in STATUSES:
        raise RecordError(f"status must be one of {', '.join(STATUSES)}")
    return name


class RecordStore:
    def __init__(self, db: Database, file_dir: str | Path) -> None:
        self.db = db
        self.file_dir = Path(file_dir)
        self.menus = MenuStore(db)

    def get(self, record_id: int) -> Record:
        rows = self.db.query("SELECT * FROM health_records WHERE id = ?", (record_id,))
        if not rows:
            raise RecordError("no such record", 404)
        return _row(rows[0])

    def list(self, limit: int = 1000) -> list[Record]:
        """Records that still need someone first, then the rest, each newest first."""
        return [_row(r) for r in self.db.query(
            "SELECT * FROM health_records ORDER BY status IN ('pending', 'attention') DESC, created_at DESC, id DESC LIMIT ?",
            (max(1, min(int(limit), 5000)),))]

    def summary(self) -> dict:
        """How many records each module has in each status (all of them, not only the listed ones)."""
        out = {m: {s: 0 for s in STATUSES} for m in MODULES}
        for r in self.db.query("SELECT module, status, COUNT(*) AS n FROM health_records GROUP BY module, status"):
            out.setdefault(r["module"], {s: 0 for s in STATUSES})[r["status"]] = r["n"]
        return out

    def add(self, module: str, name: str, status: str, values: dict, follow_up: dict | None = None,
            now: float | None = None) -> Record:
        if module not in MODULES and not self.menus.takes_records(module):
            raise RecordError("there is no such menu, or it has been removed")
        name, ts = _check(name, status), time.time() if now is None else now
        cur = self.db.execute(
            "INSERT INTO health_records (module, name, status, answers, follow_up, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (module, name, status, _dump(values, "form"), _dump(follow_up, "follow-up") if follow_up else None, ts, ts))
        return self.get(int(cur.lastrowid))

    def update(self, record_id: int, *, name: str, status: str, values: dict, follow_up: dict | None,
               seen: float, now: float | None = None) -> Record:
        """`seen` is the `updated_at` the caller last read: if someone else has saved since, nothing is
        written, so one person's changes never silently replace another's."""
        name = _check(name, status)
        ts = max(time.time() if now is None else now, seen + 1e-3)   # always a new value, even within one clock tick
        cur = self.db.execute(
            "UPDATE health_records SET name = ?, status = ?, answers = ?, follow_up = ?, updated_at = ? "
            "WHERE id = ? AND updated_at = ?",
            (name, status, _dump(values, "form"), _dump(follow_up, "follow-up") if follow_up else None, ts, record_id, seen))
        if cur.rowcount == 0:
            self.get(record_id)   # 404 if it isn't there at all
            raise RecordError("someone else changed this record - close it and open it again", 409)
        return self.get(record_id)

    def attach(self, record_id: int, file_name: str, data: bytes) -> Record:
        r = self.get(record_id)
        shown = Path(file_name.replace("\\", "/")).name.strip()[:200]
        if not shown:
            raise RecordError("the file needs a name")
        if not data:
            raise RecordError("the file is empty")
        if len(data) > MAX_FILE_BYTES:
            raise RecordError(f"the file is over {MAX_FILE_BYTES // 1024 // 1024} MB", 413)
        self.file_dir.mkdir(parents=True, exist_ok=True)
        stored = f"{record_id}_{secrets.token_hex(8)}"   # nothing from the user's file name reaches the disk
        (self.file_dir / stored).write_bytes(data)
        self.db.execute("UPDATE health_records SET file_name = ?, file_stored = ?, updated_at = ? WHERE id = ?",
                        (shown, stored, max(time.time(), r.updated_at + 1e-3), record_id))
        return self.get(record_id)

    def file(self, record_id: int) -> tuple[Path, str]:
        r = self.get(record_id)
        path = self.file_dir / r.file_stored if r.file_stored else None
        if path is None or not path.is_file():
            raise RecordError("no file for this record", 404)
        return path, r.file_name or "file"
