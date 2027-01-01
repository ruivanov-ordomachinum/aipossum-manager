# Наблюдаемость и метрики LLM-инференса (llama.cpp + vLLM)

> **Исторический документ.** Проектная документация v0.3 (ноябрь 2026), по которой строилась система; с тех пор многое изменилось. Текущее устройство — [docs/architecture.md](../architecture.md).
> *Historical design document (v0.3, Nov 2026), Russian only. For the current system see [docs/architecture.md](../architecture.md).*

> Ориентир — только движки llama.cpp server и vLLM (V1). Ollama исключён.
> Ключевая идея: движки раскрывают метрики по-разному; приложение нормализует
> сырые источники в единую внутреннюю схему, чтобы обеспечить дашборды, алертинг
> и экспорт для внешних потребителей (/api/metrics).

## 1. Источник метрик по движку

### vLLM V1 — богатый нативный набор (Prometheus)
Сбор через scrape `/metrics`. Лейбл `model_name` на каждой метрике.
- **TTFT:** `time_to_first_token_seconds` (гистограмма/сумма).
- **Задержка токенов:** `request_time_per_output_token_seconds`, `request_total_seconds`.
- **Throughput:** `prompt_tokens_total`, `output_tokens_total`, `running_generate_requests`.
- **Кэш prefix cache:** `cache_request_hits`, `cache_request_misses`, hit-rate вычисляется как ratio за интервал.
- **GPU KV-cache occupancy:** `gpu_cache_usage_per_gpu`, `kv_cache_usage_perc`.
- **Очереди/загрузка:** `num_requests_running`, `num_waiting`, `request_queue_time_seconds`.
- **Speculative decoding:** `distribution_accepted_tokens_total`, `accepted_tokens_count` → acceptance ratio.
- **Errors:** счётчик по `finished_reason` (error/abort).
- **Note:** гистограммы требуют Prometheus-режима; direct-scrape их не отдаёт.

### llama.cpp server — низкоурневые счётчики (only с --metrics)
По умолчанию выключены; включаются флагом `--metrics`. Отдаёт Prometheus-формат.
- **Throughput/token counters:** `prompt_tokens_total`, `output_tokens_total`, `batch_size`.
- **Per-token latency:** `compute_token_time` (медиана/среднее), `prompt_time`, `eval_count`.
- **KV-cache / memory pressure:** косвенно через NVML (системная метрика узла).
- **TTFT & cache-hit-rate:** НЕ есть напрямую — выводятся из timestamp'ов запроса
  (нужна обвязка Collector'а). Это зона ручной агрегации.
- **Errors:** по коду ответа HTTP/OpenAI-endpoint.

## 2. Нормализованная схема метрик (engine-agnostic)
Единая модель данных, куда мапятся оба движка. Хранится в **Prometheus** как recording rules `dgx_model_*` поверх сырых метрик движков (ADR-001 §3), не в реестре.

```jsonc
// runtime_metrics — одна запись за тик сбора (или per-request aggregate)
{
  "node_id": "string",
  "model_id": "uuid",
  "engine": "llama.cpp" | "vllm",
  "ts": "iso8601",
  "latency": {
    "ttft_ms": "float|null",          // time to first token
    "tpot_p50_ms": "float|null",      // tokens-per-output-time percentiles
    "tpot_p95_ms": "float|null",
    "total_ms": "float|null"          // full request wall-clock
  },
  "throughput": {
    "prompt_tokens": "int",           // cumulative input tokens
    "completion_tokens": "int",       // cumulative output tokens
    "tokens_per_sec": "float"         // instantaneous throughput
  },
  "cache": {
    "hit_rate": "float|null",         // 0..1 prefix-cache hit rate
    "hits": "int", "misses": "int"
  },
  "speculative": {
    "enabled": "bool",                // true only on vLLM with draft model
    "acceptance_ratio": "float|null"  // accepted_prompt_tokens / proposed
  },
  "queue": {
    "depth": "int",                   // requests waiting
    "queue_time_ms": "float|null"
  },
  "errors": {
    "rate": "float",                  // errors / total requests
    "by_reason": {}                   // {abort: n, error: n, ...}
  },
  "gpu": {
    "kv_cache_usage_pct": "float|null",   // vLLM native
    "mem_used_bytes": "int",               // from NVML (both)
    "util_gpu_pct": "float"
  }
}
```

Маппинг источников → нормализованной модели: один адаптер на движок
(vLLM adapter, llama.cpp adapter). llama.cpp TTFT/cache-метрики считаются Collector'ом
из timestamp'ов запросов.

## 3. Визуализация

### 3.1. Веб-интерфейс (SPA)
- **Dashboard «Модели»:** для каждой модели — TTFT p50/p95, TPOT, throughput (tok/s),
  cache-hit-rate, queue depth, GPU mem, acceptance ratio (если spec-decode).
- **Cluster overview:** heat-map узлов по загрузке/GPU mem/температуре + top-N моделей по load.
- **История/таймсерии:** графики с выбором окна (min/hour/day); live-обновление по WebSocket/SSE.
- **Алерты:** пороговые линии (TPOT, cache-hit, gpu_kv, error_rate); цвета/статусы.
- **UI-библиотека:** light-weight таймсерийные графики (например, vis.js/Chart.js) — без тяжёлых dashboards.

### 3.2. Интеграция с LiteLLM Gateway
- Gateway уже считает per-request cost/usage/latency — эти данные интегрируются в дашборд
  как источник cost-метрик (cost_usd, prompt/completion tokens per request).
- Единая точка: метрики модели агрегируются из vLLM/llama.cpp **и** из Gateway-учёта,
  объединяясь по `model_id`/`model_name`.
- Для routing/fallback-метрик (fallbacks, failover rate) — использовать встроенные
  Prometheus-метрики LiteLLM (`litellm_*`).

### 3.3. Экспорт для внешних потребителей — `/api/metrics`
- **Формат:** OpenMetrics/Prometheus text format (scrape-compatible).
- **Путь:** `/metrics` (или `/api/v1/metrics`) на Control Plane и на Node Agent.
- **Содержимое:** системная телеметрия (GPU/CPU/тепло/память/диск) + runtime-метрики инференса
  (нормализованные) + LiteLLM Gateway метрики.
- **Лейблы:** `node_id`, `model_id`, `engine`, `model_name`.
- **TLS:** `/metrics` защищён mTLS/API-key + RBAC; отдельный порт или route от Control Plane API.
- **Prometheus-конфиг:** цели моделей отдаёт CP через `http_sd_configs` по реестру; телеметрия узлов приходит в CP по gRPC и экспортируется на `/metrics/nodes` (`deploy/compose/prometheus/prometheus.yml`).

## 4. Алертинг
- Пороги: TTFT, TPOT, cache_hit_rate↓, gpu_kv_usage↑, error_rate↑, disk/memory/temperature (§10).
- Пороги хранятся в `alert_rule` (реестр); CP генерирует правила Prometheus, Alertmanager возвращает события в CP (`alert_event`) и во внешние каналы.

## 5. Заметки по реализации
- Сбор: scrape Prometheus (vLLM, llama.cpp `--metrics`) + парсинг per-request usage.
- Сырые метрики vLLM/llama.cpp Prometheus снимает напрямую с serving-порта; телеметрию узла собирает агент (NVML) и передаёт CP.
- Гистограммы/суммарники живут в Prometheus (retention 30 дней); реестр — только metadata; per-request журнал — `model_request` (7 дней) из LiteLLM.
- llama.cpp требует включения `--metrics`; отсутствие метрик — валидируется при запуске модели.
