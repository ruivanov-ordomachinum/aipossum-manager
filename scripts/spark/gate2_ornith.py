#!/usr/bin/env python3
"""Гейт Этапа 2: второй экземпляр ornith-1.5 через новую систему, с теми же образом, флагами и патчами,
что у контейнера прототипа. Прототип только читается (docker inspect), не останавливается.

Запуск на Spark из ~/dgx-stage1:  python3 scripts/spark/gate2_ornith.py [--keep]
Шаги: окружение (локальный образ, verify) → модель из inspect прототипа → /fit → start → serving →
чат с tool call на 127.0.0.1:<port> → stop → память вернулась. Секреты не печатаются.
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = "http://127.0.0.1:8080/api/v1"
PROTO = "dgxkit-ornith-1.5"
FIELD_FLAGS = {"--max-model-len": "context_length", "--kv-cache-memory-bytes": "kv_cache_bytes",
               "--kv-cache-dtype": "kv_cache_dtype", "--max-num-seqs": "n_parallel",
               "--chat-template": "chat_template", "--speculative-config": "speculative"}
DROP_FLAGS = {"--host", "--port", "--served-model-name"}
ENV_KEEP = {"MAX_JOBS", "NVCC_THREADS"}


def call(method, path, token, body=None, ok=(200, 201, 202)):
    req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r) if r.status != 204 else None
    except urllib.error.HTTPError as e:
        raise SystemExit(f"FAIL {method} {path}: HTTP {e.code} {e.read().decode()[:2000]}") from e


def login():
    """Токен выдаёт сам CP (пароль admin могли сменить); запуск — из каталога установки."""
    if os.path.exists(".venv/bin/dgx-cp"):
        r = subprocess.run([".venv/bin/dgx-cp", "admin-token"], capture_output=True, text=True, check=False,
                           env={**os.environ, "DGX_DATA_DIR": os.path.abspath("data")})
        if r.returncode == 0:
            return r.stdout.strip()
    pw = open("admin.pw").read().strip()
    req = urllib.request.Request(API + "/auth/login", data=json.dumps({"username": "admin", "password": pw}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.load(r)["access_token"]


def mem_available():
    for line in open("/proc/meminfo"):
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) * 1024
    return 0


def spec_from_prototype(name):
    info = json.loads(subprocess.check_output(["docker", "inspect", PROTO]))[0]
    args = list(info["Args"])
    if info["Path"] != "vllm" and args and args[0] == "vllm":
        args = args[1:]
    assert args[0] == "serve", args[:3]
    weights, rest = args[1], args[2:]
    m = {"name": name, "task": "chat_completions", "extra_args": []}
    i = 0
    while i < len(rest):
        a = rest[i]
        flag, val, step = (*a.split("=", 1), 1) if "=" in a else (a, None, 1)
        takes = flag.startswith("--") and val is None and i + 1 < len(rest) and not rest[i + 1].startswith("--")
        if takes:
            val, step = rest[i + 1], 2
        if flag in DROP_FLAGS:
            pass
        elif flag in FIELD_FLAGS:
            k = FIELD_FLAGS[flag]
            m[k] = json.loads(val) if k == "speculative" else int(val) if k in ("context_length", "kv_cache_bytes",
                                                                                "n_parallel") else val
        else:
            m["extra_args"] += [flag] + ([val] if val is not None else [])
        i += step
    mounts = [{"source": x["Source"], "target": x["Destination"], "read_only": not x.get("RW", True)}
              for x in info["Mounts"] if x["Type"] == "bind"
              and (x["Source"].startswith("/home/rend/vllm-patches") or "/.cache/" in x["Source"])]
    env = {k: v for k, v in (e.split("=", 1) for e in info["Config"]["Env"]) if k in ENV_KEEP}
    size = int(subprocess.check_output(["du", "-sb", weights]).split()[0])
    m.update(weights={"source_kind": "local", "local_path": weights, "size_bytes": size}, mounts=mounts, env=env)
    return info["Config"]["Image"], m


def wait(pred, timeout, every=5, label=""):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(every)
    raise SystemExit(f"FAIL: timeout {label}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="ornith-gate")
    ap.add_argument("--keep", action="store_true", help="не останавливать модель в конце")
    a = ap.parse_args()
    tok = login()

    image, model = spec_from_prototype(a.name)
    print(f"прототип: образ {image}, веса {model['weights']['local_path']} ({model['weights']['size_bytes'] / 2**30:.1f} GiB),"
          f" mounts {len(model['mounts'])}, extra_args {len(model['extra_args'])}")
    engine, version = "vllm", image.split(":", 1)[1] if ":" in image else "latest"
    env_key = f"{engine}:{version}"
    node = call("GET", "/nodes", tok)[0]
    print(f"узел {node['name']} {node['status']}")

    call("POST", f"/engines/{engine}/{version}/install", tok,
         {"node_ids": [node["id"]], "image": image, "source": "build"})
    e = wait(lambda: (lambda e: e if e["status"] in ("ready", "error") else None)(
        call("GET", f"/engines/{engine}/{version}", tok)), 600, label="env install")
    print(f"окружение {env_key}: {e['status']} {e.get('image_digest', '')[:19]}")
    if e["status"] != "ready":
        ops = call("GET", "/operations?limit=5", tok)
        raise SystemExit(f"FAIL env: {[o.get('error') for o in ops if o['kind'] == 'env_install'][:1]}")

    existing = {m["name"]: m for m in call("GET", "/models", tok)}
    if a.name in existing:
        mid = existing[a.name]["id"]
        call("PATCH", f"/models/{mid}", tok, {k: v for k, v in model.items() if k not in ("name", "task")}
             | {"engine": env_key})
    else:
        mid = call("POST", "/models", tok, model | {"engine": env_key})["id"]
    fit = call("GET", f"/models/{mid}/fit", tok)
    print(f"fit: {fit['verdict']} ratio {fit['fit_ratio']} бюджет {fit['estimated_bytes'] / 2**30:.1f} GiB,"
          f" свободно {fit['available_bytes'] / 2**30:.1f} GiB")

    before = mem_available()
    t0 = time.time()
    call("POST", f"/models/{mid}/start", tok, {})

    def serving():
        m = call("GET", f"/models/{mid}", tok)
        if m["status"] == "error":
            raise SystemExit(f"FAIL start: {m.get('error', '')[-3000:]}")
        return m if m["status"] == "serving" else None
    m = wait(serving, 1200, 10, "serving")
    port = m["serving_port"]
    print(f"serving за {time.time() - t0:.0f} с на порту {port}; MemAvailable −{(before - mem_available()) / 2**30:.1f} GiB")

    body = {"model": a.name, "max_tokens": 256, "messages": [{"role": "user", "content": "Какая погода в Москве?"}],
            "tools": [{"type": "function", "function": {"name": "get_weather", "description": "погода в городе",
                       "parameters": {"type": "object", "properties": {"city": {"type": "string"}},
                                      "required": ["city"]}}}]}
    t1 = time.time()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        resp = json.load(r)
    msg = resp["choices"][0]["message"]
    calls = [c["function"]["name"] for c in msg.get("tool_calls") or []]
    print(f"чат: {time.time() - t1:.1f} с, tool_calls={calls}, reasoning={'да' if (msg.get('reasoning_content') or msg.get('reasoning')) else 'нет'},"
          f" usage={resp.get('usage')}")

    if a.keep:
        print(f"OK: модель оставлена работать (порт {port}); остановить — UI или POST /models/{mid}/stop")
        return
    after_start = mem_available()
    call("POST", f"/models/{mid}/stop", tok)
    wait(lambda: call("GET", f"/models/{mid}", tok)["status"] == "stopped", 120, 3, "stopped")
    time.sleep(5)
    print(f"stop: MemAvailable +{(mem_available() - after_start) / 2**30:.1f} GiB (до старта было {before / 2**30:.1f},"
          f" сейчас {mem_available() / 2**30:.1f} GiB)")
    print("OK: гейт Этапа 2 пройден" if calls else "WARN: модель ответила без tool call — проверить парсер")


if __name__ == "__main__":
    sys.exit(main())
