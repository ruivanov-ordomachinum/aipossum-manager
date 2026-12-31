#!/usr/bin/env bash
# Свежие обновления безопасности поверх образов движков из реестра CP — без пересборки самих движков.
#   bash scripts/spark/sec-refresh.sh list            — образы окружений, тип слоя, какие модели на них (только чтение)
#   bash scripts/spark/sec-refresh.sh build [ОБРАЗ…]  — пересобрать (по умолчанию все dgx-kit/*); прежний образ
#                                                       остаётся под тегом <тег>-prev (откат: rollback ОБРАЗ)
#   bash scripts/spark/sec-refresh.sh rollback ОБРАЗ  — вернуть <тег>-prev
# Слой: vLLM (в образе есть python-пакет vllm) — docker/vllm-gb10-sec (apt upgrade без CUDA + pip-обновления, vllm/torch
# закреплены); остальные — docker/os-refresh (только apt). Тег не меняется, поэтому окружения в CP трогать не нужно —
# новый образ подхватит модель при следующем старте: перезапустите модели из списка (защищённые — когда клиент
# не нагружает). Чужие образы (vllm/vllm-openai:…) под их тегом не пересобираются: только печатается подсказка.
# Запуск: на Spark из ~/dgx-stage1 (или DIR=~/dgx). Нужны docker и интернет (apt/pip). Раз в месяц + по vulncheck.sh.
set -euo pipefail
DIR=${DIR:-$HOME/dgx-stage1}
cd "$DIR"
REG=data/registry.sqlite
q() { python3 - "$REG" "$@" <<'PY'
import sqlite3, sys
c = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True)
if len(sys.argv) == 2:
    print("\n".join(r[0] for r in c.execute(
        "SELECT DISTINCT image FROM environment WHERE image IS NOT NULL AND image<>'' ORDER BY image")))
else:
    print(", ".join(r[0] for r in c.execute(
        "SELECT m.name FROM model m JOIN environment e ON e.key=m.env_key WHERE e.image=? ORDER BY m.name", (sys.argv[2],))))
PY
}
kind() {   # $1 образ → vllm | os | foreign | missing
  docker image inspect "$1" >/dev/null 2>&1 || { echo missing; return; }
  case "$1" in dgx-kit/*) ;; *) echo foreign; return ;; esac
  docker run --rm --entrypoint python3 "$1" -c "import importlib.util,sys; sys.exit(0 if importlib.util.find_spec('vllm') else 1)" \
    >/dev/null 2>&1 && echo vllm || echo os
}
list() {
  for img in $(q); do printf '%-48s %-8s модели: %s\n' "$img" "$(kind "$img")" "$(q "$img")"; done
}
build_one() {
  local img=$1 k prev ctx
  k=$(kind "$img")
  case $k in
    missing) echo "-- $img: нет на узле — пропуск"; return ;;
    foreign) echo "-- $img: чужой образ — пересоберите слой под своим именем, например:"
             echo "     docker build --build-arg BASE=$img -t dgx-kit/${img##*/}-sec docker/vllm-gb10-sec"
             echo "     и создайте окружение с этим образом (источник build)"; return ;;
    vllm) ctx=docker/vllm-gb10-sec ;;
    *) ctx=docker/os-refresh ;;
  esac
  prev="$img-prev"; case "${img##*/}" in *:*) ;; *) prev="$img:prev" ;; esac
  echo "== $img ($k → $ctx)"
  docker tag "$img" "$prev"
  if docker build --pull=false --build-arg "BASE=$prev" -t "$img" "$ctx"; then
    echo "   OK $img обновлён (прежний: $prev). Перезапустить модели: $(q "$img")"
    [ "$k" = vllm ] && echo "   первый старт на новом образе дольше на 10–20 мин: FlashInfer пересобирает JIT-ядра (кэш ~/.cache/flashinfer)"
  else
    docker tag "$prev" "$img"; echo "   FAIL сборка $img — образ не изменён"; return 1
  fi
}
case "${1:-list}" in
  list) list ;;
  build) shift; imgs=("$@"); [ ${#imgs[@]} -gt 0 ] || mapfile -t imgs < <(q | grep '^dgx-kit/' || true)
         rc=0; for i in "${imgs[@]}"; do build_one "$i" || rc=1; done
         echo "Проверка: bash scripts/spark/vulncheck.sh"; exit $rc ;;
  rollback) img=${2:?образ}; prev="$img-prev"; case "${img##*/}" in *:*) ;; *) prev="$img:prev" ;; esac
            docker tag "$prev" "$img" && echo "OK: $img ← $prev (перезапустите модели: $(q "$img"))" ;;
  *) sed -n 2,12p "$0"; exit 2 ;;
esac
