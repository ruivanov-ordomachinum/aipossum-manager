"""/engines — каталог окружений (OCI-образ на engine:version, ADR-001 §2) и установка на узлы."""

from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..auth import Principal, require
from ..commands import submit_and_flush
from ..db import tx
from ..envimage import image_size, local_image, save_stream
from ..errors import ApiError
from .operations import get_op, insert_op

router = APIRouter(prefix="/engines", tags=["engines"])
Engine = Literal["llama.cpp", "vllm", "comfyui"]


class EnvInstallRequest(BaseModel):
    node_ids: list[str] = Field(min_length=1, max_length=2)
    channel: Literal["stable", "beta", "nightly", "dev"] | None = None
    image: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9._/:@-]{0,254}$")
    source: Literal["pull", "build"] = "pull"
    build_ref: str | None = Field(default=None, max_length=512)
    expected_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    force: bool = False


def _env_out(con, e) -> dict:
    nodes = con.execute("SELECT node_id, status, refcount FROM environment_node WHERE env_id=?", (e["id"],)).fetchall()
    compat = json.loads(e["compat"]) if e["compat"] else {}
    out = {"engine": e["engine"], "version": e["version"], "env_id": e["key"], "image": e["image"],
           "image_digest": e["image_digest"], "source": e["source"], "build_ref": e["build_ref"],
           "gpu_capability": compat.get("gpu_capability"), "channel": e["channel"], "status": e["status"],
           "refcount": sum(n["refcount"] for n in nodes),
           "nodes": [n["node_id"] for n in nodes if n["status"] == "installed"],
           "failed": [{"node_id": n["node_id"], "error": _last_error(con, e, n["node_id"])}
                      for n in nodes if n["status"] == "failed"] or None,
           "installing": _installing(con, e) or None}
    return {k: v for k, v in out.items() if v is not None}


def _installing(con, e) -> list[dict]:
    """Идущие установки по узлам: процент и сообщение агента (pull по слоям, копирование образа с CP, verify)."""
    rows = con.execute(
        "SELECT id, payload, result, status, created_at_ms, started_at_ms FROM operation WHERE kind='env_install'"
        " AND status IN ('queued','running') AND json_extract(payload,'$.engine')=? AND json_extract(payload,'$.version')=?"
        " ORDER BY created_at_ms", (e["engine"], e["version"])).fetchall()
    out = []
    for r in rows:
        res = json.loads(r["result"]) if r["result"] else {}
        out.append({"operation_id": r["id"], "node_id": json.loads(r["payload"]).get("node_id"), "status": r["status"],
                    "progress_pct": res.get("progress_pct"), "message": res.get("message"),
                    "progress_ms": res.get("progress_ms"),
                    "started_at_ms": r["started_at_ms"] or r["created_at_ms"]})
    return out


def _last_error(con, e, node_id: str) -> str | None:
    r = con.execute("SELECT error FROM operation WHERE kind='env_install' AND json_extract(payload,'$.node_id')=?"
                    " AND json_extract(payload,'$.engine')=? AND json_extract(payload,'$.version')=?"
                    " ORDER BY created_at_ms DESC LIMIT 1", (node_id, e["engine"], e["version"])).fetchone()
    return r[0] if r else None


@router.get("/{engine}/{version}/image", include_in_schema=False)
def image(engine: Engine, version: str, request: Request, t: str = Query(min_length=16, max_length=64)):
    """Поток `docker save` образа source=build для агента узла, где образа нет (envimage). Без сессии: доступ —
    по токену из команды ENV_INSTALL, привязанному к образу окружения."""
    con = request.app.state.db
    e = con.execute("SELECT image, source FROM environment WHERE engine=? AND version=?", (engine, version)).fetchone()
    links = request.app.state.dispatcher.image_links
    if not e or e["source"] != "build" or links is None or links.image(t) != e["image"]:
        raise ApiError("forbidden", "ссылка на образ недействительна")
    if not local_image(e["image"]):
        raise ApiError("not_found", f"образа {e['image']} нет и на узле CP — соберите или загрузите его вручную")
    size = image_size(e["image"])
    # X-Image-Size — размер образа (≈ размер потока docker save): агент показывает процент копирования
    return StreamingResponse(save_stream(e["image"]), media_type="application/x-tar",
                             headers={"X-Image-Size": str(size)} if size else None)


@router.get("")
def list_engines(request: Request, _: Principal = require("viewer")) -> list[dict]:
    con = request.app.state.db
    return [_env_out(con, e) for e in con.execute("SELECT * FROM environment ORDER BY engine, version").fetchall()]


@router.get("/{engine}/{version}")
def get_engine(engine: Engine, version: str, request: Request, _: Principal = require("viewer")) -> dict:
    con = request.app.state.db
    e = con.execute("SELECT * FROM environment WHERE engine=? AND version=?", (engine, version)).fetchone()
    if not e:
        raise ApiError("not_found", "окружение не найдено")
    return _env_out(con, e)


@router.delete("/{engine}/{version}", status_code=204)
def forget(engine: Engine, version: str, request: Request, _: Principal = require("admin")) -> Response:
    """Убрать запись окружения из каталога: только не установленное ни на один узел и без моделей."""
    con = request.app.state.db
    e = con.execute("SELECT * FROM environment WHERE engine=? AND version=?", (engine, version)).fetchone()
    if not e:
        raise ApiError("not_found", "окружение не найдено")
    used = [r[0] for r in con.execute("SELECT name FROM model WHERE env_key=? ORDER BY name", (e["key"],))]
    if used:
        raise ApiError("conflict", "на окружении есть модели", {"models": used})
    # строки failed (установка не удалась — образа на узле нет) удалению из списка не мешают
    if con.execute("SELECT 1 FROM environment_node WHERE env_id=? AND status!='failed'", (e["id"],)).fetchone():
        raise ApiError("conflict", "окружение установлено на узлах — сначала «Удалить»")
    with tx(con):
        con.execute("DELETE FROM environment_node WHERE env_id=?", (e["id"],))
        con.execute("DELETE FROM environment WHERE id=?", (e["id"],))
    return Response(status_code=204)


@router.post("/{engine}/{version}/install", status_code=202)
def install(engine: Engine, version: str, body: EnvInstallRequest, request: Request,
            _: Principal = require("admin")) -> dict:
    """Агент: pull (source=pull) или проверка наличия локального образа (source=build), сверка digest,
    verify (vllm --version). Для нескольких узлов — по операции на узел, возвращается первая."""
    con = request.app.state.db
    # до записи «installing»: после отказа статус некому вернуть
    online = {n["id"] for n in con.execute("SELECT id FROM node WHERE status='online' AND revoked=0")}
    missing = [n for n in body.node_ids if n not in online]
    if missing:
        raise ApiError("conflict", "узлы не онлайн", {"node_ids": missing})
    e = con.execute("SELECT * FROM environment WHERE engine=? AND version=?", (engine, version)).fetchone()
    with tx(con):
        if not e:
            if not body.image:
                raise ApiError("bad_request", "для нового окружения нужен image")
            con.execute("INSERT INTO environment (id, key, engine, version, channel, status, image, source, build_ref)"
                        " VALUES (?,?,?,?,?,?,?,?,?)",
                        (f"env-{engine}-{version}", f"{engine}:{version}", engine, version, body.channel or "stable",
                         "installing", body.image, body.source, body.build_ref))
        else:
            con.execute("UPDATE environment SET status='installing', image=coalesce(?, image) WHERE id=?",
                        (body.image, e["id"]))
    e = con.execute("SELECT * FROM environment WHERE engine=? AND version=?", (engine, version)).fetchone()
    ops = [submit_and_flush(request.app.state.dispatcher, "env_install", n,
                            {"engine": engine, "version": version, "image": e["image"], "source": e["source"],
                             "expected_digest": body.expected_digest or "", "force": body.force})
           for n in body.node_ids]
    return get_op(con, ops[0])


class EnvUninstallRequest(BaseModel):
    node_ids: list[str] | None = Field(default=None, max_length=2)
    force: bool = False


@router.delete("/{engine}/{version}/uninstall", status_code=202)
def uninstall(engine: Engine, version: str, request: Request, body: EnvUninstallRequest | None = None,
              _: Principal = require("admin")) -> dict:
    """Удалить образ окружения с узлов. Есть модели на этом окружении (любой статус) → 409: сначала переведите их
    на другую версию или удалите. Узел офлайн → 409 (force — пропустить офлайн-узлы, запись снимется)."""
    con = request.app.state.db
    body = body or EnvUninstallRequest()
    e = con.execute("SELECT * FROM environment WHERE engine=? AND version=?", (engine, version)).fetchone()
    if not e:
        raise ApiError("not_found", "окружение не найдено")
    used = [r[0] for r in con.execute("SELECT name FROM model WHERE env_key=? ORDER BY name", (e["key"],))]
    if used:
        raise ApiError("conflict", "на окружении есть модели — смените им версию движка или удалите их",
                       {"models": used})
    installed = [r[0] for r in con.execute("SELECT node_id FROM environment_node WHERE env_id=?", (e["id"],))]
    targets = [n for n in installed if body.node_ids is None or n in body.node_ids]
    online = {n["id"] for n in con.execute("SELECT id FROM node WHERE status='online' AND revoked=0")}
    live = {n["id"] for n in con.execute("SELECT id FROM node WHERE revoked=0")}
    offline = [n for n in targets if n not in online]
    # удалённый/отозванный узел (напр. ушедший в автономный режим) образ уже не вернёт — отметку снимаем без force
    if [n for n in offline if n in live] and not body.force:
        raise ApiError("conflict", "узлы не онлайн (force — снять отметку без удаления образа)", {"node_ids": offline})
    with tx(con):
        for n in offline:
            con.execute("DELETE FROM environment_node WHERE env_id=? AND node_id=?", (e["id"], n))
        for n in targets:
            if n in online:
                con.execute("UPDATE environment_node SET status='removing' WHERE env_id=? AND node_id=?", (e["id"], n))
        if not [n for n in targets if n in online]:
            oid = insert_op(con, "env_remove", {"engine": engine, "version": version, "node_id": None},
                            status="succeeded")
            _settle(con, e["id"])
    ops = [submit_and_flush(request.app.state.dispatcher, "env_remove", n,
                            {"engine": engine, "version": version, "image": e["image"]})
           for n in targets if n in online]
    return get_op(con, ops[0] if ops else oid)


def _settle(con, env_id: str) -> None:
    """Окружение ни на одном узле — снова «создано» (можно установить заново)."""
    if not con.execute("SELECT 1 FROM environment_node WHERE env_id=?", (env_id,)).fetchone():
        con.execute("UPDATE environment SET status='created' WHERE id=?", (env_id,))
