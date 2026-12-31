-- Ключи доступа агентов и скриптов к сервисам за CP (2026-12-28): пока только ComfyUI (scope 'comfyui').
-- Хранится только sha256 ключа; сам ключ показывается один раз при создании. Ключ действует, пока жив и не отключён
-- его владелец (created_by), не отозван и не истёк.
BEGIN;
CREATE TABLE IF NOT EXISTS access_key (
  id              TEXT PRIMARY KEY,
  name            TEXT NOT NULL,
  scope           TEXT NOT NULL CHECK (scope IN ('comfyui')),
  key_sha256      TEXT NOT NULL UNIQUE,
  prefix          TEXT NOT NULL,
  created_by      TEXT NOT NULL REFERENCES app_user(id),
  created_at_ms   INTEGER NOT NULL,
  expires_at_ms   INTEGER,
  last_used_at_ms INTEGER,
  revoked_at_ms   INTEGER
);
COMMIT;
