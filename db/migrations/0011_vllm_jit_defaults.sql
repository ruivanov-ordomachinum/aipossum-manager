-- 2026-11-09: модель без монтирований собирала JIT-ядра FlashInfer (gemm_sm120) с нуля и без лимитов — сборка
-- падала (CalledProcessError) через 20 минут загрузки. Прототип всегда монтировал готовые JIT-кэши и ограничивал
-- параллельность nvcc/ninja (dgxkit/control.py). Теперь это значения по умолчанию для каждой vLLM-модели:
-- CP добавляет их в снапшот, если модель не задала тот же target / ту же переменную. PRAGMA user_version=11.

BEGIN;

INSERT OR IGNORE INTO settings (key, value) VALUES
  ('engine_default_mounts_vllm',
   '[{"source":"/home/rend/.cache/flashinfer","target":"/root/.cache/flashinfer","read_only":false},{"source":"/home/rend/.cache/vllm-jit","target":"/root/.cache/vllm","read_only":false}]'),
  ('engine_default_env_vllm', '{"MAX_JOBS":"2","NVCC_THREADS":"1"}');

COMMIT;
