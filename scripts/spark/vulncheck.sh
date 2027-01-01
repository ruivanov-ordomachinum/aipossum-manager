#!/usr/bin/env bash
# Проверка известных уязвимостей того, что РЕАЛЬНО установлено на узле (только чтение, отчёт):
#   CP — pip-audit по pip freeze из .venv; агент — govulncheck по бинарнику; образы запущенных контейнеров — trivy (HIGH/CRITICAL).
# Нужны интернет и docker. Запуск: bash ~/dgx-stage1/scripts/spark/vulncheck.sh [каталог установки] [--no-images]
set -uo pipefail
DIR=${1:-$HOME/dgx-stage1}; [ "${1:-}" = "--no-images" ] && DIR=$HOME/dgx-stage1
IMAGES=1; for a in "$@"; do [ "$a" = "--no-images" ] && IMAGES=0; done
# Сканеру нужен сокет Docker (по сути root на узле) — поэтому только проверенный образ по дайджесту, не по тегу.
TRIVY=aquasec/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb
RC=0
echo "== CP ($DIR/.venv)"
if [ -x "$DIR/.venv/bin/pip" ]; then
  "$DIR/.venv/bin/pip" freeze --all --exclude dgx-cp --exclude-editable | grep -v '^-e ' > /tmp/dgx-vuln-req.txt
  docker run --rm -e PIP_DISABLE_PIP_VERSION_CHECK=1 -v /tmp/dgx-vuln-req.txt:/req.txt:ro python:3.12-slim sh -c \
    'pip install -q --root-user-action=ignore pip-audit==2.10.* && pip-audit --progress-spinner off -r /req.txt' || RC=1
else echo "no $DIR/.venv, skipped"; fi
echo "== agent"
BIN=$DIR/agent/dist/dgx-agent
if [ -f "$BIN" ]; then
  docker run --rm -v "$BIN":/bin/dgx-agent:ro golang:1.26.12 sh -c \
    'go run golang.org/x/vuln/cmd/govulncheck@latest -mode=binary /bin/dgx-agent' || RC=1
else echo "no $BIN, skipped"; fi
IMG_BAD=""
if [ $IMAGES = 1 ]; then
  echo "== images: containers (also stopped) + engines known to the manager (trivy, HIGH/CRITICAL, report only)"
  echo "   skipping linux-libc-dev (kernel headers in the image, never executed)"
  echo "   skipping pip/_vendor/vendor.txt (versions pinned inside pip itself; pip is kept up to date)"
  mkdir -p "$HOME/.cache/trivy"
  echo "   skipping vllm 0.1.devN+g… (git/nightly builds are newer than any release; trivy compares 0.1.dev < 0.8.0)"
  echo "   skipping Python packages without a path (the list vendored in pip/_vendor/vendor.txt)"
  echo "   skipping usr/local/bin/gosu in postgres (only drops privileges at start, never uses the network)"
  cat > /tmp/dgx-trivy-ignore.rego <<'REGO'
package trivy

import rego.v1

default ignore := false

ignore if {
  input.PkgName == "linux-libc-dev"
}

# Исключения пересматривать при каждом прогоне (2026-12-28, срок — 2027-03-31).
ignore if {
  input.PkgName == "vllm"
  startswith(input.InstalledVersion, "0.1.dev")
}

# Python-пакеты без пути к файлу — список вендоренных библиотек внутри pip (pip/_vendor/vendor.txt):
# не установленные пакеты; --skip-files на этот анализатор не действует (2026-12-28).
# В JSON trivy пустой PkgPath ОТСУТСТВУЕТ (omitempty) — input.PkgPath == "" было бы undefined, отсюда object.get.
ignore if {
  object.get(input, "PkgPath", "") == ""
  startswith(object.get(input, ["PkgIdentifier", "PURL"], ""), "pkg:pypi/")
}
REGO
  REG=$DIR/data/registry.sqlite
  ENV_IMGS=$([ -f "$REG" ] && python3 -c 'import sqlite3,sys
c=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True)
print("\n".join(r[0] for r in c.execute("SELECT DISTINCT image FROM environment WHERE image IS NOT NULL AND image<>\x27\x27")))' "$REG" 2>/dev/null || true)
  for img in $( { docker ps -a --format '{{.Image}}'; echo "$ENV_IMGS"; } | grep . | sort -u); do
    ref=$img   # что сканировать: образ, скачанный по digest (repo:tag@sha256), локального тега не имеет — берём id из контейнера
    if ! docker image inspect "$img" >/dev/null 2>&1; then
      ref=$(docker ps -a --format '{{.ID}} {{.Image}}' | awk -v i="$img" '$2==i{print $1; exit}')
      ref=${ref:+$(docker inspect -f '{{.Image}}' "$ref" 2>/dev/null)}
      [ -n "$ref" ] || { echo "-- $img: not on this machine, skipped"; continue; }
    fi
    used=$([ -f "$REG" ] && python3 -c 'import sqlite3,sys
c=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True)
print(", ".join(r[0] for r in c.execute("SELECT m.name FROM model m JOIN environment e ON e.key=m.env_key WHERE e.image=? ORDER BY m.name",(sys.argv[2],))))' "$REG" "$img" 2>/dev/null || true)
    if printf '%s\n' "$ENV_IMGS" | grep -qxF "$img"; then
      label="models: ${used:-none, this engine can be removed on the Engines page}"
    else  # не окружение движка: инфраструктура (шлюз, БД, метрики, поиск) или сторонний контейнер
      label="containers: $(docker ps -a --filter "ancestor=$ref" --format '{{.Names}}' | sort | paste -sd, | sed 's/,/, /g')"
    fi
    echo "-- $img   [$label]"
    docker run --rm -v /var/run/docker.sock:/var/run/docker.sock:ro -v "$HOME/.cache/trivy":/root/.cache/trivy \
      -v /tmp/dgx-trivy-ignore.rego:/ignore.rego:ro $TRIVY image -q --exit-code 1 --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed \
      --ignore-policy /ignore.rego --skip-files '**/pip/_vendor/vendor.txt' --skip-files '**/bin/gosu' --format table "$ref" || IMG_BAD="$IMG_BAD $img"
  done
fi
rm -f /tmp/dgx-vuln-req.txt /tmp/dgx-trivy-ignore.rego
[ $RC = 0 ] && echo "RESULT: manager and agent have no known vulnerabilities" || echo "RESULT: manager or agent has findings (see above), fix them"
[ -z "$IMG_BAD" ] || echo "RESULT: images with HIGH/CRITICAL (report):$IMG_BAD"
[ -n "$IMG_BAD" ] && [ $RC = 0 ] && RC=2
exit $RC
