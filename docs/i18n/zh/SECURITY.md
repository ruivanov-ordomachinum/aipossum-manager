<!-- translated from public/SECURITY.md @ f3ef48f -->
> 译自英文。如有出入，以[英文原文](../../../SECURITY.md)为准。

# 安全

## 报告漏洞

请通过 GitHub 的 “Report a vulnerability” 按钮（本仓库的 Security 标签页）私下报告漏洞。不要为此创建公开的 issue。

## 部署说明

- **Operator 和 admin 实际上掌控着节点。** 他们选择容器镜像、命令和挂载，而代理的用户在 `docker` 组中，这相当于 root。
  只把这些角色交给你愿意给 shell 的人。
- 代理按节点自己的规则检查控制平面的命令：目录、镜像，以及仪表盘能否更新代理（`policy.json`，参见 [install.md](install.md)）。
  密钥和系统目录始终禁止访问。引擎不带额外的 Linux capabilities、启用 `no-new-privileges` 运行，但使用宿主机网络，因此能访问
  127.0.0.1 上的服务。这能限制控制平面被盗后的损害，但它不是沙箱。默认情况下控制平面还能替换代理；如果你不想把这件事交给它，
  请设置 `"agent_update": false`。
- 默认情况下所有服务只监听 127.0.0.1。`install.sh --lan` 向网络开放三个端口：`:8443`（仪表盘，HTTPS）、`:8444`（ComfyUI 及其
  MCP 服务器，HTTPS）和 `:4000`（模型网关，纯 HTTP，因此客户端密钥在线路上可被读取）。跨网络访问时，建议使用
  `https://<节点>:8443/gateway/v1` 上的同一个网关。安装程序最后会打印每个监听地址。管理器是为可信的局域网设计的：不要把这些端口暴露到互联网。
- 使用第二个节点（`--link-addr`）时，控制平面还会在直连链路地址上监听：`:18443`（mTLS）和 `:8080`（HTTP，用于配对）。
  配对码从不发送：双方证明自己知道它，代理会拒绝被篡改的应答。本地构建的引擎镜像也通过这个 HTTP 端口不带签名地复制，
  所以请使用直连线缆，而不是共享网络。
- 在你自己的反向代理后面时，请在 `cp.local.env` 中设置 `DGX_TRUSTED_PROXIES`。否则转发的客户端地址会被忽略。
- 机密在节点上生成，从不离开节点：`~/dgx/admin.pw`、`data/gateway/*.env`（网关主密钥、数据库密码）、`data/keys/secrets.key`
  （加密 HF 令牌）、`data/pki/*.key`。全部是 0600。不要把它们放进版本控制。`data/backups` 中的每晚备份包含这些密钥。运行
  `dgx-cp backup-key new` 用不保存在节点上的密钥加密它们；在那之前备份未加密，请保护好每一份副本。
- 首次登录后修改初始管理员密码。升级和节点脚本不需要它。
- 已保存的下载令牌只会发送到它自己的主机（默认是 Hugging Face），且只通过 HTTPS。
- HTTPS 使用本地根证书 `data/pki/web-ca.pem`。它的 NameConstraints 只允许节点的名称、`localhost` 和节点所在的网络
  （0.4.3 之前创建的根证书：所有私有地址和 `.local`）。请在电脑上信任这个根证书，而不是关闭证书检查，或者使用你自己的证书
  （`DGX_CP_TLS_CERT`、`DGX_CP_TLS_KEY`）。
- 代理通过 mTLS 连接控制平面，使用控制平面自己的集群 CA 签发的证书，因此可以在仪表盘中吊销节点。
- 模型在基准测试期间编写的代码运行在无网络的 Docker 沙箱中，有 CPU 和时间限制。
- 管理器每天向 `api.github.com` 查询一次最新版本号，以便通知管理员有新版本。请求不携带任何关于安装的数据，也不会下载或安装任何东西。
  可在 Nodes 页面关闭，或在 `cp.local.env` 中设置 `DGX_UPDATE_CHECK=0`。
- 只有管理员按下按钮后才会开始更新。只有当安装包的校验和由内置在当前运行版本中的发布密钥（`cp/dgx_cp/relsig.py`）签名，
  并且版本更新时，管理器才会安装它。这个密钥不保存在 GitHub 上，因此仅有仓库访问权限不足以发布更新。
- 依赖和镜像扫描：`.github/workflows/security.yml`（pip-audit、govulncheck、npm audit）和 `scripts/spark/vulncheck.sh`（节点上的 trivy）。
