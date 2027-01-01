# Security

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub's "Report a vulnerability" button (Security tab of this
repository). Do not open a public issue for them.

## Deployment notes

- **Operators and admins effectively control the node.** They choose container images, commands and mounts, and the agent's
  user is in the `docker` group, which is equivalent to root. Give those roles only to people you would give a shell.
- The agent checks the control plane's commands against the node's own rules: folders, images, and whether the dashboard
  may update the agent (`policy.json`, see `docs/install.md`). Keys and system folders are always closed. Engines run
  without extra Linux capabilities and with `no-new-privileges`, but on the host network, so they can reach services on
  127.0.0.1. This limits damage from a stolen control plane; it is not a sandbox. By default the control plane can also
  replace the agent, so set `"agent_update": false` if you don't want to trust it with that.
- By default everything listens on 127.0.0.1 only. `install.sh --lan` opens three ports to the network: `:8443` (dashboard,
  HTTPS), `:8444` (ComfyUI and its MCP server, HTTPS) and `:4000` (model gateway, plain HTTP, so client keys are readable
  on the wire). Over a network, prefer the same gateway at `https://<node>:8443/gateway/v1`. The installer prints every
  listening address at the end. The manager is built for a trusted LAN: don't expose these ports to the internet.
- With a second node (`--link-addr`), the CP also listens on the direct-link address: `:18443` (mTLS) and `:8080` (HTTP,
  used for pairing). The pairing code is never sent: both sides prove that they know it, and the agent rejects a changed
  answer. Locally built engine images are also copied over this HTTP port without a signature, so use a direct cable, not
  a shared network.
- Behind your own reverse proxy, set `DGX_TRUSTED_PROXIES` in `cp.local.env`. Forwarded client addresses are ignored otherwise.
- Secrets are generated on the node and never leave it: `~/dgx/admin.pw`, `data/gateway/*.env` (gateway master
  key, DB password), `data/keys/secrets.key` (encrypts HF tokens), `data/pki/*.key`. All are 0600. Keep them out
  of version control. The nightly backups in `data/backups` contain these keys. Run `dgx-cp backup-key new` to encrypt
  them with a key that is not stored on the node; until then they are unencrypted, so protect every copy.
- Change the initial admin password after the first login. Upgrades and node scripts don't need it.
- A saved download token is sent only to its own hosts (Hugging Face by default) and only over HTTPS.
- HTTPS uses a local root `data/pki/web-ca.pem`. Its NameConstraints allow only the node's names, `localhost` and the
  networks the node is in (roots created before 0.4.3: all private addresses and `.local`). Trust that root on your PC
  instead of disabling certificate checks, or use your own certificate (`DGX_CP_TLS_CERT`, `DGX_CP_TLS_KEY`).
- Agents connect to the CP over mTLS with certificates from the CP's own cluster CA, so a node can be revoked
  from the dashboard.
- Code written by models during benchmarks runs in a network-less Docker sandbox with CPU and time limits.
- Once a day the manager asks `api.github.com` for the latest release number, so it can tell an admin about a new version.
  The request carries no data about the installation, and nothing is downloaded or installed. Turn it off on the Nodes
  page or with `DGX_UPDATE_CHECK=0` in `cp.local.env`.
- An update starts only when an admin presses the button. The manager installs a package only if its checksum is signed
  with the release key built into the running version (`cp/dgx_cp/relsig.py`) and its version is newer. That key is not
  kept on GitHub, so access to the repository alone is not enough to ship an update.
- Dependency and image scanning: `.github/workflows/security.yml` (pip-audit, govulncheck, npm audit) and
  `scripts/spark/vulncheck.sh` (trivy on the node).
