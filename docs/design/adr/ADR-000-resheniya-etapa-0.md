# ADR-000. Заморозка решений Этапа 0 (binder для B1–B17)

> **Исторический документ.** Проектная документация v0.3 (ноябрь 2026), по которой строилась система; с тех пор многое изменилось. Текущее устройство — [docs/architecture.md](../../architecture.md).
> *Historical design document (v0.3, Nov 2026), Russian only. For the current system see [docs/architecture.md](../../architecture.md).*

Статус: **Принят; частично заменён [ADR-001](ADR-001-peresmotr-arhitektury-v0.3.md)** (B3 SPIRE, B5, B6, B7, B14, B17 NF-6,
стратегия изоляции). Дата: 2026-11-07. При расхождении действует ADR-001; enum-таблица §2 остаётся каноном.
Спецификация: v0.1 → v0.2. Все артефакты Этапа 0 (openapi, proto, миграции, TESTING.md, правки
спецификации) обязаны соответствовать этому документу; расхождения разрешаются в его пользу.

## 1. Структура репозитория (монорепозиторий, git)

```
dgx-ui/
  dgx-spark-manager-spec.md      # v0.2
  openapi.yaml                   # v0.2 (корень — канон контракта REST)
  db-schema.sql                  # остаётся только до гейта 0 (канон переезжает в db/migrations/)
  proto/agent.proto              # канон wire-протокола (proto3)
  db/migrations/NNNN_*.sql       # порядок применения, PRAGMA user_version
  db/migrate.py                  # runner (python3 stdlib sqlite3)
  docs/design/adr/ADR-000-*.md          # этот файл
  docs/design/manifests.md              # манифесты weights/env/install-plan
  TESTING.md                     # трассировка RT/NF → тесты
  dev-plan.md                    # план (уже)
  agent/                         # Go: Node Agent (scaffold на Этапе 1)
  cp/                            # Python FastAPI: Control Plane (scaffold на Этапе 1)
  ui/                            # React+TS (scaffold на Этапе 1)
  deploy/compose/                # dev-окружение (Этап 1)
  scripts/check_consistency.mjs  # CI-скрипт гейта 0
  .github/workflows/ci.yml
```

`unsloth-tmp/` — удалить. LICENSE — решение владельца (файл не создаётся, README фиксирует
«Proprietary / internal use» до выбора).

## 2. Канонические enum'ы (единый источник истины)

| Enum | Значения |
|---|---|
| `model.status` | `draft`, `validated`, `queued`, `needs_relocation`, `loading`, `serving`, `idle`, `stopped`, `error` |
| `node.status` | `online`, `degraded`, `offline` |
| `weights.source_kind` | `local`, `hf`, `url` |
| `environment.status` | `created`, `installing`, `ready`, `error` |
| `environment_node.status` (per-node install) | `installing`, `installed`, `removing`, `failed` |
| `engine.channel` | `stable`, `beta`, `nightly`, `dev` |
| `model.task` | `chat_completions`, `completions`, `embeddings` |
| `operation.status` | `queued`, `running`, `succeeded`, `failed`, `cancelled` |
| `alert.severity` | `info`, `warning`, `critical` |
| `alert.state` | `active`, `acknowledged`, `resolved` |
| `role` / OAuth scope | `admin`→`dgx.admin`, `operator`→`dgx.operator`, `viewer`→`dgx.viewer` |
| `Error.code` | `bad_request`(400), `unauthorized`(401), `forbidden`(403), `not_found`(404), `conflict`(409), `unprocessable`(422), `rate_limited`(429), `internal`(500), `unavailable`(503) |
| `model_request.status` | `ok`, `abort` |
| `weights.hf_anonymous` | bool, default false |

**Переходы `model.status`:**
`draft → validated` (проход валидации RT-22) · `validated → queued` (старт) · `queued → loading →
serving` · `serving → idle` (timeout простоя) · `idle → loading` · `serving|idle → stopped` ·
`* → error` (с `error_message`+`transition_reason`) · `serving|queued → needs_relocation`
(потеря узла, RT-5) · `needs_relocation → queued` (переразмещение) · `stopped → queued` (рестарт) ·
`error → queued` (restart) · `error → draft` (правка конфигурации; ADR-001 §11).
Каждый переход пишется в `model_status_event(ts, model_id, from, to, reason)`.

`degraded` (node): триггеры — температура ≥ warning-порога, NVMe SMART-деградация, потеря >1 GPU из
пула, RAM-usage > 90%, нет heartbeat 15 с; `offline` — нет heartbeat 30 с (ADR-001 §7).

`weights` (канон тела модели, дискриминатор `source_kind`; имена полей = `openapi.yaml` `Weights`, ADR-001 §10):
- `local { local_path }`
- `hf { repo, file?, revision?, token_name?, mode: file|snapshot }` (без `token_name` — анонимно)
- `url { url, sha256?, expected_size_bytes? }`
- общие: `size_bytes?`, `sha256?`
Поля `size_bytes/sha256` опциональны: при отсутствии CP заполняет auto-fetch (HEAD/HF API) перед
`validated`. Тело модели = единая `ModelModel` (openapi), §7 спецификации приводится к ней.

**Канон env-id:** `{engine}:{version}` (например `vllm:0.6.4.post1`). В БД — uuid + колонки
engine/version; REST отдаёт `key="vllm:0.6.4.post1"`.

**Единицы:** время везде Unix **epoch ms** (INTEGER) в API/proto/БД (замена `last_seen` epoch s);
память — байты; температуры °C; `env_overhead_pct` = % от 137438953472 (RAM узла), лимит 5%
(engine-isolation); headroom NF-5 и fit — формула ADR-001 §6.

**Формат ошибок:** `{error:{code,message,details?}}`, `code` — enum выше. Каждый путь openapi:
≥1 success-код + ≥3 error-кодов (400/401/403/404/409 как минимум релевантные).

## 3. Решение по блокерам B1–B17

- **B1** — enum + переходы §2 выше; в `openapi`/CHECK БД/§7 одинаковые.
- **B2** — `weights` §2 выше; `source_url` добавлен; §7 спецификации = канон openapi.
- **B3 (onboarding/pairing)** — *CA: собственный в CP вместо SPIRE (ADR-001 §8)*; CP содержит CA (SPIRE-server; compose-сервис `spire-server`, prod —
  systemd). Flow: `POST /api/v1/nodes {name, tags}` → `201 {id, pairing_code, expires_at}`
  (code 24 chars, TTL 900 с, одноразовый) → агент `POST /api/v1/pair {node_id, pairing_code,
  public_key_pem, agent_version, device_fingerprint}` (HTTPS, без MTLS) → `201 {leaf_cert_pem,
  ca_bundle_pem, expires_at}` leaf 1 ч; ротация gRPC `RotateCredential` при 80% TTL.
  `DELETE /api/v1/nodes/{id}` → команда `drain` + отзыв allowlist (следующая ротация не получит leaf).
- **B4 (Gateway)** — канон: LiteLLM managed-сервис, Postgres provisioning. Идентичность модели в
  Gateway — slug `name` `[a-z0-9-]{1,64}` (PK `gateway_model`), отображается на uuid модели.
  Эндпоинты: `GET/POST /gateway/models`, `POST/DELETE /gateway/models/{name}` (publish/unpublish,
  body `{model: name}`), `GET/POST/DELETE /gateway/keys` (ключи Gateway: key+scopes+rotations),
  `GET/POST/DELETE /gateway/routes` (routes/aliases/router config), `POST /gateway/keys/{id}/rotate`,
  HF-токены отдельно: `GET/POST/DELETE /hf/tokens` (не в gateway-namespace).
- **B5 (NCCL)** — *заменено ADR-001 §5: мультинод вне 1.0*; было: multi-node входит в релиз 1.0 (RC) как обязательная возможность (RT-4); трек —
  Этап 6 параллельно MVP-4; MVP-1..4 срезают single-node. §12 спецификации правится: MVP-5 =
  «multi-node NCCL, обязательный в 1.0, разрабатывается параллельно MVP-4».
- **B6 (TSDB)** — *заменено ADR-001 §3: Prometheus, Timescale удалён*; было: TimescaleDB 2.x (compose-сервис `timescale`, :5432): hypertables
  `node_telemetry` (chunk 1 day, raw retention 30 дней), `model_metrics` (raw 7 дней),
  `model_requests` (raw 7 дней), policy summary-таблицы (hourly, 13 мес). SQLite — только
  registry-сущности; `node_telemetry` из SQLite удаляется.
- **B7 (Auth/RBAC)** — *ADR-001 §4: локальный вход обязателен, Keycloak опционален*; было: Keycloak 24+ (compose :8080 internal, realm `dgx`, client `dgx-ui`).
  OIDC Code+PKCE, JWT TTL 15 мин, JWKS-валидация в CP. Per-operation `security` в openapi по
  scope-матрице §4. UI-матрица роль→контрол (viewer: read-only; operator: models start/stop +
  publish; admin: nodes, engines, keys, alerts, node command). При недоступном Keycloak —
  read-only режим (integrations.md).
- **B8 (стек)** — CP: Python 3.12 + FastAPI + uvicorn (рекомендация §6). Agent: Go. UI:
  React 18 + TS + Vite. LiteLLM pin фиксируется в compose на Этапе 1. Открытый вопрос рамке
  «Go CP» закрыт в пользу FastAPI (право вето до Этапа 1).
- **B9/B11 (стримы + канон телеметрии)** — REST `NodeTelemetry` (openapi L43-102) = канон;
  `TelemetryEvent` протокола переименовывается в те же имена/структуры. WS/SSE кадры:
  `{type: "telemetry"|"model_metrics"|"alert"|"operation", ts, node_id?, model_id?, payload}`,
  `payload` = `NodeTelemetry` | `RuntimeMetrics` | `AlertEvent` | `Operation` (схемы openapi).
- **B10 (proto)** — `proto/agent.proto` proto3, полный набор (ниже §5); wire = protobuf,
  JSON-over-gRPC отвергнут.
- **B12 (БД v2)** — миграции §4.
- **B13 (контракты)** — все async-операции: `202 {operation_id, status:"queued"}`;
  `GET /api/v1/operations/{id}` (+`/operations?model_id=`); batch: `POST /api/v1/models/batch`
  body `{action: start|stop|restart|reload, ids:[uuid]}` → 202 Operation. `PATCH /models/{id}` =
  RFC 7386 merge-patch; идемпотентность через `If-Match`/ETag. `GET /healthz` (liveness),
  `GET /readyz` (readiness: БД+TSDB+SPIRE reachable) — без auth.
- **B14 (порты)** — *заменено ADR-001 §9 (порт агента 19443 удалён, LiteLLM :4000 открыт в LAN)*:

  | Сервис | Порт | Примечание |
  |---|---|---|
  | CP gRPC (агенты, mTLS SPIRE) | 18443 | слушает CP; leaf-TTL 1ч, RotateCredential |
  | Agent gRPC (команды/стримы, mTLS) | 19443 | на каждом узле-агенте; единственный входящий |
  | HTTP → HTTPS | 80 | nginx 301 на 8443 |
  | CP REST /api/v1 + /auth/* + UI + Gateway /gateway/v1 | 8443 | TLS reverse proxy (nginx/traefik) |
  | LiteLLM Gateway (внутр.) | 4000 | наружу только через 8443 `/gateway/v1` |
  | Prometheus / Alertmanager | 9090 / 9093 | internal |
  | Keycloak / Timescale | 8080 / 5432 | internal |
  | Serving-модели | 18000–18999 авто | ручная override 1024–65535 (кроме занятых) |
  | UI dev (Vite) | 5173 | dev-only |
  | `/metrics` CP+агента | 9091 (CP), агент → scrape через CP-прокси | OpenMetrics |

- **B15 (UI-агрегаты)** — новые эндпоинты в openapi (см. §4): `GET /cluster` (single cluster:
  {cluster_id, coordinator_node_id, nodes_online, models_serving, gpu_util_avg_p95_1h,
  ttft_p95_avg, cache_hit_avg, soc_temp_max}), `GET /cluster/history?from&to&step_seconds`
  (бакеты), `GET /nodes/{id}/history?from&to&step_seconds`, `GET /models/{id}/fit` (dry-run:
  per-node {node_id, fit: bool, fit_score, free_bytes, est_model_bytes, reasons[]}),
  `GET /models/{id}/requests?limit&from` (per-request журнал), `GET/POST/DELETE /alerts/rules`
  (пороги), `GET /alerts/events?state&severity`.
- **B16 (манифесты)** — `docs/design/manifests.md`: weights/env/install-plan JSON-схемы.
- **B17 (приёмка/NF-цели)** — целевые значения (право вето): NF-3 RTO 300 с / RPO 24 ч (ежедневный
  dump registry); NF-7 — 10 concurrent моделей на 8 узлах, деградация TTFT p95 ≤ 20% от одиночного
  прогона; NF-1 — телеметрия end-to-end < 5 с; NF-10 (ADR-001 §11; было ошибочно NF-6) — env install ≤ 20 мин (кэш прогрет) /
  ≤ 45 мин (чистый узел); тепловые пороги: `temp_warning=75 °C`, `temp_critical=85 °C`;
  `ttft_p95_warning=300 ms`, `cache_hit_warning=0.5`, `error_rate_warning=0.01`. Пороги — config
  (таблица `alert_rule`), не хардкод UI.

## 4. Матрица security (per-operation) + БД v2 (миграции)

**Security (openapi per-operation `security`):** GET-эндпоинты — `dgx.viewer`;
models start/stop/restart/reload, publish/unpublish, batch — `dgx.operator`; nodes POST/DELETE,
pair — public (pairing_code), engines install/uninstall, keys/routes/hf tokens, alerts rules,
node command — `dgx.admin`; `/healthz|/readyz` — public.

**`db/migrations/`:** `0001_registry_base.sql` (PRAGMA user_version=1): nodes (status enum,
last_seen_ms, pairing fields, pairing_code single-use), models (status enum incl. validated/
needs_relocation, +placement_mode/placement_strategy, port nullable auto, task, quantization,
extra JSON, env_key, hf_token_ref, gateway_name slug), model_weights (source_kind CHECK
local|hf|url, все sub-поля), environments (engine,version,channel,status,key UNIQUE),
environment_node (env_id,node_id,status,refcount,UNIQUE(env_id,node_id)), model_node
(model_id,node_id,role coordinator|worker — карта размещения), operations (id,status,payload,
result,ts_*), model_status_event (from,to,reason), hf_token (id,name,secret_b64,rotated_at),
gateway_key/gateway_model/gateway_route (routes+aliases), alert_rule (severity,metric,threshold,
scope), alert_event, model_request (ts_ms,model_id,tokens_in,tokens_out,ttft_ms,latency_ms,status),
api_secret AES-GCM (`secret_cipher`, не secret_b64). **НЕТ** time-series (B6).
`0002_defaults.sql` (user_version=2): дефолтные alert_rule, engine catalog seed (llama.cpp/vllm
stable), settings singleton. Time-series живут в Timescale (DDL — `deploy/compose/timescale/`,
runner — миграции TSDB отдельным SQL).

## 5. `proto/agent.proto` — полный набор (proto3, package dgx.v1)

Services: `NodeChannel` (node→CP: `Hello`, `StreamTelemetry(stream TelemetryEvent)`, `Heartbeat`,
`CommandAck`, `RotateCredential`), `ControlPlane` (CP→node: `WatchCommands(stream Command)`,
`PushEnv(EnvInstallSpec)`, `PoolLease`, `PoolRelease`); server-streaming ответов: `CommandStream`,
`NodeStatusStream` (per protocol §3: WatchCommands→stream Command; WatchStatus→stream NodeStatus).
Messages (полные, с номерами полей): `Hello`, `NodeId`, `TelemetryEvent` (= канон REST §2/B9),
`TelemetryRequest`, `Heartbeat`, `Command` (op: start_model|stop_model|restart_model|reload_model|
drain|env_install|env_remove|pool_lease|pool_release, payload oneof), `CommandAck` (id, status,
message) — единственный ACK, `CommandReply` удалён, `CommandStream`, `NodeStatus`,
`EnvironmentKey`, `EnvironmentInfo`, `ClusterAck`, `PoolLeaseSpec`, `PoolRelease`,
`PoolReleaseAck`, `RotateCredentialRequest/Response`, `ErrorInfo`.

## 6. Прочее

- Секреты: AES-256-GCM, master key `/etc/dgx/keys/master.key` 0600 (или env `DGX_MASTER_KEY`);
  шифруются `api_secret`, `hf_token.secret_cipher`. Ротация эндпоинтами B4.
- `model.name` unique slug `[a-z0-9-]{1,64}` = gateway identity (B4).
- Time-единицы §2; `pairing_code` TTL 900 с; SVID leaf TTL 3600 с, renewal at 2880 с.
- Манифесты: `docs/design/manifests.md` (weights/env/install-plan).
- Переиспользование прототипа: dgx-kit-main — reference (NVML-коллекторы, HF-head, OIDC-обвязка);
  port на Go (agent) / Python (CP); прямого импорта нет.
- Правки спецификации v0.2 (фиксация): §4.5 (enum), §7 (weights/extra→openapi-канон), §8
  (список эндпоинтов v0.2 + `/healthz`), §12 (формулировка MVP-5/B5), §13 (закрытые вопросы →
  «Принято ADR-000»), опечатки. Раздел «Тестирование/Приёмка» — ссылка на `TESTING.md`.
