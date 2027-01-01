#!/usr/bin/env bash
# Пакет установки AIPossum Manager for NVIDIA DGX Spark для DGX OS (arm64) — всё нужное для установки без сети (NF-6, NF-9).
# Запуск на машине arm64 с docker и интернетом (удобно — на самом Spark из каталога с исходниками):
#   bash scripts/release.sh                       — код, агент, UI, колёса Python, образы сервисов
#   bash scripts/release.sh --engine vllm/vllm-openai:v0.30.0 --engine dgx-kit/llamacpp:gb10
#                                                 — плюс образы движков (десятки ГБ; для полностью офлайн-узла)
#   bash scripts/release.sh --no-images           — без образов: install.sh скачает те же версии сам (узел с доступом к registry)
# Результат: dist/dgx-spark-manager-<версия>-arm64.tar (внутри install.sh и SHA256SUMS).
# Образы сервисов берутся те, что уже проверены на этом узле: шлюз — DGX_GATEWAY_IMAGE из cp.env стенда.
set -euo pipefail
cd "$(dirname "$0")/.."
SRC=$PWD
IMAGES=1
ENGINES=()
GATEWAY_IMAGE=${DGX_GATEWAY_IMAGE:-$(sed -n 's/^DGX_GATEWAY_IMAGE=//p' "${DGX_STAGE_DIR:-$HOME/dgx-stage1}/cp.env" 2>/dev/null || true)}
# сборка не на стенде (нет cp.env) — образ шлюза, проверенный на spark-1 (2026-12-28, gateway-image.sh test+switch); иначе пакет без LiteLLM
GATEWAY_IMAGE=${GATEWAY_IMAGE:-ghcr.io/berriai/litellm:v1.115.1@sha256:77a5829661ef3bcf03ba661ce9e59668ceaab6e1d1dc6dc52b14811209c43110}
PROM_IMAGE=${DGX_PROMETHEUS_IMAGE:-prom/prometheus:v3.17.0@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c}
PG_IMAGE=postgres:16@sha256:8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084
SANDBOX_IMAGE=python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
SEARXNG_IMAGE=searxng/searxng@sha256:287af61f1a13e86d02974fcde91a3413a9945788de38b61ffbc491d81a19bcc2
# инструменты сборки — ровно эти (замечание 16): тег можно переставить, дайджест и хеш нельзя. Обновлять вместе с go.mod и CI
GO_IMAGE=golang:1.26.12@sha256:32e4116251cf38ec753a68834050bf4c973d3fd6678ffc02a0d932d1bcd4b0f3
NODE_IMAGE=node:22@sha256:9e8b1147e80ab337b0f2f41bfac690fea276ca07260da6131096cee403152d63
PY_IMAGE=python:3.12@sha256:6a5147c10864953ec4f0bfb231392018cf6eef451f6226a1355f8009864d4a31
PIP_PIN="pip==26.3.1 --hash=sha256:5a08f47025d7d2502ca1434017098ba9ad26ab253cbfde8065aa4accc0d22afb"
while [ $# -gt 0 ]; do
  case "$1" in
    --no-images) IMAGES=0 ;;
    --engine) ENGINES+=("$2"); shift ;;
    --gateway-image) GATEWAY_IMAGE=$2; shift ;;
    *) echo "unknown argument: $1"; exit 2 ;;
  esac
  shift
done
[ "$(uname -m)" = aarch64 ] || echo "WARN: not building on arm64; wheels and the agent must be for arm64 (docker --platform linux/arm64)"
# tr -d '\r': стенд собран git archive на Windows (autocrlf) — в .py бывают CRLF
VER=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' cp/dgx_cp/__init__.py | tr -d '\r')
REV=$( (git rev-parse --short HEAD 2>/dev/null || cat REVISION 2>/dev/null || true) | tr -d '\r[:space:]')   # стенд не git — коммит из stage-deploy
REV=${REV:-unknown}
NAME=dgx-spark-manager-$VER-$REV-arm64
OUT=$SRC/dist/$NAME
PLAT=(--platform linux/arm64)
# контейнеры сборки пишут в $OUT от root — вернуть файлы пользователю (иначе rm -rf и повторная сборка падают)
mine() { docker run --rm -v "$1":/o --entrypoint chown "$PY_IMAGE" -R "$(id -u):$(id -g)" /o; }
trap '[ -d "$OUT" ] && mine "$OUT" 2>/dev/null; true' EXIT
[ -d "$OUT" ] && { mine "$OUT"; rm -rf "$OUT"; }
mkdir -p "$OUT"/{agent,ui,wheels,images}

echo "== manager sources, migrations, scripts"
if git rev-parse HEAD >/dev/null 2>&1; then
  git archive HEAD cp db scripts docker openapi.yaml | tar -x -C "$OUT"
else
  cp -a cp db scripts docker openapi.yaml "$OUT"/
fi
cp scripts/install.sh "$OUT"/install.sh
echo "$VER $REV $(date -u +%FT%TZ)" > "$OUT"/VERSION

echo "== agent (Go, static)"
docker run --rm "${PLAT[@]}" -v "$SRC/agent":/src:ro -v "$OUT/agent":/out -w /src -e CGO_ENABLED=0 -e GOFLAGS=-buildvcs=false \
  -e GOCACHE=/tmp/gocache "$GO_IMAGE" go build -ldflags "-X main.version=$VER+$REV" -o /out/dgx-agent ./cmd/dgx-agent

echo "== UI"
docker run --rm "${PLAT[@]}" -v "$SRC/ui":/src:ro -v "$OUT/ui":/out "$NODE_IMAGE" sh -c \
  'cp -a /src /tmp/ui && cd /tmp/ui && rm -rf node_modules dist && npm ci --no-audit --no-fund && npm run build && cp -a dist /out/'

echo "== Python wheels (manager and dependencies exactly as in cp/requirements.lock with hashes, cp312 aarch64)"
docker run --rm "${PLAT[@]}" -v "$OUT/cp":/src:ro -v "$OUT/wheels":/wheels -e PIP_PIN="$PIP_PIN" "$PY_IMAGE" sh -c \
  'cp -a /src /tmp/cp && pip wheel -q --require-hashes --only-binary :all: --wheel-dir /wheels -r /tmp/cp/requirements.lock \
   && pip wheel -q --no-deps --wheel-dir /wheels /tmp/cp && echo "$PIP_PIN" > /tmp/pip.txt && pip download -q --require-hashes --only-binary :all: -d /wheels -r /tmp/pip.txt'

echo "== check: the manager from these wheels starts (HTTP + HTTPS) and answers /readyz"
# 2026-12-04: свежие зависимости в пределах диапазонов pyproject сломали старт (uvicorn 0.36 без setup_event_loop,
# opentelemetry-api 1.46 — 500 на каждый запрос), а пакет собрался. Теперь такой пакет не соберётся.
docker run --rm "${PLAT[@]}" -v "$OUT/wheels":/wheels:ro -v "$OUT/db":/db:ro "$PY_IMAGE" sh -c '
  set -e
  python -m venv /tmp/v && /tmp/v/bin/pip install -q --no-index --find-links /wheels dgx-cp
  mkdir -p /tmp/d
  DGX_DATA_DIR=/tmp/d DGX_MIGRATIONS_DIR=/db/migrations DGX_GRPC_LISTEN= DGX_METRICS_LISTEN= DGX_BACKUPS=0 \
    DGX_CP_TLS_LISTEN=127.0.0.1:18443 /tmp/v/bin/dgx-cp serve --port 18080 --log-format text >/tmp/cp.log 2>&1 &
  /tmp/v/bin/python - <<PY || { tail -40 /tmp/cp.log; exit 1; }
import ssl, sys, time, urllib.request as u
ctx = ssl._create_unverified_context()
for url in ("http://127.0.0.1:18080/readyz", "https://127.0.0.1:18443/readyz"):
    for _ in range(60):
        try:
            if u.urlopen(url, timeout=2, context=ctx if url.startswith("https") else None).status == 200:
                print("   ok", url); break
        except Exception:
            time.sleep(0.5)
    else:
        sys.exit("FAIL " + url)
PY
  ! grep -q Traceback /tmp/cp.log || { tail -40 /tmp/cp.log; exit 1; }'

if [ "$IMAGES" = 1 ]; then
  echo "== images (docker save) for machines without registry access"
  : > "$OUT/images/manifest"
  save() {   # $1 роль, $2 образ
    local role=$1 img=$2 f
    [ -n "$img" ] || { echo "   $role: no image given, skipped"; return; }
    docker image inspect "$img" >/dev/null 2>&1 || docker pull "$img"
    # repo:tag@sha256:… — образ проверен по дайджесту (мультиарх-индекс), в пакет и manifest идёт под repo:tag:
    # docker load не восстанавливает дайджест, а install.sh запускает контейнеры по имени из manifest
    case "$img" in *@sha256:*) local ref=${img%@*}; case "${ref##*/}" in *:*) docker tag "$img" "$ref"; img=$ref ;; esac ;; esac
    f=$role-$(echo "$img" | tr '/:@' '___' | cut -c1-80).tar
    docker save -o "$OUT/images/$f" "$img"
    echo "$role $img $f" >> "$OUT/images/manifest"
    echo "   $role: $img ($(du -h "$OUT/images/$f" | cut -f1))"
  }
  save gateway "$GATEWAY_IMAGE"
  save gateway-db "$PG_IMAGE"
  save prometheus "$PROM_IMAGE"
  save sandbox "$SANDBOX_IMAGE"
  save searxng "$SEARXNG_IMAGE"
  for e in "${ENGINES[@]}"; do save engine "$e"; done
else
  # «-» вместо файла: install.sh скачает образ по дайджесту. Без этих строк чистая установка осталась бы без шлюза
  for x in "gateway $GATEWAY_IMAGE" "gateway-db $PG_IMAGE" "prometheus $PROM_IMAGE" "sandbox $SANDBOX_IMAGE"; do
    echo "${x%@*} - ${x#* }"
  done > "$OUT/images/manifest"
fi

mine "$OUT"
echo "== checksums"
(cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
tar -C "$SRC/dist" -cf "$SRC/dist/$NAME.tar" "$NAME"
(cd "$SRC/dist" && sha256sum "$NAME.tar" > "$NAME.tar.sha256")   # публикуется отдельно от пакета: SHA256SUMS внутри — от порчи, не от подмены
rm -rf "$OUT"
echo "OK: dist/$NAME.tar ($(du -h "$SRC/dist/$NAME.tar" | cut -f1))"
echo "    compare on the machine (take the sum from the release page, not from this archive): sha256sum $NAME.tar"
echo "    on the machine: tar -xf $NAME.tar && bash $NAME/install.sh"
