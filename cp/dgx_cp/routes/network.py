"""/nodes/{id}/network — сеть узла через агента (NetworkManager): интерфейсы, Wi-Fi, IPv4 DHCP/статика.

Только администратор. Каждое изменение — операция kind=net (кто, что, на каком узле; пароль Wi-Fi в реестр не пишется —
живёт в памяти CP до ответа агента). Агент применяет изменение под checkpoint NetworkManager: без подтверждения
(POST …/confirm) за rollback_s NM сам вернёт прежние настройки — потерянная связь с узлом чинится сама.
"""
from __future__ import annotations

import ipaddress
import json
import re
import time
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, field_validator

from ..auth import Principal, require
from ..commands import submit_and_flush
from ..db import now_ms, tx
from ..errors import ApiError
from ._common import client_ip, db

router = APIRouter(prefix="/nodes/{node_id}/network", tags=["nodes"])
_DEV = r"^[A-Za-z0-9._-]{1,32}$"
_CP = r"^/org/freedesktop/NetworkManager/Checkpoint/[0-9]+$"


class WifiConnect(BaseModel):
    device: str = Field(pattern=_DEV)
    ssid: str = Field(min_length=1, max_length=32)
    password: str | None = Field(default=None, min_length=8, max_length=63)
    rollback_s: int = Field(90, ge=30, le=600)
    force: bool = False


class IPv4(BaseModel):
    device: str = Field(pattern=_DEV)
    method: Literal["auto", "manual"]
    address: str | None = None           # CIDR
    gateway: str | None = None
    dns: list[str] = Field(default_factory=list, max_length=3)
    rollback_s: int = Field(90, ge=30, le=600)
    force: bool = False

    @field_validator("address")
    @classmethod
    def _cidr(cls, v: str | None) -> str | None:
        if v is not None:
            i = ipaddress.ip_interface(v)
            if i.version != 4 or "/" not in v:
                raise ValueError("IPv4 с маской, например 192.168.1.150/24")
        return v

    @field_validator("gateway")
    @classmethod
    def _gw(cls, v: str | None) -> str | None:
        if v:
            ipaddress.IPv4Address(v)
        return v or None

    @field_validator("dns")
    @classmethod
    def _dns(cls, v: list[str]) -> list[str]:
        for d in v:
            ipaddress.ip_address(d)
        return v


class Checkpoint(BaseModel):
    checkpoint: str = Field(pattern=_CP)


def _node(request: Request, node_id: str) -> str:
    r = db(request).execute("SELECT id, status, revoked FROM node WHERE id=?", (node_id,)).fetchone()
    if not r or r["revoked"]:
        raise ApiError("not_found", "узел не найден")
    if r["status"] != "online":
        raise ApiError("conflict", "узел не онлайн", {"node_id": node_id})
    return r["id"]


def _run(request: Request, node_id: str, payload: dict, p: Principal, secret: str | None = None,
         timeout: float = 30) -> dict:
    st = request.app.state
    node = _node(request, node_id)
    d = st.dispatcher
    payload = {**payload, "by": p.username}
    if secret:
        # секрет должен попасть в команду при первой отправке: кладём до flush, ключ — id операции
        with tx(d.con):
            oid = d.submit("net", node, payload)
        d.net_secrets[oid] = secret
        d.flush(node, oid)
    else:
        oid = submit_and_flush(d, "net", node, payload)
    con = db(request)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = con.execute("SELECT status, result, error FROM operation WHERE id=?", (oid,)).fetchone()
        if r["status"] == "succeeded" and r["result"]:
            res = json.loads(r["result"])
            return {"node_id": node, "operation_id": oid, "ts_ms": now_ms(),
                    **(res if isinstance(res, dict) else {"items": res})}
        if r["status"] == "failed":
            d.net_secrets.pop(oid, None)
            err = r["error"] or "агент не выполнил команду"
            if "не поддерживается" in err:
                raise ApiError("unprocessable", "агент узла старой версии — обновите агент")
            raise ApiError("unprocessable", err)
        time.sleep(0.2)
    d.net_secrets.pop(oid, None)
    raise ApiError("unavailable", f"агент не ответил за {timeout:.0f} с", {"operation_id": oid})


@router.get("")
def network(node_id: str, request: Request, p: Principal = require("admin")) -> dict:
    """Интерфейсы ethernet/Wi-Fi узла; writable=false — нет правила polkit (scripts/network-admin.sh on)."""
    r = _run(request, node_id, {"action": "list"}, p, timeout=15)
    r["interfaces"] = r.get("interfaces") or []
    return r


@router.post("/wifi/scan")
def wifi_scan(node_id: str, request: Request, device: str | None = None, p: Principal = require("admin")) -> dict:
    if device and not re.fullmatch(_DEV, device):
        raise ApiError("bad_request", "недопустимое имя интерфейса")
    r = _run(request, node_id, {"action": "wifi_scan", "device": device or ""}, p, timeout=30)
    nets = sorted(r.get("items") or [], key=lambda n: (not n.get("in_use"), -(n.get("signal") or 0)))
    return {"node_id": r["node_id"], "networks": nets}


@router.post("/wifi")
def wifi_connect(node_id: str, body: WifiConnect, request: Request, p: Principal = require("admin")) -> dict:
    return _run(request, node_id, {"action": "wifi_connect", "device": body.device, "ssid": body.ssid,
                                   "rollback_s": body.rollback_s, "force": body.force,
                                   "client_ip": client_ip(request)}, p, secret=body.password or None, timeout=60)


@router.post("/ipv4")
def ipv4(node_id: str, body: IPv4, request: Request, p: Principal = require("admin")) -> dict:
    if body.method == "manual" and not body.address:
        raise ApiError("bad_request", "для статического адреса нужен address (CIDR)")
    return _run(request, node_id, {"action": "ipv4", "device": body.device, "method": body.method,
                                   "address": body.address or "", "gateway": body.gateway or "", "dns": body.dns,
                                   "rollback_s": body.rollback_s, "force": body.force,
                                   "client_ip": client_ip(request)}, p, timeout=60)


@router.post("/confirm")
def confirm(node_id: str, body: Checkpoint, request: Request, p: Principal = require("admin")) -> dict:
    """Изменение работает — оставить (checkpoint удаляется, отката не будет)."""
    return _run(request, node_id, {"action": "confirm", "checkpoint": body.checkpoint}, p, timeout=15)


@router.post("/rollback")
def rollback(node_id: str, body: Checkpoint, request: Request, p: Principal = require("admin")) -> dict:
    """Вернуть прежние настройки сейчас, не дожидаясь таймера."""
    return _run(request, node_id, {"action": "rollback", "checkpoint": body.checkpoint}, p, timeout=30)
