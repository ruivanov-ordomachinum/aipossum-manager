#!/usr/bin/env bash
# Сборка образа ComfyUI для менеджера (docker/comfyui-gb10): dgx-kit/comfyui:<версия>-gb10.$REV.
# REV 2 (2026-12-28): gcc в образе для Triton.
#   bash scripts/spark/build-comfyui.sh            — последний релиз ComfyUI (тег vX.Y.Z)
#   bash scripts/spark/build-comfyui.sh v0.9.2     — заданный тег или commit
# Потом «Движки» → «Добавить окружение»: движок comfyui, версия <версия>-gb10.2, источник «собранный образ».
set -euo pipefail
cd "$(dirname "$0")/../.."
REF=${1:-$(git ls-remote --tags --refs https://github.com/comfyanonymous/ComfyUI 'v*' | sed 's#.*/##' \
  | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | sort -V | tail -1)}
[ -n "$REF" ] || { echo "FAIL: не нашёл последний релиз ComfyUI — укажите тег"; exit 1; }
VER=${REF#v}; [ ${#VER} -gt 20 ] && VER=${VER:0:7}
REV=2
TAG=dgx-kit/comfyui:$VER-gb10.$REV
echo "== сборка $TAG (ComfyUI $REF), ~10 мин"
docker build --pull --build-arg COMFY_REF="$REF" -t "$TAG" docker/comfyui-gb10
echo "== проверка GPU и Triton в образе (как запускает агент: не root, HOME=/tmp)"
docker run --rm --gpus all --user "$(id -u):$(id -g)" -e HOME=/tmp --entrypoint python "$TAG" -c '
import torch, triton
assert torch.cuda.is_available(), "нет CUDA"
print("GPU:", torch.cuda.get_device_name(0), "cap", torch.cuda.get_device_capability(0))
triton.runtime.driver.active.get_current_device()       # драйвер Triton: собирает cuda_utils компилятором C
p = torch.randn(1, 64, 1, device="cuda") @ torch.randn(1, 1, 16, device="cuda")   # путь CLIPTextEncode (RoPE)
torch.cuda.synchronize()
print("Triton", triton.__version__, "OK")'

echo "OK: $TAG"
echo "Дальше: «Движки» → «Добавить окружение» → движок comfyui, версия $VER-gb10.$REV, образ $TAG (собранный на узле)"
