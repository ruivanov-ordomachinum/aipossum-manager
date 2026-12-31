"""Алерты (dev-plan Этап 4, observability-metrics.md §4): пороги в alert_rule → правила Prometheus → alert_event.

- render_alert_rules: каждое включённое правило реестра → правило alerting Prometheus с лейблами rule_id/severity;
  файл alerts.yml пишет Prometheus-reconciler (metrics.py) и делает reload при изменении.
- AlertWatcher: раз в period_s читает /api/v1/alerts; firing без открытого события → alert_event active;
  открытое событие, которое больше не firing → resolved. Ключ события — (rule_id, node_id, model_id).
  Внешние каналы (Alertmanager → почта/Telegram) — следующий шаг; UI читает alert_event.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import urllib.request
import uuid

from .db import now_ms, tx

log = logging.getLogger("dgx_cp.alerts")

# metric → (выражение с {t} = порог, for)
_EXPR = {
    "gpu_temp_c": ("dgx_node_gpu_temp_c >= {t}", {"warning": "5m", "critical": "1m", "info": "10m"}),
    "soc_temp_c": ("dgx_node_soc_temp_c >= {t} and dgx_node_soc_temp_c > 0", {"warning": "5m", "critical": "1m", "info": "10m"}),
    "ttft_p95_ms": ("dgx_model_ttft_p95_ms > {t}", "10m"),
    # NaN (запросов нет) сравнения не проходят — простаивающая модель не алертит
    "cache_hit_rate": ("dgx_model_cache_hit_rate < {t} and on (model_id) dgx_model_tokens_per_sec > 0", "15m"),
    "error_rate": ('sum by (model_id) (rate(vllm:request_success_total{{finished_reason="abort"}}[5m]))'
                   " / clamp_min(sum by (model_id) (rate(vllm:request_success_total[5m])), 1e-9) > {t}", "10m"),
    "node_offline_s": ("time() - dgx_node_last_seen_unix_seconds > {t}", "0m"),
}
METRICS = tuple(_EXPR)


def render_alert_rules(con: sqlite3.Connection) -> dict:
    rules = []
    for r in con.execute("SELECT * FROM alert_rule WHERE enabled=1 ORDER BY id"):
        if r["metric"] not in _EXPR:
            continue
        expr, dur = _EXPR[r["metric"]]
        dur = dur[r["severity"]] if isinstance(dur, dict) else dur
        rules.append({"alert": r["id"], "expr": expr.format(t=repr(float(r["threshold"]))), "for": dur,
                      "labels": {"rule_id": r["id"], "severity": r["severity"], "metric": r["metric"],
                                 "threshold": str(r["threshold"])}})
    return {"groups": [{"name": "dgx-alerts", "interval": "15s", "rules": rules}]}


def rule_out(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "severity": r["severity"], "metric": r["metric"], "threshold": r["threshold"],
            "scope": r["scope"], "enabled": bool(r["enabled"])}


def event_out(r: sqlite3.Row) -> dict:
    out = {k: r[k] for k in ("id", "rule_id", "severity", "state", "metric", "value", "threshold", "node_id", "model_id",
                             "started_at_ms", "acked_at_ms", "resolved_at_ms")}
    return {k: v for k, v in out.items() if v is not None}


def fetch_alerts(prometheus_url: str, timeout: float = 5) -> list[dict]:
    with urllib.request.urlopen(prometheus_url.rstrip("/") + "/api/v1/alerts", timeout=timeout) as r:  # noqa: S310
        return json.load(r)["data"]["alerts"]


def sync_events(con: sqlite3.Connection, alerts: list[dict]) -> tuple[int, int]:
    """→ (открыто, закрыто). Только firing; pending ещё не событие."""
    opened = closed = 0
    now = now_ms()
    with tx(con):
        # ключ — как он будет записан в alert_event: неизвестный узел/модель (FK) → NULL, иначе тик за тиком
        # такое событие закрывалось бы и открывалось заново
        known_nodes = {r[0] for r in con.execute("SELECT id FROM node")}
        known_models = {r[0] for r in con.execute("SELECT id FROM model")}
        firing: dict[tuple, dict] = {}
        for a in alerts:
            lb = a.get("labels", {})
            if a.get("state") != "firing" or "rule_id" not in lb:
                continue
            n, m = lb.get("node_id"), lb.get("model_id")
            firing[(lb["rule_id"], n if n in known_nodes else None, m if m in known_models else None)] = a
        rules = {r["id"]: r for r in con.execute("SELECT * FROM alert_rule")}
        open_ev = {(e["rule_id"], e["node_id"], e["model_id"]): e for e in con.execute(
            "SELECT * FROM alert_event WHERE state IN ('active','acknowledged')")}
        for key, a in firing.items():
            if key in open_ev or key[0] not in rules:
                continue
            rule = rules[key[0]]
            try:
                value = float(a.get("value", "nan"))
            except ValueError:
                value = float("nan")
            con.execute("INSERT INTO alert_event (id, rule_id, severity, state, metric, value, threshold, node_id,"
                        " model_id, started_at_ms) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (str(uuid.uuid4()), rule["id"], rule["severity"], "active", rule["metric"],
                         value if value == value else rule["threshold"], rule["threshold"],
                         key[1], key[2], now))
            opened += 1
        for key, e in open_ev.items():
            if key not in firing:
                con.execute("UPDATE alert_event SET state='resolved', resolved_at_ms=? WHERE id=?", (now, e["id"]))
                closed += 1
    return opened, closed


class AlertWatcher(threading.Thread):
    def __init__(self, con: sqlite3.Connection, prometheus_url: str, period_s: float = 15.0, fetch=fetch_alerts):
        super().__init__(name="alerts", daemon=True)
        self.con, self.url, self.period, self.fetch = con, prometheus_url, period_s, fetch
        self.stop_event = threading.Event()

    def tick(self) -> tuple[int, int]:
        o, c = sync_events(self.con, self.fetch(self.url))
        if o or c:
            log.info("alerts: открыто %d, закрыто %d", o, c)
        return o, c

    def run(self) -> None:
        while not self.stop_event.wait(self.period):
            try:
                self.tick()
            except OSError:
                pass                     # Prometheus ещё поднимается / перезапускается
            except Exception:  # noqa: BLE001
                log.exception("alerts tick failed")
