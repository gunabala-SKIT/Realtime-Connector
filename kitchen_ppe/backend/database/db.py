"""SQLite database - one shared connection guarded by one lock, the design already proven in
garment_cv and phase5_dashboard (a shared sqlite3 connection used from several threads without a
lock caused intermittent corrupt reads under real load). Every public method holds the lock for
its whole duration, commit included.

`violations` is what the cameras caught, `health_records` the checks staff fill in by hand
(records/store.py), `check_menus` the checklists they make themselves (records/menus.py), `settings` the values changed from the UI (ppe/tuning.py).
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
CREATE TABLE IF NOT EXISTS health_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    module TEXT NOT NULL,         -- hygiene | receiving | ... | docs | menu-<check_menus.id>
    name TEXT NOT NULL,
    status TEXT NOT NULL,         -- pending | compliant | attention | verified
    answers TEXT NOT NULL,        -- JSON: form label -> answer
    follow_up TEXT,               -- JSON: corrective action and its rechecks, or NULL
    file_name TEXT,               -- the attached file's own name, or NULL
    file_stored TEXT,             -- its name in the records folder
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_health_records_status ON health_records(status, created_at);
CREATE TABLE IF NOT EXISTS check_menus (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    icon TEXT NOT NULL,
    items TEXT NOT NULL,          -- JSON: [{label, kind, min, max}]
    archived INTEGER NOT NULL,    -- 1: hidden, its records kept
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL           -- JSON
);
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
