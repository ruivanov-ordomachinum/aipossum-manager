"""Бенчмарк: suite.py идёт отдельным процессом против подменённого движка; показатели, регрессии, проверка кода."""

import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from dgx_cp.bench import client, sandbox, tasks, trends
from dgx_cp.bench.suite import judge_call

from .test_models import _create

WORDS = "the quick brown fox jumps over a lazy dog while seven bright owls watch from an old oak tree".split()


class Engine(BaseHTTPRequestHandler):
    running = 0

    def _json(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):  # noqa: N802
        if self.path == "/v1/models":
            return self._json({"data": [{"id": "fake", "max_model_len": 4096}]})
        b = f"vllm:num_requests_running{{model_name=\"fake\"}} {type(self).running}\n".encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not body.get("stream"):
            text = body["messages"][0]["content"]
            name, args = (("set_light", {"room": "bedroom", "state": "on", "brightness": 30}) if "bedroom" in text else
                          ("convert_units", {"value": 26.2, "from_unit": "mi", "to_unit": "km"}) if "mile" in text else
                          ("search_notes", {"query": "bread"}))              # не то, что просили
            return self._json({"choices": [{"message": {"role": "assistant", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}}]})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        n = 40
        for i in range(n):
            d = {"choices": [{"delta": {"content": WORDS[i % len(WORDS)] + f"{i} "}}]}
            self.wfile.write(f"data: {json.dumps(d)}\n\n".encode())
        fin = {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"completion_tokens": n, "prompt_tokens": 50}}
        self.wfile.write(f"data: {json.dumps(fin)}\n\ndata: [DONE]\n\n".encode())

    def log_message(self, *a):
        pass


class Busy(Engine):
    running = 2


def _serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _wait(admin, run_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        r = admin.get(f"/api/v1/bench/runs/{run_id}").json()
        if r["status"] != "running":
            return r
        time.sleep(0.2)
    raise AssertionError(f"прогон не завершился: {r}")


def test_bench_run(admin, app):
    m = _create(admin).json()
    url = f"/api/v1/models/{m['id']}/bench"
    assert admin.post(url, json={}).status_code == 409                       # модель не запущена
    eng, busy = _serve(Engine), _serve(Busy)
    try:
        con = app.state.db
        con.execute("UPDATE model SET status='serving', port=? WHERE id=?", (eng.server_port, m["id"]))
        app.state.bench.extra = {"sandbox_image": None, "tool_calls": 4}
        assert admin.post(url, json={"tests": ["nope"]}).status_code == 400
        r = admin.post(url, json={"tests": ["sanity", "tools", "prefill"], "conc": 2})
        assert r.status_code == 202, r.text
        run = r.json()
        assert run["status"] == "running" and run["tests"] == ["sanity", "tools", "prefill"]
        assert run["context"]["engine"] == m["engine"] and run["context"]["speculative_tokens"] == 4
        assert admin.post(url, json={}).status_code == 409                   # одновременно — один прогон
        done = _wait(admin, run["id"])
        assert done["status"] == "done", done
        assert done["metrics"]["tools_pct"] == 50.0 and "prefill_tps" in done["metrics"]
        assert [w["why"].split(":")[0] for w in done["result"]["tools"]["wrong"]] == ["wrong arguments", "called search_notes instead of add_event"]
        assert done["context"]["suite"] == trends.SUITE
        assert done["result"]["sanity"]["empty"] is False and "idle check" in done["log"]

        # соседняя модель занята — прогон отказывается (без force)
        other = _create(admin, name="other").json()
        con.execute("UPDATE model SET status='serving', port=? WHERE id=?", (busy.server_port, other["id"]))
        failed = _wait(admin, admin.post(url, json={"tests": ["sanity"]}).json()["id"])
        assert failed["status"] == "failed" and "ABORT" in failed["error"]
        forced = _wait(admin, admin.post(url, json={"tests": ["sanity"], "force": True}).json()["id"])
        assert forced["status"] == "done"

        h = admin.get(url).json()
        assert [x["status"] for x in h["runs"]] == ["done", "failed", "done"] and "decode" in h["tests"]
        assert h["metrics"]["tools_pct"]["unit"] == "%"
        latest = admin.get("/api/v1/bench/latest").json()
        assert [x["id"] for x in latest] == [forced["id"]]
    finally:
        for s in (eng, busy):
            s.shutdown()
            s.server_close()


def test_bench_cancel(admin, app):
    m = _create(admin).json()
    con = app.state.db

    class Slow(Engine):
        def do_POST(self):  # noqa: N802
            time.sleep(30)

    srv = _serve(Slow)
    try:
        con.execute("UPDATE model SET status='serving', port=? WHERE id=?", (srv.server_port, m["id"]))
        run = admin.post(f"/api/v1/models/{m['id']}/bench", json={"tests": ["sanity"]}).json()
        assert admin.delete(f"/api/v1/bench/runs/{run['id']}").status_code == 204
        assert admin.get(f"/api/v1/bench/runs/{run['id']}").json()["status"] == "cancelled"
        assert admin.delete(f"/api/v1/bench/runs/{run['id']}").status_code == 409
        assert admin.get("/api/v1/bench/runs/none").status_code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def _run(metrics, **context):
    return {"metrics": metrics, "context": {"suite": trends.SUITE, **context}}


def test_regressions():
    runs = [_run({"decode_code": 50.0, "ttft_s": 1.0, "tools_pct": 100.0}, image="vllm:0.29") for _ in range(3)]
    assert trends.regressions([]) == trends.regressions(runs[:1]) == trends.regressions(runs) == []
    runs.append(_run({"decode_code": 40.0, "ttft_s": 1.05, "tools_pct": 80.0}, image="vllm:0.30"))
    found = {r["metric"]: r for r in trends.regressions(runs)}
    assert set(found) == {"decode_code", "tools_pct"}
    assert found["decode_code"]["change"] == -20.0 and found["decode_code"]["since"] == ["image: vllm:0.29 → vllm:0.30"]
    assert found["tools_pct"]["points"] is True and found["tools_pct"]["change"] == -20.0


def test_regressions_latency_and_noise():
    slow = [_run({"stall_ms": 100.0}), _run({"stall_ms": 100.0}), _run({"stall_ms": 130.0})]
    assert trends.regressions(slow)[0]["change"] == 30.0
    # показатель и раньше гулял на ±15 % — такое же отклонение не повод для тревоги
    noisy = [_run({"conc_total": v}) for v in (100.0, 85.0, 115.0, 100.0, 86.0, 84.0)]
    assert trends.regressions(noisy) == []


def test_other_suite_version_is_not_compared():
    """До v0.4.0 задания были другими: их цифры с новыми не сравниваются, открытые наборы (GSM8K…) — сравниваются."""
    old = {"metrics": {"decode_code": 90.0, "complex_pct": 100.0, "gsm8k_pct": 97.0}, "context": {"image": "a"}}
    new = _run({"decode_code": 50.0, "complex_pct": 60.0, "gsm8k_pct": 80.0})
    assert [r["metric"] for r in trends.regressions([old, new])] == ["gsm8k_pct"]


def test_extract():
    m = trends.extract({
        "decode": [{"kind": "code", "temperature": 0.0, "tps": 40.0, "accept_len": 3.0}, {"kind": "code", "temperature": 0.0, "tps": 50.0},
                   {"kind": "code", "temperature": 0.8, "tps": 1.0}, {"kind": "prose", "temperature": 0.7, "tps": None}],
        "complex": [{"tps": 30.0, "passed": 9, "total": 15}, {"tps": 34.0, "passed": 0, "total": 15, "problem": "cut_off"},
                    {"tps": 32.0, "passed": 0, "total": 15, "problem": "sandbox"}],
        "stall": [{"worst_ms": 80}, {"worst_ms": None}], "needle": [{"found": True}, {"found": False}, {"found": True}],
        "prefill": {"skipped": "n/a"}, "curve": {"error": "x"}, "gsm8k": {"correct": 3, "total": 4}})
    assert m == {"decode_code": 45.0, "accept_len": 3.0, "decode_complex": 32.0, "complex_pct": 60.0, "stall_ms": 80,
                 "needle_pct": 66.7, "gsm8k_pct": 75.0}


@pytest.mark.parametrize(("task", "ref"), [(tasks.ROOMS, "roombook"), (tasks.SHEET, "sheet")])
def test_reference_passes_every_check(task, ref):
    """Проверки выполнимы: эталон проходит все; пустой класс — почти ни одной."""
    code = (Path(__file__).parent / "bench_refs" / f"{ref}.py").read_text(encoding="utf-8")
    good = sandbox.grade(f"Sure:\n```python\n{code}```\n\nUsage:\n```python\nprint('hi')\n```", task.name, task.checks)
    assert good == {"passed": good["total"], "total": len(sandbox.check_names(task.checks)), "failed": {}}
    empty = sandbox.grade(f"```python\nclass Clash(Exception): pass\nclass {task.name}:\n    def __init__(self, *a): pass\n```",
                          task.name, task.checks)
    assert empty["passed"] == 0 and empty["total"] == good["total"]


CHECKS = "from solution import Adder\ndef check_sum(): assert Adder().add(2, 3) == 5\ndef check_zero(): assert Adder().add(0, 0) == 0\n"


def _adder(body):
    return f"```python\nclass Adder:\n    def add(self, a, b):\n        {body}\n```"


def test_sandbox_verdicts():
    def grade(answer, **kw):
        return sandbox.grade(answer, "Adder", CHECKS, check_s=1, **kw)
    assert grade(_adder("return a + b")) == {"passed": 2, "total": 2, "failed": {}}
    bad = grade(_adder("return a - b"))
    assert bad["passed"] == 1 and bad["failed"]["check_sum"].startswith("AssertionError") and "problem" not in bad
    assert grade("no code here")["problem"] == "no_code"
    assert "NameError" in grade("```python\nclass Adder(Base): pass\n```")["note"]
    assert "Adder" in grade("```python\nx = 1\n```")["note"]                       # нужного класса нет
    assert grade("```python\nimport os\nclass Adder: pass\nos._exit(0)\n```")["problem"] == "load"
    # оборванный ответ: блок без закрывающей ограды; оценка не честная — в счёт не идёт
    cut = grade("```python\nclass Adder:\n    def add(self, a, b", cut=True)
    assert cut["problem"] == "cut_off" and cut["passed"] == 0
    # решение не может подменить отчёт своей печатью
    assert grade(_adder("print('{}'); return 0"))["passed"] == 1


def test_sandbox_hanging_check_fails_alone():
    """Взаимоблокировка или вечный цикл в одном методе — ноль за одну проверку, а не за всё решение."""
    code = "```python\nimport threading\nclass Adder:\n    def add(self, a, b):\n        if a:\n            L = threading.Lock(); L.acquire(); L.acquire()\n        return 0\n```"
    r = sandbox.grade(code, "Adder", CHECKS, check_s=1)
    assert r["passed"] == 1 and list(r["failed"]) == ["check_sum"] and r["failed"]["check_sum"].startswith("timeout")


def test_sandbox_container_is_locked_down(monkeypatch):
    seen = {}

    def fake(cmd, **kw):
        seen["cmd"], seen["job"] = cmd, json.loads(kw["input"])
        return subprocess.CompletedProcess(cmd, 1, "", "failed to connect to the docker API at unix:///var/run/docker.sock")
    monkeypatch.setattr(sandbox.subprocess, "run", fake)
    r = sandbox.grade(_adder("return a + b"), "Adder", CHECKS, image="python:3.12-slim", owner="me")
    assert r["problem"] == "sandbox" and "docker API" in r["note"]                      # не вина модели — в счёт не идёт
    for flag in ("--network=none", "--read-only", "--cap-drop=ALL", "--user=65534:65534", "dgx.bench.cp=me"):
        assert flag in seen["cmd"]
    assert "-v" not in seen["cmd"] and "class Adder" in seen["job"]["solution"]


def test_speculation():
    a = client.Answer("", 100, 10, 0.1, 1.1, False)
    b, c = client.Counters(0, 10, 70, 30), client.Counters(0, 30, 210, 90)
    assert client.speculation(b, c, [a]) == {"accept_len": 4.0, "accept_rate": 0.429}
    llama = client.Answer("", 100, 10, 0.1, 1.1, False, proposed=150, accepted=75)      # 25 шагов дали 100 токенов
    assert client.speculation(client.Counters(), client.Counters(), [llama]) == {"accept_len": 4.0, "accept_rate": 0.5}
    assert client.speculation(client.Counters(), client.Counters(), [a]) == {}


def test_judge_call():
    def msg(*calls):
        return {"tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in calls]}
    light, none = tasks.TOOL_CASES[0], next(c for c in tasks.TOOL_CASES if c.tool is None)
    ok = ("set_light", '{"room": "Bedroom", "state": "on", "brightness": 30}')
    assert judge_call(light, msg(ok)) is None and judge_call(none, {"content": "gardener"}) is None
    for bad in (msg(), msg(ok, ok), msg(("set_light", "{")), msg(("set_light", '{"room": "bedroom", "state": "on"}')), msg(("add_event", "{}"))):
        assert judge_call(light, bad)
    assert judge_call(none, msg(ok))


def test_stock_book():
    words = tasks.phrase(3)
    book = tasks.stock_book(200, 5, {0.5: words})
    assert book == tasks.stock_book(200, 5, {0.5: words}) and book.count(words) == 1 and words not in tasks.stock_book(200, 5)
    assert len(book.splitlines()) == 202 and abs(book.index(words) / len(book) - 0.5) < 0.05
    assert tasks.mentions(f"It says: **{words.title()}**.", words) and not tasks.mentions("nothing", words)


def test_bench_protected(admin, app):
    m = _create(admin).json()
    con = app.state.db
    url = f"/api/v1/models/{m['id']}/bench"

    class Client(Engine):                       # через пару опросов у модели появляется чужой запрос
        polls = 0

        def do_GET(self):  # noqa: N802
            if self.path == "/metrics":
                type(self).polls += 1
                type(self).running = 0 if type(self).polls <= 2 else 2   # наш + чужой
            super().do_GET()

        def do_POST(self):  # noqa: N802
            time.sleep(4)
            super().do_POST()

    eng, cli = _serve(Engine), _serve(Client)
    try:
        con.execute("UPDATE model SET status='serving', port=?, protected=1 WHERE id=?", (eng.server_port, m["id"]))
        assert admin.get(url).json()["protected"] is True
        r = admin.post(url, json={"tests": ["sanity"]})
        assert r.status_code == 409 and r.json()["error"]["details"]["protected"] is True
        assert admin.post(url, json={"tests": ["sanity", "conc"], "confirm_protected": True}).status_code == 422
        assert admin.post(url, json={"tests": ["sanity"], "confirm_protected": True, "force": True}).status_code == 422
        con.execute("INSERT INTO model_request (ts_ms, request_id, model_id, status) VALUES (?,?,?,?)",
                    (int(time.time() * 1000) - 60_000, "r1", m["id"], "ok"))
        assert admin.post(url, json={"tests": ["sanity"], "confirm_protected": True}).status_code == 409
        con.execute("UPDATE model_request SET ts_ms=ts_ms-3600000")
        ok = _wait(admin, admin.post(url, json={"tests": ["sanity"], "confirm_protected": True}).json()["id"])
        assert ok["status"] == "done", ok

        con.execute("UPDATE model SET port=? WHERE id=?", (cli.server_port, m["id"]))
        y = _wait(admin, admin.post(url, json={"tests": ["sanity"], "confirm_protected": True}).json()["id"])
        assert y["status"] == "failed" and "yielded" in y["error"], y
    finally:
        for s in (eng, cli):
            s.shutdown()
            s.server_close()


def test_quality_scorers():
    from dgx_cp.bench import quality as q

    assert q.gsm8k_gold("blah\n#### 1,234") == "1234"
    assert q.gsm8k_pred("so 3+4=7.\nAnswer: **7**") == "7" and q.gsm8k_pred("the total is $12.50.") == "12.5"
    assert q.mmlu_pred("...therefore the answer is (C).") == "C" and q.mmlu_pred("Answer: B") == "B"
    assert q.pick(list(range(10)), 3) == [0, 3, 6] and q.pick([1, 2], 5) == [1, 2]
    row = {"instruction_id_list": ["punctuation:no_comma", "length_constraints:number_words", "keywords:existence"],
           "kwargs": [{}, {"relation": "at least", "num_words": 3}, {"keywords": ["owl"]}]}
    assert q.ifeval_supported(row)
    assert q.ifeval_check(row, "an owl sat quietly") == {k: True for k in row["instruction_id_list"]}
    assert q.ifeval_check(row, "owl, hi")["punctuation:no_comma"] is False
    assert not q.ifeval_supported({"instruction_id_list": ["language:response_language"], "kwargs": [{}]})


class Solver(Engine):
    """Отвечает на задачи из наборов: GSM8K — 7, MMLU-Pro — (B), остальное — как Engine."""

    def do_POST(self):  # noqa: N802
        n = int(self.headers["Content-Length"])
        body = json.loads(self.rfile.read(n))
        text = body["messages"][0]["content"]
        ans = "Answer: 7" if "Problem:" in text else "The answer is (B)" if "Options:" in text else None
        if ans is None:
            self.rfile = __import__("io").BytesIO(json.dumps(body).encode())
            self.headers.replace_header("Content-Length", str(len(json.dumps(body).encode())))
            return super().do_POST()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for d in ({"choices": [{"delta": {"content": ans}}]},
                  {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"completion_tokens": 4, "prompt_tokens": 9}}):
            self.wfile.write(f"data: {json.dumps(d)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


def test_bench_curve_and_quality(admin, app, settings):
    m = _create(admin).json()
    cache = settings.data_dir / "bench" / "datasets"
    cache.mkdir(parents=True)
    (cache / "gsm8k.jsonl").write_text("\n".join(json.dumps({"question": f"q{i}", "answer": f"... #### {a}"})
                                                 for i, a in enumerate((7, 8))))
    (cache / "mmlu_pro.jsonl").write_text("\n".join(json.dumps({"question": "q", "options": ["x", "y", "z"], "answer": a,
                                                                "category": c}) for a, c in (("B", "law"), ("C", "math"))))
    srv = _serve(Solver)
    try:
        app.state.db.execute("UPDATE model SET status='serving', port=? WHERE id=?", (srv.server_port, m["id"]))
        app.state.bench.extra = {"curve": [1, 2]}
        run = admin.post(f"/api/v1/models/{m['id']}/bench", json={"tests": ["curve", "gsm8k", "mmlu_pro"]}).json()
        done = _wait(admin, run["id"])
        assert done["status"] == "done", done
        res = done["result"]
        assert [c["conc"] for c in res["curve"]] == [1, 2] and res["curve"][1]["total_tps"] > 0
        assert (res["gsm8k"]["correct"], res["gsm8k"]["total"]) == (1, 2)
        assert res["mmlu_pro"]["by_category"] == {"law": 100.0, "math": 0.0}
        mt = done["metrics"]
        assert mt["gsm8k_pct"] == 50.0 and mt["mmlu_pro_pct"] == 50.0 and mt["curve_peak"] > 0
    finally:
        srv.shutdown()
        srv.server_close()


def test_bench_shutdown_interrupts(admin, app):
    """Стоп CP не ждёт прогон: процессы гасятся сразу, прогон помечен прерванным."""
    m = _create(admin).json()

    class Slow(Engine):
        def do_POST(self):  # noqa: N802
            time.sleep(30)

    srv = _serve(Slow)
    try:
        app.state.db.execute("UPDATE model SET status='serving', port=? WHERE id=?", (srv.server_port, m["id"]))
        run = admin.post(f"/api/v1/models/{m['id']}/bench", json={"tests": ["sanity"]}).json()
        proc = app.state.bench.procs[run["id"]]
        t0 = time.time()
        app.state.bench.shutdown(grace=2)
        assert time.time() - t0 < 5 and proc.poll() is not None
        r = admin.get(f"/api/v1/bench/runs/{run['id']}").json()
        assert r["status"] == "failed" and "прерван" in r["error"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_null_metrics_not_served(admin, app):
    """llama.cpp: accept_len = NaN (в ответе null) — UI падал на null.toFixed(). API отдаёт только конечные числа."""
    mid = _create(admin).json()["id"]
    app.state.db.execute(
        "INSERT INTO bench_run (id, model_id, model_name, status, tests, conc, started_at_ms, finished_at_ms, metrics)"
        " VALUES ('r-null', ?, 'm', 'done', 'decode', 1, 1, 2, ?)",
        (mid, json.dumps({"accept_len": float("nan"), "x": None, "decode_code": 43.2})))
    runs = admin.get(f"/api/v1/models/{mid}/bench").json()["runs"]
    assert runs[0]["metrics"] == {"decode_code": 43.2}
    assert all(None not in r["metrics"].values() for r in admin.get("/api/v1/bench/latest").json())
    m = trends.extract({"decode": [{"kind": "code", "temperature": 0.0, "tps": 43.0, "accept_len": float("nan")}]})
    assert m == {"decode_code": 43.0}


def _suite(tmp_path, base, tests, **plan):
    """Прогон напрямую, без CP: (отчёт, процесс)."""
    f = tmp_path / "plan.json"
    f.write_text(json.dumps({"base": base, "run_id": "t", "out": str(tmp_path), "tests": tests, "force": True, **plan}))
    p = subprocess.run([sys.executable, "-m", "dgx_cp.bench.suite", str(f)], capture_output=True, text=True, timeout=60)  # noqa: S603
    return json.loads((tmp_path / "t.json").read_text()), p


def test_long_tests_fit_request_context(tmp_path):
    """llama.cpp делит контекст между слотами: длинные тесты меряются от контекста запроса; не влезают — n/a, а не 400."""
    srv = _serve(Engine)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        small, _ = _suite(tmp_path, base, ["prefill", "needle", "stall"], context=1500)
        assert small["prefill"]["skipped"].startswith("n/a: one request gets 1500 tokens")
        assert small["needle"]["skipped"] and small["stall"]["skipped"] and trends.extract(small) == {}
        ok, _ = _suite(tmp_path, base, ["prefill", "needle", "stall"], context=16384)
        assert len(ok["prefill"]) == 2 and [r["found"] for r in ok["needle"]] == [False] * 3 and len(ok["stall"]) == 2
    finally:
        srv.shutdown()


def test_every_test_runs(tmp_path):
    """Все тесты, кроме открытых наборов, проходят на подменённом движке и дают свои показатели."""
    from dgx_cp.bench.runner import ALL_TESTS
    from dgx_cp.bench.suite import TESTS
    assert set(TESTS) == set(ALL_TESTS)

    class Coder(Engine):
        def do_POST(self):  # noqa: N802
            n = int(self.headers["Content-Length"])
            body = self.rfile.read(n)
            self.rfile = __import__("io").BytesIO(body)
            if b"RoomBook" not in body:
                return super().do_POST()
            code = (Path(__file__).parent / "bench_refs/roombook.py").read_text()
            self.send_response(200)
            self.end_headers()
            for d in ({"choices": [{"delta": {"content": f"```python\n{code}"}}]}, {"choices": [{"delta": {"content": "```"}}]},
                      {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"completion_tokens": 900, "prompt_tokens": 9}}):
                self.wfile.write(f"data: {json.dumps(d)}\n\n".encode())
                time.sleep(0.02)

    srv = _serve(Coder)
    try:
        names = [t for t in ALL_TESTS if t not in ("gsm8k", "mmlu_pro", "ifeval")]
        out, p = _suite(tmp_path, f"http://127.0.0.1:{srv.server_address[1]}", names, tool_calls=2, curve=[1, 2])
        assert not [t for t in names if isinstance(out[t], dict) and ("error" in out[t] or "skipped" in out[t])], p.stdout
        m = trends.extract(out)
        assert m["complex_pct"] == 100.0 and m["tools_pct"] == 100.0 and m["needle_pct"] == 0.0
        assert {"decode_code", "decode_prose", "decode_complex", "conc_total", "prefill_tps", "ttft_s", "curve_peak"} <= set(m)
        assert out["hardcore"][0]["problem"] == "no_code" and (tmp_path / "raw/t-RoomBook-0.txt").exists()
    finally:
        srv.shutdown()


def test_quality_dataset_retries_5xx(tmp_path, monkeypatch):
    """datasets-server отвечает 502 на страницу — повтор, а не падение всего теста; 404 — сразу понятная ошибка."""
    import io
    import json as _json
    import urllib.error

    from dgx_cp.bench import quality as q

    calls = []

    def fake(url, timeout):
        calls.append(url)
        if len(calls) % 2 == 1:                                   # каждая страница: сперва 502, потом ok
            raise urllib.error.HTTPError(url, 502, "Bad Gateway", {}, None)
        return io.BytesIO(_json.dumps({"rows": [{"row": {"question": "q", "answer": "#### 1"}}]}).encode())

    monkeypatch.setattr(q.urllib.request, "urlopen", fake)
    monkeypatch.setattr(q, "_sleep", lambda s: None)
    rows = q.load("gsm8k", str(tmp_path))
    assert len(rows) == 4 and len(calls) == 8 and (tmp_path / "gsm8k.jsonl").exists()

    def gone(url, timeout):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
    monkeypatch.setattr(q.urllib.request, "urlopen", gone)
    import pytest
    with pytest.raises(RuntimeError, match="404"):
        q.load("ifeval", str(tmp_path))


def test_quality_gsm8k_fallback_when_hf_down(tmp_path, monkeypatch):
    """HF datasets-server лежит — GSM8K из исходного репозитория, те же строки (те же offsets)."""
    import io
    import json as _json
    import urllib.error

    from dgx_cp.bench import quality as q

    def fake(url, timeout):
        if "datasets-server" in url:
            raise urllib.error.HTTPError(url, 503, "Service Unavailable", {}, None)
        lines = [_json.dumps({"question": f"q{i}", "answer": f"#### {i}"}) for i in range(1319)]
        return io.BytesIO("\n".join(lines).encode())

    monkeypatch.setattr(q.urllib.request, "urlopen", fake)
    monkeypatch.setattr(q, "_sleep", lambda s: None)
    rows = q.load("gsm8k", str(tmp_path))
    assert len(rows) == 400 and rows[0]["question"] == "q0" and rows[100]["question"] == "q400"
    assert rows[-1]["question"] == "q1299"


def test_engine_gone_aborts_with_clear_reason(tmp_path):
    """Модель остановили посреди прогона (термо-политика): тест — понятная ошибка, остальные пропущены, без трассировок."""
    class Dying(Engine):
        def do_POST(self):  # noqa: N802 — первый же запрос генерации: движок «останавливают»
            threading.Thread(target=lambda: (srv.shutdown(), srv.server_close()), daemon=True).start()
            self.close_connection = True

    srv = _serve(Dying)
    out, p = _suite(tmp_path, f"http://127.0.0.1:{srv.server_address[1]}", ["sanity", "stall", "prefill"])
    assert "thermal" in out["sanity"]["error"] and out["aborted"]
    assert out["stall"]["skipped"] == out["prefill"]["skipped"] == out["aborted"]
    assert "ABORT" in p.stdout and "Traceback" not in p.stderr


def test_run_error_names_model_stop(admin, app):
    con = app.state.db
    m = _create(admin).json()
    con.execute("INSERT INTO bench_run (id, model_id, model_name, status, tests, conc, created_by, started_at_ms)"
                " VALUES ('r1',?,'x','running','',1,'admin',1000)", (m["id"],))
    assert app.state.bench._stopped_during("r1") is None
    con.execute("INSERT INTO model_status_event (ts_ms, model_id, from_status, to_status, reason)"
                " VALUES (2000,?,'serving','stopped','термо-политика: 85 °C ≥ 85 °C')", (m["id"],))
    assert app.state.bench._stopped_during("r1") == "термо-политика: 85 °C ≥ 85 °C"


def test_latest_fills_metrics_from_earlier_runs(admin, app):
    """Тесты качества идут отдельным прогоном: в сравнении метрика берётся из последнего удачного прогона, где она есть."""
    mid = _create(admin, name="merge").json()["id"]
    ins = ("INSERT INTO bench_run (id, model_id, model_name, status, tests, conc, started_at_ms, finished_at_ms, metrics)"
           " VALUES (?, ?, 'merge', ?, 'x', 1, ?, ?, ?)")
    con = app.state.db
    con.execute(ins, ("r-old", mid, "done", 1, 2, json.dumps({"decode_code": 40.0, "gsm8k_pct": 97.6})))
    con.execute(ins, ("r-q", mid, "done", 3, 4, json.dumps({"decode_code": 45.0, "ifeval_pct": 84.7})))
    con.execute(ins, ("r-fail", mid, "failed", 5, 6, json.dumps({"mmlu_pro_pct": 1.0})))
    con.execute(ins, ("r-new", mid, "done", 7, 8, json.dumps({"decode_code": 50.1})))
    r = next(x for x in admin.get("/api/v1/bench/latest").json() if x["model_id"] == mid)
    assert r["id"] == "r-new"
    assert r["metrics"] == {"decode_code": 50.1, "ifeval_pct": 84.7, "gsm8k_pct": 97.6}
    assert r["metric_runs"] == {"ifeval_pct": {"id": "r-q", "started_at_ms": 3},
                                "gsm8k_pct": {"id": "r-old", "started_at_ms": 1}}


def test_latest_does_not_mix_suite_versions(admin, app):
    mid = _create(admin, name="mix").json()["id"]
    ins = ("INSERT INTO bench_run (id, model_id, model_name, status, tests, conc, started_at_ms, finished_at_ms, metrics, context)"
           " VALUES (?, ?, 'mix', 'done', 'x', 1, ?, ?, ?, ?)")
    con = app.state.db
    con.execute(ins, ("v1", mid, 1, 2, json.dumps({"complex_pct": 100.0, "gsm8k_pct": 97.6}), "{}"))
    con.execute(ins, ("v2", mid, 3, 4, json.dumps({"decode_code": 45.0}), json.dumps({"suite": trends.SUITE})))
    r = next(x for x in admin.get("/api/v1/bench/latest").json() if x["model_id"] == mid)
    assert r["metrics"] == {"decode_code": 45.0, "gsm8k_pct": 97.6} and list(r["metric_runs"]) == ["gsm8k_pct"]


def test_think_tokens_for_reasoning_models():
    """Модель с --reasoning-parser рассуждает даже без enable_thinking: бенчмарку — бюджет до 32k в пределах контекста."""
    from dgx_cp.bench.runner import think_tokens
    row = lambda args, ctx: {"extra_args": json.dumps(args), "max_model_len": ctx}  # noqa: E731
    assert think_tokens(row(["--reasoning-parser", "inkling"], 262144)) == 32768
    assert think_tokens(row(["--reasoning-parser=inkling"], 16384)) == 12288
    assert think_tokens(row(["--enable-auto-tool-choice"], 262144)) == 0


def test_bench_refuses_while_other_model_starts(admin, app):
    m = _create(admin).json()
    other = _create(admin, name="loading-one").json()
    con = app.state.db
    con.execute("UPDATE model SET status='serving', port=18999, node_id=NULL WHERE id=?", (m["id"],))
    con.execute("UPDATE model SET status='loading', node_id=NULL WHERE id=?", (other["id"],))
    r = admin.post(f"/api/v1/models/{m['id']}/bench", json={"tests": ["sanity"]})
    assert r.status_code == 409 and r.json()["error"]["details"]["model"] == "loading-one", r.text


def test_start_timeout_scales():
    import sqlite3

    from dgx_cp.models import start_timeout
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE model_status_event (ts_ms INT, model_id TEXT, to_status TEXT, reason TEXT)")
    con.execute("CREATE TABLE model (id TEXT, updated_at_ms INT)")
    con.execute("INSERT INTO model VALUES ('a', 999)")               # updated_at_ms двигает любой переход — не важен
    m = con.execute("SELECT * FROM model").fetchone()
    assert start_timeout(con, m, 45 * 2**30) == 900 + 4 * 60 + 900          # ни разу не был serving
    con.execute("INSERT INTO model_status_event VALUES (200, 'a', 'serving', 'ok')")
    assert start_timeout(con, m, 45 * 2**30) == 900 + 4 * 60                # уже был serving
    con.execute("INSERT INTO model_status_event VALUES (300, 'a', 'validated', 'параметры изменены')")
    assert start_timeout(con, m, 0) == 1800                                 # правка → снова «первый»
    assert start_timeout(con, m, 2000 * 2**30) == 3600
