"""/operations — асинхронные операции (B13)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from ..auth import ROLES, Principal, require
from ..db import now_ms
from ..errors import ApiError
from ._common import compact, db

router = APIRouter(prefix="/operations", tags=["ops"])
# операции, в которых лежит содержимое страниц с более высокой ролью: лог контейнера, сеть узла
KIND_ROLE = {"logs": "operator", "net": "admin"}


def _hidden(p: Principal) -> list[str]:
    return [k for k, role in KIND_ROLE.items() if ROLES.index(p.role) < ROLES.index(role)]


def op_out(r: sqlite3.Row) -> dict:
    d = dict(r)
    for k in ("payload", "result"):
        d[k] = json.loads(d[k]) if d[k] else None
    return compact(d)


def insert_op(con: sqlite3.Connection, kind: str, payload: dict, status: str = "queued",
              result: dict | None = None) -> str:
    """Вызывать внутри tx()."""
    oid, now = str(uuid.uuid4()), now_ms()
    done = status in ("succeeded", "failed", "cancelled")
    con.execute(
        "INSERT INTO operation (id, kind, status, payload, result, created_at_ms, started_at_ms, finished_at_ms)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (oid, kind, status, json.dumps(payload), json.dumps(result) if result is not None else None,
         now, now if status != "queued" else None, now if done else None),
    )
    return oid


def get_op(con: sqlite3.Connection, oid: str) -> dict:
    r = con.execute("SELECT * FROM operation WHERE id=?", (oid,)).fetchone()
    if not r:
        raise ApiError("not_found", "операция не найдена")
    return op_out(r)


KIND_NAME = {"start": "запуск модели", "stop": "остановка модели", "env_install": "установка движка",
             "env_remove": "удаление движка", "weights_fetch": "загрузка весов", "weights_delete": "удаление весов",
             "agent_update": "обновление агента"}


def open_operation(con: sqlite3.Connection, node_id: str | None = None) -> tuple[str, str] | None:
    """Незавершённая операция, которую нельзя прерывать обновлением (на узле или на любом) → (kind, текст отказа).
    Короткие команды (logs, net, weights_scan) не мешают: CP повторит их после переподключения агента."""
    r = con.execute("SELECT o.kind, o.created_at_ms, n.name AS node, m.name AS model FROM operation o"
                    " LEFT JOIN node n ON n.id=json_extract(o.payload,'$.node_id')"
                    " LEFT JOIN model m ON m.id=json_extract(o.payload,'$.model_id')"
                    " WHERE o.status IN ('queued','running') AND o.kind NOT IN ('logs','net','weights_scan')"
                    " AND (? IS NULL OR json_extract(o.payload,'$.node_id')=?) ORDER BY o.created_at_ms LIMIT 1",
                    (node_id, node_id)).fetchone()
    if not r:
        return None
    since = datetime.fromtimestamp(r["created_at_ms"] / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")
    what = KIND_NAME.get(r["kind"], r["kind"]) + (f" {r['model']}" if r["model"] else "")
    return r["kind"], (f"идёт другая операция: {what}" + (f" на {r['node']}" if r["node"] else "")
                       + f", с {since} — дождитесь её конца")


@router.get("")
def list_operations(request: Request,
                    status: Literal["queued", "running", "succeeded", "failed", "cancelled"] | None = None,
                    limit: int = Query(100, ge=1, le=1000),
                    p: Principal = require("viewer")) -> list[dict]:
    hide = _hidden(p)
    rows = db(request).execute(
        f"SELECT * FROM operation WHERE kind NOT IN ({','.join('?' * len(hide))}) AND (? IS NULL OR status=?)"  # noqa: S608
        " ORDER BY created_at_ms DESC LIMIT ?", (*hide, status, status, limit)).fetchall()
    return [op_out(r) for r in rows]


class CancelRequest(BaseModel):
    reason: str = Field(default="по запросу администратора", max_length=200)


@router.post("/{operation_id}/cancel")
def cancel_operation(operation_id: str, request: Request, body: CancelRequest | None = None,
                     p: Principal = require("admin")) -> dict:
    """Прервать установку окружения или скачивание весов (зависло, не тот образ…)."""
    reason = (body.reason if body else CancelRequest().reason) + f" ({p.username})"
    request.app.state.dispatcher.cancel(operation_id, reason)
    return get_op(db(request), operation_id)


@router.get("/{operation_id}")
def get_operation(operation_id: str, request: Request, p: Principal = require("viewer")) -> dict:
    op = get_op(db(request), operation_id)
    if op["kind"] in _hidden(p):
        raise ApiError("not_found", "операция не найдена")
    return op
