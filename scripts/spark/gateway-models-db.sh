#!/usr/bin/env bash
# Модели шлюза в его БД (без рестартов LiteLLM при публикации/переименовании). Запуск на Spark из ~/dgx-stage1:
#   bash scripts/spark/gateway-models-db.sh status   — режим, модели в /model/info (без ключей)
#   bash scripts/spark/gateway-models-db.sh on       — включить: ОДИН рестарт dgx-gateway (~10–30 с без :4000),
#                                                     затем CP заводит модели через /model/new (≤ 3 с)
#   bash scripts/spark/gateway-models-db.sh off      — вернуть model_list в config.yaml (тоже один рестарт)
# Нужен DATABASE_URL в data/gateway/gateway.env (свой Postgres, gateway-db.sh). Master key читается из
# gateway.env в переменную и уходит только в заголовок curl через stdin-конфиг — на экран не выводится.
set -euo pipefail
D=${DGX_STAGE_DIR:-$HOME/dgx-stage1}
cd "$D"
DB=data/registry.sqlite
ENV=data/gateway/gateway.env
PORT=$(sed -n 's/^DGX_GATEWAY_PORT=//p' cp.env 2>/dev/null || true); PORT=${PORT:-4000}

setmode() {
  python3 - "$DB" "$1" <<'PY'
import sqlite3, sys
con = sqlite3.connect(sys.argv[1], timeout=10)
with con:
    con.execute("INSERT INTO settings (key, value) VALUES ('gateway_models_in_db', ?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (sys.argv[2],))
PY
}
mode() {
  python3 - "$DB" <<'PY'
import sqlite3, sys
r = sqlite3.connect(sys.argv[1]).execute("SELECT value FROM settings WHERE key='gateway_models_in_db'").fetchone()
print("БД шлюза" if r and r[0] == "1" else "config.yaml")
PY
}
models() {   # имена моделей шлюза и откуда они (db/config)
  local k; k=$(sed -n 's/^LITELLM_MASTER_KEY=//p' "$ENV" | tr -d '"' | tr -d "'")
  printf 'header = "Authorization: Bearer %s"\n' "$k" | curl -s -m 5 -K - "http://127.0.0.1:$PORT/model/info" |
    python3 -c 'import json,sys
for e in json.load(sys.stdin).get("data", []):
    i = e.get("model_info") or {}
    print(" ", e.get("model_name"), "db" if i.get("db_model") else "config", "(CP)" if i.get("dgx_managed") else "")' \
    2>/dev/null || echo "  шлюз не ответил"
}
status() {
  echo "режим моделей: $(mode)"
  grep -q '^DATABASE_URL=' "$ENV" || echo "WARN: в gateway.env нет DATABASE_URL — режим БД не включится"
  echo "модели на :$PORT:"; models
}
switch() {   # $1 = 1|0
  local s0; s0=$(docker inspect -f '{{.State.StartedAt}}' dgx-gateway 2>/dev/null || echo none)
  setmode "$1"
  echo "ждём рестарт dgx-gateway и готовность :$PORT …"
  for _ in $(seq 60); do [ "$(docker inspect -f '{{.State.StartedAt}}' dgx-gateway 2>/dev/null)" != "$s0" ] && break; sleep 1; done
  for _ in $(seq 120); do curl -s -m 3 "http://127.0.0.1:$PORT/health/readiness" | python3 -c 'import json,sys; sys.exit(json.load(sys.stdin).get("db") != "connected")' 2>/dev/null && break; sleep 1; done
  sleep 5   # CP синхронизирует модели на следующем тике
  status
}

case "${1:-status}" in
  status) status ;;
  on) grep -q '^DATABASE_URL=' "$ENV" || { echo "FAIL: в $ENV нет DATABASE_URL"; exit 1; }; switch 1 ;;
  off) switch 0 ;;
  *) echo "использование: $0 status|on|off"; exit 2 ;;
esac
