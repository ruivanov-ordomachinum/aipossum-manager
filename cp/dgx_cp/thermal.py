"""Термо-политика узлов (NF-6, dev-plan Этап 5).

Уровень узла — худший из уровней датчиков GPU и SoC; у каждого датчика свои пороги из включённых alert_rule
(gpu_temp_c — правила GPU, soc_temp_c — правила SoC). Без правил: GPU 75/85 °C; SoC — горячая точка корпуса
(max зон ACPI, на GB10 на 8–10 °C выше GPU; аппаратный critical 104 °C) — critical 97, warning = critical − 5 (0019).
Раньше оба датчика сравнивались с минимумом по всем правилам — SoC (горячее ядро CPU при выгрузке на CPU)
упирался в порог warning GPU 75 °C.
- warning: на узел не размещаются новые модели (старт → 409 или другой узел);
- critical дольше settings.thermal_critical_hold_s: CP останавливает запущенные модели узла, кроме protected
  (их ждут клиенты; решение 2026-11-08 — модель клиентов не роняем). Shed — один раз за эпизод.
- обратно в ok — ниже порога warning на settings.thermal_hysteresis_c.
Перенос на второй узел (relocation_policy=migrate) — вместе со вторым узлом; пока shed = stop.
Сам нагрев виден алертами (alerts.py); здесь только действия.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from .db import now_ms, setting, tx

log = logging.getLogger("dgx_cp.thermal")
DEFAULT = {"gpu_temp_c": {"warning": 75.0, "critical": 85.0}, "soc_temp_c": {"critical": 97.0}}
SOC_WARN_BELOW_CRIT = 5.0
ACTIVE = ("queued", "loading", "serving")
LABEL = {"gpu_temp_c": "GPU", "soc_temp_c": "SoC"}


def thresholds(con: sqlite3.Connection) -> dict[str, dict[str, float]]:
    """{'gpu_temp_c': {'warning', 'critical'}, 'soc_temp_c': {...}} — минимальный порог включённых правил
    своей метрики; info не действует."""
    out = {m: dict(v) for m, v in DEFAULT.items()}
    rows = con.execute("SELECT metric, severity, min(threshold) FROM alert_rule WHERE enabled=1"
                       " AND metric IN ('gpu_temp_c','soc_temp_c') AND severity IN ('warning','critical')"
                       " GROUP BY metric, severity").fetchall()
    for metric, sev, t in rows:
        out[metric][sev] = float(t)
    soc = out["soc_temp_c"]
    soc.setdefault("warning", soc["critical"] - SOC_WARN_BELOW_CRIT)
    return out


def node_temp(t) -> float:
    return float(max(getattr(t, "gpu_temp_c", 0) or 0, getattr(t, "soc_temp_c", 0) or 0))


_RANK = {"ok": 0, "warning": 1, "critical": 2}


@dataclass
class NodeState:
    level: str = "ok"
    since_ms: int = 0
    temp_c: float = 0.0
    shed_done: bool = False
    shed: list[str] = field(default_factory=list)
    sensor: str = ""          # какой датчик задал уровень: GPU | SoC
    crit_c: float = 0.0       # порог critical этого датчика


class ThermalPolicy(threading.Thread):
    """stop(model_id, node_id, reason) — отправка stop агенту (в app: submit_and_flush диспетчера)."""

    def __init__(self, con: sqlite3.Connection, telemetry: dict, stop: Callable[[str, str, str], None],
                 period_s: float = 5.0):
        super().__init__(name="thermal", daemon=True)
        self.con, self.telemetry, self.stop_model, self.period = con, telemetry, stop, period_s
        self.state: dict[str, NodeState] = {}
        self.stop_event = threading.Event()

    def blocked(self, node_id: str) -> str | None:
        """Причина не размещать модели на узле или None."""
        st = self.state.get(node_id)
        if st and st.level != "ok":
            return f"узел перегрет ({getattr(st, 'sensor', '')} {st.temp_c:.0f} °C, {st.level})".replace("( ", "(")
        return None

    def tick(self, now: int | None = None) -> list[str]:
        """→ id моделей, которым отправлен stop на этом тике."""
        now = now or now_ms()
        thr = thresholds(self.con)
        hold_ms = int(float(setting(self.con, "thermal_critical_hold_s", "60") or 60) * 1000)
        hyst = float(setting(self.con, "thermal_hysteresis_c", "3") or 3)
        stopped: list[str] = []
        for node_id, t in list(self.telemetry.items()):
            st = self.state.setdefault(node_id, NodeState(since_ms=now))
            best = ("ok", 0.0, "", 0.0)
            for metric, th in thr.items():
                temp = float(getattr(t, metric, 0) or 0)
                if temp >= th["critical"]:
                    lv = "critical"
                elif temp >= th["warning"]:
                    lv = "warning"
                elif st.level != "ok" and temp >= th["warning"] - hyst:
                    lv = "warning"                   # гистерезис: не дёргаемся на границе
                else:
                    lv = "ok"
                # худший уровень; при равном — датчик, ближе всех к своему critical
                key = (_RANK[lv], temp - th["critical"])
                if key > (_RANK[best[0]], best[1] - best[3]) or not best[2]:
                    best = (lv, temp, LABEL[metric], th["critical"])
            level, st.temp_c, st.sensor, st.crit_c = best
            if level != st.level:
                log.warning("узел %s: термо %s → %s (%s %.0f °C; пороги %s)", node_id, st.level, level, st.sensor,
                            st.temp_c, thr)
                st.level, st.since_ms = level, now
                if level != "critical":
                    st.shed_done = False
            if level == "critical" and not st.shed_done and now - st.since_ms >= hold_ms:
                st.shed_done = True
                st.shed = self._shed(node_id, f"{st.sensor} {st.temp_c:.0f}", st.crit_c)
                stopped += st.shed
        return stopped

    def _shed(self, node_id: str, temp: str, crit: float) -> list[str]:
        with tx(self.con):
            rows = self.con.execute(
                f"SELECT id, name FROM model WHERE node_id=? AND protected=0 AND status IN {ACTIVE}",  # noqa: S608
                (node_id,)).fetchall()
            spared = [r[0] for r in self.con.execute(
                f"SELECT name FROM model WHERE node_id=? AND protected=1 AND status IN {ACTIVE}", (node_id,))]  # noqa: S608
        reason = f"термо-политика: {temp} °C ≥ {crit:.0f} °C"
        for r in rows:
            try:
                self.stop_model(r["id"], node_id, reason)
                log.warning("%s — стоп модели %s на узле %s", reason, r["name"], node_id)
            except Exception:  # noqa: BLE001
                log.exception("термо-политика: стоп %s не отправлен", r["name"])
        if spared:
            log.warning("%s — защищённые модели оставлены: %s", reason, ", ".join(spared))
        return [r["id"] for r in rows]

    def run(self) -> None:
        while not self.stop_event.wait(self.period):
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                log.exception("thermal tick failed")
