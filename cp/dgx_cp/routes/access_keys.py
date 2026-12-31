"""/access-keys — ключи агентов и скриптов к сервисам за CP (пока ComfyUI, scope 'comfyui').

Ключ `dgxk_…` показывается один раз при создании, в БД — только sha256. Оператор видит и отзывает свои ключи,
администратор — все. Ключ перестаёт действовать, когда отозван, истёк или его владелец отключён/понижен до viewer.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import uuid
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from ..auth import ROLES, Principal, require
from ..db import now_ms, tx
from ..errors import ApiError
from ._common import db

router = APIRouter(prefix="/access-keys", tags=["access-keys"])
PREFIX = "dgxk_"
_TOUCH_MS = 60_000                       # last_used_at_ms обновляется не чаще раза в минуту


class KeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[\w .@:-]+$")
    scope: Literal["comfyui"] = "comfyui"
    expires_days: int | None = Field(default=None, ge=1, le=3650)


def _sha(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _out(r) -> dict:
    d = dict(r)
    d.pop("key_sha256", None)
    return d


def verify(con: sqlite3.Connection, key: str, scope: str) -> dict | None:
    """Ключ → {id, name, username, role} или None. Владелец должен быть активен и не ниже operator."""
    if not key.startswith(PREFIX):
        return None
    r = con.execute(
        "SELECT k.id, k.name, k.scope, k.expires_at_ms, k.revoked_at_ms, k.last_used_at_ms, u.username, u.role,"
        " u.disabled FROM access_key k JOIN app_user u ON u.id = k.created_by WHERE k.key_sha256=?", (_sha(key),),
    ).fetchone()
    now = now_ms()
    if (not r or r["scope"] != scope or r["revoked_at_ms"] or r["disabled"]
            or (r["expires_at_ms"] and r["expires_at_ms"] < now) or ROLES.index(r["role"]) < ROLES.index("operator")):
        return None
    if not r["last_used_at_ms"] or now - r["last_used_at_ms"] > _TOUCH_MS:
        with tx(con):
            con.execute("UPDATE access_key SET last_used_at_ms=? WHERE id=?", (now, r["id"]))
    return {"id": r["id"], "name": r["name"], "username": r["username"], "role": r["role"]}


@router.get("")
def list_keys(request: Request, p: Principal = require("operator")) -> list[dict]:
    sql = ("SELECT k.*, u.username AS owner FROM access_key k JOIN app_user u ON u.id = k.created_by"
           " WHERE k.revoked_at_ms IS NULL")
    args: tuple = ()
    if p.role != "admin":
        sql, args = sql + " AND k.created_by=?", (p.user_id,)
    return [_out(r) for r in db(request).execute(sql + " ORDER BY k.created_at_ms DESC", args).fetchall()]


@router.post("", status_code=201)
def create_key(body: KeyCreate, request: Request, p: Principal = require("operator")) -> dict:
    con = db(request)
    key = PREFIX + secrets.token_urlsafe(32)
    now = now_ms()
    kid = str(uuid.uuid4())
    with tx(con):
        con.execute(
            "INSERT INTO access_key (id, name, scope, key_sha256, prefix, created_by, created_at_ms, expires_at_ms)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (kid, body.name, body.scope, _sha(key), key[:len(PREFIX) + 4], p.user_id, now,
             now + body.expires_days * 86_400_000 if body.expires_days else None),
        )
    r = con.execute("SELECT k.*, u.username AS owner FROM access_key k JOIN app_user u ON u.id = k.created_by"
                    " WHERE k.id=?", (kid,)).fetchone()
    return {**_out(r), "key": key}


@router.delete("/{key_id}", status_code=204)
def revoke_key(key_id: str, request: Request, p: Principal = require("operator")) -> Response:
    con = db(request)
    r = con.execute("SELECT created_by FROM access_key WHERE id=? AND revoked_at_ms IS NULL", (key_id,)).fetchone()
    if not r or (p.role != "admin" and r["created_by"] != p.user_id):
        raise ApiError("not_found", "ключ не найден")
    with tx(con):
        con.execute("UPDATE access_key SET revoked_at_ms=? WHERE id=?", (now_ms(), key_id))
    return Response(status_code=204)
