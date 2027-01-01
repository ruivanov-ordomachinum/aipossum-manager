"""ComfyUI за входом менеджера: свой HTTPS-порт (DGX_COMFY_LISTEN; по умолчанию — порт 8444 на адресе HTTPS дашборда).

Свой порт — свой origin: страницы ComfyUI (и JS его узлов) не читают ответы API менеджера. Путь /<имя модели>/… уходит
в движок comfyui этой модели (адрес её узла и порт), WebSocket /<имя>/ws — тоже. Фронтенд ComfyUI берёт базу API из
location.pathname, поэтому работает под префиксом /<имя>/ без настроек.

Доступ:
- браузер — cookie dgx_session после входа в дашборд (cookie не привязан к порту), роль не ниже operator; запрос с
  cookie и чужим Origin отклоняется (CSRF с других страниц того же хоста, например UI LiteLLM на :4000);
- агенты и скрипты — `Authorization: Bearer dgxk_…` (ключ «comfyui», создаётся в дашборде), и только API ComfyUI для
  пакетной работы (KEY_ALLOW): очередь, история, результаты, загрузка картинок, описание узлов, ws.
/mcp — MCP-сервер для агентов (comfy_mcp), только по ключу.
Cookie, Authorization, Origin и Host в ComfyUI не передаются: ComfyUI сверяет Origin с Host сам и отверг бы прокси.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import sqlite3
import urllib.error
import urllib.request
from collections.abc import Iterator

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection, Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket

from . import comfy_mcp, comfy_texts
from .auth import COOKIE, ROLES
from .nodeaddr import engine_base
from .routes import access_keys
from .webguard import trust_proxies

log = logging.getLogger("dgx_cp.comfy")
DEFAULT_PORT = 8444
MAX_BODY = 512 * 1024 * 1024
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding",
       "upgrade", "host", "cookie", "authorization", "origin", "referer", "content-length", "x-forwarded-for",
       "x-forwarded-host", "x-forwarded-proto", "forwarded"}
BACK_DROP = {"connection", "keep-alive", "transfer-encoding", "set-cookie", "server"}
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
# ключ агента: только API пакетной работы (путь после /<имя>/, без префикса api/)
KEY_ALLOW = {
    "GET": re.compile(r"(prompt|queue|history(/[\w-]+)?|view|view_metadata/[^/]+|object_info(/[^/]+)?|system_stats"
                      r"|models(/[^/]+)?|embeddings|features|userdata|userdata/[^/]+|ws)"),
    "POST": re.compile(r"(prompt|queue|history|interrupt|free|upload/(image|mask))"),
}


def comfy_listen() -> str | None:
    """Адрес прокси: DGX_COMFY_LISTEN (off — выключен), иначе хост HTTPS дашборда (DGX_CP_TLS_LISTEN) и порт 8444."""
    v = os.environ.get("DGX_COMFY_LISTEN", "").strip()
    if v.lower() in ("off", "0", "no"):
        return None
    if v:
        return v
    tls = os.environ.get("DGX_CP_TLS_LISTEN", "").strip()
    return f"{tls.rsplit(':', 1)[0]}:{DEFAULT_PORT}" if tls else None


def comfy_port() -> int | None:
    v = comfy_listen()
    return int(v.rsplit(":", 1)[1]) if v else None


class Denied(Exception):
    """Отказ прокси: код ответа + ключ текста из comfy_texts (язык выбирается при ответе)."""

    def __init__(self, status: int, key: str, /, **values: object):
        super().__init__(comfy_texts.text(key, "en", **values))
        self.status, self.key, self.values = status, key, values


def _lang(conn: HTTPConnection) -> str:
    """Язык ответа: настройка вошедшего пользователя → браузер; агентам с ключом — английский."""
    if conn.headers.get("authorization"):
        return "en"
    auth = conn.app.state.auth
    p = auth.session_principal(conn.cookies.get(COOKIE))
    if p:
        try:
            lang = json.loads(auth.get_user(p.user_id)["prefs"] or "{}").get("lang")
        except ValueError:
            lang = None
        if lang in comfy_texts.LANGS:
            return lang
    return comfy_texts.from_header(conn.headers.get("accept-language", ""))


def _norm(rest: str) -> str:
    rest = rest.split("?", 1)[0].strip("/")
    return rest[4:] if rest.startswith("api/") else rest


def _origin_ok(conn: HTTPConnection) -> bool:
    origin = conn.headers.get("origin")
    if origin is None:
        return True
    scheme = "https" if conn.url.scheme in ("https", "wss") else "http"
    return origin == f"{scheme}://{conn.headers.get('host', '')}"


def authorize(conn: HTTPConnection, method: str, rest: str) -> str:
    """→ кто (для журнала). Denied — 401/403."""
    state = conn.app.state
    authz = conn.headers.get("authorization", "")
    if authz.lower().startswith("bearer "):
        k = access_keys.verify(state.db, authz[7:].strip(), "comfyui")
        if not k:
            raise Denied(401, "key_invalid")
        allow = KEY_ALLOW.get(method)
        if not allow or not allow.fullmatch(_norm(rest)):
            raise Denied(403, "key_denied", what=f"{method} /{_norm(rest)}")
        return f"key:{k['name']}({k['username']})"
    p = state.auth.session_principal(conn.cookies.get(COOKIE))
    if not p:
        raise Denied(401, "login")
    if ROLES.index(p.role) < ROLES.index("operator"):
        raise Denied(403, "role")
    if not _origin_ok(conn) or (method in UNSAFE and conn.headers.get("origin") is None):
        raise Denied(403, "origin")
    return p.username


def upstream(con: sqlite3.Connection, name: str) -> str:
    m = con.execute("SELECT * FROM model WHERE name=? AND env_key LIKE 'comfyui:%' ORDER BY replica_of IS NOT NULL"
                    " LIMIT 1", (name,)).fetchone()
    if not m:
        raise Denied(404, "not_found", name=name)
    if m["status"] != "serving" or not m["port"]:
        raise Denied(503, "not_running", name=name, status=m["status"])
    return engine_base(con, m)


def _rest(conn: HTTPConnection, name: str) -> str:
    """Хвост пути как пришёл (с %-кодированием: ComfyUI различает userdata/a%2Fb и userdata/a/b)."""
    raw = conn.scope.get("raw_path") or conn.url.path.encode()
    path = raw.decode("latin-1").split("?", 1)[0]
    return path[len(name) + 2:]


def _page(lang: str, body: str, status: int = 200) -> Response:
    return HTMLResponse(f"<!doctype html><html lang='{lang}'><meta charset=utf-8><title>ComfyUI</title>{body}",
                        status_code=status)


def _deny(e: Denied, request: Request) -> Response:
    lang = _lang(request)
    message = comfy_texts.text(e.key, lang, **e.values)
    if e.status == 401 and "text/html" in request.headers.get("accept", ""):
        dash = os.environ.get("DGX_CP_TLS_LISTEN", "").strip()
        host = request.url.hostname or ""
        link = f"https://{host}:{dash.rsplit(':', 1)[1]}/" if dash else "/"
        return _page(lang, f"<p>{html.escape(message)}.</p><p><a href='{html.escape(link)}'>"
                           f"{html.escape(comfy_texts.text('login_link', lang))}</a>. "
                           f"{html.escape(comfy_texts.text('login_then', lang))}</p>", 401)
    return PlainTextResponse(message, status_code=e.status)


async def index(request: Request) -> Response:
    try:
        who = authorize(request, "GET", "")
        if who.startswith("key:"):
            raise Denied(403, "key_denied", what="GET /")
    except Denied as e:
        return _deny(e, request)
    lang = _lang(request)
    rows = request.app.state.db.execute(
        "SELECT name, display_name, status FROM model WHERE env_key LIKE 'comfyui:%' AND replica_of IS NULL"
        " ORDER BY name").fetchall()
    items = "".join(f"<li><a href='/{html.escape(r['name'])}/'>{html.escape(r['display_name'] or r['name'])}</a>"
                    f" — {html.escape(r['status'])}</li>" for r in rows) \
        or f"<li>{html.escape(comfy_texts.text('none', lang))}</li>"
    return _page(lang, f"<h3>ComfyUI</h3><ul>{items}</ul>")


async def no_slash(request: Request) -> Response:
    return RedirectResponse(f"/{request.path_params['name']}/", status_code=308)


async def proxy_http(request: Request) -> Response:
    name = request.path_params["name"]
    rest = _rest(request, name)
    try:
        who = authorize(request, request.method, rest)
        base = upstream(request.app.state.db, name)
    except Denied as e:
        return _deny(e, request)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            return PlainTextResponse(comfy_texts.text("too_big", _lang(request)), status_code=413)
    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP}
    qs = f"?{request.url.query}" if request.url.query else ""
    req = urllib.request.Request(f"{base}/{rest}{qs}", method=request.method,  # noqa: S310 — адрес узла из реестра
                                 data=bytes(body) if body else None, headers=headers)

    def open_():
        try:
            return urllib.request.urlopen(req, timeout=300)  # noqa: S310
        except urllib.error.HTTPError as e:
            return e
        except OSError as e:
            return e

    resp = await run_in_threadpool(open_)
    if isinstance(resp, OSError) and not isinstance(resp, urllib.error.HTTPError):
        return PlainTextResponse(comfy_texts.text("no_answer", _lang(request), name=name, error=resp), status_code=502)
    status = resp.status if hasattr(resp, "status") else resp.code
    if request.method != "GET" or who.startswith("key:"):
        log.info("comfy %s %s %s /%s → %s", name, who, request.method, _norm(rest), status)
    out = {k: v for k, v in resp.headers.items() if k.lower() not in BACK_DROP}

    def chunks() -> Iterator[bytes]:
        with resp:
            while chunk := (resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)):
                yield chunk

    return StreamingResponse(chunks(), status_code=status, headers=out)


async def proxy_ws(ws: WebSocket) -> None:
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed, InvalidHandshake

    name = ws.path_params["name"]
    rest = _rest(ws, name)
    try:
        who = authorize(ws, "GET", rest)
        base = upstream(ws.app.state.db, name)
    except Denied as e:
        log.info("comfy ws %s отклонён: %s", name, e)
        await ws.close(code=1008)
        return
    url = "ws" + base[4:] + "/" + rest + (f"?{ws.url.query}" if ws.url.query else "")
    try:
        up = await connect(url, max_size=64 * 1024 * 1024, open_timeout=10, ping_interval=None)
    except (OSError, TimeoutError, ConnectionClosed, InvalidHandshake) as e:
        log.warning("comfy ws %s: ComfyUI не отвечает: %s", name, e)
        await ws.close(code=1011)
        return
    await ws.accept()
    log.info("comfy ws %s %s открыт", name, who)

    async def client_to_up():
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                return
            if msg.get("text") is not None:
                await up.send(msg["text"])
            elif msg.get("bytes") is not None:
                await up.send(msg["bytes"])

    async def up_to_client():
        async for m in up:
            await (ws.send_text(m) if isinstance(m, str) else ws.send_bytes(m))

    tasks = [asyncio.create_task(client_to_up()), asyncio.create_task(up_to_client())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await up.close()
        try:
            await ws.close()
        except RuntimeError:
            pass                                     # клиент уже закрыл


async def mcp(request: Request) -> Response:
    """MCP (Streamable HTTP, без SSE) для агентов: только ключи доступа, см. comfy_mcp."""
    if request.method != "POST":
        return Response(status_code=405, headers={"Allow": "POST"})
    authz = request.headers.get("authorization", "")
    k = access_keys.verify(request.app.state.db, authz[7:].strip(), "comfyui") \
        if authz.lower().startswith("bearer ") else None
    if not k:
        return JSONResponse({"error": "an agent key is required: Authorization: Bearer dgxk_…"}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer"})
    if not _origin_ok(request):
        return PlainTextResponse(comfy_texts.text("origin", "en"), status_code=403)
    try:
        msg = await request.json()
    except ValueError:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "not JSON"}}, 400)
    who = f"key:{k['name']}({k['username']})"
    public = f"https://{request.headers.get('host', '')}"
    db = request.app.state.db
    if isinstance(msg, list):
        out = [r for m in msg if isinstance(m, dict)
               and (r := await run_in_threadpool(comfy_mcp.handle, db, m, who, public)) is not None]
        return JSONResponse(out) if out else Response(status_code=202)
    if not isinstance(msg, dict):
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "not a request"}}, 400)
    r = await run_in_threadpool(comfy_mcp.handle, db, msg, who, public)
    return JSONResponse(r) if r is not None else Response(status_code=202)


def create_comfy_app(main) -> Starlette:
    """Отдельное ASGI-приложение на своём порту; БД и сессии — общие с CP (main.state)."""
    app = Starlette(routes=[
        Route("/", index),
        Route("/mcp", mcp, methods=["GET", "POST", "DELETE"]),
        WebSocketRoute("/{name}/ws", proxy_ws),
        WebSocketRoute("/{name}/api/ws", proxy_ws),
        Route("/{name}", no_slash),
        Route("/{name}/{rest:path}", proxy_http, methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]),
    ])
    app.state.db = main.state.db
    app.state.auth = main.state.auth
    trust_proxies(app, main.state.settings.trusted_proxies)
    return app
