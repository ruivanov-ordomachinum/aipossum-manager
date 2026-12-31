# dgx-agent — агент узла

Go, один исходящий mTLS-поток к CP:18443 (ADR-001 §7). Входящих портов нет.

```bash
# на узле: код из UI (Узлы → Добавить), TTL 15 мин
sudo dgx-agent join --cp https://<cp>:8443 --code <pairing_code> --cacert /path/to/nginx.pem
sudo dgx-agent run                      # systemd-юнит — Этап 6
```

Состояние — `/etc/dgx/agent` (`--state-dir`): `node.pem` (leaf + ключ, 0600), `ca.crt` (pinned CA CP),
`agent.json`. Агент проверяет CP по цепочке до pinned CA и SAN `spiffe://dgx.local/cp`, а не по имени хоста.
Leaf живёт 30 суток (`DGX_LEAF_TTL_S` у CP) и продлевается на 80% TTL; если агент был выключен дольше —
«Узлы» → «Переподключить» и `join --force` с новым кодом.

Сборка для Spark: `GOOS=linux GOARCH=arm64 CGO_ENABLED=0 go build -o dgx-agent ./cmd/dgx-agent`.
Сквозная проверка без железа: `scripts/e2e_stage1.sh`.
