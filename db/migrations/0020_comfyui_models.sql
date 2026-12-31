-- Модели ComfyUI в библиотеке весов (2026-12-28): файлы <comfyui_models_dir>/<категория>/… на узлах.
-- weights_entry.category — папка ComfyUI (kind='comfy'); weights_scan.comfy_workflows — JSON сохранённых workflows
-- узла [{name, uses[], models[{name, directory, url}]}]. Каталог задаёт администратор на странице «Веса» (пусто — выкл).
BEGIN;
ALTER TABLE weights_entry ADD COLUMN category TEXT;
ALTER TABLE weights_scan ADD COLUMN comfy_workflows TEXT;
INSERT OR IGNORE INTO settings (key, value) VALUES ('comfyui_models_dir', '');
COMMIT;
