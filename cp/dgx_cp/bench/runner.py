"""Прогоны бенчмарка: процесс suite.py на узле CP против движка модели (127.0.0.1:port, как чат и шлюз).

Одновременно — один прогон на весь CP: бенчмарк грузит GPU и мешает соседям (и цифры соседей мешают ему); suite.py
сам отказывается стартовать, если у какой-либо запущенной модели идут запросы (force — вопреки).
В data/bench: <id>.plan.json — задание процессу, <id>.log, <id>.json — результат; в БД — статус, показатели
(trends.extract), контекст запуска.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from ..db import now_ms, setting, tx
from ..errors import ApiError
from ..models import _j, engine_of
from ..nodeaddr import engine_base
from . import trends

log = logging.getLogger("dgx.bench")

SUITE_MODULE = "dgx_cp.bench.suite"
ALL_TESTS = ("decode", "complex", "hardcore", "conc", "curve", "prefill", "stall", "needle", "tools", "sanity",
             "gsm8k", "mmlu_pro", "ifeval")
# по умолчанию — быстрый набор; hardcore и наборы на качество (GSM8K, MMLU-Pro, IFEval) — по десятку минут и больше
DEFAULT_TESTS = ("decode", "complex", "conc", "prefill", "stall", "needle", "tools", "sanity")
SANDBOX_IMAGE = "python:3.12-slim"
LOAD_TESTS = ("conc", "curve", "stall", "hardcore")   # нагрузка и долгие прогоны — не на защищённых моделях (Flowboard)
QUIET_MS = 5 * 60_000                        # защищённую модель — только если запросов не было столько времени


def think_tokens(m: sqlite3.Row) -> int:
    """Бюджет рассуждений для бенчмарка: у модели с --reasoning-parser (рассуждает, даже если просили без) —
    до 32k в пределах контекста; иначе 0 (обычные лимиты тестов). Inkling-2-Mini 2026-11-21: complex
    упирался в 8000 токенов рассуждений без кода."""
    if not any(str(a).split("=", 1)[0] == "--reasoning-parser" for a in _j(m["extra_args"], [])):
        return 0
    ctx = m["max_model_len"] or 0
    return min(32768, ctx - 4096) if ctx > 8192 else (32768 if not ctx else 0)


def run_context(con: sqlite3.Connection, m: sqlite3.Row) -> dict:
    """На чём шла модель — чтобы при регрессии было видно, что поменялось."""
    env = con.execute("SELECT image, image_digest FROM environment WHERE key=?", (m["env_key"],)).fetchone()
    spec = _j(m["speculative"]) or {}
    ctx = {"image": env["image"] if env else None, "image_id": (env["image_digest"] or None) if env else None,
           "engine": m["env_key"], "quantization": m["quantization"], "kv_cache_dtype": m["kv_cache_dtype"],
           "max_context": m["max_model_len"], "draft_method": spec.get("method") or ("draft" if spec.get("draft") else None),
           "speculative_tokens": spec.get("num_speculative_tokens") or spec.get("n_max"), "sampling": _j(m["sampling"]) or None,
           "think_tokens": think_tokens(m) or None, "suite": trends.SUITE}
    return {k: v for k, v in ctx.items() if v is not None}


def row_out(r: sqlite3.Row, full: bool = False) -> dict:
    out = {k: r[k] for k in ("id", "model_id", "model_name", "status", "conc", "created_by", "started_at_ms",
                             "finished_at_ms", "error") if r[k] is not None}
    out["tests"] = r["tests"].split(",")
    out["context"] = _j(r["context"]) or {}
    # прогоны llama.cpp до исправления хранили accept_len: NaN — в ответе это null и падение UI
    out["metrics"] = {k: v for k, v in (_j(r["metrics"]) or {}).items()
                      if isinstance(v, (int, float)) and math.isfinite(v)}
    if full:
        out["result"] = _j(r["result"])
    return out


def remove_sandboxes(owner: str) -> None:
    """Контейнеры песочницы проверки кода этого CP (метка dgx.bench.cp=owner) — убить: без клиента docker run они
    сами не гаснут. Чужие (второй CP на узле, например тестовая установка) не трогаем."""
    try:
        ids = subprocess.run(["docker", "ps", "-q", "--filter", "label=dgx.bench=1", "--filter",  # noqa: S603,S607
                              f"label=dgx.bench.cp={owner}"], capture_output=True, text=True, timeout=10).stdout.split()
        if ids:
            subprocess.run(["docker", "rm", "-f", *ids], capture_output=True, timeout=20)  # noqa: S603,S607
    except (OSError, subprocess.SubprocessError):
        pass


class BenchRunner:
    def __init__(self, con: sqlite3.Connection, data_dir: Path, python: str = sys.executable,
                 plan_extra: dict | None = None):
        self.con, self.dir, self.python = con, data_dir / "bench", python
        self.owner = hashlib.sha256(str(data_dir.resolve()).encode()).hexdigest()[:12]
        self.extra = plan_extra or {}        # поверх плана — для тестов: sandbox_image=None, меньше вопросов
        self.procs: dict[str, subprocess.Popen] = {}
        self.lock = threading.Lock()
        with tx(con):                        # процессы прошлого CP не отслеживаются — их прогоны не досчитаны
            stale = con.execute("UPDATE bench_run SET status='failed', finished_at_ms=?, error='CP перезапущен во время прогона'"
                                " WHERE status='running'", (now_ms(),)).rowcount
        if stale:                            # песочницы прогонов прошлого CP («сироты» после SIGKILL) — убрать
            threading.Thread(target=remove_sandboxes, args=(self.owner,), daemon=True).start()

    def log_tail(self, run_id: str, n: int = 200) -> str:
        p = self.dir / f"{run_id}.log"
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        return "\n".join(lines[-n:])

    def start(self, m: sqlite3.Row, tests: list[str], conc: int | None, force: bool, user: str,
              confirm_protected: bool = False) -> str:
        con = self.con
        if m["status"] != "serving" or not m["port"]:
            raise ApiError("conflict", "модель не запущена — бенчмарк идёт против работающей модели", {"status": m["status"]})
        if engine_of(m["env_key"]) not in ("vllm", "llama.cpp"):
            raise ApiError("unprocessable", "бенчмарк — для моделей vLLM и llama.cpp")
        guard = bool(m["protected"])
        if guard:
            self._check_protected(m, tests, force, confirm_protected)
        with self.lock:
            busy = con.execute("SELECT id, model_name FROM bench_run WHERE status='running'").fetchone()
            if busy:
                raise ApiError("conflict", f"уже идёт бенчмарк модели {busy['model_name']} — одновременно только один",
                               {"run_id": busy["id"]})
            starting = con.execute("SELECT name, status FROM model WHERE status IN ('queued','loading')"
                                   " AND node_id IS ? AND id != ?", (m["node_id"], m["id"])).fetchone()
            if starting:  # загрузка весов/JIT другой модели исказит замеры, а бенчмарк замедлит её старт
                raise ApiError("conflict", f"на узле запускается модель {starting['name']} — дождитесь serving",
                               {"model": starting["name"], "status": starting["status"]})
            others = [engine_base(con, r) for r in con.execute(
                "SELECT node_id, port FROM model WHERE status='serving' AND port IS NOT NULL AND id != ?", (m["id"],))]
            conc = conc or m["n_parallel"] or 2
            run_id = f"{m['name']}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
            self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            image = setting(con, "bench_sandbox_image", SANDBOX_IMAGE) or SANDBOX_IMAGE
            # llama.cpp не отдаёт max_model_len и делит контекст между слотами (-np): запросу достаётся ctx / n_parallel
            slots = max(1, m["n_parallel"] or 1) if engine_of(m["env_key"]) == "llama.cpp" else 1
            plan = {"base": engine_base(con, m), "run_id": run_id, "out": str(self.dir), "tests": tests, "model": m["name"],
                    "streams": conc, "neighbours": others, "context": (m["max_model_len"] or 0) // slots,
                    "think_budget": think_tokens(m), "force": force, "yield_to_clients": guard,
                    "sandbox_image": image, "sandbox_owner": self.owner, **self.extra}
            plan_file = self.dir / f"{run_id}.plan.json"
            plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
            cmd = [self.python, "-m", SUITE_MODULE, str(plan_file)]
            with tx(con):
                con.execute("INSERT INTO bench_run (id, model_id, model_name, status, tests, conc, created_by, started_at_ms,"
                            " context) VALUES (?,?,?,?,?,?,?,?,?)",
                            (run_id, m["id"], m["name"], "running", ",".join(tests), conc, user, now_ms(),
                             json.dumps(run_context(con, m), ensure_ascii=False)))
            with open(self.dir / f"{run_id}.log", "w") as lf:
                proc = subprocess.Popen(cmd, stdout=lf, stderr=subprocess.STDOUT, cwd=self.dir,  # noqa: S603
                                        start_new_session=True, env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONSAFEPATH": "1"})
            self.procs[run_id] = proc
        log.info("bench %s started by %s: %s", run_id, user, ",".join(tests))
        threading.Thread(target=self._wait, args=(run_id, proc), name=f"bench-{run_id}", daemon=True).start()
        return run_id

    def _check_protected(self, m: sqlite3.Row, tests: list[str], force: bool, confirmed: bool) -> None:
        """Защищённая модель обслуживает клиентов (Flowboard): только явным подтверждением, без нагрузочных тестов,
        только в тишине; suite.py с yield_to_clients сам прерывается при первом чужом запросе."""
        if not confirmed:
            raise ApiError("conflict", "модель защищена (её используют клиенты шлюза) — нужен confirm_protected",
                           {"protected": True})
        heavy = [t for t in tests if t in LOAD_TESTS]
        if heavy:
            raise ApiError("unprocessable", "на защищённой модели — без нагрузочных и долгих тестов", {"tests": heavy})
        if force:
            raise ApiError("unprocessable", "на защищённой модели проверку простоя не пропустить")
        last = self.con.execute("SELECT MAX(ts_ms) t FROM model_request WHERE model_id=?", (m["id"],)).fetchone()["t"]
        if last and now_ms() - last < QUIET_MS:
            raise ApiError("conflict", "у модели были запросы в последние 5 минут — бенчмарк уступает клиентам",
                           {"last_request_ms": last})

    def _wait(self, run_id: str, proc: subprocess.Popen) -> None:
        rc = proc.wait()
        self.procs.pop(run_id, None)
        res_file = self.dir / f"{run_id}.json"
        row = self.con.execute("SELECT status FROM bench_run WHERE id=?", (run_id,)).fetchone()
        if row and row["status"] != "running":        # отменён или прерван остановкой CP — итог уже записан
            return
        result, err = None, None
        if res_file.exists():
            try:
                result = json.loads(res_file.read_text(encoding="utf-8"))
            except ValueError as e:
                err = f"результат не читается: {e}"
        else:
            tail = [ln for ln in self.log_tail(run_id, 30).splitlines() if ln.strip()]
            abort = next((ln for ln in reversed(tail) if "ABORT" in ln), None)
            err = abort or f"процесс завершился с кодом {rc}: " + " | ".join(tail[-3:])
        if stop := self._stopped_during(run_id):      # тесты упали потому, что модель остановили (термо-политика и т.п.)
            err = f"модель остановлена во время прогона: {stop}" + (f" ({err})" if err else "")
        metrics = trends.extract(result) if result else {}
        with tx(self.con):
            self.con.execute("UPDATE bench_run SET status=?, finished_at_ms=?, result=?, metrics=?, error=? WHERE id=?",
                             ("done" if result is not None else "failed", now_ms(),
                              json.dumps(result, ensure_ascii=False, default=str) if result is not None else None,
                              json.dumps(metrics), err[:2000] if err else None, run_id))
        log.info("bench %s finished: %s", run_id, "done" if result is not None else err)

    def _stopped_during(self, run_id: str) -> str | None:
        """Причина, по которой модель ушла из serving во время прогона (model_status_event), или None."""
        ev = self.con.execute(
            "SELECT e.reason, e.to_status FROM bench_run b JOIN model_status_event e ON e.model_id=b.model_id"
            " AND e.ts_ms>=b.started_at_ms AND e.from_status='serving' WHERE b.id=? ORDER BY e.ts_ms LIMIT 1",
            (run_id,)).fetchone()
        return (ev["reason"] or ev["to_status"]) if ev else None

    def cancel(self, run_id: str) -> None:
        r = self.con.execute("SELECT status FROM bench_run WHERE id=?", (run_id,)).fetchone()
        if not r:
            raise ApiError("not_found", "нет такого прогона")
        if r["status"] != "running":
            raise ApiError("conflict", "прогон уже завершён", {"status": r["status"]})
        with tx(self.con):
            self.con.execute("UPDATE bench_run SET status='cancelled', finished_at_ms=? WHERE id=?", (now_ms(), run_id))
        proc = self.procs.get(run_id)
        if proc and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
        remove_sandboxes(self.owner)

    def shutdown(self, grace: float = 5.0) -> None:
        """Стоп CP: идущие прогоны прерываются сразу (SIGTERM группе процессов, через grace — SIGKILL), контейнеры
        песочницы удаляются, прогон помечается прерванным. Модели прогон не запускает и не останавливает."""
        procs = list(self.procs.items())
        if not procs:
            return
        with tx(self.con):
            for run_id, _ in procs:
                self.con.execute("UPDATE bench_run SET status='failed', finished_at_ms=?, error=?"
                                 " WHERE id=? AND status='running'",
                                 (now_ms(), "прерван: CP остановлен во время прогона", run_id))
        for _, proc in procs:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
        end = time.time() + grace
        for _, proc in procs:
            try:
                proc.wait(timeout=max(0.1, end - time.time()))
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
        remove_sandboxes(self.owner)
        log.info("bench: %d прогон(ов) прерван(о) остановкой CP", len(procs))

    def history(self, model_id: str, limit: int = 30) -> dict:
        rows = self.con.execute("SELECT * FROM bench_run WHERE model_id=? ORDER BY started_at_ms DESC LIMIT ?",
                                (model_id, limit)).fetchall()
        runs = [row_out(r) for r in rows]
        done = [{"metrics": r["metrics"], "context": r["context"]} for r in reversed(runs) if r["status"] == "done"]
        act = self.con.execute("SELECT * FROM bench_run WHERE status='running' LIMIT 1").fetchone()
        return {"runs": runs, "regressions": trends.regressions(done), "suite": trends.SUITE, "active": row_out(act) if act else None,
                "metrics": {k: {"label": m.label, "unit": m.unit, "higher_is_better": m.higher} for k, m in trends.METRICS.items()}}

    def latest(self) -> list[dict]:
        """Последний удачный прогон каждой модели — для таблицы сравнения. Метрики, которых в нём нет (тесты качества
        часто гоняют отдельным прогоном), берутся из более раннего удачного прогона той же модели; откуда —
        в metric_runs {метрика: {id, started_at_ms}}. Из прогонов прежней версии набора — только открытые наборы."""
        rows = self.con.execute("SELECT * FROM bench_run WHERE status='done' ORDER BY model_name, started_at_ms DESC")
        out: dict[str, dict] = {}
        for r in map(row_out, rows):
            base = out.get(r["model_id"])
            if base is None:
                out[r["model_id"]] = {**r, "metrics": dict(r["metrics"] or {})}
                continue
            for k, v in (r["metrics"] or {}).items():
                if k not in base["metrics"] and trends.comparable(k, r, base):
                    base["metrics"][k] = v
                    base.setdefault("metric_runs", {})[k] = {"id": r["id"], "started_at_ms": r["started_at_ms"]}
        return list(out.values())
