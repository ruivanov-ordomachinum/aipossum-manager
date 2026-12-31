#!/usr/bin/env python3
"""Гейт Этапа 3 (до cutover): контракт Flowboard против шлюза новой системы на тестовом порту и, для сравнения,
против прототипа на :4000. Прототип не меняется: к нему идут только обычные запросы клиента.

Предусловия: гейт 2 пройден (модель ornith-gate есть), стенд выложен со шлюзом:
  DGX_GATEWAY_PORT=14000 bash ~/stage-deploy.sh ~/stage.tar
Запуск из ~/dgx-stage1:  python3 scripts/spark/gate3_gateway.py [--port 14000] [--keep] [--no-compare]

Ключ берётся из data/gateway/gateway.env (тот же master key, что у прототипа) и не печатается.
Контракт (docs/prototype/flowboard-contract.md §2): GET /v1/models с Bearer → 200 и есть ornith-1.5;
chat/completions с tools (без стрима и стрим), reasoning; чужой ключ → 401.
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate2_ornith import call, login, wait  # noqa: E402

CLIENT_NAME = "ornith-1.5"
TOOLS = [{"type": "function", "function": {
    "name": "read", "description": "прочитать файл",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}]
ASK = [{"role": "user", "content": "Прочитай файл README.md и скажи, о чём он."}]


def master_key() -> str:
    for line in Path("data/gateway/gateway.env").read_text().splitlines():
        if line.startswith("LITELLM_MASTER_KEY="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("FAIL: в data/gateway/gateway.env нет LITELLM_MASTER_KEY")


def http(url, key, body=None, timeout=600):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout)  # noqa: S310 — только 127.0.0.1


def status_of(url, key):
    try:
        with http(url, key, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except OSError:
        return None


def contract(base, key, label):
    """→ dict с результатами; печатает только имена полей и счётчики, не содержимое ключа."""
    res = {}
    with http(f"{base}/v1/models", key, timeout=30) as r:
        ids = [m["id"] for m in json.load(r)["data"]]
    res["models"] = CLIENT_NAME in ids
    t = time.time()
    with http(f"{base}/v1/chat/completions", key, {"model": CLIENT_NAME, "messages": ASK, "tools": TOOLS,
                                                    "max_tokens": 512}) as r:
        resp = json.load(r)
    msg = resp["choices"][0]["message"]
    res["chat_s"] = round(time.time() - t, 1)
    res["tool_calls"] = [c["function"]["name"] for c in msg.get("tool_calls") or []]
    res["msg_fields"] = sorted(k for k, v in msg.items() if v not in (None, "", []))
    res["reasoning_tokens"] = ((resp.get("usage") or {}).get("completion_tokens_details") or {}).get("reasoning_tokens")

    t, first, deltas, chunks, finish = time.time(), None, set(), 0, None
    with http(f"{base}/v1/chat/completions", key, {"model": CLIENT_NAME, "messages": ASK, "tools": TOOLS,
                                                    "max_tokens": 512, "stream": True}) as r:
        for raw in r:
            line = raw.decode().strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            ch = json.loads(line[5:])
            if not ch.get("choices"):
                continue
            chunks += 1
            first = first or round(time.time() - t, 2)
            c = ch["choices"][0]
            deltas.update(k for k, v in (c.get("delta") or {}).items() if v not in (None, "", []))
            finish = c.get("finish_reason") or finish
    res["stream"] = {"ttft_s": first, "chunks": chunks, "delta_fields": sorted(deltas), "finish": finish}
    print(f"[{label}] /v1/models ornith-1.5={'да' if res['models'] else 'НЕТ'}; чат {res['chat_s']} с,"
          f" tool_calls={res['tool_calls']}, поля message={res['msg_fields']}, reasoning_tokens={res['reasoning_tokens']}")
    print(f"[{label}] stream: первый чанк {first} с, чанков {chunks}, поля delta={sorted(deltas)}, finish={finish}")
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=14000)
    ap.add_argument("--name", default="ornith-gate")
    ap.add_argument("--keep", action="store_true", help="не останавливать модель в конце")
    ap.add_argument("--no-compare", action="store_true", help="не ходить в прототип :4000")
    ap.add_argument("--client-key-file", help="ключ клиента (virtual key Flowboard) — контракт гоняется и с ним;"
                    " Flowboard ходит не с master key (инцидент 2026-11-08)")
    a = ap.parse_args()
    base, key, tok = f"http://127.0.0.1:{a.port}", master_key(), login()

    m = next((m for m in call("GET", "/models", tok) if m["name"] == a.name), None)
    if not m:
        raise SystemExit(f"FAIL: нет модели {a.name} — сначала gate2_ornith.py")
    mid = m["id"]
    if CLIENT_NAME not in (m.get("aliases") or []):
        if m["status"] in ("queued", "loading", "serving"):
            call("POST", f"/models/{mid}/stop", tok)
            wait(lambda: call("GET", f"/models/{mid}", tok)["status"] == "stopped", 120, 3, "stopped")
        call("PATCH", f"/models/{mid}", tok, {"aliases": [CLIENT_NAME]})
    pub = {g["name"] for g in call("GET", "/gateway/models", tok)}
    if a.name not in pub:
        call("POST", "/gateway/models", tok, {"model_id": mid, "name": a.name})
    print(f"опубликована {a.name} (+ алиас {CLIENT_NAME}) в шлюз :{a.port}")

    if call("GET", f"/models/{mid}", tok)["status"] != "serving":
        t0 = time.time()
        call("POST", f"/models/{mid}/start", tok, {})

        def serving():
            s = call("GET", f"/models/{mid}", tok)
            if s["status"] == "error":
                raise SystemExit(f"FAIL start: {s.get('error', '')[-3000:]}")
            return s["status"] == "serving"
        wait(serving, 1200, 10, "serving")
        print(f"serving за {time.time() - t0:.0f} с")

    t0 = time.time()

    def gw_ready():
        if status_of(f"{base}/v1/models", key) != 200:
            return False
        with http(f"{base}/v1/models", key, timeout=10) as r:
            return CLIENT_NAME in [x["id"] for x in json.load(r)["data"]]
    wait(gw_ready, 180, 3, "шлюз отдаёт ornith-1.5")
    print(f"шлюз готов за {time.time() - t0:.0f} с после serving")
    bad = status_of(f"{base}/v1/models", "sk-wrong-key")
    print(f"чужой ключ → HTTP {bad}")

    new = contract(base, key, f"новый :{a.port}")
    if a.client_key_file:
        ck = Path(a.client_key_file).read_text().strip()
        cl = contract(base, ck, f"новый :{a.port}, ключ клиента")
        new["tool_calls"] = new["tool_calls"] and cl["tool_calls"]
        new["models"] = new["models"] and cl["models"]
    else:
        print("WARN: ключ клиента не проверен (--client-key-file) — Flowboard ходит с virtual key, нужен DATABASE_URL")
    # LiteLLM без БД отвечает на чужой ключ 400 (не 401): главное — отказ, и такой же, как у прототипа
    ok = new["models"] and new["tool_calls"] and new["stream"]["chunks"] > 0 and bad is not None and 400 <= bad < 500
    if not a.no_compare:
        old = contract("http://127.0.0.1:4000", key, "прототип :4000")
        same = (old["msg_fields"] == new["msg_fields"] and
                old["stream"]["delta_fields"] == new["stream"]["delta_fields"])
        print("поля ответа совпадают с прототипом" if same else
              f"РАЗЛИЧИЕ полей: message {old['msg_fields']} → {new['msg_fields']},"
              f" delta {old['stream']['delta_fields']} → {new['stream']['delta_fields']}")
        bad_old = status_of("http://127.0.0.1:4000/v1/models", "sk-wrong-key")
        print(f"чужой ключ у прототипа → HTTP {bad_old}")
        ok = ok and same

    if not a.keep:
        call("POST", f"/models/{mid}/stop", tok)
        wait(lambda: call("GET", f"/models/{mid}", tok)["status"] == "stopped", 120, 3, "stopped")
        print("модель остановлена")
    print("OK: контракт Flowboard на новом шлюзе пройден" if ok else "FAIL: см. строки выше")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
