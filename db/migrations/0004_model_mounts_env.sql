-- Модель: доп. bind-mount и env контейнера движка (контракт Flowboard, docs/prototype/flowboard-contract.md).
-- Применяется один раз, PRAGMA user_version=4.

BEGIN;

ALTER TABLE model ADD COLUMN mounts TEXT;                  -- JSON [{source,target,read_only}]
ALTER TABLE model ADD COLUMN env TEXT;                     -- JSON {NAME: value}
-- Поля API без колонок в 0001–0003 (API ↔ БД: context_length↔max_model_len, quant↔quantization,
-- engine↔env_key, serving_port↔port, error↔error_message).
ALTER TABLE model ADD COLUMN display_name TEXT;
ALTER TABLE model ADD COLUMN n_parallel INTEGER CHECK (n_parallel >= 1);
ALTER TABLE model ADD COLUMN batch_size INTEGER CHECK (batch_size >= 1);
ALTER TABLE model ADD COLUMN n_gpu_layers INTEGER CHECK (n_gpu_layers >= 0);
ALTER TABLE model ADD COLUMN node_id TEXT REFERENCES node(id);   -- где сейчас запущена (1 узел на модель в 1.0)

-- Каталог: локально собранный образ прототипа, на котором работает ornith-1.5 (контракт Flowboard).
INSERT OR IGNORE INTO environment (id, key, engine, version, channel, status, image, source, build_ref, compat)
VALUES ('env-vllm-0.29-gb10', 'vllm:0.29-gb10', 'vllm', '0.29-gb10', 'stable', 'created',
        'dgx-kit/vllm:0.29-gb10', 'build', 'dgx-kit-main (FlashInfer 0.7.0, GB10)',
        '{"gpu_capability":"12.1","notes":"образ прототипа, регистрируется по digest без пересборки"}');

-- Разрешённые корни source для mounts (через запятую). Остальное — 400: bind-mount произвольного пути
-- в контейнер с GPU равносилен root на узле.
INSERT OR IGNORE INTO settings (key, value) VALUES
  ('mount_allowed_roots', '/home/rend/models,/home/rend/vllm-patches,/home/rend/.cache/flashinfer,/home/rend/.cache/vllm-jit');

COMMIT;
