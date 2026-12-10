"""Process entrypoint.

    python -m kitchen_ppe          # http://127.0.0.1:8300 by default

Wires: settings -> camera -> zones -> person tracker -> database/violations -> FastAPI -> uvicorn.
The tracker attaches to the camera only through `CameraRunner.frame_hooks`, and reaches zones only
through `ZoneResolver.placement()`. The PPE monitor listens to the tracker's people
(`PersonTracker.listeners`) and writes violations.
"""
from __future__ import annotations

from fastapi import FastAPI

from .api.routes import create_app
from .cameras.config import CameraConfig
from .cameras.runner import CameraRunner
from .config import AppSettings
from .database.config import db_file_path
from .database.db import Database
from .detection.config import DetectionConfig
from .detection.detector import PersonTracker
from .logger import get_logger
from .ppe.config import PPEConfig
from .ppe.monitor import PPEMonitor
from .violations.config import snapshot_dir
from .violations.store import ViolationStore
from .zones.config import zones_file_path
from .zones.resolver import ZoneResolver
from .zones.store import ZoneStore


def build(settings: AppSettings | None = None, start_camera: bool = True) -> tuple[
        FastAPI, CameraRunner, PersonTracker, ZoneStore, ViolationStore, PPEMonitor]:
    settings = settings or AppSettings.load()
    log = get_logger(level=settings.log_level, log_dir=str(settings.log_dir))
    cam_cfg = CameraConfig.load()
    if not cam_cfg.source:
        log.error("No camera configured. Set KPPE_CAMERA_SOURCE in kitchen_ppe/configs/.env "
                  "(a webcam index like '0', an rtsp:// URL, or a video file path for testing).")
    runner = CameraRunner(cam_cfg, log)
    zone_store = ZoneStore(zones_file_path())
    violation_store = ViolationStore(Database(db_file_path()), snapshot_dir())
    resolver = ZoneResolver(zone_store)
    tracker = PersonTracker(DetectionConfig.load(), log, zones=resolver)
    monitor = PPEMonitor(PPEConfig.load(), resolver, violation_store, log)
    app = create_app(runner, tracker=tracker, zone_store=zone_store, violation_store=violation_store,
                     monitor=monitor, start_camera=start_camera)
    return app, runner, tracker, zone_store, violation_store, monitor


def run() -> None:
    import uvicorn
    settings = AppSettings.load()
    app, *_ = build(settings)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level=settings.log_level.lower())


if __name__ == "__main__":
    run()
