#!/usr/bin/env bash
# Свой Postgres шлюза вместо БД прототипа (dgxkit-gateway-db). Запуск на Spark из ~/dgx-stage1:
#   bash scripts/spark/gateway-db.sh migrate    — поднять dgx-gateway-db, перенести данные, переключить шлюз
#   bash scripts/spark/gateway-db.sh status     — где сейчас БД шлюза, контейнеры, число ключей
#   bash scripts/spark/gateway-db.sh rollback   — вернуть DATABASE_URL на БД прототипа (gateway.env.bak-*)
#
# dgx-gateway-db: тот же образ, что у прототипа (postgres:16), host network, слушает только 127.0.0.1:15432,
# том docker dgx-gateway-pg, restart=unless-stopped. Пароль генерируется здесь, лежит в data/gateway/db.env (0600)
# и в DATABASE_URL в data/gateway/gateway.env (0600); на экран и в логи не выводится.
# Переключение: правка gateway.env → CP пересоздаёт dgx-gateway сам (метка — хэш env), :4000 недоступен ~30–60 с.
# БД прототипа не останавливается и не меняется — откат = rollback, данные там на момент переноса.
set -euo pipefail
D=${DGX_STAGE_DIR:-$HOME/dgx-stage1}
cd "$D"
ENV=data/gateway/gateway.env
DBENV=data/gateway/db.env
OLD_C=dgxkit-gateway-db
NEW_C=dgx-gateway-db
VOL=dgx-gateway-pg
PORT=15432
NEW_HOSTPORT="127.0.0.1:$PORT"
GW=http://127.0.0.1:4000

url() { sed -n 's/^DATABASE_URL=//p' "$ENV" | tr -d '"' | tr -d "'"; }
# psql в новом контейнере по 127.0.0.1; пароль берётся из env самого контейнера (POSTGRES_PASSWORD), не из аргументов
newsql() { docker exec -i "$NEW_C" sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" exec psql -X -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -p "$0" -U litellm -d litellm "$@"' "$PORT" "$@"; }
# запрос к БД по URL (URL передаётся через stdin, не через аргументы — не виден в ps)
urlsql() { printf '%s\n' "$1" | docker exec -i "$NEW_C" sh -c 'read -r U; psql -X -tA "$U" -c "$0"' "$2"; }
counts() {   # $1 URL → «таблиц N, ключей K»
  local t k
  t=$(urlsql "$1" "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'")
  k=$(urlsql "$1" 'SELECT count(*) FROM "LiteLLM_VerificationToken"' 2>/dev/null || echo "?")
  echo "таблиц $t, ключей $k"
}
gw_started() { local s; s=$(docker inspect -f '{{.State.StartedAt}}' dgx-gateway 2>/dev/null | head -1) || true; echo "${s:-none}"; }
wait_recreated() {   # $1 — StartedAt шлюза до правки env: ждём новый контейнер (CP, ≤ 3 с + docker run), затем readiness
  if [ "$1" != none ]; then
    for _ in $(seq 90); do [ "$(gw_started)" != "$1" ] && break; sleep 1; done
    [ "$(gw_started)" != "$1" ] || echo "   WARN: dgx-gateway не пересоздан за 90 с — CP запущен? (journalctl --user -u dgx-cp)"
  fi
  for _ in $(seq 120); do case "$(ready)" in connected*) break ;; esac; sleep 1; done
}
ready() { curl -s -m 5 "$GW/health/readiness" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("db"), d.get("status"))' 2>/dev/null || echo "нет ответа"; }

status() {
  local u; u=$(url)
  case "$u" in *"$NEW_HOSTPORT"*) echo "шлюз → свой Postgres ($NEW_C, $NEW_HOSTPORT)" ;;
               "") echo "шлюз без DATABASE_URL" ;; *) echo "шлюз → БД прототипа ($OLD_C)" ;; esac
  docker ps -a --filter "name=^/($OLD_C|$NEW_C|dgx-gateway)\$" --format '{{.Names}}: {{.Status}}'
  if docker ps -q --filter "name=^/$NEW_C\$" | grep -q . && [ -n "$u" ]; then echo "текущая БД: $(counts "$u")"; fi
  echo "readiness :4000: $(ready)"
}

migrate() {
  local old new pw t0 ts
  old=$(url)
  [ -n "$old" ] || { echo "FAIL: в $ENV нет DATABASE_URL"; exit 1; }
  case "$old" in *"$NEW_HOSTPORT"*) echo "уже на своём Postgres"; status; exit 0 ;; esac
  docker ps -q --filter "name=^/$OLD_C\$" | grep -q . || { echo "FAIL: $OLD_C не запущен"; exit 1; }
  local img; img=$(docker inspect -f '{{.Config.Image}}' "$OLD_C")
  echo "== 1/5 $NEW_C ($img, $NEW_HOSTPORT, том $VOL)"
  if [ ! -f "$DBENV" ]; then
    (umask 077; echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)" > "$DBENV")
  fi
  chmod 600 "$DBENV"
  if ! docker ps -a -q --filter "name=^/$NEW_C\$" | grep -q .; then
    { ss -ltn 2>/dev/null || true; } | grep -q "127.0.0.1:$PORT " && { echo "FAIL: порт $PORT занят"; exit 1; }
    docker volume create "$VOL" >/dev/null
    docker run -d --name "$NEW_C" --network host --restart unless-stopped --memory 2g \
      --label dgx.managed=gateway-db --env-file "$DBENV" -e POSTGRES_USER=litellm -e POSTGRES_DB=litellm \
      -v "$VOL":/var/lib/postgresql/data "$img" -c listen_addresses=127.0.0.1 -c port=$PORT >/dev/null
  else
    docker start "$NEW_C" >/dev/null
  fi
  for _ in $(seq 60); do
    docker exec "$NEW_C" pg_isready -q -h 127.0.0.1 -p $PORT -U litellm -d litellm 2>/dev/null && break; sleep 1
  done
  docker exec "$NEW_C" pg_isready -q -h 127.0.0.1 -p $PORT -U litellm -d litellm || { echo "FAIL: $NEW_C не поднялся"; docker logs --tail 20 "$NEW_C"; exit 1; }
  pw=$(sed -n 's/^POSTGRES_PASSWORD=//p' "$DBENV")
  new="postgresql://litellm:${pw}@${NEW_HOSTPORT}/litellm"

  echo "== 2/5 перенос данных (pg_dump прототипа → $NEW_C)"
  local have; have=$(newsql -tA -c "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'")
  if [ "$have" != "0" ]; then
    [ "${FORCE:-}" = 1 ] || { echo "FAIL: в $NEW_C уже $have таблиц — повтор с FORCE=1 очистит её и перенесёт заново"; exit 1; }
    newsql -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"
  fi
  t0=$(date +%s)
  printf '%s\n' "$old" | docker exec -i "$NEW_C" sh -c 'read -r U; pg_dump --no-owner --no-acl "$U"' | newsql >/dev/null
  echo "   за $(( $(date +%s) - t0 )) с"

  echo "== 3/5 сверка"
  local a b; a=$(counts "$old"); b=$(counts "$new")
  echo "   прототип: $a"; echo "   свой:     $b"
  [ "$a" = "$b" ] || { echo "FAIL: не совпадает — шлюз не переключаю"; exit 1; }

  echo "== 4/5 переключение шлюза (DATABASE_URL в $ENV; копия — $ENV.bak-<время>)"
  ts=$(date +%Y%m%dT%H%M%S)
  local gw0; gw0=$(gw_started)
  cp -p "$ENV" "$ENV.bak-$ts"; chmod 600 "$ENV.bak-$ts"
  NEW_URL="$new" python3 - "$ENV" <<'PY'
import os, sys
p = sys.argv[1]
lines = open(p).read().splitlines()
out = [f"DATABASE_URL={os.environ['NEW_URL']}" if l.startswith("DATABASE_URL=") else l for l in lines]
tmp = p + ".tmp"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    f.write("\n".join(out) + "\n")
os.replace(tmp, p)
PY

  echo "== 5/5 ждём, пока CP пересоздаст dgx-gateway и он подключится к новой БД"
  t0=$(date +%s)
  wait_recreated "$gw0"
  echo "   readiness: $(ready) (через $(( $(date +%s) - t0 )) с)"
  case "$(ready)" in connected*) ;; *) echo "FAIL: шлюз не готов — откат: bash scripts/spark/gateway-db.sh rollback"; exit 1 ;; esac
  status
  echo "OK: шлюз на своём Postgres. БД прототипа $OLD_C не тронута (откат — rollback)."
}

rollback() {
  local bak; bak=$(ls -1t "$ENV".bak-* 2>/dev/null | head -1)
  [ -n "$bak" ] || { echo "FAIL: нет $ENV.bak-*"; exit 1; }
  local gw0; gw0=$(gw_started)
  cp -p "$bak" "$ENV"; chmod 600 "$ENV"
  echo "gateway.env восстановлен из $(basename "$bak"); CP пересоздаст dgx-gateway (~30–60 с)"
  wait_recreated "$gw0"
  status
}

case "${1:-status}" in
  migrate) migrate ;;
  status) status ;;
  rollback) docker inspect "$OLD_C" >/dev/null 2>&1 || { echo "FAIL: БД прототипа $OLD_C удалена — откат невозможен"; exit 1; }
            rollback ;;
  *) echo "использование: $0 migrate|status|rollback"; exit 2 ;;
esac
