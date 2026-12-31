-- Профиль Flowboard (2026-11-08): prefix-cache hit 42–46 % для агентных промптов — норма, порог 0.5 висел бы постоянно.
-- Раньше эта строка была дописана в уже применённую 0006 и на Spark не выполнилась: применённые миграции не правим.
-- Обновляем только если значение не меняли вручную. PRAGMA user_version=9.

BEGIN;

UPDATE alert_rule SET threshold = 0.3
 WHERE id = 'ar-cache-warning' AND threshold = 0.5;

COMMIT;
