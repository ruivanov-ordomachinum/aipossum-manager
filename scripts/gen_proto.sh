#!/usr/bin/env bash
# Генерация stubs из proto/agent.proto для CP (Python) и агента (Go). Результат коммитится;
# CI сверяет, что сгенерированный код совпадает с proto (job proto-stubs).
# Нужны: cp/.venv с grpcio-tools; protoc-gen-go v1.36.5 и protoc-gen-go-grpc v1.5.1 в PATH.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-cp/.venv/bin/python}

mkdir -p cp/dgx_cp/pb agent/proto/dgxv1
"$PY" -m grpc_tools.protoc -I proto --python_out=cp/dgx_cp/pb --grpc_python_out=cp/dgx_cp/pb proto/agent.proto
# grpc_tools генерирует абсолютный импорт — делаем относительным внутри пакета dgx_cp.pb
sed -i 's/^import agent_pb2 as agent__pb2$/from . import agent_pb2 as agent__pb2/' cp/dgx_cp/pb/agent_pb2_grpc.py
[ -f cp/dgx_cp/pb/__init__.py ] || echo '"""Сгенерировано scripts/gen_proto.sh из proto/agent.proto — не редактировать."""' > cp/dgx_cp/pb/__init__.py

"$PY" -m grpc_tools.protoc -I proto \
  --go_out=agent/proto/dgxv1 --go_opt=paths=source_relative \
  --go-grpc_out=agent/proto/dgxv1 --go-grpc_opt=paths=source_relative \
  proto/agent.proto
echo "OK: stubs обновлены"
