"""/updates — есть ли новая версия менеджера (updates.py). Только администратор: ставить её всё равно ему."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from ..auth import Principal, require
from ..errors import ApiError
from ..updates import locked_off
from ._common import compact

router = APIRouter(prefix="/updates", tags=["system"])


class UpdateSettings(BaseModel):
    enabled: bool


@router.get("")
def get_updates(request: Request, _: Principal = require("admin")) -> dict:
    return compact(request.app.state.updates.status())


@router.patch("")
def set_updates(body: UpdateSettings, request: Request, _: Principal = require("admin")) -> dict:
    """Включить или выключить ежедневную проверку."""
    if body.enabled and locked_off():
        raise ApiError("conflict", "проверка выключена на узле: DGX_UPDATE_CHECK=0 в cp.local.env")
    request.app.state.updates.set_enabled(body.enabled)
    return compact(request.app.state.updates.status())


@router.post("/check")
def check_updates(request: Request, _: Principal = require("admin")) -> dict:
    """Проверить сейчас: явная просьба администратора, поэтому работает и при выключенной ежедневной проверке."""
    if locked_off():
        raise ApiError("conflict", "проверка выключена на узле: DGX_UPDATE_CHECK=0 в cp.local.env")
    return compact(request.app.state.updates.check())
