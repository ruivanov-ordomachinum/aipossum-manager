-- ADR-001 (v0.3): env = OCI-образ, бюджет памяти в байтах, локальные пользователи,
-- фиксированный CP, heartbeat 15/30 с, алиасы Gateway для клиентов прототипа.
-- Применяется один раз (db/migrate.py ведёт schema_migration), PRAGMA user_version=3.
-- Метрики/история — Prometheus (ADR-001 §3); time-series в реестр не кладём.

BEGIN;

-- Локальная аутентификация (ADR-001 §4). OIDC-пользователи кэшируются с source='oidc'.
CREATE TABLE IF NOT EXISTS app_user (
  id            TEXT PRIMARY KEY,
  username      TEXT NOT NULL UNIQUE,
  display_name  TEXT,
  password_hash TEXT,                                     -- argon2id; NULL для source='oidc'
  role          TEXT NOT NULL DEFAULT 'viewer'
                CHECK (role IN ('viewer','operator','admin')),
  source        TEXT NOT NULL DEFAULT 'local'
                CHECK (source IN ('local','oidc')),
  oidc_subject  TEXT UNIQUE,
  disabled      INTEGER NOT NULL DEFAULT 0,
  created_at_ms INTEGER NOT NULL,
  last_login_ms INTEGER,
  CHECK (source = 'oidc' OR password_hash IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS user_session (
  id            TEXT PRIMARY KEY,                         -- случайный 256-бит токен (hash)
  user_id       TEXT NOT NULL REFERENCES app_user(id),
  created_at_ms INTEGER NOT NULL,
  expires_at_ms INTEGER NOT NULL,
  revoked_at_ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_user_session_user ON user_session(user_id);

-- Узел: возможности, измеренная память (ADR-001 §6), признак узла CP (§5).
ALTER TABLE node ADD COLUMN gpu_capability TEXT;
ALTER TABLE node ADD COLUMN driver_version TEXT;
ALTER TABLE node ADD COLUMN mem_total_bytes INTEGER;

-- Окружение = OCI-образ (ADR-001 §2).
ALTER TABLE environment ADD COLUMN image TEXT;
ALTER TABLE environment ADD COLUMN image_digest TEXT;
ALTER TABLE environment ADD COLUMN source TEXT NOT NULL DEFAULT 'pull'
  CHECK (source IN ('pull','build'));
ALTER TABLE environment ADD COLUMN build_ref TEXT;

-- Модель: бюджет памяти в байтах (gpu_memory_percent больше не используется планировщиком).
ALTER TABLE model ADD COLUMN format TEXT CHECK (format IN ('safetensors','gguf'));
ALTER TABLE model ADD COLUMN kv_cache_bytes INTEGER CHECK (kv_cache_bytes >= 0);
ALTER TABLE model ADD COLUMN kv_cache_dtype TEXT;
ALTER TABLE model ADD COLUMN chat_template TEXT;
ALTER TABLE model ADD COLUMN speculative TEXT;            -- JSON
ALTER TABLE model ADD COLUMN extra_args TEXT;             -- JSON array
ALTER TABLE model ADD COLUMN relocation_policy TEXT NOT NULL DEFAULT 'migrate'
  CHECK (relocation_policy IN ('migrate','stop'));
ALTER TABLE model ADD COLUMN aliases TEXT;                -- JSON array (RT-28)

-- Веса: режим загрузки HF (ADR-001 §10). Колонки БД ↔ API: path↔local_path, repo_id↔hf.repo,
-- filename↔hf.file, revision↔hf.revision, hf_token_ref↔hf.token_name (через hf_token.name).
ALTER TABLE model_weights ADD COLUMN hf_mode TEXT CHECK (hf_mode IN ('file','snapshot'));

ALTER TABLE gateway_model ADD COLUMN aliases TEXT;        -- JSON array

-- Порог offline: 30 с вместо 300 с (ADR-001 §7).
UPDATE alert_rule SET threshold = 30 WHERE id = 'ar-offline-critical';

-- Каталог движков: первый проверенный на железе образ (docs/spark/baseline-2026-11-07.md).
DELETE FROM environment WHERE key = 'vllm:0.0.0'
  AND NOT EXISTS (SELECT 1 FROM model WHERE env_key = 'vllm:0.0.0');
INSERT OR IGNORE INTO environment (id, key, engine, version, channel, status, image, source, compat)
VALUES ('env-vllm-0.30.0', 'vllm:0.30.0', 'vllm', '0.30.0', 'stable', 'created',
        'vllm/vllm-openai:v0.30.0', 'pull',
        '{"cuda_min":"13.0","gpu_capability":"12.1","driver_min":"580","torch":"2.13.0+cu130","verified_ms":1794070850000}');

DELETE FROM settings WHERE key IN ('coordinator_node_id', 'schema_version');
INSERT OR IGNORE INTO settings (key, value) VALUES
  ('schema_version',              '3'),
  ('cp_node_id',                  ''),                     -- назначается установщиком (ADR-001 §5)
  ('headroom_pct',                '10'),                   -- NF-5
  ('engine_overhead_bytes_vllm',  '4294967296'),           -- 4 GiB, уточнить замером (ADR-001 §6)
  ('engine_overhead_bytes_llama.cpp', '1073741824'),
  ('heartbeat_interval_s',        '5'),
  ('heartbeat_degraded_s',        '15'),
  ('heartbeat_offline_s',         '30'),
  ('model_start_timeout_s',       '900'),
  ('prometheus_retention_days',   '30'),
  ('gateway_compat_port',         '4000'),                 -- LiteLLM для клиентов прототипа (ADR-001 §9)
  ('oidc_issuer',                 ''),                     -- пусто = Keycloak выключен
  ('oidc_client_id',              ''),
  ('oidc_role_map',               '{"dgx-admin":"admin","dgx-operator":"operator","dgx-viewer":"viewer"}');
-- node_ram_bytes остаётся фолбэком до первого Hello агента (mem_total_bytes узла).

COMMIT;
