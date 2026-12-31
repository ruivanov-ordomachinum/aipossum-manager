"""/users — локальные пользователи и роли (только admin)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from ..auth import Principal, require
from ._common import db
from .auth import user_out

router = APIRouter(prefix="/users", tags=["users"])
Role = Literal["viewer", "operator", "admin"]


class UserCreate(BaseModel):
    username: str = Field(pattern=r"^[a-z0-9._-]{1,64}$")
    display_name: str | None = Field(default=None, max_length=256)
    password: str = Field(min_length=12, max_length=1024)
    role: Role


class UserUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=256)
    password: str | None = Field(default=None, min_length=12, max_length=1024)
    role: Role | None = None
    disabled: bool | None = None


@router.get("")
def list_users(request: Request, _: Principal = require("admin")) -> list[dict]:
    rows = db(request).execute("SELECT * FROM app_user ORDER BY username").fetchall()
    return [user_out(dict(r)) for r in rows]


@router.post("", status_code=201)
def create_user(body: UserCreate, request: Request, _: Principal = require("admin")) -> dict:
    return user_out(request.app.state.auth.create_user(body.username, body.password, body.role, body.display_name))


@router.patch("/{user_id}")
def update_user(user_id: str, body: UserUpdate, request: Request, _: Principal = require("admin")) -> dict:
    return user_out(request.app.state.auth.update_user(
        user_id, display_name=body.display_name, password=body.password, role=body.role, disabled=body.disabled))


@router.delete("/{user_id}", status_code=204)
def delete_user(user_id: str, request: Request, _: Principal = require("admin")) -> Response:
    request.app.state.auth.delete_user(user_id)
    return Response(status_code=204)
