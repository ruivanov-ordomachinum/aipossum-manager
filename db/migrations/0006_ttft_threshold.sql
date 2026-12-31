-- Первая нагрузка Flowboard после cutover (2026-11-08): промпты ~10k токенов дают TTFT p95 ≈ 2.1 с — это prefill,
-- а не деградация. Порог 300 мс срабатывал бы на штатной нагрузке; поднимаем до 3000 мс.
-- Обновляем только если значение не меняли вручную. Применяется один раз, PRAGMA user_version=6.

BEGIN;

UPDATE alert_rule SET threshold = 3000
 WHERE id = 'ar-ttft-warning' AND threshold = 300;

COMMIT;
