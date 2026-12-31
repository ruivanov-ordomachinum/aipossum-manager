"""Наблюдаемость (dev-plan Этап 4, observability-metrics.md, ADR-001 §3): Prometheus — единственное хранилище.

- Экспортёр на DGX_METRICS_LISTEN (по умолчанию 127.0.0.1:9091, вне REST и без авторизации — только localhost):
  /metrics/nodes — телеметрия агентов (приходит в CP по gRPC) и статусы реестра;
  /internal/sd/models — http_sd цели Prometheus: /metrics serving-моделей с лейблами model_id/model_name/node_id/engine.
- Prometheus — контейнер dgx-prometheus под управлением CP (как dgx-gateway): конфиг и recording rules
  dgx_model_* рендерит CP, при изменении — POST /-/reload. Включается DGX_PROMETHEUS_IMAGE
  (на стенде — prom/prometheus:v3.17.0 из scripts/spark/lib.sh).
- /api/v1/models/{id}/metrics читает dgx_model_* из Prometheus (settings.prometheus_url).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .gateway import Runner, _docker
from .nodeaddr import node_host

log = logging.getLogger("dgx_cp.metrics")
CONTAINER = "dgx-prometheus"
LABEL = "dgx.prometheus.spec"

# ── экспорт ─────────────────────────────────────────────────────────────────
_NODE_GAUGES = {   # поле TelemetryEvent → метрика
    "gpu_util_pct": "dgx_node_gpu_util_pct", "gpu_temp_c": "dgx_node_gpu_temp_c", "soc_temp_c": "dgx_node_soc_temp_c",
    "mem_used": "dgx_node_mem_used_bytes", "mem_total": "dgx_node_mem_total_bytes",
    "mem_used_unmanaged": "dgx_node_mem_used_unmanaged_bytes", "swap_used": "dgx_node_swap_used_bytes",
    "disk_used": "dgx_node_disk_used_bytes", "disk_total": "dgx_node_disk_total_bytes",
    "nvme_temp_c": "dgx_node_nvme_temp_c", "power_w": "dgx_node_power_w",
    "cpu_util_pct": "dgx_node_cpu_util_pct", "load1": "dgx_node_load1",
}
_NODE_STATUSES = ("online", "degraded", "offline")
_MODEL_STATUSES = ("draft", "validated", "queued", "needs_relocation", "loading", "serving", "idle", "stopped", "error")


def _esc(v: str) -> str:
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _lbl(**kv: str) -> str:
    return "{" + ",".join(f'{k}="{_esc(v)}"' for k, v in kv.items()) + "}"


def render_node_metrics(con: sqlite3.Connection, telemetry: dict) -> str:
    out: list[str] = []
    nodes = con.execute("SELECT id, name, status, last_seen_ms FROM node WHERE revoked=0 ORDER BY name").fetchall()
    out += ["# TYPE dgx_node_status gauge"]
    for n in nodes:
        for st in _NODE_STATUSES:
            out.append(f"dgx_node_status{_lbl(node_id=n['id'], node=n['name'], status=st)} {int(n['status'] == st)}")
    out += ["# TYPE dgx_node_last_seen_unix_seconds gauge"]
    for n in nodes:
        if n["last_seen_ms"]:
            out.append(f"dgx_node_last_seen_unix_seconds{_lbl(node_id=n['id'], node=n['name'])} {n['last_seen_ms'] / 1000:.3f}")
    names = {n["id"]: n["name"] for n in nodes if n["status"] != "offline"}   # у offline-узла телеметрия не текущая
    for field, metric in _NODE_GAUGES.items():
        out.append(f"# TYPE {metric} gauge")
        for nid, t in list(telemetry.items()):
            if nid in names:
                out.append(f"{metric}{_lbl(node_id=nid, node=names[nid])} {getattr(t, field)}")
    out += ["# TYPE dgx_model_status gauge"]
    for m in con.execute("SELECT id, name, status FROM model ORDER BY name"):
        for st in _MODEL_STATUSES:
            out.append(f"dgx_model_status{_lbl(model_id=m['id'], model_name=m['name'], status=st)} {int(m['status'] == st)}")
    return "\n".join(out) + "\n"


def sd_targets(con: sqlite3.Connection) -> list[dict]:
    """http_sd: модели слушают 127.0.0.1 на своём узле; Prometheus — на узле CP (в 1.0 модели на втором узле
    ещё не скрейпятся напрямую — Этап 5)."""
    rows = con.execute("SELECT id, name, node_id, port, env_key FROM model WHERE status IN ('loading','serving')"
                       " AND port IS NOT NULL AND env_key NOT LIKE 'comfyui:%' ORDER BY name").fetchall()  # без /metrics
    return [{"targets": [f"{node_host(con, r['node_id'])}:{r['port']}"],
             "labels": {"model_id": r["id"], "model_name": r["name"], "node_id": r["node_id"] or "",
                        "engine": (r["env_key"] or "vllm:").split(":", 1)[0]}} for r in rows]


class _Handler(BaseHTTPRequestHandler):
    con: sqlite3.Connection
    hub = None

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/metrics", "/metrics/nodes"):
            body, ctype = render_node_metrics(self.con, self.hub.telemetry).encode(), "text/plain; version=0.0.4"
        elif path == "/internal/sd/models":
            body, ctype = json.dumps(sd_targets(self.con)).encode(), "application/json"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:  # тишина: Prometheus ходит каждые 10 с
        pass


def start_exporter(con: sqlite3.Connection, hub, listen: str) -> ThreadingHTTPServer:
    host, port = listen.rsplit(":", 1)
    handler = type("Handler", (_Handler,), {"con": con, "hub": hub})
    srv = ThreadingHTTPServer((host, int(port)), handler)
    threading.Thread(target=srv.serve_forever, name="metrics-exporter", daemon=True).start()
    return srv


# ── Prometheus: конфиг и recording rules ────────────────────────────────────
def _r(record: str, expr: str) -> dict:
    return {"record": record, "expr": expr}


# vLLM V1 (0.10+). Имена с префиксом vllm:, лейбл model_id приходит из http_sd.
RECORDING_RULES = {"groups": [{"name": "dgx-model", "interval": "15s", "rules": [
    _r("dgx_model_ttft_p95_ms",
       "1000 * histogram_quantile(0.95, sum by (le, model_id) (rate(vllm:time_to_first_token_seconds_bucket[5m])))"),
    _r("dgx_model_ttft_p50_ms",
       "1000 * histogram_quantile(0.5, sum by (le, model_id) (rate(vllm:time_to_first_token_seconds_bucket[5m])))"),
    _r("dgx_model_itl_ms", "1000 * sum by (model_id) (rate(vllm:inter_token_latency_seconds_sum[5m]))"
       " / clamp_min(sum by (model_id) (rate(vllm:inter_token_latency_seconds_count[5m])), 1e-9)"),
    _r("dgx_model_tokens_per_sec", "sum by (model_id) (rate(vllm:generation_tokens_total[1m]))"),
    _r("dgx_model_prompt_tokens_per_sec", "sum by (model_id) (rate(vllm:prompt_tokens_total[1m]))"),
    _r("dgx_model_queue_depth", "sum by (model_id) (vllm:num_requests_waiting)"),
    _r("dgx_model_active_requests", "sum by (model_id) (vllm:num_requests_running)"),
    _r("dgx_model_kv_cache_usage", "max by (model_id) (vllm:kv_cache_usage_perc)"),
    _r("dgx_model_cache_hit_rate", "sum by (model_id) (rate(vllm:prefix_cache_hits_total[15m]))"
       " / clamp_min(sum by (model_id) (rate(vllm:prefix_cache_queries_total[15m])), 1e-9)"),
    _r("dgx_model_spec_acceptance", "sum by (model_id) (rate(vllm:spec_decode_num_accepted_tokens_total[5m]))"
       " / clamp_min(sum by (model_id) (rate(vllm:spec_decode_num_draft_tokens_total[5m])), 1e-9)"),
    _r("dgx_model_requests_total", "sum by (model_id) (vllm:request_success_total)"),
    _r("dgx_model_requests_errors_total", "sum by (model_id) (vllm:request_success_total{finished_reason=\"abort\"})"),
]}, {"name": "dgx-model-llamacpp", "interval": "15s", "rules": [
    # llama-server --metrics: гистограммы TTFT нет — TTFT/запросы для llama.cpp берутся из журнала шлюза.
    # kv_cache_* есть не во всех версиях — нет серии, нет и значения.
    _r("dgx_model_tokens_per_sec", "sum by (model_id) (rate(llamacpp:tokens_predicted_total[1m]))"),
    _r("dgx_model_prompt_tokens_per_sec", "sum by (model_id) (rate(llamacpp:prompt_tokens_total[1m]))"),
    _r("dgx_model_itl_ms", "1000 * sum by (model_id) (rate(llamacpp:tokens_predicted_seconds_total[5m]))"
       " / clamp_min(sum by (model_id) (rate(llamacpp:tokens_predicted_total[5m])), 1e-9)"),
    _r("dgx_model_queue_depth", "sum by (model_id) (llamacpp:requests_deferred)"),
    _r("dgx_model_active_requests", "sum by (model_id) (llamacpp:requests_processing)"),
    _r("dgx_model_kv_cache_usage", "max by (model_id) (llamacpp:kv_cache_usage_ratio)"),
]}]}


def render_prometheus_config(metrics_listen: str, con: sqlite3.Connection | None = None) -> dict[str, str]:
    """→ {имя файла: содержимое}. JSON — подмножество YAML. alerts.yml — из alert_rule реестра."""
    from .alerts import render_alert_rules
    cfg = {
        "global": {"scrape_interval": "10s", "evaluation_interval": "15s"},
        "rule_files": ["/etc/prometheus/rules.yml", "/etc/prometheus/alerts.yml"],
        "scrape_configs": [
            {"job_name": "nodes", "metrics_path": "/metrics/nodes", "static_configs": [{"targets": [metrics_listen]}]},
            {"job_name": "models", "metrics_path": "/metrics",
             "http_sd_configs": [{"url": f"http://{metrics_listen}/internal/sd/models", "refresh_interval": "15s"}]},
            {"job_name": "prometheus", "static_configs": [{"targets": ["127.0.0.1:9090"]}]},
        ],
    }
    alerts = render_alert_rules(con) if con is not None else {"groups": []}
    return {"prometheus.yml": json.dumps(cfg, indent=2) + "\n",
            "rules.yml": json.dumps(RECORDING_RULES, indent=2) + "\n",
            "alerts.yml": json.dumps(alerts, indent=2, ensure_ascii=False) + "\n"}


@dataclass(frozen=True)
class PrometheusConfig:
    image: str
    dir: Path
    metrics_listen: str
    listen: str = "127.0.0.1:9090"
    retention: str = "30d"

    def run_args(self) -> list[str]:
        # tsdb — именованный том (Prometheus пишет от nobody), конфиг — ro bind-mount; root внутри — чтобы читать
        # каталог данных CP (0700, владелец — пользователь CP).
        return ["--network", "host", "--memory", "1g", "--restart", "unless-stopped", "--user", "0:0",
                "-v", f"{self.dir}:/etc/prometheus:ro", "-v", "dgx-prometheus-data:/prometheus", self.image,
                "--config.file=/etc/prometheus/prometheus.yml", "--storage.tsdb.path=/prometheus",
                f"--storage.tsdb.retention.time={self.retention}", f"--web.listen-address={self.listen}",
                "--web.enable-lifecycle"]

    def spec_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.run_args()).encode()).hexdigest()[:16]


def prometheus_config(data_dir: Path, metrics_listen: str) -> PrometheusConfig | None:
    image = os.environ.get("DGX_PROMETHEUS_IMAGE", "").strip()
    if not image or not metrics_listen:
        return None
    return PrometheusConfig(image=image, dir=data_dir / "prometheus", metrics_listen=metrics_listen,
                            retention=os.environ.get("DGX_PROMETHEUS_RETENTION", "30d"))


def _reload(listen: str) -> bool:
    try:
        req = urllib.request.Request(f"http://{listen}/-/reload", method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:  # noqa: S310 — localhost
            return r.status == 200
    except OSError:
        return False


class Prometheus(threading.Thread):
    def __init__(self, cfg: PrometheusConfig, con: sqlite3.Connection | None = None, runner: Runner = _docker,
                 reload=_reload, period_s: float = 10.0):
        super().__init__(name="prometheus", daemon=True)
        self.cfg, self.con, self.run_docker, self.reload, self.period = cfg, con, runner, reload, period_s
        self.stop_event = threading.Event()
        self.last_error: str | None = None
        cfg.dir.mkdir(parents=True, exist_ok=True, mode=0o755)

    def _ok(self, args: list[str]) -> None:
        r = self.run_docker(args)
        if r.returncode != 0:
            raise RuntimeError(f"docker {args[0]}: {r.stderr.strip()[:500]}")

    def tick(self) -> str:
        """→ none|run|recreate|start|reload."""
        changed = False
        for name, text in render_prometheus_config(self.cfg.metrics_listen, self.con).items():
            p = self.cfg.dir / name
            if not p.exists() or p.read_text() != text:
                tmp = p.with_suffix(".tmp")
                tmp.write_text(text)
                tmp.chmod(0o644)
                tmp.replace(p)
                changed = True
        r = self.run_docker(["inspect", CONTAINER])
        c = json.loads(r.stdout)[0] if r.returncode == 0 else None
        want = self.cfg.spec_hash()
        if c is None:
            action = "run"
        elif (c.get("Config", {}).get("Labels") or {}).get(LABEL) != want:
            self._ok(["rm", "-f", CONTAINER])
            action = "recreate"
        elif not c.get("State", {}).get("Running"):
            self._ok(["start", CONTAINER])
            action = "start"
        elif changed:
            action = "reload" if self.reload(self.cfg.listen) else "reload-failed"
        else:
            action = "none"
        if action in ("run", "recreate"):
            self._ok(["run", "-d", "--name", CONTAINER, "--label", f"{LABEL}={want}", "--label",
                      "dgx.managed=prometheus", *self.cfg.run_args()])
        if action != "none":
            log.info("prometheus %s", action)
        self.last_error = None
        return action

    def run(self) -> None:
        while True:
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001
                self.last_error = str(e)
                log.exception("prometheus reconcile failed")
            if self.stop_event.wait(self.period):
                return


# ── чтение для API ──────────────────────────────────────────────────────────
MODEL_FIELDS = {   # поле ModelMetrics (openapi) → recording rule
    "ttft_p95_ms": "dgx_model_ttft_p95_ms", "itl_ms": "dgx_model_itl_ms", "tokens_per_sec": "dgx_model_tokens_per_sec",
    "queue_depth": "dgx_model_queue_depth", "active_requests": "dgx_model_active_requests",
    "cache_hit_rate": "dgx_model_cache_hit_rate", "requests_total": "dgx_model_requests_total",
    "errors_total": "dgx_model_requests_errors_total",
}
EXTRA_FIELDS = {"ttft_p50_ms": "dgx_model_ttft_p50_ms", "kv_cache_usage": "dgx_model_kv_cache_usage",
                "spec_acceptance": "dgx_model_spec_acceptance", "prompt_tokens_per_sec": "dgx_model_prompt_tokens_per_sec"}
_INT = {"queue_depth", "active_requests", "requests_total", "errors_total"}


def query_model(prometheus_url: str, model_id: str, timeout: float = 5) -> dict:
    """Одним запросом все dgx_model_*{model_id=...}. NaN (нет запросов за окно) пропускаем."""
    q = '{__name__=~"dgx_model_.+",model_id="%s"}' % model_id.replace('"', "")  # noqa: UP031
    url = prometheus_url.rstrip("/") + "/api/v1/query?" + urllib.parse.urlencode({"query": q})
    with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310 — адрес из конфигурации CP
        data = json.load(r)
    by_name = {s["metric"]["__name__"]: float(s["value"][1]) for s in data["data"]["result"]}
    out: dict = {}
    for f, name in {**MODEL_FIELDS, **EXTRA_FIELDS}.items():
        v = by_name.get(name)
        if v is not None and v == v and v not in (float("inf"), float("-inf")):
            out[f] = int(v) if f in _INT else round(v, 4)
    return out
