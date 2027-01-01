"""/nodes и /pair — реестр узлов и pairing (ADR-000 B3, ADR-001 §5/§8).

pairing_code: 24 символа, TTL settings.pairing_ttl_s, одноразовый; в БД — только sha256.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import uuid

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from ..auth import Principal, require
from ..db import now_ms, setting, tx
from ..errors import ApiError
from ..history import NODE_INTS, node_queries, range_buckets
from ._common import client_ip, compact, db
from .operations import get_op, insert_op, open_operation

router = APIRouter(tags=["nodes"])
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # без 0/O/1/I — код вводят руками


def _sha(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _proof(code_sha: str, who: str, *fields: str) -> str:
    """Подпись сопряжения: HMAC на коде, который администратор перенёс с одного узла на другой руками. Сам код по сети
    не идёт (сопряжение — по HTTP прямого линка), подменить ключ узла или корень кластера без него нельзя."""
    text = "\0".join(("dgx-pair-v1", who, *fields))
    return hmac.new(bytes.fromhex(code_sha), text.encode(), hashlib.sha256).hexdigest()


class NodeCreate(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")
    tags: list[str] = Field(default_factory=list, max_length=32)


class PairRequest(BaseModel):
    proof: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    pairing_code: str | None = Field(default=None, min_length=1, max_length=64)    # агенты до 0.4.3
    public_key_pem: str = Field(min_length=1, max_length=4096)
    hostname: str | None = Field(default=None, max_length=255)


def telemetry_out(t) -> dict | None:
    """Последняя телеметрия агента (gRPC) в именах openapi NodeTelemetry; None — агент ещё не присылал."""
    if t is None:
        return None
    return compact({
        "ts_ms": t.ts_ms or None, "gpu_utilization_percent": round(t.gpu_util_pct, 1),
        "gpu_temperature": t.gpu_temp_c or None, "soc_temperature": t.soc_temp_c or None,
        "memory_used": t.mem_used or None, "memory_total": t.mem_total or None, "swap_used": t.swap_used or None,
        "mem_used_unmanaged": t.mem_used_unmanaged or None, "env_overhead_pct": round(t.env_overhead_pct, 2),
        "disk_used": t.disk_used or None, "disk_total": t.disk_total or None,
        "nvme_temperature": t.nvme_temp_c or None, "power_usage": t.power_w or None,
        "power_limit": t.power_limit_w or None, "power_brake_reason": t.power_brake_reason or None,
        "cpu_utilization_percent": round(t.cpu_util_pct, 1), "load1": round(t.load1, 2),
    })


def agent_update_out(con: sqlite3.Connection, r: sqlite3.Row, hub, binary) -> dict | None:
    """Обновление агента узла: есть ли на CP другая версия, умеет ли агент её принять, идущая или неудавшаяся операция."""
    info = binary.info()
    if info is None or not r["agent_version"] or info.version == r["agent_version"]:
        return None
    can, note = hub.self_update(r["id"]) or (False, "узел не на связи")
    out: dict = {"version": info.version, "can": can,
                 "note": note or None}          # can=false без note — старый агент, который такой команды не знает
    op = con.execute("SELECT * FROM operation WHERE kind='agent_update' AND json_extract(payload,'$.node_id')=?"
                     " ORDER BY created_at_ms DESC, rowid DESC LIMIT 1", (r["id"],)).fetchone()
    if op and op["status"] in ("queued", "running"):
        res = json.loads(op["result"]) if op["result"] else {}
        out["running"] = {"operation_id": op["id"], "message": res.get("message"),
                          "progress_pct": res.get("progress_pct", 0)}
    elif op and op["status"] == "failed" and json.loads(op["payload"])["to"] == info.version:
        out["error"] = (op["error"] or "").removeprefix("unprocessable: ")
    return compact(out)


def _node(request: Request, con: sqlite3.Connection, r: sqlite3.Row, cp_node_id: str | None) -> dict:
    st = request.app.state
    return compact({**node_out(r, cp_node_id, st.hub.telemetry),
                    "agent_update": agent_update_out(con, r, st.hub, st.agent_binary)})


def node_out(r: sqlite3.Row, cp_node_id: str | None, telemetry: dict | None = None) -> dict:
    return compact({
        "id": r["id"], "name": r["name"], "address": r["address"], "status": r["status"],
        "last_seen_ms": r["last_seen_ms"],
        "paired_at_ms": r["paired_at_ms"], "agent_version": r["agent_version"],
        "gpu_capability": r["gpu_capability"], "driver_version": r["driver_version"],
        "mem_total_bytes": r["mem_total_bytes"], "is_cp": r["id"] == cp_node_id,
        "tags": json.loads(r["tags"]) if r["tags"] else [],
        "telemetry": telemetry_out((telemetry or {}).get(r["id"])) if r["status"] != "offline" else None,
    })


def _get_node(con: sqlite3.Connection, node_id: str) -> sqlite3.Row:
    r = con.execute("SELECT * FROM node WHERE id=? AND revoked=0", (node_id,)).fetchone()
    if not r:
        raise ApiError("not_found", "узел не найден")
    return r


@router.get("/nodes")
def list_nodes(request: Request, _: Principal = require("viewer")) -> list[dict]:
    con = db(request)
    cp = setting(con, "cp_node_id")
    return [_node(request, con, r, cp) for r in con.execute("SELECT * FROM node WHERE revoked=0 ORDER BY name")]


@router.post("/nodes", status_code=201)
def create_node(body: NodeCreate, request: Request, _: Principal = require("admin")) -> dict:
    con, ttl = db(request), request.app.state.settings.pairing_ttl_s
    node_id = str(uuid.uuid4())
    code = "".join(secrets.choice(_ALPHABET) for _ in range(24))
    expires = now_ms() + ttl * 1000
    try:
        with tx(con):
            con.execute("INSERT INTO node (id, name, pairing_code, pairing_expires_ms, tags) VALUES (?,?,?,?,?)",
                        (node_id, body.name, _sha(code), expires, json.dumps(body.tags)))
    except sqlite3.IntegrityError as e:
        raise ApiError("conflict", "узел с таким именем уже существует", {"name": body.name}) from e
    return {"node_id": node_id, "pairing_code": code, "expires_ms": expires}


@router.post("/nodes/{node_id}/repair", status_code=201)
def repair_node(node_id: str, request: Request, _: Principal = require("admin")) -> dict:
    """Новый pairing_code для того же узла (тот же id: окружения, веса, история остаются). Нужен, когда агент был
    выключен дольше срока leaf и сам переподключиться не может. Прежний leaf узла после этого не принимается."""
    con, ttl = db(request), request.app.state.settings.pairing_ttl_s
    r = _get_node(con, node_id)
    if r["revoked"]:
        raise ApiError("conflict", "узел удалён — добавьте его заново")
    if r["id"] == setting(con, "cp_node_id"):
        raise ApiError("conflict", "узел CP переподключается сам (агент на том же узле)")
    code = "".join(secrets.choice(_ALPHABET) for _ in range(24))
    expires = now_ms() + ttl * 1000
    with tx(con):
        con.execute("UPDATE node SET pairing_code=?, pairing_expires_ms=?, paired_at_ms=NULL, leaf_expires_ms=NULL,"
                    " status='offline' WHERE id=?", (_sha(code), expires, node_id))
    request.app.state.hub.disconnect(node_id)
    return {"node_id": node_id, "pairing_code": code, "expires_ms": expires}


@router.post("/nodes/{node_id}/agent/update", status_code=202)
def update_agent(node_id: str, request: Request, p: Principal = require("admin")) -> dict:
    """Отправить узлу версию агента, которая стоит рядом с CP. Агент проверяет её, перезапускается и, если новая
    версия за минуту не вышла на связь, возвращает прежнюю. Модели на узле не останавливаются."""
    con, st = db(request), request.app.state
    r = _get_node(con, node_id)
    info = st.agent_binary.info()
    if info is None:
        raise ApiError("unavailable", "рядом с менеджером нет файла агента (agent/dist/dgx-agent)")
    if info.version == r["agent_version"]:
        raise ApiError("conflict", "на узле уже эта версия агента", {"version": info.version})
    can = st.hub.self_update(node_id)
    if can is None:
        raise ApiError("conflict", "узел не на связи")
    if not can[0]:
        raise ApiError("conflict", "агент не может обновить себя: " + (can[1] or "эта версия агента ещё не умеет — "
                       "обновите её один раз вручную"))
    with tx(con):
        if busy := open_operation(con, node_id):
            raise ApiError("conflict", "агент уже обновляется" if busy[0] == "agent_update" else busy[1], {"kind": busy[0]})
        oid = st.dispatcher.submit("agent_update", node_id, {"from": r["agent_version"], "to": info.version,
                                                             "sha256": info.sha256, "size": info.size, "by": p.username})
    st.dispatcher.flush(node_id, oid)
    return get_op(con, oid)


@router.post("/pair", status_code=201)
def pair(body: PairRequest, request: Request) -> dict:
    st = request.app.state
    ip = client_ip(request)
    st.pair_limiter.check("pair", ip)
    con = st.db
    if body.proof:
        r = next((n for n in con.execute("SELECT * FROM node WHERE pairing_code IS NOT NULL").fetchall()
                  if hmac.compare_digest(_proof(n["pairing_code"], "agent", body.public_key_pem, body.hostname or ""),
                                         body.proof)), None)
    elif body.pairing_code:
        r = con.execute("SELECT * FROM node WHERE pairing_code=?", (_sha(body.pairing_code.strip().upper()),)).fetchone()
    else:
        raise ApiError("bad_request", "нужен proof")
    if r is not None and r["paired_at_ms"] is not None:
        raise ApiError("conflict", "pairing_code уже использован")
    if r is None or r["revoked"] or (r["pairing_expires_ms"] or 0) < now_ms():
        st.pair_limiter.fail("pair", ip)
        raise ApiError("unauthorized", "pairing_code неизвестен или истёк")
    pub = st.ca.load_agent_key(body.public_key_pem)
    cert_pem, not_after = st.ca.issue_leaf(r["id"], pub, st.settings.leaf_ttl_s)
    now = now_ms()
    with tx(con):
        cur = con.execute(
            "UPDATE node SET paired_at_ms=?, leaf_expires_ms=?, device_fingerprint=?"
            " WHERE id=? AND paired_at_ms IS NULL",
            (now, not_after, st.ca.fingerprint(pub), r["id"]))
        if cur.rowcount != 1:
            raise ApiError("conflict", "pairing_code уже использован")
    st.pair_limiter.reset("pair", ip)
    rotate_at = now + int((not_after - now) * 0.8)
    return {"node_id": r["id"], "cert_pem": cert_pem, "ca_pem": st.ca.ca_pem,
            "proof": _proof(r["pairing_code"], "cp", body.public_key_pem, r["id"], cert_pem, st.ca.ca_pem),
            "expires_ms": not_after, "rotate_at_ms": rotate_at}


@router.get("/nodes/{node_id}")
def get_node(node_id: str, request: Request, _: Principal = require("viewer")) -> dict:
    con = db(request)
    return _node(request, con, _get_node(con, node_id), setting(con, "cp_node_id"))


def prometheus(request: Request) -> str:
    url = request.app.state.settings.prometheus_url
    if not url:
        raise ApiError("unavailable", "Prometheus не настроен (DGX_PROMETHEUS_URL)")
    return url


@router.get("/nodes/{node_id}/history")
def node_history(node_id: str, request: Request, from_ms: int = Query(alias="from"),
                 to_ms: int | None = Query(None, alias="to"), step_seconds: int = Query(60, ge=10),
                 _: Principal = require("viewer")) -> list[dict]:
    """NodeTelemetryBucket[] из Prometheus (dgx_node_*), RT-8."""
    r = _get_node(db(request), node_id)
    return range_buckets(prometheus(request), node_queries(r["id"]), from_ms, to_ms or now_ms(), step_seconds,
                         NODE_INTS)


def purge_node(con: sqlite3.Connection, node_id: str) -> None:
    """Снимок узла, который больше не вернётся (отозван): инвентарь весов, окружения на нём, привязки моделей и
    незавершённые операции — ответить на них уже некому, а открытая операция не даёт обновить менеджер.
    Файлы на самом узле не трогаются — CP просто перестаёт их показывать («Удалить» туда всё равно не дойдёт).
    История (журнал запросов, переходов, алерты) остаётся. Вызывать внутри tx()."""
    for t in ("weights_entry", "weights_scan", "environment_node", "model_node"):
        con.execute(f"DELETE FROM {t} WHERE node_id=?", (node_id,))  # noqa: S608 — имена таблиц из кода
    con.execute("UPDATE model SET placement_node_id=NULL WHERE placement_node_id=?", (node_id,))
    con.execute("UPDATE model SET status='stopped', node_id=NULL, port=NULL, updated_at_ms=?"
                " WHERE node_id=?", (now_ms(), node_id))
    con.execute("UPDATE alert_event SET state='resolved', resolved_at_ms=? WHERE node_id=? AND state!='resolved'",
                (now_ms(), node_id))
    con.execute("UPDATE operation SET status='cancelled', error='узел удалён', finished_at_ms=?"
                " WHERE status IN ('queued','running') AND json_extract(payload,'$.node_id')=?", (now_ms(), node_id))
    con.execute("UPDATE environment SET status=CASE WHEN EXISTS (SELECT 1 FROM environment_node n WHERE"
                " n.env_id=environment.id AND n.status='installed') THEN 'ready' ELSE 'error' END WHERE status='installing'"
                " AND NOT EXISTS (SELECT 1 FROM operation o WHERE o.kind='env_install' AND o.status IN ('queued','running')"
                " AND json_extract(o.payload,'$.engine')=environment.engine"
                " AND json_extract(o.payload,'$.version')=environment.version)")
    for e in con.execute("SELECT id FROM environment WHERE status='ready'").fetchall():
        if not con.execute("SELECT 1 FROM environment_node WHERE env_id=?", (e["id"],)).fetchone():
            con.execute("UPDATE environment SET status='created' WHERE id=?", (e["id"],))


def purge_revoked_nodes(con: sqlite3.Connection) -> int:
    """При старте CP: остатки узлов, отозванных до появления purge_node (spark-2 после ухода в автономный режим)."""
    ids = [r[0] for r in con.execute("SELECT id FROM node WHERE revoked=1")]
    with tx(con):
        for n in ids:
            purge_node(con, n)
    return len(ids)


@router.delete("/nodes/{node_id}", status_code=202)
def delete_node(node_id: str, request: Request, _: Principal = require("admin")) -> dict:
    """drain + отзыв allowlist. Пока агентский канал не реализован, на узле нечего останавливать —
    операция завершается сразу; на Этапе 2 drain станет асинхронным (stop моделей → revoke)."""
    con = db(request)
    r = _get_node(con, node_id)
    if r["id"] == setting(con, "cp_node_id"):
        raise ApiError("conflict", "нельзя удалить узел, на котором работает CP")
    with tx(con):
        # имя освобождаем, чтобы узел можно было добавить заново под тем же именем
        con.execute("UPDATE node SET revoked=1, status='offline', pairing_code=NULL, name=? WHERE id=?",
                    (f"{r['name']}~revoked~{r['id'][:8]}", node_id))
        purge_node(con, node_id)
        oid = insert_op(con, "drain", {"node_id": node_id}, status="succeeded", result={"models_stopped": 0})
    request.app.state.hub.disconnect(node_id)          # отзыв allowlist рвёт живой поток агента
    return get_op(con, oid)
