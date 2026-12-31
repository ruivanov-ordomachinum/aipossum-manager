"""/updates — новая версия менеджера: проверка (updates.py) и установка кнопкой (selfupdate.py). Только администратор."""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, StringConstraints

from ..auth import Principal, require
from ..errors import ApiError
from ..updates import locked_off
from ._common import compact

router = APIRouter(prefix="/updates", tags=["system"])
OFF = "проверка выключена на узле: DGX_UPDATE_CHECK=0 в cp.local.env"


class UpdateSettings(BaseModel):
    enabled: bool


class UpdateInstall(BaseModel):
    file: Annotated[str, StringConstraints(max_length=200)] | None = None
    restart_gateway: bool = False


def _status(request: Request) -> dict:
    st = request.app.state
    return compact({**st.updates.status(), "install": st.self_update.status()})


@router.get("")
def get_updates(request: Request, _: Principal = require("admin")) -> dict:
    return _status(request)


@router.patch("")
def set_updates(body: UpdateSettings, request: Request, _: Principal = require("admin")) -> dict:
    """Включить или выключить ежедневную проверку."""
    if body.enabled and locked_off():
        raise ApiError("conflict", OFF)
    request.app.state.updates.set_enabled(body.enabled)
    return _status(request)


@router.post("/check")
def check_updates(request: Request, _: Principal = require("admin")) -> dict:
    """Проверить сейчас: явная просьба администратора, поэтому работает и при выключенной ежедневной проверке."""
    if locked_off():
        raise ApiError("conflict", OFF)
    request.app.state.updates.check()
    return _status(request)


@router.post("/install", status_code=202)
def install_update(body: UpdateInstall, request: Request, p: Principal = require("admin")) -> dict:
    """Поставить последний выпуск с GitHub или загруженный файл. Подпись проверяется до установки; не заработала новая
    версия — возвращается прежняя. restart_gateway — согласие на перезапуск шлюза, если он понадобится."""
    if not body.file and locked_off():
        raise ApiError("conflict", OFF + " — обновите из файла")
    request.app.state.self_update.start(body.file, p.username, body.restart_gateway)
    return _status(request)


@router.delete("/install")
def cancel_update(request: Request, _: Principal = require("admin")) -> dict:
    """Отменить подготовку: до начала установки на узле ничего не изменено."""
    request.app.state.self_update.cancel()
    return _status(request)


@router.put("/files/{name}", status_code=204)
async def upload_update(name: str, request: Request, _: Principal = require("admin")) -> None:
    """Файл пакета, его суммы или подписи — для узла без интернета. Тело — сам файл."""
    size = request.headers.get("content-length", "")
    if not size.isdigit():
        raise ApiError("bad_request", "нужен заголовок Content-Length")
    path = await asyncio.to_thread(request.app.state.self_update.incoming_path, name, int(size))
    part, got = path.with_name(path.name + ".part"), 0
    try:
        with part.open("wb") as f:
            async for chunk in request.stream():
                got += len(chunk)
                if got > int(size):
                    break
                await asyncio.to_thread(f.write, chunk)
        if got != int(size):
            raise ApiError("bad_request", "файл передан не полностью")
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)
