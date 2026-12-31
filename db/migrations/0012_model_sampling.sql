-- 2026-11-09: параметры генерации по умолчанию у модели (temperature, top_p, top_k, min_p, repetition_penalty,
-- max_tokens, reasoning). CP превращает их во флаги движка: vLLM --override-generation-config
-- и --default-chat-template-kwargs, llama-server --temp/--top-p/… Клиент, приславший параметр сам, побеждает.
-- PRAGMA user_version=12.

BEGIN;

ALTER TABLE model ADD COLUMN sampling TEXT;

COMMIT;
