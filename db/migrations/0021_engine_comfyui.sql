-- Движок comfyui (2026-12-28): ComfyUI как «модель» — окружение comfyui:<версия> (образ docker/comfyui-gb10).
-- CHECK engine в SQLite не меняется ALTER — таблица пересобирается (порядок из документации SQLite «ALTER TABLE»,
-- 12 шагов): foreign_keys выключаются вне транзакции; ссылки environment_node/model → environment остаются по имени.
PRAGMA foreign_keys = OFF;
BEGIN;
CREATE TABLE environment_new (
  id        TEXT PRIMARY KEY,
  key       TEXT NOT NULL UNIQUE,                         -- 'vllm:0.6.4.post1' (ADR §2)
  engine    TEXT NOT NULL CHECK (engine IN ('llama.cpp','vllm','comfyui')),
  version   TEXT NOT NULL,
  channel   TEXT NOT NULL DEFAULT 'stable'
            CHECK (channel IN ('stable','beta','nightly','dev')),
  status    TEXT NOT NULL DEFAULT 'created'
            CHECK (status IN ('created','installing','ready','error')),
  compat    TEXT,                                         -- JSON {cuda_compat:[...],torch_min,notes}
  image     TEXT,
  image_digest TEXT,
  source    TEXT NOT NULL DEFAULT 'pull' CHECK (source IN ('pull','build')),
  build_ref TEXT,
  UNIQUE (engine, version)
);
INSERT INTO environment_new (id, key, engine, version, channel, status, compat, image, image_digest, source, build_ref)
  SELECT id, key, engine, version, channel, status, compat, image, image_digest, source, build_ref FROM environment;
DROP TABLE environment;
ALTER TABLE environment_new RENAME TO environment;
COMMIT;
PRAGMA foreign_keys = ON;
