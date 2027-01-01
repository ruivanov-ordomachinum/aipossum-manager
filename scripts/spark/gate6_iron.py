#!/usr/bin/env python3
"""Гейт 6 — проверки на железе, которых нет в автотестах (TESTING.md, строки 🟡). Запуск на Spark из ~/dgx-stage1:

  python3 scripts/spark/gate6_iron.py overhead [--seconds 60]   NF-1: CPU агента и CP, задержка телеметрии до API
  python3 scripts/spark/gate6_iron.py contract [--model ornith-1.5]
                                                RT-12/RT-27: /v1/models, chat (обычный и стрим), /v1/completions,
                                                /v1/embeddings через :4000 и через CP /gateway/v1 (master key)
  python3 scripts/spark/gate6_iron.py restore-drill            NF-3: последний бэкап → отдельный CP на :18180 из копии
                                                (без шлюза, Prometheus, бэкапов и gRPC) → /readyz и те же модели;
                                                замер RTO; рабочая система не трогается
  python3 scripts/spark/gate6_iron.py reboot-check             NF-9: после перезагрузки узла — юниты active, readyz,
                                                узел online, защищённые модели serving, шлюз отвечает
  python3 scripts/spark/gate6_iron.py env-time --image REF     NF-10: время docker pull (образа ещё нет на узле), ≤ 45 мин
  python3 scripts/spark/gate6_iron.py coexist [--engine vllm:X] [--keep]
                                                RT-15: Qwen3-0.6B (HF) на другой версии vLLM (по умолчанию — любое
                                                готовое окружение vllm, на котором сейчас нет serving-моделей) рядом
                                                с serving-моделью vLLM — обе отвечают; потом остановка и удаление

Только чтение и временные ресурсы: модели и шлюз не перезапускаются, секреты (master key, admin.pw) не печатаются.
Итог каждой команды — строка PASS/FAIL; вывод можно вставить в docs/spark/stage6-*.md.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate2_ornith import API, login  # noqa: E402
from gate6_chaos import GW, api, master_key, sh  # noqa: E402

CP = API.rsplit("/api/v1", 1)[0]


def http(url, body=None, key=None, timeout=120, method=None):
    """→ (status, тело-bytes). Ошибки HTTP — как статус, а не исключение."""
    h = {"Content-Type": "application/json"}
    if key:
        h["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, method=method or ("POST" if body is not None else "GET"),  # noqa: S310 — localhost
                                 data=json.dumps(body).encode() if body is not None else None, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError) as e:
        return 0, str(e).encode()


def verdict(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    return 0 if ok else 1


# ── NF-1 ─────────────────────────────────────────────────────────────────
def _pid(unit):
    r = sh("systemctl", "--user", "show", "-p", "MainPID", "--value", unit)
    pid = int(r.stdout.strip() or 0)
    return pid or None


def _cpu_ticks(pid):
    f = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return int(f[11]) + int(f[12])          # utime + stime


def overhead(a):
    tok = login()
    pids = {u: _pid(u) for u in ("dgx-agent", "dgx-cp")}
    if not all(pids.values()):
        return verdict(False, f"юниты не запущены: {pids}")
    serving = [m["name"] for m in api("GET", "/models", tok) or [] if m["status"] == "serving"]
    hz, ncpu = os.sysconf("SC_CLK_TCK"), os.cpu_count() or 1
    t0 = {u: _cpu_ticks(p) for u, p in pids.items()}
    lat = []
    end = time.time() + a.seconds
    while time.time() < end:
        for n in api("GET", "/nodes", tok) or []:
            ts = (n.get("telemetry") or {}).get("ts_ms")
            if ts:
                lat.append(time.time() * 1000 - ts)
        time.sleep(2)
    used = {u: (_cpu_ticks(p) - t0[u]) / hz for u, p in pids.items()}
    pct = {u: round(100 * s / a.seconds, 2) for u, s in used.items()}          # % одного ядра
    node_pct = {u: round(v / ncpu, 3) for u, v in pct.items()}                 # % узла (все ядра)
    print(f"моделей serving: {len(serving)} {serving}")
    print(f"CPU за {a.seconds} с, % одного ядра: {pct}; % узла ({ncpu} ядер): {node_pct}")
    if lat:
        print(f"возраст телеметрии в API: медиана {sorted(lat)[len(lat) // 2]:.0f} мс, максимум {max(lat):.0f} мс")
    limit = 5 if serving else 2
    return verdict(node_pct["dgx-agent"] < limit and (not lat or max(lat) < 5000),
                   f"NF-1: агент {node_pct['dgx-agent']}% узла (порог {limit}%), телеметрия ≤ 5 с")


# ── RT-12 / RT-27 ────────────────────────────────────────────────────────
def contract(a):
    key, bad = master_key(), 0
    for base, label in ((GW + "/v1", ":4000"), (CP + "/gateway/v1", "CP /gateway/v1")):
        s, b = http(base + "/models", key=key)
        names = [m["id"] for m in json.loads(b).get("data", [])] if s == 200 else []
        bad += verdict(s == 200 and a.model in names, f"{label} GET /models ({s}, есть {a.model})")
        msg = [{"role": "user", "content": "Say OK."}]
        s, b = http(base + "/chat/completions", {"model": a.model, "messages": msg, "max_tokens": 8}, key)
        bad += verdict(s == 200 and json.loads(b)["choices"], f"{label} chat ({s})")
        s, b = http(base + "/chat/completions", {"model": a.model, "messages": msg, "max_tokens": 8, "stream": True}, key)
        bad += verdict(s == 200 and b.count(b"data:") >= 2 and b"[DONE]" in b, f"{label} chat stream ({s})")
        s, b = http(base + "/completions", {"model": a.model, "prompt": "1, 2, 3,", "max_tokens": 8}, key)
        bad += verdict(s == 200 and json.loads(b)["choices"][0].get("text") is not None, f"{label} completions ({s})")
        s, _ = http(base + "/models", key="sk-wrong-key")
        bad += verdict(s in (400, 401), f"{label} чужой ключ → {s}")
    # embeddings последними: 404 от чат-модели при включённом cooldown снимал deployment на 5 с (2026-11-10)
    for base, label in ((GW + "/v1", ":4000"), (CP + "/gateway/v1", "CP /gateway/v1")):
        s, b = http(base + "/embeddings", {"model": a.model, "input": "hello"}, key)
        if s == 200:
            bad += verdict(len(json.loads(b)["data"][0]["embedding"]) > 0, f"{label} embeddings")
        else:   # chat-модель в vLLM без --task embed отдаёт 400/404 — это не сбой шлюза
            print(f"n/a  {label} embeddings: {s} (модель не embedding; для RT-11 нужна отдельная embed-модель)")
    s, _ = http(GW + "/v1/chat/completions", {"model": a.model, "messages": [{"role": "user", "content": "Say OK."}],
                                               "max_tokens": 8}, key)
    bad += verdict(s == 200, f":4000 chat сразу после ошибки клиента ({s}; 429 = cooldown роутера)")
    return 1 if bad else 0


# ── NF-3 ─────────────────────────────────────────────────────────────────
def restore_drill(a):
    backs = sorted(Path("data/backups").glob("dgx-backup-*.tar.gz*"))
    if not backs:
        return verdict(False, "бэкапов нет")
    arch = backs[-1]
    tok = login()
    live = sorted(m["name"] for m in api("GET", "/models", tok) or [])
    tmp = Path(tempfile.mkdtemp(prefix="dgx-restore-drill-"))
    proc = None
    try:
        t0 = time.time()
        packed = arch
        if arch.suffix == ".age":                        # спросит секретный ключ
            packed = tmp / "b.tar.gz"
            subprocess.run([".venv/bin/dgx-cp", "backup-open", str(arch), str(packed)], check=True)  # noqa: S603
        subprocess.run(["tar", "-xzf", str(packed), "-C", str(tmp)], check=True)  # noqa: S603, S607
        data = tmp / "data"
        data.mkdir(mode=0o700)
        for name in ("registry.sqlite", "keys", "pki"):
            if (tmp / name).exists():
                shutil.move(str(tmp / name), str(data / name))
        con = sqlite3.connect(f"file:{data / 'registry.sqlite'}?mode=ro", uri=True)
        in_backup = sorted(r[0] for r in con.execute("SELECT name FROM model"))
        con.close()
        # без шлюза, Prometheus, бэкапов, gRPC и экспортёра: этот CP ничем не управляет, только читает копию
        env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", str(tmp)), "DGX_DATA_DIR": str(data),
               "DGX_GRPC_LISTEN": "", "DGX_METRICS_LISTEN": "", "DGX_BACKUPS": "0", "DGX_COOKIE_SECURE": "0",
               "DGX_LOG_FORMAT": "text"}
        proc = subprocess.Popen([".venv/bin/dgx-cp", "serve", "--port", "18180"], env=env,  # noqa: S603
                                stdout=subprocess.DEVNULL, stderr=open(tmp / "cp.log", "w"))
        ready = None
        while time.time() - t0 < 300 and ready is None:
            s, _ = http("http://127.0.0.1:18180/readyz", timeout=3)
            ready = time.time() - t0 if s == 200 else None
            time.sleep(0.5)
        if ready is None:
            return verdict(False, f"копия CP не поднялась за 300 с (лог {tmp / 'cp.log'})")
        pw = Path("admin.pw").read_text().strip()
        s, b = http("http://127.0.0.1:18180/api/v1/auth/login", {"username": "admin", "password": pw})
        restored = []
        if s == 200:
            t = json.loads(b)["access_token"]
            s, b = http("http://127.0.0.1:18180/api/v1/models", key=t)
            restored = sorted(m["name"] for m in json.loads(b)) if s == 200 else []
        print(f"архив {arch.name}, {arch.stat().st_size / 2**20:.1f} МБ; CP из копии готов за {ready:.1f} с")
        print(f"модели: в архиве {len(in_backup)}, в копии {len(restored)}; вход админа {'ok' if s == 200 else s}")
        # с рабочей системой сравниваем только для сведения: после бэкапа модели могли добавить/удалить
        if gone := sorted(set(in_backup) - set(live)):
            print("  удалены после бэкапа:", ", ".join(gone))
        if new := sorted(set(live) - set(in_backup)):
            print("  добавлены после бэкапа (их в копии нет):", ", ".join(new))
        same = set(restored) == set(in_backup)
        return verdict(ready <= 300 and same, f"NF-3 restore: RTO {ready:.0f} с ≤ 300, реестр и вход восстановлены")
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(20)
            except subprocess.TimeoutExpired:
                proc.kill()
        if a.keep:
            print("оставлено:", tmp)
        else:
            shutil.rmtree(tmp, ignore_errors=True)


# ── NF-9 ─────────────────────────────────────────────────────────────────
def reboot_check(_a):
    up = float(Path("/proc/uptime").read_text().split()[0])
    bad = 0
    print(f"узел работает {up / 60:.1f} мин после загрузки")
    for u in ("dgx-cp", "dgx-agent"):
        r = sh("systemctl", "--user", "is-active", u)
        bad += verdict(r.stdout.strip() == "active", f"{u} active")
    bad += verdict(sh("loginctl", "show-user", os.environ.get("USER", ""), "-p", "Linger").stdout.strip() == "Linger=yes",
                   "linger включён (сервисы стартуют без входа)")
    s, _ = http(CP + "/readyz")
    bad += verdict(s == 200, f"/readyz {s}")
    tok = login()
    nodes = api("GET", "/nodes", tok) or []
    bad += verdict(any(n["status"] == "online" for n in nodes), "узел online")
    boot_ms = (time.time() - up) * 1000
    for m in api("GET", "/models", tok) or []:
        if m.get("protected"):
            tr = api("GET", f"/models/{m['id']}/transitions", tok) or []
            back = [t["ts_ms"] for t in tr if t["to_status"] == "serving" and t["ts_ms"] > boot_ms]
            took = f", serving через {(min(back) - boot_ms) / 1000:.0f} с после загрузки" if back else ""
            bad += verdict(m["status"] == "serving", f"защищённая {m['name']}: {m['status']}{took}")
    s, _ = http(GW + "/v1/models", key=master_key())
    bad += verdict(s == 200, f"шлюз :4000 /v1/models {s}")
    return 1 if bad else 0


# ── NF-10 ────────────────────────────────────────────────────────────────
def env_time(a):
    if sh("docker", "image", "inspect", a.image).returncode == 0:
        return verdict(False, f"{a.image} уже есть на узле — замер pull бессмыслен (возьмите другой тег)")
    t0 = time.time()
    r = subprocess.run(["docker", "pull", a.image], check=False, capture_output=True, text=True)  # noqa: S603, S607
    took = time.time() - t0
    print(r.stdout[-2000:], r.stderr[-2000:], sep="")
    fresh, cached = r.stdout.count("Pull complete"), r.stdout.count("Already exists")
    print(f"слоёв скачано {fresh}, уже было на узле {cached}")
    if r.returncode == 0 and fresh == 0:
        return verdict(False, f"{a.image}: все слои уже были на узле (общие с другими образами) — замер не показателен")
    size = sh("docker", "image", "inspect", "-f", "{{.Size}}", a.image).stdout.strip()
    print(f"pull {a.image}: {took / 60:.1f} мин, {int(size or 0) / 2**30:.1f} ГиБ")
    if r.returncode == 0 and not a.keep:
        sh("docker", "image", "rm", a.image)
    # NF-10: ≤ 20 мин при прогретом кэше, ≤ 45 мин на чистом узле; pull из реестра — случай чистого узла
    return verdict(r.returncode == 0 and took <= 45 * 60, f"NF-10 (чистый узел, pull): {took / 60:.1f} мин ≤ 45")


# ── RT-15 ────────────────────────────────────────────────────────────────
COEXIST = {"name": "coexist-qwen06", "task": "chat_completions",
           "weights": {"source_kind": "hf", "hf": {"repo": "Qwen/Qwen3-0.6B"}, "size_bytes": 2 * 2**30},
           "context_length": 4096, "kv_cache_bytes": 2 * 2**30, "n_parallel": 2,
           "extra_args": ["--gpu-memory-utilization", "0.06"]}


def coexist(a):
    tok = login()
    ready = [e["env_id"] for e in api("GET", "/engines", tok) or []
             if e["env_id"].startswith("vllm:") and e.get("status") in ("ready", "installed")]
    models = api("GET", "/models", tok) or []
    busy = {m["engine"] for m in models if m["status"] == "serving"}
    engine = a.engine or next((e for e in ready if e not in busy), None)
    if not engine or engine not in ready:
        return verdict(False, f"нет готового окружения vLLM без serving-моделей (готовы: {ready}) — укажите --engine")
    other = [m for m in models if m["status"] == "serving" and m["engine"].startswith("vllm:") and m["engine"] != engine]
    if not other:
        return verdict(False, f"нет serving-модели на другой версии vLLM, чем {engine}")
    print(f"вторая версия: {engine}; рядом: {', '.join(x['name'] + ' (' + x['engine'] + ')' for x in other)}")
    m = next((x for x in models if x["name"] == COEXIST["name"]), None) \
        or api("POST", "/models", tok, {**COEXIST, "engine": engine})
    try:
        if m["status"] != "serving":
            api("POST", f"/models/{m['id']}/start", tok)
        t0 = time.time()
        while time.time() - t0 < 40 * 60:              # первый запуск: скачивание весов + JIT FlashInfer
            cur = api("GET", f"/models/{m['id']}", tok) or {}
            if cur.get("status") in ("serving", "error", "stopped"):
                break
            time.sleep(10)
        if cur.get("status") != "serving":
            return verdict(False, f"{COEXIST['name']}: {cur.get('status')} {cur.get('error', '')}")
        print(f"{COEXIST['name']} serving на :{cur['serving_port']} за {(time.time() - t0) / 60:.1f} мин")
        bad = 0
        for x in (cur, *other):
            port = x["serving_port"]
            s, b = http(f"http://127.0.0.1:{port}/v1/chat/completions",
                        {"model": x["name"], "messages": [{"role": "user", "content": "Say OK."}], "max_tokens": 8})
            bad += verdict(s == 200, f"{x['name']} ({x['engine']}) отвечает: {s}")
        imgs = {sh("docker", "inspect", "-f", "{{.Config.Image}}", f"dgx-model-{x['name']}").stdout.strip()
                for x in (cur, *other)}
        print("образы контейнеров:", sorted(imgs))
        return verdict(not bad and len(imgs) >= 2, "RT-15: две версии vLLM работают одновременно")
    finally:
        if not a.keep:  # уборка не должна скрывать исходную ошибку (api() завершает скрипт на 4xx)
            try:
                if (api("GET", f"/models/{m['id']}", tok) or {}).get("status") in ("serving", "loading", "queued"):
                    api("POST", f"/models/{m['id']}/stop", tok)
                for _ in range(60):
                    if (api("GET", f"/models/{m['id']}", tok) or {}).get("status") not in ("serving", "loading", "queued"):
                        break
                    time.sleep(2)
                api("DELETE", f"/models/{m['id']}", tok)
            except SystemExit as e:
                print("уборка:", e)
            print(f"{COEXIST['name']} остановлена и удалена (веса остались в кэше HF — страница «Веса»)")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("overhead")
    s.add_argument("--seconds", type=int, default=60)
    s = sub.add_parser("contract")
    s.add_argument("--model", default="ornith-1.5")
    s = sub.add_parser("restore-drill")
    s.add_argument("--keep", action="store_true")
    sub.add_parser("reboot-check")
    s = sub.add_parser("coexist")
    s.add_argument("--engine", default="")
    s.add_argument("--keep", action="store_true")
    s = sub.add_parser("env-time")
    s.add_argument("--image", required=True)
    s.add_argument("--keep", action="store_true")
    a = p.parse_args()
    return {"overhead": overhead, "contract": contract, "restore-drill": restore_drill, "reboot-check": reboot_check,
            "env-time": env_time, "coexist": coexist}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
