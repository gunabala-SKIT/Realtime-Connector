"""The API.

Every page and camera route takes an optional `?camera=<camera id>`; without it they use the first
camera, so a one-camera setup works exactly as before. An unknown camera id is a 404.

    GET  /                       the web UI (frontend.py)
    GET  /api/cameras            every camera: id, name, connected, tracking and PPE check on/off
    GET  /api/status             camera status JSON
    GET  /live.mjpg              raw camera stream
    GET  /live/frame.jpg         one current raw JPEG frame
    GET  /live/annotated.mjpg    stream with people, track ids, zones and requirements drawn
    POST /api/reconnect          force a camera reconnect
    GET  /api/people             tracked people, their zones and required PPE
    GET  /api/ppe/status         PPE check state (on/off + reason, model classes, pose) and the latest
                                 per-person decision: hairnet/gloves worn | missing | not_seen | unknown
    GET  /api/wash               hand-wash timer: on/off + reason, and per person washed | washing |
                                 too_short | not_washed | must_wash | no_wash, with seconds and the time
                                 of the tick; `entry`: the entry-line check (on/off + reason, lines)
    GET  /api/zones              list zones                    (?camera_id=)
    POST /api/zones              {camera_id, name, points: [[x, y], ...] (0-1), requires: ["hairnet", "gloves"]}
                                 kind: "ppe" (default), "sink" (a wash basin; requires nothing) or
                                 "entry" (a line of exactly 2 points; the way in is right of 1st -> 2nd),
                                 "way_out" / "way_in" (where people leave to / arrive from another camera)
    GET  /api/handoff            people on the way between cameras, and the latest matches (plan H2)
    PATCH /api/zones/{id}        change name / points / requires / kind
    DELETE /api/zones/{id}
    GET  /api/violations         {count, violations}           (?status=&item=&window=today&limit=)
    GET  /api/violations/summary today's total, by_status, by_item
    GET  /api/violations/{id}/snapshot   evidence JPEG
    POST /api/violations/{id}    {"status": "open" | "ack" | "closed" | "false_alarm"}

Manual health checks (`/api/records`) and settings (`/api/settings`): see records.py.
"""
from __future__ import annotations

import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Protocol

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from ..cameras.runner import CameraRunner
from ..detection.detector import PersonTracker
from ..ppe.monitor import PPEMonitor
from ..units import CameraUnit
from ..violations.store import ViolationError, ViolationStore, start_of_today
from ..zones.store import PPE_ITEMS, ZoneError, ZoneStore
from ..ppe.tuning import Tuning
from ..records.store import RecordStore
from .frontend import UI_DIR, add_ui
from .records import add_menu_routes, add_record_routes, add_settings_routes


class _JpegSource(Protocol):
    def latest_jpeg(self) -> bytes | None: ...


def mjpeg_chunks(source: _JpegSource, idle_timeout: float = 30.0, poll_interval: float = 0.05):
    """MJPEG body for anything with `.latest_jpeg()`. A plain generator so it's unit-testable
    without an HTTP round trip (an infinite stream through TestClient hangs - see garment_cv)."""
    last = None
    idle_since = time.time()
    while True:
        jpg = source.latest_jpeg()
        if jpg is not None and jpg is not last:
            last = jpg
            idle_since = time.time()
            yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                   + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
        elif time.time() - idle_since > idle_timeout:
            break
        time.sleep(poll_interval)


class ZoneIn(BaseModel):
    camera_id: str = Field(..., min_length=1, max_length=120)
    name: str = Field(..., min_length=1, max_length=120)
    points: list[list[float]] = Field(..., min_length=2)   # 3+ for an area, exactly 2 for an entry line (store checks)
    requires: list[str] = Field(default_factory=list)
    kind: str = "ppe"


class ZonePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    points: list[list[float]] | None = Field(None, min_length=2)
    requires: list[str] | None = None
    kind: str | None = None


class StatusIn(BaseModel):
    status: str


def _zone_dict(z) -> dict:
    return {"id": z.id, "camera_id": z.camera_id, "name": z.name, "points": z.points,
            "requires": list(z.requires), "kind": z.kind, "created_at": z.created_at}


def create_app(runner: CameraRunner | None = None, tracker: PersonTracker | None = None,
               zone_store: ZoneStore | None = None, violation_store: ViolationStore | None = None,
               monitor: PPEMonitor | None = None, start_camera: bool = True,
               units: list[CameraUnit] | None = None, record_store: RecordStore | None = None,
               tuning: Tuning | None = None, ui_dir: Path = UI_DIR) -> FastAPI:
    """One camera: pass `runner` (+ `tracker`, `monitor`). Several: pass `units`, one per camera."""
    if units is None:
        if runner is None:
            raise ValueError("create_app needs a runner or a list of camera units")
        units = [CameraUnit(runner, tracker, monitor)]
    if not units:
        raise ValueError("create_app needs at least one camera")
    by_id = {u.id: u for u in units}
    if len(by_id) != len(units):
        raise ValueError("two cameras share an id")
    first = units[0]

    def unit(camera: str | None) -> CameraUnit:
        if not camera:
            return first
        u = by_id.get(camera)
        if u is None:
            raise HTTPException(404, f"no camera with id '{camera}'")
        return u

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        for u in units:
            u.start(start_camera)
        yield
        for u in units:
            u.stop()

    app = FastAPI(title="Kitchen PPE", lifespan=lifespan)
    app.state.units = units
    app.state.runner, app.state.tracker, app.state.monitor = first.runner, first.tracker, first.monitor
    app.state.zone_store, app.state.violation_store = zone_store, violation_store
    any_tracker = any(u.tracker is not None for u in units)
    any_monitor = any(u.monitor is not None for u in units)

    @app.exception_handler(ZoneError)
    async def _zone_error(_request, e: ZoneError):
        return JSONResponse({"detail": str(e)}, status_code=400)

    @app.exception_handler(ViolationError)
    async def _violation_error(_request, e: ViolationError):
        return JSONResponse({"detail": str(e)}, status_code=404 if "no such" in str(e) else 400)

    # ----------------------------------------------------------------- camera
    @app.get("/api/cameras")
    def list_cameras() -> list[dict]:
        return [{"id": u.id, "name": u.name, "connected": bool(u.runner.status().get("connected")),
                 "tracking": bool(u.tracker is not None and u.tracker.enabled),
                 "ppe": bool(u.monitor is not None and u.monitor.enabled)} for u in units]

    @app.get("/api/status")
    def status(camera: str | None = None) -> dict:
        return unit(camera).runner.status()

    @app.get("/live/frame.jpg")
    def frame(camera: str | None = None) -> Response:
        jpg = unit(camera).runner.latest_jpeg()
        if jpg is None:
            raise HTTPException(503, "no frame available yet")
        return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/live.mjpg")
    def live(camera: str | None = None) -> StreamingResponse:
        return StreamingResponse(mjpeg_chunks(unit(camera).runner), media_type="multipart/x-mixed-replace; boundary=frame")

    @app.post("/api/reconnect")
    def reconnect(camera: str | None = None) -> dict:
        unit(camera).runner.reconnect_now()
        return {"ok": True, "note": "reconnect requested; check /api/status shortly"}

    # ----------------------------------------------------------------- people
    def tracker_of(camera: str | None) -> PersonTracker:
        u = unit(camera)
        if u.tracker is None:
            raise HTTPException(404, f"person tracking is not set up for camera '{u.id}'")
        return u.tracker

    if any_tracker:
        @app.get("/api/people")
        def people(camera: str | None = None) -> dict:
            return tracker_of(camera).status()

        if any_monitor:
            @app.get("/api/ppe/status")
            def ppe_status(camera: str | None = None) -> dict:
                u = unit(camera)
                if u.monitor is None:
                    raise HTTPException(404, f"PPE checks are not set up for camera '{u.id}'")
                return u.monitor.status()

            @app.get("/api/wash")
            def wash_status(camera: str | None = None) -> dict:
                u = unit(camera)
                if u.monitor is None:
                    raise HTTPException(404, f"PPE checks are not set up for camera '{u.id}'")
                return u.monitor.wash_status()

            @app.get("/api/handoff")
            def handoff_status() -> dict:
                h = next((u.monitor.handoff for u in units if u.monitor is not None and u.monitor.handoff is not None), None)
                if h is None:
                    return {"enabled": False, "reason": "only one camera"}
                return {"enabled": True, **h.status()}

        @app.get("/live/annotated.mjpg")
        def annotated(camera: str | None = None) -> StreamingResponse:
            tr = tracker_of(camera)
            if not tr.enabled:
                raise HTTPException(503, f"person tracking is off: {tr.disabled_reason}")
            return StreamingResponse(mjpeg_chunks(tr), media_type="multipart/x-mixed-replace; boundary=frame")

    # ------------------------------------------------------------------ zones
    if zone_store is not None:
        @app.get("/api/zones")
        def list_zones(camera_id: str | None = None) -> list[dict]:
            return [_zone_dict(z) for z in zone_store.list_zones(camera_id)]

        @app.post("/api/zones")
        def add_zone(body: ZoneIn) -> dict:
            return _zone_dict(zone_store.add_zone(body.camera_id, body.name, body.points, requires=body.requires,
                                                  kind=body.kind))

        @app.patch("/api/zones/{zone_id}")
        def update_zone(zone_id: int, body: ZonePatch) -> dict:
            return _zone_dict(zone_store.update_zone(zone_id, name=body.name, points=body.points, requires=body.requires,
                                                     kind=body.kind))

        @app.delete("/api/zones/{zone_id}")
        def delete_zone(zone_id: int) -> dict:
            zone_store.delete_zone(zone_id)
            return {"ok": True}

    # ------------------------------------------------------------- violations
    if violation_store is not None:
        @app.get("/api/violations")
        def list_violations(status: str | None = None, item: str | None = None, window: str | None = None,
                            limit: int = 100) -> dict:
            since = start_of_today() if window == "today" else None
            rows = violation_store.list(status=status or None, item=item or None, since_ts=since, limit=limit)
            return {"count": len(rows), "violations": [v.to_dict() for v in rows]}

        @app.get("/api/violations/summary")
        def violation_summary() -> dict:
            return violation_store.summary(since_ts=start_of_today())

        @app.get("/api/violations/{violation_id}/snapshot")
        def violation_snapshot(violation_id: int) -> FileResponse:
            path = violation_store.snapshot_path(violation_id)
            if path is None:
                raise HTTPException(404, "no snapshot for this violation")
            return FileResponse(path, media_type="image/jpeg")

        @app.post("/api/violations/{violation_id}")
        def set_violation_status(violation_id: int, body: StatusIn) -> dict:
            return violation_store.set_status(violation_id, body.status).to_dict()

    if record_store is not None:
        add_record_routes(app, record_store)
        add_menu_routes(app, record_store.menus)
    if tuning is not None:
        add_settings_routes(app, tuning)
    add_ui(app, ui_dir)

    return app
