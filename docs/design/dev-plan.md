# DGX Spark Manager — оценка полноты спецификации и план разработки

> **Исторический документ.** Проектная документация v0.3 (ноябрь 2026), по которой строилась система; с тех пор многое изменилось. Текущее устройство — [docs/architecture.md](../architecture.md).
> *Historical design document (v0.3, Nov 2026), Russian only. For the current system see [docs/architecture.md](../architecture.md).*

> **v0.3 (2026-11-07, ADR-001).** Разделы 1–2 — историческая оценка спецификации v0.1 (блокеры B1–B17
> закрыты ADR-000). Разделы 3–5 переписаны под цель релиза 1.0: **заменить прототип `dgx-kit-main`
> для клиентов шлюза**, как только система запускает модели в vLLM. vLLM — первый движок, Gateway и cutover —
> сразу после него, llama.cpp и второй узел — после cutover, мультинод NCCL — релиз 1.1.

Дата: 2026-11-07. Основа: `dgx-spark-manager-spec.md` (v0.1, 321 стр.) + приложения:
`openapi.yaml` (463), `db-schema.sql` (102, 10 таблиц), `protocol-mtls-grpc.md` (60),
`engine-isolation-arm64.md` (47), `integrations.md` (25), `observability-metrics.md` (116),
4 мокапа (`mockup-cluster|engines|model-config|model-detail.html`).

Реализация не начата: в `dgx-ui` нет кода, `.git`, CI. `unsloth-tmp/` пуст — удалить.
Соседний `/mnt/d/Work/DGX-KIT/dgx-kit-main/` — Python-прототип (пакет `dgxkit`, `web/` Vite+React+TS,
27 pytest, API `/api/services/*`): не реализация этой спецификации, но годен как источник
коллекторов телеметрии, HF-загрузчика, auth-обвязки и UI-компонентов (решение о переиспользовании — ADR-000 §6: только как reference, без прямого импорта).

---

## 1. Вердикт

**Для ядра (Node Agent, registry, lifecycle, метрики) — достаточно. Для старта кодирования целиком — нет.**
Ядро согласовано: компоненты, модель данных, протокол, изоляция env, маппинг метрик, макеты.
Но три проверки артефактов (продукт/инженерия/код-аудит) дали **17 блокирующих расхождений**: ни один
ID требований (`RT-1…27`, `NF-1…9`) не трассирован в тесты/приёмку (разделов «Тестирование/Приёмка» в
спецификации нет вообще), UI-слой на 4 мокапах требует ~20 эндпоинтов/сущностей, которых нет в
§8/openapi/БД, а контракты агент↔CP и WS/SSE не исполнимы как написаны.

**Начинать можно с Этапа 0 (контракты, 2–4 дня) и Этапа 1 (скелет) сразу после заморозки
блокеров — оценка спецификации этого не запрещает, это часть плана.**

Сильные стороны:
- Контракт API детальнее §8 (схемы NodeTelemetry/EngineVersion/Environment/RuntimeMetrics/MetricsSummary, формат ошибок).
- Протокол mTLS/SPIFFE/gRPC с идемпотентностью команд, ACK, drain, lease-семантикой, offline по heartbeat 300 с.
- Изоляция env с ARM64-спецификой (conda-mamba по умолчанию, verify `torch.cuda.is_available()`, refcount, cgroup/seccomp).
- Полный маппинг vLLM V1 Prometheus + llama.cpp `--metrics` → нормализованные метрики; TTFT llama.cpp — Collector.
- Интеграции: OIDC Code+PKCE/JWKS/роли (integrations.md), HF-download (HEAD→blob→partial→sha256→cache).
- Макеты задают composition 4 ключевых экранов и состав виджетов.

## 2. Пробелы

### 2.1. Blocker — решения до кода (Этап 0)

| # | Пробел | Где |
|---|---|---|
| B1 | Статус `validated` (RT-20) отсутствует в enum openapi и CHECK БД; статус «требуют переразмещения» (RT-5) отсутствует, протокол помечает `queued`. Нужен единый enum жизненного цикла. | spec:126,102 / openapi L158 / db-schema L28 / protocol §6 |
| B2 | Модель веса/тела канонически расходится в 3 местах: §7 `weights{source,path_or_url,extra}` vs дискриминированный `ModelModel` openapi (`source_local`/`source_hf`, `gateway_published`) vs payload мокапа; §8.2 объявляет «body = §7». Источник `url` (RT-13, контрол мокапа) отсутствует в openapi/БД. | §4.3, §7 / openapi L105-170 / db-schema L38 / mockup-model-config |
| B3 | Онбординг узлов (RT-2): нет `POST/DELETE /nodes`, pairing/enrollment flow, выдачи SVID (кто CA — SPIRE-server? own-CA? bootstrap trust bundle). Протокол описывает steady-state (allowlist, pinned CA). | §4.1 / protocol §1-2 / openapi (только GET /nodes) |
| B4 | Gateway: `/gateway/routes|aliases` (RT-26) нет в openapi; `POST /gateway/models` нет; семантика `/gateway/keys` конфликтует (integrations.md = HF-токен, §8.4 = ключи Gateway, ключи/scope самого Gateway без эндпоинта/таблицы); `litellm_params_json`, Provisioning Postgres, имя-vs-uuid модели в publish (`gateway_model.model TEXT PK` vs uuid) не решены. | §4.6, §8.4 / integrations.md / openapi L451-463 / db-schema L97 |
| B5 | Противоречие roadmap: RT-4/§2.4 «multi-node NCCL обязателен с первого релиза» vs §12 MVP-5 ставит его последним. Решение: трек NCCL планировать параллельно MVP-3/4. | §2.4, §4.1, §12 |
| B6 | Хранилище метрик: observability §2 «TSDB, не registry БД» vs SQLite `node_telemetry` в `db-schema.sql`; TSDB не выбран; PK `(ts,node_id,gpu_index,mount)` с NULL-колонками допускает дубли; нет разделения registry/TSDB и retention/rollup. | observability §2 / db-schema L80-94 |
| B7 | Auth: integrations.md задаёт OIDC PKCE/роли как принятое решение, §13 оставляет открытым; в openapi нет `/auth/*`, per-operation `security`, scopes; нет таблиц users/roles; роль→контрол матрица UI отсутствует; мокапы без auth-элементов. | integrations.md / §13 / openapi L14-23 |
| B8 | Стек Control Plane не зафиксирован: §6 рекомендует FastAPI (Python), рамка задания — Go; LiteLLM — Python. Решение ADR до scaffold (при Go — конверсия openapi 3.1→3.0 для oapi-codegen). | §6 L155-156 |
| B9 | Стримы без payload: WS/SSE сообщения не определены; `RuntimeMetrics` определена, но ни один путь на неё не ссылается; live-трансляция (RT-7) без контракта. | openapi L204-250, L300, L390 |
| B10 | gRPC-протокол не исполним: из 15 message-типов определены 6 (`CommandReply` vs `CommandAck` конфликт); `.proto`-файла нет; «compact JSON over gRPC» несовместим с protobuf-семантикой — выбрать encoding. | protocol §3-4 |
| B11 | Телеметрия protocol↔REST: `TelemetryEvent{gpu[],mem,watts,disk[]}` vs `NodeTelemetry{gpu.per_device[],memory,power,nvme[]}` — имена/структуры не совпадают, отображения нет. Нужен один канон + маппинг. | protocol §4 / openapi L43-102 |
| B12 | Схема БД v2: не персистятся placement (`mode/node_ids/strategy`), карта model→node, алерты/пороги, LiteLLM keys/routes, env refcount, engine↔node compatibility, причины переходов (RT-20); миграций нет (`schema_version`, up/down). | db-schema / §7 / protocol §6 / engine-isolation §5 |
| B13 | API-контракт неполон: у 10 операций (`start/stop/restart/reload`, `engines install/uninstall`, `/environments`, gateway-группа) нет `responses:`; нет 401/403/409/422/5xx ни на одном пути; `Error.code` без enum; нет Operation/Job-ресурса для 202 (RT-21 batch тоже); PATCH без semantics (full vs merge), нет ETag/идемпотентности; нет `/healthz|/readyz` (NF-8). | openapi L371-463 / §8 |
| B14 | Матрица портов не задана: агент 443 (единственный на узле), CP API, Gateway («отдельный порт/маршрут»), `/metrics` («отдельный порт»), serving-порт (auto/null-семантика). | protocol §1 / spec:135,195 / observability §3.3 |
| B15 | UI-агрегаты вне контракта: сущность «кластер/координатор» (мокап показывает) отсутствует в §7/openapi/БД/протоколе; cluster-KPI (avg TTFT p95, cache, serving count) и история кластера/узла (`from/to/step` есть только для модели) — эндпоинтов нет; per-request журнал (панель «Последние запросы» + cost/fallbacks LiteLLM) — ни таблицы, ни пути, ни retention; fit/checklist/dry-run размещения (правая колонка редактора, «node-01 ✓ 0.88») — нет API, RT-22 без критериев; `/alerts` + конфигурация порогов (RT-8/9; в мокапах захардкожены 85 °C / TTFT>300ms) — нет API/таблиц. | mockup-cluster / mockup-model-detail / mockup-model-config / observability §4 |
| B16 | Форматы манифестов нигде: манифест весов (cache layout/sha256/partials), манифест env (engine/version/ARM wheel/CUDA compat — нужен engine-isolation §4), body `POST /engines/.../install` (на какие узлы ставится; env в БД привязан к одному `node_id`, Environment в openapi без node_id, мокап показывает env на 2 узлах). | engine-isolation §4 / openapi L179-187 / db-schema L58 |
| B17 | Приёмка: разделов «Тестирование/Приёмка» нет; трассировка RT-1…27/NF-1…9 → тесты = 0/37; критерии NF-2 (ARM-совместимость), NF-3 (RTO/RPO), NF-7 (целевое число моделей), тепловых порогов (числа), «fit»-формулы headroom (NF-5 vs слайдер 95% vs const 100) не определены. | §5, §12, §13 |

### 2.2. Major — решить по ходу этапа

1. Единицы/схема runtime-метрик разъезжаются: observability TSDB `latency.ttft_ms`/`errors.by_reason` vs openapi `ttft_p50/p95_ms`; `prompt_tokens` vs `prompt_tokens_total`; `ModelModel.metrics` (latency_p50/p99, tokens_per_sec) не содержит TTFT/TPOT/Cache из таблицы мокапа (нужен агрегат, см. B15).
2. `GET /models/{id}/metrics?from/to/step` отвечает одним `MetricsSummary` без бакетов; мокап объявляет тот путь «Prometheus OpenMetrics».
3. `/engines/{engine}/versions` (§8.3) и `/engines/{engine}/{version}/compat` (engine-isolation §4) отсутствуют в openapi (слито в `GET /engines`) — зафиксировать один вариант.
4. Канон env-id: `env:vllm_0.6.4_post1` (мокап) vs `{engine}:{version}` (engine-isolation) vs uuid (БД).
5. `EngineVersion`: нет `channel/stability` (nightly/stable/dev из мокапа), только `compatible: bool`; semver не покрывает nightly.
6. `params.extra` (§7) отсутствует в openapi; в форме нет полей task-type (chat/completions/embeddings), quantization, n-gpu-layers, batch, partial-download, auto-port, chat-template-пресетов (все — контролы мокапа).
7. `degraded`-триггеры узла не определены (warn-точка в мокапе есть).
8. Единицы `load_pct`/overhead env: 5% (engine-isolation) vs 6.4%/10% (мокап) без определения базы (% RAM/CPU, включается ли в headroom).
9. HF auto-fetch (sha256/размер «из Hub», список filenames/revision) — нет endpoint разведки.
10. «Сохранить и запустить» атомарно (мокап) vs `POST /models` + отдельный start без job-id (openapi); uninstall движка без refcount-guard контракта.
11. Узловой KV-cache агрегат (вкладка «Память» на уровне узла) не определён; знаменатель KV-панели (64 ГБ из 128) не выводится из `gpu_memory_percent`.
12. Air-gap/offline (§13, NF-6): кэш ARM-колёс/образов, mirror — не развёрнуто в требование Env Manager; Chart.js из CDN в мокапах против air-gap.
13. Шифрование `api_secret.secret_b64` («KMS/node-key»): источник/ротация ключа не определены; `DELETE /gateway/keys/{id}` (ротация/отзыв HF-токена) нет.
14. Пагинация/фильтры списков `/nodes`, `/models`; `node.last_seen` epoch s vs `ts` epoch ms (единицы времени).

### 2.3. Minor

- §8.1 опечатка `/node/{id}/telemetry/stream` (вне `/api/v1`) vs канон openapi.
- Орфография/обрывы: «лей, чья размерность…» (L101), «Бло 240 W», «изолитированное», «aliaces», «периинференс», дубль строки 303/304.
- Мокапы: нет пустых/loading/error-состояний, i18n ru-only, статус узла только `online`; «7 моделей» на версию env без refcount-поля в UI.
- `unsloth-tmp/` пустой — удалить; нет LICENSE/README; git не инициализирован.
- Формат «единого образа» NF-9 не определён (deb? ostree? контейнер?).

## 3. План разработки: этапы и проверки (гейты), v0.3

```mermaid
flowchart LR
  E0[Этап 0 ✓\nКонтракты v0.3\n+ smoke vLLM] --> E1[Этап 1\nСкелет + вход]
  E1 --> E2[Этап 2\nMVP-1 vLLM\nна одном узле]
  E2 --> E3[Этап 3\nGateway + cutover\nзамена прототипа]
  E3 --> E4[Этап 4\nНаблюдаемость]
  E3 --> E5[Этап 5\nllama.cpp\n+ второй узел]
  E4 --> E6[Этап 6\nHardening, 1.0]
  E5 --> E6
  E6 -.-> R11[1.1: мультинод NCCL]
```

### Этап 0 — Контракты (закрыт)
ADR-000 + ADR-001, openapi 0.3.0, proto v0.3, миграции 0001–0003, TESTING 39/39, `scripts/gate0.sh`.
Smoke на железе: `vllm/vllm-openai:v0.30.0` на Spark — PASS (`docs/spark/baseline-2026-11-07.md`).

### Этап 1 — Скелет и локальный вход (1–2 недели)
CP (FastAPI) по openapi: реестр SQLite, локальные пользователи (`create-admin`, login/logout/me, роли),
API-ключи, `/healthz` `/readyz`. CA в CP + `POST /nodes` / `POST /pair`. Go-агент: pairing, mTLS-поток
`Connect` к :18443, Hello/Heartbeat/телеметрия NVML. UI: вход, список узлов с live-телеметрией.
Compose: nginx (dev-TLS), Prometheus, Alertmanager, LiteLLM + Postgres (пока не управляется CP).
**Гейт 1:**
- Schemathesis против CP: реализованные пути отвечают по схемам 0.3.0, ошибки `{error:{code,message,details}}`.
- Вход по логину/паролю работает; viewer не видит кнопок управления; 5 неверных паролей → 429.
- Агент на Spark проходит pairing, узел `online` в UI; остановка агента → `degraded` через 15 с, `offline` через 30 с.
- CI зелёный: go vet, ruff, tsc, unit, gate0 (openapi, proto, миграции), сборка linux/arm64.

### Этап 2 — MVP-1: vLLM на одном узле (2–3 недели)
Env Manager: каталог образов, install (pull) с verify и digest, refcount. Модели: CRUD, lifecycle с
причинами переходов, Operation API, бюджет памяти и `/fit` (ADR-001 §6), веса `local` (каталоги
прототипа) и `hf` snapshot с HF-токеном. Агент: запуск vLLM-контейнера (`--kv-cache-memory-bytes`,
кэши JIT, метка `dgx.managed`), health, auto-restart, stop с возвратом памяти. UI: редактор модели,
start/stop, статус и причины, тестовый чат.
Контракт клиента шлюза требует в модели ещё `mounts[]` (ro/rw
bind-mount патчей vLLM и кэшей) и `env{}` — добавить в OpenAPI/proto/миграцию 0004 в начале этапа.
**Гейт 2 (на Spark, рядом с работающим прототипом):**
- UI: создать модель из `~/models` прототипа → `validated` → `serving` на `vllm:0.30.0` → чат отвечает →
  stop → память вернулась (замер `mem_available` до/после, расхождение ≤ 1 GiB).
- `/fit` учитывает память прототипа (`mem_used_unmanaged`): модель, не помещающаяся в `capacity`, получает 422 с причиной.
- Две версии движка одновременно (`vllm:0.30.0` и `vllm:0.29-gb10`) — RT-15.
- `ornith-1.5` с флагами и патчами прототипа поднимается новым агентом на тестовом порту и отвечает с tool calling.
- Перезапуск CP не трогает работающие контейнеры; после рестарта статусы совпадают с фактом.

### Этап 3 — MVP-2: Gateway и замена прототипа (1–2 недели)
CP управляет LiteLLM: публикация моделей, алиасы, ключи, routes; LiteLLM на :4000 (ADR-001 §9).
Сборка gb10-образов из Dockerfile с патчами (`source=build`). Импорт с прототипа: модели и их
параметры, имена в LiteLLM, ключи клиентов. Runbook cutover и отката. Контракт-тест клиента.
**Гейт «Cutover» (RT-28, критерии ADR-001 §1):**
- Контракт-тест клиента проходит против нового :4000 (`/v1/models`, chat stream/без, embeddings) с
  именами и ключами прототипа.
- Все модели, которые используют клиенты, работают в новой системе; прототип остановлен; порты 3000/4000/8100–8199 свободны до переключения.
- Откат по runbook занимает ≤ 10 минут и не теряет данные нового CP (проверено прогоном).
- Сутки работы клиента на новой системе без ручных вмешательств.

### Этап 4 — MVP-3: наблюдаемость (2 недели)
Runtime-метрики vLLM → recording rules `dgx_model_*`; история узлов и кластера через PromQL; алерты
(`alert_rule` → правила Prometheus → `alert_event`, CP читает `/api/v1/alerts`; Alertmanager для внешних
каналов — позже); журнал запросов из LiteLLM (callback → `model_request`, 7 дней).
Вход через Keycloak перенесён на Этап 6 (решение владельца 2026-11-08): в 1.0-кандидате работает локальный вход.
**Гейт 4:** TTFT p50/p95, cache-hit, queue, KV-usage совпадают с сырыми метриками vLLM; нагрев/порог →
событие алерта в UI ≤ 1 мин сверх `for` правила (`scripts/spark/gate4_observability.py`).

### Этап 5 — MVP-4: llama.cpp и второй узел (2–3 недели)
llama.cpp (CUDA-образ, GGUF `hf` file / `local`), второй Spark (pairing, per-node placement),
`needs_relocation` и перенос по `relocation_policy`, термо-политика (warning → снижение concurrency,
critical → shed/перенос).
**Гейт 5 (2 узла):** GGUF-модель отвечает; остановка агента узла 2 → его модели `needs_relocation` →
запуск на узле 1 при fit (замер времени); термо-сценарий без thermal throttle.

### Этап 6 — Hardening и релиз 1.0 (2 недели)
Вход через внешний Keycloak с маппингом ролей (локальный вход работает и при недоступном Keycloak),
mTLS-ротация и отзыв узла, шифрование секретов, бэкап/восстановление реестра (RTO 300 с / RPO 24 ч; сделано
2026-11-08, восстановление на Spark — 4 с), уведомления об алертах в Telegram (решение владельца 2026-11-08:
канал — Telegram, отложено на этот этап), air-gap (локальный registry образов), установщик для DGX OS, проверка rootless Podman.
**Гейт 6 (RC):** chaos-набор (рестарт CP/агента/контейнера), security-review (RBAC-матрица в тестах,
секреты не в логах), трассировка 39/39 зелёная, установка на чистый DGX OS ≤ NF-10.

### Релиз 1.1 — мультинод NCCL (отдельный ADR)

### Сквозные проверки (на каждом гейте)
1. Contract-тесты openapi (schemathesis) зелёные в CI, включая роли.
2. e2e-сценарий предыдущего этапа не деградирует.
3. Замеры NF-1/NF-5/NF-10 фиксируются числом в отчёте гейта.
4. Реальный Spark обязателен для гейтов 2/3/5/6.
5. `scripts/gate0.sh` (консистентность контрактов) — на каждом коммите.

## 4. Оценки (владелец + Claude, календарные недели)

| Этап | Длительность |
|---|---|
| 1. Скелет + вход | 1–2 нед |
| 2. MVP-1 vLLM | 2–3 нед |
| 3. Gateway + cutover | 1–2 нед |
| **До замены прототипа** | **≈ 4–7 недель** |
| 4. Наблюдаемость + Keycloak | 2 нед |
| 5. llama.cpp + второй узел | 2–3 нед (∥ 4) |
| 6. Hardening | 2 нед |
| **Релиз 1.0** | **≈ 9–13 недель** |

## 5. Риски плана

| Риск | Митигация |
|---|---|
| Неизвестен точный контракт клиента (модели, алиасы, ключи, эндпоинты) | Снять с прототипа до Этапа 3 (конфиг LiteLLM, `/api/running`); контракт-тест — часть гейта Cutover |
| Сборки vLLM под sm_121 ломаются при обновлении | Образы по digest, собственные gb10-сборки, smoke-скрипт на железе перед публикацией образа |
| Нехватка памяти при работе рядом с прототипом | `mem_used_unmanaged` в fit, `kv_cache_bytes` вместо процентов, тестовые модели малого размера |
| Агент с доступом к Docker = root | Метка `dgx.managed`, без `--privileged`, фиксированные маунты; rootless Podman — Этап 6 |
| LiteLLM API меняется между версиями | Pin версии в `.env`, contract-тесты обвязки Gateway в CI |
| Второй Spark недоступен к Этапу 5 | Этап 5 делится: llama.cpp на одном узле, второй узел — по готовности железа |
