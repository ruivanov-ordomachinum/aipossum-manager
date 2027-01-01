<!-- translated from docs/install.md @ f3ef48f -->
> 영어 원문을 번역한 문서입니다. 내용이 다르면 [영어 원문](../../install.md)이 우선합니다.

# DGX OS에 AIPossum Manager 설치하기

인터넷이 있든 없든 명령 하나로 됩니다. 두 단계입니다: 인터넷이 되는 곳에서 패키지를 만들고, 그것을 노드에 설치합니다.

## 1. 패키지(`scripts/release.sh`)

Docker가 있고 인터넷에 연결된 arm64 머신에서(Spark 자체도 가능, 소스 디렉터리에서):

```bash
bash scripts/release.sh                                   # 코드, 에이전트, UI, Python wheel, 서비스 이미지
bash scripts/release.sh --engine vllm/vllm-openai:v0.30.0 # 엔진 이미지까지 포함, 네트워크가 전혀 없는 노드용(수십 GB)
bash scripts/release.sh --no-images                       # 이미지 없음: install.sh가 같은 버전을 직접 받음
```

v0.4.0 이후의 모든 릴리스에 대해 GitHub는 이미지 없는 패키지도 만듭니다: Releases → Assets. 옆에 체크섬(`.sha256`)과 소유자의
서명(`.sha256.sig`)이 있습니다. 매니저가 이미 실행 중인 노드에서는 내려받은 패키지를
`~/dgx/.venv/bin/dgx-cp verify-package <패키지>.tar`로 검증합니다. 첫 설치 전에는 OpenSSH를 사용합니다:

```bash
P=dgx-spark-manager-<version>-<commit>-arm64.tar
echo 'aipossum-release ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINvpRNirDlhEJiYFVUrCFUdNaIABqjU3f0VY/QCfTr3E' > signers
ssh-keygen -Y verify -f signers -I aipossum-release -n aipossum-release -s $P.sha256.sig < $P.sha256 && sha256sum -c $P.sha256
```

결과는 `dist/dgx-spark-manager-<version>-<commit>-arm64.tar`입니다. 내용:

| | |
|---|---|
| `agent/dgx-agent` | 정적 에이전트 바이너리 |
| `ui/dist` | 빌드된 대시보드 |
| `wheels/` | 컨트롤 플레인과 모든 의존성(cp312, aarch64), `pip install --no-index`용 |
| `cp/`, `db/`, `scripts/`, `openapi.yaml` | 컨트롤 플레인 소스, 마이그레이션, 보조 스크립트 |
| `images/` + `manifest` | 서비스 이미지의 `docker save`: 게이트웨이(LiteLLM), Postgres 16, Prometheus, 벤치마크 샌드박스 python:3.12-slim, SearXNG. `--engine` 사용 시 엔진도 포함 |
| `install.sh`, `SHA256SUMS`, `VERSION` | 설치 프로그램, 체크섬, 버전 |

## 2. 설치(`install.sh`)

`docker` 그룹의 일반 사용자로(root가 아니라):

```bash
tar -xf dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check     # 검사만 하고 아무것도 변경하지 않음
bash install.sh             # ~/dgx에 설치. 같거나 더 새 패키지로 다시 실행하면 업그레이드
```

**새 버전.** 매니저는 하루에 한 번 GitHub에 최신 릴리스 번호를 묻고, 관리자에게 "Version … is available" 바를 보여 줍니다.
GitHub는 요청 주소만 볼 수 있으며, 아무것도 저절로 다운로드되거나 설치되지 않습니다. 끄려면: Nodes → "Manager version", 또는
`cp.local.env`에 `DGX_UPDATE_CHECK=0`.

**원클릭 업데이트**(관리자): Nodes → "Manager version" → "Update to …". 매니저가 릴리스 패키지를 내려받고, 소유자의 서명을
검증한 뒤, 같은 `install.sh`로 설치합니다. 대시보드는 1~2분 동안 사용할 수 없지만 모델과 게이트웨이는 계속 동작합니다. 새 버전이
게이트웨이를 재시작해야 하면 먼저 묻습니다. 새 버전이 시작되지 않거나, 준비되지 않거나, 노드의 에이전트가 3분 안에 다시 연결되지
않으면 이전 프로그램, 설정, 레지스트리가 돌아옵니다. 설치 도중 정전이 된 뒤에도 마찬가지입니다. 인터넷이 없는 노드에서는 릴리스
페이지의 파일 세 개(`.tar`, `.sha256`, `.sha256.sig`)로 "Update from a file…"를 사용합니다. 릴리스가 Prometheus 버전을 바꾸면
그 이미지를 미리 불러 두세요. 설치 로그는 `data/updates/install.log`입니다. 이 버튼은 패키지(`install.sh`)로 설치한 경우에만
있습니다. 다른 노드의 에이전트는 그다음 같은 Nodes 표에서 업데이트합니다.

내려받은 패키지는 서명으로 검증하세요(1절). 압축 파일 안의 `SHA256SUMS`는 손상은 막지만 바꿔치기는 막지 못합니다.

검사 항목: arm64, sudo 없는 Docker, nvidia 런타임, venv가 있는 python3 ≥ 3.12, 10 GB 이상의 디스크, 빈 포트(컨트롤 플레인
8080, HTTPS 8443, ComfyUI/MCP 8444, gRPC 18443, 게이트웨이 4000과 그 데이터베이스 15432, Prometheus 9090/9091), systemd
`--user`, linger, 패키지 체크섬. `--dir` 디렉터리는 새것이거나, 비어 있거나, 이전 설치여야 합니다. 다른 것에 속한 디렉터리에서는
설치 프로그램이 아무것도 바꾸지 않습니다.

그다음: 이미지 `docker load` → 코드를 `~/dgx`로 → 패키지의 wheel로 venv → `cp.env` → 게이트웨이 전용 Postgres
(`dgx-gateway-db`, 127.0.0.1:15432)와 마스터 키(노드에서 생성, `data/gateway/*.env`, 0600) → 첫 관리자(비밀번호는
`~/dgx/admin.pw`, 0600) → `dgx-cp`와 `dgx-agent` 유닛(systemd `--user`) → 에이전트 페어링 → `/readyz`와 노드 온라인.
비밀 정보는 절대 출력되지 않습니다. 설치가 중단되면 같은 명령을 다시 실행하세요. 각 단계가 자신의 결과를 확인하고 실패한 곳에서
이어 갑니다.

**업그레이드**: 새 패키지의 같은 `install.sh`. 서비스가 멈추고, 레지스트리가 `data/backups/pre-upgrade-*.sqlite`로 복사되며(옆에
이전 `cp.env`), 코드가 교체됩니다. `data/`, 키, 에이전트 상태, 사용자, 모든 주소와 포트, 게이트웨이 이미지는 유지되므로
게이트웨이 클라이언트는 아무것도 알아채지 못합니다. 모델과 게이트웨이는 컨테이너이므로 업그레이드로 재시작되지 않습니다. 관리자
비밀번호는 필요 없습니다.

0.4.3부터 콘솔에서의 업그레이드도 버튼만큼 안전합니다. 이전 버전을 먼저 따로 보관하고, 새 버전이 시작되지 않거나, 준비되지
않거나, 그 에이전트가 다시 연결되지 않으면 이전 프로그램, 설정, 레지스트리가 돌아옵니다. Ctrl+C로도 되돌아가며, SSH 세션이
끊겨도 업그레이드는 중단되지 않습니다.

**설치 후 수신하는 것**(설치 프로그램도 같은 목록을 출력합니다):

| 주소 | 내용 | `--lan` 사용 시 |
|---|---|---|
| `127.0.0.1:8080` | HTTP 대시보드와 API, 컨트롤 플레인을 통한 게이트웨이 `/gateway/v1` | 변경 없음 |
| `127.0.0.1:8443` | HTTPS 대시보드, `/gateway/v1`도 | `0.0.0.0` |
| `127.0.0.1:8444` | HTTPS ComfyUI와 MCP | `0.0.0.0` |
| `127.0.0.1:4000` | 모델 게이트웨이(LiteLLM), HTTP | `0.0.0.0` |
| `127.0.0.1:18443` | 에이전트 채널, mTLS | 변경 없음 |
| `127.0.0.1:15432`, `9090`, `9091`, `18000…` | 게이트웨이 데이터베이스, Prometheus, 컨트롤 플레인 메트릭, 모델 엔진 | 변경 없음 |

기본적으로 네트워크에서는 아무것도 접근할 수 없습니다. PC에서는 터널을 사용합니다: `ssh -L 8443:127.0.0.1:8443 <사용자>@<노드>`
후 `https://localhost:8443`을 엽니다. 노드를 LAN에 열려면: `bash install.sh --lan`(`--no-lan`으로 다시 닫음). 하나씩:
`--https ADDR:PORT|off`, `--comfy ADDR:PORT|off`, `--gateway-host ADDR`. `:4000`에서는 클라이언트 키가 평문으로 전송되므로,
네트워크를 넘어서는 `https://<노드>:8443/gateway/v1`이 더 안전합니다. `--link-addr`는 직결 링크 주소에서 8080과 18443도 엽니다.

**컨트롤 플레인 사용자 설정**은 `~/dgx/cp.local.env`에 둡니다(`KEY=value` 줄, 그다음 `systemctl --user restart dgx-cp`).
이 설정은 `cp.env`보다 우선하며, 업그레이드는 이 파일을 절대 바꾸지 않습니다. 예전에 `cp.env`에 추가한 줄은 자동으로 이리로
옮겨집니다. 예: `DGX_LOG_FORMAT=text`로 JSON 대신 텍스트 로그(`journalctl --user -u dgx-cp`). `DGX_TRUSTED_PROXIES=10.0.0.5`로
직접 운영하는 리버스 프록시 주소를 지정합니다. 컨트롤 플레인이 `X-Forwarded-For`와 `X-Forwarded-Proto`를 받아들이는 유일한
출처입니다. `Origin`을 이것과 대조하므로 프록시는 원래 `Host`를 전달해야 합니다.

**한 번, sudo로:** `sudo loginctl enable-linger $USER`(로그인 없이 부팅 시 서비스 시작). venv가 없으면
`sudo apt install python3-venv`. Docker에 sudo가 필요하면 `sudo usermod -aG docker $USER`. 사용자는 `user@UID`(systemd
`--user` 관리자)가 시작되기 **전에** docker 그룹에 있어야 합니다. 그렇지 않으면 셸은 Docker를 쓸 수 있어도 에이전트는 못 씁니다
(환경 설치 시 "permission denied … docker.sock"). install.sh가 이를 확인하고 `sudo reboot`(또는
`sudo systemctl restart user@$(id -u)`)를 요청합니다. 네트워크가 없는 노드에서는 소스가 pull인 환경(예: ghcr.io의
`llama.cpp:cuda13`)을 설치할 수 없습니다. 패키지나 키트의 이미지를 사용하세요(`docker images | grep dgx-kit`, 소스 build).

**옵션:** `--dir`, `--cp-port`, `--grpc-port`, `--gateway-port 0`(게이트웨이 없음), `--no-prometheus`, `--node-name`,
`--suffix`(첫 번째 설치 옆에 두 번째를 설치하기 위한 고유한 유닛 이름과 에이전트 컨테이너 레이블), 위의 주소 옵션.

**제거:** `bash install.sh --uninstall`은 이 설치에 속한 모든 것을 멈추고 제거합니다: 유닛, 게이트웨이, 그 데이터베이스,
Prometheus, 채팅 검색 서비스, 모델 컨테이너(`--keep-models`로 유지 가능). 데이터 디렉터리와 Docker 볼륨은 남으며 마지막에 그
목록이 출력됩니다. `install.sh`를 다시 실행하면 그것들로 이어 갑니다. `--uninstall --purge`는 확인 후 데이터(레지스트리, 키, 백업,
볼륨)도 삭제합니다(터미널이 없으면 `--yes`). 모델 가중치와 Docker 이미지는 절대 삭제되지 않습니다.

### 실행 중인 시스템 옆에 테스트 설치

같은 Spark에 두 번째로 설치해도 실행 중인 설치를 방해하지 않습니다. 자체 디렉터리, 포트, 유닛, 에이전트 컨테이너
레이블(`DGX_AGENT_SCOPE`)을 가집니다. 게이트웨이와 Prometheus는 노드당 하나이므로 끕니다:

```bash
bash install.sh --dir ~/dgx-test --cp-port 8180 --grpc-port 18543 --https off --gateway-port 0 --no-prometheus \
  --suffix -test --node-name spark-test
bash install.sh --uninstall --purge --dir ~/dgx-test --suffix -test
```

<a id="a-second-node-two-sparks-direct-qsfp-link"></a>

## 두 번째 노드(Spark 두 대, QSFP 직결)

QSFP 케이블로 연결한 최대 두 대의 Spark. 컨트롤 플레인, 게이트웨이, Prometheus는 첫 번째 노드에서만 실행되고, 두 번째 노드는
에이전트만 실행합니다. 두 번째 노드의 에이전트와 모델 엔진은 직결 링크로 동작합니다. 에이전트의 gRPC(mTLS)와 페어링은 첫 번째
노드의 링크 주소로 가고, 엔진은 두 번째 노드의 링크 주소(`DGX_AGENT_BIND`)에서 수신하며, 게이트웨이, Prometheus, 채팅,
벤치마크가 거기로 접근합니다. LAN에는 새로 열리는 것이 없습니다.

1. **링크 주소**(sudo, 한 번. 재부팅 후에도 유지). 인터페이스는 케이블을 꽂은 ConnectX 포트입니다(`ip -br link`, 예:
   `enp1s0f0np0`):

   ```
   # 첫 번째 노드
   sudo nmcli con add type ethernet ifname enp1s0f0np0 con-name dgx-link ipv4.method manual \
     ipv4.addresses 10.10.10.1/30 ipv6.method link-local 802-3-ethernet.mtu 9000
   sudo nmcli con up dgx-link
   # 두 번째 노드: 같은 작업을 10.10.10.2/30으로
   ```
   첫 번째 노드에서 `ping -c 3 10.10.10.2`로 확인합니다.

2. **첫 번째 노드가 두 번째를 받아들임:** `bash install.sh --link-addr 10.10.10.1`(업그레이드는 데이터를 유지합니다). 컨트롤
   플레인이 `10.10.10.1:18443`(gRPC)과 `10.10.10.1:8080`(페어링용 API)에서 수신을 시작합니다. 게이트웨이와 모델은 재시작되지
   않습니다.

3. **페어링 코드:** 첫 번째 노드의 대시보드 → Nodes → "Add node", 이름 `spark-2`. 코드는 한 번만 쓸 수 있고 15분 동안 유효합니다.
   코드 자체는 네트워크로 전송되지 않습니다. 두 노드가 코드로 서로의 신원을 증명하므로, 링크에 있는 누구도 자기 키나 인증서를
   끼워 넣을 수 없습니다. 이를 위해 양쪽 모두 0.4.3 이상이어야 합니다.

4. **두 번째 노드:** 패키지로(또는 첫 번째 노드의 에이전트 바이너리로, `--agent-bin`):
   `bash install.sh --join 10.10.10.1 --code <코드>`. 엔진용 주소는 자동으로 감지됩니다(`ip route get`). 안 되면
   `--bind 10.10.10.2`. 두 번째 노드에서 이미 독립 시스템이 실행 중이라면 먼저 거기서 `bash install.sh --uninstall`을 실행하세요.

   그 후 에이전트는 콘솔 없이 업데이트됩니다. 첫 번째 노드가 업데이트되면 Nodes 페이지에 두 번째 노드의 "Update to …"가
   나타납니다. 모델은 계속 동작하며, 새 버전이 1분 안에 다시 연결되지 않으면 에이전트가 스스로 이전 버전으로 돌아갑니다.

5. **이미지와 가중치:** 두 번째 노드에는 자체 사본이 필요합니다. 엔진 이미지는 평소처럼 설치합니다(Engines → 노드에 설치).
   로컬에서 빌드한 이미지는 첫 번째 노드에서 자동으로 복사됩니다. 로컬 모델의 가중치: 같은 경로로 `rsync`. Hugging Face 가중치는
   에이전트가 내려받습니다.

## LAN의 대시보드(HTTPS)

새 설치는 HTTPS를 `127.0.0.1:8443`에서만 제공합니다. LAN에는 `bash install.sh --lan` 또는 `--https 0.0.0.0:8443`을 사용하세요.
업그레이드는 주소를 바꾸지 않고 HTTPS를 저절로 켜지도 않습니다.

- `127.0.0.1:8080`의 HTTP는 남습니다(터널, 스크립트, 컨트롤 노드의 에이전트). HTTPS는 같은 프로세스 안의 같은 컨트롤
  플레인입니다.
- 노드 인증서 `data/pki/web.pem`(리프 + 루트, 공개)과 키 `data/pki/web.key`(0600)는 대시보드의 로컬 루트
  `data/pki/web-ca.pem`(키 `web-ca.key`, 0600, 절대 복사하지 마세요)이 서명합니다. 클러스터 CA가 아닙니다. 루트는
  NameConstraints로 이 노드의 이름, localhost, 노드가 속한 네트워크로 제한되므로, 그 키로도 다른 사람의 사이트를 위조할 수
  없습니다. 0.4.3 이전에 만든 루트는 모든 사설 주소와 `.local`도 포함하며, 그대로 유지됩니다. 리프의 SAN에는 호스트 이름,
  호스트이름.local, localhost, 물리 인터페이스의 IPv4 주소가 들어갑니다. 이름을 추가하려면 `cp.local.env`에
  `DGX_CP_TLS_NAMES=a,b`. 컨트롤 플레인이 만료 30일 이내에 시작하거나 새 주소(Wi-Fi DHCP, QSFP 링크)를 발견하면 리프가
  재발급됩니다. 노드가 같은 네트워크에 있는 한 PC에서는 할 일이 없습니다. 루트(10년)에 대한 신뢰는 유지됩니다.
- 다른 네트워크로 옮겼거나 예전 루트를 좁히고 싶다면: `data/pki/web-ca.key`와 `data/pki/web-ca.pem`을 삭제하고
  `systemctl --user restart dgx-cp`를 실행한 뒤 PC에 새 `web-ca.pem`을 가져옵니다. 현재 루트가 포함하지 않는 주소는 로그에
  표시됩니다.
- **직접 준비한 인증서.** `cp.local.env`에 `DGX_CP_TLS_CERT=/path/fullchain.pem`과 `DGX_CP_TLS_KEY=/path/key.pem`(암호 없음,
  설치 사용자가 읽을 수 있어야 함)을 설정한 뒤 `systemctl --user restart dgx-cp`. 대시보드와 ComfyUI가 이것을 사용하며 로컬
  루트는 만들어지지 않습니다. 갱신할 때마다 다시 재시작하세요. 파일을 읽을 수 없으면 HTTPS는 꺼진 채로 있고 로그에 이유가
  나옵니다. `http://127.0.0.1:8080`은 터널을 통해 계속 동작합니다.
- Windows PC에서 루트 신뢰, 한 번(관리자 권한 불필요. Chrome과 Edge가 이것을 사용하고, Firefox는 자체 목록이 있습니다):
  ```powershell
  scp <user>@<node>:dgx/data/pki/web-ca.pem spark-web-ca.pem
  Import-Certificate -FilePath spark-web-ca.pem -CertStoreLocation Cert:\CurrentUser\Root
  ```
  가져올 때의 지문을 노드에서 실행한 `openssl x509 -noout -fingerprint -sha256 -in ~/dgx/data/pki/web-ca.pem`의 결과와
  비교하세요.
- HTTPS에서는 세션 쿠키가 항상 `Secure`입니다. 사용할 수 없는 추가 주소(링크 케이블, DHCP 변경)가 있어도 컨트롤 플레인은
  시작되며, 그 주소는 로그 경고와 함께 건너뜁니다.

<a id="node-network-from-the-dashboard-wi-fi-ipv4"></a>

## 대시보드에서 노드 네트워크 설정(Wi-Fi, IPv4)

Nodes → "Network"(관리자만, 노드 온라인): 이더넷과 Wi-Fi 인터페이스, Wi-Fi 연결(네트워크 검색, SSID, 비밀번호), DHCP 또는 고정
주소의 IPv4, 게이트웨이와 DNS. 노드의 NetworkManager를 통해 동작합니다.

- 선택 사항. polkit 규칙이 에이전트에 네트워크 변경 권한을 줍니다. 노드마다 한 번(sudo 필요):
  `bash ~/dgx/scripts/network-admin.sh on`(설치 디렉터리를 사용하세요. 예: `~/dgx`)(`off`로 제거, `status`로 확인). 규칙이
  없으면 페이지는 읽기 전용입니다. 허용되는 NetworkManager 작업은 네 가지입니다(`network-admin.sh rule`이 규칙을 보여 줍니다).
  0.4.2 이전에는 모든 작업이 허용되었습니다. 예전 규칙을 좁히려면 `on`을 다시 실행하세요.
- 모든 변경은 NetworkManager 체크포인트 아래에서 실행됩니다. 90초 안에 "Keep"을 누르지 않으면 노드가 스스로 이전 설정을
  복원합니다. 잘못된 주소나 비밀번호로 노드가 영영 끊기지 않습니다.
- 직결 QSFP 링크(`dgx-link`)는 절대 변경되지 않습니다. 에이전트가 컨트롤 플레인에 닿는 인터페이스나 브라우저가 연결된
  인터페이스는 명시적인 체크박스가 있을 때만 변경됩니다.
- Wi-Fi 비밀번호는 컨트롤 플레인의 메모리를 거쳐 노드로 가며, 레지스트리, 로그, 프로세스 인수에는 절대 기록되지 않습니다.
  노드에서는 NetworkManager 프로필(0600)에만 보관됩니다.
- 행사장에서: "Network" → "Wi-Fi network…" → 네트워크 선택 → 비밀번호 → "Connect"로 Spark를 행사장 Wi-Fi에 연결하고,
  대시보드가 새 주소에서 열리면 "Keep"을 누릅니다. 노드가 전에 연결했던 네트워크(NetworkManager 프로필이 있음)는 비밀번호가
  필요 없으며 저장된 것을 사용합니다. 새 비밀번호는 같은 프로필 안에서 교체되며 중복은 생기지 않습니다.

## 오프라인(에어갭)

`--engine …`으로 만든 패키지에는 모든 것이 들어 있습니다: Python wheel, 에이전트 바이너리, UI, 서비스와 엔진 이미지. 모델
가중치는 `source_kind=local`(노드의 폴더)이거나 Weights 페이지에서 미리 내려받은 것입니다. 품질 벤치마크 데이터셋은 인터넷이 되는
노드에서 처음 실행할 때 `data/bench/datasets`에 캐시됩니다. 그 폴더를 패키지와 함께 오프라인 노드로 가져갈 수 있습니다.

### 행사용 키트: 패키지 + 바로 쓸 수 있는 모델(`scripts/kit.py`)

집에서, 모델이 동작하는 노드에서(약 150 GB의 외장 디스크):

```bash
python3 scripts/kit.py export --out /media/$USER/SSD/dgx-kit --models model-a,model-b
```

키트에는 `manifest.json`(드래프트와 추측 디코딩 설정을 포함한 모델 정의, 엔진 환경, 게이트웨이 이름), `files/`(가중치, 모든 GGUF
샤드, 드래프트, 마운트, 예열된 vLLM JIT 캐시. 이것이 없으면 첫 시작에서 약 20분간 컴파일합니다), 모델의 엔진 이미지가 든
`release.sh` 패키지, `kit.py`가 들어갑니다. Hugging Face와 URL 가중치는 로컬이 되므로 오프라인에서 아무것도 내려받지 않습니다.
다시 내보내면 바뀐 것만 복사합니다.

인터넷이 없는 깨끗한 노드에서:

```bash
tar -xf /media/$USER/SSD/dgx-kit/dgx-spark-manager-*.tar && bash dgx-spark-manager-*/install.sh --lan
python3 /media/$USER/SSD/dgx-kit/kit.py import --start --client-key client
```

import는 크기를 확인하고(`kit.py verify`) 모델 폴더(`mount_allowed_roots`)와 JIT 캐시에만 씁니다. 매니페스트에 그 밖의 경로가
있으면 첫 파일 전에 가져오기를 멈춥니다. 파일은 같은 경로로 갑니다(다른 사용자라면 경로와 설정의 홈 디렉터리가 그 사용자의 것으로
바뀝니다). 가져오기는 불러온 이미지로 환경을 등록하고(pull 없음), 모델을 만들고(vLLM은 `HF_HUB_OFFLINE=1`), 예전 이름으로
게이트웨이에 게시하고, 하나씩 시작한 뒤, 클라이언트 앱용 게이트웨이 키를 `~/dgx/client.key`(0600)에 만듭니다. 게이트웨이 주소는
행사장 네트워크에서의 노드 IP, 포트 4000입니다(`--lan`으로 설치하세요. 없으면 게이트웨이는 127.0.0.1에서만 수신합니다).

**클러스터 노드를 독립 노드로(대시보드에 모드가 생길 때까지는 수동).** 가중치는 이미 노드에 있으므로 복사할 것이 없습니다. 첫 번째
노드에서 `kit.py export --out ~/kit-spark2 --models <그 노드의 모델> --manifest-only`를 실행하고, 폴더를 노드로 복사한 뒤
(`scp -r`), 거기서 `bash install.sh --uninstall`(클러스터 에이전트), 패키지로 전체 설치(`install.sh`),
`kit.py import --kit ~/kit-spark2 --start`를 실행합니다. 올바른 크기로 이미 노드에 있는 파일은 복사하지 않습니다. 클러스터로
돌아가려면: `install.sh --uninstall`, 그다음 `install.sh --join 10.10.10.1 --code <코드>`.

<a id="backups"></a>

## 백업

컨트롤 플레인은 매일 밤 `data/backups/dgx-backup-<시각>.tar.gz`를 씁니다(14개 보관): 레지스트리, 키, 클러스터 CA, 게이트웨이의
비밀 정보와 데이터베이스. 이런 파일을 가진 사람은 키를 가진 셈이므로, 어디로든 복사하기 전에 백업을 암호화하세요:

```bash
cd ~/dgx && export DGX_DATA_DIR=~/dgx/data
.venv/bin/dgx-cp backup-key new      # 비밀 키를 한 번만 출력: 비밀번호 관리자에 보관하세요
.venv/bin/dgx-cp backup-key show     # 암호화가 켜져 있는지, 어떤 공개 키인지
```

그때부터 백업은 `….tar.gz.age`가 되고, 이미 만든 백업도 바로 암호화됩니다. 비밀 키는 노드에 저장되지 않으며, 그것 없이는 백업을
열 수 없습니다. 이미 [age](https://age-encryption.org) 키가 있다면 `backup-key set age1…`를 사용하세요. `backup-key off`는 새
백업의 암호화를 끕니다. 업그레이드 전에 만든 사본(`pre-upgrade-*.sqlite`)은 암호화되지 않은 채 노드에 남습니다. 롤백에 필요하기
때문입니다.

복원(현재 상태는 삭제되지 않고 따로 보관됩니다):

```bash
cd ~/dgx && export DGX_STAGE_DIR=~/dgx
bash scripts/spark/restore.sh                                                     # 목록
bash scripts/spark/restore.sh --check --key key.txt data/backups/<파일>.age       # 확인만
bash scripts/spark/restore.sh --key key.txt data/backups/<파일>.age               # --key가 없으면 키를 물어봄
```

## 에이전트가 허용하는 것(`policy.json`)

에이전트는 컨트롤 플레인의 명령을 스스로 확인합니다. 설정이 없으면 설치 사용자의 홈 디렉터리, `/mnt`, `/media`, `/srv`,
`/data` 안에서만 마운트, 다운로드, 삭제를 합니다. 매니저 자체의 디렉터리와 홈 디렉터리의 숨김 파일(`.ssh`, `.config`. `.cache`는
허용)은 심볼릭 링크를 통해서도 항상 접근할 수 없습니다.

가중치가 다른 곳에 있거나 더 엄격한 규칙을 원하면, 그 노드의 에이전트 상태 디렉터리에 `policy.json`을 만드세요
(`~/dgx/agent-state/policy.json`). 다음 명령부터 적용되며, 대시보드에서는 바꿀 수 없습니다:

```json
{
  "roots": ["/home/me/models", "/home/me/.cache", "/opt/models"],
  "images": ["dgx-kit/", "vllm/vllm-openai"],
  "agent_update": false
}
```

- `roots`는 기본 폴더 목록을 대체합니다.
- `images`는 실행할 수 있는 이미지를 제한합니다: `/`로 끝나는 접두사, 또는 태그 없는 전체 이름. 비어 있으면 무엇이든 허용합니다.
- `agent_update: false`는 대시보드에서 이 에이전트를 업데이트하는 것을 금지합니다.
- `relaxed_containers: true`는 0.4.3 이전처럼 엔진을 시작합니다. 기본적으로 엔진은 Docker의 추가 권한 없이(`--cap-drop ALL`,
  `no-new-privileges`), 호스트 대신 자체 공유 메모리로 실행됩니다. 엔진 이미지가 그렇게 동작하지 않을 때만 사용하세요.

파일에 오타가 있으면 에이전트는 노드를 여는 대신 명령을 거부하고 오류를 알려 줍니다.

## Podman

DGX OS에서 GPU를 쓰는 rootless Podman은 하드웨어에서 테스트하지 않았으며, 이후 릴리스의 후보입니다. 지금은 Docker를 사용합니다.
