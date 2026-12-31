"""/hf — HF-токены (секрет не отдаётся) и состав репозитория для формы модели (ADR-001 §10)."""

from __future__ import annotations

import json
import uuid
from typing import Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field

from ..auth import Principal, require
from ..db import now_ms, tx
from ..errors import ApiError
from ..hf import HOST_RE, endpoint, resolve, token_hosts, token_id_by_name, token_value
from ._common import db

router = APIRouter(prefix="/hf", tags=["hf"])


class TokenCreate(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")
    token: str = Field(min_length=8, max_length=512)
    hosts: list[str] | None = Field(default=None, max_length=16)


class TokenPatch(BaseModel):
    hosts: list[str] = Field(min_length=1, max_length=16)


def _hosts(hosts: list[str] | None) -> str | None:
    """Нормализованный JSON-список; пусто — умолчание (Hugging Face). Только имена хостов: ни схемы, ни масок."""
    out = list(dict.fromkeys(h.strip().lower().removesuffix(":443") for h in hosts or [] if h.strip()))
    if bad := [h[:80] for h in out if not HOST_RE.match(h)]:
        raise ApiError("bad_request", "hosts — имена хостов без https:// и пути, например civitai.com", {"hosts": bad})
    return json.dumps(out) if out else None


def _out(r) -> dict:
    return {k: v for k, v in {"id": r["id"], "name": r["name"], "rotated_at_ms": r["rotated_at_ms"],
                              "hosts": token_hosts(r)}.items() if v is not None}


@router.get("/tokens")
def list_tokens(request: Request, _: Principal = require("operator")) -> list[dict]:
    return [_out(r) for r in db(request).execute("SELECT id, name, rotated_at_ms, hosts FROM hf_token ORDER BY name")]


@router.post("/tokens", status_code=201)
def create_token(body: TokenCreate, request: Request, _: Principal = require("admin")) -> dict:
    con = db(request)
    blob = request.app.state.cipher.seal(body.name, body.token.strip())
    tid, hosts = str(uuid.uuid4()), _hosts(body.hosts)
    with tx(con):
        if con.execute("SELECT 1 FROM hf_token WHERE name=?", (body.name,)).fetchone():
            raise ApiError("conflict", "токен с таким именем уже есть")
        con.execute("INSERT INTO hf_token (id, name, secret_cipher, rotated_at_ms, hosts) VALUES (?,?,?,?,?)",
                    (tid, body.name, blob, now_ms(), hosts))
    return _out(con.execute("SELECT * FROM hf_token WHERE id=?", (tid,)).fetchone())


@router.patch("/tokens/{token_id}")
def update_token(token_id: str, body: TokenPatch, request: Request, _: Principal = require("admin")) -> dict:
    """Сменить список хостов, которым можно отдавать токен (сам токен не меняется)."""
    con = db(request)
    hosts = _hosts(body.hosts)
    with tx(con):
        if not con.execute("UPDATE hf_token SET hosts=? WHERE id=? OR name=?", (hosts, token_id, token_id)).rowcount:
            raise ApiError("not_found", "токен не найден")
    return _out(con.execute("SELECT * FROM hf_token WHERE id=? OR name=?", (token_id, token_id)).fetchone())


@router.delete("/tokens/{token_id}", status_code=204)
def delete_token(token_id: str, request: Request, _: Principal = require("admin")) -> Response:
    con = db(request)
    with tx(con):
        r = con.execute("SELECT id FROM hf_token WHERE id=? OR name=?", (token_id, token_id)).fetchone()
        if not r:
            raise ApiError("not_found", "токен не найден")
        name = con.execute("SELECT name FROM hf_token WHERE id=?", (r["id"],)).fetchone()["name"]
        used = [x[0] for x in con.execute(
            "SELECT name FROM model WHERE hf_token_ref=? OR json_extract(speculative,'$.draft.hf.token_name')=?",
            (r["id"], name))]
        if used:
            raise ApiError("conflict", "токен используется моделями", {"models": used})
        con.execute("DELETE FROM hf_token WHERE id=?", (r["id"],))
    return Response(status_code=204)


@router.get("/resolve")
def resolve_repo(request: Request, repo: str = Query(max_length=200), revision: str = Query("main", max_length=128),
                 mode: Literal["file", "snapshot"] = "snapshot", file: str | None = Query(None, max_length=255),
                 token_name: str | None = Query(None, max_length=64), _: Principal = require("operator")) -> dict:
    """Состав и размер репозитория на ревизии (те же файлы, что скачает агент) — для формы и оценки fit."""
    con = db(request)
    tid = token_id_by_name(con, token_name, endpoint())
    return resolve(repo, revision, token_value(con, request.app.state.cipher, tid, endpoint()), mode, file)
