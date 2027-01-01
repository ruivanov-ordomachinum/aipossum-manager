#!/usr/bin/env bash
# Стенд ~/dgx-stage1: дашборд по HTTPS из локальной сети, без ssh-туннеля.
#   bash scripts/spark/web-https.sh on [0.0.0.0:8443]  — CP слушает ещё и HTTPS (перезапуск CP ~5 с; шлюз и модели
#                                                      не трогаются); http://127.0.0.1:8080 и туннель работают как раньше
#   bash scripts/spark/web-https.sh off
#   bash scripts/spark/web-https.sh status             — адрес, срок и имена сертификата, отпечаток SHA-256
# Сертификат узла data/pki/web.pem подписан локальным корнем дашборда data/pki/web-ca.pem (ограничен частными
# адресами и именем узла; ключи *.key — 0600, не копировать). Сменился адрес — CP перевыпустит leaf, корень тот же.
# Доверие на ПК — к корню (Windows, один раз; без прав администратора, Chrome/Edge):
#   scp -i $env:USERPROFILE\.ssh\id_ed25519 user@192.168.1.10:dgx-stage1/data/pki/web-ca.pem spark-web-ca.pem
#   Import-Certificate -FilePath spark-web-ca.pem -CertStoreLocation Cert:\CurrentUser\Root
set -euo pipefail
D=${DGX_STAGE_DIR:-$HOME/dgx-stage1}
cd "$D"
. scripts/spark/lib.sh
setenv() {   # $1 — ключ, $2 — значение (пусто — удалить строку)
  local tmp; tmp=$(mktemp "$D/cp.env.XXXX")
  grep -v "^$1=" cp.env > "$tmp" || true
  [ -n "$2" ] && echo "$1=$2" >> "$tmp"
  chmod 600 "$tmp" && mv "$tmp" cp.env
}
show() {
  grep -E '^DGX_CP_TLS_(LISTEN|NAMES)=' cp.env || echo "HTTPS is off"
  if [ -f data/pki/web-ca.pem ]; then
    echo "  root certificate (import it on your PC):"
    openssl x509 -in data/pki/web-ca.pem -noout -subject -enddate -fingerprint -sha256 2>/dev/null | sed 's/^/    /'
  fi
  if [ -f data/pki/web.pem ]; then
    openssl x509 -in data/pki/web.pem -noout -enddate -fingerprint -sha256 -ext subjectAltName 2>/dev/null \
      | sed 's/^/  /'
  fi
}
case "${1:-status}" in
on)
  A=${2:-0.0.0.0:8443}
  setenv DGX_CP_TLS_LISTEN "$A"
  restart_cp
  for _ in $(seq 30); do curl -sk -o /dev/null "https://127.0.0.1:${A##*:}/readyz" && break; sleep 1; done
  curl -sk -o /dev/null -w "https://127.0.0.1:${A##*:}/readyz → %{http_code}\n" "https://127.0.0.1:${A##*:}/readyz" || true
  show
  echo "OK: dashboard: https://$(hostname -I | awk '{print $1}'):${A##*:}  (trust the root certificate on your PC, see the top of this script)"
  ;;
off)
  setenv DGX_CP_TLS_LISTEN ""
  restart_cp
  echo "OK: HTTPS is off, the dashboard is only reachable through a tunnel to 127.0.0.1:8080"
  ;;
status) show ;;
*) echo "usage: $0 on [addr:port]|off|status"; exit 2 ;;
esac
