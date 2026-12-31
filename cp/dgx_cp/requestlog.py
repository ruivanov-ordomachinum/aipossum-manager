"""Журнал запросов (B15, ADR-001 §3): callback в LiteLLM (litellm_dgx_log.py) пишет JSONL в data_dir/gateway-log,
CP раз в period_s забирает файлы в model_request и чистит записи старше 7 дней.

Забор без гонок с писателем: файл, переименованный на прошлом тике (requests.jsonl.pending), читается целиком и
удаляется, затем текущий переименовывается в .pending. Callback открывает файл на каждую запись, поэтому через
тик в .pending уже никто не пишет. Повтор после сбоя безопасен: request_id — первичный ключ (INSERT OR IGNORE).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from pathlib import Path

from .db import now_ms, tx

log = logging.getLogger("dgx_cp.requestlog")
CURRENT, PENDING = "requests.jsonl", "requests.jsonl.pending"
RETENTION_MS = 7 * 24 * 3600 * 1000


def _names(con: sqlite3.Connection) -> dict[str, str]:
    """Имя в шлюзе (slug или алиас) → model_id: у ошибок до выбора deployment есть только model_group."""
    out: dict[str, str] = {}
    for r in con.execute("SELECT g.name, g.model_id, m.aliases FROM gateway_model g JOIN model m ON m.id=g.model_id"):
        for n in (r["name"], *json.loads(r["aliases"] or "[]")):
            out.setdefault(n, r["model_id"])
    for r in con.execute("SELECT alias, targets FROM gateway_route"):      # маршрут — к первой цели (ошибка до выбора)
        first = next(iter(json.loads(r["targets"])), None)
        if first and first["name"] in out:
            out.setdefault(r["alias"], out[first["name"]])
    return out


def _row(rec: dict, known: set[str], names: dict[str, str]) -> tuple | None:
    mid = str(rec.get("deployment") or "").split(":", 1)[0]
    if mid not in known:
        mid = names.get(str(rec.get("model_group") or ""), "")
    if mid not in known or not rec.get("id") or not rec.get("ts"):
        return None

    def ms(v):
        return None if v is None else max(0, round(float(v) * 1000))
    ttft, lat = ms(rec.get("ttft_s")), ms(rec.get("latency_s"))
    if ttft is not None and lat is not None and ttft >= lat:
        ttft = None          # без стрима LiteLLM ставит completionStartTime = endTime: это не TTFT
    def s(k, n=200):
        v = rec.get(k)
        return str(v)[:n] if v not in (None, "") else None
    return (ms(rec["ts"]), str(rec["id"]), mid, int(rec.get("tokens_in") or 0), int(rec.get("tokens_out") or 0),
            ttft, lat, "ok" if rec.get("ok") else "abort",
            s("key_alias", 100), s("key_hash", 64), s("team", 100), s("client_ip", 45), s("error"))


def ingest(con: sqlite3.Connection, log_dir: Path) -> int:
    """→ число новых записей."""
    pending, current = log_dir / PENDING, log_dir / CURRENT
    added = 0
    if pending.exists():
        rows = []
        with tx(con):
            known = {r[0] for r in con.execute("SELECT id FROM model")}
            names = _names(con)
            for line in pending.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    r = _row(json.loads(line), known, names)
                except (ValueError, TypeError, AttributeError):
                    r = None
                if r:
                    rows.append(r)
            before = con.total_changes
            con.executemany("INSERT OR IGNORE INTO model_request (ts_ms, request_id, model_id, tokens_in, tokens_out,"
                            " ttft_ms, latency_ms, status, key_alias, key_hash, team, client_ip, error)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            added = con.total_changes - before
        pending.unlink()
    if current.exists():
        current.replace(pending)
    return added


def prune(con: sqlite3.Connection) -> int:
    with tx(con):
        return con.execute("DELETE FROM model_request WHERE ts_ms < ?", (now_ms() - RETENTION_MS,)).rowcount


class RequestLog(threading.Thread):
    def __init__(self, con: sqlite3.Connection, log_dir: Path, period_s: float = 5.0):
        super().__init__(name="requestlog", daemon=True)
        self.con, self.dir, self.period = con, log_dir, period_s
        self.stop_event = threading.Event()
        self._ticks = 0

    def tick(self) -> int:
        n = ingest(self.con, self.dir)
        if self._ticks % 720 == 0:           # раз в час при period 5 с
            prune(self.con)
        self._ticks += 1
        return n

    def run(self) -> None:
        while not self.stop_event.wait(self.period):
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                log.exception("request log tick failed")
