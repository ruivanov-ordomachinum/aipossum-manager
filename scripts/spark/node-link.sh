#!/usr/bin/env bash
# Стенд ~/dgx-stage1 (первый Spark): принять второй Spark по прямому линку (QSFP).
#   bash scripts/spark/node-link.sh on 10.10.10.1   — CP слушает ещё и адрес линка: gRPC агента :18443 и API :8080
#                                                     (сопряжение); перезапуск CP (~5 с), шлюз и модели не трогаются
#   bash scripts/spark/node-link.sh off             — только 127.0.0.1, как раньше
#   bash scripts/spark/node-link.sh status
# Адрес линка ставится заранее (sudo, nmcli/netplan) — см. docs/install.md «Второй узел».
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
case "${1:-status}" in
on)
  A=${2:?usage: node-link.sh on <link address, for example 10.10.10.1>}
  ip -o addr | grep -q " ${A}/" || { echo "FAIL: no interface has the address $A (ip -br addr)"; exit 1; }
  setenv DGX_GRPC_LISTEN "127.0.0.1:18443,$A:18443"
  setenv DGX_CP_LISTEN_EXTRA "$A:8080"
  restart_cp
  echo "OK: the manager listens on $A:18443 (gRPC) and $A:8080 (API); second node: bash install.sh --join $A --code <code from the dashboard>"
  ;;
off)
  setenv DGX_GRPC_LISTEN "127.0.0.1:18443"
  setenv DGX_CP_LISTEN_EXTRA ""
  restart_cp
  echo "OK: the manager listens only on 127.0.0.1"
  ;;
status)
  grep -E '^DGX_(GRPC_LISTEN|CP_LISTEN_EXTRA)=' cp.env || true
  ss -ltnH | awk '{print $4}' | grep -E ':(8080|18443)$' || true
  ;;
*) echo "usage: $0 on <addr>|off|status"; exit 2 ;;
esac
