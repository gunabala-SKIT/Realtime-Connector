"""The API.

    GET  /                       system status page (camera, person tracking, zones, PPE check state)
    GET  /dashboard              Live view + Violations review
    GET  /zones                  zone editor (draw a polygon, tick hairnet and/or gloves)
    GET  /api/status             camera status JSON
    GET  /live.mjpg              raw camera stream
    GET  /live/frame.jpg         one current raw JPEG frame
    GET  /live/annotated.mjpg    stream with people, track ids, zones and requirements drawn
    POST /api/reconnect          force a camera reconnect
    GET  /api/people             tracked people, their zones and required PPE
    GET  /api/ppe/status         PPE check state (on/off + reason, model classes, pose) and the latest
                                 per-person decision: hairnet/gloves worn | missing | not_seen | unknown
    GET  /api/zones              list zones                    (?camera_id=)
    POST /api/zones              {camera_id, name, points: [[x, y], ...] (0-1), requires: ["hairnet", "gloves"]}
    PATCH /api/zones/{id}        change name / points / requires
    DELETE /api/zones/{id}
    GET  /api/violations         {count, violations}           (?status=&item=&window=today&limit=)
    GET  /api/violations/summary today's total, by_status, by_item
    GET  /api/violations/{id}/snapshot   evidence JPEG
    POST /api/violations/{id}    {"status": "open" | "ack" | "closed" | "false_alarm"}
"""
from __future__ import annotations

import time
from contextlib import asynccontextmanager
from typing import Protocol

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from ..cameras.runner import CameraRunner
from ..detection.detector import PersonTracker
from ..ppe.monitor import PPEMonitor
from ..violations.store import ViolationError, ViolationStore, start_of_today
from ..zones.store import PPE_ITEMS, ZoneError, ZoneStore
from .dashboard import render_dashboard
from .pages import render_status, render_zones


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
    points: list[list[float]] = Field(..., min_length=3)
    requires: list[str] = Field(default_factory=list)


class ZonePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    points: list[list[float]] | None = Field(None, min_length=3)
    requires: list[str] | None = None


class StatusIn(BaseModel):
    status: str


def _zone_dict(z) -> dict:
    return {"id": z.id, "camera_id": z.camera_id, "name": z.name, "points": z.points,
            "requires": list(z.requires), "created_at": z.created_at}


def create_app(runner: CameraRunner, tracker: PersonTracker | None = None, zone_store: ZoneStore | None = None,
               violation_store: ViolationStore | None = None, monitor: PPEMonitor | None = None,
               start_camera: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if tracker is not None:
            tracker.start()
            if tracker.enabled:
                runner.frame_hooks.append(tracker.observe)
                if monitor is not None:
                    monitor.start()
                    if monitor.enabled:
                        tracker.listeners.append(monitor.observe)
            elif monitor is not None:
                monitor.disabled_reason = "person tracking is off, and every PPE check needs a tracked person"
        if start_camera and runner.cfg.source:
            runner.start()  # keeps retrying in the background even if the first connect fails
        yield
        runner.stop()
        if monitor is not None:
            monitor.stop()

    app = FastAPI(title="Kitchen PPE", lifespan=lifespan)
    app.state.runner, app.state.tracker = runner, tracker
    app.state.zone_store, app.state.violation_store, app.state.monitor = zone_store, violation_store, monitor
    full = tracker is not None and zone_store is not None and violation_store is not None

    @app.exception_handler(ZoneError)
    async def _zone_error(_request, e: ZoneError):
        return JSONResponse({"detail": str(e)}, status_code=400)

    @app.exception_handler(ViolationError)
    async def _violation_error(_request, e: ViolationError):
        return JSONResponse({"detail": str(e)}, status_code=404 if "no such" in str(e) else 400)

    # ------------------------------------------------------------------ pages
    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        st = runner.status()
        checks: list[tuple[str, str, str]] = [
            ("ok" if st["connected"] else "bad", "Camera",
             "The camera is connected and sending video." if st["connected"]
             else "The camera is not connected." + (f" {st['last_error']}" if st.get("last_error") else ""))]
        img_src, feed_note = "/live.mjpg", "Person tracking is not running, so this is the plain camera picture."
        if tracker is not None:
            if tracker.enabled:
                img_src = "/live/annotated.mjpg"
                feed_note = "People are outlined. Amber means the person is in a zone that requires PPE."
                where = {"0": "graphics card", "cpu": "processor"}.get(str(tracker.device), f"device {tracker.device}")
                checks.append(("ok", "Person tracking",
                               f"On, running on the {where}. People are followed between frames ({tracker.cfg.tracker.removesuffix('.yaml')})."))
            else:
                checks.append(("warn", "Person tracking", f"Off: {tracker.disabled_reason}"))
        if zone_store is not None:
            zs = zone_store.list_zones(runner.cfg.camera_id)
            n_h = sum("hairnet" in z.requires for z in zs)
            n_g = sum("gloves" in z.requires for z in zs)
            checks.append(("ok" if zs else "warn", "Zones",
                           (f"{len(zs)} zone{'s' if len(zs) != 1 else ''}: {n_h} need a hairnet, {n_g} need gloves."
                            if zs else "No zones yet. Draw the kitchen floor (hairnet) and prep tables (gloves) on the Zones page.")))
        if monitor is None:
            checks.append(("warn", "Hairnet and glove checks", "Not set up in this process."))
        elif monitor.enabled:
            items = " and ".join(i for i in PPE_ITEMS if i in monitor.detectable)
            detail = (f"On. Checking {items} every {monitor.cfg.check_interval_s:g} s; a violation is logged after "
                      f"{monitor.cfg.confirm_checks} failed checks in a row.")
            checks.append(("ok" if monitor.pose is not None else "warn", "Hairnet and glove checks",
                           detail + (f" {monitor.pose_note}" if monitor.pose_note else "")))
        else:
            checks.append(("warn", "Hairnet and glove checks", f"Off: {monitor.disabled_reason}"))
        up = int(st.get("stream_uptime_s") or 0)
        rows = [("connected", "Connection", "Connected" if st["connected"] else "Not connected"),
                ("resolution", "Picture size", str(st.get("resolution") or "-")),
                ("actual_fps", "Frames per second", f"{st['actual_fps']:.1f} per second"),
                ("frames_received", "Frames received", str(st["frames_received"])),
                ("frames_failed", "Frames failed", str(st["frames_failed"])),
                ("reconnections", "Reconnections", str(st["reconnections"])),
                ("stream_uptime_s", "Connected for", f"{up // 3600} h {up % 3600 // 60} min" if up >= 3600 else f"{up // 60} min {up % 60} s"),
                ("last_error", "Last error", str(st.get("last_error") or "None")),
                ("camera_id", "Camera ID", str(st["camera_id"])),
                ("source", "Source", str(st["source"]))]
        return render_status(camera_name=st["camera_name"], checks=checks, img_src=img_src, feed_note=feed_note,
                             rows=rows, dashboard=full)

    if full:
        @app.get("/dashboard", response_class=HTMLResponse)
        def dashboard_page() -> str:
            return render_dashboard(camera_name=runner.cfg.camera_name, camera_id=runner.cfg.camera_id)

    # ----------------------------------------------------------------- camera
    @app.get("/api/status")
    def status() -> dict:
        return runner.status()

    @app.get("/live/frame.jpg")
    def frame() -> Response:
        jpg = runner.latest_jpeg()
        if jpg is None:
            raise HTTPException(503, "no frame available yet")
        return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/live.mjpg")
    def live() -> StreamingResponse:
        return StreamingResponse(mjpeg_chunks(runner), media_type="multipart/x-mixed-replace; boundary=frame")

    @app.post("/api/reconnect")
    def reconnect() -> dict:
        runner.reconnect_now()
        return {"ok": True, "note": "reconnect requested; check /api/status shortly"}

    # ----------------------------------------------------------------- people
    if tracker is not None:
        @app.get("/api/people")
        def people() -> dict:
            return tracker.status()

        if monitor is not None:
            @app.get("/api/ppe/status")
            def ppe_status() -> dict:
                return monitor.status()

        @app.get("/live/annotated.mjpg")
        def annotated() -> StreamingResponse:
            if not tracker.enabled:
                raise HTTPException(503, f"person tracking is off: {tracker.disabled_reason}")
            return StreamingResponse(mjpeg_chunks(tracker), media_type="multipart/x-mixed-replace; boundary=frame")

    # ------------------------------------------------------------------ zones
    if zone_store is not None:
        @app.get("/zones", response_class=HTMLResponse)
        def zones_page() -> str:
            return render_zones(camera_name=runner.cfg.camera_name, camera_id=runner.cfg.camera_id, dashboard=full)

        @app.get("/api/zones")
        def list_zones(camera_id: str | None = None) -> list[dict]:
            return [_zone_dict(z) for z in zone_store.list_zones(camera_id)]

        @app.post("/api/zones")
        def add_zone(body: ZoneIn) -> dict:
            return _zone_dict(zone_store.add_zone(body.camera_id, body.name, body.points, requires=body.requires))

        @app.patch("/api/zones/{zone_id}")
        def update_zone(zone_id: int, body: ZonePatch) -> dict:
            return _zone_dict(zone_store.update_zone(zone_id, name=body.name, points=body.points, requires=body.requires))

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

    return app
