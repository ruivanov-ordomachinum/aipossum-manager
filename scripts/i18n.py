#!/usr/bin/env python3
"""Переводы интерфейса и сообщений менеджера: ui/src/locales/<язык>.json.

Исходные строки — русские, прямо в коде. «ui» — строки страниц (tr("…") в ui/src), «msg» — сообщения сервера и агента
(ошибки, причины, ход операций): страница узнаёт их по шаблону (ui/src/messages.ts) и показывает на своём языке.

  python3 scripts/i18n.py            — проверка: у каждого языка есть все строки, подстановки {0} те же, лишних нет
  python3 scripts/i18n.py list de    — чего не хватает языку (JSON)
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCALES = ROOT / "ui/src/locales"
LANGS = ("en", "de", "fr", "es", "it", "pt", "zh", "ja", "ko")
CYR = re.compile("[А-Яа-яЁё]")
# Не на страницах: терминал, MCP и прокси ComfyUI (ответы агентам), журнал, тексты заданий бенчмарка и подсказки моделям.
SKIP = ("cp/dgx_cp/cli.py", "cp/dgx_cp/comfy_mcp.py", "cp/dgx_cp/comfy_proxy.py", "cp/dgx_cp/comfy_texts.py",
        "cp/dgx_cp/bench/sandbox.py", "cp/dgx_cp/bench/tasks.py", "cp/dgx_cp/bench/suite.py", "cp/dgx_cp/pb/", "agent/cmd/", "agent/internal/pair/", "agent/internal/state/", "agent/proto/")
NOT_TEXT = re.compile(r"^\s*(SELECT|UPDATE|INSERT|DELETE|import) |^\n|^FAIL: |^  ✓ |^Лимит поиска")


def shape(parts: list[str | None]) -> str:
    """Куски строки → шаблон: подстановки {0}, {1}…, соседние сливаются."""
    out, n, hole = "", 0, False
    for p in parts:
        if p is None:
            if not hole:
                out, n, hole = out + f"{{{n}}}", n + 1, True
        elif p:
            out, hole = out + p, False
    return out


class PyText(ast.NodeVisitor):
    def __init__(self, add):
        self.add = add

    def parts(self, n) -> list[str | None] | None:
        if isinstance(n, ast.Constant):
            return [n.value] if isinstance(n.value, str) else None
        if isinstance(n, ast.JoinedStr):
            return [v.value if isinstance(v, ast.Constant) else None for v in n.values]
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
            a, b = self.parts(n.left), self.parts(n.right)
            return None if a is None and b is None else (a or [None]) + (b or [None])
        return None

    def block(self, n):
        if n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant):
            n.body = n.body[1:] or [ast.Pass()]                 # docstring
        self.generic_visit(n)

    visit_Module = visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = block

    def visit_Assign(self, n):
        if ast.unparse(n.targets[0]) != "CONSOLE":               # update_runner.py: перевод для терминала, не для страниц
            self.generic_visit(n)

    def visit_Call(self, n):
        if not ast.unparse(n.func).startswith(("log.", "print", "self.say")):
            n.keywords = [k for k in n.keywords if k.arg != "description"]
            self.generic_visit(n)

    def text(self, n):
        if p := self.parts(n):
            self.add(shape(p))
        self.inner(n)

    def inner(self, n):
        """Строки внутри подстановок: f"… {', '.join(x) or 'нет'}"."""
        if isinstance(n, ast.JoinedStr):
            for v in n.values:
                if isinstance(v, ast.FormattedValue):
                    self.visit(v.value)
        elif isinstance(n, ast.BinOp):
            for side in (n.left, n.right):
                if self.parts(side) is None:
                    self.visit(side)
                else:
                    self.inner(side)

    visit_Constant = visit_JoinedStr = visit_BinOp = text


GO_LINE = re.compile(r'"(?:[^"\\\n]|\\.)*"|`[^`]*`|//[^\n]*|\+|[^\s"`+]+|\s+')


def go_text(src: str, add) -> None:
    """Строковые литералы Go; "a" + x + "b" — один шаблон, строки журнала (slog, log) пропускаются."""
    src = re.sub(r'(?:\b(?:slog|log)\.\w+|\.(?:Debug|Info|Warn|Error))\((?:"(?:[^"\\]|\\.)*"|[^()"]|\((?:[^()]|\([^()]*\))*\))*\)', "", src)
    parts: list[str | None] = []
    plus = False

    def flush():
        nonlocal parts
        if any(p for p in parts):
            add(shape(parts))
        parts = []
    for t in GO_LINE.findall(src):
        if t.isspace() or t.startswith("//"):
            continue
        if t == "+":
            plus = True
            continue
        if t[0] in '"`':
            s = t[1:-1] if t[0] == "`" else json.loads(re.sub(r"\\x[0-9a-f]{2}|\\'", "?", t))
            if not plus:
                flush()
            bits: list[str | None] = []
            for b in re.split(r"(%[-+# .0-9]*[a-zA-Z%])", s):
                bits.append("%" if b == "%%" else None if re.fullmatch(r"%[-+# .0-9]*[a-zA-Z]", b) else b)
            parts += bits
        elif plus and parts and re.match(r"[\w.]", t):
            parts.append(None)
            if re.search(r"[,;{}]|\)\)", t):
                flush()
        else:
            flush()
        plus = False
    flush()


def messages() -> set[str]:
    found: set[str] = set()

    def add(s: str) -> None:
        if CYR.search(re.sub(r"\{\d+\}", "", s)) and not NOT_TEXT.search(s):
            found.add(s)
    for p in sorted((ROOT / "cp/dgx_cp").rglob("*.py")):
        if not str(p.relative_to(ROOT)).startswith(SKIP):
            PyText(add).visit(ast.parse(p.read_text(encoding="utf-8")))
    for p in sorted((ROOT / "agent").rglob("*.go")):
        if not str(p.relative_to(ROOT)).startswith(SKIP) and not p.name.endswith("_test.go"):
            go_text(p.read_text(encoding="utf-8"), add)
    return found


def steps() -> list[str]:
    """Шаги install.sh (английские) показывает страница обновления — каждый должен быть в её INSTALL_STEPS."""
    page = (ROOT / "ui/src/Updates.tsx").read_text(encoding="utf-8")
    sh = (ROOT / "scripts/install.sh").read_text(encoding="utf-8")
    return [x for x in re.findall(r'^\s*step "([^"]+)"', sh, re.M) if "$" not in x and f'"{x}": tr(' not in page]


def pages() -> set[str]:
    found: set[str] = set()
    for p in sorted((ROOT / "ui/src").glob("*.ts*")):
        found |= {json.loads(f'"{s}"') for s in re.findall(r'\btr\(\s*"((?:[^"\\\n]|\\.)*)"', p.read_text(encoding="utf-8"))}
    return found


def problems(lang: str, want: dict[str, set[str]]) -> list[str]:
    path = LOCALES / f"{lang}.json"
    have = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    bad = []
    for part, keys in want.items():
        d = have.get(part, {})
        bad += [f"{lang}.{part}: нет перевода: {k!r}" for k in sorted(keys - d.keys())]
        bad += [f"{lang}.{part}: строки в коде больше нет: {k!r}" for k in sorted(d.keys() - keys)]
        for k in sorted(keys & d.keys()):
            holes = [sorted(set(re.findall(r"\{\d+\}", x))) for x in (k, d[k])]
            if holes[0] != holes[1]:
                bad.append(f"{lang}.{part}: подстановки не те: {k!r} → {d[k]!r}")
            elif CYR.search(d[k]) or (k.strip() and not d[k].strip()):
                bad.append(f"{lang}.{part}: не переведено: {k!r} → {d[k]!r}")
    return bad


def main(argv: list[str]) -> int:
    want = {"ui": pages(), "msg": messages()}
    if argv[:1] == ["list"]:
        path = LOCALES / f"{argv[1]}.json"
        have = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        print(json.dumps({p: sorted(k - have.get(p, {}).keys()) for p, k in want.items()}, ensure_ascii=False, indent=1))
        return 0
    bad = [b for lang in LANGS for b in problems(lang, want)]
    bad += [f"шаг install.sh «{x}»: нет в INSTALL_STEPS (ui/src/Updates.tsx)" for x in steps()]
    print("\n".join(bad[:60]) or f"OK: {len(want['ui'])} строк страниц и {len(want['msg'])} сообщений, языков {len(LANGS) + 1}")
    if len(bad) > 60:
        print(f"…и ещё {len(bad) - 60}")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
