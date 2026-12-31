-- Термо-политика (NF-6, Этап 5): на critical CP останавливает модели узла, кроме защищённых.
-- Защищённые по умолчанию — опубликованные в шлюзе (их ждут клиенты, напр. Flowboard). Применяется один раз,
-- PRAGMA user_version=8.

BEGIN;

ALTER TABLE model ADD COLUMN protected INTEGER NOT NULL DEFAULT 0;
UPDATE model SET protected = 1 WHERE id IN (SELECT model_id FROM gateway_model WHERE published = 1);

INSERT OR IGNORE INTO settings (key, value) VALUES
  ('thermal_critical_hold_s', '60'),       -- сколько critical держится до shed
  ('thermal_hysteresis_c',    '3');        -- возврат в ok ниже порога warning на столько градусов

COMMIT;
