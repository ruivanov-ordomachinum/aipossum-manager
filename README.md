# AIPossum Manager for NVIDIA DGX Spark

**English** · [Русский](docs/i18n/ru/README.md) · [Deutsch](docs/i18n/de/README.md) · [Français](docs/i18n/fr/README.md) · [Español](docs/i18n/es/README.md) · [Italiano](docs/i18n/it/README.md) · [Português](docs/i18n/pt/README.md) · [中文](docs/i18n/zh/README.md) · [日本語](docs/i18n/ja/README.md) · [한국어](docs/i18n/ko/README.md)

A self-hosted control plane for running LLMs and ComfyUI on one or two NVIDIA DGX Spark (GB10) machines.
You get a web dashboard, model lifecycle management, isolated vLLM and llama.cpp engines in containers, and an
OpenAI-compatible LiteLLM gateway with API keys. Telemetry, alerts and a benchmark suite are included.

> Independent community project. Not affiliated with, endorsed or supported by NVIDIA. "NVIDIA" and "DGX Spark"
> are trademarks of NVIDIA Corporation.

**[Try the live demo](https://ruivanov-ordomachinum.github.io/aipossum-manager/)**: the real dashboard in your browser, running on made-up data from two Sparks. Nothing to install.

## Features

- **Dashboard (10 languages, light/dark):** nodes, GPU/CPU/memory/temperature charts, per-model throughput, alerts.
- **Models:** create from local weights or Hugging Face. Start, stop, restart, health checks, a memory-fit check
  before start, automatic relocation when a node is lost, replicas across two nodes, protected models.
- **Engines:** vLLM and llama.cpp as container images built for GB10 (`docker/`), plus speculative decoding
  (DFlash/DSpark/EAGLE drafts). The `scripts/spark/vllm-update.py` script adds a new vLLM release or nightly in one command.
- **ComfyUI:** image and video generation next to your LLMs, behind the same sign-in, with an MCP server for AI agents. [More below](#comfyui).
- **Weights library:** scan, download and delete model weights per node; Hugging Face tokens are stored encrypted.
- **Gateway:** LiteLLM on `:4000/v1` with its own Postgres, virtual keys (create, rotate, scopes), routes with
  fallback and a request log.
- **Chat and benchmark pages:** test chat (direct or via the gateway, optional web search through your own SearXNG),
  benchmarks for speed, needle-in-a-haystack, code tests in a sandbox, GSM8K, MMLU-Pro and IFEval.
- **Operations:** thermal policy, nightly backups (optionally encrypted), an offline kit for air-gapped installs (`scripts/kit.py`),
  manager and agent updates from signed releases, from the dashboard or the console (a broken version is rolled back), node network settings
  (Wi-Fi/IPv4 with automatic rollback), HTTPS on the LAN with a name-constrained local CA.

## ComfyUI

Image and video generation runs under the same manager as your LLMs:

- **Starts and stops like a model**, on the node you choose. You set how much memory to keep for it, and the manager counts that
  together with the LLMs before it starts anything.
- **Opens behind the dashboard sign-in** at `https://<node>:8444/<model name>/`, for operators and admins.
- **Model files** are on the Weights page: sorted by category, downloaded from Hugging Face, Civitai or a link. The page also
  shows which models your saved workflows are missing.
- **AI agents** use the built-in MCP server at `https://<node>:8444/mcp`: they run your saved workflows with new prompts and
  settings, queue batches and collect the results. An agent key gives access to generation only, not to the ComfyUI pages.

To set it up, run `bash scripts/spark/build-comfyui.sh` on the node (about 10 minutes) and add the image on the Engines page. Then set the
models folder on the Weights page and create a model with the `comfyui` engine. ComfyUI-Manager is not included, so custom
nodes need your own image. Details: [`docs/comfyui.md`](docs/comfyui.md).

## Requirements

- NVIDIA DGX Spark or another GB10 system on DGX OS (Ubuntu 24.04, arm64), with an NVIDIA driver and Docker.
  `nvidia-smi` must work.
- Python ≥ 3.12 with venv, systemd user services (`loginctl enable-linger`), ≥ 10 GB free disk plus space for
  models and engine images.
- Up to two nodes; a second Spark joins over a direct QSFP link.

## Quick start

On an arm64 machine with Docker and internet access (the Spark itself is fine):

```bash
bash scripts/release.sh             # builds dist/dgx-spark-manager-<version>-<commit>-arm64.tar
tar -xf dist/dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check             # checks only, changes nothing
bash install.sh                     # installs into ~/dgx as systemd --user services, reachable from this machine only
bash install.sh --lan               # the same, open to the local network: dashboard :8443, ComfyUI :8444, gateway :4000
```

Releases after v0.4.0 also have a ready-made package without images under Assets, for nodes with internet access.

The first admin password is in `~/dgx/admin.pw` (0600). The dashboard is served at `https://localhost:8443` and
the gateway at `http://localhost:4000/v1`; with `--lan`, replace `localhost` with the node's address. Without it, use a tunnel:
`ssh -L 8443:127.0.0.1:8443 <user>@<node>`. Run the same script to upgrade; a failed upgrade rolls back. Your own settings go in `~/dgx/cp.local.env`.

Engine images are not published. Build them on the node, either from `docker/` or with
`scripts/spark/vllm-update.py`, `build-llamacpp.sh` and `build-comfyui.sh` in `scripts/spark/`, then add them on the Engines page.

The full guide is in [`docs/install.md`](docs/install.md). It covers upgrades, a second node, HTTPS trust on
Windows and an air-gapped install.

Internal names (`dgx-cp`, `dgx-agent` services, `~/dgx`, `dgx-kit/*` images) predate the AIPossum name and are kept
for compatibility with existing installs.

## Repository layout

| Path | What |
|---|---|
| `cp/` | Control plane (Python, FastAPI): REST API, scheduler, gateway management |
| `agent/` | Node agent (Go): telemetry, containers, weights; mTLS gRPC to the CP |
| `ui/` | Dashboard (React + Vite) |
| `db/migrations/` | SQLite registry schema |
| `docker/` | Engine images for GB10 |
| `scripts/` | Release, install, offline kit, node scripts (`scripts/spark/`) |
| `openapi.yaml`, `proto/` | REST and gRPC contracts |

How the parts fit together: [`docs/architecture.md`](docs/architecture.md). A tour of the pages: [`docs/user-guide.md`](docs/user-guide.md). All documentation: [`docs/`](docs/README.md).
The original design documents and UI mockups are kept in [`docs/design/`](docs/design/), in Russian.

## Development

```bash
cd cp && python -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/pytest -q
cd agent && go test ./...
cd ui && npm ci && npm run build
bash scripts/gate0.sh               # contract consistency checks
```

## Security

Read [SECURITY.md](SECURITY.md) before exposing a node to a network you don't control.

## Acknowledgements

Greetings and respect to [q-a-z](https://github.com/q-a-z), the author of **[DGX-kit](https://github.com/q-a-z/dgx-kit)**.
It is the project that inspired this one: we ran our own Spark on it first, and it showed how good a self-hosted dashboard
for this machine can be. The ideas of keeping every model behind one OpenAI-compatible LiteLLM address and of testing models
right from the dashboard come from there. Take a look at it, and thank you!

AIPossum Manager is a separate project. Please report its bugs here, not to DGX-kit.

## License

[Apache License 2.0](LICENSE).
