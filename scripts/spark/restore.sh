#!/usr/bin/env bash
# Восстановление CP из бэкапа (dev-plan Этап 6, RTO 300 с). Запуск на Spark из ~/dgx-stage1:
#   bash scripts/spark/restore.sh                         — список бэкапов
#   bash scripts/spark/restore.sh data/backups/<архив>     — восстановить
#   bash scripts/spark/restore.sh --check <архив>          — только проверить архив (целостность реестра, состав)
#   bash scripts/spark/restore.sh --gateway-db <архив>     — восстановить и БД шлюза (dgx-gateway-db) из gateway-db.sql:
#                                                            ключи/пользователи на момент бэкапа, журнал трат пустой
# Текущее состояние (registry.sqlite*, keys, pki, gateway.env) откладывается в data/restore-<время>/, а не удаляется.
# Модели, шлюз и Prometheus в контейнерах не останавливаются; CP после старта сверит их с восстановленным реестром.
set -euo pipefail
D=${DGX_STAGE_DIR:-$HOME/dgx-stage1}
cd "$D"
. scripts/spark/lib.sh
DATA=data

check() {   # $1 архив → распаковка во временный каталог, integrity_check, вывод версии схемы
  local tmp; tmp=$(mktemp -d); trap 'rm -rf "$tmp"' RETURN
  tar -xzf "$1" -C "$tmp"
  [ -f "$tmp/registry.sqlite" ] || { echo "FAIL: в архиве нет registry.sqlite"; return 1; }
  python3 - "$tmp/registry.sqlite" <<'PY'
import sqlite3, sys
con = sqlite3.connect(sys.argv[1])
ok = con.execute("PRAGMA integrity_check").fetchone()[0]
v = con.execute("PRAGMA user_version").fetchone()[0]
n = con.execute("SELECT count(*) FROM model").fetchone()[0]
print(f"реестр: integrity {ok}, схема {v}, моделей {n}")
sys.exit(0 if ok == "ok" else 1)
PY
  echo "состав: $(cd "$tmp" && find . -maxdepth 2 -mindepth 1 | sed 's|^\./||' | sort | tr '\n' ' ')"
}

case "${1:-}" in
"") ls -lh "$DATA"/backups/dgx-backup-*.tar.gz 2>/dev/null || echo "бэкапов нет (CP делает первый при старте)"; exit 0 ;;
--check) check "${2:?архив}"; exit 0 ;;
--gateway-db) GWDB=1; shift ;;
esac

ARCH=$1
[ -f "$ARCH" ] || { echo "FAIL: нет $ARCH"; exit 1; }
T0=$(date +%s)
echo "== 1/4 проверка архива"
check "$ARCH"
echo "== 2/4 стоп CP и агента"
stop_all
echo "== 3/4 текущее состояние → $DATA/restore-$T0/, распаковка бэкапа"
SAVE="$DATA/restore-$T0"; mkdir -p "$SAVE"; chmod 700 "$SAVE"
for f in registry.sqlite registry.sqlite-wal registry.sqlite-shm keys pki; do
  [ -e "$DATA/$f" ] && mv "$DATA/$f" "$SAVE/"
done
[ -f "$DATA/gateway/gateway.env" ] && cp -p "$DATA/gateway/gateway.env" "$SAVE/"
tar -xzf "$ARCH" -C "$DATA" --exclude BACKUP-INFO --exclude gateway-db.sql
[ -f "$DATA/gateway/db.env" ] && chmod 600 "$DATA/gateway/db.env"
if [ "${GWDB:-}" = 1 ]; then
  if tar -tzf "$ARCH" gateway-db.sql >/dev/null 2>&1; then
    echo "   БД шлюза: текущая → $SAVE/gateway-db-before.sql, затем загрузка из архива"
    PGE='PGPASSWORD="$POSTGRES_PASSWORD" exec'
    docker exec dgx-gateway-db sh -c "$PGE pg_dump -h 127.0.0.1 -p 15432 -U litellm --no-owner --no-acl litellm" \
      > "$SAVE/gateway-db-before.sql"
    chmod 600 "$SAVE/gateway-db-before.sql"
    { echo 'DROP SCHEMA public CASCADE; CREATE SCHEMA public;'; tar -xzOf "$ARCH" gateway-db.sql; } |
      docker exec -i dgx-gateway-db sh -c "$PGE psql -X -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -p 15432 -U litellm -d litellm" >/dev/null
    docker restart dgx-gateway >/dev/null   # LiteLLM держит кэш ключей
  else
    echo "   в архиве нет gateway-db.sql — БД шлюза не трогаю"
  fi
fi
[ -f "$DATA/gateway/gateway.env" ] && chmod 600 "$DATA/gateway/gateway.env"
echo "== 4/4 старт CP и агента"
restart_cp
restart_agent
echo "OK: восстановлено за $(( $(date +%s) - T0 )) с из $(basename "$ARCH"); прежнее состояние — $SAVE"
