#!/usr/bin/env python3
"""Гейт Этапа 5 — термо-политика на одном узле (NF-6; решение 2026-11-08: модель клиентов защищена).

Сценарий без реального нагрева: временное правило gpu_temp_c critical с порогом ниже текущей температуры.
1. ornith-gate (модель клиентов) должна быть protected — иначе FAIL до любых действий.
2. Запускается незащищённая GGUF-модель gguf-gate (создаёт gate5_llamacpp.py).
3. Правило gate5-thermal → узел critical → через thermal_critical_hold_s (60 с) CP останавливает gguf-gate,
   ornith-gate продолжает работать; новый старт на горячий узел — 409.
4. Правило удаляется (в finally), узел возвращается в ok.
Запуск из ~/dgx-stage1: python3 scripts/spark/gate5_thermal.py
"""

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate2_ornith import API, call, login, wait  # noqa: E402
from gate4_observability import prom  # noqa: E402

RULE = "gate5-thermal"


def status_of(method, path, tok):
    req = urllib.request.Request(API + path, method=method, data=b"{}",
                                 headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 — только 127.0.0.1
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def main():
    tok = login()
    models = {m["name"]: m for m in call("GET", "/models", tok)}
    fb, gg = models.get("ornith-gate"), models.get("gguf-gate")
    if not fb or not fb.get("protected"):
        raise SystemExit("FAIL: ornith-gate не protected — термо-тест мог бы её остановить; отметьте в UI и повторите")
    if not gg:
        raise SystemExit("FAIL: нет gguf-gate — сначала scripts/spark/gate5_llamacpp.py")
    if gg.get("protected"):
        raise SystemExit("FAIL: gguf-gate отмечена protected — тест не покажет shed")
    if gg["status"] != "serving":
        call("POST", f"/models/{gg['id']}/start", tok, {})
        wait(lambda: call("GET", f"/models/{gg['id']}", tok)["status"] == "serving", 600, 5, "gguf-gate serving")
    print(f"ornith-gate {fb['status']} (protected), gguf-gate serving")

    temp = prom("max(dgx_node_gpu_temp_c)") or 40
    thr = max(1, int(temp) - 5)
    if any(r["id"] == RULE for r in call("GET", "/alerts/rules", tok)):
        call("DELETE", f"/alerts/rules/{RULE}", tok)
    t0 = time.time()
    call("POST", "/alerts/rules", tok, {"id": RULE, "severity": "critical", "metric": "gpu_temp_c",
                                        "threshold": thr, "scope": "node"})
    print(f"правило {RULE}: critical при gpu_temp_c >= {thr} (сейчас ~{temp:.0f} °C)")
    ok = False
    try:
        wait(lambda: (lambda m: m if m["status"] == "stopped" else None)(
            call("GET", f"/models/{gg['id']}", tok)), 240, 5, "shed gguf-gate")
        dt = time.time() - t0
        tr = call("GET", f"/models/{gg['id']}/transitions", tok)
        why = next((t["reason"] for t in tr if t["to_status"] == "stopped"), "")
        fb_now = call("GET", f"/models/{fb['id']}", tok)["status"]
        print(f"gguf-gate остановлена через {dt:.0f} с: «{why}»; ornith-gate — {fb_now}")
        code, body = status_of("POST", f"/models/{gg['id']}/start", tok)
        hot = (body.get("error") or {}).get("details", {}).get("thermal")
        print(f"старт на горячий узел → HTTP {code}{', ' + str(hot) if hot else ''}")
        ok = "термо" in why and fb_now == "serving" and code == 409 and bool(hot)
    finally:
        call("DELETE", f"/alerts/rules/{RULE}", tok)
        print(f"правило {RULE} удалено; узел вернётся в ok на следующем тике (5 с)")
    print("OK: термо-политика — shed незащищённой, модель клиентов не тронута, горячий узел закрыт для стартов" if ok
          else "FAIL: см. строки выше")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
