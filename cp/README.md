# dgx-cp — Control Plane

FastAPI-сервис (ADR-001). Контракт — `../openapi.yaml`, реестр — `../db/migrations`.

```bash
cd cp && uv venv && uv pip install -e '.[dev]'
.venv/bin/ruff check . && .venv/bin/pytest -q

export DGX_DATA_DIR=/var/lib/dgx           # реестр, ключ JWT, CA (pki/ca.key 0600)
dgx-cp migrate
dgx-cp create-admin --username admin       # пароль ≥ 12 символов, спросит дважды
dgx-cp serve --host 127.0.0.1 --port 8080  # снаружи — nginx :8443 (deploy/compose)
```

UI: `cd ../ui && npm ci && npm run build` — CP отдаёт `ui/dist` сам (`DGX_UI_DIR`).

Этап 1: `/healthz`, `/readyz`, `/auth/{login,logout,me}`, `/users`, `/nodes`, `/pair`, `/operations`.
`DGX_COOKIE_SECURE=0` — только для разработки без TLS.

gRPC агентов: `DGX_GRPC_LISTEN` (по умолчанию `0.0.0.0:18443`, mTLS, CA в `pki/`). Stubs — `scripts/gen_proto.sh`.
