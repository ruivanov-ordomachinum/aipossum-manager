#!/usr/bin/env python3
"""Гейт Этапа 4 (наблюдаемость; Keycloak перенесён на поздний этап решением 2026-11-08).

1. Метрики: dgx_model_* (recording rules, то, что видит UI) сверяются с сырыми метриками vLLM — счётчики и
   gauges напрямую с /metrics модели, TTFT p50/p95 — с histogram_quantile по сырым бакетам в тот же момент.
2. Алерт: временное правило gpu_temp_c (critical, for 1m) с порогом ниже текущей температуры → событие
   в /alerts/events; замер времени до события. Правило потом удаляется, событие закрывается.

Только чтение модели и одно временное правило в реестре; модель и шлюз не трогаются.
Запуск из ~/dgx-stage1:  python3 scripts/spark/gate4_observability.py [--name ornith-gate]
"""

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate2_ornith import call, login, wait  # noqa: E402

PROM = "http://127.0.0.1:9090"
RULE = "gate4-temp"


def prom(q):
    with urllib.request.urlopen(f"{PROM}/api/v1/query?" + urllib.parse.urlencode({"query": q}), timeout=10) as r:  # noqa: S310
        res = json.load(r)["data"]["result"]
    return float(res[0]["value"][1]) if res else None


def raw_metrics(port):
    """{имя: сумма по всем сериям} из /metrics модели."""
    out = {}
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=10) as r:  # noqa: S310
        for line in r.read().decode().splitlines():
            if line.startswith("#") or not line.strip():
                continue
            name, _, val = line.rpartition(" ")
            base = name.split("{", 1)[0]
            try:
                out[base] = out.get(base, 0.0) + float(val)
            except ValueError:
                pass
    return out


def close(a, b, rel=0.05, abs_=1e-6):
    return a is not None and b is not None and abs(a - b) <= max(abs_, rel * max(abs(a), abs(b)))


def check_metrics(tok, name):
    m = next((m for m in call("GET", "/models", tok) if m["name"] == name), None)
    if not m or m["status"] != "serving":
        raise SystemExit(f"FAIL: модель {name} не serving")
    mid, port = m["id"], m["serving_port"]
    sel = f'{{model_id="{mid}"}}'
    raw = raw_metrics(port)
    ok = True
    rows = [
        # (что, dgx_model_*, сырое значение, допуск)
        ("запросов всего", prom(f"dgx_model_requests_total{sel}"), raw.get("vllm:request_success_total"), 0.02),
        ("KV-usage", prom(f"dgx_model_kv_cache_usage{sel}"), raw.get("vllm:kv_cache_usage_perc"), 0.10),
        ("в работе", prom(f"dgx_model_active_requests{sel}"), raw.get("vllm:num_requests_running"), 0),
        ("очередь", prom(f"dgx_model_queue_depth{sel}"), raw.get("vllm:num_requests_waiting"), 0),
    ]
    for q in ("0.5", "0.95"):
        rec = prom(f"dgx_model_ttft_p{int(float(q) * 100)}_ms{sel}")
        direct = prom(f"1000 * histogram_quantile({q}, sum by (le) "
                      f"(rate(vllm:time_to_first_token_seconds_bucket{sel}[5m])))")
        rows.append((f"TTFT p{int(float(q) * 100)}, мс", rec, direct, 0.01))
    hits = prom(f"dgx_model_cache_hit_rate{sel}")
    hits_raw = prom(f"sum(rate(vllm:prefix_cache_hits_total{sel}[15m])) / "
                    f"clamp_min(sum(rate(vllm:prefix_cache_queries_total{sel}[15m])), 1e-9)")
    rows.append(("prefix cache hit", hits, hits_raw, 0.01))
    for what, a, b, tol in rows:
        nan = a is not None and b is not None and a != a and b != b      # оба NaN — нет запросов за окно, совпадают
        good = nan or (a == b if tol == 0 else close(a, b, tol))
        # счётчик и gauges читаются в разные моменты (scrape 15 с): при нагрузке возможен сдвиг
        print(f"  {'OK ' if good else 'РАЗН'} {what}: UI {a} | vLLM {b}")
        ok = ok and good
    return ok


def check_alert(tok):
    nodes = call("GET", "/nodes", tok)
    temp = prom("max(dgx_node_gpu_temp_c)")
    if not nodes or not temp:
        raise SystemExit("FAIL: нет узла или dgx_node_gpu_temp_c")
    thr = max(1, int(temp) - 5)
    if any(r["id"] == RULE for r in call("GET", "/alerts/rules", tok)):
        call("DELETE", f"/alerts/rules/{RULE}", tok)
    t0 = time.time()
    call("POST", "/alerts/rules", tok, {"id": RULE, "severity": "critical", "metric": "gpu_temp_c",
                                        "threshold": thr, "scope": "node"})
    print(f"  правило {RULE}: gpu_temp_c >= {thr} (сейчас {temp:.0f} °C), for 1m")
    try:
        ev = wait(lambda: next((e for e in call("GET", "/alerts/events?state=open", tok) if e.get("rule_id") == RULE),
                               None), 240, 5, "событие алерта")
        dt = time.time() - t0
        print(f"  событие {ev['state']} на узле {ev.get('node_id', '?')}, значение {ev['value']}: "
              f"{dt:.0f} с от создания правила (из них 60 с — for, до 15 с — reload, до 15 с — оценка, до 15 с — опрос CP)")
        return dt <= 60 + 60
    finally:
        call("DELETE", f"/alerts/rules/{RULE}", tok)
        print(f"  правило {RULE} удалено, его событие закрыто")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="ornith-gate")
    a = ap.parse_args()
    tok = login()
    print("== 1/2 метрики UI ↔ сырые метрики vLLM")
    m_ok = check_metrics(tok, a.name)
    print("== 2/2 порог → событие алерта в UI")
    a_ok = check_alert(tok)
    ok = m_ok and a_ok
    print("OK: гейт Этапа 4 (наблюдаемость) пройден" if ok else "FAIL: см. строки выше")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
