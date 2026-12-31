#!/usr/bin/env bash
# Автозапуск CP и агента после перезагрузки Spark: systemd user-сервисы dgx-cp и dgx-agent (без sudo).
# Запуск из ~/dgx-stage1 после stage-deploy.sh:  bash scripts/spark/install-services.sh
# Порт шлюза берётся из текущего cp.env (14000 до cutover, 4000 после). Шлюз dgx-gateway и модели — контейнеры
# с restart=unless-stopped, их поднимает docker. Удаление: systemctl --user disable --now dgx-agent dgx-cp.
set -euo pipefail
D=${DGX_STAGE_DIR:-$HOME/dgx-stage1}
cd "$D"
. scripts/spark/lib.sh
[ -f cp.env ] || write_cp_env "${DGX_GATEWAY_PORT:-}"
STATE=$(agent_state)
[ -f "$STATE/agent.json" ] || { echo "FAIL: нет состояния агента — сначала stage-deploy.sh"; exit 1; }

U=$HOME/.config/systemd/user
mkdir -p "$U"
cat > "$U/dgx-cp.service" <<UNIT
[Unit]
Description=DGX Spark Manager CP
After=network-online.target

[Service]
WorkingDirectory=$D
EnvironmentFile=$D/cp.env
EnvironmentFile=-$D/cp.local.env
ExecStart=$D/.venv/bin/dgx-cp serve --host 127.0.0.1 --port 8080
Restart=always
RestartSec=3
TimeoutStopSec=20

[Install]
WantedBy=default.target
UNIT
cat > "$U/dgx-agent.service" <<UNIT
[Unit]
Description=DGX Spark Manager agent
After=dgx-cp.service
Wants=dgx-cp.service

[Service]
WorkingDirectory=$D
ExecStart=$D/agent/dist/dgx-agent run --state-dir $STATE
Restart=always
RestartSec=5
RestartPreventExitStatus=3

[Install]
WantedBy=default.target
UNIT

echo "== переход с nohup на systemd"
pkill -f 'dgx-cp serve' || true
pkill -f 'dgx-agent run' || true
sleep 1
systemctl --user daemon-reload
systemctl --user enable --now dgx-cp dgx-agent
wait_cp
sleep 5
systemctl --user --no-pager status dgx-cp dgx-agent | grep -E '●|Active:'

echo "== linger (user-сервисы стартуют при загрузке без входа в систему)"
if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" = yes ]; then
  echo "linger уже включён"
elif loginctl enable-linger "$USER" 2>/dev/null; then
  echo "linger включён"
else
  echo "ACTION: выполните  sudo loginctl enable-linger $USER  — иначе сервисы стартуют только после входа $USER"
fi
echo "OK: dgx-cp и dgx-agent под systemd; шлюз :$(gateway_port || true)"
