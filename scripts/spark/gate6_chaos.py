#!/usr/bin/env python3
"""Гейт 6, chaos-набор на одном узле: рестарт CP, рестарт агента, падение контейнера модели.

Всё время теста фоновый «клиент Flowboard» шлёт короткий чат в ornith-1.5 через шлюз :4000 (раз в 3 с,
max_tokens=1, master key из data/gateway/gateway.env — не печатается). ornith-gate и шлюз не трогаются;
роняется только тестовая модель gguf-gate (её создаёт gate5_llamacpp.py; не published, шлюз не перезапустится).

1. systemctl --user restart dgx-cp   → CP вернулся; модели serving, контейнеры и шлюз не перезапускались,
                                        новых переходов статуса нет.
2. systemctl --user restart dgx-agent → узел снова online; то же самое.
3. docker kill dgx-model-gguf-gate   → NF-3: CP сам перезапускает модель на том же узле и порту, она снова
                                        serving и отвечает (error = FAIL).
Итог OK, если ни один запрос «клиента» не упал и все три проверки сошлись.
Запуск из ~/dgx-stage1: python3 scripts/spark/gate6_chaos.py [--keep]  (без --keep gguf-gate в конце остановится)
"""

import argparse
import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate2_ornith import API, login  # noqa: E402

GW = "http://127.0.0.1:4000"
TEST = "gguf-gate"


def master_key():
    for line in Path("data/gateway/gateway.env").read_text().splitlines():
        if line.startswith("LITELLM_MASTER_KEY="):
            return line.split("=", 1)[1].strip().strip('"')
    raise SystemExit("FAIL: в data/gateway/gateway.env нет LITELLM_MASTER_KEY")


def api(method, path, tok, body=None):
    """None, если CP недоступен (во время рестарта) — вызывающий ждёт."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, method=method, data=data,  # noqa: S310 — только 127.0.0.1
                                 headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 — только 127.0.0.1
            return json.load(r) if r.status != 204 else {}
    except urllib.error.HTTPError as e:
        if e.code >= 500:
            return None
        raise SystemExit(f"FAIL {method} {path}: HTTP {e.code} {e.read().decode()[:500]}") from e
    except (urllib.error.URLError, ConnectionError, TimeoutError):
        return None


def wait_for(pred, timeout, label, every=1.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = pred()
        if v:
            return v, time.time() - t0
        time.sleep(every)
    raise SystemExit(f"FAIL: за {timeout} с не дождались: {label}")


def sh(*args):
    return subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603 — фиксированные команды


def started_at(name):
    r = sh("docker", "inspect", "-f", "{{.State.Running}} {{.State.StartedAt}} {{.RestartCount}}", name)
    return r.stdout.strip() if r.returncode == 0 else "absent"


class Client(threading.Thread):
    """Клиент Flowboard: короткий чат в ornith-1.5 через :4000; считает ответы и сбои по фазам."""

    def __init__(self, key):
        super().__init__(daemon=True)
        self.key, self.phase, self.stop = key, "старт", threading.Event()
        self.ok: dict[str, int] = {}
        self.fail: dict[str, list[str]] = {}

    def run(self):
        body = json.dumps({"model": "ornith-1.5", "max_tokens": 1,
                           "messages": [{"role": "user", "content": "ping"}]}).encode()
        while not self.stop.wait(3):
            ph = self.phase
            req = urllib.request.Request(GW + "/v1/chat/completions", data=body, headers={  # noqa: S310
                "Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310
                    json.load(r)
                self.ok[ph] = self.ok.get(ph, 0) + 1
            except Exception as e:  # noqa: BLE001
                self.fail.setdefault(ph, []).append(f"{type(e).__name__}: {str(e)[:120]}")


def snapshot(tok, models):
    """Статусы, число переходов, контейнеры моделей и шлюза — для сравнения до/после."""
    out = {}
    for name, m in models.items():
        cur = api("GET", f"/models/{m['id']}", tok) or {}
        tr = api("GET", f"/models/{m['id']}/transitions?limit=1000", tok) or []
        out[name] = (cur.get("status"), len(tr), started_at(f"dgx-model-{name}"))
    out["dgx-gateway"] = (None, None, started_at("dgx-gateway"))
    return out


def compare(before, after):
    bad = []
    for k, (st, n, c) in before.items():
        st2, n2, c2 = after[k]
        if st != st2:
            bad.append(f"{k}: статус {st} → {st2}")
        if n is not None and n != n2:
            bad.append(f"{k}: новых переходов {n2 - n}")
        if c != c2:
            bad.append(f"{k}: контейнер {c} → {c2}")
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    tok = login()
    models = {m["name"]: m for m in api("GET", "/models", tok)}
    if models.get("ornith-gate", {}).get("status") != "serving":
        raise SystemExit("FAIL: ornith-gate не serving — chaos-тест не запускаю")
    if TEST not in models:
        raise SystemExit(f"FAIL: нет {TEST} — сначала python3 scripts/spark/gate5_llamacpp.py --keep")
    gg = models[TEST]
    if gg["status"] != "serving":
        api("POST", f"/models/{gg['id']}/start", tok, {})
        wait_for(lambda: (api("GET", f"/models/{gg['id']}", tok) or {}).get("status") == "serving", 600,
                 f"{TEST} serving", 5)
    watch = {"ornith-gate": models["ornith-gate"], TEST: gg}
    node = api("GET", "/nodes", tok)[0]
    client = Client(master_key())
    client.start()
    time.sleep(7)
    results = []

    # 1. рестарт CP
    client.phase = "рестарт CP"
    before = snapshot(tok, watch)
    sh("systemctl", "--user", "restart", "dgx-cp")
    _, dt = wait_for(lambda: api("GET", "/models", tok) is not None, 120, "CP отвечает")
    wait_for(lambda: (api("GET", f"/nodes/{node['id']}", tok) or {}).get("status") == "online", 60, "узел online")
    time.sleep(10)                                    # пара heartbeat: CP сверил узел с реестром
    bad = compare(before, snapshot(tok, watch))
    print(f"1. рестарт CP: API снова через {dt:.1f} с; " + ("модели, контейнеры и шлюз не тронуты" if not bad
                                                           else "РАСХОЖДЕНИЯ: " + "; ".join(bad)))
    results.append(not bad)

    # 2. рестарт агента
    client.phase = "рестарт агента"
    before = snapshot(tok, watch)
    seen0 = (api("GET", f"/nodes/{node['id']}", tok) or {}).get("last_seen_ms", 0)
    sh("systemctl", "--user", "restart", "dgx-agent")
    def back():
        n = api("GET", f"/nodes/{node['id']}", tok)
        return n and n.get("status") == "online" and n.get("last_seen_ms", 0) > seen0 + 3000
    _, dt = wait_for(back, 120, "агент переподключился")
    time.sleep(10)
    bad = compare(before, snapshot(tok, watch))
    print(f"2. рестарт агента: узел снова на связи через {dt:.1f} с; " + (
        "модели, контейнеры и шлюз не тронуты" if not bad else "РАСХОЖДЕНИЯ: " + "; ".join(bad)))
    results.append(not bad)

    # 3. падение контейнера тестовой модели
    client.phase = f"падение {TEST}"
    cname = f"dgx-model-{TEST}"
    c0 = started_at(cname)
    gg_port = (api("GET", f"/models/{gg['id']}", tok) or {}).get("serving_port")
    sh("docker", "kill", cname)

    def settled():
        m = api("GET", f"/models/{gg['id']}", tok) or {}
        if m.get("status") == "error":
            return (f"FAIL: модель error «{(m.get('error') or '')[:160]}» — авто-рестарта не было", False)
        c = started_at(cname)
        if m.get("status") == "serving" and c.startswith("true") and c != c0:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{m['serving_port']}/health", timeout=5) as r:  # noqa: S310
                    if r.status != 200:
                        return None
            except Exception:  # noqa: BLE001 — ещё грузится
                return None
            tr = api("GET", f"/models/{gg['id']}/transitions?limit=5", tok) or []
            why = next((t["reason"] for t in tr if t["to_status"] == "queued"), "")
            port_ok = m["serving_port"] == gg_port
            return (f"снова serving на том же порту {m['serving_port']}" if port_ok
                    else f"serving, но порт сменился {gg_port} → {m['serving_port']}") + f" («{why}»)", port_ok
        return None
    (what, ok3), dt = wait_for(settled, 300, "модель снова serving после падения", 2)
    print(f"3. docker kill {cname}: через {dt:.0f} с {what}")
    results.append(ok3)

    client.phase = "конец"
    time.sleep(4)
    client.stop.set()
    client.join(timeout=130)
    fails = {k: v for k, v in client.fail.items() if v}
    total = sum(client.ok.values())
    print(f"клиент ornith-1.5 через :4000: {total} ответов, сбоев {sum(map(len, fails.values()))}"
          + (f" — {fails}" if fails else "") + f"; по фазам {client.ok}")
    orn = (api("GET", f"/models/{watch['ornith-gate']['id']}", tok) or {}).get("status")
    print(f"ornith-gate: {orn}")
    if not a.keep:
        m = api("GET", f"/models/{gg['id']}", tok) or {}
        if m.get("status") in ("queued", "loading", "serving"):
            api("POST", f"/models/{gg['id']}/stop", tok)
            print(f"{TEST} остановлена")
    ok = all(results) and not fails and orn == "serving"
    print("OK: chaos — рестарты CP и агента незаметны для моделей и клиента, упавшая модель поднялась сама"
          if ok else "FAIL: см. строки выше")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
