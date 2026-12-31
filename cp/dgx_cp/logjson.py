"""Структурированные логи CP (NF-8): одна JSON-строка на запись, с trace_id текущего HTTP-запроса.

trace_id берётся из входящего traceparent (W3C) или X-Request-ID, иначе создаётся; возвращается клиенту в
X-Request-ID и уходит в шлюз как x-litellm-call-id (чат через шлюз) — тот же id оказывается в журнале запросов
(model_request.request_id) и в журнале LiteLLM. Формат: DGX_LOG_FORMAT=json (по умолчанию в serve) | text.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import sys
import time
import uuid

trace_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("trace_id", default=None)
_TRACEPARENT = re.compile(r"^[0-9a-f]{2}-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}$")
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


def incoming_trace(headers) -> str:
    tp = (headers.get("traceparent") or "").strip().lower()
    if m := _TRACEPARENT.match(tp):
        return m.group(1)
    rid = (headers.get("x-request-id") or "").strip()
    return rid if _SAFE_ID.match(rid) else uuid.uuid4().hex


class JsonFormatter(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        out = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(r.created)) + f".{int(r.msecs):03d}Z",
               "level": r.levelname.lower(), "logger": r.name, "msg": r.getMessage()}
        if tid := trace_id.get():
            out["trace_id"] = tid
        for k in ("method", "path", "status", "duration_ms", "client"):
            if hasattr(r, k):
                out[k] = getattr(r, k)
        if r.exc_info:
            out["exc"] = self.formatException(r.exc_info)
        return json.dumps(out, ensure_ascii=False)


def setup(fmt: str = "json", level: int = logging.INFO) -> None:
    h = logging.StreamHandler(sys.stderr)
    h.setFormatter(JsonFormatter() if fmt == "json" else
                   logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [h]
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers[:] = []
        lg.propagate = True


_access = logging.getLogger("dgx_cp.access")


class TraceMiddleware:
    """ASGI: trace_id на время запроса, X-Request-ID в ответе, строка access-лога (путь без query, тело не пишется):
    info — изменения, ошибки и медленные запросы, debug — быстрые успешные GET; /healthz, /metrics — никогда."""

    QUIET = ("/healthz", "/readyz", "/metrics")

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        tid = incoming_trace(headers)
        token = trace_id.set(tid)
        t0, status = time.monotonic(), 500

        async def send_wrapped(msg):
            nonlocal status
            if msg["type"] == "http.response.start":
                status = msg["status"]
                msg.setdefault("headers", [])
                msg["headers"] = [*msg["headers"], (b"x-request-id", tid.encode())]
            await send(msg)

        try:
            await self.app(scope, receive, send_wrapped)
        finally:
            path = scope.get("path", "")
            ms = (time.monotonic() - t0) * 1000
            if not path.startswith(self.QUIET):
                # опросы UI (GET 2xx/3xx, быстрые) — debug, иначе журнал растёт на строки в секунду
                quiet = scope.get("method") == "GET" and status < 400 and ms < 2000
                client = (scope.get("client") or ("", 0))[0]
                _access.log(logging.DEBUG if quiet else logging.INFO, "%s %s %d", scope.get("method"), path, status,
                             extra={"method": scope.get("method"), "path": path, "status": status,
                                    "duration_ms": round(ms, 1), "client": client})
            trace_id.reset(token)
