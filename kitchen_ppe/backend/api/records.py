"""Routes for the manual health checks and the settings the UI can change.

    GET   /api/records               records still needing someone first, then newest first   (?limit=)
    GET   /api/records/summary       per module: how many records in each status
    POST  /api/records               {module, name, status, values, follow_up}
    PATCH /api/records/{id}          the same without module, plus `updated_at` as last read (409 if it changed since)
    PUT   /api/records/{id}/file     the file itself as the body, ?name=<file name>, up to 20 MB
    GET   /api/records/{id}/file     that file
    GET   /api/menus                 the kitchen's own menus and their checklists, removed (archived) ones too
    POST  /api/menus                 {name, description, icon, items: [{label, kind, min, max}]}
    PATCH /api/menus/{id}            the same plus archived and `updated_at` as last read
    GET   /api/settings              wash_min_s, wash_valid_s, confirm_checks, hairnet_absence_counts
    PATCH /api/settings              any of them; applies at once and is kept over .env
"""
from __future__ import annotations

import mimetypes

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, StrictBool, StrictFloat, StrictInt

from ..ppe.tuning import Tuning, TuningError
from ..records.menus import MenuStore, RecordError
from ..records.store import MAX_FILE_BYTES, RecordStore

# Shown in the page. Anything else is only ever downloaded: an uploaded web page must not run here.
INLINE = {"image/png", "image/jpeg", "image/webp", "image/gif", "application/pdf"}


class RecordBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=300)
    status: str
    values: dict[str, str] = Field(default_factory=dict)
    follow_up: dict | None = None


class RecordIn(RecordBody):
    module: str


class RecordPatch(RecordBody):
    updated_at: float


class MenuItem(BaseModel):
    label: str
    kind: str = "check"
    min: float | None = None
    max: float | None = None


class MenuIn(BaseModel):
    name: str
    description: str = ""
    icon: str = "board"
    items: list[MenuItem]


class MenuPatch(MenuIn):
    archived: bool = False
    updated_at: float


class SettingsPatch(BaseModel):
    wash_min_s: StrictInt | StrictFloat | None = None
    wash_valid_s: StrictInt | StrictFloat | None = None
    confirm_checks: StrictInt | None = None
    hairnet_absence_counts: StrictBool | None = None


def add_record_routes(app: FastAPI, records: RecordStore) -> None:
    @app.exception_handler(RecordError)
    async def _record_error(_request, e: RecordError):
        return JSONResponse({"detail": str(e)}, status_code=e.status)

    @app.get("/api/records")
    def list_records(limit: int = 1000) -> list[dict]:
        return [r.to_dict() for r in records.list(limit)]

    @app.get("/api/records/summary")
    def record_summary() -> dict:
        return records.summary()

    @app.post("/api/records")
    def add_record(body: RecordIn) -> dict:
        return records.add(body.module, body.name, body.status, body.values, body.follow_up).to_dict()

    @app.patch("/api/records/{record_id}")
    def update_record(record_id: int, body: RecordPatch) -> dict:
        return records.update(record_id, name=body.name, status=body.status, values=body.values,
                              follow_up=body.follow_up, seen=body.updated_at).to_dict()

    @app.put("/api/records/{record_id}/file")
    async def upload(record_id: int, name: str, request: Request) -> dict:
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_FILE_BYTES:   # stop reading, don't fill the memory first
                raise RecordError(f"the file is over {MAX_FILE_BYTES // 1024 // 1024} MB", 413)
        return records.attach(record_id, name, bytes(data)).to_dict()

    @app.get("/api/records/{record_id}/file")
    def download(record_id: int) -> FileResponse:
        path, name = records.file(record_id)
        kind = mimetypes.guess_type(name)[0]
        inline = kind in INLINE
        return FileResponse(path, media_type=kind if inline else "application/octet-stream", filename=name,
                            content_disposition_type="inline" if inline else "attachment",
                            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


def add_menu_routes(app: FastAPI, menus: MenuStore) -> None:
    @app.get("/api/menus")
    def list_menus() -> list[dict]:
        return menus.list()

    @app.post("/api/menus")
    def add_menu(body: MenuIn) -> dict:
        return menus.add(**body.model_dump())

    @app.patch("/api/menus/{menu_id}")
    def update_menu(menu_id: int, body: MenuPatch) -> dict:
        return menus.update(menu_id, seen=body.updated_at, **body.model_dump(exclude={"updated_at"}))


def add_settings_routes(app: FastAPI, tuning: Tuning) -> None:
    @app.exception_handler(TuningError)
    async def _tuning_error(_request, e: TuningError):
        return JSONResponse({"detail": str(e)}, status_code=400)

    @app.get("/api/settings")
    def settings() -> dict:
        return tuning.values()

    @app.patch("/api/settings")
    def save_settings(body: SettingsPatch) -> dict:
        return tuning.save(body.model_dump(exclude_none=True))
