"""Проверка кода, написанного моделью, нашими тестами.

Код чужой, поэтому выполняется в одноразовом контейнере: без сети и прав, корень только для чтения, лимиты памяти, CPU и
процессов. Решение и проверки уходят в контейнер через stdin — на диск узла и в монтирования ничего не попадает.
Каждая проверка — отдельный процесс (fork) со своим сроком: зависшая проваливает только себя, состояние между ними не течёт.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import uuid

CHECK_S = 10                             # срок одной проверки
LOAD_S = 10                              # срок загрузки решения
FENCE = re.compile(r"^[ \t]*```[ \t]*(\w*)[^\n]*\n(.*?)(?:^[ \t]*```|\Z)", re.M | re.S)

DOCKER_ERROR = re.compile(r"^docker: |connect to the docker|error during connect|Error response from daemon", re.I | re.M)

DRIVER = r'''
import json, os, select, signal, sys, time, types
job = json.load(sys.stdin)
report = os.fdopen(os.dup(1), "w")
null = os.open(os.devnull, os.O_RDWR)
for fd in (0, 1, 2): os.dup2(null, fd)          # печать решения не смешивается с отчётом
def finish(**kw):
    report.write(job["mark"] + json.dumps(kw) + "\n"); report.flush(); os._exit(0)
def say(e): return (type(e).__name__ + ": " + str(e))[:200]
def late(*_): raise TimeoutError("loading took too long")
module = types.ModuleType("solution"); sys.modules["solution"] = module
signal.signal(signal.SIGALRM, late); signal.alarm(job["load_s"])
try: exec(compile(job["solution"], "solution.py", "exec"), module.__dict__)
except BaseException as e: finish(load_error=say(e))
signal.alarm(0)
checks = {}
try: exec(compile(job["checks"], "checks.py", "exec"), checks)          # импорт из решения: нужных имён может не быть
except BaseException as e: finish(load_error=say(e))
verdicts = {}
for name in [n for n in checks if n.startswith("check_")]:
    r, w = os.pipe(); pid = os.fork()
    if not pid:
        try: checks[name](); out = "ok"
        except BaseException as e: out = say(e)
        os.write(w, out.encode()); os._exit(0)
    os.close(w)
    ready = select.select([r], [], [], job["check_s"])[0]
    out = os.read(r, 4096).decode(errors="replace") if ready else "timeout: not finished in %d s" % job["check_s"]
    os.kill(pid, signal.SIGKILL); os.waitpid(pid, 0); os.close(r)
    verdicts[name] = out or "crashed"
finish(verdicts=verdicts)
'''


def pick_code(answer: str, name: str) -> str | None:
    """Блок кода с определением name; моделям свойственно добавлять к решению примеры и тесты отдельными блоками."""
    blocks = [body for lang, body in FENCE.findall(answer) if lang.lower() in ("", "python", "py", "python3")]
    own = [b for b in blocks if re.search(rf"^class {name}\b|^def {name}\b", b, re.M)]
    return max(own or blocks, key=len, default=None)


def check_names(checks: str) -> list[str]:
    return [n.name for n in ast.parse(checks).body if isinstance(n, ast.FunctionDef) and n.name.startswith("check_")]


def container(image: str, owner: str, name: str, deadline: int) -> list[str]:
    return ["docker", "run", "--rm", "-i", "--init", "--name", name,
            # метки: чьи это песочницы — CP убирает за собой оставшиеся (runner.remove_sandboxes)
            "--label", "dgx.bench=1", "--label", f"dgx.bench.cp={owner}",
            "--network=none", "--read-only", "--tmpfs=/tmp:size=64m", "--memory=512m", "--cpus=1", "--pids-limit=256",
            "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65534:65534", image,
            # срок и внутри: песочница не переживёт CP, даже если клиент docker умер вместе с ним
            "timeout", "-s", "KILL", str(deadline), "python", "-c", DRIVER]


def grade(answer: str, name: str, checks: str, *, cut: bool = False, image: str | None = None, owner: str = "",
          check_s: int = CHECK_S) -> dict:
    """{passed, total, failed: {проверка: причина}, problem?, note?}.

    problem: no_code | load | timeout — ноль за решение; cut_off (ответ оборван лимитом токенов) и sandbox (не запустилась
    сама песочница) — оценки нет, в счёт не идут. image=None — локальный процесс, только для наших тестов."""
    names = check_names(checks)
    zero = {"passed": 0, "total": len(names), "failed": {}}

    def fail(problem: str, note: str) -> dict:
        if cut and problem != "sandbox":
            problem, note = "cut_off", f"the answer hit the token limit; {note}"
        return {**zero, "problem": problem, "note": note}

    code = pick_code(answer, name)
    if code is None:
        return fail("no_code", "no python code block in the answer")
    mark, box = uuid.uuid4().hex, f"dgx-bench-check-{uuid.uuid4().hex[:12]}"
    deadline = LOAD_S + check_s * len(names) + 15
    job = json.dumps({"solution": code, "checks": checks, "mark": mark, "load_s": LOAD_S, "check_s": check_s})
    cmd = container(image, owner, box, deadline) if image else [sys.executable, "-I", "-c", DRIVER]
    try:
        p = subprocess.run(cmd, input=job, capture_output=True, text=True, timeout=deadline + 30)  # noqa: S603
    except subprocess.TimeoutExpired:
        if image:
            subprocess.run(["docker", "rm", "-f", box], capture_output=True, check=False)  # noqa: S603, S607
        return fail("timeout", "the checks did not finish in time")
    except OSError as e:
        return fail("sandbox", f"the sandbox did not start: {e}")
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith(mark)), None)
    if line is None:
        # stderr решения заглушён, поэтому такие слова там — от docker; без демона его код выхода — просто 1
        if image and (p.returncode in (125, 126, 127) or DOCKER_ERROR.search(p.stderr)):
            return fail("sandbox", f"the sandbox did not start: {p.stderr.strip()[-300:]}")
        return fail("timeout" if p.returncode in (124, 137) else "load", f"the solution ended the process (exit code {p.returncode})")
    result = json.loads(line[len(mark):])
    if "load_error" in result:
        return fail("load", result["load_error"])
    failed = {n: why for n in names if (why := result["verdicts"].get(n, "not run")) != "ok"}
    out = {"passed": len(names) - len(failed), "total": len(names), "failed": failed}
    return {**out, "problem": "cut_off", "note": "the answer hit the token limit"} if cut and failed else out
