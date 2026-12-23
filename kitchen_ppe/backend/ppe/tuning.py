"""The few PPE and hand-wash settings that can be changed from the UI while the app runs.

A value saved here is kept in the database and wins over `.env` from then on, also after a restart.
"""
from __future__ import annotations

import json
from typing import Iterable

from ..database.db import Database
from .config import PPEConfig
from .monitor import PPEMonitor

# name -> (type, lowest, highest)
LIMITS = {"wash_min_s": (float, 1, 300), "wash_valid_s": (float, 0, 86400), "confirm_checks": (int, 1, 60),
          "hairnet_absence_counts": (bool, None, None)}


class TuningError(ValueError):
    """Bad input - the API turns these into 400s."""


def _clean(changes: dict) -> dict:
    out = {}
    for name, value in changes.items():
        if name not in LIMITS:
            raise TuningError(f"unknown setting '{name}'")
        kind, low, high = LIMITS[name]
        if kind is bool:
            if not isinstance(value, bool):
                raise TuningError(f"{name} must be true or false")
        elif isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            raise TuningError(f"{name} must be between {low} and {high}")
        elif kind is int and value != int(value):
            raise TuningError(f"{name} must be a whole number")
        out[name] = kind(value)
    return out


class Tuning:
    def __init__(self, db: Database, cfg: PPEConfig, monitors: Iterable[PPEMonitor] = ()) -> None:
        self.db, self.cfg, self.monitors = db, cfg, list(monitors)
        for r in db.query("SELECT name, value FROM settings"):
            try:
                self._apply(_clean({r["name"]: json.loads(r["value"])}))
            except ValueError:   # a setting from another version, or edited by hand: .env stands
                continue

    def _apply(self, values: dict) -> None:
        for name, value in values.items():
            setattr(self.cfg, name, value)
        for m in self.monitors:
            m.apply_tuning()

    def values(self) -> dict:
        return {name: getattr(self.cfg, name) for name in LIMITS}

    def save(self, changes: dict) -> dict:
        clean = _clean(changes)   # all checked before any is written
        for name, value in clean.items():
            self.db.execute("INSERT INTO settings (name, value) VALUES (?, ?) "
                            "ON CONFLICT(name) DO UPDATE SET value = excluded.value", (name, json.dumps(value)))
        self._apply(clean)
        return self.values()
