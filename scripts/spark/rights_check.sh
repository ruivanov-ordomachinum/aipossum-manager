#!/usr/bin/env bash
# Работают ли движки на этом Spark с урезанными правами контейнера (агент 0.4.3 запускает их только так).
#   bash rights_check.sh            — по одному образу каждого движка из тех, что есть на узле
# Ничего не меняет: свои контейнеры убирает, работающие модели не трогает. vLLM проверяется настоящей загрузкой маленькой
# модели (при первом запуске скачает ~1 ГБ), ComfyUI — вычислением на GPU с компиляцией Triton, llama.cpp — списком GPU.
# Образы можно задать: VLLM_IMAGE=… COMFY_IMAGE=… LLAMA_IMAGE=…
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
LIMITS=(--gpus all --cap-drop ALL --security-opt no-new-privileges --shm-size 16g)
ROOT=(--cap-add DAC_OVERRIDE --cap-add FOWNER)
img() { docker images --format '{{.Repository}}:{{.Tag}}' | grep -E "$1" | grep -v '<none>' | head -1; }
bad=0
ok() { echo "OK    $1"; }
no() { echo "FAIL  $1"; echo "$2" | tail -15 | sed 's/^/      /'; bad=1; }

L=${LLAMA_IMAGE:-$(img '^dgx-kit/llamacpp:')}
if [ -n "$L" ]; then
  out=$(docker run --rm --network none "${LIMITS[@]}" "${ROOT[@]}" "$L" --list-devices 2>&1)
  grep -q "CUDA0:" <<<"$out" && ok "llama.cpp ($L) видит GPU" || no "llama.cpp ($L)" "$out"
else echo "--    llama.cpp: образа нет"; fi

C=${COMFY_IMAGE:-$(img '^dgx-kit/comfyui:')}
if [ -n "$C" ]; then
  out=$(docker run --rm --network none "${LIMITS[@]}" --user "$(id -u):$(id -g)" -e HOME=/tmp -e TRITON_CACHE_DIR=/tmp/t \
    --entrypoint python "$C" -c '
import torch
f = torch.compile(lambda a: (a @ a.T).softmax(-1).sum())
print("result", float(f(torch.ones(256, 256, device="cuda"))))' 2>&1)
  grep -q "^result 256" <<<"$out" && ok "ComfyUI ($C) считает на GPU, Triton компилирует" || no "ComfyUI ($C)" "$out"
else echo "--    ComfyUI: образа нет"; fi

V=${VLLM_IMAGE:-$(img '^dgx-kit/vllm:|^vllm/vllm-openai:')}
if [ -n "$V" ]; then
  echo "      vLLM ($V): загрузка маленькой модели, несколько минут"
  # веса теста — во временном каталоге: контейнер пишет их от root, поэтому и стирает их контейнер (spark-2, 2027-01-01)
  mkdir -p "$HOME/.cache"; W=$(mktemp -d "$HOME/.cache/rights-check.XXXXXX")
  out=$(VLLM_IMAGE=$V HF_CACHE=$W PORT=${PORT:-18950} GPU_MEM_UTIL=${GPU_MEM_UTIL:-0.07} bash "$HERE/vllm_smoke.sh" container 2>&1)
  docker run --rm --network none -v "$W:/w" --entrypoint find "$V" /w -mindepth 1 -delete >/dev/null 2>&1
  rmdir "$W" || echo "      не убран каталог $W"
  grep -q '"result": "PASS"' <<<"$out" && ok "vLLM ($V) поднял модель и ответил" || no "vLLM ($V)" "$out"
else echo "--    vLLM: образа нет"; fi
echo
[ "$bad" = 0 ] && echo "ИТОГО: OK" || { echo "ИТОГО: есть ошибки — пришлите вывод"; exit 1; }
