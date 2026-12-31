"""История и агрегаты для графиков UI (RT-3, RT-8, openapi /cluster, /cluster/history, /nodes/{id}/history).

Источник — Prometheus (ADR-001 §3): телеметрия узлов dgx_node_* (экспорт CP) и recording rules dgx_model_*.
CP проксирует PromQL query_range и складывает серии в бакеты {ts_ms, поле: значение}; NaN/нет точки → поле
отсутствует. Ответы — как в openapi (ClusterBucket, NodeTelemetryBucket) плюс дополнительные поля для графиков.
"""

from __future__ import annotations

import json
import math
import urllib.parse
import urllib.request

from .errors import ApiError

MAX_POINTS = 1500


def _get(url: str, path: str, params: dict, timeout: float) -> list[dict]:
    full = url.rstrip("/") + path + "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(full, timeout=timeout) as r:  # noqa: S310 — адрес из конфигурации CP
            data = json.load(r)
    except (OSError, ValueError) as e:
        raise ApiError("unavailable", "Prometheus недоступен", {"error": str(e)[:200]}) from e
    if data.get("status") != "success":
        raise ApiError("unavailable", "Prometheus вернул ошибку", {"error": str(data.get("error", ""))[:200]})
    return data["data"]["result"]


def _num(v: str) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def window(from_ms: int, to_ms: int, step_s: int) -> tuple[float, float, int]:
    if to_ms <= from_ms:
        raise ApiError("bad_request", "to должен быть больше from")
    if (to_ms - from_ms) / 1000 / step_s > MAX_POINTS:
        raise ApiError("bad_request", f"слишком много точек: увеличьте step_seconds (≤ {MAX_POINTS} точек)",
                       {"max_points": MAX_POINTS})
    return from_ms / 1000, to_ms / 1000, step_s


def range_buckets(url: str, queries: dict[str, str], from_ms: int, to_ms: int, step_s: int,
                  ints: frozenset[str] = frozenset(), timeout: float = 10) -> list[dict]:
    """{поле: PromQL (один ряд)} → [{ts_ms, поле: значение}], по возрастанию времени."""
    start, end, step = window(from_ms, to_ms, step_s)
    buckets: dict[int, dict] = {}
    for field, q in queries.items():
        for series in _get(url, "/api/v1/query_range", {"query": q, "start": start, "end": end, "step": step}, timeout):
            for ts, v in series.get("values", []):
                f = _num(v)
                if f is None:
                    continue
                b = buckets.setdefault(int(float(ts) * 1000), {"ts_ms": int(float(ts) * 1000)})
                b[field] = int(round(f)) if field in ints else round(f, 3)
    return [buckets[k] for k in sorted(buckets)]


def instant(url: str, queries: dict[str, str], ints: frozenset[str] = frozenset(), timeout: float = 5) -> dict:
    out: dict = {}
    for field, q in queries.items():
        res = _get(url, "/api/v1/query", {"query": q}, timeout)
        if res:
            f = _num(res[0]["value"][1])
            if f is not None:
                out[field] = int(round(f)) if field in ints else round(f, 4)
    return out


def _sel(node_id: str) -> str:
    return '{node_id="%s"}' % node_id.replace('"', "").replace("\\", "")  # noqa: UP031


def node_queries(node_id: str) -> dict[str, str]:
    s = _sel(node_id)
    return {
        "gpu_utilization_percent": f"dgx_node_gpu_util_pct{s}",
        "gpu_temperature": f"dgx_node_gpu_temp_c{s}",
        "soc_temperature": f"dgx_node_soc_temp_c{s}",
        "memory_used": f"dgx_node_mem_used_bytes{s}",
        "memory_total": f"dgx_node_mem_total_bytes{s}",
        "disk_used": f"dgx_node_disk_used_bytes{s}",
        "disk_total": f"dgx_node_disk_total_bytes{s}",
        "power_usage": f"dgx_node_power_w{s}",
        "cpu_utilization_percent": f"dgx_node_cpu_util_pct{s}",
        "load1": f"dgx_node_load1{s}",
    }


NODE_INTS = frozenset({"memory_used", "memory_total", "disk_used", "disk_total"})

CLUSTER_QUERIES = {
    "nodes_online": 'sum(dgx_node_status{status="online"})',
    "models_serving": 'sum(dgx_model_status{status="serving"})',
    "mem_used": "sum(dgx_node_mem_used_bytes)",
    "mem_total": "sum(dgx_node_mem_total_bytes)",
    "gpu_util_avg": "avg(dgx_node_gpu_util_pct)",
    "cpu_util_avg": "avg(dgx_node_cpu_util_pct)",
    "power_w": "sum(dgx_node_power_w)",
    "temp_max_c": 'max({__name__=~"dgx_node_gpu_temp_c|dgx_node_soc_temp_c"})',
    "tokens_per_sec": "sum(dgx_model_tokens_per_sec)",
}
CLUSTER_INTS = frozenset({"nodes_online", "models_serving", "mem_used", "mem_total"})

# средние по моделям, у которых сейчас есть трафик (NaN — запросов не было — Prometheus в avg не берёт)
CLUSTER_MODEL_QUERIES = {
    "ttft_p95_ms": "avg(dgx_model_ttft_p95_ms)",
    "cache_hit_avg": "avg(dgx_model_cache_hit_rate)",
    "tokens_per_sec": "sum(dgx_model_tokens_per_sec)",
}


def model_queries(model_id: str) -> dict[str, str]:
    s = '{model_id="%s"}' % model_id.replace('"', "").replace("\\", "")  # noqa: UP031
    return {
        "ttft_p50_ms": f"dgx_model_ttft_p50_ms{s}",
        "ttft_p95_ms": f"dgx_model_ttft_p95_ms{s}",
        "itl_ms": f"dgx_model_itl_ms{s}",
        "tpot_p50_ms": "1000 * histogram_quantile(0.5, sum by (le) (rate("
                       f"vllm:request_time_per_output_token_seconds_bucket{s}[5m])))",
        "tpot_p95_ms": "1000 * histogram_quantile(0.95, sum by (le) (rate("
                       f"vllm:request_time_per_output_token_seconds_bucket{s}[5m])))",
        "tokens_per_sec": f"dgx_model_tokens_per_sec{s}",
        "prompt_tokens_per_sec": f"dgx_model_prompt_tokens_per_sec{s}",
        "kv_cache_usage": f"dgx_model_kv_cache_usage{s}",
        "cache_hit_rate": f"dgx_model_cache_hit_rate{s}",
        "queue_depth": f"dgx_model_queue_depth{s}",
        "active_requests": f"dgx_model_active_requests{s}",
    }


MODEL_INTS = frozenset({"queue_depth", "active_requests"})


# ── распределение задержек модели (гистограммы vLLM за окно) ──────────────
LATENCY_HISTOGRAMS = {
    "ttft": "vllm:time_to_first_token_seconds",
    "tpot": "vllm:request_time_per_output_token_seconds",
    "queue": "vllm:request_queue_time_seconds",
    "e2e": "vllm:e2e_request_latency_seconds",
}


def _quantile(q: float, cum: list[tuple[float, float]]) -> float | None:
    """Как histogram_quantile: линейная интерполяция внутри корзины; cum — [(le, накопленное)] по возрастанию."""
    total = cum[-1][1] if cum else 0
    if total <= 0:
        return None
    rank, prev_le, prev_c = q * total, 0.0, 0.0
    for le, c in cum:
        if c >= rank:
            if math.isinf(le):
                return prev_le                      # хвост в +Inf — верхняя граница последней конечной корзины
            return prev_le + (le - prev_le) * ((rank - prev_c) / (c - prev_c) if c > prev_c else 0)
        prev_le, prev_c = le, c
    return prev_le


def latency(url: str, model_id: str, window_s: int, timeout: float = 10) -> dict:
    """{ttft|tpot|queue|e2e: {count, p50_ms, p95_ms, buckets: [{le_ms, count}]}} — запросы, завершённые за окно.
    Нет гистограммы (llama.cpp, нет трафика) — ключа нет."""
    sel = '{model_id="%s"}' % model_id.replace('"', "").replace("\\", "")  # noqa: UP031
    out: dict = {"window_s": window_s}
    for key, name in LATENCY_HISTOGRAMS.items():
        res = _get(url, "/api/v1/query", {"query": f"sum by (le) (increase({name}_bucket{sel}[{window_s}s]))"},
                   timeout)
        cum = sorted(((float(r["metric"].get("le", "+Inf")), _num(r["value"][1]) or 0.0) for r in res),
                     key=lambda x: x[0])
        if not cum or cum[-1][1] < 0.5:
            continue
        buckets, prev = [], 0.0
        for le, c in cum:
            buckets.append({"le_ms": None if math.isinf(le) else round(le * 1000, 3),
                            "count": max(0, int(round(c - prev)))})
            prev = c
        p50, p95 = _quantile(0.5, cum), _quantile(0.95, cum)
        out[key] = {"count": int(round(cum[-1][1])), "buckets": buckets,
                    "p50_ms": round(p50 * 1000, 1) if p50 is not None else None,
                    "p95_ms": round(p95 * 1000, 1) if p95 is not None else None}
    return out


# ── разбивка по узлам / моделям (график «Нагрузка кластера», по линии на узел) ──
# метрика → (PromQL с by (лейблы), лейблы ряда, PromQL линии «кластер» или None)
_TPS = ("sum by (model_id, node_id) (rate(vllm:generation_tokens_total[1m]))"
        " or sum by (model_id, node_id) (rate(llamacpp:tokens_predicted_total[1m]))")
SPLIT_QUERIES: dict[str, tuple[str, tuple[str, ...], str | None]] = {
    "gpu": ("max by (node_id) (dgx_node_gpu_util_pct)", ("node_id",), "avg(dgx_node_gpu_util_pct)"),
    "cpu": ("max by (node_id) (dgx_node_cpu_util_pct)", ("node_id",), "avg(dgx_node_cpu_util_pct)"),
    "mem": ("max by (node_id) (dgx_node_mem_used_bytes)", ("node_id",), "sum(dgx_node_mem_used_bytes)"),
    # температура: две линии на узел — GPU и SoC (горячая точка корпуса, на 8–10 °C выше GPU, свои пороги)
    "temp": ('label_replace(max by (node_id) (dgx_node_gpu_temp_c), "sensor", "gpu", "", "")'
             ' or label_replace(max by (node_id) (dgx_node_soc_temp_c > 0), "sensor", "soc", "", "")',
             ("node_id", "sensor"), None),
    "power": ("max by (node_id) (dgx_node_power_w)", ("node_id",), "sum(dgx_node_power_w)"),
    # ток/с: по модели и узлу (после переноса модели — два ряда: до и после). Сырые счётчики движков, а не
    # recording rule dgx_model_tokens_per_sec — в нём нет node_id
    "tps": (_TPS, ("model_id", "node_id"), "sum(dgx_model_tokens_per_sec)"),
}
TOTAL = "_total"


def split_buckets(url: str, metric: str, from_ms: int, to_ms: int, step_s: int,
                  timeout: float = 10) -> tuple[list[dict], list[dict]]:
    """→ (ряды [{key, node_id, model_id?}], бакеты [{ts_ms, key: значение}]). key ряда — «node_id» или
    «model_id@node_id»; линия кластера — key «_total»."""
    if metric not in SPLIT_QUERIES:
        raise ApiError("bad_request", f"metric: одно из {', '.join(SPLIT_QUERIES)}")
    q, labels, total = SPLIT_QUERIES[metric]
    start, end, step = window(from_ms, to_ms, step_s)
    buckets: dict[int, dict] = {}
    series: dict[str, dict] = {}

    def put(key: str, values: list) -> None:
        for ts, v in values:
            f = _num(v)
            if f is None:
                continue
            t = int(float(ts) * 1000)
            buckets.setdefault(t, {"ts_ms": t})[key] = round(f, 3)

    params = {"start": start, "end": end, "step": step}
    for s in _get(url, "/api/v1/query_range", {"query": q, **params}, timeout):
        m = s.get("metric", {})
        ids = {lb: m.get(lb, "") for lb in labels}
        key = "@".join(ids[lb] for lb in labels)
        series.setdefault(key, {"key": key, **ids})
        put(key, s.get("values", []))
    if total:
        for s in _get(url, "/api/v1/query_range", {"query": total, **params}, timeout):
            put(TOTAL, s.get("values", []))
    return list(series.values()), [buckets[k] for k in sorted(buckets)]
