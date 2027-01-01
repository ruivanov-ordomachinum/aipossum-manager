"""/gateway/v1/* — единый base URL клиентов (RT-27): прозрачный прокси в LiteLLM на localhost.

На стенде без nginx (DGX OS, scripts/install.sh) CP сам отдаёт /gateway/v1 рядом с UI и /api/v1; в compose это
делает nginx (deploy/compose/nginx/dgx.conf). Аутентификация — ключ шлюза клиента (Authorization уходит в LiteLLM
как есть, CP его не проверяет и не логирует; запрос совсем без ключа отклоняется до чтения тела); ответ,
включая SSE-стрим, передаётся по кускам. Путь CP API (/api/v1) и путь
клиентов (/gateway/v1) разделены. trace_id CP уходит в LiteLLM как x-litellm-call-id, если клиент
не прислал свой.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Iterator

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response, StreamingResponse

from .. import logjson
from ..errors import ApiError

router = APIRouter(include_in_schema=False)
FORWARD = ("authorization", "content-type", "accept", "x-litellm-call-id", "openai-organization", "user-agent")
BACK = ("content-type", "x-litellm-call-id", "x-litellm-model-id", "x-litellm-model-name")
MAX_BODY = 64 * 1024 * 1024


async def _body(request: Request) -> bytes:
    """Тело не больше MAX_BODY: лишнее не читаем — порт открыт в сеть, а память у моделей общая с менеджером."""
    too_big = ApiError("bad_request", f"тело запроса больше {MAX_BODY // 2**20} МБ")
    size = request.headers.get("content-length", "")
    if size.isdigit() and int(size) > MAX_BODY:
        raise too_big
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > MAX_BODY:
            raise too_big
    return bytes(buf)


@router.api_route("/gateway/v1/{path:path}", methods=["GET", "POST", "DELETE"])
async def gateway_v1(path: str, request: Request) -> Response:
    gw = request.app.state.gateway
    if gw is None:
        raise ApiError("unavailable", "шлюз не настроен")
    if not request.headers.get("authorization"):
        raise ApiError("unauthorized", "нужен ключ шлюза: Authorization: Bearer sk-…")
    body = await _body(request)
    headers = {k: v for k, v in request.headers.items() if k.lower() in FORWARD}
    if "x-litellm-call-id" not in {k.lower() for k in headers} and (tid := logjson.trace_id.get()):
        headers["x-litellm-call-id"] = tid
    qs = f"?{request.url.query}" if request.url.query else ""
    req = urllib.request.Request(f"http://127.0.0.1:{gw.cfg.port}/v1/{path}{qs}", method=request.method,  # noqa: S310
                                 data=body or None, headers=headers)

    def open_():
        try:
            return urllib.request.urlopen(req, timeout=1800)  # noqa: S310 — localhost
        except urllib.error.HTTPError as e:
            return e                                            # 4xx/5xx LiteLLM — клиенту как есть
        except OSError as e:
            raise ApiError("unavailable", f"шлюз недоступен: {e}") from e

    resp = await run_in_threadpool(open_)
    status = resp.status if hasattr(resp, "status") else resp.code
    out = {k: v for k, v in resp.headers.items() if k.lower() in BACK}

    def chunks() -> Iterator[bytes]:
        with resp:
            while chunk := (resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)):
                yield chunk

    return StreamingResponse(chunks(), status_code=status, headers=out,
                             media_type=resp.headers.get("content-type", "application/json"))
