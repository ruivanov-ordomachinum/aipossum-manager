-- Этап 5: llama.cpp (ADR-001 §2 — контейнер, CUDA-сборка под sm_121). Два окружения:
--   llama.cpp:gb10   — образ прототипа dgx-kit/llamacpp:gb10 (собран на Spark под sm_121), регистрируется без пересборки;
--   llama.cpp:cuda13 — официальный ghcr.io/ggml-org/llama.cpp:server-cuda13 (arm64), закреплён по digest индекса
--                      2026-11-08; работу на sm_121 подтверждает гейт 5.
-- Заглушка llama.cpp:0.0.0 удаляется, если на неё не ссылается модель. Применяется один раз, PRAGMA user_version=7.

BEGIN;

DELETE FROM environment WHERE key = 'llama.cpp:0.0.0'
  AND NOT EXISTS (SELECT 1 FROM model WHERE env_key = 'llama.cpp:0.0.0');

INSERT OR IGNORE INTO environment (id, key, engine, version, channel, status, image, source, build_ref, compat)
VALUES ('env-llamacpp-gb10', 'llama.cpp:gb10', 'llama.cpp', 'gb10', 'stable', 'created',
        'dgx-kit/llamacpp:gb10', 'build', 'dgx-kit-main (CUDA, sm_121)',
        '{"gpu_capability":"12.1","notes":"образ прототипа, регистрируется по digest без пересборки"}');

INSERT OR IGNORE INTO environment (id, key, engine, version, channel, status, image, source, compat)
VALUES ('env-llamacpp-cuda13', 'llama.cpp:cuda13', 'llama.cpp', 'cuda13', 'beta', 'created',
        'ghcr.io/ggml-org/llama.cpp:server-cuda13@sha256:19c9cdce4b2c28945e8eb5e10643a4d90876e918140210e18aebfc4ea7909536',
        'pull', '{"cuda_min":"13.0","notes":"официальный server-образ; sm_121 проверить гейтом 5"}');

COMMIT;
