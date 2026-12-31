-- Файлы GGUF внутри каталога hub (скачан снимком всего репозитория, 2026-11-14): JSON-список путей первых шардов —
-- форма модели llama.cpp подсказывает их в поле пути. NULL — нет таких файлов или запись не hf.
ALTER TABLE weights_entry ADD COLUMN gguf_files TEXT;
