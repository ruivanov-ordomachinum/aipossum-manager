# Dashboard guide

The dashboard opens at `https://<node>:8443` (or `https://localhost:8443` through a tunnel). Sign in with the account
the installer created (`admin`, password in `~/dgx/admin.pw`) and change the password. The language (English or
Russian) and the theme (light, dark or system) are chosen in the top bar and saved per user.

**Roles.** *Viewers* see everything except secrets. *Operators* also start and stop models, use the chat and run
benchmarks. *Admins* also manage nodes, engines, gateway keys, users, the node network and updates.

## Overview

The state of the whole cluster at a glance: health, memory, temperature and load for every node, active models, and
the **Cluster load** chart with one line per node (GPU, CPU, memory, temperature) or per model (tokens per second).
A grey dashed line is the cluster total.

## Models

Every model is a card with its status, node, engine, memory budget and charts (throughput, latency, time to first
token, cache hits, speculative acceptance).

- **Create** a model: pick an engine environment, the weights (a local folder, a Hugging Face file or snapshot, or a
  URL), the memory budget, engine arguments and default sampling settings. For speculative decoding, add a draft model
  (local or Hugging Face); methods such as DFlash and DSpark are detected from the draft.
- The readiness checklist shows what is still missing: weights, environment, memory. Before a start the manager checks
  that the model fits into free memory on the node.
- **Start**, **Stop**, **Restart**. Parameters can be changed while the model is stopped.
- **Publish** makes the model visible to gateway clients under its public name. Published models are protected from
  thermal stops by default. Renaming a published model restarts the gateway for a few seconds.
- **Replicas** run the same model on the second node; the gateway spreads requests between them.
- If a node is lost, its models are moved to the other node when they fit (relocation).
- **Open in chat** on a card opens the test chat with that model.

## Chat

A test chat for operators and admins: talk to a model directly or through the gateway, choose the reasoning mode for
thinking models, see context usage, retry, copy, and export the conversation as Markdown. Optional web search (🌐) uses
your own SearXNG on the node and needs a model with tool calling.

## Requests

The gateway request log (model, key, status, tokens, latency), plus two admin sections:

- **Gateway keys:** create keys for client apps, limit them to models, rotate them (the old key keeps working for an
  hour) and revoke them.
- **Gateway routes:** one public name for several models, with weights or an order for fallback.

## Benchmark

Speed (code, prose, long context, a concurrency curve with 1/2/4/8 clients), needle in a haystack, code tests in a
sandbox without network, and quality sets (GSM8K, MMLU-Pro, IFEval). Results are kept in the history for comparison.
A protected model that serves clients is tested gently: no heavy tests, a quiet period first, and the run stops if
client traffic arrives.

## Weights

The weights library of every node: what is on disk, which models use it, and how much space it takes. Download
weights in advance from Hugging Face or a URL, and delete weights no model uses. Hugging Face tokens are stored
encrypted. The ComfyUI models folder is managed here too.

## Engines

Engine environments (`engine:version` container images) and where they are installed: install on a node, see memory
by environment, and uninstall environments no model needs. Images built locally on one node are copied to the other
automatically.

## Nodes

- **Add node** gives a one-time pairing code for the second Spark (see [install.md](install.md#a-second-node-two-sparks-direct-qsfp-link)).
- **Reconnect** re-pairs a node that was off longer than its certificate lifetime, keeping its identity.
- **Network** changes Wi-Fi and IPv4 settings with automatic rollback (see [install.md](install.md#node-network-from-the-dashboard-wi-fi-ipv4)).
- **Manager version** shows the installed version, checks for new releases and updates the manager and the agents
  with one click, with automatic rollback.

## Alerts

Open alerts and their history (temperature, memory, disk, node lost), and the **thresholds** that trigger them. A
warning temperature blocks new starts; a critical one stops models that are not protected.

## Users

Admins create users, set their roles, reset passwords and disable accounts. The last active admin cannot be disabled.

## ComfyUI

ComfyUI runs as a model of the `comfyui` engine and has its own page at `https://<node>:8444/<model name>/`. Agents can
drive it through the MCP server. See [comfyui.md](comfyui.md).
