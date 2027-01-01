<!-- translated from public/README.md @ f1cd1c3 -->
> 영어 원문을 번역한 문서입니다. 내용이 다르면 [영어 원문](../../../README.md)이 우선합니다.

# AIPossum Manager for NVIDIA DGX Spark

NVIDIA DGX Spark(GB10) 한 대 또는 두 대에서 LLM과 ComfyUI를 실행하기 위한 셀프 호스팅 컨트롤 플레인입니다. 웹 대시보드, 모델 수명 주기 관리,
컨테이너로 격리된 vLLM 및 llama.cpp 엔진, API 키를 지원하는 OpenAI 호환 LiteLLM 게이트웨이를 제공합니다.
텔레메트리, 알림, 벤치마크 모음도 내장되어 있습니다.

> 독립적인 커뮤니티 프로젝트입니다. NVIDIA와 제휴 관계가 없으며 NVIDIA의 보증이나 지원을 받지 않습니다. "NVIDIA"와 "DGX Spark"는 NVIDIA Corporation의 상표입니다.

**[라이브 데모 체험](https://ruivanov-ordomachinum.github.io/aipossum-manager/)**: 실제 대시보드를 두 대의 Spark에 대한 가상 데이터로 브라우저에서 실행합니다. 설치가 필요 없습니다.

## 기능

- **대시보드(10개 언어, 라이트/다크):** 노드, GPU/CPU/메모리/온도 그래프, 모델별 처리량, 알림.
- **모델:** 로컬 가중치 또는 Hugging Face에서 생성. 시작, 중지, 재시작, 상태 확인, 시작 전 메모리 적합성 검사,
  노드 손실 시 자동 이전, 두 노드에 걸친 복제본, 보호 모델.
- **엔진:** GB10용으로 빌드한 vLLM 및 llama.cpp 컨테이너 이미지(`docker/`), 추측 디코딩(DFlash/DSpark/EAGLE 드래프트 모델) 지원.
  `scripts/spark/vllm-update.py`로 새 vLLM 정식 릴리스나 nightly를 명령 하나로 추가할 수 있습니다.
- **ComfyUI:** LLM과 나란히 이미지와 동영상을 생성합니다. 같은 로그인으로 사용하며 AI 에이전트용 MCP 서버를 제공합니다. [자세한 내용은 아래](#comfyui).
- **가중치 라이브러리:** 노드별로 모델 가중치를 스캔, 다운로드, 삭제. Hugging Face 토큰은 암호화하여 저장.
- **게이트웨이:** `:4000/v1`의 LiteLLM. 전용 Postgres, 가상 키(생성, 교체, 범위 지정), 폴백이 있는 라우트, 요청 로그.
- **채팅과 벤치마크:** 테스트 채팅(엔진 직접 또는 게이트웨이 경유, 자체 SearXNG를 통한 웹 검색은 선택 사항)과
  속도, needle-in-a-haystack, 샌드박스 코드 테스트, GSM8K, MMLU-Pro, IFEval 벤치마크.
- **운영:** 온도 정책, 야간 백업(암호화 선택 가능), 네트워크가 없는 환경에 설치하기 위한 오프라인 키트(`scripts/kit.py`),
  서명된 릴리스에서 매니저와 에이전트 업데이트(대시보드 또는 콘솔에서, 잘못된 릴리스는 자동 롤백),
  노드 네트워크 설정(Wi-Fi/IPv4, 자동 롤백), 이름 제약이 있는 로컬 CA를 사용한 LAN HTTPS.

## ComfyUI

이미지와 동영상 생성도 LLM과 같은 매니저에서 관리합니다.

- **모델처럼 시작하고 중지**하며, 실행할 노드를 선택할 수 있습니다. 예약할 메모리를 지정하면 매니저가 시작할 때마다 LLM과 함께 계산합니다.
- **대시보드에 로그인한 뒤** `https://<노드>:8444/<모델 이름>/`에서 열립니다. 운영자와 관리자가 사용할 수 있습니다.
- **모델 파일**은 Weights 페이지에서 관리합니다. 카테고리별로 표시되며 Hugging Face, Civitai 또는 링크에서 다운로드합니다. 저장된 워크플로에 없는 모델도 보여 줍니다.
- **AI 에이전트**는 내장 MCP 서버 `https://<노드>:8444/mcp`를 통해 저장된 워크플로를 새 프롬프트와 설정으로 실행하고, 여러 작업을 대기열에 넣고, 결과를 받아 옵니다.
  에이전트 키로는 생성만 할 수 있으며 ComfyUI 페이지에는 접근할 수 없습니다.

설정하려면 노드에서 `bash scripts/spark/build-comfyui.sh`를 실행하고(약 10분) Engines 페이지에서 이미지를 추가하세요. 그런 다음 Weights 페이지에서 모델 폴더를 지정하고
`comfyui` 엔진으로 모델을 만드세요. ComfyUI-Manager는 포함되지 않으므로 커스텀 노드에는 직접 만든 이미지가 필요합니다. 자세한 내용: [comfyui.md](comfyui.md).

## 요구 사항

- NVIDIA DGX Spark 또는 DGX OS(Ubuntu 24.04, arm64)와 NVIDIA 드라이버, Docker가 설치된 GB10 시스템. `nvidia-smi`가 작동해야 합니다.
- venv가 포함된 Python ≥ 3.12, systemd 사용자 서비스(`loginctl enable-linger`), 10 GB 이상의 여유 디스크 공간과 모델 및 엔진 이미지용 공간.
- 노드는 최대 두 대. 두 번째 Spark는 직결 QSFP 링크로 참여합니다.

## 빠른 시작

Docker가 있고 인터넷에 연결된 arm64 머신(Spark 자체도 가능)에서:

```bash
bash scripts/release.sh             # dist/dgx-spark-manager-<버전>-<commit>-arm64.tar 생성
tar -xf dist/dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check             # 검사만 하고 아무것도 변경하지 않음
bash install.sh                     # systemd --user 서비스로 ~/dgx에 설치, 로컬 전용
bash install.sh --lan               # 위와 같고 LAN에 공개: 대시보드 :8443, ComfyUI :8444, 게이트웨이 :4000
```

v0.4.0 이후 릴리스에는 인터넷에 연결된 노드를 위해 이미지가 없는 완성 패키지도 Assets에 첨부됩니다.

첫 관리자 비밀번호는 `~/dgx/admin.pw`(0600)에 있습니다. 대시보드는 `https://localhost:8443`, 게이트웨이는 `http://localhost:4000/v1`입니다.
`--lan`을 사용하면 `localhost`를 노드 주소로 바꾸세요. 사용하지 않으면 터널을 통해 접속합니다:
`ssh -L 8443:127.0.0.1:8443 <사용자>@<노드>`. 업그레이드도 같은 스크립트로 하며, 실패하면 롤백됩니다. 사용자 설정은 `~/dgx/cp.local.env`에 둡니다.

엔진 이미지는 공개되지 않습니다. 노드에서 `docker/` 또는 `scripts/spark/`의
`vllm-update.py`, `build-llamacpp.sh`, `build-comfyui.sh`로 빌드한 뒤 Engines 페이지에서 추가하세요.

업그레이드, 두 번째 노드, Windows에서 HTTPS 인증서 신뢰, 네트워크가 없는 환경에 설치하는 방법을 포함한 전체 가이드는
[install.md](install.md)에 있습니다.

내부 이름(`dgx-cp`, `dgx-agent` 서비스, `~/dgx`, `dgx-kit/*` 이미지)은 AIPossum이라는 이름보다 먼저 생겼으며, 기존 설치와의 호환성을 위해 유지합니다.

## 저장소 구조

| 경로 | 내용 |
|---|---|
| `cp/` | 컨트롤 플레인(Python, FastAPI): REST API, 스케줄러, 게이트웨이 관리 |
| `agent/` | 노드 에이전트(Go): 텔레메트리, 컨테이너, 가중치. mTLS gRPC로 컨트롤 플레인에 연결 |
| `ui/` | 대시보드(React + Vite) |
| `db/migrations/` | SQLite 레지스트리 스키마 |
| `docker/` | GB10용 엔진 이미지 |
| `scripts/` | 릴리스, 설치, 오프라인 키트, 노드 스크립트(`scripts/spark/`) |
| `openapi.yaml`, `proto/` | REST 및 gRPC 계약 |

전체 동작 방식: [아키텍처](architecture.md). 페이지 안내: [대시보드 가이드](user-guide.md). 모든 문서: [`docs/`](../../README.md).
최초 설계 문서와 UI 목업은 [`docs/design/`](../../design/)(러시아어)에 보관되어 있습니다.

## 개발

```bash
cd cp && python -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/pytest -q
cd agent && go test ./...
cd ui && npm ci && npm run build
bash scripts/gate0.sh               # 계약 일관성 검사
```

## 보안

직접 관리하지 않는 네트워크에 노드를 노출하기 전에 [SECURITY.md](SECURITY.md)를 읽어 주세요.

## 감사의 말

**[DGX-kit](https://github.com/q-a-z/dgx-kit)** 프로젝트의 작성자 [q-a-z](https://github.com/q-a-z)에게 인사와 존경을 전합니다. 이 프로젝트의 출발점이 된 프로젝트입니다.
저희는 처음에 DGX-kit으로 Spark를 운영했고, 한 대의 머신을 위한 셀프 호스팅 대시보드가 얼마나 좋을 수 있는지 알게 되었습니다.
모든 모델을 하나의 OpenAI 호환 LiteLLM 엔드포인트 뒤에 두는 것, 대시보드에서 바로 모델을 테스트하는 것, 이 두 아이디어가 거기서 왔습니다.
꼭 한번 살펴보세요. 감사합니다!

AIPossum Manager는 독립 프로젝트입니다. 이 프로젝트의 문제는 DGX-kit이 아니라 여기에 보고해 주세요.

## 라이선스

[Apache License 2.0](../../../LICENSE).
