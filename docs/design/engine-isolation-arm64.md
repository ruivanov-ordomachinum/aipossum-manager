# Изоляция окружений движков (ARM64, GB10): OCI-образ на engine:version

> **Исторический документ.** Проектная документация v0.3 (ноябрь 2026), по которой строилась система; с тех пор многое изменилось. Текущее устройство — [docs/architecture.md](../architecture.md).
> *Historical design document (v0.3, Nov 2026), Russian only. For the current system see [docs/architecture.md](../architecture.md).*

> v0.3, ADR-001 §2. Заменяет стратегию v0.2 «conda/mamba по умолчанию».
> Основание: на GB10 (aarch64, sm_121, CUDA 13) vLLM надёжно работает в контейнерах с
> согласованными torch/FlashInfer; прототип `dgx-kit-main` пришёл к тому же (патченные gb10-сборки),
> smoke на железе — `docs/spark/baseline-2026-11-07.md`.

## 1. Сравнение способов изоляции

| Фактор | OCI-образ (NVIDIA Container Toolkit) | conda/mamba env | uv venv |
|---|---|---|---|
| Изоляция CUDA/libc/libtorch | **полная** | частичная (libc и драйвер — хост) | нет |
| Воспроизводимость | digest образа | lock-файлы, сборка wheel на месте | lock-файлы |
| Сборки vLLM/FlashInfer под sm_121 | готовые образы + собственные gb10-сборки | хрупко (сборка из исходников) | хрупко |
| Старт | 5–30 с + JIT-ядра при холодном кэше | 2–5 с | < 1 с |
| Footprint | большой (слои образа, 10–20 ГБ) | средний | малый |
| Права | агенту нужен доступ к Docker (§6) | без root | без root |

## 2. Стратегия

- **По умолчанию — OCI-образ на пару `(engine, version)`**, запуск с `--gpus all --ipc=host`, без
  `--privileged`. Один образ = одна версия движка; разные версии работают одновременно (RT-15).
- **Источники образа:** `pull` (`vllm/vllm-openai:vX`, NGC `nvcr.io/nvidia/vllm:*`) или `build`
  (Dockerfile + патчи в репозитории, например gb10-сборки с FlashInfer 0.7.0). Сборка — часть
  install-plan, результат фиксируется digest'ом.
- **llama.cpp** — CUDA-образ (`server-cuda13`, sm_121). CPU/NEON — только фолбэк.
- **uv venv** — dev-режим для отладки движка на узле, не для prod.

## 3. Ключ и размещение

- Ключ env = `{engine}:{version}` (`vllm:0.30.0`, `vllm:0.29-gb10`, `vllm:nightly-5555a2d8`).
  Версия — тег каталога, не обязательно semver.
- Поля env: `image` (ref), `image_digest` (sha256), `source` (`pull`|`build`), `build_ref`
  (путь к Dockerfile в репозитории + sha коммита), `compat` (`cuda_min`, `gpu_capability`,
  `driver_min`).
- Кэши на узле (монтируются в контейнер): `/var/lib/dgx/cache/{engine}/{version}/flashinfer`,
  `/var/lib/dgx/cache/{engine}/{version}/jit`; переменная `MAX_JOBS=2` ограничивает JIT-сборку по CPU/RAM.
- Веса: `/var/lib/dgx/models/...` или локальный каталог (`source_kind=local`), монтируются read-only.
- Первый эталон каталога: `vllm:0.30.0` → `vllm/vllm-openai:v0.30.0` (vllm 0.30.0, torch 2.13.0+cu130,
  CUDA 13.0, capability 12.1, проверено 2026-11-07).

## 4. ARM64 / GB10 специфика

- Все образы — `linux/arm64`; при сборке — базовый образ с CUDA 13 и архитектурой `12.1`.
- Verify при установке (внутри образа): `python -c "import vllm, torch; assert torch.cuda.is_available();
  print(vllm.__version__, torch.version.cuda, torch.cuda.get_device_capability())"`; capability и CUDA
  сверяются с `compat` и драйвером узла.
- Первый запрос после старта компилирует Triton/FlashInfer-ядра; кэш JIT сокращает повторные старты.

## 5. Жизненный цикл env (Env Manager)

1. **Запрос** (start модели) → resolve `engine:version` → проверка `compat` против GPU/драйвера узла.
2. **Если образ есть на узле** (digest совпадает) → использовать; иначе — install (pull или build).
3. **Verify** (§4) → `environment_node.status=installed`.
4. **ready** → модели ссылаются на env по ключу; refcount = число моделей, ссылающихся на env на узле.
5. **Удаление** образа при refcount = 0 (ручное или по политике очистки диска); refcount > 0 → 409.

## 6. Безопасность

- Агент — пользователь `dgx-agent` в группе `docker` (эквивалент root; риск принят для 1.0, ADR-001 §2).
- Агент управляет только контейнерами с меткой `dgx.managed=true`; не запускает `--privileged`, не
  монтирует произвольные пути (веса read-only, кэши, ничего из `/etc`), не открывает docker.sock в контейнер.
- Сеть: `host`; serving-порт слушает `127.0.0.1`, на втором узле — адрес прямого линка (`DGX_AGENT_BIND`). Правил nftables
  установщик не ставит: если `DGX_AGENT_BIND` — адрес в общей сети, доступ к порту ограничьте файрволом сами.
- Rootless Podman с GPU — проверить на DGX OS (кандидат на 1.1).

## 7. Ресурсы на unified memory

- Бюджет модели в байтах: `weights + kv_cache_bytes + engine_overhead_bytes` (ADR-001 §6); vLLM
  запускается с `--kv-cache-memory-bytes`, а не с процентом памяти.
- `env_overhead_pct` — память процессов контейнера сверх бюджета модели, % от `mem_total` узла;
  целевой лимит 5%.
- При достижении порога памяти — shed менее важной модели, а не расширение лимитов.
