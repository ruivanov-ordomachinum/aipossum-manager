-- 2026-11-09: журнал запросов через шлюз — кто и откуда (алиас/хеш ключа LiteLLM, команда, IP клиента) и причина
-- ошибки; индекс по времени для общей страницы «Запросы» (GET /requests). PRAGMA user_version=14.

BEGIN;

ALTER TABLE model_request ADD COLUMN key_alias TEXT;
ALTER TABLE model_request ADD COLUMN key_hash TEXT;
ALTER TABLE model_request ADD COLUMN team TEXT;
ALTER TABLE model_request ADD COLUMN client_ip TEXT;
ALTER TABLE model_request ADD COLUMN error TEXT;
CREATE INDEX IF NOT EXISTS idx_model_request_ts ON model_request(ts_ms);

COMMIT;
