"""/auth/* — локальный вход (ADR-001 §4). OIDC (Keycloak) — Этап 4, до тех пор 404."""

from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from ..auth import COOKIE, Principal, require
from ..errors import ApiError
from ._common import client_ip, compact, db

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


def _prefs(u: dict) -> dict | None:
    try:
        return json.loads(u["prefs"]) if u["prefs"] else None
    except (KeyError, IndexError, ValueError):
        return None


def user_out(u: dict) -> dict:
    return compact({"id": u["id"], "username": u["username"], "display_name": u["display_name"],
                    "role": u["role"], "source": u["source"], "disabled": bool(u["disabled"]),
                    "last_login_ms": u["last_login_ms"], "prefs": _prefs(u)})


def _secure(request: Request) -> bool:
    """Secure-cookie: по настройке или всегда на HTTPS (дашборд с LAN на :8443; туннель на 127.0.0.1:8080 —
    обычный HTTP, там DGX_COOKIE_SECURE=0)."""
    return request.app.state.settings.cookie_secure or request.url.scheme == "https"


@router.post("/login")
def login(body: LoginRequest, request: Request, response: Response) -> dict:
    st = request.app.state
    ip = client_ip(request)
    st.login_limiter.check(body.username, ip)
    try:
        user, token, access, exp = st.auth.login(body.username, body.password)
    except ApiError:
        st.login_limiter.fail(body.username, ip)
        raise
    st.login_limiter.reset(body.username, ip)
    response.set_cookie(COOKIE, token, max_age=st.settings.session_ttl_s, httponly=True,
                        secure=_secure(request), samesite="strict", path="/")
    return {"access_token": access, "expires_ms": exp, "user": user_out(user)}


@router.post("/logout", status_code=204)
def logout(request: Request, p: Principal = require("viewer")) -> Response:
    if p.session_id:
        request.app.state.auth.logout(p.session_id)
    resp = Response(status_code=204)
    resp.delete_cookie(COOKIE, path="/", secure=_secure(request),
                       httponly=True, samesite="strict")
    return resp


@router.get("/me")
def me(request: Request, p: Principal = require("viewer")) -> dict:
    return user_out(request.app.state.auth.get_user(p.user_id))


class PrefsPatch(BaseModel):
    """Настройки интерфейса — только свои; null у поля — вернуть умолчание (тема системы, язык браузера)."""
    model_config = ConfigDict(extra="forbid")
    theme: Literal["light", "dark", "system"] | None = None
    lang: Literal["en", "ru", "de", "fr", "es", "it", "pt", "zh", "ja", "ko"] | None = None


@router.patch("/me/prefs")
def update_prefs(body: PrefsPatch, request: Request, p: Principal = require("viewer")) -> dict:
    st, con = request.app.state, db(request)
    cur = _prefs(st.auth.get_user(p.user_id)) or {}
    new = {k: v for k, v in {**cur, **body.model_dump(exclude_unset=True)}.items() if v is not None}
    con.execute("UPDATE app_user SET prefs=? WHERE id=?", (json.dumps(new) if new else None, p.user_id))
    return user_out(st.auth.get_user(p.user_id))


@router.get("/oidc/login")
def oidc_login() -> None:
    raise ApiError("not_found", "OIDC не настроен")


@router.get("/oidc/callback")
def oidc_callback(code: str, state: str) -> None:  # noqa: ARG001
    raise ApiError("not_found", "OIDC не настроен")
