# Installing AIPossum Manager on DGX OS

One command, with or without internet access. There are two steps: build a package where you have internet, then
install it on the node.

## 1. The package (`scripts/release.sh`)

On an arm64 machine with Docker and internet access (the Spark itself is fine, from the source directory):

```bash
bash scripts/release.sh                                   # code, agent, UI, Python wheels, service images
bash scripts/release.sh --engine vllm/vllm-openai:v0.30.0 # plus engine images, for a node with no network at all (tens of GB)
bash scripts/release.sh --no-images                       # no images: install.sh pulls the same versions itself
```

For every release after v0.4.0, GitHub also builds a package without images: Releases → Assets. Next to it are a
checksum (`.sha256`) and the owner's signature (`.sha256.sig`). On a node that already runs the manager, check a
downloaded package with `~/dgx/.venv/bin/dgx-cp verify-package <package>.tar`. Before the first install, use OpenSSH:

```bash
P=dgx-spark-manager-<version>-<commit>-arm64.tar
echo 'aipossum-release ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINvpRNirDlhEJiYFVUrCFUdNaIABqjU3f0VY/QCfTr3E' > signers
ssh-keygen -Y verify -f signers -I aipossum-release -n aipossum-release -s $P.sha256.sig < $P.sha256 && sha256sum -c $P.sha256
```

The result is `dist/dgx-spark-manager-<version>-<commit>-arm64.tar`. It contains:

| | |
|---|---|
| `agent/dgx-agent` | the static agent binary |
| `ui/dist` | the built dashboard |
| `wheels/` | the control plane and all its dependencies (cp312, aarch64), for `pip install --no-index` |
| `cp/`, `db/`, `scripts/`, `openapi.yaml` | control plane sources, migrations, helper scripts |
| `images/` + `manifest` | `docker save` of the service images: the gateway (LiteLLM), Postgres 16, Prometheus, the benchmark sandbox python:3.12-slim, SearXNG; with `--engine`, the engines too |
| `install.sh`, `SHA256SUMS`, `VERSION` | installer, checksums, version |

## 2. Installing (`install.sh`)

As a regular user in the `docker` group (not root):

```bash
tar -xf dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check     # checks only, changes nothing
bash install.sh             # installs into ~/dgx; running it again with the same or a newer package upgrades
```

**New versions.** Once a day the manager asks GitHub for the latest release number and shows admins a
"Version … is available" bar. GitHub only sees the request's address; nothing is downloaded or installed on its own.
To turn it off: Nodes → "Manager version", or `DGX_UPDATE_CHECK=0` in `cp.local.env`.

**One-click update** (admins): Nodes → "Manager version" → "Update to …". The manager downloads the release package,
checks the owner's signature and installs it with the same `install.sh`. The dashboard is unavailable for a minute
or two; models and the gateway keep running. If the new version needs to restart the gateway, it asks first. If the
new version does not start, is not ready, or the node's agent does not reconnect within three minutes, the previous
program, settings and registry come back; the same happens after a power loss in the middle of an install. On a node
without internet, use "Update from file…" with the three files from the release page (`.tar`, `.sha256`,
`.sha256.sig`); if the release changes the Prometheus version, load its image beforehand. The install log is
`data/updates/install.log`. The button exists only on installs made from a package (`install.sh`). Agents on other
nodes are then updated from the same Nodes table.

Verify a downloaded package with its signature (section 1): `SHA256SUMS` inside the archive protects against
corruption, not against substitution.

Checks: arm64, Docker without sudo, the nvidia runtime, python3 ≥ 3.12 with venv, ≥ 10 GB of disk, free ports
(control plane 8080, HTTPS 8443, ComfyUI/MCP 8444, gRPC 18443, gateway 4000 and its database 15432, Prometheus
9090/9091), systemd `--user`, linger, the package checksums. The `--dir` directory must be new, empty or a previous
install; the installer changes nothing in a directory that belongs to something else.

Then: `docker load` of the images → code into `~/dgx` → a venv from the package's wheels → `cp.env` → the gateway's
own Postgres (`dgx-gateway-db`, 127.0.0.1:15432) and master key (generated on the node, `data/gateway/*.env`, 0600) →
the first admin (password in `~/dgx/admin.pw`, 0600) → the `dgx-cp` and `dgx-agent` units (systemd `--user`) →
agent pairing → `/readyz` and the node online. Secrets are never printed. If the install is interrupted, run the
same command again: every step checks its own result and continues from where it failed.

**Upgrade** — the same `install.sh` from a new package. Services stop, the registry is copied to
`data/backups/pre-upgrade-*.sqlite` (with the previous `cp.env` next to it) and the code is replaced. `data/`, keys,
the agent state, users, all addresses and ports and the gateway image are kept, so gateway clients notice nothing.
Models and the gateway are containers; an upgrade does not restart them. The admin password is not needed.

Since 0.4.3 an upgrade from the console is as safe as the button: the previous version is set aside first, and if the
new one does not start, is not ready or its agent does not reconnect, the previous program, settings and registry come
back. Ctrl+C also brings them back; a dropped SSH session does not interrupt the upgrade.

**Who listens after install** (the installer prints the same list):

| Address | What | With `--lan` |
|---|---|---|
| `127.0.0.1:8080` | dashboard and API over HTTP, gateway through the control plane at `/gateway/v1` | unchanged |
| `127.0.0.1:8443` | dashboard over HTTPS, also `/gateway/v1` | `0.0.0.0` |
| `127.0.0.1:8444` | ComfyUI and MCP over HTTPS | `0.0.0.0` |
| `127.0.0.1:4000` | model gateway (LiteLLM), HTTP | `0.0.0.0` |
| `127.0.0.1:18443` | agent channel, mTLS | unchanged |
| `127.0.0.1:15432`, `9090`, `9091`, `18000…` | gateway database, Prometheus, control plane metrics, model engines | unchanged |

By default nothing is reachable from the network. From a PC, use a tunnel:
`ssh -L 8443:127.0.0.1:8443 <user>@<node>` and open `https://localhost:8443`. To open the node to the local
network: `bash install.sh --lan` (close again with `--no-lan`); one by one: `--https ADDR:PORT|off`,
`--comfy ADDR:PORT|off`, `--gateway-host ADDR`. On `:4000` client keys travel unencrypted; over a network
`https://<node>:8443/gateway/v1` is safer. `--link-addr` additionally opens 8080 and 18443 on the direct link address.

**Your own control plane settings** go in `~/dgx/cp.local.env` (`KEY=value` lines, then
`systemctl --user restart dgx-cp`). They override `cp.env`, and upgrades never change this file; lines added to
`cp.env` earlier are moved there automatically. Examples: `DGX_LOG_FORMAT=text` for a text log instead of JSON
(`journalctl --user -u dgx-cp`); `DGX_TRUSTED_PROXIES=10.0.0.5` for the address of your own reverse proxy, the only
source from which the control plane accepts `X-Forwarded-For` and `X-Forwarded-Proto`. The proxy must pass the
original `Host`, because `Origin` is checked against it.

**Once, with sudo:** `sudo loginctl enable-linger $USER` (services start at boot without a login); if venv is
missing, `sudo apt install python3-venv`; if Docker needs sudo, `sudo usermod -aG docker $USER`. The user must be in
the docker group **before** `user@UID` (the systemd `--user` manager) starts; otherwise your shell can use Docker but
the agent cannot ("permission denied … docker.sock" when installing an environment). install.sh checks this and asks
for `sudo reboot` (or `sudo systemctl restart user@$(id -u)`). On an air-gapped node, environments with the pull
source (for example `llama.cpp:cuda13` from ghcr.io) cannot be installed; use images from the package or kit
(`docker images | grep dgx-kit`, source build).

**Options:** `--dir`, `--cp-port`, `--grpc-port`, `--gateway-port 0` (no gateway), `--no-prometheus`, `--node-name`,
`--suffix` (own unit names and agent container label, for a second install next to the first), addresses above.

**Uninstall:** `bash install.sh --uninstall` stops and removes everything that belongs to this install: units, the
gateway, its database, Prometheus, the chat search service and model containers (`--keep-models` keeps them). The
data directory and Docker volumes stay, and their list is printed at the end; running `install.sh` again continues
with them. `--uninstall --purge` also deletes the data (registry, keys, backups, volumes) after a confirmation
(without a terminal, `--yes`). Model weights and Docker images are never deleted.

### A test install next to a running system

A second install on the same Spark does not disturb the working one: its own directory, ports, units and agent
container labels (`DGX_AGENT_SCOPE`). The gateway and Prometheus are one per node, so they are turned off:

```bash
bash install.sh --dir ~/dgx-test --cp-port 8180 --grpc-port 18543 --https off --gateway-port 0 --no-prometheus \
  --suffix -test --node-name spark-test
bash install.sh --uninstall --purge --dir ~/dgx-test --suffix -test
```

## A second node (two Sparks, direct QSFP link)

Up to two Sparks connected with a QSFP cable. The control plane, gateway and Prometheus run only on the first node;
the second runs only the agent. The second node's agent and its model engines work over the direct link: the agent's
gRPC (mTLS) and pairing go to the first node's link address, and the engines listen on the second node's link address
(`DGX_AGENT_BIND`), where the gateway, Prometheus, chat and benchmark reach them. Nothing new is opened on the LAN.

1. **Link addresses** (sudo, once; they survive reboots). The interface is the ConnectX port with the cable
   (`ip -br link`, for example `enp1s0f0np0`):

   ```
   # first node
   sudo nmcli con add type ethernet ifname enp1s0f0np0 con-name dgx-link ipv4.method manual \
     ipv4.addresses 10.10.10.1/30 ipv6.method link-local 802-3-ethernet.mtu 9000
   sudo nmcli con up dgx-link
   # second node: the same with 10.10.10.2/30
   ```
   Check with `ping -c 3 10.10.10.2` from the first node.

2. **The first node accepts the second:** `bash install.sh --link-addr 10.10.10.1` (an upgrade keeps the data). The
   control plane starts listening on `10.10.10.1:18443` (gRPC) and `10.10.10.1:8080` (the API for pairing); the
   gateway and models are not restarted.

3. **Pairing code:** on the first node's dashboard → Nodes → "Add node", name `spark-2`. The code is single-use and
   valid for 15 minutes. The code itself never crosses the network: both nodes use it to prove who they are, so nobody
   on the link can slip in their own key or certificate. Both sides must be 0.4.3 or newer for that.

4. **The second node:** from the package (or with the agent binary from the first node, `--agent-bin`):
   `bash install.sh --join 10.10.10.1 --code <code>`. The address for engines is detected automatically
   (`ip route get`), otherwise `--bind 10.10.10.2`. If the second node already runs a standalone system, run
   `bash install.sh --uninstall` there first.

   After that the agent is updated without a console: once the first node is updated, the Nodes page shows
   "Update to …" for the second. Models keep running; if the new version does not reconnect within a minute, the
   agent goes back to the previous one on its own.

5. **Images and weights:** the second node needs its own. Engine images are installed as usual (Engines → install on
   node); locally built images are copied from the first node automatically. Weights of local models: `rsync` them
   to the same path; Hugging Face weights are downloaded by the agent.

## The dashboard on the local network (HTTPS)

A new install serves HTTPS only on `127.0.0.1:8443`; for the local network use `bash install.sh --lan` or
`--https 0.0.0.0:8443`. An upgrade does not change the address and does not turn HTTPS on by itself.

- HTTP on `127.0.0.1:8080` stays (tunnels, scripts, the control node's agent); HTTPS is the same control plane in the
  same process.
- The node certificate `data/pki/web.pem` (leaf + root, public) with key `data/pki/web.key` (0600) is signed by the
  dashboard's local root `data/pki/web-ca.pem` (key `web-ca.key`, 0600, never copy it). This is not the cluster CA.
  The root is limited by NameConstraints to this node's names, localhost and the networks the node is in, so even its
  key cannot fake someone else's site. Roots created before 0.4.3 also cover all private addresses and `.local`; they
  stay as they are. The leaf's SAN holds the hostname, hostname.local, localhost and
  the IPv4 addresses of the physical interfaces; add names with `DGX_CP_TLS_NAMES=a,b` in `cp.local.env`. The leaf
  is reissued when the control plane starts within 30 days of expiry or sees a new address (Wi-Fi DHCP, the QSFP
  link). Nothing needs to be done on the PC while the node stays in the same networks: trust in the root (10 years) stays.
- Moved to another network, or want to narrow an older root: delete `data/pki/web-ca.key` and `data/pki/web-ca.pem`,
  run `systemctl --user restart dgx-cp` and import the new `web-ca.pem` on the PC. The log names the addresses the
  current root does not cover.
- **Your own certificate.** In `cp.local.env` set `DGX_CP_TLS_CERT=/path/fullchain.pem` and
  `DGX_CP_TLS_KEY=/path/key.pem` (no passphrase, readable by the install user), then `systemctl --user restart dgx-cp`.
  The dashboard and ComfyUI use it, and no local root is created. Restart again after every renewal. If the files cannot
  be read, HTTPS stays off and the log says why; `http://127.0.0.1:8080` keeps working through a tunnel.
- Trust on a Windows PC, for the root, once (no admin rights needed; Chrome and Edge use it, Firefox has its own list):
  ```powershell
  scp <user>@<node>:dgx/data/pki/web-ca.pem spark-web-ca.pem
  Import-Certificate -FilePath spark-web-ca.pem -CertStoreLocation Cert:\CurrentUser\Root
  ```
  Compare the fingerprint during import with `openssl x509 -noout -fingerprint -sha256 -in ~/dgx/data/pki/web-ca.pem`
  on the node.
- On HTTPS the session cookie is always `Secure`. An extra address that is unavailable (link cable, DHCP change) does
  not stop the control plane from starting; it is skipped with a warning in the log.

## Node network from the dashboard (Wi-Fi, IPv4)

Nodes → "Network" (admins only, node online): ethernet and Wi-Fi interfaces, connecting to Wi-Fi (network scan,
SSID, password), IPv4 by DHCP or a static address, gateway and DNS. It works through NetworkManager on the node.

- Optional. A polkit rule gives the agent the right to change the network, once per node (needs sudo):
  `bash ~/dgx/scripts/network-admin.sh on` (use your install directory, for example `~/dgx`) (`off` removes it,
  `status` checks it). Without it the page is read-only. Four NetworkManager actions are allowed
  (`network-admin.sh rule` shows the rule). Before 0.4.2 all actions were allowed; run `on` again to narrow an older rule.
- Every change runs under a NetworkManager checkpoint: unless you press "Keep" within 90 seconds, the node restores
  the previous settings by itself. A wrong address or password does not cut the node off for good.
- The direct QSFP link (`dgx-link`) is never changed. The interface through which the agent reaches the control
  plane, or through which your browser is connected, changes only with an explicit checkbox.
- The Wi-Fi password travels to the node in the control plane's memory and is never written to the registry, logs or
  process arguments; on the node it is kept only in the NetworkManager profile (0600).
- At an event: connect the Spark to the venue's Wi-Fi with "Network" → "Wi-Fi network…" → pick the network →
  password → "Connect", then "Keep" once the dashboard opens at the new address. A network the node has joined before
  (a NetworkManager profile exists) needs no password: the saved one is used; a new password replaces it in the same
  profile, without duplicates.

## Offline (air-gapped)

A package built with `--engine …` contains everything: Python wheels, the agent binary, the UI, service and engine
images. Model weights are `source_kind=local` (a folder on the node) or downloaded in advance on the Weights page.
Quality benchmark datasets are cached in `data/bench/datasets` on the first run on a node with internet; you can
carry that folder to an offline node together with the package.

### A kit for an event: package + ready models (`scripts/kit.py`)

At home, on a node with working models (an external drive of ~150 GB):

```bash
python3 scripts/kit.py export --out /media/$USER/SSD/dgx-kit --models model-a,model-b
```

The kit holds `manifest.json` (model definitions with drafts and speculative settings, engine environments, gateway
names), `files/` (weights, all GGUF shards, drafts, mounts, warm vLLM JIT caches; without them the first start spends
about 20 minutes compiling), a `release.sh` package with the models' engine images, and `kit.py`. Hugging Face and URL
weights become local, so nothing is downloaded offline. Exporting again copies only what changed.

On a clean node without internet:

```bash
tar -xf /media/$USER/SSD/dgx-kit/dgx-spark-manager-*.tar && bash dgx-spark-manager-*/install.sh --lan
python3 /media/$USER/SSD/dgx-kit/kit.py import --start --client-key client
```

import checks the sizes (`kit.py verify`) and writes only into model folders (`mount_allowed_roots`) and JIT caches; a
path outside them in the manifest stops the import before the first file. Files go to the same paths (for another
user, the home directory in paths and settings is replaced with theirs). It registers the environments from the loaded
images (no pull), creates the models (vLLM with `HF_HUB_OFFLINE=1`), publishes them in the gateway under their
previous names, starts them one by one and creates a gateway key in `~/dgx/client.key` (0600) for your client app.
The gateway address is the node's IP on the event network, port 4000 (install with `--lan`: without it the gateway
listens only on 127.0.0.1).

**A cluster node becomes standalone (by hand, until there is a mode in the dashboard).** The weights are already on
the node, so nothing needs to be copied: on the first node run
`kit.py export --out ~/kit-spark2 --models <the node's models> --manifest-only`, copy the folder to the node
(`scp -r`), there run `bash install.sh --uninstall` (the cluster agent), a full install from the package
(`install.sh`) and `kit.py import --kit ~/kit-spark2 --start`. Files already on the node with the right size are not
copied. Back into the cluster: `install.sh --uninstall`, then `install.sh --join 10.10.10.1 --code <code>`.

## Backups

Every night the control plane writes `data/backups/dgx-backup-<time>.tar.gz` (14 are kept): the registry, the keys, the
cluster CA, the gateway's secrets and its database. Whoever has such a file has the keys, so encrypt backups before you
copy them anywhere:

```bash
cd ~/dgx && export DGX_DATA_DIR=~/dgx/data
.venv/bin/dgx-cp backup-key new      # prints the secret key once: put it in your password manager
.venv/bin/dgx-cp backup-key show     # is encryption on, and with which public key
```

From then on backups are `….tar.gz.age`, and the ones already made are encrypted at once. The secret key is not stored on
the node, and without it the backups cannot be opened. If you already have an [age](https://age-encryption.org) key, use
`backup-key set age1…`; `backup-key off` turns encryption off for new backups. The copies made before upgrades
(`pre-upgrade-*.sqlite`) stay on the node unencrypted: the rollback needs them.

Restore (the current state is set aside, not deleted):

```bash
cd ~/dgx && export DGX_STAGE_DIR=~/dgx
bash scripts/spark/restore.sh                                                     # list
bash scripts/spark/restore.sh --check --key key.txt data/backups/<file>.age       # only check it
bash scripts/spark/restore.sh --key key.txt data/backups/<file>.age               # without --key it asks for the key
```

## What the agent allows (`policy.json`)

The agent checks the control plane's commands itself. Without any settings it mounts, downloads to and deletes from
only the install user's home directory, `/mnt`, `/media`, `/srv` and `/data`. The manager's own directory and hidden
files in the home directory (`.ssh`, `.config`; `.cache` is allowed) are always closed, also through symlinks.

If your weights live elsewhere, or you want tighter rules, create `policy.json` in the agent's state directory on that
node (`~/dgx/agent-state/policy.json`). It takes effect at the next command, and the dashboard cannot change it:

```json
{
  "roots": ["/home/me/models", "/home/me/.cache", "/opt/models"],
  "images": ["dgx-kit/", "vllm/vllm-openai"],
  "agent_update": false
}
```

- `roots` replaces the default list of folders.
- `images` limits which images may run: a prefix ending in `/`, or a full name without the tag. Empty means any.
- `agent_update: false` forbids updating this agent from the dashboard.
- `relaxed_containers: true` starts engines as before 0.4.3. By default they run without Docker's extra privileges
  (`--cap-drop ALL`, `no-new-privileges`) and with their own shared memory instead of the host's. Use it only if an
  engine image does not work that way.

A typo in the file makes the agent refuse commands and name the error, rather than open the node.

## Podman

Rootless Podman with a GPU on DGX OS has not been tested on hardware; it is a candidate for a later release. Docker is
used for now.
