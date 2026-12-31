#!/usr/bin/env python3
"""Гейт «два настоящих Spark» (RT-1, NF-7): модель на втором узле через прямой линк, затем перенос при потере узла.

  python3 scripts/spark/gate7_twonode.py serve       — Qwen3-0.6B (HF, vllm:0.30.0) на spark-2: serving, чат CP
                                                       напрямую в движок (адрес узла), шлюз :4000 по временному имени,
                                                       метрики из Prometheus; модель остаётся запущенной
  python3 scripts/spark/gate7_twonode.py relocate    — пока скрипт ждёт, на втором Spark: systemctl --user stop dgx-agent;
                                                       CP через 30 с переносит модель на spark-1 → замер; потом
                                                       агент обратно: systemctl --user start dgx-agent
  python3 scripts/spark/gate7_twonode.py cleanup     — снять публикацию, остановить и удалить тестовую модель

Модели Flowboard (protected) не трогаются; шлюз в режиме «модели в БД» публикацию принимает без рестарта.
Запуск из ~/dgx-stage1 на первом Spark. Секреты (admin.pw, master key) не печатаются.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate2_ornith import login  # noqa: E402
from gate6_chaos import GW, api, master_key  # noqa: E402
from gate6_iron import http, verdict  # noqa: E402

NAME = "twonode-test"
SPEC = {"name": NAME, "engine": "vllm:0.30.0", "task": "chat_completions",
        "weights": {"source_kind": "hf", "hf": {"repo": "Qwen/Qwen3-0.6B"}, "size_bytes": 2 * 2**30},
        "context_length": 4096, "kv_cache_bytes": 2 * 2**30, "n_parallel": 2, "relocation_policy": "migrate",
        "extra_args": ["--gpu-memory-utilization", "0.06"]}


def nodes(tok):
    ns = {n["name"]: n for n in api("GET", "/nodes", tok) or []}
    if ns.get("spark-1", {}).get("status") != "online" or ns.get("spark-2", {}).get("status") != "online":
        raise SystemExit(f"FAIL: нужны spark-1 и spark-2 online: { {k: v['status'] for k, v in ns.items()} }")
    return ns


def model(tok):
    return next((m for m in api("GET", "/models", tok) or [] if m["name"] == NAME), None)


def wait_status(tok, mid, want, node=None, limit=45 * 60, every=10):
    t0 = time.time()
    while time.time() - t0 < limit:
        m = api("GET", f"/models/{mid}", tok) or {}
        if m.get("status") in want and (node is None or m.get("node_ids") == [node]):
            return m, time.time() - t0
        if m.get("status") == "error":
            return m, time.time() - t0
        time.sleep(every)
    return api("GET", f"/models/{mid}", tok) or {}, time.time() - t0


def serve(_a):
    tok = login()
    ns = nodes(tok)
    n2 = ns["spark-2"]
    print(f"spark-2: адрес {n2.get('address', '?')}")
    m = model(tok) or api("POST", "/models", tok, SPEC)
    if m["status"] not in ("queued", "loading", "serving"):
        api("POST", f"/models/{m['id']}/start", tok, {"node_id": n2["id"]})
    print("старт на spark-2 (первый раз: образ, скачивание весов, JIT FlashInfer — до 40 мин)…")
    m, took = wait_status(tok, m["id"], ("serving",), n2["id"])
    bad = verdict(m.get("status") == "serving" and m.get("node_ids") == [n2["id"]],
                  f"{NAME} serving на spark-2 за {took / 60:.1f} мин ({m.get('status')} {m.get('error', '')[-300:]})")
    if bad:
        return 1
    # чат CP → движок по адресу узла (nodeaddr.engine_base)
    req = urllib.request.Request(f"http://127.0.0.1:8080/api/v1/models/{m['id']}/chat", method="POST",  # noqa: S310
                                 data=json.dumps({"messages": [{"role": "user", "content": "Say OK."}], "max_tokens": 16,
                                                  "via": "engine"}).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310 — localhost
            body = r.read()
        bad += verdict(b"data:" in body, "чат CP → движок на spark-2 (прямой линк)")
    except Exception as e:  # noqa: BLE001
        bad += verdict(False, f"чат CP → движок на spark-2: {e}")
    # шлюз: временная публикация (в режиме «модели в БД» без рестарта)
    pubs = {g["name"] for g in api("GET", "/gateway/models", tok) or []}
    if NAME not in pubs:
        api("POST", "/gateway/models", tok, {"model_id": m["id"], "name": NAME})
    s = 0
    for _ in range(30):                     # синхронизация шлюза — раз в 3 с
        s, _b = http(GW + "/v1/chat/completions", {"model": NAME, "messages": [{"role": "user", "content": "Say OK."}],
                                                    "max_tokens": 8}, master_key())
        if s == 200:
            break
        time.sleep(3)
    bad += verdict(s == 200, f"шлюз :4000 → {NAME} на spark-2 ({s})")
    time.sleep(30)                          # Prometheus: http_sd + recording rules
    mm = api("GET", f"/models/{m['id']}/metrics", tok) or {}
    print(f"метрики из Prometheus: { {k: v for k, v in mm.items() if k != 'model_id'} }")
    bad += verdict(bool(mm), "Prometheus скрейпит движок на spark-2")
    return 1 if bad else 0


def relocate(_a):
    tok = login()
    ns = nodes(tok)
    n1, n2 = ns["spark-1"]["id"], ns["spark-2"]["id"]
    m = model(tok)
    if not m or m["status"] != "serving" or m.get("node_ids") != [n2]:
        raise SystemExit("FAIL: сначала serve — модель должна работать на spark-2")
    print("СЕЙЧАС на втором Spark: systemctl --user stop dgx-agent   (жду до 10 мин)")
    t0 = None
    for _ in range(300):
        if (api("GET", "/nodes", tok) or [{}]) and next(
                (n for n in api("GET", "/nodes", tok) if n["id"] == n2), {}).get("status") != "online":
            t0 = time.time()
            break
        time.sleep(2)
    if t0 is None:
        raise SystemExit("FAIL: spark-2 не ушёл в offline за 10 мин")
    print("spark-2 offline — жду перенос на spark-1")
    m, took = wait_status(tok, m["id"], ("serving",), n1, limit=20 * 60, every=3)
    tr = api("GET", f"/models/{m['id']}/transitions", tok) or []
    print("переходы:", " ← ".join(f"{t['to_status']} ({t['reason']})" for t in tr[:5]))
    bad = verdict(m.get("status") == "serving" and m.get("node_ids") == [n1],
                  f"перенос на spark-1: {m.get('status')} через {took:.0f} с после offline")
    s, _b = http(GW + "/v1/chat/completions", {"model": NAME, "messages": [{"role": "user", "content": "Say OK."}],
                                                "max_tokens": 8}, master_key())
    bad += verdict(s == 200, f"шлюз :4000 → {NAME} после переноса ({s})")
    print("Верните агента на втором Spark: systemctl --user start dgx-agent")
    return 1 if bad else 0


def cleanup(_a):
    tok = login()
    m = model(tok)
    if not m:
        print("нет тестовой модели")
        return 0
    for g in api("GET", "/gateway/models", tok) or []:
        if g["name"] == NAME:
            api("DELETE", f"/gateway/models/{NAME}", tok)
    if m["status"] in ("queued", "loading", "serving", "needs_relocation"):
        api("POST", f"/models/{m['id']}/stop", tok)
        wait_status(tok, m["id"], ("stopped", "validated"), limit=180, every=3)
    api("DELETE", f"/models/{m['id']}", tok)
    if model(tok):
        print(f"FAIL: {NAME} осталась в реестре (DELETE не прошёл — см. journalctl --user -u dgx-cp)")
        return 1
    print(f"OK: {NAME} снята с публикации, остановлена и удалена (веса в кэше HF узла остаются)")
    return 0


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    for c in ("serve", "relocate", "cleanup"):
        sub.add_parser(c)
    a = p.parse_args()
    sys.exit({"serve": serve, "relocate": relocate, "cleanup": cleanup}[a.cmd](a))


if __name__ == "__main__":
    main()
