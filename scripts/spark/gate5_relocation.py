#!/usr/bin/env python3
"""Гейт Этапа 5 (2 узла) на стенде «второй узел на одном Spark» (scripts/spark/node2.sh up).

gguf-gate (незащищённая GGUF из gate5_llamacpp.py) запускается на spark-2 → node2.sh kill («узел умер») →
CP через heartbeat_offline_s (30 с) переводит её в needs_relocation → перенос на spark-1 при fit → serving.
Замер: от «смерти» узла до serving на spark-1. ornith-gate (spark-1) не трогается. В конце gguf-gate
останавливается, spark-2 поднимается обратно (node2.sh up) — лишних контейнеров быть не должно.
Запуск из ~/dgx-stage1: python3 scripts/spark/gate5_relocation.py
"""

import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate2_ornith import call, login, wait  # noqa: E402


def sh(*args):
    return subprocess.run(["bash", "scripts/spark/node2.sh", *args], check=True, capture_output=True, text=True).stdout  # noqa: S603, S607


def main():
    tok = login()
    nodes = {n["name"]: n for n in call("GET", "/nodes", tok)}
    if nodes.get("spark-2", {}).get("status") != "online":
        raise SystemExit("FAIL: spark-2 не online — bash scripts/spark/node2.sh up")
    n1, n2 = nodes["spark-1"]["id"], nodes["spark-2"]["id"]
    models = {m["name"]: m for m in call("GET", "/models", tok)}
    gg = models.get("gguf-gate")
    if not gg:
        raise SystemExit("FAIL: нет gguf-gate — сначала scripts/spark/gate5_llamacpp.py")
    mid = gg["id"]
    if gg["status"] in ("queued", "loading", "serving"):
        call("POST", f"/models/{mid}/stop", tok)
        wait(lambda: call("GET", f"/models/{mid}", tok)["status"] == "stopped", 120, 3, "stopped")
    if gg.get("relocation_policy", "migrate") != "migrate" or gg.get("placement_node_id"):
        call("PATCH", f"/models/{mid}", tok, {"relocation_policy": "migrate", "placement_node_id": None})

    call("POST", f"/models/{mid}/start", tok, {"node_id": n2})
    m = wait(lambda: (lambda m: m if m["status"] in ("serving", "error") else None)(
        call("GET", f"/models/{mid}", tok)), 600, 3, "serving на spark-2")
    if m["status"] != "serving" or m.get("node_ids") != [n2]:
        raise SystemExit(f"FAIL старт на spark-2: {m['status']} {m.get('error', '')[-500:]}")
    print(f"gguf-gate serving на spark-2, порт {m['serving_port']}")

    t0 = time.time()
    print(sh("kill").strip())
    # needs_relocation и queued на spark-1 случаются в одном тике CP — ждём ухода с spark-2, время берём из журнала
    wait(lambda: call("GET", f"/models/{mid}", tok).get("node_ids") != [n2], 120, 2, "уход с spark-2")
    tr = call("GET", f"/models/{mid}/transitions", tok)
    lost_ts = next((t["ts_ms"] for t in tr if t["to_status"] == "needs_relocation"), None)
    print(f"needs_relocation через {lost_ts / 1000 - t0:.0f} с" if lost_ts else "WARN: нет перехода needs_relocation")
    m = wait(lambda: (lambda m: m if m["status"] in ("serving", "error") and m.get("node_ids") == [n1] else None)(
        call("GET", f"/models/{mid}", tok)), 600, 2, "serving на spark-1")
    t_moved = time.time() - t0
    tr = call("GET", f"/models/{mid}/transitions", tok)[:5]
    print(f"на spark-1: {m['status']} через {t_moved:.0f} с от смерти узла (порт {m['serving_port']});"
          f" переходы: {' ← '.join(t['to_status'] + ' (' + t['reason'] + ')' for t in tr)}")
    fb = models.get("ornith-gate")
    fb_now = call("GET", f"/models/{fb['id']}", tok)["status"] if fb else "нет"
    print(f"ornith-gate: {fb_now}")

    print(sh("up").strip().splitlines()[-1])
    time.sleep(10)
    print(f"контейнеры spark-2 после возврата: {sh('status').strip() or 'нет'}")
    call("POST", f"/models/{mid}/stop", tok)
    wait(lambda: call("GET", f"/models/{mid}", tok)["status"] == "stopped", 120, 3, "stopped")
    print("gguf-gate остановлена")
    ok = m["status"] == "serving" and fb_now in ("serving", "нет")
    print(f"OK: перенос при потере узла за {t_moved:.0f} с" if ok else "FAIL: см. строки выше")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
