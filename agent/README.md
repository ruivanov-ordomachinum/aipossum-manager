# dgx-agent — node agent

A static Go binary, one per node. It opens a single outbound mTLS gRPC stream to the control plane
(`:18443`) and has no inbound control port. Over that stream it sends telemetry and runs commands: engine
containers through Docker, weights scan/download/delete, network settings through NetworkManager, self-update.
Protocol: [`../proto/agent.proto`](../proto/agent.proto).

```bash
GOOS=linux GOARCH=arm64 CGO_ENABLED=0 go build -o dgx-agent ./cmd/dgx-agent
go test ./...
```

Normally `scripts/install.sh` installs it as the systemd user service `dgx-agent` and pairs it: on the control node
automatically, on a second node with `bash install.sh --join <link address of node 1> --code <code>`, where the
one-time code comes from the dashboard (Nodes → Add node, valid for 15 minutes).

By hand:

```bash
dgx-agent join --state-dir ~/dgx/agent-state --cp http://10.10.10.1:8080 --grpc 10.10.10.1:18443 \
  --code <code> [--cacert cp.pem | --insecure-bootstrap] [--force]
dgx-agent run --state-dir ~/dgx/agent-state
```

The state directory holds the node key and leaf certificate (0600), the pinned cluster CA and `agent.json`.
The agent checks the control plane against the pinned CA and the SAN `spiffe://dgx.local/cp`, not the host name.
The leaf lives 30 days and is renewed at 80%. A node that was off longer than that is re-paired: Nodes →
"Reconnect", then `join --force` with the new code.

Environment: `DGX_AGENT_BIND` (address engines listen on; on node 2, its link address), `DGX_AGENT_SCOPE`
(container label for a second installation on the same node).

End-to-end check without hardware: `scripts/e2e_stage1.sh`.
