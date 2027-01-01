<!-- translated from docs/comfyui.md @ 7a7a863 -->
> 영어 원문을 번역한 문서입니다. 내용이 다르면 [영어 원문](../../comfyui.md)이 우선합니다.

# 매니저의 ComfyUI

ComfyUI는 관리형 엔진(`comfyui`)으로 실행됩니다. 선택한 노드에서 메모리를 예약한 컨테이너로 동작하며 Models 페이지에서 시작하고 중지합니다.
ComfyUI 모델 폴더는 Weights 페이지에서 관리합니다.

## 접속

매니저는 ComfyUI를 별도의 HTTPS 포트로 제공합니다(기본값은 대시보드 HTTPS 주소의 `8444`. `cp.local.env`의
`DGX_COMFY_LISTEN=host:port`로 변경하고 `off`로 끕니다). 인증서는 대시보드와 같습니다.

- 브라우저: `https://<호스트>:8444/<모델 이름>/`. 로그인은 대시보드와 같습니다(operator와 admin).
- 에이전트와 스크립트: ComfyUI 모델 카드에서 에이전트 키를 만든 다음 `Authorization: Bearer dgxk_…`를 보냅니다.
  - 이 키는 배치 API에만 접근할 수 있습니다: `https://<호스트>:8444/<모델 이름>/api/…`의 `prompt`, `queue`, `history`, `view`,
    `upload/image`, `object_info`, `interrupt`, `free`, `ws`.
  - 키로는 ComfyUI 페이지, 설정, Manager에 접근할 수 없습니다.

## 에이전트용 MCP 서버

`https://<호스트>:8444/mcp`는 Streamable HTTP(JSON 응답, SSE 없음)로 MCP를 제공하며 같은 에이전트 키를 사용합니다.

```sh
claude mcp add --transport http comfyui https://<호스트>:8444/mcp --header "Authorization: Bearer $COMFY_KEY"
```

Node.js 클라이언트는 대시보드 루트 인증서를 신뢰해야 합니다: `NODE_EXTRA_CA_CERTS=web-ca.pem`.

워크플로는 ComfyUI 자체에서 가져옵니다:

1. ComfyUI UI에서 워크플로를 저장합니다.
2. 같은 워크플로를 UI에서 한 번 실행하고 성공시킵니다.

그 실행의 API 그래프가 템플릿이 됩니다. 템플릿은 `user/<user>/dgx-templates/`에 고정되므로 ComfyUI를 재시작해도 남습니다.
UI에서 더 최근에 성공한 실행이 그것을 대체합니다. `pin_run`으로 고정한 템플릿은 그대로 유지됩니다.

ComfyUI의 기본 제공 템플릿은 같은 워크플로 ID를 공유하는 경우가 많아서, 실행은 그래프 자체로 저장된 워크플로와 매칭됩니다.
템플릿을 실행한 뒤 그대로 저장해도 괜찮습니다. 워크플로를 크게 바꾸고 저장하지 않았다면, 저장한 뒤 다시 실행하거나 `pin_run`을 사용하세요.

comfy.org 유료 API(OpenAI 등)를 호출하는 노드는 브라우저 세션의 comfy.org 로그인을 사용하므로, 에이전트의 실행에서는 작동하지 않습니다.

| 도구 | 기능 |
|---|---|
| `list_workflows` | 저장된 워크플로와 고정된 템플릿을 나열합니다. `runnable`이 false이면 `reason_text`가 이유(`not_run`, `run_failed`)를 알려 줍니다. `unsaved_runs`는 실행되었지만 한 번도 저장되지 않은 그래프를 보여 줍니다. |
| `recent_runs` | UI와 에이전트의 최근 실행을 나열합니다: 상태, 노드 오류, 일치한 워크플로, 출력 파일. |
| `describe_workflow` | 바꿀 수 있는 입력을 `<노드 id>.<입력>` 또는 `<노드 제목>.<입력>` 키로, 현재 값과 함께 나열합니다. |
| `run_workflow` | 실행을 대기열에 넣습니다. `params` 또는 `batch`(params 객체 목록)와 `count`를 받습니다. 여러 실행을 넣을 때는 `randomize_seed`가 false가 아니면 시드를 무작위로 바꿉니다. |
| `get_results` | 각 실행의 상태와 프록시 URL로 된 출력 파일(같은 키로 가져옴)을 반환합니다. `wait_s`는 실행이 끝날 때까지 기다립니다. `inline_images`는 응답에 이미지를 최대 8장 포함합니다. |
| `upload_image` | `LoadImage`용 입력 이미지를 업로드합니다. |
| `queue_status` | 실행 중인 대기열, 대기 중인 대기열, 여유 VRAM을 보여 줍니다. |
| `pin_run` | 성공한 실행을 이름 있는 템플릿으로 고정합니다. 저장되지 않은 워크플로의 실행도 포함합니다. |

모든 도구는 선택적인 `instance`(ComfyUI 모델 이름)를 받습니다. ComfyUI를 여러 개 실행할 때만 필요합니다.
