# Architecture

AIPossum Manager runs LLMs and other model servers on one or two NVIDIA DGX Spark (GB10) machines. This page
describes the system as it is built today. The original design documents (specification v0.3, ADRs, the stage
plan) are kept in [`design/`](design/) as a historical record.

## Components

```mermaid
flowchart LR
  subgraph clients[Clients]
    B[Browser]
    A[Apps with a gateway key]
    M[MCP agents]
  end
  subgraph n1[Node 1: control node]
    CP[Control plane<br/>dgx-cp]
    AG1[Agent<br/>dgx-agent]
    GW[Gateway<br/>LiteLLM :4000]
    PG[(Gateway Postgres)]
    PR[(Prometheus)]
    E1[Engine containers<br/>vLLM · llama.cpp · ComfyUI]
  end
  subgraph n2[Node 2: optional]
    AG2[Agent<br/>dgx-agent]
    E2[Engine containers]
  end
  B -- HTTPS :8443 --> CP
  M -- HTTPS :8444 /mcp --> CP
  A -- :4000 or :8443/gateway/v1 --> GW
  CP -- proxy /gateway/v1 --> GW
  GW --> PG
  GW --> E1
  GW -- QSFP link --> E2
  AG1 -- mTLS gRPC :18443 --> CP
  AG2 -- mTLS gRPC over QSFP --> CP
  AG1 --> E1
  AG2 --> E2
  PR -- scrape --> E1
  PR -- scrape --> E2
  CP -- PromQL --> PR
```

| Component | What it is | Where it runs |
|---|---|---|
| **Control plane** (`cp/`, service `dgx-cp`) | Python 3.12, FastAPI, one process. REST API `/api/v1`, the dashboard, the `/gateway/v1` proxy, the ComfyUI/MCP proxy, the gRPC server for agents, the scheduler and all background jobs. | Node 1, systemd `--user` |
| **Registry** | SQLite (`data/registry.sqlite`), schema in `db/migrations/` (applied in order, never edited). Nodes, models, engines, weights, users, keys, alerts, operations, benchmark runs. | Node 1 |
| **Agent** (`agent/`, service `dgx-agent`) | Static Go binary. Opens one outbound mTLS gRPC stream to the control plane and has no inbound control port. Sends telemetry, runs engine containers through Docker, scans and downloads weights, applies network settings through NetworkManager, updates itself. | Every node |
| **Gateway** (`dgx-gateway`) | LiteLLM container, OpenAI-compatible API on `:4000/v1`. Virtual keys, routes with fallback, a request log. Models and keys live in its own Postgres (`dgx-gateway-db`), managed by the control plane, so starting or stopping a model does not restart the gateway. | Node 1 |
| **Prometheus** (`dgx-prometheus`) | The only metrics store (30 days). It finds engine targets through HTTP service discovery from the control plane; alert rules are generated from the registry. | Node 1 |
| **Engines** | One container per running model, from an image per `engine:version` (vLLM, llama.cpp, ComfyUI). Several versions of one engine can run side by side. Ports 18000–18999. | Any node |
| **Dashboard** (`ui/`) | React + Vite single-page app, served by the control plane. English/Russian, light/dark theme. | Browser |
| **Optional services** | SearXNG for web search in the test chat (`127.0.0.1:18888`), a Python sandbox container for benchmark code tests (no network). | Node 1 |

## Network and ports

Everything listens on `127.0.0.1` after a default install. `install.sh --lan` opens the dashboard, ComfyUI and the
gateway to the local network.

| Port | Service | Default | With `--lan` |
|---|---|---|---|
| 8080 | Dashboard and API over HTTP, `/gateway/v1` | 127.0.0.1 | unchanged |
| 8443 | Dashboard and API over HTTPS, `/gateway/v1` | 127.0.0.1 | 0.0.0.0 |
| 8444 | ComfyUI and MCP over HTTPS | 127.0.0.1 | 0.0.0.0 |
| 4000 | Gateway (LiteLLM), HTTP | 127.0.0.1 | 0.0.0.0 |
| 18443 | Agent channel, mTLS gRPC | 127.0.0.1 | unchanged |
| 15432, 9090, 9091 | Gateway Postgres, Prometheus, control plane metrics | 127.0.0.1 | unchanged |
| 18000–18999 | Engine containers | 127.0.0.1 (node 1) or the link address (node 2) | unchanged |

With two nodes, the second Spark is connected by a direct QSFP cable (for example `10.10.10.1` ↔ `10.10.10.2`).
The control plane also listens on its link address for pairing (`8080`) and the agent channel (`18443`). Engines on
node 2 listen on node 2's link address; the gateway, Prometheus, chat and benchmark reach them over the link.
Nothing new is opened on the LAN.

## Security model

- **Users:** local accounts (argon2id) with roles viewer, operator and admin. The dashboard uses an HttpOnly session
  cookie; scripts use short-lived JWTs (`dgx-cp admin-token` on the node). Login attempts are rate-limited.
- **Agents:** a cluster CA inside the control plane (`data/pki/`) issues each agent a leaf certificate (30 days,
  renewed automatically at 80%). Pairing uses a one-time code from the Nodes page (15 minutes); the code never crosses the network, both sides
  prove they know it. A revoked node is
  refused on every connect. A node that was off longer than its certificate lifetime is re-paired with "Reconnect".
- **Dashboard HTTPS:** a separate local root (`data/pki/web-ca.pem`) limited by NameConstraints to the node's names,
  `localhost` and the networks the node is in. Trust it once on your PC; the node certificate is reissued
  automatically. You can use your own certificate instead (`DGX_CP_TLS_CERT`, `DGX_CP_TLS_KEY`).
- **Gateway clients:** LiteLLM virtual keys, created and rotated on the gateway page. On `:4000` they travel
  unencrypted; over a network prefer `https://<node>:8443/gateway/v1`.
- **ComfyUI and MCP:** dashboard login in the browser, or a per-instance agent key (`dgxk_…`) that reaches only the
  batch API and `/mcp`.
- **Secrets at rest:** Hugging Face tokens and other secrets are encrypted with AES-GCM (`data/keys/secrets.key`).
- **Node policy:** the agent checks every command against the node's own rules in `policy.json` (allowed folders,
  images, whether the dashboard may update the agent). Keys and the manager's own files are always closed.
- **Backups:** encrypted with an [age](https://age-encryption.org) key whose secret part is not kept on the node
  (`dgx-cp backup-key new`).
- **Releases:** packages are signed by the owner; the manager verifies the signature before a one-click update.

See [SECURITY.md](../SECURITY.md) before exposing a node to a network you don't control.

## Model lifecycle

1. **Engine.** An environment is a container image for `engine:version`. It is pulled, built from `docker/`, or
   copied from node 1 to node 2 when only node 1 has it.
2. **Weights.** A model's weights are local (a folder on the node), from Hugging Face (file or snapshot, with an
   optional encrypted token) or from a URL. The agent downloads them into the weights cache and checks hashes.
   Speculative decoding drafts are downloaded the same way.
3. **Placement.** The scheduler picks a node that has the engine and enough free memory (GB10 unified memory;
   CUDA needs *free*, not *available*, memory, so the agent first drops cached weight files from the page cache). It prefers the node that
   already has the weights.
4. **Start.** The agent checks the command against the node's `policy.json`, starts the container with the generated
   arguments, mounts and JIT caches (without extra Linux capabilities, with `no-new-privileges`), and reports
   health. The start deadline is extended while the engine is still compiling kernels.
5. **Serve.** A published model appears in the gateway under its public name. Metrics go to Prometheus.
6. **Relocation.** If a node stops sending heartbeats for 30 seconds, its models are marked `needs_relocation` and
   moved to the other node when they fit. When the lost node returns, its leftover containers are stopped.
7. **Thermal policy.** Per-sensor limits: a warning blocks new starts, a critical temperature stops unprotected
   models. Models published in the gateway are protected by default.

## Operations

- **Install and upgrade:** `scripts/release.sh` builds an offline package; `install.sh` installs or upgrades it into
  `~/dgx` as systemd user services. An upgrade that fails is rolled back. See [install.md](install.md).
- **One-click updates:** the manager checks GitHub once a day for a new release. An admin updates from the Nodes
  page; if the new version does not start or the agent does not reconnect, the previous version, settings and
  registry are restored. Agents on other nodes are updated from the same page and roll back on their own.
- **Backups:** the registry, keys, cluster CA and gateway database are backed up nightly into `data/backups/`
  (14 kept), encrypted once a backup key is set; `scripts/spark/restore.sh` restores them. See
  [install.md](install.md#backups).
- **Offline kit:** `scripts/kit.py export|verify|import` copies a package, engine images, weights and warm JIT
  caches to an external drive and restores them on a node without internet.
- **Node network:** Wi-Fi and IPv4 settings from the Nodes page, applied under a NetworkManager checkpoint that
  rolls back after 90 seconds unless confirmed. The QSFP link is never changed.
- **Observability:** node and model charts, alerts (the control plane polls Prometheus), a request log from the
  gateway, JSON logs with a `trace_id` (`journalctl --user -u dgx-cp`).

## Repository layout

| Path | What |
|---|---|
| `cp/` | Control plane (Python) |
| `agent/` | Node agent (Go) |
| `ui/` | Dashboard (React + Vite) |
| `db/migrations/` | Registry schema |
| `docker/` | Engine image recipes for GB10 |
| `scripts/` | `release.sh`, `install.sh`, `kit.py`, node scripts in `scripts/spark/` |
| `openapi.yaml`, `proto/agent.proto` | REST and gRPC contracts |
| `docs/` | This documentation; `docs/design/` holds the original design documents and UI mockups |
