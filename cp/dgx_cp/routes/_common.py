from __future__ import annotations

import sqlite3

from fastapi import Request


def db(request: Request) -> sqlite3.Connection:
    return request.app.state.db


def compact(d: dict) -> dict:
    """Убирает None: необязательные поля OpenAPI не отдаём как null."""
    return {k: v for k, v in d.items() if v is not None}


def client_ip(request: Request) -> str:
    # Адрес соединения. Заголовки прокси (X-Forwarded-For) учитывает webguard.trust_proxies и только от
    # DGX_TRUSTED_PROXIES: иначе клиент сам выбирал бы адрес и обходил ограничитель перебора пароля.
    return request.client.host if request.client else "?"
