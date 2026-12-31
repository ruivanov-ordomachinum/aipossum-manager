"""История и агрегаты для графиков: /cluster, /cluster/history, /nodes/{id}/history, /models/{id}/history."""

import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from dgx_cp.pb import agent_pb2 as pb
from tests.test_models import GiB, Node, _create


def _fake_prometheus(series: dict[str, list], seen: list):
    """series: {подстрока PromQL: [[ts, "v"], …]} для query_range; instant — последнее значение."""
    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            u = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(u.query)["query"][0]
            seen.append((u.path, q, urllib.parse.parse_qs(u.query)))
            vals = next((v for k, v in series.items() if k in q), None)
            if u.path.endswith("query_range"):
                result = [{"metric": {}, "values": vals}] if vals else []
                rt = "matrix"
            else:
                result = [{"metric": {}, "value": vals[-1]}] if vals else []
                rt = "vector"
            body = json.dumps({"status": "success", "data": {"resultType": rt, "result": result}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def prom(app):
    seen: list = []
    series = {
        "dgx_node_gpu_util_pct": [[1000, "10"], [1060, "55.55"], [1120, "NaN"]],
        "dgx_node_mem_used_bytes": [[1000, "1073741824"], [1060, "2147483648"]],
        "dgx_node_soc_temp_c": [[1060, "61"]],
        'dgx_node_status{status="online"}': [[1000, "1"], [1060, "1"]],
        "dgx_model_tokens_per_sec": [[1000, "40.5"]],
        "dgx_model_ttft_p95_ms": [[1000, "250"], [1060, "300"]],
        "dgx_model_cache_hit_rate": [[1060, "0.42"]],
        "dgx_model_queue_depth": [[1060, "2"]],
    }
    srv = _fake_prometheus(series, seen)
    object.__setattr__(app.state.settings, "prometheus_url", f"http://127.0.0.1:{srv.server_port}")
    yield seen
    srv.shutdown()


def test_node_history_buckets(admin, app, prom):
    n = Node(admin, app)
    try:
        r = admin.get(f"/api/v1/nodes/{n.node_id}/history", params={"from": 1_000_000, "to": 1_200_000,
                                                                      "step_seconds": 60})
        assert r.status_code == 200, r.text
        b = r.json()
        assert [x["ts_ms"] for x in b] == [1_000_000, 1_060_000]           # NaN-точка 1120 отброшена
        assert b[0] == {"ts_ms": 1_000_000, "gpu_utilization_percent": 10.0, "memory_used": GiB}
        assert b[1]["gpu_utilization_percent"] == 55.55 and b[1]["soc_temperature"] == 61.0
        assert b[1]["memory_used"] == 2 * GiB and isinstance(b[1]["memory_used"], int)
        q = [s for s in prom if s[0].endswith("query_range") and "gpu_util" in s[1]][0]
        assert f'node_id="{n.node_id}"' in q[1] and q[2]["step"] == ["60"] and q[2]["start"] == ["1000.0"]
        assert admin.get("/api/v1/nodes/nope/history", params={"from": 1}).status_code == 404
        r = admin.get(f"/api/v1/nodes/{n.node_id}/history", params={"from": 0, "to": 10**10, "step_seconds": 10})
        assert r.status_code == 400 and "точек" in r.json()["error"]["message"]
        assert admin.get(f"/api/v1/nodes/{n.node_id}/history", params={"from": 5, "to": 1}).status_code == 400
    finally:
        n.close()


def test_history_without_prometheus(admin, app):
    n = Node(admin, app)
    try:
        assert admin.get(f"/api/v1/nodes/{n.node_id}/history", params={"from": 1}).status_code == 503
        assert admin.get("/api/v1/cluster/history", params={"from": 1}).status_code == 503
        assert admin.get("/api/v1/cluster").status_code == 200                 # обзор — и без Prometheus
    finally:
        n.close()


def test_cluster_summary_and_history(admin, app, prom):
    n = Node(admin, app, mem=100 * GiB)
    try:
        n.agent.send(telemetry=pb.TelemetryEvent(node_id=n.node_id, ts_ms=5, gpu_util_pct=40, gpu_temp_c=55,
                                                  soc_temp_c=63, mem_used=30 * GiB, mem_total=100 * GiB,
                                                  disk_used=100, disk_total=1000, power_w=90, cpu_util_pct=12.5,
                                                  load1=1.5))
        deadline = time.time() + 5
        while time.time() < deadline and app.state.hub.telemetry[n.node_id].gpu_util_pct != 40:
            time.sleep(0.05)
        c = admin.get("/api/v1/cluster").json()
        assert c["nodes_total"] == 1 and c["nodes_online"] == 1 and c["models_serving"] == 0
        assert c["gpu_util_avg"] == 40 and c["temp_max_c"] == 63 and c["mem_used"] == 30 * GiB
        assert c["power_w"] == 90 and c["alerts_active"] == 0
        assert c["ttft_p95_ms"] == 300 and c["cache_hit_avg"] == 0.42 and c["tokens_per_sec"] == 40.5
        nodes = admin.get("/api/v1/nodes").json()
        t = nodes[0]["telemetry"]
        assert t["gpu_utilization_percent"] == 40 and t["soc_temperature"] == 63 and t["memory_used"] == 30 * GiB
        assert t["cpu_utilization_percent"] == 12.5 and t["load1"] == 1.5 and c["cpu_util_avg"] == 12.5
        assert admin.get(f"/api/v1/nodes/{n.node_id}").json()["telemetry"]["power_usage"] == 90

        h = admin.get("/api/v1/cluster/history", params={"from": 1_000_000, "to": 1_100_000}).json()
        assert h[0]["nodes_online"] == 1 and h[0]["tokens_per_sec"] == 40.5 and h[0]["gpu_util_avg"] == 10
    finally:
        n.close()


def test_model_history(admin, app, prom):
    m = _create(admin).json()
    r = admin.get(f"/api/v1/models/{m['id']}/history", params={"from": 1_000_000, "to": 1_100_000})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b[0]["ttft_p95_ms"] == 250 and b[1]["ttft_p95_ms"] == 300 and b[1]["queue_depth"] == 2
    assert b[1]["cache_hit_rate"] == 0.42
    assert any(f'model_id="{m["id"]}"' in s[1] for s in prom)


def test_viewer_can_read_history(admin, app, prom):
    admin.post("/api/v1/users", json={"username": "v1", "password": "viewer-password-1", "role": "viewer"})
    from tests.conftest import login
    admin.post("/api/v1/auth/logout")
    login(admin, "v1", "viewer-password-1")
    assert admin.get("/api/v1/cluster").status_code == 200
    assert admin.get("/api/v1/cluster/history", params={"from": 1_000_000, "to": 1_100_000}).status_code == 200


def test_model_latency_histogram(admin, app):
    seen: list = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)["query"][0]
            seen.append(q)
            res = []
            if "time_to_first_token" in q:      # 10 запросов: 4 ≤0.1 c, ещё 4 ≤0.5, ещё 1 ≤1, 1 — больше 10 с
                res = [{"metric": {"le": le}, "value": [0, v]} for le, v in
                       (("0.1", "4"), ("0.5", "8"), ("1", "9"), ("10", "9"), ("+Inf", "10"))]
            body = json.dumps({"status": "success", "data": {"resultType": "vector", "result": res}}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    object.__setattr__(app.state.settings, "prometheus_url", f"http://127.0.0.1:{srv.server_port}")
    try:
        m = _create(admin).json()
        r = admin.get(f"/api/v1/models/{m['id']}/latency", params={"window_s": 300})
        assert r.status_code == 200, r.text
        b = r.json()
        assert set(b) == {"window_s", "ttft"} and b["ttft"]["count"] == 10
        assert [x["count"] for x in b["ttft"]["buckets"]] == [4, 4, 1, 0, 1]
        assert b["ttft"]["buckets"][-1]["le_ms"] is None
        assert b["ttft"]["p50_ms"] == 200.0                    # 0.1 + 0.4 * (5-4)/(8-4) с
        assert b["ttft"]["p95_ms"] == 10000.0                  # хвост в +Inf → граница последней корзины
        assert any(f'model_id="{m["id"]}"' in q and "[300s]" in q for q in seen)
    finally:
        srv.shutdown()


def test_cluster_history_split(admin, app):
    """По линии на узел (имена из реестра) и на модель@узел; линия кластера «_total»; у температуры её нет."""
    n = Node(admin, app)
    m = _create(admin).json()
    seen: list = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)["query"][0]
            seen.append(q)
            if q.startswith("max by (node_id)"):
                res = [{"metric": {"node_id": n.node_id}, "values": [[1000, "40"], [1060, "50"]]},
                       {"metric": {"node_id": "ghost-node-xyz"}, "values": [[1000, "5"], [1060, "NaN"]]}]
            elif q.startswith("label_replace("):
                res = [{"metric": {"node_id": n.node_id, "sensor": "gpu"}, "values": [[1000, "70"]]},
                       {"metric": {"node_id": n.node_id, "sensor": "soc"}, "values": [[1000, "79"]]}]
            elif q.startswith("sum by (model_id, node_id)"):
                res = [{"metric": {"model_id": m["id"], "node_id": n.node_id}, "values": [[1060, "33.3"]]}]
            else:                                                       # линия кластера
                res = [{"metric": {}, "values": [[1000, "22.5"]]}]
            body = json.dumps({"status": "success", "data": {"resultType": "matrix", "result": res}}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    object.__setattr__(app.state.settings, "prometheus_url", f"http://127.0.0.1:{srv.server_port}")
    p = {"from": 1_000_000, "to": 1_100_000}
    try:
        r = admin.get("/api/v1/cluster/history/split", params={**p, "metric": "gpu"})
        assert r.status_code == 200, r.text
        g = r.json()
        name = admin.get(f"/api/v1/nodes/{n.node_id}").json()["name"]
        assert sorted((s["key"], s["node"]) for s in g["series"]) == sorted([("ghost-node-xyz", "ghost-no"),
                                                                             (n.node_id, name)])
        assert g["buckets"] == [{"ts_ms": 1_000_000, n.node_id: 40.0, "ghost-node-xyz": 5.0, "_total": 22.5},
                                {"ts_ms": 1_060_000, n.node_id: 50.0}]
        t = admin.get("/api/v1/cluster/history/split", params={**p, "metric": "temp"}).json()
        assert all("_total" not in b for b in t["buckets"])
        assert sorted((x["key"], x["sensor"]) for x in t["series"]) == [(f"{n.node_id}@gpu", "gpu"),
                                                                       (f"{n.node_id}@soc", "soc")]
        assert t["buckets"] == [{"ts_ms": 1_000_000, f"{n.node_id}@gpu": 70.0, f"{n.node_id}@soc": 79.0}]
        k = admin.get("/api/v1/cluster/history/split", params={**p, "metric": "tps"}).json()
        key = f"{m['id']}@{n.node_id}"
        assert k["series"] == [{"key": key, "model_id": m["id"], "node_id": n.node_id, "node": name,
                                "model": m["name"]}]
        assert {"ts_ms": 1_060_000, key: 33.3} in k["buckets"]
        assert any("vllm:generation_tokens_total" in q and "llamacpp:tokens_predicted_total" in q for q in seen)
        assert admin.get("/api/v1/cluster/history/split", params={**p, "metric": "disk"}).status_code == 400
    finally:
        srv.shutdown()
        n.close()
