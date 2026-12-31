-- Библиотека весов (2026-11-09): что лежит на узлах под mount_allowed_roots и в кэше hub.
-- Заполняет агент (WEIGHTS_SCAN/FETCH/DELETE → WeightsInventory), CP заменяет записи узла целиком. PRAGMA user_version=10.

BEGIN;

CREATE TABLE IF NOT EXISTS weights_entry (
  node_id     TEXT NOT NULL REFERENCES node(id),
  path        TEXT NOT NULL,
  kind        TEXT NOT NULL,                     -- dir|gguf|hf|url
  format      TEXT,
  size_bytes  INTEGER NOT NULL DEFAULT 0,
  complete    INTEGER NOT NULL DEFAULT 1,
  mtime_ms    INTEGER,
  repo        TEXT,
  revision    TEXT,
  scanned_at_ms INTEGER NOT NULL,
  PRIMARY KEY (node_id, path)
);

CREATE TABLE IF NOT EXISTS weights_scan (
  node_id     TEXT PRIMARY KEY REFERENCES node(id),
  scanned_at_ms INTEGER NOT NULL,
  truncated   INTEGER NOT NULL DEFAULT 0
);

COMMIT;
