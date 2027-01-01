#!/usr/bin/env bash
# Подпись пакета выпуска ключом владельца. Запускать на своём компьютере (Git Bash на Windows подходит), не на узле и
# не на GitHub: смысл подписи в том, что ключа там нет.
#   bash scripts/sign-release.sh --new-key          — один раз: создать ключ (спросит пароль) и показать открытую часть
#   bash scripts/sign-release.sh v0.4.1             — скачать сумму пакета из выпуска и подписать
#   bash scripts/sign-release.sh путь/к/файлу.tar.sha256
# Ключ: ~/.ssh/aipossum-release (или RELEASE_KEY=путь). Результат — файл .sig: приложить к выпуску на GitHub.
set -euo pipefail
KEY=${RELEASE_KEY:-$HOME/.ssh/aipossum-release}
REPO=${DGX_UPDATE_REPO:-ruivanov-ordomachinum/aipossum-manager}
usage() { sed -n '2,8s/^# \{0,1\}//p' "$0"; exit 2; }
[ $# = 1 ] || usage
if [ "$1" = --new-key ]; then
  [ ! -e "$KEY" ] || { echo "FAIL: ключ уже есть: $KEY — второй раз не создаю"; exit 1; }
  mkdir -p "$(dirname "$KEY")"
  ssh-keygen -q -t ed25519 -C aipossum-release -f "$KEY"
  echo "Открытая часть (её — в RELEASE_KEYS, cp/dgx_cp/relsig.py):"; cat "$KEY.pub"
  echo "Сделайте копию $KEY в надёжном месте: без него новые версии не подписать."
  exit 0
fi
[ -f "$KEY" ] || { echo "FAIL: нет ключа $KEY (создать: --new-key)"; exit 1; }
F=$1
if [[ $1 =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  # имя пакета содержит коммит — берём его со страницы выпуска; не из API: там без входа 60 запросов в час на адрес
  P=$(curl -fsSL "https://github.com/$REPO/releases/expanded_assets/$1") \
    || { echo "FAIL: GitHub не отдал список файлов выпуска $1 (ошибка выше; 404 — такого выпуска нет)"; exit 1; }
  F=$(grep -oE "dgx-spark-manager-${1#v}-[0-9a-f]+-arm64\.tar\.sha256" <<<"$P" | head -1) || true
  [ -n "$F" ] || { echo "FAIL: в выпуске $1 нет файла суммы — сборка на GitHub закончилась?"; exit 1; }
  curl -fsSL -o "$F" "https://github.com/$REPO/releases/download/$1/$F"
fi
grep -qE '^[0-9a-f]{64} [ *]dgx-spark-manager-[A-Za-z0-9._-]+\.tar$' "$F" && [ "$(wc -l < "$F")" = 1 ] \
  || { echo "FAIL: $F не похож на сумму одного пакета"; exit 1; }
echo "Подписываю: $(cat "$F")"
rm -f "$F.sig"
ssh-keygen -q -Y sign -n aipossum-release -f "$KEY" "$F"
echo "OK: $F.sig"
echo "Приложите его к выпуску: https://github.com/$REPO/releases (выпуск → Edit → перетащить файл)"
