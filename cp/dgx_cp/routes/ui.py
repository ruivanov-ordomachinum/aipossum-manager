"""Статика SPA (ui/dist). CP отдаёт её сам — отдельный контейнер ui не нужен; снаружи всё равно nginx :8443."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from ..errors import ApiError


def mount(app: FastAPI, ui_dir: Path) -> None:
    index = ui_dir / "index.html"
    if not index.is_file():
        return
    if (ui_dir / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=ui_dir / "assets"), name="ui-assets")
    router = APIRouter(include_in_schema=False)
    root = ui_dir.resolve()

    @router.get("/{path:path}")
    def spa(path: str) -> FileResponse:
        if path.startswith("api/") or path == "api":
            raise ApiError("not_found", "не найдено")
        f = (root / path).resolve()
        if path and f.is_file() and f.is_relative_to(root) and f != index.resolve():
            return FileResponse(f)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    app.include_router(router)
