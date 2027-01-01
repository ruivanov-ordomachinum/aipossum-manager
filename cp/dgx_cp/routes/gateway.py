"""/gateway/models — публикация моделей в LiteLLM (B4, ADR-001 §9); /gateway/keys — виртуальные ключи LiteLLM (RT-26).

Ключи живут в БД шлюза (как у клиентов прототипа), CP управляет ими через admin API LiteLLM с master key из gateway.env.
Секрет ключа отдаётся только в ответе на создание/ротацию и нигде не сохраняется на стороне CP."""

from __future__ import annotations

import json
import logging
import sqlite3
import urllib.error
import uuid
from datetime import datetime

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from ..auth import Principal, require
from ..db import now_ms, tx
from ..errors import ApiError
from ..gateway import env_value
from ..models import get_model
from ._common import compact, db

log = logging.getLogger("dgx_cp.gateway")
router = APIRouter(prefix="/gateway", tags=["gateway"])
_SLUG = r"^[a-z0-9-]{1,64}$"


class Publish(BaseModel):
    model_id: str = Field(min_length=1, max_length=64)
    name: str = Field(pattern=_SLUG)


def _out(r: sqlite3.Row) -> dict:
    return compact({"name": r["name"], "model_id": r["model_id"], "published": bool(r["published"]),
                    "aliases": json.loads(r["aliases"]) if r["aliases"] else None, "updated_at_ms": r["updated_at_ms"]})


def taken_names(con: sqlite3.Connection, exclude_model: str) -> set[str]:
    """Имена, которые уже отдаёт шлюз от других моделей: slug + aliases модели."""
    names: set[str] = set()
    for r in con.execute("SELECT g.name, m.aliases FROM gateway_model g JOIN model m ON m.id=g.model_id"
                         " WHERE g.published=1 AND g.model_id!=?", (exclude_model,)):
        names.add(r["name"])
        names.update(json.loads(r["aliases"] or "[]"))
    names.update(r["alias"] for r in con.execute("SELECT alias FROM gateway_route"))
    return names


@router.get("/models")
def list_published(request: Request, _: Principal = require("viewer")) -> list[dict]:
    rows = db(request).execute("SELECT * FROM gateway_model WHERE published=1 ORDER BY name")
    return [_out(r) for r in rows]


@router.post("/models", status_code=201)
def publish(body: Publish, request: Request, _: Principal = require("operator")) -> dict:
    con = db(request)
    m = get_model(con, body.model_id)
    if (m["env_key"] or "").startswith("comfyui:"):
        raise ApiError("unprocessable", "ComfyUI не публикуется в шлюзе LLM — у него свой адрес и API-ключи",
                       {"engine": m["env_key"]})
    if m["replica_of"]:
        raise ApiError("unprocessable", "реплика публикуется вместе с основной моделью — опубликуйте её",
                       {"replica_of": m["replica_of"]})
    clash = ({body.name, *json.loads(m["aliases"] or "[]")}) & taken_names(con, m["id"])
    if clash:
        raise ApiError("conflict", "имя уже занято в шлюзе другой моделью", {"names": sorted(clash)})
    with tx(con):
        r = con.execute("SELECT * FROM gateway_model WHERE name=?", (body.name,)).fetchone()
        if r and r["model_id"] != m["id"] and r["published"]:
            raise ApiError("conflict", "имя уже занято в шлюзе другой моделью", {"names": [body.name]})
        con.execute("INSERT INTO gateway_model (name, model_id, published, updated_at_ms) VALUES (?,?,1,?)"
                    " ON CONFLICT(name) DO UPDATE SET model_id=excluded.model_id, published=1,"
                    " updated_at_ms=excluded.updated_at_ms", (body.name, m["id"], now_ms()))
        con.execute("UPDATE model SET gateway_published=1 WHERE id=?", (m["id"],))
    return _out(con.execute("SELECT * FROM gateway_model WHERE name=?", (body.name,)).fetchone())


@router.delete("/models/{name}", status_code=204)
def unpublish(name: str, request: Request, _: Principal = require("operator")) -> Response:
    con = db(request)
    r = con.execute("SELECT * FROM gateway_model WHERE name=? AND published=1", (name,)).fetchone()
    if not r:
        raise ApiError("not_found", "модель не опубликована")
    with tx(con):
        con.execute("DELETE FROM gateway_model WHERE name=?", (name,))
        con.execute("UPDATE model SET gateway_published=0 WHERE id=? AND NOT EXISTS"
                    " (SELECT 1 FROM gateway_model WHERE model_id=? AND published=1)", (r["model_id"], r["model_id"]))
    return Response(status_code=204)


# ── ключи ────────────────────────────────────────────────────────────────
OLD_KEY = " (старый)"         # прежний ключ после ротации
ROTATE_GRACE = "1h"           # старый секрет после ротации действует ещё час (openapi: grace 3600 с)


class KeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._ -]+$")
    scopes: list[str] = Field(default_factory=list, description="имена моделей в шлюзе; пусто — все")


def _admin(request: Request):
    gw = request.app.state.gateway
    if gw is None or not gw.cfg.env_file.exists():
        raise ApiError("unavailable", "шлюз не настроен")
    if not env_value(gw.cfg.env_file, "DATABASE_URL"):
        raise ApiError("unavailable", "у шлюза нет своей БД — виртуальные ключи недоступны")
    return gw.admin(gw.cfg.port, env_value(gw.cfg.env_file, "LITELLM_MASTER_KEY"))


def _call(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except urllib.error.HTTPError as e:
        raise ApiError("unavailable", f"LiteLLM ответил {e.code}") from e
    except (OSError, ValueError, urllib.error.URLError) as e:
        raise ApiError("unavailable", f"LiteLLM недоступен: {str(e)[:120]}") from e


def _ms(v) -> int | None:
    if not v:
        return None
    try:
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def _key_out(k: dict) -> dict:
    md = k.get("metadata") if isinstance(k.get("metadata"), dict) else {}
    return compact({"id": k.get("token"), "name": k.get("key_alias") or k.get("key_name") or "(без имени)",
                    "hint": k.get("key_name"), "scopes": k.get("models") or [],
                    "created_at_ms": _ms(k.get("created_at")), "expires_at_ms": _ms(k.get("expires")),
                    "rotated_at_ms": md.get("dgx_rotated_at_ms"), "last_used_at_ms": _ms(k.get("last_active")),
                    "blocked": bool(k.get("blocked")) or None, "spend": k.get("spend") or None,
                    "created_by": md.get("dgx_created_by")})


def _new_id(api, r: dict, alias: str) -> str | None:
    """id нового ключа = хеш (token_id). Поле token в ответе /key/generate — это сам секрет, его не берём."""
    if r.get("token_id"):
        return r["token_id"]
    return next((k.get("token") for k in _call(api.list_keys) if k.get("key_alias") == alias), None)


def _find(api, key_id: str) -> dict:
    for k in _call(api.list_keys):
        if k.get("token") == key_id:
            return k
    raise ApiError("not_found", "ключ не найден")


def _check_scopes(con: sqlite3.Connection, scopes: list[str]) -> None:
    names: set[str] = set()
    for r in con.execute("SELECT g.name, m.aliases FROM gateway_model g JOIN model m ON m.id=g.model_id"
                         " WHERE g.published=1"):
        names.add(r["name"])
        names.update(json.loads(r["aliases"] or "[]"))
    if bad := sorted(set(scopes) - names):
        raise ApiError("bad_request", "таких моделей нет в шлюзе", {"scopes": bad})


@router.get("/keys")
def list_keys(request: Request, _: Principal = require("admin")) -> list[dict]:
    api = _admin(request)
    return sorted((_key_out(k) for k in _call(api.list_keys)), key=lambda k: k.get("created_at_ms") or 0, reverse=True)


@router.post("/keys", status_code=201)
def create_key(body: KeyCreate, request: Request, p: Principal = require("admin")) -> dict:
    api = _admin(request)
    _check_scopes(db(request), body.scopes)
    if any(k.get("key_alias") == body.name for k in _call(api.list_keys)):
        raise ApiError("conflict", "ключ с таким именем уже есть")
    r = _call(api.generate_key, body.name, body.scopes, {"dgx_created_by": p.username})
    return compact({"id": _new_id(api, r, body.name), "name": body.name, "scopes": body.scopes,
                    "key": r["key"], "created_at_ms": now_ms()})


@router.delete("/keys/{key_id}", status_code=204)
def revoke_key(key_id: str, request: Request, _: Principal = require("admin")) -> Response:
    api = _admin(request)
    _find(api, key_id)
    _call(api.delete_key, key_id)
    return Response(status_code=204)


@router.post("/keys/{key_id}/rotate")
def rotate_key(key_id: str, request: Request, p: Principal = require("admin")) -> dict:
    """Новый секрет с тем же именем и моделями; старый переименовывается и истекает через час (grace) — клиент
    успевает перейти. Ротация в LiteLLM (/key/regenerate) — платная функция, поэтому так.
    Срок старому ставится последним: при сбое на любом шаге у клиента остаётся рабочий ключ."""
    api = _admin(request)
    old = _find(api, key_id)
    name, models, now = old.get("key_alias") or old.get("key_name") or "key", old.get("models") or [], now_ms()
    if name.endswith(OLD_KEY):
        if old.get("expires"):
            raise ApiError("conflict", "это уже старый ключ после ротации — ротируйте новый")
        name = name.removesuffix(OLD_KEY)           # прошлая ротация прервалась до нового ключа — доводим до конца
        if any(k.get("key_alias") == name for k in _call(api.list_keys)):
            raise ApiError("conflict", "это уже старый ключ после ротации — ротируйте новый")
    _call(api.update_key, key_id, key_alias=name + OLD_KEY)     # имена в LiteLLM уникальны — сначала освободить
    new_id = None
    try:
        r = _call(api.generate_key, name, models, {"dgx_created_by": p.username, "dgx_rotated_at_ms": now,
                                                   "dgx_rotated_from": key_id})
        new_id = _new_id(api, r, name)
        _call(api.update_key, key_id, duration=ROTATE_GRACE)
    except ApiError:
        for undo in ([lambda: api.delete_key(new_id)] if new_id else []) + [
                lambda: api.update_key(key_id, key_alias=name)]:
            try:
                _call(undo)
            except ApiError as e:
                log.warning("ротация ключа %s: вернуть как было не удалось: %s", name, e.message)
        raise
    return compact({"id": new_id, "name": name, "scopes": models, "key": r["key"], "created_at_ms": now})


# ── маршруты (RT-25) ─────────────────────────────────────────────────────
class RouteTarget(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    weight: float = Field(ge=0, le=1)
    order: int | None = Field(None, ge=1, le=9, description="1 — основная цель; 2+ — запасные (fallback)")


class RouteCreate(BaseModel):
    alias: str = Field(pattern=_SLUG)
    targets: list[RouteTarget] = Field(min_length=1, max_length=16)
    router: dict | None = None


def _route_out(r: sqlite3.Row) -> dict:
    return compact({"id": r["id"], "alias": r["alias"], "targets": json.loads(r["targets"]),
                    "router": json.loads(r["router"]) if r["router"] else None, "updated_at_ms": r["updated_at_ms"]})


@router.get("/routes")
def list_routes(request: Request, _: Principal = require("viewer")) -> list[dict]:
    return [_route_out(r) for r in db(request).execute("SELECT * FROM gateway_route ORDER BY alias")]


@router.post("/routes", status_code=201)
def create_route(body: RouteCreate, request: Request, _: Principal = require("admin")) -> dict:
    """alias — новое имя в шлюзе; цели — опубликованные имена моделей. Шлюз не перезапускается (модели в БД)."""
    con = db(request)
    names = taken_names(con, "")
    if body.alias in names:
        raise ApiError("conflict", "имя уже занято в шлюзе", {"names": [body.alias]})
    published = names - {r["alias"] for r in con.execute("SELECT alias FROM gateway_route")}
    if bad := sorted({t.name for t in body.targets} - published):
        raise ApiError("bad_request", "цели должны быть опубликованными именами моделей", {"targets": bad})
    if not any(t.weight > 0 for t in body.targets):
        raise ApiError("bad_request", "хотя бы у одной цели вес должен быть больше 0")
    rid = str(uuid.uuid4())
    with tx(con):
        con.execute("INSERT INTO gateway_route (id, alias, targets, router, updated_at_ms) VALUES (?,?,?,?,?)",
                    (rid, body.alias, json.dumps([t.model_dump(exclude_none=True) for t in body.targets]),
                     json.dumps(body.router) if body.router else None, now_ms()))
    return _route_out(con.execute("SELECT * FROM gateway_route WHERE id=?", (rid,)).fetchone())


@router.delete("/routes/{route_id}", status_code=204)
def delete_route(route_id: str, request: Request, _: Principal = require("admin")) -> Response:
    con = db(request)
    with tx(con):
        if con.execute("DELETE FROM gateway_route WHERE id=? OR alias=?", (route_id, route_id)).rowcount == 0:
            raise ApiError("not_found", "маршрут не найден")
    return Response(status_code=204)
