#!/usr/bin/env bash
# Право агента DGX Spark Manager менять сеть узла (NetworkManager) без пароля: правило polkit для пользователя
# установки. Нужно один раз на каждом узле, где сеть меняют из UI («Узлы» → «Сеть»).
#   bash network-admin.sh on      — включить (sudo)
#   bash network-admin.sh off     — выключить (sudo)
#   bash network-admin.sh status  — что сейчас разрешено
#   bash network-admin.sh rule    — показать правило, ничего не меняя
# Разрешаются четыре действия NetworkManager: поднять соединение, изменить системный профиль, checkpoint с откатом и
# поиск сетей Wi-Fi. Остальное (имя узла, выключение сети, точка доступа, сон), sudo и systemd — нет.
# До 0.4.2 правило разрешало все действия NetworkManager: чтобы сузить его, выполните «on» ещё раз.
set -euo pipefail
RULE=/etc/polkit-1/rules.d/50-dgx-network.rules
U=${DGX_NET_USER:-$USER}
rule() {
  cat <<RULES
// DGX Spark Manager: агент ($U) меняет сеть узла из UI. Удалить: bash network-admin.sh off
polkit.addRule(function(action, subject) {
  var allowed = ["org.freedesktop.NetworkManager.network-control",
                 "org.freedesktop.NetworkManager.settings.modify.system",
                 "org.freedesktop.NetworkManager.checkpoint-rollback",
                 "org.freedesktop.NetworkManager.wifi.scan"];
  if (subject.user == "$U" && allowed.indexOf(action.id) >= 0) {
    return polkit.Result.YES;
  }
});
RULES
}
[[ "$U" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "недопустимое имя пользователя: $U"; exit 2; }
case "${1:-status}" in
  rule) rule ;;
  on)
    [ "$U" != root ] || { echo "запускайте от пользователя системы, не от root"; exit 2; }
    rule | sudo tee "$RULE" >/dev/null
    sudo chmod 644 "$RULE"
    sudo systemctl reload polkit 2>/dev/null || sudo systemctl restart polkit
    sleep 1
    echo "OK: правило $RULE для $U"
    ;;
  off)
    sudo rm -f "$RULE"
    sudo systemctl reload polkit 2>/dev/null || sudo systemctl restart polkit
    echo "OK: правило удалено"
    ;;
  status)
    # rules.d обычно закрыт для обычного пользователя (0700 polkitd) — файл не проверить без sudo; итог — права ниже
    if [ -f "$RULE" ]; then echo "правило: $RULE"
    elif [ -r "$(dirname "$RULE")" ]; then echo "правила нет"
    else echo "правило: каталог $(dirname "$RULE") закрыт для чтения — смотрите права ниже (yes = включено)"; fi
    nmcli -t general permissions | grep -E 'network-control|settings.modify.system|checkpoint-rollback|wifi.scan' || true
    ;;
  *) echo "использование: $0 on|off|status|rule"; exit 2 ;;
esac
