<!-- translated from docs/architecture.md @ f3ef48f -->
> 译自英文。如有出入，以[英文原文](../../architecture.md)为准。

# 架构

AIPossum Manager 在一台或两台 NVIDIA DGX Spark（GB10）上运行 LLM 和其他模型服务。本页介绍系统当前的实际构成。
最初的设计文档（规格说明 v0.3、ADR、分阶段计划）作为历史记录保存在 [`design/`](../../design/) 中。

## 组件

```mermaid
flowchart LR
  subgraph clients[客户端]
    B[浏览器]
    A[持有网关密钥的应用]
    M[MCP 代理]
  end
  subgraph n1[节点 1：控制节点]
    CP[控制平面<br/>dgx-cp]
    AG1[代理<br/>dgx-agent]
    GW[网关<br/>LiteLLM :4000]
    PG[(网关 Postgres)]
    PR[(Prometheus)]
    E1[引擎容器<br/>vLLM · llama.cpp · ComfyUI]
  end
  subgraph n2[节点 2：可选]
    AG2[代理<br/>dgx-agent]
    E2[引擎容器]
  end
  B -- HTTPS :8443 --> CP
  M -- HTTPS :8444 /mcp --> CP
  A -- :4000 或 :8443/gateway/v1 --> GW
  CP -- 代理 /gateway/v1 --> GW
  GW --> PG
  GW --> E1
  GW -- QSFP 链路 --> E2
  AG1 -- mTLS gRPC :18443 --> CP
  AG2 -- 经 QSFP 的 mTLS gRPC --> CP
  AG1 --> E1
  AG2 --> E2
  PR -- 抓取 --> E1
  PR -- 抓取 --> E2
  CP -- PromQL --> PR
```

| 组件 | 是什么 | 运行位置 |
|---|---|---|
| **控制平面**（`cp/`，服务 `dgx-cp`） | Python 3.12、FastAPI，单进程。REST API `/api/v1`、仪表盘、`/gateway/v1` 代理、ComfyUI/MCP 代理、供代理连接的 gRPC 服务、调度器以及所有后台任务。 | 节点 1，systemd `--user` |
| **注册表** | SQLite（`data/registry.sqlite`），结构定义在 `db/migrations/`（按顺序执行，从不修改）。节点、模型、引擎、权重、用户、密钥、告警、操作、基准测试记录。 | 节点 1 |
| **代理**（`agent/`，服务 `dgx-agent`） | 静态 Go 二进制。只向控制平面建立一条出站 mTLS gRPC 流，没有入站控制端口。发送遥测，通过 Docker 运行引擎容器，扫描并下载权重，通过 NetworkManager 应用网络设置，并能自我更新。 | 每个节点 |
| **网关**（`dgx-gateway`） | LiteLLM 容器，`:4000/v1` 上的 OpenAI 兼容 API。虚拟密钥、带回退的路由、请求日志。模型和密钥存放在它自己的 Postgres（`dgx-gateway-db`）中，由控制平面管理，因此启动或停止模型不会重启网关。 | 节点 1 |
| **Prometheus**（`dgx-prometheus`） | 唯一的指标存储（30 天）。通过控制平面的 HTTP 服务发现找到引擎目标；告警规则由注册表生成。 | 节点 1 |
| **引擎** | 每个运行中的模型一个容器，镜像按 `engine:version` 区分（vLLM、llama.cpp、ComfyUI）。同一引擎的多个版本可以并存。端口 18000–18999。 | 任意节点 |
| **仪表盘**（`ui/`） | React + Vite 单页应用，由控制平面提供。英文/俄文，浅色/深色主题。 | 浏览器 |
| **可选服务** | 测试聊天中网页搜索用的 SearXNG（`127.0.0.1:18888`），基准测试中运行代码测试的 Python 沙箱容器（无网络）。 | 节点 1 |

## 网络与端口

默认安装后所有服务都只监听 `127.0.0.1`。`install.sh --lan` 会向局域网开放仪表盘、ComfyUI 和网关。

| 端口 | 服务 | 默认 | 使用 `--lan` |
|---|---|---|---|
| 8080 | 仪表盘和 API（HTTP），`/gateway/v1` | 127.0.0.1 | 不变 |
| 8443 | 仪表盘和 API（HTTPS），`/gateway/v1` | 127.0.0.1 | 0.0.0.0 |
| 8444 | ComfyUI 和 MCP（HTTPS） | 127.0.0.1 | 0.0.0.0 |
| 4000 | 网关（LiteLLM），HTTP | 127.0.0.1 | 0.0.0.0 |
| 18443 | 代理通道，mTLS gRPC | 127.0.0.1 | 不变 |
| 15432、9090、9091 | 网关 Postgres、Prometheus、控制平面指标 | 127.0.0.1 | 不变 |
| 18000–18999 | 引擎容器 | 127.0.0.1（节点 1）或链路地址（节点 2） | 不变 |

使用两个节点时，第二台 Spark 通过直连 QSFP 线缆连接（例如 `10.10.10.1` ↔ `10.10.10.2`）。控制平面还会在自己的链路地址上
监听配对（`8080`）和代理通道（`18443`）。节点 2 上的引擎监听节点 2 的链路地址；网关、Prometheus、聊天和基准测试经链路访问它们。
局域网上不会新开任何端口。

## 安全模型

- **用户：** 本地账户（argon2id），角色为 viewer、operator 和 admin。仪表盘使用 HttpOnly 会话 Cookie；脚本使用短期 JWT
  （在节点上运行 `dgx-cp admin-token`）。登录尝试次数有限制。
- **代理：** 控制平面内的集群 CA（`data/pki/`）为每个代理签发证书（30 天，到 80% 时自动续期）。配对使用 Nodes 页面上的
  一次性代码（15 分钟有效）；代码本身从不经过网络，双方只证明自己知道它。被吊销的节点每次连接都会被拒绝。关机时间超过证书有效期的节点，
  用 “Reconnect” 重新配对。
- **仪表盘 HTTPS：** 独立的本地根证书（`data/pki/web-ca.pem`），通过 NameConstraints 限制为节点名、`localhost` 和节点所在的网络。
  在电脑上信任它一次即可；节点证书会自动重新签发。也可以改用你自己的证书（`DGX_CP_TLS_CERT`、`DGX_CP_TLS_KEY`）。
- **网关客户端：** LiteLLM 虚拟密钥，在网关页面创建和轮换。在 `:4000` 上它们以明文传输；跨网络访问时建议使用
  `https://<节点>:8443/gateway/v1`。
- **ComfyUI 和 MCP：** 浏览器中使用仪表盘登录，或使用每个实例的代理密钥（`dgxk_…`），它只能访问批处理 API 和 `/mcp`。
- **静态存储的机密：** Hugging Face 令牌及其他机密使用 AES-GCM 加密（`data/keys/secrets.key`）。
- **节点规则：** 代理按节点自己的 `policy.json` 规则检查每条命令（允许的目录、镜像、仪表盘能否更新代理）。密钥和管理器自身的文件始终禁止访问。
- **备份：** 用 [age](https://age-encryption.org) 密钥加密，其私钥部分不保存在节点上（`dgx-cp backup-key new`）。
- **发布版：** 安装包由所有者签名；一键更新前管理器会校验签名。

在把节点暴露到你无法控制的网络之前，请先阅读 [SECURITY.md](SECURITY.md)。

## 模型生命周期

1. **引擎。** 环境是对应 `engine:version` 的容器镜像。它可以拉取、从 `docker/` 构建，或在只有节点 1 拥有时从节点 1 复制到节点 2。
2. **权重。** 模型权重可以是本地的（节点上的目录）、来自 Hugging Face（单个文件或快照，可选加密令牌）或来自 URL。
   代理把它们下载到权重缓存并校验哈希。投机解码的草稿模型也以同样方式下载。
3. **放置。** 调度器选择一个装有该引擎且空闲内存足够的节点（GB10 是统一内存；CUDA 需要的是*空闲*内存而不是*可用*内存，
   所以代理会先把缓存的权重文件从页缓存中清出）。优先选择已有权重的节点。
4. **启动。** 代理按节点的 `policy.json` 检查命令，用生成的参数、挂载和 JIT 缓存启动容器（不带额外的 Linux capabilities，
   启用 `no-new-privileges`）并报告健康状态。引擎仍在编译内核时，启动期限会相应延长。
5. **服务。** 已发布的模型以其公开名称出现在网关中。指标进入 Prometheus。
6. **迁移。** 如果某个节点 30 秒没有发送心跳，它上面的模型会被标记为 `needs_relocation`，并在容量允许时迁移到另一个节点。
   丢失的节点恢复后，其上残留的容器会被停止。
7. **温度策略。** 按传感器设置阈值：警告会阻止新的启动，临界温度会停止未受保护的模型。在网关中发布的模型默认受保护。

## 运维

- **安装与升级：** `scripts/release.sh` 生成离线安装包；`install.sh` 把它作为 systemd 用户服务安装或升级到 `~/dgx`。
  失败的升级会被回滚。参见 [install.md](install.md)。
- **一键更新：** 管理器每天向 GitHub 查询一次是否有新版本。管理员在 Nodes 页面更新；如果新版本无法启动或代理没有重新连接，
  会恢复之前的版本、设置和注册表。其他节点的代理在同一页面更新，并会自行回滚。
- **备份：** 注册表、密钥、集群 CA 和网关数据库每晚备份到 `data/backups/`（保留 14 份），设置备份密钥后即加密；
  用 `scripts/spark/restore.sh` 恢复。参见 [install.md](install.md#backups)。
- **离线套件：** `scripts/kit.py export|verify|import` 把安装包、引擎镜像、权重和已预热的 JIT 缓存复制到外部硬盘，并在没有网络的节点上恢复。
- **节点网络：** 在 Nodes 页面设置 Wi-Fi 和 IPv4，在 NetworkManager 检查点下生效；90 秒内未确认则自动回滚。QSFP 链路永不更改。
- **可观测性：** 节点和模型图表、告警（控制平面轮询 Prometheus）、网关请求日志、带 `trace_id` 的 JSON 日志
  （`journalctl --user -u dgx-cp`）。

## 仓库结构

| 路径 | 内容 |
|---|---|
| `cp/` | 控制平面（Python） |
| `agent/` | 节点代理（Go） |
| `ui/` | 仪表盘（React + Vite） |
| `db/migrations/` | 注册表结构 |
| `docker/` | 面向 GB10 的引擎镜像构建配方 |
| `scripts/` | `release.sh`、`install.sh`、`kit.py`，节点脚本在 `scripts/spark/` |
| `openapi.yaml`、`proto/agent.proto` | REST 和 gRPC 接口契约 |
| `docs/` | 本文档；`docs/design/` 保存最初的设计文档和界面原型 |
