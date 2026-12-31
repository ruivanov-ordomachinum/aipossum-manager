-- 2026-11-13: адрес узла для данных (второй Spark): CP берёт IP агента из gRPC-соединения, по нему шлюз, Prometheus,
-- чат и бенчмарк ходят в движки моделей на этом узле. NULL или loopback — узел CP (127.0.0.1). PRAGMA user_version=15.

BEGIN;

ALTER TABLE node ADD COLUMN address TEXT;

COMMIT;
