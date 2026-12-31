#!/usr/bin/env bash
# Сборка свежего llama.cpp для GB10 на узле: образ dgx-kit/llamacpp:<ref>-gb10 (source=build).
#   bash scripts/spark/build-llamacpp.sh            — последний релиз bNNNNN с GitHub (не ниже b11870)
#   bash scripts/spark/build-llamacpp.sh b11905     — конкретный тег
#   JOBS=4 bash …                                   — меньше параллельных nvcc (память: на узле работают модели)
#   OS_UPGRADE=0 TAG=b12383-gb10-noup bash … b12383  — без apt upgrade и под своим тегом (A/B со старыми библиотеками)
# Дальше: «Движки» → «Добавить окружение»: llama.cpp, версия <ref>-gb10, образ dgx-kit/llamacpp:<ref>-gb10, source build,
# узел — этот. На другой узел образ скопирует «Установить», если собран на узле CP.
set -euo pipefail
cd "$(dirname "$0")/../.."
MIN=11870
REF=${1:-}
if [ -z "$REF" ]; then
  REF=$(git ls-remote --tags --refs https://github.com/ggml-org/llama.cpp.git 'b*' | sed 's|.*refs/tags/||' \
        | grep -E '^b[0-9]+$' | sort -V | tail -1)
fi
[[ "$REF" =~ ^b[0-9]+$ ]] || { echo "FAIL: тег вида bNNNNN, получено: $REF"; exit 1; }
[ "${REF#b}" -ge "$MIN" ] || { echo "FAIL: $REF старше b$MIN (DeepSeek-V4.1 не загрузится)"; exit 1; }
FREE=$(awk '/MemAvailable/ {print int($2/1048576)}' /proc/meminfo)
[ "$FREE" -ge 12 ] || { echo "FAIL: доступно ${FREE} GiB памяти — сборке нужно ~12; остановите модель"; exit 1; }
IMG="dgx-kit/llamacpp:${TAG:-${REF}-gb10}"
echo "сборка $IMG (JOBS=${JOBS:-3}, ~30–60 мин)…"
docker build --build-arg LLAMA_REF="$REF" --build-arg JOBS="${JOBS:-3}" --build-arg OS_UPGRADE="${OS_UPGRADE:-1}" -t "$IMG" docker/llamacpp-gb10
echo "проверка:"
docker run --rm --network none --gpus all "$IMG" --version 2>&1 | tail -3
echo "OK: $IMG"
