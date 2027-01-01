# Spark smoke: vLLM

Первый шаг тонкого среза: проверить, что vLLM запускает модель на DGX Spark, и зафиксировать
рабочую связку версий (vLLM / torch / CUDA / драйвер). Это входные данные для
`engine catalog` (`0002_defaults.sql`) и Env Manager.

```bash
# на Spark
bash scripts/spark/vllm_smoke.sh container   # vllm/vllm-openai:v0.30.0, как в прототипе (по умолчанию)
bash scripts/spark/vllm_smoke.sh venv        # python3 -m venv + pip vllm (aarch64 wheels)

# с ПК, без копирования репозитория на Spark
scp scripts/spark/vllm_smoke.sh user@192.168.1.10:/tmp/ && ssh user@192.168.1.10 bash /tmp/vllm_smoke.sh container
```

Переменные: `MODEL` (по умолчанию `Qwen/Qwen2.5-0.5B-Instruct`), `PORT` (18000),
`GPU_MEM_UTIL` (0.30), `VLLM_IMAGE`, `VLLM_VERSION`, `HF_TOKEN`, `OUT_DIR` (`~/dgxkit-smoke`).

Шаги: предпроверки (aarch64, nvidia-smi, диск, порт) → старт → `/health` → `POST /v1/chat/completions`
→ stop → замер MemAvailable до/в работе/после. Итог — `report-*.json` и лог в `OUT_DIR`, exit 0 = PASS.

# Тестовый стенд рядом с прототипом (Этапы 2–3)

`stage-deploy.sh` выкладывает main в `~/dgx-stage1` и перезапускает CP (127.0.0.1:8080) и агента.

| Гейт | Команда на Spark (из `~/dgx-stage1`) |
|---|---|
| 2 — ornith-1.5 через CP/агента | `python3 scripts/spark/gate2_ornith.py` |
| 3 — контракт клиента через шлюз CP | `DGX_GATEWAY_PORT=14000 bash ~/stage-deploy.sh ~/stage.tar`, затем `python3 scripts/spark/gate3_gateway.py` |
| Автозапуск после перезагрузки | `bash scripts/spark/install-services.sh` (systemd user: dgx-cp, dgx-agent) |
| Cutover / откат | `bash scripts/spark/cutover.sh check`, затем `cutover`; откат — `rollback` |

Шлюз (LiteLLM, контейнер `dgx-gateway`) берёт образ и `LITELLM_MASTER_KEY` у контейнера прототипа
`dgxkit-gateway` только чтением: ключ попадает в `data/gateway/gateway.env` (0600) и нигде не печатается.
Порты прототипа (3000/4000/8100–8199) без `DGX_CUTOVER=1` заняты быть не могут.

## Модели шлюза без рестартов

`bash scripts/spark/gateway-models-db.sh on` — модели хранятся в БД LiteLLM и заводятся CP через admin API:
публикация, переименование, псевдонимы и запуск/остановка моделей больше не перезапускают dgx-gateway.
Само включение (и `off`) — один рестарт шлюза (~10–30 с без :4000), делать, когда клиенты шлюза простаивают.
`status` — текущий режим и список моделей шлюза (db/config, «(CP)» — заведена CP).

## Поиск в интернете для чата UI

`bash scripts/spark/searxng.sh up` — свой SearXNG в контейнере `dgx-searxng` (только 127.0.0.1:18888, без ключей).
В чате галочка «поиск в интернете»: модель получает инструмент web_search, искать ходит CP; открывать ссылки
модель не может. Нужна модель с вызовом инструментов (`--enable-auto-tool-choice --tool-call-parser …`).
`status` — пробный запрос, `down` — удалить контейнер. Клиенты и шлюз не затрагиваются.

## Новый vLLM одной командой (`vllm-update.py`)

Для новых моделей (свежая архитектура, которой нет в установленном vLLM): найти последний релиз или
nightly, скачать официальный arm64-образ, наложить слой безопасности `docker/vllm-gb10-sec`, проверить GPU
и зарегистрировать окружение в CP (источник build) на выбранных узлах.

```bash
cd ~/dgx-stage1
python3 scripts/spark/vllm-update.py                 # последний релиз → vllm:X.Y.Z-gb10.1
python3 scripts/spark/vllm-update.py --tag nightly   # nightly → vllm:nightly-<дата>-<коммит>-gb10.1
python3 scripts/spark/vllm-update.py --tag v0.31.0 --node spark-1 --node spark-2
python3 scripts/spark/vllm-update.py --tag v0.31.0 --no-pull   # airgap: образ уже загружен docker load
# модель, поддержка которой пока только в PR/коммите vLLM (GigaChat4: PR #69762) — полный SHA или pull/N/head:
python3 scripts/spark/vllm-update.py --git c0c90837262bf3059b3d7b20bf120ffbe197a785   # → vllm:git-c0c9083-gb10.1
```

Флаги: `--no-sec` (официальный образ без слоя), `--rebuild`, `--dry-run`. Существующие модели не трогаются —
новое окружение выбирается в форме модели. Для airgap-узлов образ попадает через `kit.py export`.

## Обновления безопасности образов движков (`sec-refresh.sh`)

Раз в месяц и по итогам `vulncheck.sh`: свежий apt (без CUDA/NCCL/cuDNN) и pip-обновления поверх образов окружений
`dgx-kit/*` под тем же тегом; прежний образ — `<тег>-prev`. Модели подхватывают новый образ при перезапуске.

```bash
bash scripts/spark/sec-refresh.sh list                 # образы, тип слоя (vllm/os), модели на них
bash scripts/spark/sec-refresh.sh build                # все dgx-kit/*; или: build dgx-kit/vllm:0.29-gb10.1
bash scripts/spark/sec-refresh.sh rollback dgx-kit/vllm:0.29-gb10.1
```

Чужие образы (`vllm/vllm-openai:…`) скрипт не переименовывает — печатает команду сборки слоя под своим именем.

# Стенд из исходников (`~/dgx-stage1`) — команды, убранные из docs/install.md

- Перевести установку `stage-deploy.sh` в обычную: `bash install.sh --check --dir ~/dgx-stage1`, затем без `--check`.
  Узел, ключи, пользователи и шлюз остаются прежними, дальше работает обновление кнопкой.
- Второй узел по линку на стенде: `bash scripts/spark/node-link.sh on 10.10.10.1` (вместо `install.sh --link-addr`).
- HTTPS дашборда на стенде: `bash scripts/spark/web-https.sh on|off|status` (status печатает отпечаток корня).
