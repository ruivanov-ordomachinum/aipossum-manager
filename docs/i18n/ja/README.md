<!-- translated from public/README.md @ f1cd1c3 -->
> 英語版からの翻訳です。内容が異なる場合は[英語版](../../../README.md)が優先されます。

# AIPossum Manager for NVIDIA DGX Spark

1 台または 2 台の NVIDIA DGX Spark（GB10）で LLM と ComfyUI を動かすためのセルフホスト型コントロールプレーンです。Web ダッシュボード、
モデルのライフサイクル管理、コンテナで分離された vLLM と llama.cpp エンジン、API キー付きの OpenAI 互換 LiteLLM ゲートウェイを備えています。
テレメトリ、アラート、ベンチマークスイートも組み込まれています。

> 独立したコミュニティプロジェクトです。NVIDIA とは提携しておらず、NVIDIA による承認やサポートもありません。「NVIDIA」および「DGX Spark」は NVIDIA Corporation の商標です。

**[ライブデモを試す](https://ruivanov-ordomachinum.github.io/aipossum-manager/)**：本物のダッシュボードを、2 台の Spark の架空データでブラウザー上で動かせます。インストールは不要です。

## 機能

- **ダッシュボード（10 言語、ライト/ダーク）：** ノード、GPU/CPU/メモリ/温度のグラフ、モデルごとのスループット、アラート。
- **モデル：** ローカルの重みまたは Hugging Face から作成。起動、停止、再起動、ヘルスチェック、起動前のメモリ適合チェック、
  ノード喪失時の自動移動、2 ノードにまたがるレプリカ、保護モデル。
- **エンジン：** GB10 向けにビルドした vLLM と llama.cpp のコンテナイメージ（`docker/`）。投機的デコーディング（DFlash/DSpark/EAGLE のドラフトモデル）に対応。
  `scripts/spark/vllm-update.py` で新しい vLLM のリリース版や nightly 版を 1 コマンドで追加できます。
- **ComfyUI：** LLM と並べて画像や動画を生成。同じログインで利用でき、AI エージェント用の MCP サーバーも備えています。[詳細は下記](#comfyui)。
- **重みライブラリ：** ノードごとにモデルの重みをスキャン、ダウンロード、削除。Hugging Face トークンは暗号化して保存。
- **ゲートウェイ：** `:4000/v1` の LiteLLM。専用の Postgres、仮想キー（作成、ローテーション、スコープ）、フォールバック付きルート、リクエストログ。
- **チャットとベンチマーク：** テストチャット（エンジン直結またはゲートウェイ経由、自前の SearXNG による Web 検索はオプション）と、
  速度、needle-in-a-haystack、サンドボックスでのコードテスト、GSM8K、MMLU-Pro、IFEval のベンチマーク。
- **運用：** 温度ポリシー、夜間バックアップ（暗号化も可能）、ネットワークのない環境へのインストール用オフラインキット（`scripts/kit.py`）、
  署名付きリリースからのマネージャーとエージェントの更新（ダッシュボードまたはコンソールから。不良リリースは自動ロールバック）、
  ノードのネットワーク設定（Wi-Fi/IPv4、自動ロールバック付き）、名前制約付きローカル CA による LAN 上の HTTPS。

## ComfyUI

画像と動画の生成も、LLM と同じマネージャーで管理します。

- **モデルと同じように起動・停止**でき、実行するノードを選べます。確保するメモリ量を設定すると、マネージャーは起動のたびに LLM の分と合わせて計算します。
- **ダッシュボードにログインして開きます。** アドレスは `https://<ノード>:8444/<モデル名>/` で、オペレーターと管理者が利用できます。
- **モデルファイル**は Weights ページで管理します。カテゴリ別に表示し、Hugging Face、Civitai、またはリンクからダウンロードできます。保存済みワークフローに足りないモデルも表示します。
- **AI エージェント**は内蔵の MCP サーバー `https://<ノード>:8444/mcp` を使い、保存済みワークフローを新しいプロンプトや設定で実行し、まとめてキューに入れ、結果を受け取ります。
  エージェントキーで使えるのは生成だけで、ComfyUI のページにはアクセスできません。

セットアップするには、ノードで `bash scripts/spark/build-comfyui.sh` を実行し（約 10 分）、Engines ページでイメージを追加します。次に Weights ページでモデルフォルダーを設定し、
`comfyui` エンジンのモデルを作成します。ComfyUI-Manager は含まれないため、カスタムノードには独自のイメージが必要です。詳細：[comfyui.md](comfyui.md)。

## 要件

- NVIDIA DGX Spark、または DGX OS（Ubuntu 24.04、arm64）と NVIDIA ドライバー、Docker が入った GB10 システム。`nvidia-smi` が動作すること。
- venv 付きの Python ≥ 3.12、systemd ユーザーサービス（`loginctl enable-linger`）、10 GB 以上の空きディスク容量に加え、モデルとエンジンイメージ用の容量。
- ノードは最大 2 台。2 台目の Spark は直結の QSFP リンクで参加します。

## クイックスタート

Docker があり、インターネットに接続できる arm64 マシン（Spark 自体でも可）で：

```bash
bash scripts/release.sh             # dist/dgx-spark-manager-<バージョン>-<commit>-arm64.tar を生成
tar -xf dist/dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check             # チェックのみで、何も変更しない
bash install.sh                     # systemd --user サービスとして ~/dgx にインストール、ローカルのみ
bash install.sh --lan               # 同上、さらに LAN に公開：ダッシュボード :8443、ComfyUI :8444、ゲートウェイ :4000
```

v0.4.0 以降のリリースでは、インターネットに接続できるノード向けに、イメージを含まない完成版パッケージも Assets に添付されます。

最初の管理者パスワードは `~/dgx/admin.pw`（0600）にあります。ダッシュボードは `https://localhost:8443`、ゲートウェイは
`http://localhost:4000/v1` です。`--lan` を使う場合は `localhost` をノードのアドレスに置き換えてください。使わない場合はトンネル経由で：
`ssh -L 8443:127.0.0.1:8443 <ユーザー>@<ノード>`。アップグレードも同じスクリプトで行い、失敗すればロールバックされます。独自の設定は `~/dgx/cp.local.env` に書きます。

エンジンイメージは公開されていません。ノード上で `docker/`、または `scripts/spark/` の
`vllm-update.py`、`build-llamacpp.sh`、`build-comfyui.sh` を使ってビルドし、Engines ページで追加してください。

アップグレード、2 台目のノード、Windows での HTTPS 証明書の信頼、ネットワークのない環境へのインストールを含む完全なガイドは
[install.md](install.md) にあります。

内部名（`dgx-cp`、`dgx-agent` サービス、`~/dgx`、`dgx-kit/*` イメージ）は AIPossum という名前より前からあり、既存のインストールとの互換性のために残しています。

## リポジトリ構成

| パス | 内容 |
|---|---|
| `cp/` | コントロールプレーン（Python、FastAPI）：REST API、スケジューラー、ゲートウェイ管理 |
| `agent/` | ノードエージェント（Go）：テレメトリ、コンテナ、重み。mTLS gRPC でコントロールプレーンに接続 |
| `ui/` | ダッシュボード（React + Vite） |
| `db/migrations/` | SQLite レジストリのスキーマ |
| `docker/` | GB10 向けエンジンイメージ |
| `scripts/` | リリース、インストール、オフラインキット、ノード用スクリプト（`scripts/spark/`） |
| `openapi.yaml`、`proto/` | REST と gRPC の契約 |

全体の仕組み：[アーキテクチャ](architecture.md)。ページの案内：[ダッシュボードガイド](user-guide.md)。すべてのドキュメント：[`docs/`](../../README.md)。
当初の設計ドキュメントと UI モックアップは [`docs/design/`](../../design/)（ロシア語）に保管しています。

## 開発

```bash
cd cp && python -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/pytest -q
cd agent && go test ./...
cd ui && npm ci && npm run build
bash scripts/gate0.sh               # 契約の整合性チェック
```

## セキュリティ

自分で管理していないネットワークにノードを公開する前に、[SECURITY.md](SECURITY.md) をお読みください。

## 謝辞

**[DGX-kit](https://github.com/q-a-z/dgx-kit)** の作者 [q-a-z](https://github.com/q-a-z) に挨拶と敬意を。このプロジェクトのきっかけはこれでした。
私たちは最初 DGX-kit で Spark を動かしていて、1 台のマシンのためのセルフホスト型ダッシュボードがどれほど良いものになり得るかを知りました。
すべてのモデルを 1 つの OpenAI 互換 LiteLLM エンドポイントの背後に置くこと、ダッシュボードから直接モデルを試すこと、この 2 つのアイデアはそこから来ています。
ぜひご覧ください。ありがとう！

AIPossum Manager は独立したプロジェクトです。その問題はここに報告し、DGX-kit には報告しないでください。

## ライセンス

[Apache License 2.0](../../../LICENSE)。
