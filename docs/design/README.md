# Design history

The documents the system was built from, November 2026. They are kept as a record of decisions and are **not**
updated as the code changes; the current system is described in [../architecture.md](../architecture.md).
They are in Russian and are not translated.

`scripts/check_consistency.mjs` (part of `scripts/gate0.sh`) still checks the enums, requirement IDs, ports and
ADR section references in these files against `openapi.yaml`, the migrations and `scripts/install.sh`.

| Document | What |
|---|---|
| [dgx-spark-manager-spec.md](dgx-spark-manager-spec.md) | Specification v0.3: requirements RT-1…28, NF-1…10 |
| [adr/ADR-000-resheniya-etapa-0.md](adr/ADR-000-resheniya-etapa-0.md) | Stage 0 decisions (B1–B17), canonical enum tables |
| [adr/ADR-001-peresmotr-arhitektury-v0.3.md](adr/ADR-001-peresmotr-arhitektury-v0.3.md) | Architecture revision v0.3: containers, up to two nodes, local login, Prometheus, ports |
| [dev-plan.md](dev-plan.md) | Stages 1–7 with gates and acceptance criteria (all done) |
| [TESTING.md](TESTING.md) | Requirement → check traceability, 39/39 |
| [protocol-mtls-grpc.md](protocol-mtls-grpc.md) | Agent ↔ control plane protocol: mTLS, pairing, the bidirectional stream |
| [engine-isolation-arm64.md](engine-isolation-arm64.md) | One OCI image per `engine:version` on GB10 |
| [integrations.md](integrations.md) | Local login, Keycloak OIDC (not implemented), Hugging Face |
| [observability-metrics.md](observability-metrics.md) | Normalised inference metrics for vLLM and llama.cpp |
| [manifests.md](manifests.md) | Weights, environment and install-plan contracts |
| [mockups/](mockups/) | The four HTML mockups the dashboard was drawn from |
