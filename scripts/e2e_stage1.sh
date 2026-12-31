#!/usr/bin/env bash
# Сквозная проверка Этапа 1 без железа: CP (uvicorn + gRPC) → admin → POST /nodes → dgx-agent join → run →
# узел online с capabilities → DELETE /nodes → агент отключён. Нужны cp/.venv и go.
set -euo pipefail
cd "$(dirname "$0")/.."
WORK=$(mktemp -d)
trap 'kill ${CP_PID:-} ${AG_PID:-} 2>/dev/null || true; rm -rf "$WORK"' EXIT
export PYTHONPATH=$PWD/cp DGX_DATA_DIR=$WORK/cp DGX_COOKIE_SECURE=0 DGX_GRPC_LISTEN=127.0.0.1:28443
API=http://127.0.0.1:18080/api/v1
PW="e2e-admin-password"

(cd agent && go build -o "$WORK/dgx-agent" ./cmd/dgx-agent)
echo "$PW" | cp/.venv/bin/python -m dgx_cp.cli create-admin --password-stdin >/dev/null
cp/.venv/bin/python -m dgx_cp.cli serve --host 127.0.0.1 --port 18080 >"$WORK/cp.log" 2>&1 &
CP_PID=$!
for _ in $(seq 50); do curl -fs http://127.0.0.1:18080/healthz >/dev/null && break; sleep 0.2; done

TOKEN=$(curl -fs "$API/auth/login" -H 'content-type: application/json' \
  -d "{\"username\":\"admin\",\"password\":\"$PW\"}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
AUTH=(-H "Authorization: Bearer $TOKEN")
TICKET=$(curl -fs "${AUTH[@]}" "$API/nodes" -H 'content-type: application/json' -d '{"name":"e2e-spark"}')
NODE=$(echo "$TICKET" | python3 -c 'import json,sys; print(json.load(sys.stdin)["node_id"])')
CODE=$(echo "$TICKET" | python3 -c 'import json,sys; print(json.load(sys.stdin)["pairing_code"])')

# CP за nginx слушает https; на стенде без nginx — http + --insecure-bootstrap
"$WORK/dgx-agent" join --state-dir "$WORK/agent" --cp http://127.0.0.1:18080 --grpc 127.0.0.1:28443 \
  --code "$CODE" --insecure-bootstrap
"$WORK/dgx-agent" join --state-dir "$WORK/agent" --cp http://127.0.0.1:18080 --code "$CODE" --insecure-bootstrap \
  && { echo "FAIL: повторный join без --force должен падать"; exit 1; } || true
"$WORK/dgx-agent" run --state-dir "$WORK/agent" >"$WORK/agent.log" 2>&1 &
AG_PID=$!

status() { curl -fs "${AUTH[@]}" "$API/nodes/$NODE" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["status"], d.get("mem_total_bytes", 0))'; }
for _ in $(seq 50); do [[ $(status) == online* ]] && break; sleep 0.2; done
read -r ST MEM <<<"$(status)"
[[ $ST == online && $MEM -gt 0 ]] || { echo "FAIL: узел $ST mem=$MEM"; cat "$WORK/cp.log" "$WORK/agent.log"; exit 1; }
echo "OK: узел online, mem_total_bytes=$MEM"

curl -fs -X DELETE "${AUTH[@]}" "$API/nodes/$NODE" >/dev/null
# агент переподключается через ~1 с, получает PERMISSION_DENIED и завершается с ошибкой
for _ in $(seq 100); do kill -0 $AG_PID 2>/dev/null || break; sleep 0.2; done
if kill -0 $AG_PID 2>/dev/null; then echo "FAIL: агент работает после DELETE"; cat "$WORK/agent.log"; exit 1; fi
grep -q 'CP отклонил узел' "$WORK/agent.log" || { echo "FAIL: нет причины остановки"; cat "$WORK/agent.log"; exit 1; }
echo "OK: после DELETE /nodes агент отключён и не допущен обратно"
