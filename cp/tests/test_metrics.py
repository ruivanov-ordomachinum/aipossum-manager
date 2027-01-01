"""Наблюдаемость: экспорт телеметрии узлов, http_sd моделей, конфиг Prometheus, /models/{id}/metrics."""

import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from dgx_cp.metrics import (
    CONTAINER,
    LABEL,
    Prometheus,
    PrometheusConfig,
    render_node_metrics,
    render_prometheus_config,
    sd_targets,
)
from dgx_cp.pb import agent_pb2 as pb

from .test_models import _create


def test_node_metrics_and_sd(admin, app):
    con = app.state.db
    con.execute("INSERT INTO node (id, name, status, last_seen_ms, paired_at_ms, tags) VALUES"
                " ('n1','spark-1','online',1700000000000,1,'[]')")
    tel = {"n1": pb.TelemetryEvent(node_id="n1", gpu_temp_c=41, mem_used=10, mem_total=100, mem_used_unmanaged=3)}
    text = render_node_metrics(con, tel)
    assert 'dgx_node_status{node_id="n1",node="spark-1",status="online"} 1' in text
    assert 'dgx_node_gpu_temp_c{node_id="n1",node="spark-1"} 41' in text
    assert 'dgx_node_last_seen_unix_seconds{node_id="n1",node="spark-1"} 1700000000.000' in text
    con.execute("UPDATE node SET status='offline' WHERE id='n1'")                 # старая телеметрия не экспортируется
    assert "dgx_node_gpu_temp_c{" not in render_node_metrics(con, tel)
    from dgx_cp.agent_channel import StatusMonitor
    StatusMonitor(con, telemetry=tel).tick()
    assert tel == {}
    con.execute("UPDATE node SET status='online' WHERE id='n1'")
    m = _create(admin).json()
    assert sd_targets(con) == []
    con.execute("UPDATE model SET status='serving', port=18000, node_id='n1' WHERE id=?", (m["id"],))
    t = sd_targets(con)
    assert t == [{"targets": ["127.0.0.1:18000"], "labels": {"model_id": m["id"], "model_name": "ornith-1-5",
                                                             "node_id": "n1", "engine": "vllm"}}]
    assert f'dgx_model_status{{model_id="{m["id"]}",model_name="ornith-1-5",status="serving"}} 1' in render_node_metrics(con, {})


def test_prometheus_config_and_reconcile(tmp_path):
    files = render_prometheus_config("127.0.0.1:9091")
    cfg = json.loads(files["prometheus.yml"])
    assert cfg["scrape_configs"][1]["http_sd_configs"][0]["url"] == "http://127.0.0.1:9091/internal/sd/models"
    rules = {r["record"] for r in json.loads(files["rules.yml"])["groups"][0]["rules"]}
    assert {"dgx_model_ttft_p95_ms", "dgx_model_cache_hit_rate", "dgx_model_tokens_per_sec"} <= rules

    state = {"c": None}
    calls = []

    def docker(args):
        calls.append(args[0])
        if args[0] == "inspect":
            return subprocess.CompletedProcess(args, 0 if state["c"] else 1, json.dumps([state["c"]]),
                                               "" if state["c"] else "Error: No such object: dgx-prometheus")
        if args[0] == "run":
            state["c"] = {"Config": {"Labels": {LABEL: args[args.index("--label") + 1].split("=", 1)[1]}},
                          "State": {"Running": True}}
        return subprocess.CompletedProcess(args, 0, "", "")

    reloads = []
    p = Prometheus(PrometheusConfig(image="prom:test", dir=tmp_path / "prom", metrics_listen="127.0.0.1:9091"),
                   None, runner=docker, reload=lambda listen: reloads.append(listen) or True)
    assert p.tick() == "run" and CONTAINER == "dgx-prometheus"
    assert p.tick() == "none"
    (tmp_path / "prom" / "rules.yml").write_text("old")
    assert p.tick() == "reload" and reloads == ["127.0.0.1:9090"]


def _fake_prometheus(result):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps({"status": "success", "data": {"resultType": "vector", "result": result}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_model_metrics_endpoint(admin, app):
    m = _create(admin).json()
    assert admin.get(f"/api/v1/models/{m['id']}/metrics").status_code == 409
    app.state.db.execute("UPDATE model SET status='serving', port=18000 WHERE id=?", (m["id"],))
    assert admin.get(f"/api/v1/models/{m['id']}/metrics").status_code == 503     # Prometheus не настроен
    srv = _fake_prometheus([
        {"metric": {"__name__": "dgx_model_ttft_p95_ms", "model_id": m["id"]}, "value": [0, "123.456"]},
        {"metric": {"__name__": "dgx_model_queue_depth", "model_id": m["id"]}, "value": [0, "2"]},
        {"metric": {"__name__": "dgx_model_cache_hit_rate", "model_id": m["id"]}, "value": [0, "NaN"]},
    ])
    try:
        object.__setattr__(app.state.settings, "prometheus_url", f"http://127.0.0.1:{srv.server_port}")
        r = admin.get(f"/api/v1/models/{m['id']}/metrics")
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["ttft_p95_ms"] == 123.456 and d["queue_depth"] == 2 and "cache_hit_rate" not in d
        assert d["status"] == "serving"
    finally:
        srv.shutdown()
