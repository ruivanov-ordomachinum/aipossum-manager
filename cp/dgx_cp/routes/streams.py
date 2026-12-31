"""/stream/* — живые потоки SSE (RT-7, B9): телеметрия узлов и runtime-метрики модели.

Телеметрия идёт из памяти CP (последнее TelemetryEvent каждого агента, gRPC) — без Prometheus; сообщение уходит, когда
агент прислал новое значение, не реже интервала (по умолчанию 2 с, максимум 5 с). Метрики модели — из recording rules
dgx_model_* (Prometheus) раз в interval_s. Сообщения — StreamMessage, по одному на событие `data:`; раз в 15 с —
комментарий keep-alive, чтобы прокси не закрыли соединение. max_messages — для тестов и curl-проверок.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from ..auth import Principal, require
from ..db import now_ms
from ..errors import ApiError
from ..metrics import query_model
from ..models import get_model
from .nodes import telemetry_out

router = APIRouter(prefix="/stream", tags=["streams"])
HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
KEEPALIVE_S = 15


def _sse(msg: dict) -> bytes:
    return f"data: {json.dumps(msg, ensure_ascii=False)}\n\n".encode()


@router.get("/telemetry")
def stream_telemetry(request: Request, interval_s: float = Query(2, ge=0.2, le=5),
                     max_messages: int = Query(0, ge=0), _: Principal = require("viewer")) -> StreamingResponse:
    hub = request.app.state.hub

    async def gen() -> AsyncIterator[bytes]:
        sent, last, quiet = 0, {}, 0.0
        while not await request.is_disconnected():
            for node_id, t in list(hub.telemetry.items()):
                if last.get(node_id) == t.ts_ms and t.ts_ms:
                    continue                      # агент ещё не прислал новое — не повторяем
                last[node_id] = t.ts_ms
                yield _sse({"type": "telemetry", "ts_ms": now_ms(), "node_id": node_id, "payload": telemetry_out(t)})
                sent, quiet = sent + 1, 0.0
                if max_messages and sent >= max_messages:
                    return
            await asyncio.sleep(interval_s)
            quiet += interval_s
            if quiet >= KEEPALIVE_S:
                yield b": keep-alive\n\n"
                quiet = 0.0

    return StreamingResponse(gen(), media_type="text/event-stream", headers=HEADERS)


@router.get("/models/{model_id}/metrics")
def stream_model_metrics(model_id: str, request: Request, interval_s: float = Query(5, ge=1, le=60),
                         max_messages: int = Query(0, ge=0), _: Principal = require("viewer")) -> StreamingResponse:
    con = request.app.state.db
    m = get_model(con, model_id)
    if m["status"] != "serving":
        raise ApiError("conflict", "модель не обслуживает запросы", {"status": m["status"]})
    url = request.app.state.settings.prometheus_url
    if not url:
        raise ApiError("unavailable", "Prometheus не настроен (DGX_PROMETHEUS_URL)")
    mid = m["id"]

    async def gen() -> AsyncIterator[bytes]:
        sent = 0
        while not await request.is_disconnected():
            status = con.execute("SELECT status FROM model WHERE id=?", (mid,)).fetchone()
            if not status or status["status"] != "serving":   # модель остановили — последнее сообщение и конец
                yield _sse({"type": "model_metrics", "ts_ms": now_ms(), "model_id": mid,
                            "payload": {"status": status["status"] if status else "deleted"}})
                return
            try:
                vals = await run_in_threadpool(query_model, url, mid)
                payload = {"status": "serving", **vals}
            except (OSError, ValueError, KeyError) as e:
                payload = {"status": "serving", "error": f"Prometheus: {str(e)[:120]}"}
            yield _sse({"type": "model_metrics", "ts_ms": now_ms(), "model_id": mid, "payload": payload})
            sent += 1
            if max_messages and sent >= max_messages:
                return
            await asyncio.sleep(interval_s)

    return StreamingResponse(gen(), media_type="text/event-stream", headers=HEADERS)
