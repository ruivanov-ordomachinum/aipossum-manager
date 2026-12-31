"""/alerts — пороги (alert_rule) и события (alert_event), dev-plan Этап 4. Правила Prometheus пересобираются
Prometheus-reconciler'ом из alert_rule на следующем тике (≤ 15 с) — отдельного «применить» нет."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field

from ..alerts import METRICS, event_out, rule_out
from ..auth import Principal, require
from ..db import now_ms, tx
from ..errors import ApiError
from ._common import db

router = APIRouter(prefix="/alerts", tags=["alerts"])
Severity = Literal["info", "warning", "critical"]
Scope = Literal["node", "model", "cluster"]
State = Literal["active", "acknowledged", "resolved", "open"]


class RuleIn(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    severity: Severity
    metric: str
    threshold: float
    scope: Scope = "cluster"
    enabled: bool = True


class RulePatch(BaseModel):
    severity: Severity | None = None
    threshold: float | None = None
    scope: Scope | None = None
    enabled: bool | None = None


def _rule(con, rule_id: str):
    r = con.execute("SELECT * FROM alert_rule WHERE id=?", (rule_id,)).fetchone()
    if not r:
        raise ApiError("not_found", "правило не найдено")
    return r


@router.get("/rules")
def list_rules(request: Request, _: Principal = require("viewer")) -> list[dict]:
    return [rule_out(r) for r in db(request).execute("SELECT * FROM alert_rule ORDER BY metric, threshold")]


@router.post("/rules", status_code=201)
def create_rule(body: RuleIn, request: Request, _: Principal = require("admin")) -> dict:
    if body.metric not in METRICS:
        raise ApiError("bad_request", "неизвестная метрика", {"metrics": list(METRICS)})
    con = db(request)
    with tx(con):
        if con.execute("SELECT 1 FROM alert_rule WHERE id=?", (body.id,)).fetchone():
            raise ApiError("conflict", "правило с таким id уже есть")
        con.execute("INSERT INTO alert_rule (id, severity, metric, threshold, scope, enabled) VALUES (?,?,?,?,?,?)",
                    (body.id, body.severity, body.metric, body.threshold, body.scope, int(body.enabled)))
    return rule_out(_rule(con, body.id))


@router.patch("/rules/{rule_id}")
def patch_rule(rule_id: str, body: RulePatch, request: Request, _: Principal = require("admin")) -> dict:
    con = db(request)
    _rule(con, rule_id)
    sets = {k: (int(v) if isinstance(v, bool) else v) for k, v in body.model_dump(exclude_none=True).items()}
    if sets:
        with tx(con):
            con.execute(f"UPDATE alert_rule SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?",  # noqa: S608 — ключи из модели
                        (*sets.values(), rule_id))
    return rule_out(_rule(con, rule_id))


@router.delete("/rules/{rule_id}", status_code=204)
def delete_rule(rule_id: str, request: Request, _: Principal = require("admin")) -> Response:
    """Открытые события правила закрываются, история остаётся без ссылки на правило."""
    con = db(request)
    _rule(con, rule_id)
    with tx(con):
        con.execute("UPDATE alert_event SET state='resolved', resolved_at_ms=? WHERE rule_id=?"
                    " AND state IN ('active','acknowledged')", (now_ms(), rule_id))
        con.execute("UPDATE alert_event SET rule_id=NULL WHERE rule_id=?", (rule_id,))
        con.execute("DELETE FROM alert_rule WHERE id=?", (rule_id,))
    return Response(status_code=204)


@router.get("/events")
def list_events(request: Request, _: Principal = require("viewer"), state: State | None = None,
                severity: Severity | None = None, node_id: str | None = None, model_id: str | None = None,
                limit: int = Query(100, ge=1, le=1000)) -> list[dict]:
    """state=open — active + acknowledged."""
    where, args = [], []
    if state == "open":
        where.append("state IN ('active','acknowledged')")
    elif state:
        where.append("state=?")
        args.append(state)
    for col, v in (("severity", severity), ("node_id", node_id), ("model_id", model_id)):
        if v:
            where.append(f"{col}=?")
            args.append(v)
    sql = "SELECT * FROM alert_event" + (" WHERE " + " AND ".join(where) if where else "")  # noqa: S608 — столбцы фиксированы, значения через ?
    rows = db(request).execute(sql + " ORDER BY started_at_ms DESC LIMIT ?", (*args, limit))
    return [event_out(r) for r in rows]


@router.post("/events/{event_id}/ack")
def ack_event(event_id: str, request: Request, _: Principal = require("operator")) -> dict:
    con = db(request)
    with tx(con):
        r = con.execute("SELECT state FROM alert_event WHERE id=?", (event_id,)).fetchone()
        if not r:
            raise ApiError("not_found", "событие не найдено")
        if r["state"] != "active":
            raise ApiError("conflict", f"событие в состоянии {r['state']}, подтвердить можно только active")
        con.execute("UPDATE alert_event SET state='acknowledged', acked_at_ms=? WHERE id=?", (now_ms(), event_id))
    return event_out(con.execute("SELECT * FROM alert_event WHERE id=?", (event_id,)).fetchone())
