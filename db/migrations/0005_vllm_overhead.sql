-- Замер гейта Этапа 2 (docs/spark/stage2-gate-2026-11-07.md): ornith-1.5 с dflash-драфтом занял 44.9 GiB при бюджете
-- 40.9 GiB (веса + KV + 4 GiB). Драфт, CUDA graphs и flashinfer в overhead — поднимаем до 8 GiB.
-- Обновляем только если значение не меняли вручную. Применяется один раз, PRAGMA user_version=5.

BEGIN;

UPDATE settings SET value = '8589934592'
 WHERE key = 'engine_overhead_bytes_vllm' AND value = '4294967296';

COMMIT;
