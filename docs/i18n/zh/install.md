<!-- translated from docs/install.md @ f3ef48f -->
> 译自英文。如有出入，以[英文原文](../../install.md)为准。

# 在 DGX OS 上安装 AIPossum Manager

一条命令，有无网络都可以。分两步：在有网络的地方生成安装包，然后在节点上安装。

## 1. 安装包（`scripts/release.sh`）

在一台装有 Docker 并能联网的 arm64 机器上（Spark 本身即可，在源码目录中运行）：

```bash
bash scripts/release.sh                                   # 代码、代理、UI、Python wheel、服务镜像
bash scripts/release.sh --engine vllm/vllm-openai:v0.30.0 # 另加引擎镜像，用于完全没有网络的节点（数十 GB）
bash scripts/release.sh --no-images                       # 不含镜像：install.sh 自己拉取相同版本
```

v0.4.0 之后的每个发布版，GitHub 还会生成不含镜像的安装包：Releases → Assets。旁边有校验和（`.sha256`）和所有者签名
（`.sha256.sig`）。在已经运行管理器的节点上，用 `~/dgx/.venv/bin/dgx-cp verify-package <安装包>.tar` 校验下载的安装包。
首次安装前，用 OpenSSH 校验：

```bash
P=dgx-spark-manager-<version>-<commit>-arm64.tar
echo 'aipossum-release ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINvpRNirDlhEJiYFVUrCFUdNaIABqjU3f0VY/QCfTr3E' > signers
ssh-keygen -Y verify -f signers -I aipossum-release -n aipossum-release -s $P.sha256.sig < $P.sha256 && sha256sum -c $P.sha256
```

结果是 `dist/dgx-spark-manager-<version>-<commit>-arm64.tar`，其中包含：

| | |
|---|---|
| `agent/dgx-agent` | 静态代理二进制文件 |
| `ui/dist` | 构建好的仪表盘 |
| `wheels/` | 控制平面及其全部依赖（cp312、aarch64），用于 `pip install --no-index` |
| `cp/`、`db/`、`scripts/`、`openapi.yaml` | 控制平面源码、迁移、辅助脚本 |
| `images/` + `manifest` | 服务镜像的 `docker save`：网关（LiteLLM）、Postgres 16、Prometheus、基准测试沙箱 python:3.12-slim、SearXNG；使用 `--engine` 时还有引擎 |
| `install.sh`、`SHA256SUMS`、`VERSION` | 安装程序、校验和、版本 |

## 2. 安装（`install.sh`）

以 `docker` 组中的普通用户（不是 root）运行：

```bash
tar -xf dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check     # 只做检查，不做任何更改
bash install.sh             # 安装到 ~/dgx；用相同或更新的安装包再次运行即为升级
```

**新版本。** 管理器每天向 GitHub 查询一次最新版本号，并向管理员显示 “Version … is available” 提示条。GitHub 只能看到请求的地址；
不会自动下载或安装任何东西。关闭方法：Nodes → “Manager version”，或在 `cp.local.env` 中设置 `DGX_UPDATE_CHECK=0`。

**一键更新**（管理员）：Nodes → “Manager version” → “Update to …”。管理器下载发布版安装包，校验所有者签名，并用同一个
`install.sh` 安装。仪表盘会有一两分钟无法访问；模型和网关继续运行。如果新版本需要重启网关，会先询问。如果新版本无法启动、
没有就绪，或节点的代理在三分钟内没有重新连接，会恢复之前的程序、设置和注册表；安装中途断电后也会如此。在没有网络的节点上，
使用 “Update from a file…” 并选择发布页上的三个文件（`.tar`、`.sha256`、`.sha256.sig`）；如果该版本更换了 Prometheus 版本，
请事先加载它的镜像。安装日志是 `data/updates/install.log`。只有从安装包（`install.sh`）安装的系统才有这个按钮。其他节点的代理
随后在同一个 Nodes 表格中更新。

用签名校验下载的安装包（第 1 节）：压缩包内的 `SHA256SUMS` 只能防止损坏，不能防止被替换。

检查项：arm64、无需 sudo 的 Docker、nvidia 运行时、带 venv 的 python3 ≥ 3.12、≥ 10 GB 磁盘空间、空闲端口（控制平面 8080、
HTTPS 8443、ComfyUI/MCP 8444、gRPC 18443、网关 4000 及其数据库 15432、Prometheus 9090/9091）、systemd `--user`、linger、
安装包校验和。`--dir` 目录必须是新的、空的或之前的安装；对属于其他程序的目录，安装程序不做任何更改。

然后：`docker load` 加载镜像 → 代码复制到 `~/dgx` → 用安装包中的 wheel 创建 venv → `cp.env` → 网关自己的 Postgres
（`dgx-gateway-db`，127.0.0.1:15432）和主密钥（在节点上生成，`data/gateway/*.env`，0600）→ 首个管理员（密码在
`~/dgx/admin.pw`，0600）→ `dgx-cp` 和 `dgx-agent` 单元（systemd `--user`）→ 代理配对 → `/readyz` 且节点在线。机密从不打印。
如果安装中断，再次运行同一条命令：每一步都会检查自己的结果，并从失败处继续。

**升级**：用新安装包中的同一个 `install.sh`。服务停止，注册表复制到 `data/backups/pre-upgrade-*.sqlite`（旁边是之前的
`cp.env`），然后替换代码。`data/`、密钥、代理状态、用户、所有地址和端口以及网关镜像都会保留，因此网关客户端不会察觉。
模型和网关是容器；升级不会重启它们。不需要管理员密码。

从 0.4.3 起，在控制台升级和按钮一样安全：先把之前的版本放到一旁，如果新版本无法启动、没有就绪或其代理没有重新连接，
就恢复之前的程序、设置和注册表。按 Ctrl+C 也会恢复它们；SSH 会话断开不会中断升级。

**安装后谁在监听**（安装程序会打印同样的列表）：

| 地址 | 内容 | 使用 `--lan` |
|---|---|---|
| `127.0.0.1:8080` | HTTP 的仪表盘和 API，经控制平面的网关 `/gateway/v1` | 不变 |
| `127.0.0.1:8443` | HTTPS 的仪表盘，也有 `/gateway/v1` | `0.0.0.0` |
| `127.0.0.1:8444` | HTTPS 的 ComfyUI 和 MCP | `0.0.0.0` |
| `127.0.0.1:4000` | 模型网关（LiteLLM），HTTP | `0.0.0.0` |
| `127.0.0.1:18443` | 代理通道，mTLS | 不变 |
| `127.0.0.1:15432`、`9090`、`9091`、`18000…` | 网关数据库、Prometheus、控制平面指标、模型引擎 | 不变 |

默认情况下网络上无法访问任何服务。在电脑上使用隧道：`ssh -L 8443:127.0.0.1:8443 <用户>@<节点>`，然后打开
`https://localhost:8443`。向局域网开放节点：`bash install.sh --lan`（用 `--no-lan` 再次关闭）；逐项设置：
`--https ADDR:PORT|off`、`--comfy ADDR:PORT|off`、`--gateway-host ADDR`。在 `:4000` 上客户端密钥以明文传输；跨网络访问时
`https://<节点>:8443/gateway/v1` 更安全。`--link-addr` 还会在直连链路地址上开放 8080 和 18443。

**控制平面的自定义设置**写在 `~/dgx/cp.local.env` 中（`KEY=value` 行，然后 `systemctl --user restart dgx-cp`）。它们覆盖
`cp.env`，升级从不修改这个文件；之前加在 `cp.env` 里的行会自动移到这里。示例：`DGX_LOG_FORMAT=text` 使用文本日志而不是 JSON
（`journalctl --user -u dgx-cp`）；`DGX_TRUSTED_PROXIES=10.0.0.5` 设置你自己的反向代理地址，这是控制平面唯一接受
`X-Forwarded-For` 和 `X-Forwarded-Proto` 的来源。代理必须传递原始的 `Host`，因为 `Origin` 要与它比对。

**一次性操作，需要 sudo：** `sudo loginctl enable-linger $USER`（服务在开机时无需登录即可启动）；缺少 venv 时
`sudo apt install python3-venv`；Docker 需要 sudo 时 `sudo usermod -aG docker $USER`。用户必须在 `user@UID`（systemd
`--user` 管理器）启动**之前**加入 docker 组；否则你的 shell 能使用 Docker，代理却不能（安装环境时出现
“permission denied … docker.sock”）。install.sh 会检查这一点并要求 `sudo reboot`（或 `sudo systemctl restart user@$(id -u)`）。
在无网节点上无法安装来源为 pull 的环境（例如来自 ghcr.io 的 `llama.cpp:cuda13`）；请使用安装包或套件中的镜像
（`docker images | grep dgx-kit`，来源 build）。

**选项：** `--dir`、`--cp-port`、`--grpc-port`、`--gateway-port 0`（不使用网关）、`--no-prometheus`、`--node-name`、
`--suffix`（独立的单元名和代理容器标签，用于在第一套安装旁边再装一套），以及上面的地址选项。

**卸载：** `bash install.sh --uninstall` 停止并删除属于本次安装的一切：单元、网关、网关数据库、Prometheus、聊天搜索服务和模型容器
（`--keep-models` 保留模型容器）。数据目录和 Docker 卷会保留，最后会打印它们的列表；再次运行 `install.sh` 会接着使用它们。
`--uninstall --purge` 经确认后还会删除数据（注册表、密钥、备份、卷）（没有终端时用 `--yes`）。模型权重和 Docker 镜像永远不会被删除。

### 在运行中的系统旁做一次测试安装

在同一台 Spark 上的第二套安装不会干扰正在运行的那套：它有自己的目录、端口、单元和代理容器标签（`DGX_AGENT_SCOPE`）。
网关和 Prometheus 每个节点只能有一个，因此关闭：

```bash
bash install.sh --dir ~/dgx-test --cp-port 8180 --grpc-port 18543 --https off --gateway-port 0 --no-prometheus \
  --suffix -test --node-name spark-test
bash install.sh --uninstall --purge --dir ~/dgx-test --suffix -test
```

<a id="a-second-node-two-sparks-direct-qsfp-link"></a>

## 第二个节点（两台 Spark，QSFP 直连）

最多两台 Spark，用 QSFP 线缆连接。控制平面、网关和 Prometheus 只在第一个节点上运行；第二个节点只运行代理。第二个节点的代理
及其模型引擎通过直连链路工作：代理的 gRPC（mTLS）和配对连接到第一个节点的链路地址，引擎监听第二个节点的链路地址
（`DGX_AGENT_BIND`），网关、Prometheus、聊天和基准测试在那里访问它们。局域网上不会新开任何端口。

1. **链路地址**（sudo，一次；重启后依然有效）。接口是插着线缆的 ConnectX 端口（`ip -br link`，例如 `enp1s0f0np0`）：

   ```
   # 第一个节点
   sudo nmcli con add type ethernet ifname enp1s0f0np0 con-name dgx-link ipv4.method manual \
     ipv4.addresses 10.10.10.1/30 ipv6.method link-local 802-3-ethernet.mtu 9000
   sudo nmcli con up dgx-link
   # 第二个节点：同样操作，地址用 10.10.10.2/30
   ```
   在第一个节点上用 `ping -c 3 10.10.10.2` 检查。

2. **第一个节点接受第二个节点：** `bash install.sh --link-addr 10.10.10.1`（升级会保留数据）。控制平面开始监听
   `10.10.10.1:18443`（gRPC）和 `10.10.10.1:8080`（配对用的 API）；网关和模型不会重启。

3. **配对码：** 在第一个节点的仪表盘 → Nodes → “Add node”，名称 `spark-2`。配对码只能用一次，15 分钟内有效。配对码本身从不经过
   网络：两个节点用它证明自己的身份，因此链路上的任何人都无法塞进自己的密钥或证书。为此双方都必须是 0.4.3 或更新版本。

4. **第二个节点：** 用安装包（或用第一个节点上的代理二进制文件，`--agent-bin`）：
   `bash install.sh --join 10.10.10.1 --code <配对码>`。引擎使用的地址会自动检测（`ip route get`），否则用
   `--bind 10.10.10.2`。如果第二个节点上已经运行着独立系统，先在那里运行 `bash install.sh --uninstall`。

   之后代理无需控制台即可更新：第一个节点更新后，Nodes 页面会为第二个节点显示 “Update to …”。模型继续运行；如果新版本
   一分钟内没有重新连接，代理会自行回到之前的版本。

5. **镜像和权重：** 第二个节点需要自己的一份。引擎镜像照常安装（Engines → 安装到节点）；本地构建的镜像会自动从第一个节点复制。
   本地模型的权重：用 `rsync` 复制到相同路径；Hugging Face 权重由代理下载。

## 局域网上的仪表盘（HTTPS）

新安装只在 `127.0.0.1:8443` 上提供 HTTPS；要在局域网使用，运行 `bash install.sh --lan` 或 `--https 0.0.0.0:8443`。
升级不会改变地址，也不会自行开启 HTTPS。

- `127.0.0.1:8080` 上的 HTTP 保留（隧道、脚本、控制节点的代理）；HTTPS 是同一进程中的同一个控制平面。
- 节点证书 `data/pki/web.pem`（叶证书 + 根证书，公开）和密钥 `data/pki/web.key`（0600）由仪表盘的本地根证书
  `data/pki/web-ca.pem` 签发（密钥 `web-ca.key`，0600，切勿复制）。它不是集群 CA。根证书通过 NameConstraints 限制为本节点的名称、
  localhost 和节点所在的网络，因此即使拿到它的密钥也无法伪造别人的网站。0.4.3 之前创建的根证书还覆盖所有私有地址和 `.local`；
  它们保持原样。叶证书的 SAN 包含主机名、主机名.local、localhost 和物理接口的 IPv4 地址；可在 `cp.local.env` 中用
  `DGX_CP_TLS_NAMES=a,b` 添加名称。当控制平面启动时距到期不足 30 天，或发现新地址（Wi-Fi DHCP、QSFP 链路）时，会重新签发叶证书。
  只要节点仍在相同的网络中，电脑上无需任何操作：对根证书（10 年）的信任依然有效。
- 换到了其他网络，或想收窄旧的根证书：删除 `data/pki/web-ca.key` 和 `data/pki/web-ca.pem`，运行
  `systemctl --user restart dgx-cp`，然后在电脑上导入新的 `web-ca.pem`。日志会列出当前根证书未覆盖的地址。
- **使用你自己的证书。** 在 `cp.local.env` 中设置 `DGX_CP_TLS_CERT=/path/fullchain.pem` 和 `DGX_CP_TLS_KEY=/path/key.pem`
  （不带密码，安装用户可读），然后运行 `systemctl --user restart dgx-cp`。仪表盘和 ComfyUI 会使用它，并且不会创建本地根证书。
  每次续期后都要再次重启。如果文件无法读取，HTTPS 保持关闭，日志会说明原因；`http://127.0.0.1:8080` 仍可通过隧道使用。
- 在 Windows 电脑上信任根证书，一次即可（无需管理员权限；Chrome 和 Edge 使用它，Firefox 有自己的列表）：
  ```powershell
  scp <user>@<node>:dgx/data/pki/web-ca.pem spark-web-ca.pem
  Import-Certificate -FilePath spark-web-ca.pem -CertStoreLocation Cert:\CurrentUser\Root
  ```
  导入时请把指纹与节点上 `openssl x509 -noout -fingerprint -sha256 -in ~/dgx/data/pki/web-ca.pem` 的输出比对。
- 在 HTTPS 上会话 Cookie 始终是 `Secure`。不可用的额外地址（链路线缆、DHCP 变化）不会阻止控制平面启动；它会被跳过，并在日志中给出警告。

<a id="node-network-from-the-dashboard-wi-fi-ipv4"></a>

## 在仪表盘中设置节点网络（Wi-Fi、IPv4）

Nodes → “Network”（仅限管理员，节点在线）：以太网和 Wi-Fi 接口、连接 Wi-Fi（扫描网络、SSID、密码）、通过 DHCP 或静态地址设置
IPv4、网关和 DNS。它通过节点上的 NetworkManager 工作。

- 可选。一条 polkit 规则授予代理修改网络的权限，每个节点一次（需要 sudo）：`bash ~/dgx/scripts/network-admin.sh on`
  （使用你的安装目录，例如 `~/dgx`）（`off` 删除规则，`status` 检查规则）。没有它时页面只读。允许四个 NetworkManager 操作
  （`network-admin.sh rule` 显示该规则）。0.4.2 之前允许所有操作；再次运行 `on` 可收窄旧规则。
- 每次更改都在 NetworkManager 检查点下进行：如果 90 秒内没有按 “Keep”，节点会自行恢复之前的设置。错误的地址或密码不会让节点永久失联。
- QSFP 直连链路（`dgx-link`）永不更改。代理连接控制平面所用的接口，或你的浏览器所连接的接口，只有明确勾选后才会更改。
- Wi-Fi 密码经由控制平面的内存传到节点，从不写入注册表、日志或进程参数；在节点上它只保存在 NetworkManager 配置文件中（0600）。
- 在活动现场：通过 “Network” → “Wi-Fi network…” → 选择网络 → 输入密码 → “Connect”，把 Spark 连到场地的 Wi-Fi，仪表盘在新地址
  打开后按 “Keep”。节点以前连过的网络（已有 NetworkManager 配置文件）不需要密码：会使用已保存的密码；新密码会在同一个配置文件中替换它，
  不会产生重复。

## 离线（无网环境）

用 `--engine …` 生成的安装包包含一切：Python wheel、代理二进制文件、UI、服务和引擎镜像。模型权重是 `source_kind=local`
（节点上的目录），或事先在 Weights 页面下载。质量基准测试的数据集会在联网节点首次运行时缓存到 `data/bench/datasets`；
可以把这个目录和安装包一起带到离线节点。

### 活动套件：安装包 + 可直接使用的模型（`scripts/kit.py`）

在家里，在一台模型运行正常的节点上（一块约 150 GB 的外置硬盘）：

```bash
python3 scripts/kit.py export --out /media/$USER/SSD/dgx-kit --models model-a,model-b
```

套件包含 `manifest.json`（模型定义，包括草稿模型和投机解码设置、引擎环境、网关名称）、`files/`（权重、所有 GGUF 分片、
草稿模型、挂载、已预热的 vLLM JIT 缓存；没有它们，首次启动要花约 20 分钟编译）、一个包含这些模型引擎镜像的 `release.sh`
安装包，以及 `kit.py`。Hugging Face 和 URL 权重会变成本地权重，因此离线时不会下载任何东西。再次导出只复制变化的部分。

在一台没有网络的干净节点上：

```bash
tar -xf /media/$USER/SSD/dgx-kit/dgx-spark-manager-*.tar && bash dgx-spark-manager-*/install.sh --lan
python3 /media/$USER/SSD/dgx-kit/kit.py import --start --client-key client
```

import 会检查大小（`kit.py verify`），并且只写入模型目录（`mount_allowed_roots`）和 JIT 缓存；清单中如有这些目录之外的路径，
导入会在第一个文件之前停止。文件放到相同路径（换成其他用户时，路径和设置中的主目录会替换为该用户的）。导入会从已加载的镜像
注册环境（不拉取），创建模型（vLLM 带 `HF_HUB_OFFLINE=1`），以原来的名称在网关中发布，逐个启动，并在 `~/dgx/client.key`
（0600）中为你的客户端应用创建一个网关密钥。网关地址是节点在活动网络中的 IP，端口 4000（安装时使用 `--lan`：否则网关只监听
127.0.0.1）。

**集群节点变为独立节点（手动操作，在仪表盘提供此模式之前）。** 权重已经在节点上，所以无需复制：在第一个节点上运行
`kit.py export --out ~/kit-spark2 --models <该节点的模型> --manifest-only`，把目录复制到该节点（`scp -r`），在那里运行
`bash install.sh --uninstall`（集群代理）、从安装包完整安装（`install.sh`）以及 `kit.py import --kit ~/kit-spark2 --start`。
节点上已存在且大小正确的文件不会被复制。回到集群：`install.sh --uninstall`，然后 `install.sh --join 10.10.10.1 --code <配对码>`。

<a id="backups"></a>

## 备份

控制平面每晚写入 `data/backups/dgx-backup-<时间>.tar.gz`（保留 14 份）：注册表、密钥、集群 CA、网关的机密及其数据库。
拿到这样一个文件就拿到了密钥，因此在把备份复制到任何地方之前，请先加密：

```bash
cd ~/dgx && export DGX_DATA_DIR=~/dgx/data
.venv/bin/dgx-cp backup-key new      # 只打印一次私钥：把它存进你的密码管理器
.venv/bin/dgx-cp backup-key show     # 是否已启用加密，以及使用哪个公钥
```

从此备份文件是 `….tar.gz.age`，已有的备份也会立即加密。私钥不保存在节点上，没有它就无法打开备份。如果你已有
[age](https://age-encryption.org) 密钥，使用 `backup-key set age1…`；`backup-key off` 会为新备份关闭加密。升级前生成的副本
（`pre-upgrade-*.sqlite`）不加密地保留在节点上：回滚需要它们。

恢复（当前状态会被放到一旁，而不是删除）：

```bash
cd ~/dgx && export DGX_STAGE_DIR=~/dgx
bash scripts/spark/restore.sh                                                     # 列表
bash scripts/spark/restore.sh --check --key key.txt data/backups/<文件>.age       # 只做检查
bash scripts/spark/restore.sh --key key.txt data/backups/<文件>.age               # 不带 --key 时会询问密钥
```

## 代理允许什么（`policy.json`）

代理会自己检查控制平面的命令。没有任何设置时，它只在安装用户的主目录、`/mnt`、`/media`、`/srv` 和 `/data` 中挂载、下载和删除。
管理器自己的目录以及主目录中的隐藏文件（`.ssh`、`.config`；`.cache` 允许）始终禁止访问，通过符号链接也不行。

如果你的权重放在别处，或者想要更严格的规则，在该节点代理的状态目录中创建 `policy.json`（`~/dgx/agent-state/policy.json`）。
它从下一条命令开始生效，仪表盘无法修改它：

```json
{
  "roots": ["/home/me/models", "/home/me/.cache", "/opt/models"],
  "images": ["dgx-kit/", "vllm/vllm-openai"],
  "agent_update": false
}
```

- `roots` 替换默认的目录列表。
- `images` 限制可以运行哪些镜像：以 `/` 结尾的前缀，或不带标签的完整名称。为空表示任意镜像。
- `agent_update: false` 禁止从仪表盘更新这个代理。
- `relaxed_containers: true` 按 0.4.3 之前的方式启动引擎。默认情况下，引擎不带 Docker 的额外权限运行（`--cap-drop ALL`、
  `no-new-privileges`），并使用自己的共享内存而不是宿主机的。只有当某个引擎镜像无法这样工作时才使用它。

文件中的拼写错误会让代理拒绝命令并指出错误，而不是放开节点。

## Podman

在 DGX OS 上使用带 GPU 的无 root Podman 尚未在硬件上测试；它是后续版本的候选项。目前使用 Docker。
