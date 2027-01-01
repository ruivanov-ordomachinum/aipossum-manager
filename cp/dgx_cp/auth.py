"""Локальная аутентификация (ADR-001 §4, integrations.md A.1).

- пароли: argon2id;
- UI: session-cookie `dgx_session` (случайный токен, в БД хранится только sha256);
- API: JWT HS256 (TTL 15 мин) c `sid` сессии — logout/смена роли отзывают и JWT;
- роли: viewer < operator < admin; OIDC (Keycloak) подключается позже тем же интерфейсом Principal.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import threading
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, Request

from .db import now_ms, tx
from .errors import ApiError

ROLES = ("viewer", "operator", "admin")
COOKIE = "dgx_session"
_ph = PasswordHasher()                 # argon2id, параметры по умолчанию argon2-cffi (RFC 9106 low-mem)
_DUMMY_HASH = _ph.hash(secrets.token_hex(16))   # выравнивает время ответа для неизвестных логинов


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(stored: str | None, password: str) -> bool:
    try:
        return _ph.verify(stored or _DUMMY_HASH, password) and stored is not None
    except (VerificationError, InvalidHashError):
        return False


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def load_or_create_key(path: Path, nbytes: int = 32) -> bytes:
    if path.exists():
        return path.read_bytes()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = secrets.token_bytes(nbytes)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


@dataclass(frozen=True)
class Principal:
    user_id: str
    username: str
    role: str
    session_id: str | None


class LoginLimiter:
    """5 неудачных попыток за 5 минут на пару (username, ip) → 429."""

    def __init__(self, max_failures: int, window_s: int):
        self.max, self.window = max_failures, window_s
        self._fails: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _trim(self, key: tuple[str, str], now: float) -> deque[float]:
        q = self._fails[key]
        while q and now - q[0] > self.window:
            q.popleft()
        return q

    def check(self, username: str, ip: str) -> None:
        with self._lock:
            q = self._trim((username, ip), time.monotonic())
            if len(q) >= self.max:
                retry = int(self.window - (time.monotonic() - q[0])) + 1
                raise ApiError("rate_limited", "слишком много неудачных попыток входа",
                               {"retry_after_s": retry}, headers={"Retry-After": str(retry)})

    def fail(self, username: str, ip: str) -> None:
        with self._lock:
            self._trim((username, ip), time.monotonic()).append(time.monotonic())

    def reset(self, username: str, ip: str) -> None:
        with self._lock:
            self._fails.pop((username, ip), None)


class AuthService:
    def __init__(self, con: sqlite3.Connection, jwt_key: bytes, access_ttl_s: int, session_ttl_s: int):
        self.con, self.jwt_key = con, jwt_key
        self.access_ttl_s, self.session_ttl_s = access_ttl_s, session_ttl_s

    # ── users ──────────────────────────────────────────────────────────────
    def create_user(self, username: str, password: str, role: str, display_name: str | None = None) -> dict:
        if role not in ROLES:
            raise ApiError("bad_request", "неизвестная роль", {"role": role})
        uid, pw_hash = str(uuid.uuid4()), hash_password(password)
        try:
            with tx(self.con):
                self.con.execute(
                    "INSERT INTO app_user (id, username, display_name, password_hash, role, source, created_at_ms)"
                    " VALUES (?,?,?,?,?,'local',?)",
                    (uid, username, display_name, pw_hash, role, now_ms()),
                )
        except sqlite3.IntegrityError as e:
            raise ApiError("conflict", "пользователь с таким именем уже существует", {"username": username}) from e
        return self.get_user(uid)

    def get_user(self, user_id: str) -> dict:
        row = self.con.execute("SELECT * FROM app_user WHERE id=?", (user_id,)).fetchone()
        if not row:
            raise ApiError("not_found", "пользователь не найден")
        return dict(row)

    def _active_admins(self) -> int:
        return self.con.execute(
            "SELECT count(*) FROM app_user WHERE role='admin' AND disabled=0"
        ).fetchone()[0]

    def update_user(self, user_id: str, *, display_name: str | None = None, password: str | None = None,
                    role: str | None = None, disabled: bool | None = None) -> dict:
        user = self.get_user(user_id)
        if role is not None and role not in ROLES:
            raise ApiError("bad_request", "неизвестная роль", {"role": role})
        if password is not None and user["source"] != "local":
            raise ApiError("conflict", "пароль задаётся только локальным пользователям")
        sets, args = [], []
        for col, val in (("display_name", display_name), ("role", role),
                         ("disabled", None if disabled is None else int(disabled))):
            if val is not None:
                sets.append(f"{col}=?")
                args.append(val)
        if password is not None:
            sets.append("password_hash=?")
            args.append(hash_password(password))   # хэш до tx: argon2 ~50 мс, замок не держим
        if sets:
            with tx(self.con):
                user = self.get_user(user_id)      # проверка и запись — одно целое: иначе двое понизят друг друга
                loses_admin = user["role"] == "admin" and not user["disabled"] and (
                    (role is not None and role != "admin") or disabled is True)
                if loses_admin and self._active_admins() <= 1:
                    raise ApiError("conflict", "нельзя отключить или понизить последнего активного администратора")
                self.con.execute(f"UPDATE app_user SET {', '.join(sets)} WHERE id=?", (*args, user_id))  # noqa: S608
                if password is not None or role is not None or disabled:
                    self._revoke_user_sessions(user_id)
        return self.get_user(user_id)

    def delete_user(self, user_id: str) -> None:
        with tx(self.con):
            user = self.get_user(user_id)
            if user["role"] == "admin" and not user["disabled"] and self._active_admins() <= 1:
                raise ApiError("conflict", "нельзя удалить последнего активного администратора")
            self.con.execute("DELETE FROM user_session WHERE user_id=?", (user_id,))
            self.con.execute("DELETE FROM access_key WHERE created_by=?", (user_id,))
            self.con.execute("DELETE FROM app_user WHERE id=?", (user_id,))

    # ── sessions ───────────────────────────────────────────────────────────
    def _revoke_user_sessions(self, user_id: str) -> None:
        self.con.execute(
            "UPDATE user_session SET revoked_at_ms=? WHERE user_id=? AND revoked_at_ms IS NULL",
            (now_ms(), user_id),
        )

    def login(self, username: str, password: str) -> tuple[dict, str, str, int]:
        """→ (user, session_token, access_jwt, access_expires_ms). Ошибка — всегда одинаковое 401."""
        row = self.con.execute(
            "SELECT * FROM app_user WHERE username=? AND source='local'", (username,)
        ).fetchone()
        ok = verify_password(row["password_hash"] if row else None, password)
        if not row or not ok or row["disabled"]:
            raise ApiError("unauthorized", "неверный логин или пароль")
        token = secrets.token_urlsafe(32)
        now = now_ms()
        with tx(self.con):
            self.con.execute(
                "INSERT INTO user_session (id, user_id, created_at_ms, expires_at_ms) VALUES (?,?,?,?)",
                (_sha(token), row["id"], now, now + self.session_ttl_s * 1000),
            )
            self.con.execute("UPDATE app_user SET last_login_ms=? WHERE id=?", (now, row["id"]))
        access, exp = self.issue_access(row["id"], row["role"], _sha(token))
        return self.get_user(row["id"]), token, access, exp

    def has_admin(self) -> bool:
        return self._active_admins() > 0

    def local_admin_token(self) -> str:
        """JWT администратора для скриптов узла (install.sh, kit.py) без пароля: он мог смениться после установки.
        Права это не расширяет — нужен доступ к data/ (реестр и jwt.key, 0600). Сессия живёт столько же, сколько JWT."""
        row = self.con.execute("SELECT id, role FROM app_user WHERE role='admin' AND disabled=0"
                               " ORDER BY username!='admin', created_at_ms LIMIT 1").fetchone()
        if not row:
            raise ApiError("not_found", "нет активного администратора")
        sid, now = _sha(secrets.token_urlsafe(32)), now_ms()
        with tx(self.con):
            self.con.execute("INSERT INTO user_session (id, user_id, created_at_ms, expires_at_ms) VALUES (?,?,?,?)",
                             (sid, row["id"], now, now + self.access_ttl_s * 1000))
        return self.issue_access(row["id"], row["role"], sid)[0]

    def issue_access(self, user_id: str, role: str, sid: str) -> tuple[str, int]:
        exp = int(time.time()) + self.access_ttl_s
        tok = jwt.encode({"sub": user_id, "role": role, "sid": sid, "exp": exp, "iss": "dgx-cp"},
                         self.jwt_key, algorithm="HS256")
        return tok, exp * 1000

    def logout(self, sid: str) -> None:
        with tx(self.con):
            self.con.execute("UPDATE user_session SET revoked_at_ms=? WHERE id=? AND revoked_at_ms IS NULL",
                             (now_ms(), sid))

    def _principal_for_session(self, sid: str) -> Principal | None:
        row = self.con.execute(
            "SELECT u.id, u.username, u.role, u.disabled, s.expires_at_ms, s.revoked_at_ms "
            "FROM user_session s JOIN app_user u ON u.id = s.user_id WHERE s.id=?", (sid,),
        ).fetchone()
        if not row or row["revoked_at_ms"] or row["disabled"] or row["expires_at_ms"] < now_ms():
            return None
        return Principal(row["id"], row["username"], row["role"], sid)

    def session_principal(self, cookie: str | None) -> Principal | None:
        """Значение cookie dgx_session → Principal (прокси ComfyUI на своём порту: cookie не привязан к порту)."""
        return self._principal_for_session(_sha(cookie)) if cookie else None

    def authenticate(self, request: Request) -> Principal:
        authz = request.headers.get("authorization", "")
        if authz.lower().startswith("bearer "):
            try:
                claims = jwt.decode(authz[7:], self.jwt_key, algorithms=["HS256"], issuer="dgx-cp")
            except jwt.PyJWTError as e:
                raise ApiError("unauthorized", "токен недействителен или истёк") from e
            p = self._principal_for_session(claims.get("sid", ""))
            if p and p.user_id == claims.get("sub"):
                return p
            raise ApiError("unauthorized", "сессия завершена")
        cookie = request.cookies.get(COOKIE)
        if cookie:
            p = self._principal_for_session(_sha(cookie))
            if p:
                return p
            raise ApiError("unauthorized", "сессия завершена")
        raise ApiError("unauthorized", "требуется вход")


def require(role: str):
    """FastAPI-зависимость: аутентифицирован и роль ≥ role (ADR-000 §4)."""
    need = ROLES.index(role)

    def dep(request: Request) -> Principal:
        p = request.app.state.auth.authenticate(request)
        if ROLES.index(p.role) < need:
            raise ApiError("forbidden", "недостаточно прав", {"required_role": role})
        return p

    return Depends(dep)
