#!/usr/bin/env bash
# Тестовый стенд на Spark рядом с прототипом: обновить ~/dgx-stage1 из архива main и перезапустить CP + агента.
# Прототип (порты 3000/4000/8100–8199, контейнеры dgxkit-*) не трогает. Секреты не печатает.
#
# На ПК (PowerShell): git pull; git archive -o stage.tar HEAD;
#           scp -i $env:USERPROFILE\.ssh\id_ed25519 stage.tar scripts/spark/stage-deploy.sh user@192.168.1.10:
# На Spark: bash ~/stage-deploy.sh ~/stage.tar
# Со шлюзом (Этап 3): DGX_GATEWAY_PORT=14000 bash ~/stage-deploy.sh ~/stage.tar — LiteLLM под управлением CP
#   на тестовом порту; образ и master key берутся у контейнера прототипа dgxkit-gateway (только чтение).
set -euo pipefail
TAR=$(readlink -f "${1:?usage: stage-deploy.sh stage.tar}")
SELF=$(readlink -f "$0")
D=${DGX_STAGE_DIR:-$HOME/dgx-stage1}
mkdir -p "$D" && cd "$D"

echo "== код"
# исходники заменяем, состояние (data/, agent-state/, cp.env, admin.pw, .venv) сохраняем
rm -rf cp db agent/cmd agent/internal agent/proto ui/src docker
tar -xf "$TAR" cp db agent ui scripts proto openapi.yaml docker
# запущена копия скрипта (~/stage-deploy.sh) старее архива — обновить её и перезапуститься новой версией:
# старая копия однажды собрала агент прежним Go (golang:1.26.11) при исправленном go.mod
NEW=$D/scripts/spark/stage-deploy.sh
if [ "$SELF" != "$(readlink -f "$NEW")" ] && ! cmp -s "$SELF" "$NEW"; then
  cp "$NEW" "$SELF" 2>/dev/null && echo "== $SELF обновлён из архива" || echo "!! не удалось обновить $SELF — запускаю версию из архива"
  echo "== перезапуск новой версией stage-deploy"
  exec bash "$NEW" "$TAR"
fi
# коммит архива (git archive кладёт его в pax-заголовок) — для release.sh и VERSION пакета
git get-tar-commit-id < "$TAR" 2>/dev/null | cut -c1-7 > REVISION || true
# VERSION «версия коммит время» — тот же формат, что в пакете: CP показывает его в подвале UI (/api/v1/about)
VER=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' cp/dgx_cp/__init__.py | tr -d '\r')
REV=$(tr -d '\r[:space:]' < REVISION); REV=${REV:-unknown}
echo "$VER $REV $(date -u +%FT%TZ)" > VERSION
. scripts/spark/lib.sh

echo "== стоп CP и агента (модели и шлюз в контейнерах продолжают работать; до 20 с)"
ensure_stop_timeout
stop_all

echo "== сборка агента и UI в одноразовых контейнерах"
# внутри контейнера — root, результат отдаём пользователю: иначе install.sh не сможет заменить эти каталоги
ME=$(id -u):$(id -g)
docker run --rm -v "$D/agent":/src -w /src -e CGO_ENABLED=0 -e GOFLAGS=-buildvcs=false golang:1.26.12@sha256:32e4116251cf38ec753a68834050bf4c973d3fd6678ffc02a0d932d1bcd4b0f3 \
  sh -c "go build -ldflags '-X main.version=$VER+$REV' -o dist/dgx-agent ./cmd/dgx-agent && chown -R $ME dist"
docker run --rm -v "$D/ui":/src -w /src node:22@sha256:9e8b1147e80ab337b0f2f41bfac690fea276ca07260da6131096cee403152d63 sh -c "npm ci --no-audit --no-fund && npm run build && chown -R $ME dist node_modules"

echo "== CP"
[ -x .venv/bin/python ] || python3 -m venv .venv
export PIP_DISABLE_PIP_VERSION_CHECK=1
.venv/bin/pip install -q --upgrade pip || true   # pip самого venv (у 25.0 — CVE; pip freeze его не показывает)
.venv/bin/pip install -q --require-hashes -r cp/requirements.lock   # версии и хэши из замка (cp/uv.lock → uv export)
.venv/bin/pip install -q --no-deps -e ./cp
mkdir -p data
# порт шлюза: явный DGX_GATEWAY_PORT, иначе прежний из cp.env (после cutover — 4000, чтобы редеплой не ронял клиентов)
GW_PORT=${DGX_GATEWAY_PORT:-$(gateway_port)}
[ "$GW_PORT" = 4000 ] && [ -z "${DGX_GATEWAY_PORT:-}" ] && export DGX_CUTOVER=1
DGX_GATEWAY_PORT=$GW_PORT
if [ -n "${DGX_GATEWAY_PORT:-}" ]; then
  echo "== шлюз: образ и master key прототипа (ключ не печатается)"
  case "$DGX_GATEWAY_PORT" in 4000|3000|8080|18443|81[0-9][0-9]) [ "${DGX_CUTOVER:-}" = 1 ] || {
    echo "порт $DGX_GATEWAY_PORT занят прототипом/CP; для cutover — DGX_CUTOVER=1"; exit 1; };; esac
  export DGX_GATEWAY_IMAGE=${DGX_GATEWAY_IMAGE:-$(sed -n "s/^DGX_GATEWAY_IMAGE=//p" "$D/cp.env" 2>/dev/null | grep . || echo dgx-kit/litellm:proto)}
  # прототип удалён 2026-11-13: образ шлюза живёт под своим тегом, контейнер dgxkit-gateway нужен только на старых стендах
  if ! docker image inspect "$DGX_GATEWAY_IMAGE" >/dev/null 2>&1; then
    docker inspect dgxkit-gateway >/dev/null 2>&1 || {
      echo "FAIL: нет образа шлюза $DGX_GATEWAY_IMAGE (и контейнера прототипа dgxkit-gateway) — загрузите образ"; exit 1; }
    docker tag "$(docker inspect -f '{{.Image}}' dgxkit-gateway)" "$DGX_GATEWAY_IMAGE"
  fi
  (umask 077; mkdir -p data/gateway
   # LITELLM_MASTER_KEY и DATABASE_URL (Postgres прототипа dgxkit-gateway-db) — добавляются, если их ещё нет
   touch data/gateway/gateway.env
   for v in LITELLM_MASTER_KEY DATABASE_URL; do
     grep -q "^$v=" data/gateway/gateway.env || ! docker inspect dgxkit-gateway >/dev/null 2>&1 || docker inspect dgxkit-gateway \
       --format '{{range .Config.Env}}{{println .}}{{end}}' | grep "^$v=" >> data/gateway/gateway.env || true
   done
   chmod 600 data/gateway/gateway.env)
  grep -q '^DATABASE_URL=' data/gateway/gateway.env && echo "gateway.env: DATABASE_URL есть" || echo "gateway.env: без БД"
  if grep -q '^LITELLM_MASTER_KEY=' data/gateway/gateway.env; then echo "gateway.env: ключ есть"; else
    rm -f data/gateway/gateway.env
    echo "WARN: у dgxkit-gateway нет LITELLM_MASTER_KEY в env — положите строку LITELLM_MASTER_KEY=... в $D/data/gateway/gateway.env (0600)"
  fi
fi
write_cp_env "$GW_PORT"
if [ ! -f admin.pw ]; then
  (umask 077; head -c 18 /dev/urandom | base64 > admin.pw)
  (set -a; . ./cp.env; set +a; .venv/bin/dgx-cp create-admin --username admin --password-stdin < admin.pw)
fi
restart_cp
# шлюз и Prometheus CP пересоздаёт после старта (миграции LiteLLM ~30–60 с): ждём готовности до 3 мин, печатаем итог
for _ in $(seq 90); do curl -sf localhost:8080/readyz >/dev/null && break; sleep 2; done
curl -s localhost:8080/readyz; echo

echo "== агент"
STATE=$(agent_state)                                  # стенд Этапа 1 хранил состояние в agent/
if [ ! -f "$STATE/agent.json" ]; then
  STATE=$D/agent-state
  TOK=$(DGX_DATA_DIR=$D/data .venv/bin/dgx-cp admin-token)      # не по admin.pw: пароль могли сменить
  CODE=$(curl -s -H "Authorization: Bearer $TOK" -H 'Content-Type: application/json' -d '{"name":"spark-1"}' \
    http://127.0.0.1:8080/api/v1/nodes | python3 -c 'import json,sys;print(json.load(sys.stdin)["pairing_code"])')
  agent/dist/dgx-agent join --state-dir "$STATE" --cp http://127.0.0.1:8080 --grpc 127.0.0.1:18443 --code "$CODE"
fi
restart_agent
sleep 8
if have_units; then journalctl --user -u dgx-agent -n 3 --no-pager -o cat; else tail -3 agent.log; fi
echo "OK: CP http://127.0.0.1:8080 (туннель: ssh -L 8080:127.0.0.1:8080), состояние агента $STATE"
