# Контракты манифестов (v0.3, ADR-000 B16 + ADR-001 §2, §10)

> **Исторический документ.** Проектная документация v0.3 (ноябрь 2026), по которой строилась система; с тех пор многое изменилось. Текущее устройство — [docs/architecture.md](../architecture.md).
> *Historical design document (v0.3, Nov 2026), Russian only. For the current system see [docs/architecture.md](../architecture.md).*

Канон форматов. Схемы — `openapi.yaml` (`Weights`, `EngineVersion`, `EnvInstallRequest`), хранение —
SQLite (`model_weights`, `environment`, `environment_node`, `operation`).

## 1. weights (дискриминированный union по `source_kind`)

| source_kind | обязательные поля | опциональные | семантика |
|---|---|---|---|
| `local` | `local_path` | `sha256` | абсолютный путь к файлу (GGUF) или каталогу (safetensors) на узле; монтируется read-only; CP не копирует. Так подключаются веса прототипа (`~/models/...`) |
| `hf` | `hf.repo`; `hf.file` при `mode=file` | `hf.revision`, `hf.token_name`, `hf.mode` | загрузка агентом; `snapshot` — все файлы ревизии (по умолчанию для vLLM), `file` — один файл (по умолчанию для llama.cpp); кэш `/var/lib/dgx/models/{repo}@{revision}/` |
| `url` | `url.url` | `url.sha256`, `url.expected_size_bytes` | HTTPS GET агентом; при заданном sha256 — обязательная проверка перед start |

Общие поля: `size_bytes` (оценка fit; после загрузки — фактический), `sha256`.
Соответствие колонкам БД: `path`↔`local_path`, `repo_id`↔`hf.repo`, `filename`↔`hf.file`,
`revision`↔`hf.revision`, `hf_token_ref`↔`hf.token_name` (через `hf_token.name`), `hf_mode`↔`hf.mode`.
Валидация (draft→validated): веса доступны хотя бы на одном узле, `size_bytes > 0`, fit по бюджету.

## 2. environment manifest (OCI-образ, ключ `engine:version`)

```jsonc
{
  "key": "vllm:0.30.0",                       // canonical key = engine + ":" + version
  "engine": "vllm" | "llama.cpp",
  "version": "0.30.0",                        // тег каталога: 0.30.0, 0.29-gb10, nightly-5555a2d8
  "channel": "stable" | "beta" | "nightly" | "dev",
  "image": "vllm/vllm-openai:v0.30.0",        // ref для pull или тег результата build
  "image_digest": "sha256:<hex>",             // фиксирует сборку; несовпадение → refused
  "source": "pull" | "build",
  "build_ref": "images/vllm/Dockerfile@<git-sha>",   // только source=build (gb10-сборки с патчами)
  "compat": { "cuda_min": "13.0", "gpu_capability": "12.1", "driver_min": "580" },
  "mounts": ["cache/flashinfer", "cache/jit"],       // каталоги /var/lib/dgx/cache/{engine}/{version}/
  "env": { "MAX_JOBS": "2" }
}
```

- `status` env (ADR-000 §2): `created → installing → ready | error`; per-node `environment_node.status`:
  `installing → installed | failed`, удаление — `removing`.
- refcount = число моделей, ссылающихся на env на узле; удаление при refcount > 0 → 409.

## 3. install-plan (`POST /engines/{engine}/{version}/install`, 202 → Operation)

```jsonc
{ "node_ids": ["node-a"], "channel": "stable", "image": "vllm/vllm-openai:v0.30.0",
  "source": "pull", "expected_digest": "sha256:<hex>", "force": false }
```

Ответ 202 = `Operation{kind:"env_install", status:"queued"}`. Шаги на каждом узле: preflight (свободный
диск ≥ размер образа + 10 ГБ) → `docker pull` или `docker build` из `build_ref` → сверка digest →
verify внутри образа (`import vllm, torch; torch.cuda.is_available()`, capability, CUDA против драйвера) →
`environment_node.status=installed`. Время — NF-10.
Частичный сбой: статус по узлам в `environment_node`; успешные узлы не откатываются; итог по узлам —
в `operation.result`.

## 4. Мультинод

Вне релиза 1.0 (ADR-001 §5). Словарь `multi_config` из v0.2 удалён; вернётся отдельным ADR.
