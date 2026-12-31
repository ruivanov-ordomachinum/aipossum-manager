#!/usr/bin/env bash
# Свой поисковый сервис для «поиска в интернете» в чате UI: SearXNG в контейнере на Spark, только 127.0.0.1:18888.
# Запуск из ~/dgx-stage1:
#   bash scripts/spark/searxng.sh up       — поднять (или пересоздать) dgx-searxng; проверить JSON API
#   bash scripts/spark/searxng.sh status   — состояние и пробный запрос
#   bash scripts/spark/searxng.sh down     — остановить и удалить контейнер (настройки остаются)
# CP ходит в него по settings.chat_search_url (по умолчанию http://127.0.0.1:18888). Ключей и аккаунтов нет;
# поисковые запросы уходят в публичные поисковики от имени Spark. Без интернета (офлайн-установка) поиск просто
# отвечает ошибкой — остальной чат работает.
set -euo pipefail
D=${DGX_STAGE_DIR:-$HOME/dgx-stage1}
cd "$D"
C=dgx-searxng
# закреплён по digest (проверен на Spark 2026-11-09); обновление — сменить digest осознанно
IMG=${DGX_SEARXNG_IMAGE:-searxng/searxng@sha256:287af61f1a13e86d02974fcde91a3413a9945788de38b61ffbc491d81a19bcc2}
PORT=18888
DIR=data/searxng

probe() {
  curl -s -m 15 "http://127.0.0.1:$PORT/search?q=nvidia+dgx+spark&format=json" |
    python3 -c 'import json,sys; r=json.load(sys.stdin).get("results",[]); print(f"OK: {len(r)} результатов"); [print("  ", x.get("title","")[:80]) for x in r[:3]]' \
    2>/dev/null || echo "нет ответа JSON от $C"
}

up() {
  mkdir -p "$DIR"; chmod 700 "$DIR"
  if [ ! -f "$DIR/settings.yml" ]; then
    (umask 077; cat > "$DIR/settings.yml" <<YML
use_default_settings: true
general:
  instance_name: dgx-search
server:
  secret_key: "$(openssl rand -hex 32)"
  limiter: false
  image_proxy: false
  bind_address: "0.0.0.0"
  port: 8080
search:
  safe_search: 1
  formats: [html, json]
YML
)
  fi
  docker rm -f "$C" >/dev/null 2>&1 || true
  # как в официальном searxng-docker: все capabilities сняты, кроме нужных entrypoint для смены владельца/пользователя
  docker run -d --name "$C" --restart unless-stopped --memory 512m -p "127.0.0.1:$PORT:8080" \
    --security-opt no-new-privileges --cap-drop ALL --cap-add CHOWN --cap-add SETGID --cap-add SETUID \
    --label dgx.managed=searxng -v "$D/$DIR:/etc/searxng" "$IMG" >/dev/null
  for _ in $(seq 30); do curl -s -m 2 -o /dev/null "http://127.0.0.1:$PORT/healthz" && break; sleep 1; done
  status
}

status() {
  docker ps -a --filter "name=^/$C\$" --format '{{.Names}}: {{.Status}} ({{.Image}})'
  probe
}

case "${1:-status}" in
  up) up ;;
  status) status ;;
  down) docker rm -f "$C" >/dev/null && echo "$C удалён (настройки в $DIR остались)" ;;
  *) echo "использование: $0 up|status|down"; exit 2 ;;
esac
