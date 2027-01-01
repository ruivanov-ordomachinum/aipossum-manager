#!/usr/bin/env bash
# Шаг 1 тонкого среза: доказать, что vLLM поднимает модель на DGX Spark (GB10, aarch64).
# Запуск НА Spark:   bash scripts/spark/vllm_smoke.sh [container|venv]
# С ПК через ssh:    scp scripts/spark/vllm_smoke.sh user@192.168.1.10:/tmp/ && ssh user@192.168.1.10 bash /tmp/vllm_smoke.sh container
#
# Итог: отчёт JSON (версии vLLM/torch/CUDA/драйвера, время старта, ответ chat) в $OUT_DIR,
# код возврата 0 = PASS. Порт по ADR-000 (serving 18000–18999).
set -uo pipefail

MODE="${1:-container}"                                   # container | venv
MODEL="${MODEL:-Qwen/Qwen2.5-0.5B-Instruct}"             # маленькая открытая модель, без токена
PORT="${PORT:-18000}"
GPU_MEM_UTIL="${GPU_MEM_UTIL:-0.30}"                     # unified 128 ГБ: оставляем headroom ≥10% (NF-5)
VLLM_IMAGE="${VLLM_IMAGE:-vllm/vllm-openai:v0.30.0}"      # образ, на котором работает прототип dgx-kit-main
VLLM_VERSION="${VLLM_VERSION:-}"                         # для venv: пусто = последняя
ENV_DIR="${ENV_DIR:-$HOME/.dgxkit/envs/vllm/smoke}"
HF_CACHE="${HF_CACHE:-$HOME/.cache/huggingface}"
OUT_DIR="${OUT_DIR:-$HOME/dgxkit-smoke}"
START_TIMEOUT="${START_TIMEOUT:-900}"
NAME="dgxkit-vllm-smoke"
[ -z "${HF_TOKEN:-}" ] || export HF_TOKEN             # в контейнер — по имени: значение не видно в ps

mkdir -p "$OUT_DIR" "$HF_CACHE"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
LOG="$OUT_DIR/vllm-$MODE-$TS.log"
REPORT="$OUT_DIR/report-$MODE-$TS.json"
declare -A R=( [mode]="$MODE" [model]="$MODEL" [port]="$PORT" [result]="FAIL" [stage]="preflight" )
PID=""

say()  { echo "[smoke] $*"; }
die()  { say "FAIL: $*"; R[error]="$*"; finish 1; }
json_escape() { python3 -c 'import json,sys; print(json.dumps(sys.stdin.read().strip()))'; }

finish() {
  local code="$1"
  cleanup
  {
    echo "{"
    local first=1
    for k in "${!R[@]}"; do
      [ $first -eq 1 ] || echo ","
      first=0
      printf '  "%s": %s' "$k" "$(printf '%s' "${R[$k]}" | json_escape)"
    done
    echo; echo "}"
  } > "$REPORT"
  say "отчёт: $REPORT"; say "лог:   $LOG"
  cat "$REPORT"
  exit "$code"
}

cleanup() {
  if [ "$MODE" = container ]; then docker rm -f "$NAME" >/dev/null 2>&1 || true; fi
  if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then kill "$PID"; wait "$PID" 2>/dev/null || true; fi
}
trap 'say "прервано"; R[error]="interrupted"; finish 130' INT TERM

# ---------- 1. Предпроверки узла ----------
say "предпроверки"
R[arch]="$(uname -m)"
[ "${R[arch]}" = aarch64 ] || die "ожидается aarch64, получено ${R[arch]}"
R[os]="$(. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-unknown}")"
R[kernel]="$(uname -r)"
command -v nvidia-smi >/dev/null || die "nvidia-smi не найден"
R[gpu]="$(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)"
R[driver]="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader | head -1)"
R[cuda_driver]="$(nvidia-smi | sed -n 's/.*CUDA Version: *\([0-9.]*\).*/\1/p' | head -1)"
R[mem_avail_gb_before]="$(awk '/MemAvailable/{printf "%.1f",$2/1048576}' /proc/meminfo)"
R[disk_free_gb]="$(df -BG --output=avail "$HF_CACHE" | tail -1 | tr -dc 0-9)"
[ "${R[disk_free_gb]}" -ge 10 ] || die "мало места под веса: ${R[disk_free_gb]} ГБ < 10"
if ss -ltn 2>/dev/null | grep -q ":$PORT "; then die "порт $PORT занят"; fi
say "${R[gpu]}, драйвер ${R[driver]}, CUDA ${R[cuda_driver]}, MemAvailable ${R[mem_avail_gb_before]} ГБ"

# ---------- 2. Запуск vLLM ----------
R[stage]="start"
T0=$(date +%s)
if [ "$MODE" = container ]; then
  command -v docker >/dev/null || die "docker не найден"
  docker info 2>/dev/null | grep -qi nvidia || say "WARN: nvidia runtime не виден в docker info, пробую --gpus all"
  R[image]="$VLLM_IMAGE"
  say "pull $VLLM_IMAGE"
  docker image inspect "$VLLM_IMAGE" >/dev/null 2>&1 || docker pull "$VLLM_IMAGE" >>"$LOG" 2>&1 || die "docker pull $VLLM_IMAGE (см. лог; для nvcr.io нужен docker login)"
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  # права — как у агента (rights() в agent/internal/runtime/runtime.go), каталоги кэшей JIT — как у моделей менеджера
  mkdir -p "$HOME/.cache/flashinfer" "$HOME/.cache/vllm-jit"
  docker run -d --name "$NAME" --gpus all --cap-drop ALL --security-opt no-new-privileges --shm-size 16g \
    --cap-add DAC_OVERRIDE --cap-add FOWNER --entrypoint vllm \
    -v "$HOME/.cache/flashinfer:/root/.cache/flashinfer" -v "$HOME/.cache/vllm-jit:/root/.cache/vllm" \
    -e MAX_JOBS=2 -e NVCC_THREADS=1 \
    -p "127.0.0.1:$PORT:$PORT" -v "$HF_CACHE:/root/.cache/huggingface" \
    ${HF_TOKEN:+-e HF_TOKEN} \
    "$VLLM_IMAGE" \
    serve "$MODEL" --host 0.0.0.0 --port "$PORT" --gpu-memory-utilization "$GPU_MEM_UTIL" \
    >>"$LOG" 2>&1 || die "docker run не стартовал"
  ( docker logs -f "$NAME" >>"$LOG" 2>&1 & )
  VERS_CMD=(docker exec "$NAME" python3)
else
  command -v python3 >/dev/null || die "python3 не найден"
  if [ ! -x "$ENV_DIR/bin/pip" ]; then
    say "создаю env $ENV_DIR"
    python3 -m venv --clear "$ENV_DIR" >>"$LOG" 2>&1 || die "python3 -m venv (нужен пакет python3-venv)"
  fi
  say "pip install vllm${VLLM_VERSION:+==$VLLM_VERSION} (aarch64 wheels)"
  "$ENV_DIR/bin/pip" install "vllm${VLLM_VERSION:+==$VLLM_VERSION}" >>"$LOG" 2>&1 \
    || die "установка vllm в venv (нет aarch64/CUDA-совместимого wheel? см. лог)"
  HF_HOME="$HF_CACHE" "$ENV_DIR/bin/vllm" serve "$MODEL" --host 127.0.0.1 --port "$PORT" \
    --gpu-memory-utilization "$GPU_MEM_UTIL" >>"$LOG" 2>&1 &
  PID=$!
  VERS_CMD=("$ENV_DIR/bin/python")
fi

# ---------- 3. Ожидание готовности ----------
say "жду /health (до ${START_TIMEOUT}s; первый старт качает веса и компилирует ядра)"
until curl -sf "http://127.0.0.1:$PORT/health" >/dev/null; do
  if [ "$MODE" = container ]; then
    [ "$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null)" = true ] || die "контейнер упал (хвост лога: $(tail -5 "$LOG" | tr '\n' ' '))"
  else
    kill -0 "$PID" 2>/dev/null || die "процесс vllm упал (хвост лога: $(tail -5 "$LOG" | tr '\n' ' '))"
  fi
  [ $(( $(date +%s) - T0 )) -lt "$START_TIMEOUT" ] || die "таймаут старта ${START_TIMEOUT}s"
  sleep 5
done
R[startup_s]=$(( $(date +%s) - T0 ))
say "готов за ${R[startup_s]}s"

R[versions]="$("${VERS_CMD[@]}" -c 'import vllm,torch,platform;print(f"vllm={vllm.__version__} torch={torch.__version__} cuda={torch.version.cuda} cuda_ok={torch.cuda.is_available()} cap={torch.cuda.get_device_capability() if torch.cuda.is_available() else None} py={platform.python_version()}")' 2>&1 | tail -1)"
say "${R[versions]}"

# ---------- 4. Chat completion ----------
R[stage]="chat"
BODY=$(printf '{"model":"%s","messages":[{"role":"user","content":"Ответь одним словом: столица Франции?"}],"max_tokens":16,"temperature":0}' "$MODEL")
T1=$(date +%s%N)
RESP="$(curl -sf -H 'Content-Type: application/json' -d "$BODY" "http://127.0.0.1:$PORT/v1/chat/completions")" \
  || die "POST /v1/chat/completions не ответил 200"
R[chat_latency_ms]=$(( ($(date +%s%N) - T1) / 1000000 ))
R[chat_answer]="$(printf '%s' "$RESP" | python3 -c 'import json,sys;print(json.load(sys.stdin)["choices"][0]["message"]["content"])')" \
  || die "некорректный ответ: $RESP"
R[mem_avail_gb_serving]="$(awk '/MemAvailable/{printf "%.1f",$2/1048576}' /proc/meminfo)"
say "ответ: ${R[chat_answer]} (${R[chat_latency_ms]} ms)"

# ---------- 5. Stop и возврат памяти ----------
R[stage]="stop"
cleanup; PID=""
sleep 5
R[mem_avail_gb_after]="$(awk '/MemAvailable/{printf "%.1f",$2/1048576}' /proc/meminfo)"
say "MemAvailable: до ${R[mem_avail_gb_before]} → в работе ${R[mem_avail_gb_serving]} → после ${R[mem_avail_gb_after]} ГБ"
R[stage]="done"; R[result]="PASS"
finish 0
