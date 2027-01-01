<!-- translated from docs/comfyui.md @ 7a7a863 -->
> 英語版からの翻訳です。内容が異なる場合は[英語版](../../comfyui.md)が優先されます。

# マネージャーでの ComfyUI

ComfyUI は管理対象のエンジン（`comfyui`）として動作します。選んだノード上でメモリを予約したコンテナとして動き、Models ページで起動・停止します。
ComfyUI のモデルフォルダーは Weights ページで管理します。

## アクセス

マネージャーは ComfyUI を別の HTTPS ポートで提供します（デフォルトはダッシュボードの HTTPS アドレス上の `8444`。`cp.local.env` の
`DGX_COMFY_LISTEN=host:port` で変更、`off` で無効化）。証明書はダッシュボードと同じです。

- ブラウザー：`https://<ホスト>:8444/<モデル名>/`。ログインはダッシュボードと同じです（operator と admin）。
- エージェントとスクリプト：ComfyUI モデルのカードでエージェントキーを作成し、`Authorization: Bearer dgxk_…` を送ります。
  - このキーはバッチ API にのみアクセスできます：`https://<ホスト>:8444/<モデル名>/api/…` の `prompt`、`queue`、`history`、`view`、
    `upload/image`、`object_info`、`interrupt`、`free`、`ws`。
  - キーでは ComfyUI のページ、設定、Manager にはアクセスできません。

## エージェント用 MCP サーバー

`https://<ホスト>:8444/mcp` は Streamable HTTP（JSON レスポンス、SSE なし）で MCP を提供し、同じエージェントキーを使います。

```sh
claude mcp add --transport http comfyui https://<ホスト>:8444/mcp --header "Authorization: Bearer $COMFY_KEY"
```

Node.js のクライアントはダッシュボードのルート証明書を信頼する必要があります：`NODE_EXTRA_CA_CERTS=web-ca.pem`。

ワークフローは ComfyUI 自体から取ります：

1. ComfyUI の UI でワークフローを保存します。
2. 同じワークフローを UI で一度実行し、成功させます。

その実行の API グラフがテンプレートになります。テンプレートは `user/<user>/dgx-templates/` に固定されるので、ComfyUI を再起動しても残ります。
UI でのより新しい成功した実行がそれを置き換えます。`pin_run` で固定したテンプレートはそのまま残ります。

ComfyUI の組み込みテンプレートは同じワークフロー ID を共有することが多いため、実行はグラフ自体によって保存済みのワークフローと照合されます。
テンプレートを実行してそのまま保存しても問題ありません。ワークフローを大きく変更して保存していない場合は、保存してからもう一度実行するか、`pin_run` を使ってください。

comfy.org の有料 API（OpenAI など）を呼ぶノードはブラウザーセッションの comfy.org ログインを使うため、エージェントからの実行では動きません。

| ツール | 内容 |
|---|---|
| `list_workflows` | 保存済みのワークフローと固定テンプレートを一覧表示します。`runnable` が false のとき、`reason_text` が理由（`not_run`、`run_failed`）を示します。`unsaved_runs` は実行されたが一度も保存されていないグラフを示します。 |
| `recent_runs` | UI とエージェントからの最近の実行を一覧表示します：状態、ノードのエラー、一致したワークフロー、出力ファイル。 |
| `describe_workflow` | 変更できる入力を、`<ノード id>.<入力>` または `<ノードのタイトル>.<入力>` をキーとして、現在の値とともに一覧表示します。 |
| `run_workflow` | 実行をキューに入れます。`params` または `batch`（params オブジェクトのリスト）と `count` を受け付けます。複数の実行をキューに入れるときは、`randomize_seed` が false でない限りシードをランダム化します。 |
| `get_results` | 各実行の状態と、プロキシ URL としての出力ファイル（同じキーで取得）を返します。`wait_s` は実行の完了を待ちます。`inline_images` はレスポンスに最大 8 枚の画像を含めます。 |
| `upload_image` | `LoadImage` 用の入力画像をアップロードします。 |
| `queue_status` | 実行中と待機中のキュー、空き VRAM を表示します。 |
| `pin_run` | 成功した実行を名前付きテンプレートとして固定します。保存されていないワークフローの実行も含みます。 |

すべてのツールはオプションの `instance`（ComfyUI モデル名）を受け付けます。ComfyUI を複数動かしているときだけ必要です。
