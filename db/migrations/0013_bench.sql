-- 2026-11-09: бенчмарк моделей (порт набора прототипа, cp/dgx_cp/bench). Прогон — процесс battery.py на узле CP;
-- результат (JSON), отслеживаемые метрики и контекст запуска (образ, квантизация, KV, драфт) — для истории и регрессий.
-- Модель может быть удалена — прогоны остаются (model_name). PRAGMA user_version=13.

BEGIN;

CREATE TABLE bench_run (
  id             TEXT PRIMARY KEY,
  model_id       TEXT NOT NULL,
  model_name     TEXT NOT NULL,
  status         TEXT NOT NULL CHECK (status IN ('running', 'done', 'failed', 'cancelled')),
  tests          TEXT NOT NULL,
  conc           INTEGER NOT NULL,
  created_by     TEXT,
  started_at_ms  INTEGER NOT NULL,
  finished_at_ms INTEGER,
  context        TEXT,
  metrics        TEXT,
  result         TEXT,
  error          TEXT
);
CREATE INDEX bench_run_model ON bench_run (model_id, started_at_ms);

COMMIT;
