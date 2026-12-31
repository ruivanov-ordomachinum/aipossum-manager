"""Защита HTTP-входа CP: чужие страницы (Origin) и адрес клиента за доверенным прокси.

Cookie сессии — SameSite=Strict, но «тот же сайт» не различает порты: страница https://<узел>:8444 (ComfyUI и скрипты
его узлов) или LiteLLM на :4000 для браузера — свой сайт, и её POST на :8443 ушёл бы с cookie администратора.
Поэтому изменяющие методы /api/v1 с заголовками браузера принимаются только со страниц самого дашборда.
"""

from __future__ import annotations

import urllib.parse

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from . import errors

SAFE = {"GET", "HEAD", "OPTIONS"}


def own_page(h: Headers) -> bool:
    """Запрос со страницы этого же origin или не из браузера (curl, скрипты, агент: ни Origin, ни Sec-Fetch-Site)."""
    site = h.get("sec-fetch-site")
    if site is not None:                    # ставит сам браузер, страница подделать не может
        return site in ("same-origin", "none")
    origin = h.get("origin")
    if origin is None:
        return True
    # схему не сравниваем: TLS может снимать прокси; порт — часть netloc, :8444 ≠ :8443
    return urllib.parse.urlsplit(origin).netloc.lower() == h.get("host", "").lower() != ""


class OriginGuard:
    """ASGI. Bearer не проверяем: его браузер сам не подставит, cookie при нём не используется."""

    def __init__(self, app, prefix: str):
        self.app, self.prefix = app, prefix.rstrip("/") + "/"

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in SAFE and scope["path"].startswith(self.prefix):
            h = Headers(scope=scope)
            if not h.get("authorization", "").lower().startswith("bearer ") and not own_page(h):
                r = JSONResponse(errors.body("forbidden", "запрос с чужой страницы (Origin)"), 403)
                return await r(scope, receive, send)
        return await self.app(scope, receive, send)


def trust_proxies(app, proxies: str) -> None:
    """DGX_TRUSTED_PROXIES — адреса или подсети своего reverse proxy через запятую. Только от них принимаются
    X-Forwarded-For и X-Forwarded-Proto; без настройки заголовки не читаются и адрес клиента — адрес соединения."""
    hosts = [x.strip() for x in proxies.split(",") if x.strip()]
    if hosts:
        app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=hosts)
