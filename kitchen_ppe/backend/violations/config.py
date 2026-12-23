"""Where violation evidence snapshots are written."""
from __future__ import annotations

from pathlib import Path

from ..config import BASE_DIR, _get, ensure_env_loaded


def records_dir() -> Path:
    """Files attached to manual health-check records."""
    ensure_env_loaded()
    p = Path(_get("KPPE_RECORDS_DIR", "media/records") or "media/records")
    return p if p.is_absolute() else BASE_DIR / p


def snapshot_dir() -> Path:
    ensure_env_loaded()
    raw = _get("KPPE_SNAPSHOT_DIR", "media/snapshots") or "media/snapshots"
    p = Path(raw)
    return p if p.is_absolute() else BASE_DIR / p
