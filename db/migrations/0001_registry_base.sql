-- DGX Spark Manager — registry (SQLite, WAL). ADR-000 §2/§4 «БД v2».
-- Time-series СЮДА НЕ класть: метрики и история — Prometheus (ADR-001 §3); model_request — кэш 7 дней.
-- Время: epoch ms (INTEGER). PRAGMA user_version ведёт db/migrate.py.

BEGIN;

CREATE TABLE IF NOT EXISTS node (
  id               TEXT PRIMARY KEY,                      -- uuid
  name             TEXT NOT NULL UNIQUE,
  status           TEXT NOT NULL DEFAULT 'offline'
                   CHECK (status IN ('online','degraded','offline')),
  last_seen_ms     INTEGER,
  pairing_code     TEXT UNIQUE,                           -- одноразовый, TTL 900 с (B3)
  pairing_expires_ms INTEGER,
  paired_at_ms     INTEGER,
  device_fingerprint TEXT,
  agent_version    TEXT,
  leaf_expires_ms  INTEGER,
  revoked          INTEGER NOT NULL DEFAULT 0,            -- отзыв allowlist (B3)
  tags             TEXT                                   -- JSON array
);

CREATE TABLE IF NOT EXISTS environment (
  id        TEXT PRIMARY KEY,
  key       TEXT NOT NULL UNIQUE,                         -- 'vllm:0.6.4.post1' (ADR §2)
  engine    TEXT NOT NULL CHECK (engine IN ('llama.cpp','vllm')),
  version   TEXT NOT NULL,
  channel   TEXT NOT NULL DEFAULT 'stable'
            CHECK (channel IN ('stable','beta','nightly','dev')),
  status    TEXT NOT NULL DEFAULT 'created'
            CHECK (status IN ('created','installing','ready','error')),
  compat    TEXT,                                         -- JSON {cuda_compat:[...],torch_min,notes}
  UNIQUE (engine, version)
);

CREATE TABLE IF NOT EXISTS environment_node (
  env_id    TEXT NOT NULL REFERENCES environment(id),
  node_id   TEXT NOT NULL REFERENCES node(id),
  status    TEXT NOT NULL DEFAULT 'installing'
            CHECK (status IN ('installing','installed','removing','failed')),
  refcount  INTEGER NOT NULL DEFAULT 0 CHECK (refcount >= 0),
  installed_at_ms INTEGER,
  verify_output   TEXT,
  PRIMARY KEY (env_id, node_id)
);

CREATE TABLE IF NOT EXISTS model (
  id              TEXT PRIMARY KEY,
  name            TEXT NOT NULL UNIQUE CHECK (name GLOB '[a-z0-9-]*' AND length(name) BETWEEN 1 AND 64),
  status          TEXT NOT NULL DEFAULT 'draft'
                  CHECK (status IN ('draft','validated','queued','needs_relocation','loading',
                                    'serving','idle','stopped','error')),
  task            TEXT NOT NULL DEFAULT 'chat_completions'
                  CHECK (task IN ('chat_completions','completions','embeddings')),
  quantization    TEXT,
  env_key         TEXT REFERENCES environment(key),
  placement_mode  TEXT NOT NULL DEFAULT 'auto' CHECK (placement_mode IN ('auto','manual')),
  placement_strategy TEXT NOT NULL DEFAULT 'balanced'
                  CHECK (placement_strategy IN ('balanced','memory','thermal','power')),
  placement_node_id TEXT REFERENCES node(id),            -- manual placement
  port            INTEGER,                               -- NULL = auto 18000–18999 (B14)
  gpu_memory_percent INTEGER NOT NULL DEFAULT 90,
  max_model_len   INTEGER,
  max_load        INTEGER,
  timeout_idle_s  INTEGER,
  hf_token_ref    TEXT REFERENCES hf_token(id),
  extra           TEXT,                                   -- JSON: env-специфичные флаги
  gateway_published INTEGER NOT NULL DEFAULT 0,
  error_message   TEXT,
  created_at_ms   INTEGER NOT NULL,
  updated_at_ms   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS model_weights (
  model_id     TEXT PRIMARY KEY REFERENCES model(id),
  source_kind  TEXT NOT NULL CHECK (source_kind IN ('local','hf','url')),
  path         TEXT,                                      -- local
  url          TEXT,                                      -- url (B2)
  repo_id      TEXT,                                      -- hf
  filename     TEXT,
  revision     TEXT,
  hf_anonymous INTEGER,
  sha256       TEXT,                                      -- опц.; auto-fetch до validated
  size_bytes   INTEGER,                                   -- опц.; auto-fetch
  downloaded_bytes INTEGER,
  downloaded_at_ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_model_weights_kind ON model_weights(source_kind);

CREATE TABLE IF NOT EXISTS model_node (                             -- карта размещения (B12)
  model_id TEXT NOT NULL REFERENCES model(id),
  node_id  TEXT NOT NULL REFERENCES node(id),
  role     TEXT NOT NULL DEFAULT 'worker' CHECK (role IN ('coordinator','worker')),
  lease_id TEXT,
  leased_bytes INTEGER,
  lease_expires_ms INTEGER,                                         -- expiry → needs_relocation (RT-5)
  PRIMARY KEY (model_id, node_id)
);

CREATE TABLE IF NOT EXISTS operation (
  id        TEXT PRIMARY KEY,
  kind      TEXT NOT NULL,                                          -- start|stop|restart|reload|batch|env_install|env_remove|drain|publish|rotate
  status    TEXT NOT NULL DEFAULT 'queued'
            CHECK (status IN ('queued','running','succeeded','failed','cancelled')),
  payload   TEXT,                                                   -- JSON
  result    TEXT,                                                   -- JSON
  error     TEXT,
  created_at_ms INTEGER NOT NULL,
  started_at_ms INTEGER,
  finished_at_ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_operation_status ON operation(status);

CREATE TABLE IF NOT EXISTS model_status_event (                     -- причины переходов (B12)
  ts_ms   INTEGER NOT NULL,
  model_id TEXT NOT NULL REFERENCES model(id),
  from_status TEXT NOT NULL,
  to_status   TEXT NOT NULL,
  reason  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mse_model ON model_status_event(model_id, ts_ms);

CREATE TABLE IF NOT EXISTS hf_token (
  id     TEXT PRIMARY KEY,
  name   TEXT NOT NULL UNIQUE,
  secret_cipher TEXT NOT NULL,                                       -- AES-256-GCM (ADR §6)
  rotated_at_ms INTEGER
);

CREATE TABLE IF NOT EXISTS api_secret (
  id   TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  secret_cipher TEXT NOT NULL,                                       -- AES-256-GCM, master key ADR §6
  scopes TEXT,                                                       -- JSON array
  created_at_ms INTEGER NOT NULL,
  revoked_at_ms INTEGER
);

CREATE TABLE IF NOT EXISTS gateway_key (
  id TEXT PRIMARY KEY,
  key_cipher TEXT NOT NULL,                                          -- LiteLLM-ключ, AES-256-GCM
  scopes TEXT NOT NULL,                                              -- JSON
  created_at_ms INTEGER NOT NULL,
  rotated_at_ms INTEGER,
  revoked_at_ms INTEGER
);

CREATE TABLE IF NOT EXISTS gateway_model (
  name TEXT PRIMARY KEY CHECK (name GLOB '[a-z0-9-]*' AND length(name) BETWEEN 1 AND 64),
  model_id TEXT NOT NULL REFERENCES model(id),                      -- slug ↔ uuid (B4)
  published INTEGER NOT NULL DEFAULT 0,
  updated_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS gateway_route (
  id TEXT PRIMARY KEY,
  alias TEXT NOT NULL UNIQUE,                                       -- routes/aliases (B4)
  targets TEXT NOT NULL,                                            -- JSON [{name,weight}]
  router TEXT,                                                      -- JSON: sharding/qa/latency (integrations.md)
  updated_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS alert_rule (
  id TEXT PRIMARY KEY,
  severity TEXT NOT NULL CHECK (severity IN ('info','warning','critical')),
  metric  TEXT NOT NULL,                                            -- gpu_temp_c|soc_temp_c|ttft_p95_ms|cache_hit_rate|error_rate|node_offline_s
  threshold REAL NOT NULL,
  scope   TEXT NOT NULL DEFAULT 'cluster',                          -- node|model|cluster
  enabled INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS alert_event (
  id TEXT PRIMARY KEY,
  rule_id TEXT REFERENCES alert_rule(id),
  severity TEXT NOT NULL CHECK (severity IN ('info','warning','critical')),
  state  TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active','acknowledged','resolved')),
  metric TEXT NOT NULL,
  value  REAL NOT NULL,
  threshold REAL NOT NULL,
  node_id TEXT REFERENCES node(id),
  model_id TEXT REFERENCES model(id),
  started_at_ms INTEGER NOT NULL,
  acked_at_ms INTEGER,
  resolved_at_ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_alert_event_state ON alert_event(state, started_at_ms);

CREATE TABLE IF NOT EXISTS model_request (                          -- журнал запросов 7 дней (B15), источник — LiteLLM (ADR-001 §3)
  ts_ms INTEGER NOT NULL,
  request_id TEXT NOT NULL PRIMARY KEY,
  model_id TEXT NOT NULL REFERENCES model(id),
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  ttft_ms INTEGER,
  latency_ms INTEGER,
  status TEXT NOT NULL CHECK (status IN ('ok','abort'))
);
CREATE INDEX IF NOT EXISTS idx_model_request_model ON model_request(model_id, ts_ms);

CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

COMMIT;
