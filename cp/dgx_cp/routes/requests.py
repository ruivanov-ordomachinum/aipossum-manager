"""Общий журнал запросов через шлюз (B15): все модели, фильтры по модели/ключу/статусу/времени, постранично.

Источник — model_request (callback LiteLLM → requestlog.py, хранится 7 дней). Ключ показывается как в UI LiteLLM:
алиас, иначе начало хеша; сам ключ в журнал не попадает.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query, Request

from ..auth import Principal, require
from ..db import now_ms
from ..errors import ApiError
from ._common import compact

router = APIRouter(prefix="/requests", tags=["models"])
KEY = "COALESCE(r.key_alias, substr(r.key_hash, 1, 12))"


@router.get("")
def list_requests(request: Request, model_id: str | None = None, key: str | None = None,
                  status: Literal["ok", "abort"] | None = None,
                  from_ms: int | None = Query(None, alias="from"), to_ms: int | None = Query(None, alias="to"),
                  before: int | None = Query(None, description="ts_ms последней записи прошлой страницы"),
                  limit: int = Query(100, ge=1, le=500), _: Principal = require("viewer")) -> dict:
    """Новые первыми. keys/summary — по всему окну (без учёта before и limit), для фильтров и шапки."""
    con = request.app.state.db
    to_ms = to_ms or now_ms()
    from_ms = from_ms if from_ms is not None else to_ms - 7 * 24 * 3600 * 1000
    if from_ms > to_ms:
        raise ApiError("bad_request", "from позже to")
    where, args = ["r.ts_ms BETWEEN ? AND ?"], [from_ms, to_ms]
    if model_id:
        where.append("r.model_id = ?")
        args.append(model_id)
    if key:
        where.append(f"{KEY} = ?")
        args.append(key)
    base = " AND ".join(where)
    summary = con.execute(
        # SQL только из константных фрагментов, значения — параметрами
        "SELECT count(*) n, sum(r.status='abort') errors, sum(r.tokens_in) tokens_in, sum(r.tokens_out) tokens_out"  # noqa: S608
        f" FROM model_request r WHERE {base}", args).fetchone()
    keys = [{"key": k["k"], "n": k["n"]} for k in con.execute(
        f"SELECT {KEY} k, count(*) n FROM model_request r WHERE {base} AND {KEY} IS NOT NULL"  # noqa: S608
        " GROUP BY k ORDER BY n DESC LIMIT 50", args)]
    page, pargs = base, list(args)
    if status:
        page += " AND r.status = ?"
        pargs.append(status)
    if before is not None:
        page += " AND r.ts_ms < ?"
        pargs.append(before)
    rows = con.execute(
        f"SELECT r.*, {KEY} key, COALESCE(m.display_name, m.name) model_name"  # noqa: S608
        " FROM model_request r LEFT JOIN model m ON m.id = r.model_id"
        f" WHERE {page} ORDER BY r.ts_ms DESC, r.request_id LIMIT ?", (*pargs, limit + 1)).fetchall()
    items = [compact({k: r[k] for k in r.keys() if k not in ("key_alias", "key_hash")}) for r in rows[:limit]]
    return {"items": items, "next_before": items[-1]["ts_ms"] if len(rows) > limit else None,
            "summary": {"requests": summary["n"], "errors": summary["errors"] or 0,
                        "tokens_in": summary["tokens_in"] or 0, "tokens_out": summary["tokens_out"] or 0},
            "keys": keys}
