# Общие функции стенда на Spark (source из stage-deploy.sh / cutover.sh / install-services.sh). Требует $D.
# CP и агент работают либо как systemd user-сервисы (после install-services.sh — переживают перезагрузку),
# либо, до установки, через nohup.

. "$D/scripts/envfile.sh"

agent_state() {
  local s=$D/agent-state
  [ -f "$s/agent.json" ] || { [ -f "$D/agent/agent.json" ] && s=$D/agent; }
  echo "$s"
}

# cp.env — окружение CP; $1 — порт шлюза (пусто — без шлюза)
# Настройки линка ко второму Spark (node-link.sh on) переживают перезапись: берутся из прежнего cp.env.
write_cp_env() {
  local grpc extra
  grpc=$(sed -n 's/^DGX_GRPC_LISTEN=//p' "$D/cp.env" 2>/dev/null || true)
  extra=$(sed -n 's/^DGX_CP_LISTEN_EXTRA=//p' "$D/cp.env" 2>/dev/null || true)
  tls=$(sed -n 's/^DGX_CP_TLS_LISTEN=//p' "$D/cp.env" 2>/dev/null || true)
  tlsn=$(sed -n 's/^DGX_CP_TLS_NAMES=//p' "$D/cp.env" 2>/dev/null || true)
  # добавленное вручную (DGX_GATEWAY_HOST, DGX_LOG_FORMAT, …) — в cp.local.env, его редеплой не трогает
  moved=$(env_carry "$D" "DGX_DATA_DIR DGX_COOKIE_SECURE DGX_GRPC_LISTEN DGX_CP_LISTEN_EXTRA DGX_CP_TLS_LISTEN DGX_CP_TLS_NAMES \
DGX_UI_DIR DGX_PROMETHEUS_IMAGE DGX_PROMETHEUS_URL DGX_GATEWAY_IMAGE DGX_GATEWAY_PORT DGX_LITELLM_URL")
  [ -z "$moved" ] || echo "добавленное вручную перенесено в cp.local.env: $(echo $moved)"
  # образ шлюза, выбранный gateway-image.sh switch, не откатывается редеплоем
  gwimg=$(sed -n 's/^DGX_GATEWAY_IMAGE=//p' "$D/cp.env" 2>/dev/null || true)
  (umask 077; {
    echo "DGX_DATA_DIR=$D/data"
    echo "DGX_COOKIE_SECURE=0"
    echo "DGX_GRPC_LISTEN=${grpc:-127.0.0.1:18443}"
    [ -n "$extra" ] && echo "DGX_CP_LISTEN_EXTRA=$extra"
    [ -n "$tls" ] && echo "DGX_CP_TLS_LISTEN=$tls"          # дашборд по HTTPS с LAN (web-https.sh)
    [ -n "$tlsn" ] && echo "DGX_CP_TLS_NAMES=$tlsn"
    echo "DGX_UI_DIR=$D/ui/dist"
    # Prometheus под управлением CP (Этап 4): 127.0.0.1:9090, экспортёр CP — 127.0.0.1:9091
    echo "DGX_PROMETHEUS_IMAGE=${DGX_PROMETHEUS_IMAGE:-prom/prometheus:v3.17.0@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c}"
    echo "DGX_PROMETHEUS_URL=http://127.0.0.1:9090"
    if [ -n "${1:-}" ]; then
      echo "DGX_GATEWAY_IMAGE=${DGX_GATEWAY_IMAGE:-${gwimg:-dgx-kit/litellm:proto}}"
      echo "DGX_GATEWAY_PORT=$1"
      echo "DGX_LITELLM_URL=http://127.0.0.1:$1"
    fi
  } > "$D/cp.env.new")
  mv "$D/cp.env.new" "$D/cp.env"
}

gateway_port() { sed -n "s/^DGX_GATEWAY_PORT=//p" "$D/cp.env" 2>/dev/null || true; }
# Юниты установлены (файлы на месте) — только systemd, никакого nohup: иначе при недоступном user-manager
# (его убил earlyoom) поднимается вторая копия CP/агента, держит порты, а systemd-копия крутится в рестартах.
unit_files() { [ -f "$HOME/.config/systemd/user/dgx-cp.service" ]; }
have_units() {
  if unit_files; then
    systemctl --user show-environment >/dev/null 2>&1 && return 0
    echo "FAIL: юниты dgx-cp/dgx-agent установлены, но systemd --user недоступен (user@$(id -u) упал?)." >&2
    echo "      Проверьте: systemctl --user status; при необходимости: sudo systemctl restart user@$(id -u)" >&2
    exit 1
  fi
  return 1
}

# Процессы CP/агента не из systemd (остатки nohup) — мешают юнитам: держат порты, второй агент рвёт канал.
kill_strays() {
  local unit pat main pid
  for unit in dgx-cp:'dgx-cp serve' dgx-agent:'dgx-agent run'; do
    pat=${unit#*:}; unit=${unit%%:*}
    main=$(systemctl --user show -p MainPID --value "$unit" 2>/dev/null || echo 0)
    for pid in $(pgrep -u "$(id -u)" -f "$pat" || true); do
      [ "$pid" = "$main" ] && continue
      # любой юнит dgx-* (в т.ч. dgx-agent-2 стенда node2.sh) — не трогаем
      grep -qE '/dgx-[A-Za-z0-9_-]+\.service' /proc/"$pid"/cgroup 2>/dev/null && continue
      echo "остаток вне systemd: $unit pid $pid — останавливаю"; kill "$pid" || true
    done
  done
}

wait_cp() {
  for _ in $(seq 60); do curl -sf localhost:8080/healthz >/dev/null && return 0; sleep 1; done
  echo "FAIL: CP не поднялся (journalctl --user -u dgx-cp или $D/cp.log)"; return 1
}

restart_cp() {
  if have_units; then
    kill_strays
    systemctl --user restart dgx-cp
  else
    pkill -f 'dgx-cp serve' || true; sleep 1
    (set -a; . "$D/cp.env"; [ ! -f "$D/cp.local.env" ] || . "$D/cp.local.env"; set +a
     cd "$D" && nohup .venv/bin/dgx-cp serve --host 127.0.0.1 --port 8080 > cp.log 2>&1 &)
  fi
  wait_cp
}

restart_agent() {
  if have_units; then
    kill_strays
    systemctl --user restart dgx-agent
  else
    pkill -f 'dgx-agent run' || true; sleep 1
    (cd "$D" && nohup agent/dist/dgx-agent run --state-dir "$(agent_state)" > agent.log 2>&1 &)
  fi
}

stop_all() {
  if have_units; then systemctl --user stop dgx-agent dgx-cp || true
  else pkill -f 'dgx-cp serve' || true; pkill -f 'dgx-agent run' || true; fi
  sleep 1
}

# Юниты стенда созданы до TimeoutStopSec: без него systemd ждёт 90 с, если дочерний процесс CP (docker прогона
# бенчмарка) не завершился по SIGTERM, — деплой выглядит зависшим. Drop-in, сам юнит не трогаем.
ensure_stop_timeout() {
  unit_files || return 0
  local d=$HOME/.config/systemd/user/dgx-cp.service.d
  # и свои настройки CP (cp.local.env) — вторым файлом, поверх cp.env
  [ -f "$d/stop-timeout.conf" ] && [ -f "$d/local-env.conf" ] && return 0
  mkdir -p "$d" && printf '[Service]\nTimeoutStopSec=20\n' > "$d/stop-timeout.conf"
  printf '[Service]\nEnvironmentFile=-%s/cp.local.env\n' "$D" > "$d/local-env.conf"
  systemctl --user daemon-reload
}
