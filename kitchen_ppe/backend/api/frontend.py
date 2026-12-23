"""Serves the web UI: the built files of `New_UI/` (run `npm run build` there after changing it)."""
from __future__ import annotations

import mimetypes
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from ..config import BASE_DIR

UI_DIR = BASE_DIR.parent / "New_UI" / "dist"
_NOT_BUILT = """<!doctype html><meta charset="utf-8"><title>Kitchen Intelligence</title>
<h1>The web UI has not been built yet</h1><p>The cameras and checks are running. To build the UI, run this once:</p>
<pre>cd New_UI
npx pnpm@10 install
npm run build</pre><p>Then reload this page.</p>"""


def add_ui(app: FastAPI, ui_dir: Path = UI_DIR) -> None:
    # Windows takes these from the registry, where another program may have set .js to text/plain;
    # a browser refuses to run a module served like that.
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/css", ".css")

    @app.get("/", include_in_schema=False)
    def index() -> Response:
        page = ui_dir / "index.html"
        if not page.is_file():
            return HTMLResponse(_NOT_BUILT, status_code=503)
        # Always asked for again: it names the current build's files, whose own names change with each build.
        return FileResponse(page, headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.png", include_in_schema=False)
    def favicon() -> Response:
        icon = ui_dir / "favicon.png"
        return FileResponse(icon) if icon.is_file() else Response(status_code=404)

    @app.get("/dashboard", include_in_schema=False)
    @app.get("/zones", include_in_schema=False)
    def old_page() -> Response:
        """Bookmarks of the pages this UI replaced."""
        return RedirectResponse("/")

    app.mount("/assets", StaticFiles(directory=ui_dir / "assets", check_dir=False), name="assets")
