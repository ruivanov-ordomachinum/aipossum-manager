#!/usr/bin/env python3
"""Гейт Этапа 5, часть 1 (один узел): GGUF-модель в llama.cpp отвечает через CP.

Ставит окружение llama.cpp (по умолчанию образ прототипа dgx-kit/llamacpp:gb10, sm_121), создаёт модель из GGUF,
проверяет fit, запускает, задаёт вопрос с tool, смотрит метрики, останавливает (без --keep). ornith-gate и шлюз
не трогаются; если по fit модель рядом не помещается — FAIL до запуска.

Запуск из ~/dgx-stage1 (после stage-deploy с миграцией 0007):
  python3 scripts/spark/gate5_llamacpp.py [--gguf ~/models/gguf/<dir>/<file>.gguf] [--env llama.cpp:gb10] [--keep]
Без --gguf берётся самый маленький GGUF в ~/models/gguf (кроме mmproj/imatrix).
"""

import argparse
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate2_ornith import call, login, mem_available, wait  # noqa: E402

SHARD = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$")


def weights_size(p: Path) -> int:
    m = SHARD.search(p.name)
    if not m:
        return p.stat().st_size
    stem = p.name[:m.start()]
    return sum(f.stat().st_size for f in p.parent.glob(f"{stem}-*-of-{m.group(2)}.gguf"))


def pick_gguf() -> Path:
    files = [f for f in (Path.home() / "models" / "gguf").rglob("*.gguf")
             if not re.search(r"mmproj|imatrix", f.name, re.I) and not (SHARD.search(f.name) and
                                                                         SHARD.search(f.name).group(1) != "00001")]
    if not files:
        raise SystemExit("FAIL: в ~/models/gguf нет GGUF — укажите --gguf")
    return min(files, key=weights_size)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gguf")
    ap.add_argument("--env", default="llama.cpp:gb10")
    ap.add_argument("--name", default="gguf-gate")
    ap.add_argument("--ctx", type=int, default=32768)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    gguf = Path(a.gguf).expanduser().resolve() if a.gguf else pick_gguf()
    size = weights_size(gguf)
    print(f"GGUF {gguf} ({size / 2**30:.1f} GiB)")
    tok = login()
    engine, version = a.env.split(":", 1)
    node = call("GET", "/nodes", tok)[0]

    e = call("GET", f"/engines/{engine}/{version}", tok)
    if e["status"] != "ready":
        call("POST", f"/engines/{engine}/{version}/install", tok, {"node_ids": [node["id"]]})
        e = wait(lambda: (lambda e: e if e["status"] in ("ready", "error") else None)(
            call("GET", f"/engines/{engine}/{version}", tok)), 1800, 10, "env install")
    if e["status"] != "ready":
        ops = call("GET", "/operations?limit=5", tok)
        raise SystemExit(f"FAIL env {a.env}: {[o.get('error') for o in ops if o['kind'] == 'env_install'][:1]}")
    print(f"окружение {a.env}: ready ({e.get('image')})")

    model = {"engine": a.env, "weights": {"source_kind": "local", "local_path": str(gguf), "size_bytes": size},
             "context_length": a.ctx, "kv_cache_bytes": 4 * 2**30, "n_parallel": 2, "n_gpu_layers": 999,
             "extra_args": ["--flash-attn", "on"]}
    existing = {m["name"]: m for m in call("GET", "/models", tok)}
    if a.name in existing:
        mid = existing[a.name]["id"]
        if existing[a.name]["status"] in ("queued", "loading", "serving"):
            call("POST", f"/models/{mid}/stop", tok)
            wait(lambda: call("GET", f"/models/{mid}", tok)["status"] == "stopped", 120, 3, "stopped")
        call("PATCH", f"/models/{mid}", tok, model)
    else:
        mid = call("POST", "/models", tok, model | {"name": a.name, "task": "chat_completions"})["id"]
    fit = call("GET", f"/models/{mid}/fit", tok)
    gib = 2**30
    est, avail = fit['estimated_bytes'] / gib, fit['available_bytes'] / gib
    print(f"fit: {fit['verdict']}, бюджет {est:.1f} GiB, доступно {avail:.1f} GiB")
    if fit["verdict"] == "nofit":
        raise SystemExit("FAIL: не помещается рядом с работающими моделями — возьмите GGUF меньше или --ctx меньше")

    before, t0 = mem_available(), time.time()
    call("POST", f"/models/{mid}/start", tok, {})

    def serving():
        m = call("GET", f"/models/{mid}", tok)
        if m["status"] == "error":
            raise SystemExit(f"FAIL start: {m.get('error', '')[-3000:]}")
        return m if m["status"] == "serving" else None
    m = wait(serving, 1200, 5, "serving")
    port = m["serving_port"]
    print(f"serving за {time.time() - t0:.0f} с на порту {port}; MemAvailable −{(before - mem_available()) / 2**30:.1f} GiB")

    body = {"model": a.name, "max_tokens": 512, "messages": [{"role": "user", "content": "Какая погода в Москве?"}],
            "tools": [{"type": "function", "function": {"name": "get_weather", "description": "погода в городе",
                       "parameters": {"type": "object", "properties": {"city": {"type": "string"}},
                                      "required": ["city"]}}}]}
    t1 = time.time()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:  # noqa: S310 — только 127.0.0.1
        resp = json.load(r)
    msg = resp["choices"][0]["message"]
    calls = [c["function"]["name"] for c in msg.get("tool_calls") or []]
    timings = resp.get("timings") or {}
    print(f"чат: {time.time() - t1:.1f} с, tool_calls={calls}, текст={bool(msg.get('content'))},"
          f" usage={resp.get('usage')}, генерация {timings.get('predicted_per_second', 0):.1f} ток/с")
    time.sleep(20)                                   # scrape 15 с
    try:
        mm = call("GET", f"/models/{mid}/metrics", tok)
        print(f"метрики CP: { {k: mm[k] for k in ('tokens_per_sec', 'itl_ms', 'active_requests', 'kv_cache_usage') if k in mm} }")
    except SystemExit as e:
        print(f"WARN метрики: {e}")

    ok = bool(calls or msg.get("content"))
    if not a.keep:
        call("POST", f"/models/{mid}/stop", tok)
        wait(lambda: call("GET", f"/models/{mid}", tok)["status"] == "stopped", 120, 3, "stopped")
        print("модель остановлена")
    print("OK: GGUF-модель в llama.cpp отвечает" if ok else "FAIL: пустой ответ")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
