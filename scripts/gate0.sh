#!/usr/bin/env bash
# Gate 0: contracts validation (ADR-000 §1, dev-plan.md «Гейт 0»).
set -uo pipefail
cd "$(dirname "$0")/.."
fail=0
step() { echo; echo "=== $1 ==="; }

step "openapi: spectral lint"
if npx --yes @stoplight/spectral-cli lint openapi.yaml; then
  echo "PASS spectral"
else
  echo "FAIL spectral"; fail=1
fi

step "openapi: structural (refs, coverage, enums, traceability)"
if node scripts/check_consistency.mjs; then
  echo "PASS consistency"
else
  echo "FAIL consistency"; fail=1
fi

step "proto: buf build"
if npx --yes @bufbuild/buf build --path proto/agent.proto; then
  echo "PASS proto"
else
  echo "FAIL proto"; fail=1
fi

step "db: migrations clean + idempotent"
tmpdb="$(mktemp -t gate0.XXXX.db)"
trap 'rm -f "$tmpdb"' EXIT
if python3 db/migrate.py "$tmpdb" && python3 db/migrate.py "$tmpdb"; then
  echo "PASS migrations"
else
  echo "FAIL migrations"; fail=1
fi

echo
if [ "$fail" -eq 0 ]; then echo "GATE 0: PASS"; else echo "GATE 0: FAIL"; fi
exit "$fail"
