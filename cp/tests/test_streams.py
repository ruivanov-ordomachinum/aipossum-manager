"""/stream/* — SSE (RT-7): телеметрия узла приходит сообщением StreamMessage, метрики модели — из Prometheus."""

import json
import time

from .test_models import Node, _create


def _messages(c, url, n):
    out = []
    with c.stream("GET", url) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        for line in r.iter_lines():
            if line.startswith("data: "):
                out.append(json.loads(line[6:]))
                if len(out) == n:
                    break
    return out


def test_telemetry_stream(admin, app):
    assert admin.get("/api/v1/stream/telemetry?interval_s=10").status_code == 400      # не реже 5 с (RT-7)
    n = Node(admin, app)
    try:
        t0 = time.time()
        msgs = _messages(admin, "/api/v1/stream/telemetry?interval_s=0.2&max_messages=2", 2)
        assert msgs[0]["type"] == "telemetry" and msgs[0]["node_id"] == n.node_id and "payload" in msgs[0]
        assert time.time() - t0 < 5
    finally:
        n.close()


def test_model_metrics_stream_requires_serving(admin):
    mid = _create(admin).json()["id"]
    assert admin.get(f"/api/v1/stream/models/{mid}/metrics").status_code == 409
    assert admin.get("/api/v1/stream/models/ghost/metrics").status_code == 404
