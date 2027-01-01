#!/usr/bin/env bash
# Восстановление CP из бэкапа (dev-plan Этап 6, RTO 300 с). Запуск на Spark из ~/dgx-stage1:
#   bash scripts/spark/restore.sh                         — список бэкапов
#   bash scripts/spark/restore.sh data/backups/<архив>     — восстановить
#   bash scripts/spark/restore.sh --check <архив>          — только проверить архив (целостность реестра, состав)
#   bash scripts/spark/restore.sh --gateway-db <архив>     — восстановить и БД шлюза (dgx-gateway-db) из gateway-db.sql:
#                                                            ключи/пользователи на момент бэкапа, журнал трат пустой
# Зашифрованный архив (.tar.gz.age, включается dgx-cp backup-key new) — перед именем архива добавьте --key ФАЙЛ с секретным
# ключом; без --key скрипт спросит ключ (на экран не выводится). Открывает такой архив и утилита age: age -d -i ФАЙЛ …
# Текущее состояние (registry.sqlite*, keys, pki, gateway.env) откладывается в data/restore-<время>/, а не удаляется.
# Модели, шлюз и Prometheus в контейнерах не останавливаются; CP после старта сверит их с восстановленным реестром.
set -euo pipefail
D=${DGX_STAGE_DIR:-$HOME/dgx-stage1}
HERE=$PWD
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

# .age → открытая копия во временном каталоге (0700), который убирается при выходе
WORK=""
trap '[ -z "$WORK" ] || rm -rf "$WORK"' EXIT
open_arch() {
  case "$ARCH" in *.age) ;; *) return 0 ;; esac
  WORK=$(mktemp -d)
  .venv/bin/dgx-cp backup-open "$ARCH" "$WORK/b.tar.gz" ${KEYF:+--key "$KEYF"}
  ARCH=$WORK/b.tar.gz
}

CHECK=""; GWDB=""; KEYF=""
case "${1:-}" in
"") find "$DATA/backups" -name 'dgx-backup-*.tar.gz' -o -name 'dgx-backup-*.tar.gz.age' 2>/dev/null | sort | xargs -r ls -lh | grep . || echo "бэкапов нет (CP делает первый при старте)"; exit 0 ;;
esac
while :; do
  case "${1:-}" in
    --check) CHECK=1 ;;
    --gateway-db) GWDB=1 ;;
    --key) KEYF=${2:?файл с секретным ключом}; shift
           case "$KEYF" in /*) ;; *) [ -f "$KEYF" ] || KEYF=$HERE/$KEYF ;; esac ;;
    *) break ;;
  esac
  shift
done

ARCH=${1:?архив}; NAME=$(basename "$ARCH")
[ -f "$ARCH" ] || { echo "FAIL: нет $ARCH"; exit 1; }
open_arch
[ -z "$CHECK" ] || { check "$ARCH"; exit 0; }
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
echo "OK: восстановлено за $(( $(date +%s) - T0 )) с из $NAME; прежнее состояние — $SAVE"
