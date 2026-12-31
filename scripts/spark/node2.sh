#!/usr/bin/env bash
# Стенд «второй узел» на одном Spark (Этап 5 без второго железа): второй агент dgx-agent-2 с DGX_AGENT_SCOPE=spark-2.
# Тот же docker и GPU, но свои метки/имена контейнеров — CP видит два узла и настоящую логику размещения и переноса.
#   bash scripts/spark/node2.sh up       — сопрячь spark-2 (один раз) и запустить агента (systemd --user dgx-agent-2)
#   bash scripts/spark/node2.sh kill     — «узел умер»: стоп агента и его контейнеров (контейнеры остаются для отладки)
#   bash scripts/spark/node2.sh status
#   bash scripts/spark/node2.sh remove   — стоп, удалить юнит и состояние, отозвать узел в CP (контейнеры spark-2 удаляются)
# Модели первого узла (ornith) агент spark-2 не видит и не трогает: он работает только с контейнерами dgx.scope=spark-2.
set -euo pipefail
D=${DGX_STAGE_DIR:-$HOME/dgx-stage1}
cd "$D"
. scripts/spark/lib.sh
STATE=$D/agent-state-spark-2
U=$HOME/.config/systemd/user
SCOPE=spark-2

token() { python3 -c 'import json,urllib.request as u;p=open("admin.pw").read().strip();r=u.urlopen(u.Request("http://127.0.0.1:8080/api/v1/auth/login",json.dumps({"username":"admin","password":p}).encode(),{"Content-Type":"application/json"}));print(json.load(r)["access_token"])'; }
node_id() { curl -s -H "Authorization: Bearer $(token)" http://127.0.0.1:8080/api/v1/nodes |
  python3 -c "import json,sys;print(next((n['id'] for n in json.load(sys.stdin) if n['name']=='$SCOPE'),''))"; }
scoped() { docker ps -aq --filter "label=dgx.scope=$SCOPE"; }

case "${1:-status}" in
up)
  if [ ! -f "$STATE/agent.json" ]; then
    CODE=$(curl -s -H "Authorization: Bearer $(token)" -H 'Content-Type: application/json' -d "{\"name\":\"$SCOPE\"}" \
      http://127.0.0.1:8080/api/v1/nodes | python3 -c 'import json,sys;print(json.load(sys.stdin)["pairing_code"])')
    agent/dist/dgx-agent join --state-dir "$STATE" --cp http://127.0.0.1:8080 --grpc 127.0.0.1:18443 --insecure-bootstrap --code "$CODE"
  fi
  mkdir -p "$U"
  cat > "$U/dgx-agent-2.service" <<UNIT
[Unit]
Description=DGX Spark Manager agent (стенд: второй узел $SCOPE)
After=dgx-cp.service

[Service]
WorkingDirectory=$D
Environment=DGX_AGENT_SCOPE=$SCOPE
ExecStart=$D/agent/dist/dgx-agent run --state-dir $STATE
Restart=always
RestartSec=5
RestartPreventExitStatus=3
UNIT
  systemctl --user daemon-reload
  systemctl --user restart dgx-agent-2
  sleep 6
  journalctl --user -u dgx-agent-2 -n 2 --no-pager -o cat
  echo "OK: узел $SCOPE ($(node_id)) — агент dgx-agent-2"
  ;;
kill)
  systemctl --user stop dgx-agent-2 || true
  ids=$(scoped); [ -n "$ids" ] && docker stop -t 10 $ids >/dev/null
  echo "узел $SCOPE «умер»: агент и $(echo "$ids" | grep -c . || true) контейнер(ов) остановлены; CP заметит через 30 с"
  ;;
status)
  systemctl --user is-active dgx-agent-2 2>/dev/null || true
  docker ps -a --filter "label=dgx.scope=$SCOPE" --format '{{.Names}} {{.Status}}'
  ;;
remove)
  systemctl --user stop dgx-agent-2 2>/dev/null || true
  rm -f "$U/dgx-agent-2.service"; systemctl --user daemon-reload
  ids=$(scoped); [ -n "$ids" ] && docker rm -f $ids >/dev/null
  NID=$(node_id)
  [ -n "$NID" ] && curl -s -o /dev/null -w "отзыв узла: HTTP %{http_code}\n" -X DELETE -H "Authorization: Bearer $(token)" "http://127.0.0.1:8080/api/v1/nodes/$NID"
  rm -rf "$STATE"
  echo "OK: $SCOPE удалён"
  ;;
*) echo "usage: $0 up|kill|status|remove"; exit 2 ;;
esac
