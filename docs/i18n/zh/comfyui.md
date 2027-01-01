<!-- translated from docs/comfyui.md @ 7a7a863 -->
> 译自英文。如有出入，以[英文原文](../../comfyui.md)为准。

# 管理器中的 ComfyUI

ComfyUI 作为受管理的引擎（`comfyui`）运行：在你选择的节点上运行一个预留内存的容器，在 Models 页面启动和停止。
ComfyUI 的模型目录在 Weights 页面管理。

## 访问

管理器在单独的 HTTPS 端口上提供 ComfyUI（默认是仪表盘 HTTPS 地址上的 `8444`；在 `cp.local.env` 中设置
`DGX_COMFY_LISTEN=host:port` 可修改，设为 `off` 则关闭）。证书与仪表盘相同。

- 浏览器：`https://<主机>:8444/<模型名>/`。登录方式与仪表盘相同（operator 和 admin）。
- 代理和脚本：在 ComfyUI 模型卡片上创建代理密钥，然后发送 `Authorization: Bearer dgxk_…`。
  - 该密钥只能访问批处理 API：`prompt`、`queue`、`history`、`view`、`upload/image`、`object_info`、`interrupt`、`free`
    和 `ws`，路径为 `https://<主机>:8444/<模型名>/api/…`。
  - 使用密钥无法访问 ComfyUI 的页面、设置和 Manager。

## 面向代理的 MCP 服务器

`https://<主机>:8444/mcp` 通过 Streamable HTTP 提供 MCP（JSON 响应，无 SSE），使用同一个代理密钥。

```sh
claude mcp add --transport http comfyui https://<主机>:8444/mcp --header "Authorization: Bearer $COMFY_KEY"
```

Node.js 客户端需要信任仪表盘根证书：`NODE_EXTRA_CA_CERTS=web-ca.pem`。

工作流来自 ComfyUI 本身：

1. 在 ComfyUI 界面中保存工作流。
2. 在界面中运行一次同一个工作流，并让它成功完成。

那次运行的 API 图会成为模板。模板固定保存在 `user/<user>/dgx-templates/` 中，因此 ComfyUI 重启后依然存在。
界面中更新的一次成功运行会替换它；用 `pin_run` 固定的模板保持不变。

运行记录是按图本身与已保存的工作流匹配的，因为 ComfyUI 的内置模板常常共用同一个工作流 id。运行一个模板后原样保存也可以。
如果你大幅修改了工作流却没有保存，请先保存再运行一次，或使用 `pin_run`。

调用 comfy.org 付费 API（OpenAI 等）的节点使用浏览器会话中的 comfy.org 登录，因此在代理发起的运行中无法使用。

| 工具 | 作用 |
|---|---|
| `list_workflows` | 列出已保存的工作流和固定的模板。`runnable` 为 false 时，`reason_text` 说明原因（`not_run`、`run_failed`）。`unsaved_runs` 列出运行过但从未保存的图。 |
| `recent_runs` | 列出来自界面和代理的最近运行：状态、节点错误、对应的工作流、输出文件。 |
| `describe_workflow` | 列出可修改的输入，键为 `<节点 id>.<输入>` 或 `<节点标题>.<输入>`，并给出当前值。 |
| `run_workflow` | 将运行加入队列。接受 `params` 或 `batch`（params 对象列表），以及 `count`。一次加入多个运行时，除非 `randomize_seed` 为 false，否则随机化种子。 |
| `get_results` | 返回每次运行的状态，以及作为代理 URL 的输出文件（用同一密钥获取）。`wait_s` 等待运行完成；`inline_images` 在响应中直接返回最多 8 张图片。 |
| `upload_image` | 为 `LoadImage` 上传输入图片。 |
| `queue_status` | 显示正在运行和等待中的队列以及空闲显存。 |
| `pin_run` | 把某次成功运行固定为命名模板，包括未保存工作流的运行。 |

每个工具都接受可选的 `instance`（ComfyUI 模型名）。只有在运行多个 ComfyUI 时才需要它。
