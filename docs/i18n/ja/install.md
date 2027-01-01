<!-- translated from docs/install.md @ f3ef48f -->
> 英語版からの翻訳です。内容が異なる場合は[英語版](../../install.md)が優先されます。

# DGX OS への AIPossum Manager のインストール

インターネットの有無にかかわらず、コマンド 1 つです。手順は 2 つ：インターネットのある場所でパッケージを作り、それをノードにインストールします。

## 1. パッケージ（`scripts/release.sh`）

Docker があり、インターネットに接続できる arm64 マシンで（Spark 自体でも可、ソースディレクトリから）：

```bash
bash scripts/release.sh                                   # コード、エージェント、UI、Python wheel、サービスのイメージ
bash scripts/release.sh --engine vllm/vllm-openai:v0.30.0 # さらにエンジンイメージ。ネットワークがまったくないノード用（数十 GB）
bash scripts/release.sh --no-images                       # イメージなし：install.sh が同じバージョンを自分で取得
```

v0.4.0 以降の各リリースでは、GitHub がイメージを含まないパッケージも作ります：Releases → Assets。隣にチェックサム（`.sha256`）と
所有者の署名（`.sha256.sig`）があります。マネージャーがすでに動いているノードでは、ダウンロードしたパッケージを
`~/dgx/.venv/bin/dgx-cp verify-package <パッケージ>.tar` で検証します。最初のインストールの前は OpenSSH を使います：

```bash
P=dgx-spark-manager-<version>-<commit>-arm64.tar
echo 'aipossum-release ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINvpRNirDlhEJiYFVUrCFUdNaIABqjU3f0VY/QCfTr3E' > signers
ssh-keygen -Y verify -f signers -I aipossum-release -n aipossum-release -s $P.sha256.sig < $P.sha256 && sha256sum -c $P.sha256
```

結果は `dist/dgx-spark-manager-<version>-<commit>-arm64.tar` です。中身：

| | |
|---|---|
| `agent/dgx-agent` | 静的なエージェントバイナリ |
| `ui/dist` | ビルド済みのダッシュボード |
| `wheels/` | コントロールプレーンとそのすべての依存関係（cp312、aarch64）、`pip install --no-index` 用 |
| `cp/`、`db/`、`scripts/`、`openapi.yaml` | コントロールプレーンのソース、マイグレーション、補助スクリプト |
| `images/` + `manifest` | サービスイメージの `docker save`：ゲートウェイ（LiteLLM）、Postgres 16、Prometheus、ベンチマークのサンドボックス python:3.12-slim、SearXNG。`--engine` 使用時はエンジンも |
| `install.sh`、`SHA256SUMS`、`VERSION` | インストーラー、チェックサム、バージョン |

## 2. インストール（`install.sh`）

`docker` グループの一般ユーザーで（root ではなく）：

```bash
tar -xf dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check     # チェックのみで、何も変更しない
bash install.sh             # ~/dgx にインストール。同じかより新しいパッケージで再実行するとアップグレード
```

**新しいバージョン。** マネージャーは 1 日 1 回 GitHub に最新リリースの番号を問い合わせ、管理者に「Version … is available」バーを
表示します。GitHub に見えるのはリクエストのアドレスだけで、何も勝手にダウンロードやインストールはされません。無効にするには：
Nodes →「Manager version」、または `cp.local.env` に `DGX_UPDATE_CHECK=0`。

**ワンクリック更新**（管理者）：Nodes →「Manager version」→「Update to …」。マネージャーはリリースのパッケージをダウンロードし、
所有者の署名を検証して、同じ `install.sh` でインストールします。ダッシュボードは 1〜2 分使えませんが、モデルとゲートウェイは動き続けます。
新しいバージョンでゲートウェイの再起動が必要な場合は、先に確認されます。新しいバージョンが起動しない、準備完了にならない、
またはノードのエージェントが 3 分以内に再接続しない場合は、以前のプログラム、設定、レジストリが戻ります。インストール途中の停電の後も
同様です。インターネットのないノードでは、リリースページの 3 つのファイル（`.tar`、`.sha256`、`.sha256.sig`）で
「Update from a file…」を使います。リリースで Prometheus のバージョンが変わる場合は、そのイメージを事前に読み込んでください。
インストールのログは `data/updates/install.log` です。このボタンはパッケージ（`install.sh`）からのインストールにだけあります。
他のノードのエージェントは、その後同じ Nodes の表から更新します。

ダウンロードしたパッケージは署名で検証してください（セクション 1）。アーカイブ内の `SHA256SUMS` は破損を防ぎますが、すり替えは防ぎません。

チェック項目：arm64、sudo 不要の Docker、nvidia ランタイム、venv 付きの python3 ≥ 3.12、10 GB 以上のディスク、空きポート
（コントロールプレーン 8080、HTTPS 8443、ComfyUI/MCP 8444、gRPC 18443、ゲートウェイ 4000 とそのデータベース 15432、
Prometheus 9090/9091）、systemd `--user`、linger、パッケージのチェックサム。`--dir` のディレクトリは新規、空、または以前の
インストールである必要があります。ほかのものに属するディレクトリでは、インストーラーは何も変更しません。

その後：イメージの `docker load` → コードを `~/dgx` に → パッケージの wheel から venv → `cp.env` → ゲートウェイ専用の Postgres
（`dgx-gateway-db`、127.0.0.1:15432）とマスターキー（ノード上で生成、`data/gateway/*.env`、0600）→ 最初の管理者（パスワードは
`~/dgx/admin.pw`、0600）→ `dgx-cp` と `dgx-agent` のユニット（systemd `--user`）→ エージェントのペアリング → `/readyz` と
ノードのオンライン。秘密情報は決して表示されません。インストールが中断したら、同じコマンドをもう一度実行してください。
各ステップが自身の結果を確認し、失敗した所から続行します。

**アップグレード**：新しいパッケージの同じ `install.sh`。サービスが停止し、レジストリが `data/backups/pre-upgrade-*.sqlite` に
コピーされ（隣に以前の `cp.env`）、コードが置き換わります。`data/`、鍵、エージェントの状態、ユーザー、すべてのアドレスとポート、
ゲートウェイのイメージは保持されるので、ゲートウェイのクライアントは何も気づきません。モデルとゲートウェイはコンテナなので、
アップグレードで再起動されません。管理者パスワードは不要です。

0.4.3 以降、コンソールからのアップグレードもボタンと同じく安全です。以前のバージョンを先に退避し、新しいバージョンが起動しない、
準備完了にならない、またはそのエージェントが再接続しない場合は、以前のプログラム、設定、レジストリが戻ります。Ctrl+C でも戻ります。
SSH セッションが切れてもアップグレードは中断されません。

**インストール後に待ち受けるもの**（インストーラーも同じ一覧を表示します）：

| アドレス | 内容 | `--lan` 使用時 |
|---|---|---|
| `127.0.0.1:8080` | HTTP のダッシュボードと API、コントロールプレーン経由のゲートウェイ `/gateway/v1` | 変更なし |
| `127.0.0.1:8443` | HTTPS のダッシュボード、`/gateway/v1` も | `0.0.0.0` |
| `127.0.0.1:8444` | HTTPS の ComfyUI と MCP | `0.0.0.0` |
| `127.0.0.1:4000` | モデルゲートウェイ（LiteLLM）、HTTP | `0.0.0.0` |
| `127.0.0.1:18443` | エージェントチャネル、mTLS | 変更なし |
| `127.0.0.1:15432`、`9090`、`9091`、`18000…` | ゲートウェイのデータベース、Prometheus、コントロールプレーンのメトリクス、モデルエンジン | 変更なし |

デフォルトではネットワークから何も到達できません。PC からはトンネルを使います：`ssh -L 8443:127.0.0.1:8443 <ユーザー>@<ノード>` で
`https://localhost:8443` を開きます。ノードを LAN に公開するには：`bash install.sh --lan`（`--no-lan` で再び閉じる）。
個別には：`--https ADDR:PORT|off`、`--comfy ADDR:PORT|off`、`--gateway-host ADDR`。`:4000` ではクライアントキーが平文で送られるため、
ネットワーク越しには `https://<ノード>:8443/gateway/v1` のほうが安全です。`--link-addr` は直結リンクのアドレスで 8080 と 18443 も開きます。

**コントロールプレーンの独自設定**は `~/dgx/cp.local.env` に書きます（`KEY=value` の行、その後 `systemctl --user restart dgx-cp`）。
これは `cp.env` より優先され、アップグレードでこのファイルが変更されることはありません。以前 `cp.env` に追加した行は自動でここに
移されます。例：`DGX_LOG_FORMAT=text` で JSON ではなくテキストのログ（`journalctl --user -u dgx-cp`）。
`DGX_TRUSTED_PROXIES=10.0.0.5` で自前のリバースプロキシのアドレスを指定します。コントロールプレーンが `X-Forwarded-For` と
`X-Forwarded-Proto` を受け付ける唯一の送信元です。`Origin` はそれと照合されるため、プロキシは元の `Host` を渡す必要があります。

**一度だけ、sudo で：** `sudo loginctl enable-linger $USER`（ログインなしでブート時にサービスが起動）。venv がなければ
`sudo apt install python3-venv`。Docker に sudo が必要なら `sudo usermod -aG docker $USER`。ユーザーは `user@UID`（systemd
`--user` マネージャー）が起動する**前に** docker グループに入っている必要があります。そうでないと、シェルは Docker を使えても
エージェントは使えません（環境のインストール時に「permission denied … docker.sock」）。install.sh がこれを確認し、`sudo reboot`
（または `sudo systemctl restart user@$(id -u)`）を求めます。ネットワークのないノードでは、ソースが pull の環境（例：ghcr.io の
`llama.cpp:cuda13`）はインストールできません。パッケージやキットのイメージを使ってください（`docker images | grep dgx-kit`、ソース build）。

**オプション：** `--dir`、`--cp-port`、`--grpc-port`、`--gateway-port 0`（ゲートウェイなし）、`--no-prometheus`、`--node-name`、
`--suffix`（1 つ目の横に 2 つ目をインストールするための、独自のユニット名とエージェントのコンテナラベル）、上記のアドレス。

**アンインストール：** `bash install.sh --uninstall` はこのインストールに属するものをすべて停止・削除します：ユニット、ゲートウェイ、
そのデータベース、Prometheus、チャットの検索サービス、モデルのコンテナ（`--keep-models` で残せます）。データディレクトリと Docker
ボリュームは残り、最後にその一覧が表示されます。`install.sh` を再実行すると、それらを使って続行します。`--uninstall --purge` は
確認の後にデータ（レジストリ、鍵、バックアップ、ボリューム）も削除します（端末がない場合は `--yes`）。モデルの重みと Docker
イメージは決して削除されません。

### 稼働中のシステムの横でのテストインストール

同じ Spark 上の 2 つ目のインストールは、稼働中のものを妨げません。独自のディレクトリ、ポート、ユニット、エージェントのコンテナラベル
（`DGX_AGENT_SCOPE`）を持ちます。ゲートウェイと Prometheus はノードに 1 つなので、オフにします：

```bash
bash install.sh --dir ~/dgx-test --cp-port 8180 --grpc-port 18543 --https off --gateway-port 0 --no-prometheus \
  --suffix -test --node-name spark-test
bash install.sh --uninstall --purge --dir ~/dgx-test --suffix -test
```

<a id="a-second-node-two-sparks-direct-qsfp-link"></a>

## 2 台目のノード（2 台の Spark、QSFP 直結）

QSFP ケーブルでつないだ最大 2 台の Spark。コントロールプレーン、ゲートウェイ、Prometheus は 1 台目のノードでのみ動作し、2 台目は
エージェントだけを動かします。2 台目のエージェントとそのモデルエンジンは直結リンク経由で動作します。エージェントの gRPC（mTLS）と
ペアリングは 1 台目のリンクアドレスへ向かい、エンジンは 2 台目のリンクアドレス（`DGX_AGENT_BIND`）で待ち受け、ゲートウェイ、
Prometheus、チャット、ベンチマークがそこにアクセスします。LAN に新しく開くものはありません。

1. **リンクアドレス**（sudo、一度だけ。再起動後も残ります）。インターフェースはケーブルを挿した ConnectX ポートです
   （`ip -br link`、例：`enp1s0f0np0`）：

   ```
   # 1 台目のノード
   sudo nmcli con add type ethernet ifname enp1s0f0np0 con-name dgx-link ipv4.method manual \
     ipv4.addresses 10.10.10.1/30 ipv6.method link-local 802-3-ethernet.mtu 9000
   sudo nmcli con up dgx-link
   # 2 台目のノード：同じ操作を 10.10.10.2/30 で
   ```
   1 台目のノードから `ping -c 3 10.10.10.2` で確認します。

2. **1 台目のノードが 2 台目を受け入れる：** `bash install.sh --link-addr 10.10.10.1`（アップグレードはデータを保持します）。
   コントロールプレーンが `10.10.10.1:18443`（gRPC）と `10.10.10.1:8080`（ペアリング用の API）で待ち受けを始めます。
   ゲートウェイとモデルは再起動されません。

3. **ペアリングコード：** 1 台目のダッシュボード → Nodes →「Add node」、名前は `spark-2`。コードは 1 回限りで、15 分間有効です。
   コード自体はネットワークを流れません。両ノードがそれを使って互いの身元を証明するので、リンク上の誰も自分の鍵や証明書を
   紛れ込ませることはできません。そのためには両側が 0.4.3 以降である必要があります。

4. **2 台目のノード：** パッケージから（または 1 台目のエージェントバイナリで、`--agent-bin`）：
   `bash install.sh --join 10.10.10.1 --code <コード>`。エンジン用のアドレスは自動検出されます（`ip route get`）。
   検出できない場合は `--bind 10.10.10.2`。2 台目ですでに単独のシステムが動いている場合は、先にそこで `bash install.sh --uninstall`
   を実行してください。

   その後、エージェントはコンソールなしで更新されます。1 台目が更新されると、Nodes ページに 2 台目の「Update to …」が表示されます。
   モデルは動き続けます。新しいバージョンが 1 分以内に再接続しなければ、エージェントは自分で以前のバージョンに戻ります。

5. **イメージと重み：** 2 台目には自分の分が必要です。エンジンイメージは通常どおりインストールします（Engines → ノードにインストール）。
   ローカルでビルドしたイメージは 1 台目から自動でコピーされます。ローカルモデルの重み：同じパスに `rsync`。Hugging Face の重みは
   エージェントがダウンロードします。

## LAN 上のダッシュボード（HTTPS）

新規インストールでは HTTPS は `127.0.0.1:8443` でのみ提供されます。LAN には `bash install.sh --lan` または
`--https 0.0.0.0:8443` を使います。アップグレードはアドレスを変えず、HTTPS を勝手に有効にもしません。

- `127.0.0.1:8080` の HTTP は残ります（トンネル、スクリプト、コントロールノードのエージェント）。HTTPS は同じプロセス内の同じ
  コントロールプレーンです。
- ノード証明書 `data/pki/web.pem`（リーフ + ルート、公開）と鍵 `data/pki/web.key`（0600）は、ダッシュボードのローカルルート
  `data/pki/web-ca.pem`（鍵 `web-ca.key`、0600、決してコピーしないこと）が署名します。これはクラスター CA ではありません。
  ルートは NameConstraints でこのノードの名前、localhost、ノードが属するネットワークに限定されているため、その鍵でも他人のサイトを
  偽装できません。0.4.3 より前に作られたルートはすべてのプライベートアドレスと `.local` もカバーしており、そのまま残ります。
  リーフの SAN にはホスト名、ホスト名.local、localhost、物理インターフェースの IPv4 アドレスが入ります。名前を追加するには
  `cp.local.env` に `DGX_CP_TLS_NAMES=a,b`。コントロールプレーンが期限の 30 日以内に起動したとき、または新しいアドレス
  （Wi-Fi の DHCP、QSFP リンク）を見つけたときにリーフが再発行されます。ノードが同じネットワークにいる限り、PC 側の作業は不要です。
  ルート（10 年）への信頼は残ります。
- 別のネットワークに移った、または古いルートを狭めたい場合：`data/pki/web-ca.key` と `data/pki/web-ca.pem` を削除し、
  `systemctl --user restart dgx-cp` を実行して、新しい `web-ca.pem` を PC にインポートします。現在のルートがカバーしないアドレスは
  ログに表示されます。
- **独自の証明書。** `cp.local.env` で `DGX_CP_TLS_CERT=/path/fullchain.pem` と `DGX_CP_TLS_KEY=/path/key.pem`
  （パスフレーズなし、インストールユーザーが読めること）を設定し、`systemctl --user restart dgx-cp`。ダッシュボードと ComfyUI が
  それを使い、ローカルルートは作られません。更新のたびに再起動してください。ファイルを読めない場合、HTTPS はオフのままで、
  理由がログに出ます。`http://127.0.0.1:8080` はトンネル経由で引き続き使えます。
- Windows PC でルートを信頼する（一度だけ。管理者権限は不要。Chrome と Edge はこれを使い、Firefox は独自のリストを持ちます）：
  ```powershell
  scp <user>@<node>:dgx/data/pki/web-ca.pem spark-web-ca.pem
  Import-Certificate -FilePath spark-web-ca.pem -CertStoreLocation Cert:\CurrentUser\Root
  ```
  インポート時のフィンガープリントを、ノード上の `openssl x509 -noout -fingerprint -sha256 -in ~/dgx/data/pki/web-ca.pem` と
  比較してください。
- HTTPS ではセッション Cookie は常に `Secure` です。使えない追加アドレス（リンクのケーブル、DHCP の変更）があっても
  コントロールプレーンは起動し、そのアドレスはログの警告とともにスキップされます。

<a id="node-network-from-the-dashboard-wi-fi-ipv4"></a>

## ダッシュボードからのノードのネットワーク（Wi-Fi、IPv4）

Nodes →「Network」（管理者のみ、ノードがオンライン）：Ethernet と Wi-Fi のインターフェース、Wi-Fi への接続（ネットワークの検索、SSID、
パスワード）、DHCP または固定アドレスでの IPv4、ゲートウェイと DNS。ノード上の NetworkManager を通じて動作します。

- オプション。polkit ルールでエージェントにネットワーク変更の権限を与えます。ノードごとに一度（sudo が必要）：
  `bash ~/dgx/scripts/network-admin.sh on`（インストールディレクトリを使ってください。例：`~/dgx`）（`off` で削除、`status` で確認）。
  ルールがなければページは読み取り専用です。許可される NetworkManager の操作は 4 つです（`network-admin.sh rule` でルールを表示）。
  0.4.2 より前はすべての操作が許可されていました。古いルールを狭めるには `on` をもう一度実行してください。
- 変更はすべて NetworkManager のチェックポイントの下で行われます。90 秒以内に「Keep」を押さなければ、ノードは自分で以前の設定に
  戻します。間違ったアドレスやパスワードでノードが永久に切り離されることはありません。
- 直結の QSFP リンク（`dgx-link`）は決して変更されません。エージェントがコントロールプレーンに届くインターフェースや、ブラウザーが
  つながっているインターフェースは、明示的なチェックボックスがあるときだけ変更されます。
- Wi-Fi のパスワードはコントロールプレーンのメモリを経由してノードに届き、レジストリ、ログ、プロセス引数には決して書かれません。
  ノード上では NetworkManager のプロファイル（0600）にのみ保存されます。
- イベント会場で：「Network」→「Wi-Fi network…」→ ネットワークを選ぶ → パスワード →「Connect」で Spark を会場の Wi-Fi に接続し、
  ダッシュボードが新しいアドレスで開いたら「Keep」を押します。ノードが以前に接続したネットワーク（NetworkManager のプロファイルが
  ある）ではパスワードは不要で、保存済みのものが使われます。新しいパスワードは同じプロファイル内で置き換わり、重複はできません。

## オフライン（エアギャップ）

`--engine …` で作ったパッケージにはすべてが入っています：Python wheel、エージェントバイナリ、UI、サービスとエンジンのイメージ。
モデルの重みは `source_kind=local`（ノード上のフォルダー）か、Weights ページで事前にダウンロードしておきます。品質ベンチマークの
データセットは、インターネットのあるノードで初回実行時に `data/bench/datasets` にキャッシュされます。そのフォルダーをパッケージと
一緒にオフラインのノードへ持ち込めます。

### イベント用キット：パッケージ + すぐ使えるモデル（`scripts/kit.py`）

自宅で、モデルが動いているノードで（約 150 GB の外付けディスク）：

```bash
python3 scripts/kit.py export --out /media/$USER/SSD/dgx-kit --models model-a,model-b
```

キットには `manifest.json`（ドラフトと投機的デコーディングの設定を含むモデル定義、エンジン環境、ゲートウェイでの名前）、
`files/`（重み、すべての GGUF シャード、ドラフト、マウント、ウォームアップ済みの vLLM JIT キャッシュ。これがないと初回起動で約 20 分
コンパイルします）、モデルのエンジンイメージを含む `release.sh` のパッケージ、`kit.py` が入ります。Hugging Face や URL の重みは
ローカルになるので、オフラインで何かをダウンロードすることはありません。再エクスポートでは変わった分だけをコピーします。

インターネットのないまっさらなノードで：

```bash
tar -xf /media/$USER/SSD/dgx-kit/dgx-spark-manager-*.tar && bash dgx-spark-manager-*/install.sh --lan
python3 /media/$USER/SSD/dgx-kit/kit.py import --start --client-key client
```

import はサイズを確認し（`kit.py verify`）、モデルのフォルダー（`mount_allowed_roots`）と JIT キャッシュにのみ書き込みます。
マニフェストにそれ以外のパスがあると、最初のファイルの前にインポートを止めます。ファイルは同じパスに置かれます（別のユーザーの場合、
パスと設定のホームディレクトリがそのユーザーのものに置き換わります）。インポートは読み込んだイメージから環境を登録し（pull なし）、
モデルを作成し（vLLM は `HF_HUB_OFFLINE=1`）、以前の名前でゲートウェイに公開し、1 つずつ起動して、クライアントアプリ用の
ゲートウェイキーを `~/dgx/client.key`（0600）に作ります。ゲートウェイのアドレスはイベント会場のネットワークでのノードの IP、
ポート 4000 です（`--lan` でインストールしてください。ないとゲートウェイは 127.0.0.1 でしか待ち受けません）。

**クラスターのノードを単独にする（ダッシュボードにモードができるまでは手作業）。** 重みはすでにノードにあるので、コピーは不要です。
1 台目のノードで `kit.py export --out ~/kit-spark2 --models <そのノードのモデル> --manifest-only` を実行し、フォルダーをノードに
コピー（`scp -r`）して、そこで `bash install.sh --uninstall`（クラスターのエージェント）、パッケージからのフルインストール
（`install.sh`）、`kit.py import --kit ~/kit-spark2 --start` を実行します。正しいサイズでノードにすでにあるファイルはコピーされません。
クラスターに戻すには：`install.sh --uninstall`、続いて `install.sh --join 10.10.10.1 --code <コード>`。

<a id="backups"></a>

## バックアップ

コントロールプレーンは毎晩 `data/backups/dgx-backup-<時刻>.tar.gz` を書き出します（14 世代保持）：レジストリ、鍵、クラスター CA、
ゲートウェイの秘密情報とそのデータベース。このファイルを持つ人は鍵を持つことになるので、どこかにコピーする前に暗号化してください：

```bash
cd ~/dgx && export DGX_DATA_DIR=~/dgx/data
.venv/bin/dgx-cp backup-key new      # 秘密鍵を一度だけ表示：パスワードマネージャーに保存してください
.venv/bin/dgx-cp backup-key show     # 暗号化が有効か、どの公開鍵か
```

以後、バックアップは `….tar.gz.age` になり、既存のものもすぐに暗号化されます。秘密鍵はノードに保存されず、それがないとバックアップは
開けません。すでに [age](https://age-encryption.org) の鍵がある場合は `backup-key set age1…` を使います。`backup-key off` は
新しいバックアップの暗号化をオフにします。アップグレード前のコピー（`pre-upgrade-*.sqlite`）は暗号化されずにノードに残ります。
ロールバックに必要だからです。

復元（現在の状態は削除されず、退避されます）：

```bash
cd ~/dgx && export DGX_STAGE_DIR=~/dgx
bash scripts/spark/restore.sh                                                     # 一覧
bash scripts/spark/restore.sh --check --key key.txt data/backups/<ファイル>.age   # 確認のみ
bash scripts/spark/restore.sh --key key.txt data/backups/<ファイル>.age           # --key がなければ鍵を尋ねる
```

## エージェントが許可するもの（`policy.json`）

エージェントはコントロールプレーンのコマンドを自分で確認します。設定がなければ、マウント、ダウンロード、削除はインストールユーザーの
ホームディレクトリ、`/mnt`、`/media`、`/srv`、`/data` の中でのみ行います。マネージャー自身のディレクトリとホームディレクトリの
隠しファイル（`.ssh`、`.config`。`.cache` は許可）は、シンボリックリンク経由でも常にアクセスできません。

重みが別の場所にある場合や、より厳しいルールにしたい場合は、そのノードのエージェント状態ディレクトリに `policy.json` を作成します
（`~/dgx/agent-state/policy.json`）。次のコマンドから有効になり、ダッシュボードからは変更できません：

```json
{
  "roots": ["/home/me/models", "/home/me/.cache", "/opt/models"],
  "images": ["dgx-kit/", "vllm/vllm-openai"],
  "agent_update": false
}
```

- `roots` はデフォルトのフォルダー一覧を置き換えます。
- `images` は実行できるイメージを制限します：`/` で終わるプレフィックス、またはタグなしの完全な名前。空なら何でも可。
- `agent_update: false` はダッシュボードからこのエージェントを更新することを禁止します。
- `relaxed_containers: true` は 0.4.3 より前と同じ方法でエンジンを起動します。デフォルトでは Docker の追加特権なし
  （`--cap-drop ALL`、`no-new-privileges`）で、ホストのものではなく専用の共有メモリで動作します。エンジンイメージがその方法で
  動かない場合にのみ使ってください。

ファイルに誤記があると、エージェントはノードを開放するのではなく、コマンドを拒否してエラーを示します。

## Podman

DGX OS 上で GPU を使う rootless Podman はハードウェアでテストしていません。今後のリリースの候補です。現在は Docker を使います。
