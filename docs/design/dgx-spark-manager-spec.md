# Техническая спецификация
# Приложение управления кластером NVIDIA DGX Spark (LLM Control Plane)

> **Исторический документ.** Проектная документация v0.3 (ноябрь 2026), по которой строилась система; с тех пор многое изменилось. Текущее устройство — [docs/architecture.md](../architecture.md).
> *Historical design document (v0.3, Nov 2026), Russian only. For the current system see [docs/architecture.md](../architecture.md).*

**Версия:** 0.3 (ADR-001: замена прототипа, контейнеры, ≤ 2 узла в 1.0)
**Предмет:** программное приложение (control plane + node agent) для управления одним или группой устройств NVIDIA DGX Spark (1–2 узла в релизе 1.0, архитектура до 8), включая мониторинг, запуск LLM в формате GGUF и через vLLM с изоляцией версий движков, конфигурацию моделей через веб-интерфейс и API, а также встроенный LiteLLM Gateway.

---

## 1. Назначение и область применения

Приложение предназначено для:
- управления физическими устройствами **NVIDIA DGX Spark** (релиз 1.0: 1–2 узла, соединённые напрямую; архитектура допускает до 8);
- **замены прототипа `dgx-kit-main`** для его клиентов — цель релиза 1.0 (ADR-001 §1);
- сбора телеметрии устройств (загрузка GPU/CPU, температурный режим, состояние памяти и дисков) и их визуализации;
- запуска и сопровождения LLM-моделей двух типов:
  - **vLLM** (BF16/FP16/quantized через vLLM Server) — первый движок, нужен для замены прототипа;
  - **GGUF** (сервинг через llama.cpp / vLLM-native GGUF) — после cutover;
- поддержки **одновременной работы моделей на разных версиях одного и того же движка** (например, несколько совместимых с разными vLLM);
- конфигурации моделей через веб-интерфейс и API;
- запуска **LiteLLM Gateway прямо на борту** и публикации моделей через него как OpenAI-compatible эндпоинтов.

---

## 2. Аппаратная база (базовые предположения)

Базируется на фактах о DGX Spark:
- **Чип:** NVIDIA GB10 Grace Blackwell (ARM v9.2, aarch64).
- **CPU:** 20 ядер Arm (aarch64).
- **Память:** согласованная unified memory LPDDR5X, **128 ГБ** (подтверждённый конфиг; ОС видит ~121 GiB — учёт по измеренному значению), полоса ~273 ГБ/с. CPU и GPU конкурируют за единый пул памяти.
- **Вычисления:** до 1 PFLOP FP4 (sparsity).
- **Накопитель:** **1 ТБ** SSD (NVMe) (подтверждённый конфиг).
- **Питание/тепло:** блок питания 240 W, типичное потребление ~140 W; пассивное/тихое охлаждение → **термическое ограничение — критический фактор**.
- **Сеть между узлами:** NVIDIA ConnectX-7 **200 GbE**; в 1.0 — два узла, соединённые напрямую. NCCL multi-node — после 1.0.
- **ОС:** **DGX OS** — Ubuntu 24.04 (aarch64), драйвер NVIDIA + CUDA 13, Docker с NVIDIA Container Toolkit. vLLM ставится контейнером (`vllm/vllm-openai`, NGC или собственная gb10-сборка), а не из ОС. Базовая линия на железе — `docs/spark/baseline-2026-11-07.md`.

> Память (**128 ГБ**) и накопитель (**1 ТБ**) подтверждены. При смене конфигурации устройства перепроверить по актуальному datasheet DGX Spark.

**Ключевые следствия для дизайна (обязательны к учёту):**
1. **ARM64/aarch64 + sm_121** — образы движков собираются под linux/arm64 и GPU GB10 (compute capability 12.1, CUDA 13): vLLM — образ с совместимыми torch/FlashInfer; llama.cpp — CUDA-сборка (NEON только для CPU-фолбэка). LiteLLM — образ arm64.
2. **Единый пул памяти** — «видимая VRAM» и RAM это один ресурс; нужен глобальный учёт memory pressure и защита от OOM.
3. **Термическое ограничение и питание** — при превышении тепловых порогов приложение снижает нагрузку (shed) и, при наличии второго узла, переносит модели на него.
4. **Multi-node через NCCL на 200GbE** (tensor/pipeline parallel) — **вне релиза 1.0** (ADR-001 §5); в 1.0 каждая модель целиком на одном узле. Схема данных не должна мешать добавить мультинод в 1.1.

---

## 3. Общая архитектура

### 3.1. Компоненты

```
┌──────────────── Control Plane (назначенный узел, ADR-001 §5) ────────────────┐
│ REST + WS/SSE API (FastAPI)  │ Web UI (SPA)        │ Registry (SQLite)        │
│ Планировщик (per-node fit)   │ Auth: локальная +   │ Prometheus + Alertmanager│
│ Оркестратор env (образы)     │ Keycloak OIDC опц.  │ LiteLLM :4000 + Postgres │
│ CA (pairing, leaf-сертификаты)                                               │
└──────────────────────────────▲───────────────────────────────────────────────┘
                               │ агент сам подключается: gRPC bidi-стрим, mTLS, :18443
          ┌────────────────────┴────────────────────┐
   ┌──────┴───────┐                          ┌──────┴───────┐
   │ Node Agent   │   (релиз 1.0: 1–2 узла)  │ Node Agent   │
   │ узел 1 (+CP) │                          │ узел 2       │
   └──────┬───────┘                          └──────┬───────┘
          ▼ docker (NVIDIA Container Toolkit)       ▼
   контейнеры движков: vLLM (vllm-openai / gb10-сборки), llama.cpp (cuda13) — по образу на engine:version
```

### 3.2. Роли

- **Node Agent** (Go, systemd-демон на каждом узле):
  - сбор телеметрии (NVML: GPU load/temp/memory; `/sys/class/thermal`; диски; CPU) и экспорт в Prometheus через CP;
  - запуск/остановка контейнеров движков (только свои, метка `dgx.managed=true`), health-check, auto-restart;
  - установка окружений: pull или сборка образа `engine:version`, verify внутри образа;
  - загрузка и кэш весов (`/var/lib/dgx/models`), подключение локальных каталогов (`source_kind=local`);
  - выполнение команд CP по единственному исходящему соединению (bidi-стрим), переподключение с повтором команд.

- **Control Plane** (Python FastAPI, **на назначенном узле**, без выборов координатора):
  - глобальное состояние кластера, state machine моделей, реестр (SQLite);
  - **планировщик** — per-node размещение по бюджету памяти в байтах (ADR-001 §6), температуре, состоянию GPU;
  - **оркестратор окружений** — каталог образов движков, refcount, guard удаления;
  - управляемый **LiteLLM Gateway** (публикация моделей, ключи, алиасы, совместимость с клиентами прототипа на :4000);
  - CA для агентов (pairing, ротация leaf);
  - аутентификация: локальные пользователи + опциональный внешний Keycloak (OIDC).

- **Веб-интерфейс** (React + TS): дашборд узлов, live-телеметрия (WS/SSE), конфигурация и запуск моделей, тестовый чат, менеджер движков, панель Gateway, вход по логину/паролю или через Keycloak.

---

## 4. Функциональные требования

### 4.1. Управление кластером
- **RT-1.** Приложение поддерживает кластер DGX Spark: **релиз 1.0 — 1–2 узла** (соединены напрямую), схема и протокол рассчитаны на расширение до 8 без перепроектирования. Минимальная рабочая конфигурация — 1 узел.
- **RT-2.** Регистрация узлов через pairing (одноразовый код, ADR-000 B3), ручное добавление/исключение. Control Plane работает на **назначенном узле** (задаётся при установке); автоматических выборов координатора нет (ADR-001 §5).
- **RT-3.** Единый вид состояния кластера: здоровье узлов, загрузка, температура, память, свободное место на дисках, доступные GPU.
- **RT-4.** Размещение модели — **per node**: модель целиком обслуживается на одном узле, выбор узла и перенос делает планировщик. Multi-node inference (NCCL, tensor/pipeline parallel) — **вне релиза 1.0**, кандидат на 1.1 (ADR-001 §5).
- **RT-5.** Политика отказоустойчивости: при потере узла (нет heartbeat 30 с) его модели получают статус `needs_relocation` и при наличии fit на оставшемся узле запускаются там заново (политика migrate|stop на модели).

### 4.2. Мониторинг устройств
- **RT-6.** API и UI предоставляют: загрузка GPU (%), загрузка CPU, **температурный режим** (GPU + SoC/CPU, критический порог), **память** (shared pool: used/total), **свободное место на дисках** (per mount), состояние NVMe (SMART), частоты/throttling статус, питание.
- **RT-7.** Поток телеметрии в реальном времени через WebSocket/SSE с интервалом по умолчанию 1–5 с (настраивается).
- **RT-8.** Хранилище временных рядов — **Prometheus** (retention 30 дней) для истории и алертинга (пороги: температура, память, диск); история в UI — через CP (PromQL).
- **RT-9.** Алертинг: уведомления о превышении тепловых, памятных и дисковых порогов; при критической температуре — автоматическое снижение нагрузки (shed) и/или перенос моделей на второй узел. Пороги — в реестре (`alert_rule`), CP генерирует правила Prometheus.
- **RT-10a.** Наблюдаемость инференса: нормализованные runtime-метрики (TTFT p50/p95, TPOT, throughput tok/s, cache-hit-rate, acceptance ratio spec-decode, queue depth, GPU KV-cache, error rate). Источники — Prometheus vLLM V1 (`time_to_first_token_seconds`, `cache_request_hits` и т.д.) и llama.cpp server (`--metrics`). Детали и маппинг источников → единой схемы — в `observability-metrics.md`.

### 4.3. Запуск LLM: GGUF и vLLM
- **RT-10.** Поддержка загрузки и сервинга моделей в формате **GGUF** через llama.cpp server (CUDA-сборка под sm_121; и/или vLLM-native GGUF, если поддерживается целевой версией). Реализуется после cutover (RT-28).
- **RT-11.** Инференс через **vLLM Server** для BF16/FP16/FP8/NVFP4 и других quantized-моделей, поддерживаемых версией образа.
- **RT-12.** Поддержка OpenAI-compatible API от обоих движков (chat completions со streaming, completions, embeddings).
- **RT-13.** Загрузка весов: локальные файлы/каталоги (включая веса прототипа в `~/models`) или удалённые (**Hugging Face — с ключом API HF**, режимы `file` и `snapshot` / по URL) с верификацией хеша и докачкой. Токен HF хранится как encrypted secret; публичные модели — анонимно.
- **RT-14.** Параметры запуска: context length, quantization, **KV-cache в байтах** (`kv_cache_bytes` → `--kv-cache-memory-bytes`; процент — только отображение), kv-cache dtype, speculative config, n-gpu-layers (llama.cpp), rope, chat template, num_concurrent, batch params, дополнительные флаги движка (`extra_args`).

### 4.4. Изоляция версий движков (ключевое требование)
- **RT-15.** Разные модели могут требовать **разные версии одного и того же движка** (напр., vLLM 0.29-gb10 и vLLM nightly). Приложение поддерживает их **одновременную работу**.
- **RT-16.** Каждая пара (движок, версия) — это **изолированное окружение = OCI-образ** с NVIDIA Container Toolkit (`--gpus all`, без `--privileged`), управляемый Env Manager; образ фиксируется digest'ом. Модели мапятся на окружение по ключу `engine:version`. uv venv — только dev-режим (ADR-001 §2).
- **RT-17.** Автоматическая установка/обновление окружений (pull образа или сборка gb10-образа из Dockerfile с патчами); кэш образов и JIT-ядер между моделями одной версии.
- **RT-18.** Контроль совместимости: verify внутри образа (импорт движка, `torch.cuda.is_available()`, capability GPU узла, версия CUDA против драйвера); блокировка запуска при несовместимости с объяснением причины.

### 4.5. Конфигурация моделей через веб и API
- **RT-19.** Полная конфигурация модели через **веб-интерфейс** и **API** (единая схема данных — см. §7).
- **RT-20.** Жизненный цикл модели: статусы `draft, validated, queued, needs_relocation, loading, serving, idle, stopped, error` с наблюдаемыми переходами и причинами (канон enum и переходов — ADR-000 §2 с дополнениями ADR-001 §11).
- **RT-21.** Операции: create, update (patch), delete, start, stop, restart, reload; batch-операции.
- **RT-22.** Проверка валидационных правил при сохранении: наличие весов, совместимость движок/версия/GPU, fit по бюджету памяти (ADR-001 §6), корректность chat template.

### 4.6. LiteLLM Gateway на борту
- **RT-23.** Встроенный **LiteLLM Gateway** запускается как управляемый сервис внутри приложения.
- **RT-24.** Публикация каждой обслуживаемой модели через Gateway как **OpenAI-compatible эндпоинт** (единый точка входа для клиентов).
- **RT-25.** Маршрутизация LiteLLM: routing/pooling между инстансами одной модели, fallback между моделями/движками, проксирование на внешние API (при наличии), учёт usage/cost.
- **RT-26.** Управление Gateway: списки моделей, ключи, алиасы, router config — через API и UI приложения.
- **RT-27.** Единый base URL для клиентов кластера (`https://cp:8443/gateway/v1`) и совместимый адрес `http://<cp>:4000` для клиентов прототипа; CP API — отдельный путь.

### 4.7. Замена прототипа
- **RT-28.** Миграция с прототипа `dgx-kit-main`: модели и веса прототипа подключаются без повторной загрузки; клиенты прототипа продолжают работать через LiteLLM :4000 с теми же именами моделей и ключами; прототип останавливается, откат возможен по runbook (критерии cutover — ADR-001 §1).

---

## 5. Нефункциональные требования

- **NF-1 (Производительность):** телеметрия с задержкой < 5 с; overhead Agent'а на узле < 2% CPU в простое, < 5% при активной сервинге (вне учёта нагрузки самой модели).
- **NF-2 (Адресность/ARM):** всё приложение и зависимости — ARM64/aarch64 совместимы; единый бинарник Agent'а где возможно.
- **NF-3 (Надёжность):** auto-restart serving-контейнеров (restart policy агента); восстановление состояния Control Plane после перезапуска из реестра + кэша образов; RTO 300 с, RPO 24 ч (ежедневный dump реестра).
- **NF-4 (Безопасность):** mTLS между Control Plane и агентами (собственный CA в CP); **локальная аутентификация по логину и паролю** (argon2id) и опциональный внешний Keycloak (OIDC); RBAC viewer/operator/admin для API/UI; API-ключи; ротация ключей; агент управляет только своими контейнерами без `--privileged`; аутентификация к LiteLLM Gateway (keys/scopes).
- **NF-5 (Ресурсы):** никогда не допускать OOM в unified pool: сумма бюджетов моделей в байтах ≤ измеренная память узла × (1 − headroom), headroom настраиваемый, по умолчанию 10% (формула ADR-001 §6).
- **NF-6 (Термо-границы):** встроенная политика throttling/shed по тепловым порогам DGX Spark; предотвращение thermal throttle за счёт планировщика.
- **NF-7 (Масштабируемость):** корректная работа на 1 и 2 узлах в релизе 1.0; схема данных и протокол без ограничений на число узлов (до 8 без перепроектирования).
- **NF-8 (Наблюдаемость):** health/readiness probe, метрики экспорта (OpenMetrics/Prometheus), structured логи, trace ID для запросов через Gateway.
- **NF-9 (Развёртывание):** установка на DGX OS: CP и сервисы — docker compose под systemd, агент — статический бинарник + systemd-юнит; установщик одной командой; автозапуск при boot.
- **NF-10 (Окружения):** установка окружения движка ≤ 20 мин при прогретом кэше образов и ≤ 45 мин на чистом узле, включая сборку gb10-образа.

---

## 6. Технологический стек (ADR-000 B8, ADR-001)

- **Node Agent:** Go (статический бинарник linux/arm64), NVML для GPU-телеметрии, Docker Engine API для контейнеров движков.
- **Control Plane:** Python 3.12 + FastAPI + uvicorn.
- **Движки:** vLLM (образы `vllm/vllm-openai`, NGC или собственные gb10-сборки), llama.cpp server (CUDA-образ). Изоляция — OCI-образ на `engine:version` (ADR-001 §2).
- **LiteLLM Gateway:** контейнер под управлением CP, отдельный Postgres (`litellm-db`).
- **Frontend:** React 18 + TypeScript + Vite; WebSocket/SSE для live-телеметрии; график-библиотека в бандле (без CDN).
- **Хранилище:** SQLite — реестр (`db/migrations/`); Prometheus — метрики и история; Alertmanager — доставка алертов (ADR-001 §3).
- **Аутентификация:** локальные пользователи CP + опциональный Keycloak OIDC (ADR-001 §4).
- **Протокол Agent↔Plane:** gRPC, один bidi-стрим, инициирует агент, mTLS (ADR-001 §7).

---

## 7. Модель данных модели (схема конфигурации)

Канон — схема `Model` / `ModelCreate` в `openapi.yaml` v0.3; ниже — её смысл.

```jsonc
{
  "id": "uuid",
  "name": "slug [a-z0-9-]{1,64} — имя модели в Gateway (ADR-000 B4)",
  "display_name": "string",
  "task": "chat_completions" | "completions" | "embeddings",
  "engine": "env-key engine:version, напр. \"vllm:0.30.0\" или \"vllm:0.29-gb10\"",
  "format": "safetensors" | "gguf",
  "quant": "string (напр. FP8, NVFP4, Q4_K_M)",
  "weights": {                                // union по source_kind — ADR-001 §10
    "source_kind": "local" | "hf" | "url",
    "local_path": "абсолютный путь к файлу или каталогу на узле (local)",
    "hf":  { "repo": "org/name", "file": "только для mode=file", "revision": "опц.",
             "token_name": "имя токена из /hf/tokens (приватные репо)", "mode": "file" | "snapshot" },
    "url": { "url": "https://…", "sha256": "опц.", "expected_size_bytes": "опц." },
    "size_bytes": "int (оценка; после загрузки — фактический)",
    "sha256": "опц.; при задании — обязательная проверка перед start"
  },
  "context_length": "int",
  "kv_cache_bytes": "int — бюджет KV-cache, → vLLM --kv-cache-memory-bytes (ADR-001 §6)",
  "kv_cache_dtype": "auto | fp8 | …",
  "n_parallel": "int — одновременных запросов (vLLM --max-num-seqs, llama.cpp -np)",
  "batch_size": "int",
  "n_gpu_layers": "int (llama.cpp)",
  "chat_template": "string | null",
  "speculative": "object | null — speculative decoding (vLLM --speculative-config)",
  "extra_args": ["дополнительные флаги движка"],
  "placement_node_id": "string | null — явный узел; null = выбирает планировщик",
  "relocation_policy": "migrate" | "stop",
  "serving_port": "int, авто 18000–18999",
  "aliases": ["дополнительные имена в Gateway — для совместимости с клиентами прототипа"],
  "status": "draft|validated|queued|needs_relocation|loading|serving|idle|stopped|error",
  "budget_bytes": "вычисляемое: weights + kv_cache + engine_overhead",
  "created_at_ms": "epoch ms", "updated_at_ms": "epoch ms"
}
```

## 8. Поверхность API (основные эндпоинты)

### 8.1. Кластер и узлы
- `GET    /api/v1/nodes` — узлы и статус (`online|degraded|offline`)
- `POST   /api/v1/nodes` (admin) → 201 `PairingTicket {node_id, pairing_code TTL 900 с}` (B3)
- `POST   /api/v1/pair` — `{pairing_code, public_key_pem, hostname}` → 201 leaf cert (TTL 30 суток) + CA bundle
- `GET/DELETE /api/v1/nodes/{id}` — детали; delete → 202 Operation (drain+remove)
- Моментальная телеметрия узла — в `GET /api/v1/nodes` и `/api/v1/stream/telemetry` (канон имён — protocol §4, B9)
- `GET    /api/v1/nodes/{id}/history?from&to&step_seconds` — таймсерия (Prometheus через CP)
- `GET    /api/v1/cluster` + `/api/v1/cluster/history` — агрегаты/история кластера (B15)

### 8.2. Модели
- `GET /api/v1/models` (фильтры status/engine), `POST` → 201 draft
- `GET/PATCH/DELETE /api/v1/models/{id}` — delete на serving → 409 (B12)
- `POST /api/v1/models/batch` → 202 Operation (B13)
- `POST /api/v1/models/{id}/start|stop|restart|reload` → **202 + Operation** (B13, не синхронный 200)
- `GET  /api/v1/models/{id}/transitions` — история статусов (model_status_event)
- `GET  /api/v1/models/{id}/metrics` — runtime-метрики (409 для не-serving, RT-10a)
- `GET  /api/v1/models/{id}/requests` — журнал запросов (SQLite, 7 дней, источник — LiteLLM)
- `GET  /api/v1/models/{id}/fit` — fit-оценка по узлам (формула ADR-001 §6)
- `GET  /api/v1/operations` + `/api/v1/operations/{id}` — асинхронные операции (B13)

### 8.3. Движки
- `GET /api/v1/engines`, `GET /api/v1/engines/{engine}/{version}` — версии + совместимость с узлами
- `POST /api/v1/engines/install` | `/uninstall` → 202 Operation (install-plan — docs/design/manifests.md §3)
- Окружение = образ: `GET /api/v1/engines/{engine}/{version}` отдаёт `image`, `image_digest`, refcount и статусы по узлам

### 8.4. LiteLLM Gateway
- `GET/POST /api/v1/gateway/models`, `DELETE /api/v1/gateway/models/{name}` — публикация (slug = `model.name`, B4)
- `GET/POST /api/v1/gateway/routes`, `DELETE /api/v1/gateway/routes/{id}` — маршруты/fallback
- `GET/POST /api/v1/gateway/keys`, `DELETE .../keys/{id}`, `POST .../keys/{id}/rotate` — секрет однократно
- Инференс: OpenAI-compatible base `https://cp:8443/gateway/v1`; для клиентов прототипа — `http://<cp>:4000` (ADR-001 §9)
- Cost/usage/latency per-request из LiteLLM — источник cost-метрик (§3.2)

### 8.5. Алерты, HF-токены, стримы
- `GET/POST /api/v1/alerts/rules`, `PATCH/DELETE /api/v1/alerts/rules/{id}` — правила в SQLite (канон, B17)
- `GET /api/v1/alerts/events?state=`, `POST /api/v1/alerts/events/{id}/ack`
- `GET/POST /api/v1/hf/tokens`, `DELETE /api/v1/hf/tokens/{id}` — 409 при source_kind=hf
- `GET /api/v1/stream/telemetry` (WS 101/SSE) — `StreamMessage{type: telemetry|model_metrics|alert|operation}`
- `GET /api/v1/stream/models/{id}/metrics` (WS/SSE)

### 8.6. Аутентификация и пользователи (ADR-001 §4)
- `POST /api/v1/auth/login` `{username, password}` → 200 + session-cookie и JWT; `POST /api/v1/auth/logout`; `GET /api/v1/auth/me`
- `GET /api/v1/auth/oidc/login` → redirect в Keycloak (если настроен); `GET /api/v1/auth/oidc/callback`
- `GET/POST /api/v1/users`, `PATCH/DELETE /api/v1/users/{id}` (admin) — локальные пользователи и роли

### 8.7. Веб-интерфейс
- SPA `/` и `/app`; вход по логину/паролю (локальные пользователи) или через Keycloak OIDC, API-key для автоматизации; дашборды, live-телеметрия, редактор моделей, тестовый чат, менеджер движков, панель Gateway;
- Dashboard «Модели»: TTFT/TPOT/throughput/cache-hit/queue/GPU mem/spec-acceptance, live-таймсерии, алерты (`observability-metrics.md` §3.1).

> Ответы — JSON; ошибки — единый `Error{code,message,details}` (enum кодов — ADR-000 §2). Асинхронные операции — 202 + `Operation`. Время в ответах — epoch ms. Защита: session/JWT (локальный вход) + RBAC; REST на 8443 (nginx), mTLS агент→CP — 18443 (ADR-001 §9).

---

## 9. Жизненный цикл конфигурации модели (workflow)

1. **Создание:** пользователь задаёт конфиг (§7) через UI/API → валидация схемы.
2. **План размещения:** планировщик выбирает узел(ы) по free memory/температуре/GPU; проверка совместимости движок-версия-память.
3. **Подготовка окружения:** Env Manager обеспечивает образ `engine:version` на узле (кэш, pull или сборка); verify внутри образа.
4. **Загрузка весов:** из кэша/реестра или удалённо с верификацией хеша; размещение на узле(ах).
5. **Запуск serving:** старт контейнера vLLM/llama.cpp с бюджетом памяти в байтах; health-check; регистрация OpenAI-compatible эндпоинта.
6. **Публикация через Gateway:** модель становится доступна как endpoint LiteLLM.
7. **Наблюдаемость:** runtime metrics, health-check'и, алерты.
8. **Изменение/переразмещение:** patch конфига → пересчёт плана → hot/reload или restart.
9. **Останов/удаление:** graceful shutdown, освобождение памяти и env (по необходимости).

---

## 10. Политика управления памятью и теплом (специфика DGX Spark)

- **Guardrails памяти:** глобальный учёт unified pool; reservation headroom; приоритет моделей по QoS; при достижении порога — pause/shed менее важных инстансов.
- **Термо-политика:** мониторинг GPU + SoC температуры; пороговые уровни: warning (75 °C) → снижение concurrent/batch; critical (85 °C) → shed нагрузки или перенос на второй узел; защита от thermal throttle.
- **Питание:** учёт TDP/типичного потребления; при cluster-wide пике питания — деэскалация (в т.ч. через планировщик).

---

## 11. Риски и их обработка

| Риск | Обработка |
|---|---|
| ARM64-несовместимость движка/модели | Env Manager + проверка совместимости; кэш ARM-сборок; fallback на поддерживаемую версию |
| OOM в unified memory | global memory tracker, headroom, shed, миграция |
| Thermal throttle (пассивное охлаждение) | термо-политика, shed, миграция, планирование по температуре |
| Конфликт версий vLLM | строгая изоляция env per engine-version; маппинг модель→env |
| Потеря узла в кластере | переразмещение моделей, fault-tolerance, auto-reconnect |
| Зависимость от внешних репозиториев (HF) | локальный кэш весов и env, верификация хеша, оффлайн-режим |
| LiteLLM как единая точка отказа | health/readiness, авто-перезапуск, возможность работы без Gateway (прямой доступ к бэкендам) |
| Срыв замены прототипа | контракт-тест клиента до cutover, параллельная работа на непересекающихся портах, runbook отката (ADR-001 §1) |
| Хрупкие сборки vLLM под sm_121 | образы с фиксированным digest, собственные gb10-сборки из Dockerfile с патчами, smoke на железе перед публикацией образа |

---

## 12. Этапы реализации (дорожная карта)

0. **Этап 0 (контракты):** ADR-000 + ADR-001, `openapi.yaml` v0.3, `proto/agent.proto` (dgx.v1), миграции SQLite, `docs/design/manifests.md`, `TESTING.md`, CI-гейт. Smoke vLLM на железе пройден (`docs/spark/baseline-2026-11-07.md`).
1. **Скелет:** CP, агент, UI, compose, локальный вход.
2. **MVP-1 vLLM:** реестр, env-образы, lifecycle vLLM-моделей, бюджет памяти, базовая телеметрия, тестовый чат.
3. **MVP-2 Gateway + cutover:** LiteLLM :4000, публикация, алиасы и ключи прототипа, миграция весов, замена прототипа (RT-28).
4. **MVP-3:** телеметрия и история (Prometheus), алерты, runtime-метрики vLLM, Keycloak OIDC.
5. **MVP-4:** llama.cpp/GGUF, второй узел (per-node placement, relocation), термо-политика.
6. **Hardening.** Мультинод NCCL — релиз 1.1 (отдельный ADR).

Порядок, гейты и критерии приёмки — `dev-plan.md`; проверки — `TESTING.md`.

---

## 13. Решения по открытым вопросам

Решения зафиксированы в `docs/design/adr/ADR-000-resheniya-etapa-0.md` (B1–B17) и `docs/design/adr/ADR-001-peresmotr-arhitektury-v0.3.md`:
- Память — измеренная агентом (`mem_total_bytes`), headroom 10% в `settings`; лимит питания 240 W — `settings`; размещение per-node.
- Аутентификация: локальные пользователи обязательны; внешний Keycloak (realm `dgx`) — опционально; роли viewer/operator/admin; API-key для автоматизации.
- Работа без Gateway: прямые serving-порты 18000–18999 доступны всегда; Gateway — управляемый слой (B8).
- Air-gap: локальный registry/кэш образов движков + weights `source_kind=local`.
- Целевой профиль: до 4 моделей на узел в пределах `capacity` (ADR-001 §6); изменение — новый ADR.
- Открыто: контракт клиентов шлюза (модели, алиасы, ключи); rootless Podman + GPU; замер `engine_overhead_bytes`.

---

*Спецификация v0.3: канон решений — ADR-000 и ADR-001 (приоритет у ADR-001). Аппаратные параметры — datasheet DGX Spark и базовая линия на железе.*

---

## Приложение A. Приложенные детали (отдельные файлы)
- **`openapi.yaml`** — OpenAPI 3.1, v0.3: REST-контракт CP (схемы, security, 202+Operation, WS/SSE, auth, users).
- **`db/migrations/*.sql`** — SQLite (реестр); метрики — Prometheus (`deploy/compose/prometheus/`).
- **`protocol-mtls-grpc.md`** + **`proto/agent.proto`** — протокол агент → CP: mTLS, pairing, bidi-стрим.
- **`engine-isolation-arm64.md`** — изоляция движков: OCI-образ на `engine:version`, gb10-сборки, безопасность.
- **`integrations.md`** — локальная аутентификация + Keycloak OIDC, Hugging Face.
- **`observability-metrics.md`** — нормализованные runtime-метрики, маппинг vLLM/llama.cpp, Prometheus.
- **`docs/design/manifests.md`** — контракты: weights-union, env-manifest (образ), install-plan.
- **`docs/spark/baseline-2026-11-07.md`** — базовая линия vLLM на Spark.
- **`dev-plan.md` / `TESTING.md`** — этапы с гейтами; трассировка RT-1…28 + RT-10a + NF-1…10 → проверки.
