# ADR-001. Пересмотр архитектуры v0.3: замена прототипа, контейнеры, упрощение инфраструктуры

> **Исторический документ.** Проектная документация v0.3 (ноябрь 2026), по которой строилась система; с тех пор многое изменилось. Текущее устройство — [docs/architecture.md](../../architecture.md).
> *Historical design document (v0.3, Nov 2026), Russian only. For the current system see [docs/architecture.md](../../architecture.md).*

Статус: **Принят владельцем** 2026-11-07 (ревью спецификации, ответы владельца в треде проекта).
Заменяет решения ADR-000 там, где они противоречат этому документу: B3 (SPIRE), B5 (NCCL в 1.0),
B6 (Timescale), B7 (Keycloak обязателен), B14 (порт агента 19443), B17 (нумерация NF-6), стратегию
изоляции `engine-isolation-arm64.md` v0.2. Канон enum'ов остаётся в ADR-000 §2 (с правками §11 ниже).
Спецификация: v0.2 → **v0.3**.

## 0. Вводные владельца

| Вопрос | Ответ (2026-11-07) |
|---|---|
| Мультинод в первом релизе | Не нужен. На первом этапе максимум **2 Spark**, соединённых напрямую |
| Аутентификация | Есть внешний Keycloak, но обязательна и **локальная аутентификация по логину и паролю** |
| Прототип `dgx-kit-main` | Система должна **заменить прототип**, как только сможет запускать модели в vLLM для внешнего клиента шлюза |
| Работа с репозиторием | Коммиты напрямую в `main` |

Факты с железа (`docs/spark/baseline-2026-11-07.md`): GB10 sm_121, драйвер 580.178.04, CUDA 13.0,
`vllm/vllm-openai:v0.30.0` (vllm 0.30.0, torch 2.13.0+cu130) поднимает модель и возвращает память;
ОС видит 121 GiB из 128. Прототип: vLLM в контейнерах (включая патченные gb10-сборки с FlashInfer
0.7.0), `--kv-cache-memory-bytes`, LiteLLM :4000 + Postgres, встроенная аутентификация.

## 1. Цель релиза 1.0 = замена прототипа (D1)

Первый релиз — это система, которая заменяет `dgx-kit-main` на Spark для клиентов шлюза.
**Критерии замены** (гейт «Cutover», `dev-plan.md` Этап 3):

1. vLLM-модели из каталога прототипа запускаются и останавливаются из UI/API нового CP (≥ 1 модель
   на образе `dgx-kit/vllm:*-gb10`, ≥ 1 на `vllm/vllm-openai`).
2. OpenAI-совместимый endpoint LiteLLM доступен клиентам **на том же адресе :4000** с теми же именами
   моделей (алиасы) и ключами, что выдавал прототип; `/v1/models`, `/v1/chat/completions` (stream и
   без), `/v1/embeddings` проходят контракт-тест клиента.
3. Веса прототипа (`~/models`) подключаются без повторной загрузки (`source_kind=local`).
4. Прототип останавливается, его порты 3000/4000/8100–8199 освобождаются; откат — повторный запуск
   прототипа (runbook), данные нового CP при этом не теряются.

Всё, что не нужно для этих критериев (llama.cpp, телеметрия-история, алерты, второй узел), идёт
после cutover. Открытый вопрос: точный список эндпоинтов, имён моделей и ключей, которые используют
клиенты, — собрать с прототипа (`/api/running`, конфиг LiteLLM) до начала Этапа 3.

## 2. Изоляция движков: контейнер по умолчанию (D2)

- **Окружение (env) = OCI-образ** с NVIDIA Container Toolkit (`--gpus all`, без `--privileged`).
  Ключ остаётся `{engine}:{version}`; добавляются `image` (ref), `image_digest` (sha256, фиксирует
  сборку), `source` (`pull` | `build`), `build_ref` (Dockerfile + патчи в репозитории для gb10-сборок).
- RT-15 (несколько версий одного движка одновременно) выполняется разными образами рядом; refcount и
  guard удаления (409 при refcount > 0) сохраняются.
- **llama.cpp** — тоже контейнер (CUDA-сборка `server-cuda13` под sm_121). NEON важен только для
  CPU-фолбэка. uv venv — запасной режим для разработки, не для prod.
- Кэши ядер (`~/.cache/flashinfer`, `~/.cache/vllm-jit` → `/var/lib/dgx/cache/{engine}/{version}`)
  монтируются в контейнер; первый холодный старт учитывается таймаутом `loading` (по умолчанию 900 с).
- `env_overhead_pct` переопределяется: память процессов контейнера сверх бюджета модели (§6), % от
  измеренного `mem_total` узла; лимит 5% остаётся целевым.
- Манифест env (`docs/design/manifests.md` §2) и install-plan (§3) переписаны под образы: preflight (диск) →
  pull или build → verify (`python -c "import vllm, torch; torch.cuda.is_available()"` внутри образа,
  capability 12.1) → `environment_node.status=installed`.

**Безопасность (D3).** Агент работает под пользователем `dgx-agent` в группе `docker`; это эквивалент
root, риск принят для 1.0. Ограничения в коде агента: управляет только контейнерами с меткой
`dgx.managed=true`, не запускает `--privileged`, монтирует только фиксированный набор путей (веса
read-only, кэши), сеть `host` с привязкой serving-порта к `127.0.0.1` или адресу прямого линка
(nftables allowlist не реализован, 2026-12-31).
Rootless Podman с GPU на DGX OS — проверить на железе в Этапе 7 (кандидат на 1.1).

## 3. Хранилища и наблюдаемость (D4)

| Данные | Было (ADR-000) | Стало |
|---|---|---|
| Реестр (узлы, модели, env, операции, ключи, правила) | SQLite | **SQLite** (CP на одном узле, §5; WAL, ежедневный dump — RPO 24 ч) |
| Телеметрия узлов и runtime-метрики моделей | TimescaleDB + Prometheus | **Prometheus** (retention 30 дней) + recording rules; Timescale удалён |
| История для UI (`/nodes/{id}/history`, `/cluster/history`) | Timescale | PromQL `query_range` через CP |
| Пороги алертов | `alert_rule` (SQLite) + `rules.yml` | `alert_rule` — канон; CP генерирует файл правил Prometheus и делает reload |
| События алертов | `alert_event` | Alertmanager → webhook CP → `alert_event` |
| Журнал запросов (`/models/{id}/requests`) | Timescale + `model_request` | `model_request` (SQLite, 7 дней), источник — callback/spend logs LiteLLM |
| LiteLLM | Postgres в общей БД Timescale | **Отдельный Postgres** (`litellm-db`, БД `litellm`) |

## 4. Аутентификация: локальная + внешний Keycloak (D5)

- **Локальные учётные записи** обязательны: таблица `app_user` (`username`, `password_hash` argon2id,
  `role` ∈ viewer|operator|admin, `disabled`, `last_login_ms`). Вход `POST /auth/login` → HttpOnly
  session-cookie для UI и JWT (TTL 15 мин, refresh 12 ч) для API; `POST /auth/logout`, `GET /auth/me`.
  Первый admin создаётся установщиком (`dgx-cp create-admin`), пароль не хранится в конфиге.
- **Внешний Keycloak** — опциональный провайдер OIDC (Code + PKCE), настраивается через
  `settings` (`oidc_issuer`, `oidc_client_id`, маппинг ролей realm → viewer/operator/admin). Вход
  через Keycloak и локальный работают одновременно; при недоступном Keycloak локальный вход работает
  (break-glass admin).
- API-ключи (`X-Api-Key`) для автоматизации — не реализованы (2026-12-31): скрипты узла берут JWT командой
  `dgx-cp admin-token`, агенты к ComfyUI — ключи `dgxk_…`.
- Матрица ролей ADR-000 §4 без изменений; scope'ы `dgx.viewer|operator|admin` — те же имена ролей.
- Keycloak удалён из базового compose (остаётся профиль `oidc-dev` для локальной проверки).

## 5. Топология: фиксированный CP, ≤ 2 узла, без мультинода (D6)

- **CP работает на назначенном узле** (`settings.cp_node_id`, задаётся при установке). Выборов
  координатора нет (RT-2 изменён). Восстановление — перезапуск CP из SQLite + dump (NF-3).
- **Релиз 1.0: 1–2 узла DGX Spark**, соединённые напрямую (ConnectX-7). Размещение только per-node:
  каждая модель целиком на одном узле. Схема данных и протокол не ограничивают число узлов
  (NF-7: до 8 без перепроектирования), но гейты 1.0 проверяются на 1 и 2 узлах.
- **Multi-node inference (NCCL, tensor/pipeline parallel)** — вне 1.0, кандидат на 1.1.
  `placement.mode=multi_node`, `multi_config`, PoolLease/PoolRelease убраны из контрактов v0.3 и
  вернутся отдельным ADR. RT-4 и RT-5 изменены соответственно.

## 6. Учёт памяти в байтах (D7)

- Параметр модели `kv_cache_bytes` (→ vLLM `--kv-cache-memory-bytes`) заменяет `gpu_memory_percent`.
  Процент в UI — производное значение для отображения.
- **Бюджет модели** `budget_bytes = weights_bytes + kv_cache_bytes + engine_overhead_bytes`;
  `engine_overhead_bytes` — из `settings` по движку (стартовое значение vLLM — 4 GiB, уточняется
  замером на Этапе 3).
- **Fit:** `capacity = mem_total_bytes × (1 − headroom_pct/100)`, где `mem_total_bytes` — измеренная
  агентом память узла (на Spark ~121 GiB, не константа 128 GiB), `headroom_pct` из `settings`
  (по умолчанию 10, NF-5). `fit_ratio = (Σ budget_bytes активных моделей + budget_bytes новой) /
  capacity`. Вердикт: `fit` ≤ 0.9, `tight` 0.9–1.0, `nofit` > 1.0 (старт → 422).
- Процессы вне управления CP (например, прототип во время миграции) учитываются через фактически
  занятую память узла: `capacity` уменьшается на `mem_used_unmanaged`.

## 7. Протокол агент ↔ CP (D8)

- **Агент сам подключается к CP:18443** и держит один двунаправленный поток
  `NodeChannel.Connect(stream AgentMessage) returns (stream ControlMessage)`: вверх идут hello,
  heartbeat, телеметрия, ACK и прогресс команд; вниз — команды. Входящего порта на узле нет
  (**19443 удалён**).
- Отдельный unary `NodeChannel.RotateCredential` для продления leaf-сертификата.
- Heartbeat каждые 5 с; узел `degraded` после 15 с без heartbeat, `offline` после 30 с (было 300 с —
  съедало весь RTO). Порог алерта `node_offline_s` = 30.
- Команды идемпотентны по `command_id` (= `operation_id`), повтор CP после переподключения.

## 8. PKI: собственный CA в CP вместо SPIRE (D9)

- CP содержит маленький CA (ключ ECDSA P-256, `/etc/dgx/pki/`, 0600). Pairing B3 без изменений:
  одноразовый `pairing_code` → `POST /pair` → leaf 1 ч + CA bundle, ротация на 80% TTL.
- Формат SAN сохраняется (`spiffe://dgx.local/node/{node_id}`, `spiffe://dgx.local/cp`), чтобы
  переход на SPIRE остался возможен. SPIRE удалён из compose; `join_token`/`spire_id` удалены из API.
- TLS для 8443 (nginx): сертификат от того же CA (dev) или от внешнего CA владельца (prod).

## 9. Порты v0.3 (замена ADR-000 B14)

| Сервис | Порт | Примечание |
|---|---|---|
| CP gRPC (агенты, mTLS) | 18443 | единственный канал агент ↔ CP |
| CP REST `/api/v1`, `/auth/*`, UI, `/gateway/v1` | 8443 | nginx TLS |
| HTTP → HTTPS | 80 | 301 на 8443 |
| LiteLLM Gateway | 4000 | **открыт в LAN** для совместимости с клиентами прототипа, только с ключами Gateway; также через 8443 `/gateway/v1` |
| Prometheus / Alertmanager | 9090 / 9093 | internal |
| Postgres LiteLLM | 5432 | internal (контейнерная сеть) |
| Serving-модели | 18000–18999 авто | override 1024–65535; прототип использует 8100–8199, не пересекаются |
| `/metrics` CP | 9091 | OpenMetrics |
| UI dev (Vite) | 5173 | dev-only |

## 10. Веса (D10)

- Канон имён полей — `openapi.yaml` `Weights`: `local_path`; `hf {repo, file, revision, token_name,
  mode}`; `url {url, sha256, expected_size_bytes}`; общие `size_bytes`, `sha256`. ADR-000 §2, §7
  спецификации и `docs/design/manifests.md` приведены к нему.
- Новое поле `hf.mode`: `file` (один файл, GGUF) | `snapshot` (весь репозиторий на ревизии, vLLM;
  `file` не обязателен). По умолчанию `snapshot` для vLLM, `file` для llama.cpp.
- Кэш весов на узле: `/var/lib/dgx/models/{repo}@{revision}/`; веса прототипа подключаются как
  `local` (`~/models/...`) без копирования.

## 11. Правки канона и исправления документов (D11)

- Переходы `model.status` дополнены: `error → queued` (restart), `error → draft` (правка конфигурации).
  `idle` = процесс остановлен, память освобождена, конфигурация и env сохранены; следующий запрос
  через Gateway или `start` делает cold start (`idle → loading`).
- NF-6 = термо-политика (как в спецификации). Время установки env вынесено в новое **NF-10**
  (≤ 20 мин с прогретым кэшем образов / ≤ 45 мин на чистом узле, включая сборку gb10-образа).
- Новое **RT-28**: миграция с прототипа и совместимость клиентов (критерии §1).
- Требований: RT-1…RT-28 + RT-10a = 29, NF-1…NF-10 = 10, всего **39** (было 37).
- `fit`: вместо «≤ 0.95 pool» — формула §6 (headroom 10%); ссылки на несуществующие разделы ADR-000 (седьмой и восьмой) и на ADR номер 6 и 7
  заменены ссылками на этот документ (§6, §2) и на ADR-000 §6 (переиспользование прототипа).
- HF-токены — только `/hf/tokens` и таблица `hf_token` (integrations.md исправлен).
- `docs/design/manifests.md`: статусы env приведены к ADR-000 §2 (`created|installing|ready|error`,
  per-node `installing|installed|removing|failed`).
- protocol: потеря узла → `needs_relocation` (не `queued`).
- §7 спецификации: убраны дубли `type`/`serving.engine`; движок задаётся `engine` (env-key) + `format`.
- compose: внутренние сервисы без публикации портов, отдельная БД LiteLLM, dev-TLS для nginx.

## 12. Последствия

- Переписаны: `dgx-spark-manager-spec.md` (v0.3), `engine-isolation-arm64.md`, `protocol-mtls-grpc.md`,
  `integrations.md`, `docs/design/manifests.md`, `observability-metrics.md` §2, `dev-plan.md`, `TESTING.md`,
  `openapi.yaml` (0.3.0), `proto/agent.proto`, миграция `0003_adr001.sql`, `deploy/compose/*`,
  `scripts/check_consistency.mjs`.
- Удалены: `deploy/compose/timescale/`, `deploy/compose/spire/`; Keycloak — в профиль `oidc-dev`.
- Открытые вопросы: контракт клиента (§1); rootless Podman + GPU (§2); замер `engine_overhead_bytes`
  (§6); схема физического соединения 2 Spark и использование 200GbE для копирования весов между узлами.
