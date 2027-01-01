# dgx-cp — control plane

Python 3.12, FastAPI, one process: REST API `/api/v1` (contract: [`../openapi.yaml`](../openapi.yaml)), the dashboard
from `ui/dist`, the `/gateway/v1` proxy to LiteLLM, the ComfyUI/MCP proxy, the gRPC server for agents and the
background jobs (scheduler, relocation, thermal policy, alerts, backups, update checks, benchmarks).
See [../docs/architecture.md](../docs/architecture.md).

```bash
cd cp && uv venv && uv pip install -e '.[dev]'
.venv/bin/ruff check . && .venv/bin/pytest -q

export DGX_DATA_DIR=$HOME/dgx-dev/data     # registry.sqlite, keys/, pki/ (cluster CA and dashboard CA)
dgx-cp migrate
dgx-cp create-admin --username admin       # password of at least 12 characters, asked twice
DGX_COOKIE_SECURE=0 dgx-cp serve --host 127.0.0.1 --port 8080   # COOKIE_SECURE=0 only for local HTTP development
```

Other commands: `dgx-cp admin-token` (a 15-minute API token for node scripts), `dgx-cp verify-package <file>.tar`
(checks a downloaded release signature), `dgx-cp gateway-plan` (whether this code would restart the running gateway).

On a node the control plane is installed by `scripts/install.sh` as the systemd user service `dgx-cp`, with
settings in `~/dgx/cp.env` and your overrides in `~/dgx/cp.local.env`. Useful variables: `DGX_GRPC_LISTEN`
(agent channel, default `0.0.0.0:18443`; the installer sets loopback plus the link address), `DGX_CP_TLS_LISTEN`
(HTTPS), `DGX_METRICS_LISTEN` (`127.0.0.1:9091`), `DGX_PROMETHEUS_URL`, `DGX_LITELLM_URL`, `DGX_LOG_FORMAT=text`.

gRPC stubs: `scripts/gen_proto.sh`.
