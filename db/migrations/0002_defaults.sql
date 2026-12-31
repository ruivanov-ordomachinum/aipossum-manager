-- Seed дефолтов (ADR-000 B17, §4). Идемпотентно (INSERT OR IGNORE).
BEGIN;

INSERT OR IGNORE INTO alert_rule (id, severity, metric, threshold, scope) VALUES
  ('ar-temp-warning',  'warning',  'gpu_temp_c',    75,  'node'),
  ('ar-temp-critical', 'critical', 'gpu_temp_c',    85,  'node'),
  ('ar-soc-critical',  'critical', 'soc_temp_c',    85,  'node'),
  ('ar-ttft-warning',  'warning',  'ttft_p95_ms',   300, 'model'),
  ('ar-cache-warning', 'warning',  'cache_hit_rate', 0.5,'model'),
  ('ar-error-warning', 'warning',  'error_rate',    0.01,'model'),
  ('ar-offline-critical','critical','node_offline_s',300, 'node');

INSERT OR IGNORE INTO environment (id, key, engine, version, channel, status) VALUES
  ('env-llamacpp-stable', 'llama.cpp:0.0.0', 'llama.cpp', '0.0.0', 'stable', 'created'),
  ('env-vllm-stable',     'vllm:0.0.0',      'vllm',      '0.0.0', 'stable', 'created');
-- версии-заполнители: реальные pin'ы пишёт установщик Этапа 1 (engine catalog);
-- UNIQUE(key) защищает от повторного seed.

INSERT OR IGNORE INTO settings (key, value) VALUES
  ('schema_version',      '2'),
  ('cluster_id',          'dgx-cluster-1'),
  ('coordinator_node_id', ''),
  ('serving_port_min',    '18000'),
  ('serving_port_max',    '18999'),
  ('node_ram_bytes',      '137438953472'),
  ('power_limit_w',       '240');

COMMIT;
