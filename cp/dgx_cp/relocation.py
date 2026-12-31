"""Потеря узла и перенос моделей (RT-5, ADR-001 §11, dev-plan Этап 5).

- Узел offline (нет heartbeat heartbeat_offline_s) → его активные модели → needs_relocation (node_id/port
  сохраняются: где была и какой порт держит старый контейнер).
  Только если узел пропал при работающем CP (last_seen после старта CP) или не вернулся за startup_grace_s после
  старта: перезапуск самого CP/выкладка не должны гонять модели.
- needs_relocation: relocation_policy=stop → stopped; migrate → размещение как при старте (онлайн, fit, не
  перегрет; вернувшийся исходный узел тоже кандидат — агент подхватит живой контейнер). Нет места — ждём, повтор
  каждый тик.
- Старый контейнер на вернувшемся узле, когда модель уже работает на другом, гасит Dispatcher.reconcile (stray stop).
Шлюз адресует модели по адресу их узла (node.address из gRPC-соединения агента, nodeaddr.py).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable

from .db import now_ms, tx
from .errors import ApiError
from .models import ACTIVE, transition

log = logging.getLogger("dgx_cp.relocation")


class Relocator(threading.Thread):
    """start(model_row, reason) — размещение и старт (routes.models.start_model с app.state)."""

    def __init__(self, con: sqlite3.Connection, start: Callable[[sqlite3.Row, str], dict], period_s: float = 5.0,
                 startup_grace_s: float = 120.0, started_ms: int | None = None):
        super().__init__(name="relocation", daemon=True)
        self.con, self.start_fn, self.period, self.grace_ms = con, start, period_s, int(startup_grace_s * 1000)
        self.started_ms = started_ms or now_ms()
        self.stop_event = threading.Event()
        self._last_err: dict[str, str] = {}

    def mark_lost(self, now: int) -> list[str]:
        out: list[str] = []
        with tx(self.con):
            nodes = self.con.execute("SELECT id, name, last_seen_ms FROM node WHERE status='offline'"
                                     # агент перезапускается на новую версию (или возвращается на прежнюю): модели на
                                     # узле работают, переносить их не надо. Операция живёт не дольше 3 минут
                                     " AND id NOT IN (SELECT json_extract(payload,'$.node_id') FROM operation"
                                     " WHERE kind='agent_update' AND status IN ('queued','running'))").fetchall()
            for n in nodes:
                seen = n["last_seen_ms"] or 0
                if seen < self.started_ms and now - self.started_ms < self.grace_ms:
                    continue                     # CP только поднялся — даём агенту переподключиться
                for m in self.con.execute(f"SELECT id, status FROM model WHERE node_id=? AND status IN {ACTIVE}",  # noqa: S608
                                          (n["id"],)).fetchall():
                    if m["status"] != "serving":
                        # узел пропал во время загрузки (операцию start не отменяем: если узел вернётся и контейнер
                        # поднимется, Dispatcher.on_ack вернёт модель на этот узел)
                        # узел пропал во время загрузки — возможно, его и уронила эта модель (память): переносить
                        # её на другой узел опасно, ошибка — пусть решит человек (2026-11-14, ds41-coder на spark-2)
                        transition(self.con, m["id"], "error", f"узел {n['name']} пропал во время загрузки модели"
                                   " — не переносим: проверьте память и размер весов, затем запустите вручную",
                                   node_id=None, port=None,
                                   error_message=f"узел {n['name']} пропал во время загрузки (возможно, не хватило памяти)")
                        continue
                    transition(self.con, m["id"], "needs_relocation", f"узел {n['name']} без связи")
                    out.append(m["id"])
        return out

    def relocate(self) -> list[str]:
        moved: list[str] = []
        for m in self.con.execute("SELECT * FROM model WHERE status='needs_relocation'").fetchall():
            if m["relocation_policy"] == "stop":
                with tx(self.con):
                    transition(self.con, m["id"], "stopped", "узел потерян, relocation_policy=stop",
                               node_id=None, port=None)
                continue
            try:
                self.start_fn(m, "перенос")
                moved.append(m["id"])
                self._last_err.pop(m["id"], None)
            except ApiError as e:
                if self._last_err.get(m["id"]) != e.message:
                    log.warning("перенос %s пока невозможен: %s", m["name"], e.message)
                    self._last_err[m["id"]] = e.message
        return moved

    def tick(self, now: int | None = None) -> tuple[list[str], list[str]]:
        lost = self.mark_lost(now or now_ms())
        return lost, self.relocate()

    def run(self) -> None:
        while not self.stop_event.wait(self.period):
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                log.exception("relocation tick failed")

