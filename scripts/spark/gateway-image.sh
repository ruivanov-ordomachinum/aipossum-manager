#!/usr/bin/env bash
# Смена образа шлюза LiteLLM (:4000, Flowboard) с проверкой до переключения и откатом. Из ~/dgx-stage1:
#   bash scripts/spark/gateway-image.sh status
#   (установка install.sh, напр. spark-2: DGX_STAGE_DIR=~/dgx DGX_SUFFIX=-kit bash ~/dgx/scripts/spark/gateway-image.sh …)
#   bash scripts/spark/gateway-image.sh test   ghcr.io/berriai/litellm:v1.110.2   — без влияния на :4000
#   bash scripts/spark/gateway-image.sh switch ghcr.io/berriai/litellm:v1.110.2   — :4000 недоступен ~30–60 с
#   bash scripts/spark/gateway-image.sh rollback                                  — прежний образ + БД из дампа
#   bash scripts/spark/gateway-image.sh db-refresh   — свежий postgres:16 для dgx-gateway-db (том сохраняется; ~10 с)
#
# test: второй шлюз на 127.0.0.1:14000 с новым образом на КОПИИ БД (база litellm_imgtest в dgx-gateway-db):
#   миграции prisma нового LiteLLM живую БД не трогают. Проверки: readiness, /v1/models как у :4000, ключи в БД
#   те же, временный виртуальный ключ → чат обычный и потоковый, callback журнала запросов пишет строки.
#   В конце контейнер и база удаляются.
# switch: дамп БД шлюза → data/backups/gateway-db-<время>.dump, прежний образ → data/gateway/image.prev,
#   DGX_GATEWAY_IMAGE в cp.env, перезапуск CP — он пересоздаёт dgx-gateway (метка — хэш параметров).
# rollback: CP стоп, dgx-gateway удалить, БД восстановить из последнего дампа switch (ключи, заведённые после
#   switch, пропадут), прежний образ в cp.env, CP старт.
# Секреты (master key, DATABASE_URL) не печатаются и не попадают в аргументы процессов.
set -euo pipefail
D=${DGX_STAGE_DIR:-$HOME/dgx-stage1}
cd "$D"
. scripts/spark/lib.sh
# установка install.sh с --suffix (spark-2: DGX_STAGE_DIR=~/dgx DGX_SUFFIX=-kit): юниты dgx-cp-kit/dgx-agent-kit
if [ -n "${DGX_SUFFIX:-}" ]; then
  restart_cp() { systemctl --user restart "dgx-cp$DGX_SUFFIX"; wait_cp; }
  restart_agent() { systemctl --user restart "dgx-agent$DGX_SUFFIX"; }
  stop_all() { systemctl --user stop "dgx-agent$DGX_SUFFIX" "dgx-cp$DGX_SUFFIX" || true; sleep 1; }
fi
ENV=data/gateway/gateway.env
DB_C=dgx-gateway-db
TEST_C=dgx-gateway-imgtest
TEST_DB=litellm_imgtest
TEST_PORT=14000
LIVE=http://127.0.0.1:4000
MODEL=${DGX_TEST_MODEL:-ornith-1.5}
WORK=$D/data/gateway-imgtest

cur_image() { sed -n 's/^DGX_GATEWAY_IMAGE=//p' cp.env; }
psql_db() {   # $1 база, далее аргументы psql; пароль — из env контейнера БД
  local db=$1; shift
  docker exec -i "$DB_C" sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" exec psql -X -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -p 15432 -U litellm -d "$0" "$@"' "$db" "$@"
}
pg() {        # $1 утилита (pg_dump/pg_restore/createdb/dropdb), далее аргументы
  local t=$1; shift
  docker exec -i "$DB_C" sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" exec "$0" -h 127.0.0.1 -p 15432 -U litellm "$@"' "$t" "$@"
}
keys() { psql_db "$1" -tA -c 'SELECT count(*) FROM "LiteLLM_VerificationToken"' 2>/dev/null || echo "?"; }
hdr() {       # файл заголовка Authorization с master key (0600, в $WORK) — curl -H @файл
  mkdir -p "$WORK"; chmod 700 "$WORK"
  (umask 077; printf 'Authorization: Bearer %s\n' "$(sed -n 's/^LITELLM_MASTER_KEY=//p' "$ENV" | tr -d "\"'")" > "$WORK/master.hdr")
  echo "$WORK/master.hdr"
}
ready() { curl -s -m 5 "$1/health/readiness" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("db"), d.get("status"), d.get("litellm_version", ""))' 2>/dev/null || echo "нет ответа"; }
models() { curl -sf -m 10 -H @"$2" "$1/v1/models" | python3 -c 'import json,sys; print(" ".join(sorted(m["id"] for m in json.load(sys.stdin)["data"])))'; }

FAILS=0
T_WRONG=""
check() { if [ "$2" = ok ]; then echo "   ok   $1"; else echo "   FAIL $1 — $2"; FAILS=$((FAILS+1)); fi; }

smoke() {     # $1 базовый URL, $2 файл заголовка master key → проверки чата временным виртуальным ключом
  local base=$1 mh=$2 key kh r
  if ! models "$base" "$mh" 2>/dev/null | tr ' ' '\n' | grep -qx "$MODEL"; then
    echo "   --   чат-проверки пропущены: $MODEL не опубликована/не запущена (запустите модель и повторите test)"; return
  fi
  key=$(curl -sf -m 20 -H @"$mh" -H 'Content-Type: application/json' "$base/key/generate" \
        -d "{\"key_alias\":\"dgx-imgtest-$(date +%s)\",\"models\":[\"$MODEL\"],\"duration\":\"1h\",\"metadata\":{\"dgx\":\"gateway-image test\"}}" \
        | python3 -c 'import json,sys; print(json.load(sys.stdin)["key"])') || { check "виртуальный ключ: /key/generate" "ошибка"; return; }
  check "виртуальный ключ: /key/generate" ok
  kh=$WORK/vkey.hdr; (umask 077; printf 'Authorization: Bearer %s\n' "$key" > "$kh")
  r=$(curl -s -m 120 -o "$WORK/chat.json" -w '%{http_code}' -H @"$kh" -H 'Content-Type: application/json' "$base/v1/chat/completions" \
      -d "{\"model\":\"$MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"Say OK.\"}],\"max_tokens\":32}") || r=000
  [ "$r" = 200 ] && check "чат виртуальным ключом ($MODEL)" ok || check "чат виртуальным ключом ($MODEL)" "HTTP $r: $(head -c 200 "$WORK/chat.json" 2>/dev/null)"
  r=$(curl -s -m 120 -N -H @"$kh" -H 'Content-Type: application/json' "$base/v1/chat/completions" \
      -d "{\"model\":\"$MODEL\",\"stream\":true,\"messages\":[{\"role\":\"user\",\"content\":\"Say OK.\"}],\"max_tokens\":32}" | grep -c '^data: \[DONE\]' || true)
  [ "${r:-0}" -ge 1 ] && check "потоковый чат (SSE до [DONE])" ok || check "потоковый чат (SSE до [DONE])" "нет [DONE]"
  # LiteLLM пишет traceback на отказ в доступе — ожидаемый; лог проверяем только до этого момента
  sleep 1; T_WRONG=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  r=$(curl -s -m 10 -o /dev/null -w '%{http_code}' -H 'Authorization: Bearer sk-wrong-key' "$base/v1/models") || r=000
  [ "$r" = 401 ] || [ "$r" = 403 ] && check "чужой ключ отклонён" ok || check "чужой ключ отклонён" "HTTP $r"
  curl -sf -m 20 -H @"$mh" -H 'Content-Type: application/json' "$base/key/delete" -d "{\"keys\":[\"$key\"]}" >/dev/null \
    && check "временный ключ удалён" ok || check "временный ключ удалён" "ошибка"
  rm -f "$kh" "$WORK/chat.json"
}

cleanup_test() {
  docker rm -f "$TEST_C" >/dev/null 2>&1 || true
  pg dropdb --if-exists "$TEST_DB" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}

status() {
  echo "образ в cp.env:      $(cur_image)"
  echo "образ dgx-gateway:   $(docker inspect -f '{{.Config.Image}}' dgx-gateway 2>/dev/null || echo нет)"
  [ -f data/gateway/image.prev ] && echo "прежний (rollback):  $(cat data/gateway/image.prev), БД: $(cat data/gateway/image.prev.dump 2>/dev/null || echo 'дамп не записан — rollback ДАМП')"
  echo "readiness :4000:     $(ready "$LIVE")"
  echo "ключей в БД:         $(keys litellm)"
  ls -1t data/backups/gateway-db-*.dump 2>/dev/null | head -3 | sed 's/^/дамп: /' || true
}

test_image() {
  local img=$1 mh live new t0
  [ -n "$img" ] || { echo "нужен образ: test ghcr.io/berriai/litellm:vX.Y.Z"; exit 2; }
  trap cleanup_test EXIT
  cleanup_test
  echo "== образ $img"
  docker image inspect "$img" >/dev/null 2>&1 || docker pull -q "$img"
  echo "== копия БД шлюза → $TEST_DB (живая БД не меняется)"
  pg createdb "$TEST_DB"
  pg pg_dump -d litellm -Fc | pg pg_restore -d "$TEST_DB" --no-owner
  check "ключи в копии ($(keys "$TEST_DB")) = в живой БД ($(keys litellm))" "$([ "$(keys "$TEST_DB")" = "$(keys litellm)" ] && echo ok || echo разные)"
  mkdir -p "$WORK/log" "$WORK/etc"; chmod 700 "$WORK"; chmod 777 "$WORK/log"
  # только несекретные config.yaml + dgx_log.py, доступные пользователю образа: LiteLLM ≥ 1.11x — не root (65532),
  # в data/gateway (0700) ему не зайти. После деплоя CP они лежат в data/gateway-etc, раньше — в data/gateway.
  local src=data/gateway-etc; [ -f "$src/config.yaml" ] || src=data/gateway
  cp "$src/config.yaml" "$src/dgx_log.py" "$WORK/etc/" && chmod 755 "$WORK/etc" && chmod 644 "$WORK/etc/"*
  echo "   пользователь образа: $(docker image inspect --format '{{if .Config.User}}{{.Config.User}}{{else}}root{{end}}' "$img")"
  (umask 077; sed "s#^\(DATABASE_URL=.*/\)litellm\([\"'?]\|\$\)#\1$TEST_DB\2#" "$ENV" > "$WORK/gateway.env")
  grep -q "/$TEST_DB" "$WORK/gateway.env" || { echo "FAIL: не удалось подменить базу в DATABASE_URL"; exit 1; }
  echo "== тестовый шлюз на 127.0.0.1:$TEST_PORT"
  t0=$(date +%s)
  docker run -d --name "$TEST_C" --network host --memory 4g --env-file "$WORK/gateway.env" \
    -v "$WORK/etc:/etc/dgx-gateway:ro" -v "$WORK/log:/var/log/dgx-gateway" \
    -e DGX_REQUEST_LOG=/var/log/dgx-gateway/requests.jsonl \
    "$img" --config /etc/dgx-gateway/config.yaml --host 127.0.0.1 --port "$TEST_PORT" --num_workers 1 >/dev/null
  for _ in $(seq 240); do case "$(ready "http://127.0.0.1:$TEST_PORT")" in connected*) break ;; esac
    docker ps -q --filter "name=^/$TEST_C\$" | grep -q . || break; sleep 1; done
  local rd; rd=$(ready "http://127.0.0.1:$TEST_PORT")
  case "$rd" in connected*) check "readiness ($rd, $(( $(date +%s) - t0 )) с)" ok ;;
    *) check "readiness" "$rd"; echo "--- лог контейнера (хвост):"; docker logs --tail 40 "$TEST_C" 2>&1 | grep -v -i 'key\|password\|postgresql://' ; exit 1 ;; esac
  mh=$(hdr)
  live=$(models "$LIVE" "$mh" || echo "?"); new=$(models "http://127.0.0.1:$TEST_PORT" "$mh" || echo "?")
  [ "$live" = "$new" ] && check "/v1/models как у :4000 ($new)" ok || check "/v1/models" "у :4000 [$live], у нового [$new]"
  smoke "http://127.0.0.1:$TEST_PORT" "$mh"
  sleep 2
  local n; n=$(cat "$WORK"/log/*.jsonl 2>/dev/null | wc -l)
  [ "$n" -ge 1 ] && check "журнал запросов (callback dgx_log): $n строк" ok || check "журнал запросов (callback dgx_log)" "пусто"
  local errs; errs=$(docker logs ${T_WRONG:+--until "$T_WRONG"} "$TEST_C" 2>&1 | grep -iE 'traceback|prisma.*error|migration.*fail' | grep -vc 'Applying migration' || true)
  if [ "$errs" = 0 ]; then check "в логе нет traceback/ошибок миграций" ok
  else
    check "лог контейнера" "$errs строк с ошибками — ниже (ключи и DATABASE_URL вырезаны)"
    docker logs ${T_WRONG:+--until "$T_WRONG"} "$TEST_C" 2>&1 | grep -iE -B2 -A8 'traceback|prisma.*error|migration.*fail' | grep -v 'Applying migration' | head -60 \
      | sed -E 's/sk-[A-Za-z0-9_-]+/sk-***/g; s#postgres(ql)?://[^ "]+#postgresql://***#g' | sed 's/^/      | /'
  fi
  echo
  [ $FAILS = 0 ] && echo "ИТОГ: $img готов к switch" || { echo "ИТОГ: $FAILS проблем — не переключать"; exit 1; }
}

switch() {
  local img=$1 old ts st
  [ -n "$img" ] || { echo "нужен образ: switch ghcr.io/berriai/litellm:vX.Y.Z"; exit 2; }
  old=$(cur_image); [ "$old" != "$img" ] || { echo "уже $img"; status; exit 0; }
  docker image inspect "$img" >/dev/null 2>&1 || docker pull -q "$img"
  ts=$(date -u +%Y%m%d-%H%M%S); mkdir -p data/backups
  echo "== дамп БД шлюза → data/backups/gateway-db-$ts.dump"
  (umask 077; pg pg_dump -d litellm -Fc > "data/backups/gateway-db-$ts.dump")
  [ -s "data/backups/gateway-db-$ts.dump" ] || { echo "FAIL: пустой дамп"; exit 1; }
  echo "$old" > data/gateway/image.prev
  echo "data/backups/gateway-db-$ts.dump" > data/gateway/image.prev.dump   # rollback — именно этот (db-refresh пишет более новые, уже со схемой нового образа)
  st=$(docker inspect -f '{{.State.StartedAt}}' dgx-gateway 2>/dev/null || echo none)
  echo "== $old → $img (CP перезапускается, :4000 пересоздаётся)"
  sed -i "s#^DGX_GATEWAY_IMAGE=.*#DGX_GATEWAY_IMAGE=$img#" cp.env
  local t0; t0=$(date +%s)
  restart_cp
  for _ in $(seq 120); do [ "$(docker inspect -f '{{.State.StartedAt}}' dgx-gateway 2>/dev/null || echo none)" != "$st" ] && break; sleep 1; done
  for _ in $(seq 240); do case "$(ready "$LIVE")" in connected*) break ;; esac; sleep 1; done
  echo "   :4000 снова готов через ~$(( $(date +%s) - t0 )) с: $(ready "$LIVE")"
  local mh; mh=$(hdr)
  check "образ dgx-gateway = $img" "$([ "$(docker inspect -f '{{.Config.Image}}' dgx-gateway)" = "$img" ] && echo ok || echo другой)"
  check "/v1/models: $(models "$LIVE" "$mh" || echo ошибка)" ok
  smoke "$LIVE" "$mh"
  rm -rf "$WORK"
  [ $FAILS = 0 ] && echo "ИТОГ: шлюз на $img. Проверьте Flowboard; откат — rollback" \
                 || echo "ИТОГ: $FAILS проблем — рекомендуется rollback"
}

rollback() {
  local prev dump
  prev=$(cat data/gateway/image.prev 2>/dev/null) || { echo "нет data/gateway/image.prev — switch не выполнялся"; exit 1; }
  dump=${2:-$(cat data/gateway/image.prev.dump 2>/dev/null || true)}
  [ -s "${dump:-/nonexistent}" ] || { echo "нет дампа switch — укажите: rollback data/backups/gateway-db-<время switch>.dump"; exit 1; }
  echo "== откат: $(cur_image) → $prev, БД из $dump (ключи, созданные после switch, пропадут)"
  stop_all
  docker rm -f dgx-gateway >/dev/null 2>&1 || true
  pg dropdb litellm
  pg createdb litellm
  pg pg_restore -d litellm --no-owner < "$dump"
  sed -i "s#^DGX_GATEWAY_IMAGE=.*#DGX_GATEWAY_IMAGE=$prev#" cp.env
  restart_cp
  restart_agent
  for _ in $(seq 240); do case "$(ready "$LIVE")" in connected*) break ;; esac; sleep 1; done
  rm -f data/gateway/image.prev data/gateway/image.prev.dump
  status
}

db_refresh() {   # тот же мажор 16 (формат данных совместим), пересоздание контейнера на томе dgx-gateway-pg
  local img old new ts
  img=$(docker inspect -f '{{.Config.Image}}' "$DB_C"); old=$(docker inspect -f '{{.Image}}' "$DB_C")
  case "$img" in postgres:16*) ;; *) echo "FAIL: $DB_C на $img — ожидался postgres:16"; exit 1 ;; esac
  docker pull -q "$img" >/dev/null; new=$(docker image inspect -f '{{.Id}}' "$img")
  [ "$old" != "$new" ] || { echo "$DB_C уже на свежем $img"; exit 0; }
  ts=$(date -u +%Y%m%d-%H%M%S); mkdir -p data/backups
  (umask 077; pg pg_dump -d litellm -Fc > "data/backups/gateway-db-$ts.dump")
  [ -s "data/backups/gateway-db-$ts.dump" ] || { echo "FAIL: пустой дамп"; exit 1; }
  echo "== $DB_C: новый $img (дамп data/backups/gateway-db-$ts.dump; :4000 ~10 с без БД)"
  docker stop -t 30 "$DB_C" >/dev/null && docker rm "$DB_C" >/dev/null
  docker run -d --name "$DB_C" --network host --restart unless-stopped --memory 2g \
    --label dgx.managed=gateway-db --env-file data/gateway/db.env -e POSTGRES_USER=litellm -e POSTGRES_DB=litellm \
    -v dgx-gateway-pg:/var/lib/postgresql/data "$img" -c listen_addresses=127.0.0.1 -c port=15432 >/dev/null
  for _ in $(seq 60); do docker exec "$DB_C" pg_isready -q -h 127.0.0.1 -p 15432 -U litellm 2>/dev/null && break; sleep 1; done
  for _ in $(seq 60); do case "$(ready "$LIVE")" in connected*) break ;; esac; sleep 1; done
  echo "   ключей в БД: $(keys litellm); readiness :4000: $(ready "$LIVE")"
}

case "${1:-status}" in
  status) status ;;
  test) test_image "${2:-}" ;;
  switch) switch "${2:-}" ;;
  rollback) rollback "$@" ;;
  db-refresh) db_refresh ;;
  *) echo "usage: $0 status|test IMAGE|switch IMAGE|rollback|db-refresh"; exit 2 ;;
esac
