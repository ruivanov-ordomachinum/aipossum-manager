# shellcheck shell=bash
# cp.env и cp.local.env — общие функции install.sh и scripts/spark/lib.sh (source).
#   cp.env        — пишет установщик, при каждом обновлении заново;
#   cp.local.env  — настройки владельца узла: установщик не меняет их, systemd читает файл вторым (он сильнее).

# env_get ФАЙЛ КЛЮЧ — последнее значение (пусто, если файла или ключа нет)
env_get() { [ -f "$1" ] && sed -n "s/^$2=//p" "$1" | tail -1 || true; }

# env_has ФАЙЛ КЛЮЧ — ключ задан, хотя бы пустым
env_has() { [ -f "$1" ] && grep -q "^$2=" "$1"; }

# env_carry КАТАЛОГ "КЛЮЧ КЛЮЧ …" — строки cp.env, которые установщик сам не пишет (добавлены вручную), переносит в
# cp.local.env. Ключ там уже есть — оставляет прежний. Печатает имена перенесённых ключей, значения — нет.
env_carry() {
  local dir=$1 managed=" $2 " line key
  [ -f "$dir/cp.env" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in [A-Za-z_]*=*) key=${line%%=*} ;; *) continue ;; esac
    case "$managed" in *" $key "*) continue ;; esac
    env_has "$dir/cp.local.env" "$key" && continue
    if [ ! -f "$dir/cp.local.env" ]; then
      (umask 077; echo "# Свои настройки CP: установщик этот файл не меняет, значения отсюда сильнее cp.env." > "$dir/cp.local.env")
    fi
    # файл правят руками: последняя строка может быть без перевода строки
    [ -z "$(tail -c1 "$dir/cp.local.env")" ] || echo >> "$dir/cp.local.env"
    printf '%s\n' "$line" >> "$dir/cp.local.env"
    echo "$key"
  done < "$dir/cp.env"
}
