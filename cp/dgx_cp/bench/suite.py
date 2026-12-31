"""Прогон бенчмарка: отдельный процесс `python -m dgx_cp.bench.suite plan.json` против движка модели.

План (Plan) пишет runner.py; отчёт — печать в лог и <out>/<run_id>.json: {тест: результат}. Тест, который не поместился в
контекст, — {"skipped": почему}, упавший — {"error": почему}. Коды выхода: 0 — отчёт записан, 2 — прогон не начат,
3 — уступили клиентам модели.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import threading
import time
import zlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from statistics import fmean, median

from . import quality, sandbox, tasks
from .client import Answer, EngineClient, speculation

GONE = "the engine stopped answering — was the model stopped, for example by the thermal policy? See the model's events"


@dataclass
class Plan:
    base: str
    run_id: str
    out: str
    tests: list[str]
    model: str = ""
    streams: int = 2
    neighbours: list[str] = field(default_factory=list)   # адреса других моделей: при их нагрузке не начинаем
    context: int = 0                     # контекст одного запроса; 0 — спросить у движка
    think_budget: int = 0                # модель рассуждает всегда: запас токенов сверх ответа
    force: bool = False                  # начать, даже если движки заняты
    yield_to_clients: bool = False       # защищённая модель: прерваться при первом чужом запросе
    sandbox_image: str | None = None     # None — локальный процесс (только наши тесты)
    sandbox_owner: str = ""
    datasets: str = ""
    tool_calls: int = 40
    curve: tuple[int, ...] = (1, 2, 4, 8)
    questions: dict[str, int] = field(default_factory=lambda: {"gsm8k": 250, "mmlu_pro": 500, "ifeval": 300})


class Skip(Exception):
    """Тест неприменим к этой модели."""


TESTS: dict[str, Callable] = {}


def test(f: Callable) -> Callable:
    TESTS[f.__name__] = f
    return f


def rounded(v: float | None, digits: int = 1) -> float | None:
    return None if v is None else round(v, digits)


class Suite:
    def __init__(self, plan: Plan):
        self.plan = plan
        self.engine = EngineClient(plan.base, plan.model)

    # ── общее ──
    @cached_property
    def context(self) -> int:
        return self.plan.context or self.engine.card().get("max_model_len") or 32768

    @cached_property
    def line_tokens(self) -> float:
        """Токенов в одной записи складской книги — по счёту самого движка: токенизаторы у моделей разные."""
        n = 40
        return max(10.0, self.engine.ask(tasks.stock_book(n, 1), 1, think=False).prompt_tokens / n)

    def book_lines(self, want: int, answer: int, what: str) -> int:
        """Сколько записей даёт документ на want токенов, чтобы рядом поместился ответ."""
        tokens = min(want, self.context - answer - 300)
        if tokens < 2000:
            raise Skip(f"n/a: one request gets {self.context} tokens of context, too few for {what}")
        return int(tokens / self.line_tokens)

    def room(self, answer: int, most: int = 1 << 20) -> int:
        """max_tokens: место под ответ и, если модель рассуждает всегда, под рассуждения."""
        return max(answer, min(answer + self.plan.think_budget, most))

    def together(self, prompts: list[str], limit: int, **kw) -> tuple[list[Answer], float]:
        """Все запросы сразу; второе значение — сколько секунд заняло всё вместе."""
        began = time.perf_counter()
        with ThreadPoolExecutor(len(prompts)) as pool:
            answers = list(pool.map(lambda p: self.engine.ask(p, limit, **kw), prompts))
        return answers, time.perf_counter() - began

    def measured(self, prompt: str, limit: int, **kw) -> tuple[Answer, dict]:
        before = self.engine.counters()
        a = self.engine.ask(prompt, limit, **kw)
        return a, {"tokens": a.tokens, "tps": rounded(a.tps), "first_s": round(a.first_s, 2),
                   **speculation(before, self.engine.counters(), [a])}

    # ── скорость ──
    @test
    def decode(self) -> list[dict]:
        rows = []
        for kind, prompt, temperature in (("code", tasks.CODE, 0.0), ("code", tasks.CODE, 0.8), ("prose", tasks.PROSE, 0.7)):
            for _ in range(2):
                _, r = self.measured(prompt, 1200, temperature=temperature)
                rows.append({"kind": kind, "temperature": temperature, **r})
                print("  ", rows[-1])
        return rows

    @test
    def conc(self) -> dict:
        n = self.plan.streams
        answers, wall = self.together([tasks.code_about(i) for i in range(n)], 1000)
        return {"streams": n, "total_tps": round(sum(a.tokens for a in answers) / wall, 1),
                "each_tps": [rounded(a.tps) for a in answers], "slowest_first_s": round(max(a.first_s for a in answers), 2)}

    @test
    def curve(self) -> list[dict]:
        rows = []
        for n in self.plan.curve:
            answers, wall = self.together([tasks.essay_about(i) for i in range(n)], 400, temperature=0.0, think=False)
            speeds = [a.tps for a in answers if a.tps]
            each = fmean(speeds) if speeds else 0.0
            rows.append({"conc": n, "total_tps": round(sum(a.tokens for a in answers) / wall, 1),
                         "per_stream_tps": round(each, 1), "itl_ms": round(1000 / each, 1) if each else 0.0,
                         "ttft_p50_ms": round(1000 * median(a.first_s for a in answers)),
                         "ttft_max_ms": round(1000 * max(a.first_s for a in answers))})
            print("  ", rows[-1])
        return rows

    @test
    def prefill(self) -> list[dict]:
        rows = []
        for seed in (11, 12):                                # разные книги: вторую не выручит кэш префиксов
            lines = self.book_lines(40_000, 64, "a long prompt")
            a = self.engine.ask(tasks.stock_book(lines, seed) + "\n\nWho made the last entry? Reply with the name.", 64, think=False)
            rows.append({"prompt_tokens": a.prompt_tokens, "first_s": round(a.first_s, 2),
                         "prefill_tps": round(a.prompt_tokens / a.first_s) if a.first_s > 0 else None})
            print("  ", rows[-1])
        return rows

    @test
    def stall(self) -> list[dict]:
        """Пока один клиент получает текст, второй присылает длинный документ: на сколько замирает первый."""
        rows = []
        for seed in (21, 22):
            document = tasks.stock_book(self.book_lines(40_000, 1600, "a long prompt beside a running answer"), seed)
            flowing, ticks = threading.Event(), []

            def tick(at: float, ticks=ticks, flowing=flowing) -> None:
                ticks.append(at)
                flowing.set()

            with ThreadPoolExecutor(1) as pool:
                reader = pool.submit(self.engine.ask, tasks.PROSE, 1500, on_token=tick)
                while not flowing.wait(0.1) and not reader.done():
                    pass
                time.sleep(2 if not reader.done() else 0)    # дать потоку выйти на ровный ход
                sent = time.perf_counter()
                self.engine.ask(document + "\n\nHow many shelves are named above? One number.", 16, think=False)
                answered = time.perf_counter()
                reader.result()
            pauses = [(b - a, a, b) for a, b in zip(ticks, ticks[1:], strict=False)]
            calm = [p for p, _, b in pauses if b <= sent]
            beside = [p for p, a, b in pauses if a < answered and b > sent]
            rows.append({"usual_ms": rounded(1000 * median(calm)) if calm else None,
                         "worst_ms": round(1000 * max(beside)) if beside else None,   # None — ответ кончился раньше
                         "document_s": round(answered - sent, 1)})
            print("  ", rows[-1])
        return rows

    # ── качество ──
    @test
    def needle(self) -> list[dict]:
        limit = self.room(48, 4096)
        lines = self.book_lines(int(self.context * 0.9), limit, "a phrase in a long document")
        rows = []
        for n, place in enumerate((0.9, 0.5, 0.1)):          # от конца к началу: общий префикс считается один раз
            words = tasks.phrase(n)
            a = self.engine.ask(tasks.stock_book(lines, 31, {place: words}) + tasks.ENVELOPE, limit, temperature=0.0, think=False)
            rows.append({"place": place, "prompt_tokens": a.prompt_tokens, "first_s": round(a.first_s, 1),
                         "found": tasks.mentions(a.text, words)})
            print("  ", rows[-1])
        return rows

    @test
    def tools(self) -> dict:
        correct, wrong = 0, []
        for i in range(self.plan.tool_calls):
            case = tasks.TOOL_CASES[i % len(tasks.TOOL_CASES)]
            message = self.engine.tool_choice(case.prompt, tasks.TOOLS, self.room(1024), 0.6)
            why = judge_call(case, message)
            correct += not why
            if why:
                wrong.append({"prompt": case.prompt, "why": why})
        for w in wrong[:8]:
            print("  ", w)
        return {"correct": correct, "total": self.plan.tool_calls, "wrong": wrong[:20]}

    @test
    def sanity(self) -> dict:
        """Связный текст сжимается примерно вдвое; зациклившийся — во много раз."""
        a = self.engine.ask(tasks.PROSE + " Write at least 700 words.", self.room(1400), think=False)
        raw = a.text.encode()
        ratio = len(zlib.compress(raw, 9)) / len(raw) if raw else 0.0
        return {"words": len(a.text.split()), "compression": round(ratio, 2), "empty": not a.text.strip(),
                "suspect": len(raw) > 400 and ratio < 0.25 or not a.text.strip()}

    def solve(self, task: tasks.CodeTask, temperatures: tuple[float, ...], limit: int) -> list[dict]:
        rows, raw = [], Path(self.plan.out) / "raw"
        raw.mkdir(parents=True, exist_ok=True)
        for i, temperature in enumerate(temperatures):
            a, speed = self.measured(task.prompt, min(self.room(limit), max(1024, self.context - 2500)),
                                     temperature=temperature, think=False)
            (raw / f"{self.plan.run_id}-{task.name}-{i}.txt").write_text(a.text, encoding="utf-8")
            verdict = sandbox.grade(a.text, task.name, task.checks, cut=a.cut, image=self.plan.sandbox_image,
                                    owner=self.plan.sandbox_owner)
            rows.append({"temperature": temperature, **speed, **verdict})
            print(f"   temperature {temperature}: {a.tokens} tokens at {speed['tps']} t/s, passed {verdict['passed']}/{verdict['total']}",
                  verdict.get("note", ""))
            for name, why in verdict["failed"].items():
                print(f"      {name}: {why}")
        return rows

    @test
    def complex(self) -> list[dict]:
        return self.solve(tasks.ROOMS, (0.0, 0.0, 0.7, 0.7), 6000)

    @test
    def hardcore(self) -> list[dict]:
        return self.solve(tasks.SHEET, (0.0, 0.7), 24000)

    # ── открытые наборы ──
    def questions(self, name: str, ask: Callable[[dict], dict], fit: Callable[[dict], bool] = lambda row: True) -> list[dict]:
        """Ответы на подвыборку набора; по несколько сразу, на защищённой модели — по одному."""
        rows = [r for r in quality.load(name, self.plan.datasets or str(Path(self.plan.out) / "datasets")) if fit(r)]

        def one(row: dict) -> dict:
            try:
                return ask(row)
            except Exception as e:
                return {"ok": False, "error": repr(e)[:200]}

        workers = 1 if self.plan.yield_to_clients else min(4, self.plan.streams)
        with ThreadPoolExecutor(workers) as pool:
            return list(pool.map(one, quality.pick(rows, self.plan.questions[name])))

    @staticmethod
    def score(rows: list[dict], **more) -> dict:
        if rows and all("error" in r for r in rows):
            raise RuntimeError(rows[0]["error"])
        return {"correct": sum(r["ok"] for r in rows), "total": len(rows), "cut": sum(r.get("cut", False) for r in rows),
                "errors": sum("error" in r for r in rows), **more}

    @test
    def gsm8k(self) -> dict:
        def ask(row: dict) -> dict:
            a = self.engine.ask(quality.GSM8K_PROMPT.format(q=row["question"]), max(1024, min(self.plan.think_budget, 16384)),
                                temperature=0.0, think=False)
            gold, got = quality.gsm8k_gold(row["answer"]), quality.gsm8k_pred(a.text)
            return {"ok": gold is not None and gold == got, "cut": a.cut, "question": row["question"][:120], "gold": gold, "got": got}
        rows = self.questions("gsm8k", ask)
        return self.score(rows, wrong=[r for r in rows if not r["ok"]][:15])

    @test
    def mmlu_pro(self) -> dict:
        def ask(row: dict) -> dict:
            a = self.engine.ask(quality.mmlu_prompt(row), max(1024, min(self.plan.think_budget, 16384)), temperature=0.0, think=False)
            return {"ok": quality.mmlu_pred(a.text) == row["answer"], "cut": a.cut, "field": row.get("category") or "?"}
        rows = self.questions("mmlu_pro", ask)
        fields: dict[str, list[bool]] = {}
        for r in rows:
            fields.setdefault(r.get("field", "?"), []).append(r["ok"])
        return self.score(rows, by_category={k: round(100 * fmean(v), 1) for k, v in sorted(fields.items())})

    @test
    def ifeval(self) -> dict:
        def ask(row: dict) -> dict:
            a = self.engine.ask(row["prompt"], max(2048, min(self.plan.think_budget, 16384)), temperature=0.0, think=False)
            checks = quality.ifeval_check(row, a.text)
            return {"ok": all(checks.values()), "cut": a.cut, "checks": checks}
        rows = self.questions("ifeval", ask, quality.ifeval_supported)
        each = [ok for r in rows for ok in r.get("checks", {}).values()]
        return self.score(rows, instructions_ok=sum(each), instructions=len(each))

    # ── прогон ──
    def busy(self) -> list[str]:
        return [b for b in (self.plan.base, *self.plan.neighbours) if (EngineClient(b).counters().active or 0) > 0]

    def guard(self) -> None:
        """Защищённой моделью пользуются клиенты (Flowboard): увидели чужой запрос дважды подряд — уходим сразу."""
        def watch() -> None:
            seen = 0
            while True:
                time.sleep(1)
                active, mine = self.engine.counters().active, self.engine.mine
                seen = seen + 1 if active is not None and active > mine else 0
                if seen == 2:
                    print(f"ABORT: a client is using the protected model ({active:g} requests, {mine} of them ours) — the benchmark yielded",
                          flush=True)
                    os._exit(3)
        threading.Thread(target=watch, daemon=True).start()

    def run(self) -> dict:
        report: dict = {"model": self.plan.model, "started": time.strftime("%F %T")}
        for name in self.plan.tests:
            print(f"\n== {name}", flush=True)
            if "aborted" in report:
                report[name] = {"skipped": GONE}
                continue
            try:
                report[name] = TESTS[name](self)
                if isinstance(report[name], dict):
                    print("  ", {k: v for k, v in report[name].items() if k != "wrong"})
            except Skip as e:
                report[name] = {"skipped": str(e)}
                print("   SKIPPED:", e)
            except Exception as e:
                report[name] = {"error": repr(e)}
                if not self.engine.alive():
                    report[name] = {"error": GONE, "cause": repr(e)}
                    report["aborted"] = GONE
                print("   ABORT:" if "aborted" in report else "   FAILED:", report[name]["error"])
        return report


def judge_call(case: tasks.ToolCase, message: dict) -> str | None:
    """Что не так с ответом на запрос с инструментами; None — всё верно."""
    calls = message.get("tool_calls") or []
    if case.tool is None:
        return "called a tool where none was needed" if calls else None
    if len(calls) != 1:
        return f"{len(calls)} calls instead of one"
    f = calls[0]["function"]
    if f["name"] != case.tool:
        return f"called {f['name']} instead of {case.tool}"
    try:
        ok = case.fits(json.loads(f["arguments"]))
    except (ValueError, KeyError, TypeError, AttributeError):
        ok = False
    return None if ok else f"wrong arguments: {f['arguments'][:200]}"


def main(path: str) -> int:
    known = {f.name for f in dataclasses.fields(Plan)}
    plan = Plan(**{k: v for k, v in json.loads(Path(path).read_text(encoding="utf-8")).items() if k in known})
    suite = Suite(plan)
    busy = suite.busy()
    print("idle check:", f"busy: {', '.join(busy)}" if busy else "all engines are idle", flush=True)
    if busy and not plan.force:
        print("ABORT: requests are running, they would distort the numbers")
        return 2
    if plan.yield_to_clients:
        if suite.engine.counters().active is None:
            print("ABORT: the engine doesn't report its load, so client requests to this protected model can't be noticed")
            return 2
        suite.guard()
    if not plan.model:
        plan.model = suite.engine.model = suite.engine.card()["id"]
    print("model:", plan.model)
    report = suite.run()
    Path(plan.out, f"{plan.run_id}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
