"""Process entrypoint.

    python -m kitchen_ppe          # http://127.0.0.1:8300 by default

Wires: settings -> cameras -> zones -> person tracker per camera -> database/violations -> FastAPI
-> uvicorn.
The tracker attaches to the camera only through `CameraRunner.frame_hooks`, and reaches zones only
through `ZoneResolver.placement()`. The PPE monitor listens to the tracker's people
(`PersonTracker.listeners`) and writes violations.
"""
from __future__ import annotations

from fastapi import FastAPI

from .api.routes import create_app
from .cameras.config import load_cameras
from .cameras.runner import CameraRunner
from .config import AppSettings
from .database.config import db_file_path
from .database.db import Database
from .detection.config import DetectionConfig
from .detection.detector import PersonTracker
from .logger import get_logger
from .ppe.config import PPEConfig
from .ppe.handoff import Handoff
from .ppe.monitor import PPEMonitor
from .ppe.tuning import Tuning
from .records.store import RecordStore
from .units import CameraUnit
from .violations.config import records_dir, snapshot_dir
from .violations.store import ViolationStore
from .zones.config import zones_file_path
from .zones.resolver import ZoneResolver
from .zones.store import ZoneStore


def build(settings: AppSettings | None = None, start_camera: bool = True) -> tuple[
        FastAPI, list[CameraUnit], ZoneStore, ViolationStore]:
    """One `CameraUnit` per configured camera (camera 1 from `KPPE_*`, more from `CAM2_KPPE_*`...),
    each with its own person tracker and PPE monitor; zones and violations are shared."""
    settings = settings or AppSettings.load()
    log = get_logger(level=settings.log_level, log_dir=str(settings.log_dir))
    cam_cfgs = load_cameras()
    if not cam_cfgs[0].source:
        log.error("No camera configured. Set KPPE_CAMERA_SOURCE in kitchen_ppe/configs/.env "
                  "(a webcam index like '0', an rtsp:// URL, or a video file path for testing).")
    zone_store = ZoneStore(zones_file_path())
    db = Database(db_file_path())
    violation_store = ViolationStore(db, snapshot_dir())
    resolver = ZoneResolver(zone_store)
    det_cfg, ppe_cfg = DetectionConfig.load(), PPEConfig.load()
    # People walking between cameras (plan H2): one hand-off shared by every camera's monitor.
    handoff = Handoff(ppe_cfg.handoff_window_s, {c.camera_id: c.camera_name for c in cam_cfgs}) if len(cam_cfgs) > 1 else None
    units = [CameraUnit(CameraRunner(c, log), PersonTracker(det_cfg, log, zones=resolver),
                        PPEMonitor(ppe_cfg, resolver, violation_store, log, handoff=handoff)) for c in cam_cfgs]
    log.info("Cameras: %s", ", ".join(f"{u.name} ({u.id}): {u.runner.cfg.safe_source or 'no source'}" for u in units))
    app = create_app(zone_store=zone_store, violation_store=violation_store, start_camera=start_camera, units=units,
                     record_store=RecordStore(db, records_dir()), tuning=Tuning(db, ppe_cfg, [u.monitor for u in units]))
    return app, units, zone_store, violation_store


def run() -> None:
    import uvicorn
    settings = AppSettings.load()
    app, *_ = build(settings)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level=settings.log_level.lower())


if __name__ == "__main__":
    run()
