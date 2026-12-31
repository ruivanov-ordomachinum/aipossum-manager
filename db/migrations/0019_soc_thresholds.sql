-- SoC (soc_temp_c = max зон ACPI acpitz на GB10) — горячая точка корпуса, на 8–10 °C выше температуры GPU;
-- аппаратный critical этих зон 104 °C. Порог 85 °C (как у GPU) останавливал модели при нормальной полной нагрузке
-- (замеры 2026-11-18: SoC до 95 °C при GPU 86 °C, без троттлинга). Свои пороги SoC: warning 90, critical 97.
-- Правило, которое администратор уже поменял (не 85), не трогаем.
BEGIN;
UPDATE alert_rule SET threshold = 97 WHERE id = 'ar-soc-critical' AND threshold = 85;
INSERT OR IGNORE INTO alert_rule (id, severity, metric, threshold, scope) VALUES
  ('ar-soc-warning', 'warning', 'soc_temp_c', 90, 'node');
COMMIT;
