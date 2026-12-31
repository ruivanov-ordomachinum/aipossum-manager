# ComfyUI in the manager

ComfyUI runs as a managed engine (`comfyui`): a container on the node you choose, with a memory reservation,
started and stopped from the Models page. The ComfyUI models folder is managed on the Weights page.

## Access

The manager serves ComfyUI on its own HTTPS port (default `8444` on the dashboard's HTTPS address;
`DGX_COMFY_LISTEN=host:port` in `cp.local.env` overrides it, `off` disables it). The certificate is the dashboard's.

- Browser: `https://<host>:8444/<model name>/`. You sign in the same way as the dashboard (operators and admins).
- Agents and scripts: create an agent key on the ComfyUI model card, then send `Authorization: Bearer dgxk_…`.
  - The key reaches only the batch API: `prompt`, `queue`, `history`, `view`, `upload/image`, `object_info`,
    `interrupt`, `free` and `ws`, under `https://<host>:8444/<model name>/api/…`.
  - The ComfyUI pages, settings and Manager are not reachable with a key.

## MCP server for agents

`https://<host>:8444/mcp` speaks MCP over Streamable HTTP (JSON responses, no SSE) and uses the same agent key.

```sh
claude mcp add --transport http comfyui https://<host>:8444/mcp --header "Authorization: Bearer $COMFY_KEY"
```

Node.js clients need to trust the dashboard root: `NODE_EXTRA_CA_CERTS=web-ca.pem`.

Workflows come from ComfyUI itself:

1. Save the workflow in the ComfyUI UI.
2. Run that same workflow there once and let it finish successfully.

Its API graph from that run becomes a template. The template is pinned in `user/<user>/dgx-templates/`, so it
survives a ComfyUI restart. A newer successful run in the UI replaces it; templates pinned with `pin_run` stay as they are.

Runs are matched to saved workflows by the graph itself, because ComfyUI's built-in templates often share one workflow id.
Running a template and then saving it unchanged also works. If you edited a workflow heavily without saving it, save it and
run it again, or use `pin_run`.

Nodes that call paid comfy.org APIs (OpenAI and others) use the comfy.org sign-in of the browser session, so they don't
work in agent runs.

| Tool | What it does |
|---|---|
| `list_workflows` | Lists saved workflows and pinned templates. When `runnable` is false, `reason_text` says why (`not_run`, `run_failed`). `unsaved_runs` lists graphs that were run but never saved. |
| `recent_runs` | Lists recent runs from the UI and from agents: status, node error, which workflow, output files. |
| `describe_workflow` | Lists the inputs you can change, keyed as `<node id>.<input>` or `<node title>.<input>`, with their current values. |
| `run_workflow` | Queues runs. Takes `params`, or `batch` (a list of params objects), plus `count`. When it queues more than one run, seeds are randomized unless `randomize_seed` is false. |
| `get_results` | Returns each run's status and its output files as proxy URLs, which you fetch with the same key. `wait_s` waits for the runs to finish; `inline_images` returns up to 8 images in the response. |
| `upload_image` | Uploads an input image for `LoadImage`. |
| `queue_status` | Shows the running and pending queue and free VRAM. |
| `pin_run` | Pins a specific successful run as a named template, including a run of an unsaved workflow. |

Every tool takes an optional `instance` (the ComfyUI model name). You only need it when more than one ComfyUI is running.
