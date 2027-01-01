#!/usr/bin/env bash
# AIPossum Manager for NVIDIA DGX Spark: one command to install and update it on DGX OS, also without internet.
# Run it from the unpacked package as a regular user (not root) who is in the docker group:
#   bash install.sh                         install into ~/dgx (or update what is there)
#   bash install.sh --check                 only check this machine, change nothing
#   bash install.sh --lan                   open the dashboard (HTTPS :8443), ComfyUI/MCP (:8444) and the gateway (:4000,
#                                           unencrypted) to the local network; without it everything listens on 127.0.0.1.
#                                           --no-lan closes it again. An update without these flags keeps the addresses
#   bash install.sh --https off|ADDR:PORT --comfy off|ADDR:PORT --gateway-host ADDR      the same, one by one
#   bash install.sh --dir ~/dgx-test --cp-port 8180 --grpc-port 18543 --https off --gateway-port 0 --no-prometheus \
#                   --suffix -test          a second, test installation next to the working one (own ports, units and
#                                           container labels; one gateway and Prometheus per machine, so off here)
#   bash install.sh --uninstall [--dir …] [--suffix …] [--keep-models]
#                                           stop everything of this installation (units, gateway, its database,
#                                           Prometheus, models); the data stays
#   bash install.sh --uninstall --purge     also delete the data: the folder with keys and backups, docker volumes
#   bash install.sh --link-addr 10.10.10.1  first node: accept the second Spark on the direct link address
#                                           (agent gRPC and the joining API; the rest stays on 127.0.0.1)
#   bash install.sh --join 10.10.10.1 --code XXXX [--bind 10.10.10.2] [--agent-bin PATH]
#                                           second Spark: only the agent, the manager is on the first node (direct link
#                                           address). The code is in the first node's dashboard (Nodes → Add node). Model
#                                           engines listen on --bind (default: this machine's address towards the manager)
#
# Что делает: проверки (arm64, docker без sudo, runtime nvidia, python3 ≥ 3.12 c venv, диск, порты, systemd --user) →
# docker load образов из пакета → копия кода (data/, ключи, состояние агента сохраняются; перед обновлением —
# резервная копия реестра) → venv из колёс пакета (pip --no-index) → cp.env → свой Postgres и master key шлюза
# (генерируются здесь, 0600, на экран не выводятся) → первый admin (пароль в admin.pw, 0600) → юниты systemd --user →
# сопряжение агента → проверка /readyz и узла online. Секреты не печатаются.
# Каждый шаг проверяет свой результат, поэтому прерванную установку достаточно запустить ещё раз.
# Свои настройки CP — в $DIR/cp.local.env: обновление его не трогает (cp.env пишется заново).
set -euo pipefail
PKG=$(cd "$(dirname "$0")" && pwd)
ARGS=("$@")
# в пакете — scripts/ рядом; при запуске из исходников или установленного каталога — сам каталог scripts/
for f in "$PKG/scripts/envfile.sh" "$PKG/envfile.sh"; do [ -f "$f" ] && . "$f" && break; done
DIR=$HOME/dgx
# пусто — «не задано флагом»: при обновлении берётся прежнее значение, при новой установке — умолчание
CP_PORT=""; GRPC_PORT=""; HTTPS=""; COMFY=""; GW_HOST=""; GW_PORT=""; PROM=""; LAN=""
PURGE=0; YES=0; KEEP_MODELS=0
SUFFIX=""
NODE=$(hostname -s)
MODE=install
JOIN=""; CODE=""; BIND=""; AGENT_BIN=""; LINK=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dir) DIR=$2; shift ;;
    --cp-port) CP_PORT=$2; shift ;;
    --grpc-port) GRPC_PORT=$2; shift ;;
    --gateway-port) GW_PORT=$2; shift ;;
    --gateway-host) GW_HOST=$2; shift ;;
    --lan) LAN=1 ;;
    --no-lan) LAN=0 ;;
    --comfy) COMFY=$2; shift ;;
    --prometheus) PROM=1 ;;
    --no-prometheus) PROM=0 ;;
    --suffix) SUFFIX=$2; shift ;;
    --node-name) NODE=$2; shift ;;
    --check) MODE=check ;;
    --join) JOIN=$2; MODE="join"; shift ;;
    --code) CODE=$2; shift ;;
    --bind) BIND=$2; shift ;;
    --agent-bin) AGENT_BIN=$2; shift ;;
    --link-addr) LINK=$2; shift ;;
    --https) HTTPS=$2; shift ;;
    --uninstall) MODE=uninstall ;;
    --purge) PURGE=1 ;;
    --yes) YES=1 ;;
    --keep-models) KEEP_MODELS=1 ;;
    -h|--help) sed -n '2,/^# Что делает/p' "$0" | sed '$d'; exit 0 ;;
    *) echo "unknown argument: $1 (--help)"; exit 2 ;;
  esac
  shift
done
DIR=$(realpath -m "$DIR")
USER=${USER:-$(id -un)}
U=$HOME/.config/systemd/user
CPU=dgx-cp$SUFFIX
AGU=dgx-agent$SUFFIX
SCOPE=${SUFFIX#-}
FAILS=0
ok() { echo "  ✓ $*"; }
warn() { echo "  ! $*"; }
fail() { echo "  ✗ $*"; FAILS=$((FAILS + 1)); }
# docker из systemd --user: у сервисов группы менеджера user@UID на момент его старта. Если $USER добавили в группу
# docker позже (или вошли через newgrp), shell docker видит, а агент — нет (permission denied … docker.sock).
# драйвер NVIDIA: после обновления ядра без пакета linux-modules-nvidia-…-$(uname -r) docker info по-прежнему
# показывает CDI nvidia, а любой контейнер с GPU падает «nvml error: driver not loaded» (2026-12-04, gx10-0c2d)
gpu_driver() {
  if nvidia-smi -L >/dev/null 2>&1; then ok "NVIDIA driver ($(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -1))"
  else fail "nvidia-smi does not see the GPU: no driver module for kernel $(uname -r). Run sudo apt install linux-modules-nvidia-580-open-$(uname -r) (or boot the previous kernel), then nvidia-smi"; fi
}
svc_docker() {
  systemctl --user show-environment >/dev/null 2>&1 || return 0
  if systemd-run --user --wait --quiet --collect docker info >/dev/null 2>&1; then ok "docker is available to systemd --user services"
  else fail "systemd --user services cannot reach docker (the docker group was added after user@$(id -u) started): sudo usermod -aG docker $USER, then sudo reboot (or sudo systemctl restart user@$(id -u)) and try again"; fi
}
step() { echo; echo "== $*"; }
# ── чей каталог ──
# rm -rf и chmod 700 ниже — только в своём каталоге: новом, пустом или с признаком нашей установки
MARK=$DIR/.aipossum-install
is_ours() { [ -f "$MARK" ] || env_has "$DIR/cp.env" DGX_DATA_DIR || [ -f "$DIR/agent-state/agent.json" ]; }
check_dir() {
  case "$DIR" in
    /|"$HOME"|"$PKG") echo "FAIL: --dir $DIR: a separate folder is needed (for example ~/dgx)"; exit 2 ;;
  esac
  [ -e "$DIR" ] || return 0
  is_ours && return 0
  [ -d "$DIR" ] && [ -z "$(ls -A "$DIR")" ] && return 0
  echo "FAIL: $DIR is not empty and is not a manager installation; nothing was changed. Choose another --dir."
  echo "      If an installation of an old version (before 0.4.0) was interrupted here, remove the folder and try again."
  exit 2
}
# ── чей контейнер ── → none | ours | foreign. Имена dgx-gateway, dgx-gateway-db и dgx-prometheus — одни на узел,
# поэтому сверяем каталог: у шлюза и Prometheus он виден в монтированиях, у БД — в метке dgx.dir (с 0.4.0).
owner_of() {
  local i; i=$(docker inspect -f '{{index .Config.Labels "dgx.dir"}}|{{range .Mounts}}{{.Source}}|{{end}}' "$1" 2>/dev/null) || { echo none; return; }
  case "|$i" in *"|$DIR|"*|*"|$DIR/"*) echo ours; return ;; esac
  # БД, созданная до 0.4.0, — без метки: наша, если пароль к ней лежит у нас, а шлюз не чужой
  if [ "$1" = dgx-gateway-db ] && [ -f "$DIR/data/gateway/db.env" ] && [ "$(owner_of dgx-gateway)" != foreign ]; then
    case "$i" in "|"*|"<no value>|"*) echo ours; return ;; esac
  fi
  echo foreign
}
port_busy() { { ss -ltnH 2>/dev/null || true; } | awk -v p="[:.]$1\$" '$4 ~ p {f=1} END {exit !f}'; }

if [ "$MODE" = uninstall ]; then
  wd=$(sed -n 's/^WorkingDirectory=//p' "$U/$CPU.service" "$U/$AGU.service" 2>/dev/null | head -1 || true)
  if [ -n "$wd" ] && [ "$wd" != "$DIR" ]; then
    echo "FAIL: units $CPU/$AGU belong to $wd, not to $DIR; nothing was changed. Try again with --dir $wd${SUFFIX:+ --suffix $SUFFIX}"
    exit 2
  fi
  if [ "$PURGE" = 1 ]; then
    { is_ours && [ "$DIR" != "$HOME" ] && [ "$DIR" != / ]; } || { echo "FAIL: there is no manager installation in $DIR, nothing to remove"; exit 2; }
    echo "This will be deleted for good: $DIR ($(du -sh "$DIR" 2>/dev/null | cut -f1)) with the database, keys, users and"
    echo "backups, and the docker volumes of this installation (gateway database with client keys, metrics)."
    if [ "$YES" != 1 ]; then
      [ -t 0 ] || { echo "Confirm with --yes"; exit 2; }
      read -r -p "Type yes to delete: " a; [ "$a" = yes ] || { echo "cancelled"; exit 1; }
    fi
  fi
  cp_port=$(sed -n 's/.*dgx-cp serve .*--port \([0-9]*\).*/\1/p' "$U/$CPU.service" 2>/dev/null || true)
  systemctl --user disable --now "$AGU" "$CPU" 2>/dev/null || true
  systemctl --user disable --now "dgx-update$SUFFIX" 2>/dev/null || true      # прерванное обновление кнопкой
  rm -f "$U/$CPU.service" "$U/$AGU.service" "$U/dgx-update$SUFFIX.service"
  systemctl --user daemon-reload || true
  ok "units $CPU, $AGU removed"
  VOLS=$(env_get "$MARK" volumes); left=""
  if docker info >/dev/null 2>&1; then
    # владельцев определяем до удаления: БД без метки узнаётся по шлюзу
    mine=""
    for c in dgx-gateway dgx-gateway-db dgx-prometheus dgx-searxng; do
      case "$(owner_of $c)" in
        ours) mine="$mine $c" ;;
        foreign) left="$left\n  container $c belongs to another installation, left alone" ;;
      esac
    done
    for c in $mine; do
      docker stop -t 30 "$c" >/dev/null 2>&1 || true
      if docker rm -f "$c" >/dev/null; then ok "container $c stopped and removed"; else fail "could not remove container $c"; fi
      case "$c" in dgx-gateway-db) v=dgx-gateway-pg ;; dgx-prometheus) v=dgx-prometheus-data ;; *) v="" ;; esac
      case " $VOLS " in *" $v "*) ;; *) VOLS="$VOLS $v" ;; esac
    done
    # модели этого агента: метка dgx.scope = суффикс (без суффикса метки нет)
    models=$(docker ps -a --filter label=dgx.managed=1 --format '{{.Names}}|{{.Label "dgx.scope"}}' | awk -F'|' -v s="$SCOPE" '$2==s{print $1}')
    for c in $models; do
      if [ "$KEEP_MODELS" = 1 ]; then left="$left\n  model $c is running; to stop it: docker rm -f $c"
      elif docker rm -f "$c" >/dev/null; then ok "model $c stopped"
      else fail "could not stop $c"; fi
    done
  else
    fail "docker is not available: containers of the gateway, database, Prometheus and models were not checked"
  fi
  VOLS=$(echo $VOLS)
  if [ "$PURGE" = 1 ]; then
    for v in $VOLS; do
      docker volume inspect "$v" >/dev/null 2>&1 || continue
      if docker volume rm "$v" >/dev/null; then ok "volume $v removed"; else fail "could not remove volume $v"; fi
    done
    if rm -rf "$DIR"; then ok "$DIR removed"; else fail "$DIR was not removed completely, files of another user are left: sudo rm -rf $DIR"; fi
  elif [ -d "$DIR" ] && is_ours; then
    # после удаления контейнеров чьи это тома уже не узнать — запоминаем для --purge
    case "$mine" in *searxng*) left="$left\n  settings of the chat search; to bring it back: bash $DIR/scripts/spark/searxng.sh up" ;; esac
    [ -n "$cp_port" ] || cp_port=$(env_get "$MARK" cp_port)
    printf 'state=uninstalled\ncp_port=%s\nvolumes=%s\n' "$cp_port" "$VOLS" > "$MARK"
    left="$left\n  $DIR: database, keys, backups (running install.sh again continues with them)"
    for v in $VOLS; do left="$left\n  docker volume $v"; done
    left="$left\n  to delete this too: bash install.sh --uninstall --purge --dir $DIR${SUFFIX:+ --suffix $SUFFIX}"
  fi
  left="$left\n  model weights and docker images (docker images)"
  [ -f /etc/polkit-1/rules.d/50-dgx-network.rules ] && left="$left\n  the right to change the network; to remove it: scripts/network-admin.sh off (sudo)"
  echo; echo "Left on this machine:"; printf '%b\n' "${left#\\n}"
  [ "$FAILS" = 0 ] || { echo; echo "FAIL: not everything was removed, errors above: $FAILS"; exit 1; }
  echo; echo "OK: installation $DIR is stopped"
  exit 0
fi

check_dir

if [ "$MODE" = join ]; then
  # ── второй узел: только агент ─────────────────────────────────────────────────────────────────────────────
  STATE=$DIR/agent-state; CP_PORT=${CP_PORT:-8080}; GRPC_PORT=${GRPC_PORT:-18443}
  [ -n "$CODE" ] || [ -f "$STATE/agent.json" ] || { echo "--code is required (first node's dashboard: Nodes → Add node)"; exit 2; }
  step "node checks (agent → manager $JOIN)"
  [ -f "$DIR/cp.env" ] && fail "$DIR holds a separate manager (cp.env); first run bash install.sh --uninstall --dir $DIR"
  if [ -f "$U/$CPU.service" ]; then
    fail "this machine has its own manager ($U/$CPU.service, $(sed -n 's/^WorkingDirectory=//p' "$U/$CPU.service")); first run bash install.sh --uninstall --dir <that folder>"
  fi
  docker info >/dev/null 2>&1 && ok "docker works without sudo" || fail "docker is not available to $USER"
  svc_docker
  gpu_driver
  docker info 2>/dev/null | grep -i nvidia >/dev/null && ok "GPU in docker (nvidia runtime or CDI nvidia.com/gpu)" \
    || warn "docker does not see the GPU (no nvidia runtime, no CDI); check with: docker run --rm --gpus all ubuntu nvidia-smi"
  systemctl --user show-environment >/dev/null 2>&1 && ok "systemd --user" || fail "systemd --user is not available"
  [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" = yes ] && ok "linger" \
    || warn "linger is off: sudo loginctl enable-linger $USER"
  [ -n "$BIND" ] || BIND=$(ip -o route get "$JOIN" 2>/dev/null | sed -n 's/.* src \([^ ]*\).*/\1/p')
  [ -n "$BIND" ] && ok "model engines will listen on $BIND" || fail "cannot find this machine's address towards $JOIN, pass --bind"
  ip -o addr 2>/dev/null | grep " ${BIND}/" >/dev/null && ok "$BIND is on an interface" || fail "no interface of this machine has the address $BIND"
  timeout 3 bash -c "</dev/tcp/$JOIN/$GRPC_PORT" 2>/dev/null && ok "manager gRPC $JOIN:$GRPC_PORT answers" \
    || fail "$JOIN:$GRPC_PORT does not answer; on the first node DGX_GRPC_LISTEN must include $JOIN:$GRPC_PORT"
  if [ ! -f "$STATE/agent.json" ] || [ -n "$CODE" ]; then
    curl -sf --max-time 3 "http://$JOIN:$CP_PORT/healthz" >/dev/null && ok "manager API $JOIN:$CP_PORT answers (joining)" \
      || fail "$JOIN:$CP_PORT does not answer; the first node needs DGX_CP_LISTEN_EXTRA=$JOIN:$CP_PORT"
  fi
  # -f, не -x: после scp с Windows бит исполнения теряется, install -m 755 его вернёт
  [ -n "$AGENT_BIN" ] || for c in "$PKG/agent/dgx-agent" "$PKG/agent/dist/dgx-agent"; do [ -f "$c" ] && AGENT_BIN=$c && break; done
  [ -f "${AGENT_BIN:-/nonexistent}" ] && ok "agent: $AGENT_BIN" || fail "no agent binary, pass --agent-bin (from the first node: ~/dgx-stage1/agent/dist/dgx-agent)"
  [ "$FAILS" = 0 ] || { echo; echo "FAIL: checks failed: $FAILS"; exit 1; }
  step "agent in $DIR"
  mkdir -p "$DIR/agent/dist" && chmod 700 "$DIR" && echo "state=agent" > "$MARK"
  systemctl --user stop "$AGU" 2>/dev/null || true
  install -m 755 "$AGENT_BIN" "$DIR/agent/dist/dgx-agent.new" && mv "$DIR/agent/dist/dgx-agent.new" "$DIR/agent/dist/dgx-agent"
  if [ ! -f "$STATE/agent.json" ]; then
    "$DIR/agent/dist/dgx-agent" join --state-dir "$STATE" --cp "http://$JOIN:$CP_PORT" --grpc "$JOIN:$GRPC_PORT" \
      --code "$CODE"
  elif [ -n "$CODE" ]; then
    # «Переподключить» в UI: тот же узел, новый код (leaf истёк, пока агент был выключен); прежнее состояние — в копию
    cp -a "$STATE" "$STATE.before-repair-$(date -u +%Y%m%d-%H%M%S)"
    "$DIR/agent/dist/dgx-agent" join --force --state-dir "$STATE" --cp "http://$JOIN:$CP_PORT" --grpc "$JOIN:$GRPC_PORT" \
      --code "$CODE"
    ok "node joined again (the manager keeps it as the same node)"
  else ok "node is already joined ($STATE), only the agent is updated"; fi
  mkdir -p "$U"
  cat > "$U/$AGU.service" <<UNIT
[Unit]
Description=AIPossum Manager agent (second node, manager $JOIN)
After=network-online.target

[Service]
WorkingDirectory=$DIR
Environment=DGX_AGENT_SCOPE=$SCOPE
Environment=DGX_AGENT_BIND=$BIND
ExecStart=$DIR/agent/dist/dgx-agent run --state-dir $STATE
Restart=always
RestartSec=5
RestartPreventExitStatus=3

[Install]
WantedBy=default.target
UNIT
  systemctl --user daemon-reload
  systemctl --user enable --now "$AGU" >/dev/null 2>&1
  systemctl --user restart "$AGU"
  sleep 5
  systemctl --user is-active -q "$AGU" && ok "$AGU is running" || { echo "FAIL: journalctl --user -u $AGU -n 30"; exit 1; }
  echo
  echo "OK: the agent is running, manager $JOIN. Check the node in the first Spark's dashboard (Nodes: online); log: journalctl --user -u $AGU"
  exit 0
fi

UPGRADE=0
[ -f "$DIR/cp.env" ] && UPGRADE=1
RESUME=0
[ "$(env_get "$MARK" state)" = installing ] && RESUME=1

# ── параметры: флаг → прежняя установка → умолчание ─────────────────────────────────────────────────────────
OLD=$DIR/cp.env; LOCAL=$DIR/cp.local.env
OLD_PORTS=" "; OLD_TLS=""; OLD_GW_HOST=""; old_cp=""; old_grpc=""
if [ "$UPGRADE" = 1 ]; then
  old_cp=$(sed -n 's/.*dgx-cp serve .*--port \([0-9]*\).*/\1/p' "$U/$CPU.service" 2>/dev/null || true)
  old_grpc=$(env_get "$OLD" DGX_GRPC_LISTEN | sed -n 's/^127\.0\.0\.1:\([0-9]*\).*/\1/p')
  [ -n "$old_cp" ] || old_cp=$(env_get "$MARK" cp_port)      # после --uninstall юнита уже нет
  CP_PORT=${CP_PORT:-$old_cp}; GRPC_PORT=${GRPC_PORT:-$old_grpc}
  [ -n "$PROM" ] || { if env_has "$OLD" DGX_PROMETHEUS_IMAGE; then PROM=1; else PROM=0; fi; }
  [ -n "$LINK" ] || LINK=$(env_get "$OLD" DGX_CP_LISTEN_EXTRA | sed -n 's/^\(.*\):[0-9]*$/\1/p')
  OLD_TLS=$(env_get "$OLD" DGX_CP_TLS_LISTEN)
  [ -n "$COMFY" ] || COMFY=$(env_get "$OLD" DGX_COMFY_LISTEN)
  # до 0.4.0 адрес шлюза в cp.env не писался, а CP по умолчанию слушал 0.0.0.0: клиенты в сети на это рассчитывают
  OLD_GW_HOST=$(env_get "$OLD" DGX_GATEWAY_HOST)
  [ -n "$OLD_GW_HOST" ] || ! env_has "$OLD" DGX_GATEWAY_IMAGE || OLD_GW_HOST=0.0.0.0
  # порты, которые заняты нами же (числа после «:» в cp.env, порт из юнита, служебные)
  OLD_PORTS=" $(sed -n 's/^DGX_[A-Z_]*\(LISTEN\|LISTEN_EXTRA\|URL\)=//p' "$OLD" "$LOCAL" 2>/dev/null | grep -oE ':[0-9]+' | tr -d : | tr '\n' ' ' || true)"
  OLD_PORTS="$OLD_PORTS$old_cp $(env_get "$OLD" DGX_GATEWAY_PORT) 8444 9090 9091 15432 "
fi
CP_PORT=${CP_PORT:-8080}; GRPC_PORT=${GRPC_PORT:-18443}; PROM=${PROM:-1}
GW_FLAG=$GW_PORT; GW_PORT=${GW_PORT:-4000}
if [ -z "$HTTPS" ]; then
  p=${OLD_TLS##*:}; p=${p:-8443}
  case "$LAN" in
    1) HTTPS=0.0.0.0:$p ;;
    0) if [ "$UPGRADE" = 1 ] && [ -z "${OLD_TLS:-}" ]; then HTTPS=off; else HTTPS=127.0.0.1:$p; fi ;;
    *) if [ "$UPGRADE" = 1 ]; then HTTPS=${OLD_TLS:-off}; else HTTPS=127.0.0.1:$p; fi ;;
  esac
fi
if [ -z "$GW_HOST" ]; then
  case "$LAN" in 1) GW_HOST=0.0.0.0 ;; 0) GW_HOST=127.0.0.1 ;; *) GW_HOST=${OLD_GW_HOST:-127.0.0.1} ;; esac
fi
# --lan / --no-lan относятся и к ComfyUI: отдельный адрес из прежней установки уступает флагу
[ -z "$LAN" ] || case "$COMFY" in ""|off) ;; *) COMFY=${HTTPS%:*}:${COMFY##*:} ;; esac
comfy_addr() {
  case "$COMFY" in off) ;; "") [ "$HTTPS" = off ] || echo "${HTTPS%:*}:8444" ;; *) echo "$COMFY" ;; esac
}
# что и где будет слушать: «адрес:порт|назначение»; значения из cp.local.env сильнее
listeners() {
  local v
  echo "127.0.0.1:$CP_PORT|dashboard and API over HTTP"
  [ -z "$LINK" ] || { echo "$LINK:$CP_PORT|API for joining the second node (HTTP)"; echo "$LINK:$GRPC_PORT|agent channel of the second node (mTLS)"; }
  echo "127.0.0.1:$GRPC_PORT|agent channel (mTLS)"
  v=$HTTPS; env_has "$LOCAL" DGX_CP_TLS_LISTEN && v=$(env_get "$LOCAL" DGX_CP_TLS_LISTEN)
  case "$v" in ""|off) ;; *) echo "$v|dashboard over HTTPS" ;; esac
  v=$(comfy_addr); env_has "$LOCAL" DGX_COMFY_LISTEN && v=$(env_get "$LOCAL" DGX_COMFY_LISTEN)
  case "$v" in ""|off|0|no) ;; *) echo "$v|ComfyUI and MCP (HTTPS)" ;; esac
  if [ "$GW_PORT" != 0 ]; then
    v=$GW_HOST; env_has "$LOCAL" DGX_GATEWAY_HOST && v=$(env_get "$LOCAL" DGX_GATEWAY_HOST)
    echo "$v:$GW_PORT|model gateway (HTTP: client keys travel unencrypted)"
    echo "127.0.0.1:15432|gateway database"
  fi
  [ "$PROM" = 1 ] && { echo "127.0.0.1:9090|Prometheus"; echo "127.0.0.1:9091|manager metrics"; } || true
}

step "node checks"
{ [ "$(id -u)" != 0 ] || [ "${DGX_ALLOW_ROOT:-}" = 1 ]; } && ok "user $USER" || fail "run this as a regular user, not as root"
[ "$(uname -m)" = aarch64 ] && ok "arm64" || warn "architecture is $(uname -m), the package is built for arm64 (DGX Spark)"
if docker info >/dev/null 2>&1; then
  ok "docker works without sudo"
  svc_docker
  gpu_driver
  docker info 2>/dev/null | grep -i nvidia >/dev/null && ok "GPU in docker (nvidia runtime or CDI nvidia.com/gpu)" \
    || warn "docker does not see the GPU (no nvidia runtime, no CDI); check with: docker run --rm --gpus all ubuntu nvidia-smi"
else
  fail "docker is not available to $USER: sudo usermod -aG docker $USER, then log in again"
fi
if command -v python3 >/dev/null && python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
  python3 -c 'import venv, ensurepip' 2>/dev/null && ok "python $(python3 -V | cut -d' ' -f2) with venv" \
    || fail "the venv module is missing: sudo apt install python3-venv"
else
  fail "python3 ≥ 3.12 is required"
fi
up=$DIR; while [ ! -d "$up" ]; do up=$(dirname "$up"); done      # --check ничего не создаёт
free_gb=$(df -BG --output=avail "$up" | tail -1 | tr -dc 0-9)
[ "${free_gb:-0}" -ge 10 ] && ok "${free_gb} GB free" || fail "${free_gb} GB free, at least 10 GB is needed (model weights not included)"
while IFS='|' read -r a what; do
  p=${a##*:}
  if ! port_busy "$p"; then ok "port $p is free ($what)"
  else case "$OLD_PORTS" in
    *" $p "*) ok "port $p is in use by this installation ($what)" ;;
    *) fail "port $p is in use by something else, needed for: $what" ;;
  esac; fi
done < <(listeners | sort -t'|' -k2 | awk -F'|' '{n=split($1,x,":"); if(!s[x[n]]++) print}')
if docker info >/dev/null 2>&1; then
  for c in $([ "$GW_PORT" != 0 ] && echo dgx-gateway dgx-gateway-db) $([ "$PROM" = 1 ] && echo dgx-prometheus); do
    [ "$(owner_of "$c")" != foreign ] || fail "container $c belongs to another installation on this machine (to install next to it: --gateway-port 0 --no-prometheus)"
  done
fi
# флаг не подействует, если то же задано в cp.local.env — лучше сказать сразу
for x in "$LAN:DGX_CP_TLS_LISTEN" "$LAN:DGX_GATEWAY_HOST" "$LAN:DGX_COMFY_LISTEN"; do
  [ -n "${x%%:*}" ] && env_has "$LOCAL" "${x#*:}" && fail "${x#*:} is set in $LOCAL and overrides --lan/--no-lan; remove that line there" || true
done
systemctl --user show-environment >/dev/null 2>&1 && ok "systemd --user" || fail "systemd --user is not available"
if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" = yes ]; then ok "linger is on (starts at boot)"
else warn "linger is off: services do not start after a reboot until you log in: sudo loginctl enable-linger $USER"; fi
if [ -f "$PKG/SHA256SUMS" ]; then
  (cd "$PKG" && sha256sum -c --quiet SHA256SUMS) && ok "package integrity" || fail "SHA256SUMS do not match, the package is damaged"
else warn "the package has no SHA256SUMS, integrity was not checked"; fi
if [ "$UPGRADE" = 1 ]; then
  if [ "$RESUME" = 1 ]; then echo "  → the last installation in $DIR was interrupted, continuing from there"
  else echo "  → $DIR is already installed, this will be an update (data and addresses are kept)"; fi
  [ "$RESUME" = 1 ] || [ -f "$U/$CPU.service" ] || [ "$(env_get "$MARK" state)" = uninstalled ] \
    || warn "unit $CPU is missing; was $DIR installed with another --suffix? ($(ls "$U" 2>/dev/null | sed -n 's/^\(dgx-cp[^.]*\)\.service$/\1/p' | paste -sd, -))"
  [ -z "$old_cp" ] || [ "$old_cp" = "$CP_PORT" ] || warn "the manager was on port $old_cp, now --cp-port is $CP_PORT: the old address will stop working for browsers and scripts"
  [ -z "$old_grpc" ] || [ "$old_grpc" = "$GRPC_PORT" ] || warn "gRPC was on port $old_grpc, now $GRPC_PORT: the agent will have to join again"
  od=$(env_get "$OLD" DGX_DATA_DIR)
  [ -z "$od" ] || [ "$od" = "$DIR/data" ] || [ ! -d "$od" ] || fail "DGX_DATA_DIR in cp.env is $od, but the installer works with $DIR/data: move the data or pass --dir"
  # старый stage-deploy.sh собирал UI и агент в контейнере от root: rm -rf ниже упал бы уже с остановленным CP
  alien=$(cd "$DIR" && find cp db scripts docker ui/dist agent/dist .venv ! -user "$(id -u)" -print -quit 2>/dev/null || true)
  [ -z "$alien" ] || fail "$DIR has files of another user ($alien): sudo chown -R $USER: $DIR/ui $DIR/agent $DIR/cp"
  NODEPEM=$DIR/agent-state/node.pem
  if [ -f "$NODEPEM" ] && command -v openssl >/dev/null; then
    openssl x509 -checkend 0 -noout -in "$NODEPEM" >/dev/null 2>&1 \
      || warn "the agent certificate has expired ($(openssl x509 -enddate -noout -in "$NODEPEM" | cut -d= -f2)); after the update use Nodes → Reconnect, or delete $DIR/agent-state and run install.sh again"
  fi
fi
[ "$FAILS" = 0 ] || { echo; echo "FAIL: checks failed: $FAILS. Fix them and try again"; exit 1; }
[ "$MODE" = check ] && { echo; echo "OK: this machine is ready for the installation"; exit 0; }

# ── обновление работающей установки: с копией прежней версии и возвратом, если новая не заработает ──
# Этим занят update_runner.py (тот же, что у кнопки «Обновить»): он запускает этот install.sh ещё раз с DGX_READY_WAIT_S.
RUNNER=$PKG/cp/dgx_cp/update_runner.py
if [ "$UPGRADE" = 1 ] && [ "$RESUME" = 0 ] && [ -z "${DGX_READY_WAIT_S+x}" ] && [ -f "$RUNNER" ] && [ -n "$old_cp" ] \
    && curl -sf --max-time 5 "http://127.0.0.1:$old_cp/healthz" >/dev/null; then
  systemctl --user is-active -q "dgx-update$SUFFIX" && { echo "FAIL: an update started from the dashboard is running, wait for it to finish"; exit 1; }
  (umask 077; mkdir -p "$DIR/data/updates")
  python3 - "$DIR" "$PKG" "$SUFFIX" "$CP_PORT" "$USER" ${ARGS[@]+"${ARGS[@]}"} <<'PY'
import json, os, sys, time
d, pkg, suffix, port, user, *args = sys.argv[1:]
new = open(f"{pkg}/VERSION", encoding="utf-8").read().split()[0]
old = open(f"{d}/VERSION", encoding="utf-8").read().split()[0] if os.path.exists(f"{d}/VERSION") else None
st = {"phase": "starting", "from": old, "to": new, "by": user, "source": "console", "started_at_ms": int(time.time() * 1000),
      "restart_gateway": True, "suffix": suffix, "port": int(port), "package": pkg, "args": args, "console": True}
tmp = f"{d}/data/updates/state.json.tmp"
with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
    json.dump(st, f, ensure_ascii=False)
os.replace(tmp, f"{d}/data/updates/state.json")
PY
  cp "$RUNNER" "$DIR/data/updates/runner.py"
  exec python3 -I "$DIR/data/updates/runner.py" "$DIR"
fi

step "service images"
# в пакете без образов вместо файла «-», а четвёртым полем — откуда скачать (с дайджестом). Ненужное не качаем:
# прежний шлюз при обновлении остаётся на своём образе
unneeded() { case "$1" in
  gateway|gateway-db) [ "$GW_PORT" = 0 ] || { [ "$UPGRADE" = 1 ] && env_has "$OLD" DGX_GATEWAY_IMAGE; } ;;
  prometheus) [ "$PROM" != 1 ] ;;
  *) false ;; esac; }
if [ -f "$PKG/images/manifest" ]; then
  while read -r role img file from; do
    if docker image inspect "$img" >/dev/null 2>&1; then ok "$role: $img is already here"
    elif [ "$file" = - ] && unneeded "$role"; then :
    elif [ "$file" = - ]; then
      echo "   $role: downloading $img"
      docker pull -q "$from" </dev/null >/dev/null && docker tag "$from" "$img" && ok "$role: $img downloaded" \
        || { echo "FAIL: image $from was not downloaded (network? docker info); try again or use the package with images"; exit 1; }
    elif docker load -q -i "$PKG/images/$file" >/dev/null && docker image inspect "$img" >/dev/null 2>&1; then ok "$role: $img loaded"
    else echo "FAIL: image $img was not loaded from images/$file (disk space? docker info); fix it and try again"; exit 1; fi
  done < "$PKG/images/manifest"
else warn "the package has no images, they will be downloaded from the registry on first use"; fi
img_of() { [ -f "$PKG/images/manifest" ] && awk -v r="$1" '$1==r{print $2; exit}' "$PKG/images/manifest" || true; }

step "program files"
mkdir -p "$DIR" && chmod 700 "$DIR"
# до конца первой установки — installing: повторный запуск продолжит её
VOLS=$(env_get "$MARK" volumes)
mark() { printf 'state=%s\ncp_port=%s\nvolumes=%s\n' "$1" "$CP_PORT" "$VOLS" > "$MARK"; }
if [ "$UPGRADE" = 1 ] && [ "$RESUME" = 0 ]; then mark installed; else mark installing; fi
if [ "$UPGRADE" = 1 ]; then
  systemctl --user stop "$AGU" "$CPU" 2>/dev/null || true
  if [ -f "$DIR/data/registry.sqlite" ]; then
    mkdir -p "$DIR/data/backups"
    # имя и место копии знает update_runner.py: по ней он возвращает реестр прежней версии
    b=$DIR/data/backups/pre-upgrade-$(date -u +%Y%m%d-%H%M%S).sqlite
    python3 -c 'import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d)' \
      "$DIR/data/registry.sqlite" "$b" && chmod 600 "$b" && ok "database backup: $b"
    cp -p "$DIR/cp.env" "${b%.sqlite}.cp.env" && chmod 600 "${b%.sqlite}.cp.env"
  fi
fi
# стенд из исходников (stage-deploy.sh) мог хранить состояние агента в agent/ — узел тот же, сопряжение не нужно
if [ ! -f "$DIR/agent-state/agent.json" ] && [ -f "$DIR/agent/agent.json" ]; then
  mkdir -p "$DIR/agent-state" && chmod 700 "$DIR/agent-state"
  cp -p "$DIR/agent/node.pem" "$DIR/agent/ca.crt" "$DIR/agent/agent.json" "$DIR/agent-state/"
  ok "agent state moved to agent-state"
fi
rm -rf "$DIR/cp" "$DIR/db" "$DIR/scripts" "$DIR/docker" "$DIR/ui/dist" "$DIR/agent/dist"
cp -a "$PKG/cp" "$PKG/db" "$PKG/scripts" "$PKG/docker" "$PKG/openapi.yaml" "$PKG/VERSION" "$DIR"/
mkdir -p "$DIR/ui" "$DIR/agent/dist" "$DIR/data"
cp -a "$PKG/ui/dist" "$DIR/ui/"
install -m 755 "$PKG/agent/dgx-agent" "$DIR/agent/dist/dgx-agent"
ok "version $(cut -d' ' -f1,2 "$DIR/VERSION")"

step "manager (from the package, offline)"
# прерванное создание venv оставляет python без pip
"$DIR/.venv/bin/python" -m pip --version >/dev/null 2>&1 || { rm -rf "$DIR/.venv"; python3 -m venv "$DIR/.venv"; }
"$DIR/.venv/bin/pip" install -q --no-index --find-links "$PKG/wheels" --upgrade pip 2>/dev/null || true   # свежий pip из пакета (у старого — CVE)
"$DIR/.venv/bin/pip" install -q --no-index --find-links "$PKG/wheels" --upgrade dgx-cp
# версия dgx-cp между сборками одна — без переустановки pip оставил бы старый код CP при новом UI/агенте
"$DIR/.venv/bin/pip" install -q --no-index --find-links "$PKG/wheels" --force-reinstall --no-deps dgx-cp
ok "$("$DIR/.venv/bin/pip" show dgx-cp | sed -n 's/^Version: /dgx-cp /p')"

step "configuration"
GW_IMG=$(img_of gateway); PROM_IMG=$(img_of prometheus); PG_IMG=$(img_of gateway-db)
if [ "$UPGRADE" = 1 ]; then
  # прежний образ и порт шлюза сохраняем: обновление не должно менять шлюз, на котором сидят клиенты
  OLD_GW_IMG=$(env_get "$OLD" DGX_GATEWAY_IMAGE)
  if [ -n "$OLD_GW_IMG" ]; then
    GW_IMG=$OLD_GW_IMG; GW_PORT=$(env_get "$OLD" DGX_GATEWAY_PORT); GW_PORT=${GW_PORT:-4000}
    [ -z "$GW_FLAG" ] || [ "$GW_FLAG" = "$GW_PORT" ] || warn "--gateway-port $GW_FLAG was not applied: the gateway already runs on :$GW_PORT and has clients"
  elif [ -n "$GW_IMG" ] && [ "$GW_PORT" != 0 ] && ! port_busy "$GW_PORT"; then
    ok "the previous installation had no gateway, turning it on: $GW_IMG on $GW_HOST:$GW_PORT"
  else GW_PORT=0; fi
  moved=$(env_carry "$DIR" "DGX_DATA_DIR DGX_MIGRATIONS_DIR DGX_UI_DIR DGX_COOKIE_SECURE DGX_GRPC_LISTEN DGX_CP_LISTEN_EXTRA \
DGX_CP_TLS_LISTEN DGX_COMFY_LISTEN DGX_PROMETHEUS_IMAGE DGX_PROMETHEUS_URL DGX_GATEWAY_IMAGE DGX_GATEWAY_PORT \
DGX_GATEWAY_HOST DGX_LITELLM_URL $(env_has "$OLD" DGX_METRICS_LISTEN && [ -z "$(env_get "$OLD" DGX_METRICS_LISTEN)" ] && echo DGX_METRICS_LISTEN)")
  [ -z "$moved" ] || ok "settings added by hand moved to cp.local.env: $(echo $moved)"
fi
[ -n "$GW_IMG" ] || GW_PORT=0
COOKIE=$(env_get "$OLD" DGX_COOKIE_SECURE)
(umask 077; {
  echo "DGX_DATA_DIR=$DIR/data"
  echo "DGX_MIGRATIONS_DIR=$DIR/db/migrations"
  echo "DGX_UI_DIR=$DIR/ui/dist"
  echo "DGX_COOKIE_SECURE=${COOKIE:-0}"
  if [ -n "$LINK" ]; then
    echo "DGX_GRPC_LISTEN=127.0.0.1:$GRPC_PORT,$LINK:$GRPC_PORT"
    echo "DGX_CP_LISTEN_EXTRA=$LINK:$CP_PORT"
  else
    echo "DGX_GRPC_LISTEN=127.0.0.1:$GRPC_PORT"
  fi
  [ "$HTTPS" = off ] || echo "DGX_CP_TLS_LISTEN=$HTTPS"
  [ -z "$COMFY" ] || echo "DGX_COMFY_LISTEN=$COMFY"
  if [ "$PROM" = 1 ]; then
    echo "DGX_PROMETHEUS_IMAGE=${PROM_IMG:-prom/prometheus:v3.17.0@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c}"
    echo "DGX_PROMETHEUS_URL=http://127.0.0.1:9090"
  else
    echo "DGX_METRICS_LISTEN="
  fi
  if [ "$GW_PORT" != 0 ] && [ -n "$GW_IMG" ]; then
    echo "DGX_GATEWAY_IMAGE=$GW_IMG"
    echo "DGX_GATEWAY_PORT=$GW_PORT"
    echo "DGX_GATEWAY_HOST=$GW_HOST"
    echo "DGX_LITELLM_URL=http://127.0.0.1:$GW_PORT"
  fi
} > "$DIR/cp.env.new")
mv "$DIR/cp.env.new" "$DIR/cp.env"
ok "cp.env"
[ "$GW_PORT" != 0 ] || [ "${GW_FLAG:-4000}" = 0 ] || warn "the gateway is off: the package has no image for it (release.sh --gateway-image …) or its port is in use"

G=$DIR/data/gateway
# смотрим на результат, а не на «новая установка или обновление»: gateway.env есть и указывает на другую БД — не наше дело
if [ "$GW_PORT" != 0 ] && { [ ! -f "$G/gateway.env" ] || grep -q '^DATABASE_URL=.*@127\.0\.0\.1:15432/' "$G/gateway.env"; }; then
  step "gateway: own database and master key (created here, never shown)"
  mkdir -p "$G"; chmod 700 "$G"
  if ! docker inspect dgx-gateway-db >/dev/null 2>&1; then
    if [ ! -s "$G/db.env" ]; then
      # том с прежним паролем не откроется новым: Postgres задаёт пароль только при создании базы
      if docker volume inspect dgx-gateway-pg >/dev/null 2>&1; then
        echo "FAIL: docker volume dgx-gateway-pg is left from another installation, and its password (data/gateway/db.env) is missing."
        echo "      Bring back the old data/gateway folder or, if the client keys are not needed: docker volume rm dgx-gateway-pg"
        exit 1
      fi
      (umask 077; echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)" > "$G/db.env.new") && mv "$G/db.env.new" "$G/db.env"
    fi
    port_busy 15432 && { echo "FAIL: port 15432 is in use"; exit 1; }
    docker volume create dgx-gateway-pg >/dev/null
    docker run -d --name dgx-gateway-db --network host --restart unless-stopped --memory 2g \
      --label dgx.managed=gateway-db --label "dgx.dir=$DIR" --env-file "$G/db.env" -e POSTGRES_USER=litellm -e POSTGRES_DB=litellm \
      -v dgx-gateway-pg:/var/lib/postgresql/data "${PG_IMG:-postgres:16}" -c listen_addresses=127.0.0.1 -c port=15432 >/dev/null
  else docker start dgx-gateway-db >/dev/null; fi          # уже работает — ничего не делает
  pg=0
  for _ in $(seq 60); do docker exec dgx-gateway-db pg_isready -q -h 127.0.0.1 -p 15432 -U litellm 2>/dev/null && { pg=1; break; }; sleep 1; done
  [ "$pg" = 1 ] || { echo "FAIL: the gateway database did not start within a minute: docker logs dgx-gateway-db; then run install.sh again"; exit 1; }
  ok "dgx-gateway-db (127.0.0.1:15432)"
  if [ ! -f "$G/gateway.env" ]; then
    [ -s "$G/db.env" ] || { echo "FAIL: $G/db.env with the gateway database password is missing"; exit 1; }
    pw=$(env_get "$G/db.env" POSTGRES_PASSWORD)
    (umask 077; { echo "LITELLM_MASTER_KEY=sk-$(openssl rand -hex 24)"
                  echo "DATABASE_URL=postgresql://litellm:$pw@127.0.0.1:15432/litellm"; } > "$G/gateway.env.new") \
      && mv "$G/gateway.env.new" "$G/gateway.env"
    unset pw
    ok "gateway.env (the master key is in $G/gateway.env, 0600)"
  fi
fi

cpcmd() { DGX_DATA_DIR=$DIR/data DGX_MIGRATIONS_DIR=$DIR/db/migrations "$DIR/.venv/bin/dgx-cp" "$@"; }
step "administrator"
# пароль становится admin.pw только после того, как администратор создан: сбой между ними повтор доведёт до конца
PW=$DIR/admin.pw; [ -f "$PW" ] || PW=$DIR/admin.pw.new
had=0; [ -s "$PW" ] && had=1 || (umask 077; openssl rand -base64 18 > "$PW")
r=$(cpcmd create-admin --if-missing --username admin --password-stdin < "$PW")
case "$r" in
  *"already exists"*) ok "an administrator already exists, users are not changed"
                [ "$PW" = "$DIR/admin.pw" ] || { [ "$had" = 1 ] && mv "$PW" "$DIR/admin.pw" || rm -f "$PW"; } ;;
  *) [ "$PW" = "$DIR/admin.pw" ] || mv "$PW" "$DIR/admin.pw"
     ok "admin created; the password is in $DIR/admin.pw (0600), change it after the first sign-in" ;;
esac

step "systemd --user services"
mkdir -p "$U"
cat > "$U/$CPU.service" <<UNIT
[Unit]
Description=AIPossum Manager CP ($DIR)
After=network-online.target

[Service]
WorkingDirectory=$DIR
EnvironmentFile=$DIR/cp.env
EnvironmentFile=-$DIR/cp.local.env
ExecStart=$DIR/.venv/bin/dgx-cp serve --host 127.0.0.1 --port $CP_PORT
Restart=always
RestartSec=3
TimeoutStopSec=20

[Install]
WantedBy=default.target
UNIT
STATE=$DIR/agent-state
cat > "$U/$AGU.service" <<UNIT
[Unit]
Description=AIPossum Manager agent ($DIR)
After=$CPU.service
Wants=$CPU.service

[Service]
WorkingDirectory=$DIR
Environment=DGX_AGENT_SCOPE=$SCOPE
ExecStart=$DIR/agent/dist/dgx-agent run --state-dir $STATE
Restart=always
RestartSec=5
RestartPreventExitStatus=3

[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now "$CPU" >/dev/null 2>&1
for _ in $(seq 60); do curl -sf "http://127.0.0.1:$CP_PORT/healthz" >/dev/null && break; sleep 1; done
curl -sf "http://127.0.0.1:$CP_PORT/healthz" >/dev/null && ok "$CPU is running" \
  || { echo "FAIL: the manager did not start: journalctl --user -u $CPU -n 50"; exit 1; }
if [ "$HOME" != /home/rend ]; then   # пути по умолчанию в settings (миграции 0004/0011) записаны для /home/rend
  python3 - "$DIR/data/registry.sqlite" "$HOME" <<'PY'
import sqlite3, sys
con = sqlite3.connect(sys.argv[1])
with con:
    n = con.execute("UPDATE settings SET value=replace(value, '/home/rend/', ?) WHERE instr(value, '/home/rend/') > 0",
                    (sys.argv[2] + "/",)).rowcount
print(f"   settings: /home/rend → {sys.argv[2]} ({n})")
PY
fi

# запрос к API от имени администратора узла: токен выдаёт сам CP (dgx-cp admin-token), пароль не нужен — его могли
# сменить. Заголовок идёт через stdin curl, а не аргументом (аргументы видны в ps)
api() { local path=$1; shift; printf 'Authorization: Bearer %s\n' "$TOK" | curl -sf -H @- "$@" "http://127.0.0.1:$CP_PORT/api/v1$path"; }
TOK=$(cpcmd admin-token)
if [ ! -f "$STATE/agent.json" ]; then
  step "joining the agent"
  # узел мог остаться без агента после прерванной установки — тогда новый код для него же
  nid=$(api /nodes | python3 -c 'import json,sys;print(next((n["id"] for n in json.load(sys.stdin) if n["name"]==sys.argv[1]),""))' "$NODE")
  path=/nodes; [ -z "$nid" ] || path=/nodes/$nid/repair
  CODE=$(api "$path" -X POST -H 'Content-Type: application/json' -d "{\"name\":\"$NODE\"}" \
    | python3 -c 'import json,sys;print(json.load(sys.stdin)["pairing_code"])') \
    || { echo "FAIL: the manager gave no joining code for node $NODE: journalctl --user -u $CPU -n 30"; exit 1; }
  DGX_AGENT_SCOPE=$SCOPE "$DIR/agent/dist/dgx-agent" join --state-dir "$STATE" --cp "http://127.0.0.1:$CP_PORT" \
    --grpc "127.0.0.1:$GRPC_PORT" --code "$CODE"
  unset CODE
fi
systemctl --user enable --now "$AGU" >/dev/null 2>&1
systemctl --user restart "$AGU"

mark installed
step "final check"
online=""
for _ in $(seq 30); do
  online=$(api /nodes |
    python3 -c 'import json,sys;print(",".join(n["name"] for n in json.load(sys.stdin) if n["status"]=="online"))' || true)
  [ -n "$online" ] && break; sleep 2
done
# шлюз: миграции ~30–60 с. Обновление кнопкой (update_runner.py) ждёт готовности само и задаёт здесь 0
for _ in $(seq $((${DGX_READY_WAIT_S:-180} / 2))); do curl -sf "http://127.0.0.1:$CP_PORT/readyz" >/dev/null && break; sleep 2; done
curl -s "http://127.0.0.1:$CP_PORT/readyz"; echo
[ -n "$online" ] && ok "nodes online: $online" || warn "the agent is not online yet: journalctl --user -u $AGU -n 30"
echo
echo "OK: AIPossum Manager $(cut -d' ' -f1,2 "$DIR/VERSION") in $DIR"
echo "    sign in as admin, the password is in $DIR/admin.pw"
echo
echo "Listening:"
listeners | awk -F'|' '{printf "    %-24s %s\n", $1, $2}'
echo "    127.0.0.1:18000…         model engines${LINK:+ of this node}"
open=$(listeners | grep -v '^127\.0\.0\.1:\|^localhost:' | cut -d'|' -f1 | grep -v "^${LINK:-none}:" | paste -sd' ' - || true)
p=$(listeners | sed -n 's/^\(.*\):\([0-9]*\)|dashboard over HTTPS$/\2/p')
if [ -n "$open" ]; then
  echo "    Open to the network: $open"
  [ -z "$p" ] || echo "    dashboard: https://$(hostname -I 2>/dev/null | awk '{print $1}'):$p $(env_has "$LOCAL" DGX_CP_TLS_CERT || echo "(root certificate for your PC: $DIR/data/pki/web-ca.pem)")"
else
  echo "    Nothing is open to the network. From your PC use a tunnel: ssh -L ${p:-$CP_PORT}:127.0.0.1:${p:-$CP_PORT} $USER@<this machine>,"
  echo "    then $([ -n "$p" ] && echo "https://localhost:$p" || echo "http://localhost:$CP_PORT"). To open it to the local network: bash install.sh --lan"
fi
echo
echo "    your own settings: $DIR/cp.local.env (updates do not change it), then systemctl --user restart $CPU"
echo "    optional, to change this machine's network (Wi-Fi/IPv4) from the dashboard: bash $DIR/scripts/network-admin.sh on (sudo, once; without it you can only view it)"
[ -n "$(cpcmd backup-key show 2>/dev/null | grep "not encrypted")" ] && \
  echo "    backups ($DIR/data/backups) contain keys and are not encrypted; to turn encryption on: DGX_DATA_DIR=$DIR/data $DIR/.venv/bin/dgx-cp backup-key new" || true
echo "    logs: journalctl --user -u $CPU -u $AGU; to stop and remove: bash install.sh --uninstall --dir $DIR${SUFFIX:+ --suffix $SUFFIX}"
