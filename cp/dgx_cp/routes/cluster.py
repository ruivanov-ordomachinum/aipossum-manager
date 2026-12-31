"""/cluster, /cluster/history — агрегаты кластера для обзора (RT-3, openapi B15)."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from ..auth import Principal, require
from ..db import now_ms, setting
from ..errors import ApiError
from ..history import CLUSTER_INTS, CLUSTER_MODEL_QUERIES, CLUSTER_QUERIES, instant, range_buckets, split_buckets
from ._common import compact, db
from .nodes import prometheus

router = APIRouter(prefix="/cluster", tags=["cluster"])


@router.get("")
def cluster(request: Request, _: Principal = require("viewer")) -> dict:
    """Сейчас: узлы и модели из реестра, нагрузка и температура из последней телеметрии агентов,
    TTFT/cache — из Prometheus (если доступен)."""
    con, tel = db(request), request.app.state.hub.telemetry
    nodes = con.execute("SELECT id, status FROM node WHERE revoked=0 AND paired_at_ms IS NOT NULL").fetchall()
    live = [tel[n["id"]] for n in nodes if n["status"] != "offline" and n["id"] in tel]
    out = {
        "cluster_id": setting(con, "cluster_id", "dgx-cluster-1"),
        "nodes_total": len(nodes),
        "nodes_online": sum(n["status"] == "online" for n in nodes),
        "models_serving": con.execute("SELECT count(*) FROM model WHERE status='serving'").fetchone()[0],
        "models_active": con.execute("SELECT count(*) FROM model WHERE status IN ('queued','loading','serving')")
                                .fetchone()[0],
        "alerts_active": con.execute("SELECT count(*) FROM alert_event WHERE state='active'").fetchone()[0],
    }
    if live:
        out |= {
            "mem_used": sum(t.mem_used for t in live), "mem_total": sum(t.mem_total for t in live),
            "gpu_util_avg": round(sum(t.gpu_util_pct for t in live) / len(live), 1),
            "cpu_util_avg": round(sum(t.cpu_util_pct for t in live) / len(live), 1),
            "power_w": sum(t.power_w for t in live) or None,
            "temp_max_c": max(max(t.gpu_temp_c, t.soc_temp_c) for t in live) or None,
            "disk_used": sum(t.disk_used for t in live), "disk_total": sum(t.disk_total for t in live),
        }
    url = request.app.state.settings.prometheus_url
    if url:
        try:
            out |= instant(url, CLUSTER_MODEL_QUERIES)
        except ApiError:
            pass                        # обзор работает и без Prometheus — без TTFT/cache
    out["ts_ms"] = now_ms()
    return compact(out)


@router.get("/history")
def cluster_history(request: Request, from_ms: int = Query(alias="from"), to_ms: int | None = Query(None, alias="to"),
                    step_seconds: int = Query(60, ge=10), _: Principal = require("viewer")) -> list[dict]:
    """ClusterBucket[] (+ tokens_per_sec) из Prometheus."""
    return range_buckets(prometheus(request), CLUSTER_QUERIES, from_ms, to_ms or now_ms(), step_seconds,
                         CLUSTER_INTS)


@router.get("/history/split")
def cluster_history_split(request: Request, metric: str = Query(..., pattern="^(gpu|cpu|mem|temp|power|tps)$"),
                          from_ms: int = Query(alias="from"), to_ms: int | None = Query(None, alias="to"),
                          step_seconds: int = Query(60, ge=10), _: Principal = require("viewer")) -> dict:
    """График нагрузки по линии на узел (gpu|cpu|mem|temp|power) или на модель@узел (tps) + линия кластера
    «_total» (среднее GPU/CPU, сумма памяти/питания/ток/с; у температуры нет). Порядок рядов — по имени узла,
    затем модели: цвет в UI держится за сущность, а не за место в ответе."""
    series, buckets = split_buckets(prometheus(request), metric, from_ms, to_ms or now_ms(), step_seconds)
    con = db(request)
    nodes = {r["id"]: r["name"] for r in con.execute("SELECT id, name FROM node")}
    models = {r["id"]: r["display_name"] or r["name"] for r in con.execute("SELECT id, name, display_name FROM model")}
    for x in series:
        x["node"] = nodes.get(x["node_id"], x["node_id"][:8] or "?")
        if "model_id" in x:
            x["model"] = models.get(x["model_id"], x["model_id"][:8] or "?")
    series.sort(key=lambda x: (x.get("model", ""), x["node"]))
    return {"metric": metric, "series": series, "buckets": buckets}
