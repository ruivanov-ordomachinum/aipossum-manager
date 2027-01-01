<!-- translated from public/README.md @ f1cd1c3 -->
> 译自英文。如有出入，以[英文原文](../../../README.md)为准。

# AIPossum Manager for NVIDIA DGX Spark

一个自托管的控制平面，用于在一台或两台 NVIDIA DGX Spark（GB10）上运行 LLM 和 ComfyUI。它提供 Web 仪表盘、模型生命周期管理、
在容器中隔离运行的 vLLM 与 llama.cpp 引擎，以及带 API 密钥的 OpenAI 兼容 LiteLLM 网关。同时内置遥测、告警和一套基准测试。

> 独立的社区项目。与 NVIDIA 无关联，未获 NVIDIA 认可或支持。“NVIDIA”和“DGX Spark”是 NVIDIA Corporation 的商标。

**[在线试用演示](https://ruivanov-ordomachinum.github.io/aipossum-manager/)**：在浏览器中运行的真实仪表盘，使用两台 Spark 的虚构数据。无需安装。

## 功能

- **仪表盘（10 种语言，浅色/深色）：** 节点，GPU/CPU/内存/温度图表，每个模型的吞吐量，告警。
- **模型：** 从本地权重或 Hugging Face 创建。启动、停止、重启、健康检查、启动前的内存容量检查、节点丢失时自动迁移、
  跨两个节点的副本、受保护模型。
- **引擎：** 为 GB10 构建的 vLLM 和 llama.cpp 容器镜像（`docker/`），支持投机解码（DFlash/DSpark/EAGLE 草稿模型）。
  `scripts/spark/vllm-update.py` 脚本一条命令即可加入新的 vLLM 正式版或 nightly 版。
- **ComfyUI：** 与 LLM 并行的图像和视频生成，使用同一登录，并带有供 AI 智能体使用的 MCP 服务器。[详见下文](#comfyui)。
- **权重库：** 按节点扫描、下载和删除模型权重；Hugging Face 令牌加密保存。
- **网关：** `:4000/v1` 上的 LiteLLM，自带 Postgres，虚拟密钥（创建、轮换、范围限制），带回退的路由和请求日志。
- **聊天与基准测试：** 测试聊天（直连引擎或经网关，可选通过自建 SearXNG 进行网页搜索），以及速度、大海捞针、
  沙箱中的代码测试、GSM8K、MMLU-Pro 和 IFEval 等基准。
- **运维：** 温度策略、每晚备份（可选加密）、用于无网安装的离线套件（`scripts/kit.py`）、从签名发布版更新管理器和代理，
  可在仪表盘或控制台进行（坏版本会自动回滚）、节点网络设置（Wi-Fi/IPv4，带自动回滚）、局域网 HTTPS，使用受名称约束的本地 CA。

## ComfyUI

图像和视频生成与您的 LLM 由同一个管理器管理：

- **像模型一样启动和停止**，运行在您选择的节点上。您设定为它预留多少内存，管理器在每次启动前会将其与 LLM 一并计算。
- **登录仪表盘后即可打开**，地址为 `https://<节点>:8444/<模型名称>/`，供操作员和管理员使用。
- **模型文件**在 Weights 页面管理：按类别显示，可从 Hugging Face、Civitai 或链接下载。该页面还会显示您保存的工作流缺少哪些模型。
- **AI 智能体**使用内置的 MCP 服务器 `https://<节点>:8444/mcp`：用新的提示词和参数运行已保存的工作流、批量排队并取回结果。
  智能体密钥只能用于生成，不能访问 ComfyUI 页面。

设置方法：在节点上运行 `bash scripts/spark/build-comfyui.sh`（约 10 分钟），并在 Engines 页面添加该镜像。然后在 Weights 页面设置模型文件夹，
并创建使用 `comfyui` 引擎的模型。镜像不含 ComfyUI-Manager，因此自定义节点需要您自己构建镜像。详情见 [comfyui.md](comfyui.md)。

## 要求

- NVIDIA DGX Spark 或其他运行 DGX OS（Ubuntu 24.04，arm64）的 GB10 系统，装有 NVIDIA 驱动和 Docker。`nvidia-smi` 必须可用。
- Python ≥ 3.12 且带 venv，systemd 用户服务（`loginctl enable-linger`），≥ 10 GB 可用磁盘空间，另加模型和引擎镜像所需空间。
- 最多两个节点；第二台 Spark 通过直连 QSFP 链路加入。

## 快速开始

在一台有 Docker 并能联网的 arm64 机器上（Spark 本身即可）：

```bash
bash scripts/release.sh             # 生成 dist/dgx-spark-manager-<版本>-<commit>-arm64.tar
tar -xf dist/dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check             # 只做检查，不做任何更改
bash install.sh                     # 以 systemd --user 服务安装到 ~/dgx，仅本机可访问
bash install.sh --lan               # 同上，并向局域网开放：仪表盘 :8443，ComfyUI :8444，网关 :4000
```

v0.4.0 之后的发布版在 Assets 中还提供不含镜像的现成安装包，适用于能联网的节点。

首个管理员密码在 `~/dgx/admin.pw`（0600）中。仪表盘地址为 `https://localhost:8443`，网关地址为 `http://localhost:4000/v1`；
使用 `--lan` 时把 `localhost` 换成节点地址。不使用时请通过隧道访问：`ssh -L 8443:127.0.0.1:8443 <用户>@<节点>`。
升级时运行同一个脚本；升级失败会自动回滚。自定义设置写在 `~/dgx/cp.local.env` 中。

引擎镜像不会公开发布。请在节点上构建：使用 `docker/`，或使用 `scripts/spark/` 中的
`vllm-update.py`、`build-llamacpp.sh` 和 `build-comfyui.sh`，然后在 Engines 页面添加。

完整指南见 [install.md](install.md)，涵盖升级、第二个节点、Windows 上信任 HTTPS 证书以及无网安装。

内部名称（`dgx-cp`、`dgx-agent` 服务，`~/dgx`，`dgx-kit/*` 镜像）早于 AIPossum 这个名字，为兼容现有安装而保留。

## 仓库结构

| 路径 | 内容 |
|---|---|
| `cp/` | 控制平面（Python、FastAPI）：REST API、调度器、网关管理 |
| `agent/` | 节点代理（Go）：遥测、容器、权重；通过 mTLS gRPC 连接控制平面 |
| `ui/` | 仪表盘（React + Vite） |
| `db/migrations/` | SQLite 注册表结构 |
| `docker/` | 面向 GB10 的引擎镜像 |
| `scripts/` | 发布、安装、离线套件、节点脚本（`scripts/spark/`） |
| `openapi.yaml`、`proto/` | REST 和 gRPC 接口契约 |

各部分如何协作：[架构](architecture.md)。页面导览：[仪表盘指南](user-guide.md)。全部文档：[`docs/`](../../README.md)。
最初的设计文档和界面原型保存在 [`docs/design/`](../../design/) 中（俄文）。

## 开发

```bash
cd cp && python -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/pytest -q
cd agent && go test ./...
cd ui && npm ci && npm run build
bash scripts/gate0.sh               # 接口契约一致性检查
```

## 安全

在把节点暴露到你无法控制的网络之前，请先阅读 [SECURITY.md](SECURITY.md)。

## 致谢

向 **[DGX-kit](https://github.com/q-a-z/dgx-kit)** 的作者 [q-a-z](https://github.com/q-a-z) 致以问候和敬意。正是这个项目启发了本项目：
我们最初就是用它运行自己的 Spark，它让我们看到一台机器的自托管仪表盘可以做得多好。把所有模型放在同一个 OpenAI 兼容的
LiteLLM 地址后面、直接在仪表盘里测试模型，这两个想法都来自那里。去看看吧，谢谢！

AIPossum Manager 是一个独立项目。它的问题请在这里报告，不要报告给 DGX-kit。

## 许可证

[Apache License 2.0](../../../LICENSE)。
