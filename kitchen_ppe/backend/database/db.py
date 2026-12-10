"""SQLite database - one shared connection guarded by one lock, the design already proven in
garment_cv and phase5_dashboard (a shared sqlite3 connection used from several threads without a
lock caused intermittent corrupt reads under real load). Every public method holds the lock for
its whole duration, commit included.

One table for now: `violations`. Nothing writes to it until the compliance engine exists (plan
phase P2); the store, API and dashboard page are built now so P2 only has to call `record()`.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS violations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id TEXT NOT NULL,
    track_id INTEGER,
    zone TEXT,
    items TEXT NOT NULL,          -- comma list of missing PPE items, e.g. "hairnet,gloves"
    status TEXT NOT NULL,         -- open | ack | closed | false_alarm
    snapshot TEXT,                -- file name under the snapshot folder, or NULL
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_violations_created ON violations(created_at);
CREATE INDEX IF NOT EXISTS idx_violations_status ON violations(status);
"""


class Database:
    def __init__(self, path: Path | str) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)  # safe only because of the lock
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        """One write statement, committed immediately."""
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def close(self) -> None:
        with self._lock:
            self._conn.close()
