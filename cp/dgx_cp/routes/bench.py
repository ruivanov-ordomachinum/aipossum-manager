"""/bench и /models/{id}/bench — бенчмарк запущенной модели, история, регрессии, сравнение."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field

from ..auth import Principal, require
from ..bench.runner import ALL_TESTS, DEFAULT_TESTS, LOAD_TESTS, BenchRunner, row_out
from ..errors import ApiError
from ..models import get_model

router = APIRouter(tags=["bench"])


def runner(request: Request) -> BenchRunner:
    r = getattr(request.app.state, "bench", None)
    if r is None:
        raise ApiError("unavailable", "бенчмарк недоступен в этом CP")
    return r


class BenchRequest(BaseModel):
    tests: list[str] | None = Field(default=None, max_length=len(ALL_TESTS))
    conc: int | None = Field(default=None, ge=1, le=64)
    force: bool = False
    confirm_protected: bool = False


@router.post("/models/{model_id}/bench", status_code=202)
def start(model_id: str, request: Request, body: BenchRequest | None = None, p: Principal = require("operator")) -> dict:
    body = body or BenchRequest()
    tests = body.tests or list(DEFAULT_TESTS)
    bad = [t for t in tests if t not in ALL_TESTS]
    if bad or not tests:
        raise ApiError("bad_request", "неизвестные тесты", {"tests": bad, "allowed": list(ALL_TESTS)})
    r = runner(request)
    m = get_model(request.app.state.db, model_id)
    if (m["env_key"] or "").startswith("comfyui:"):
        raise ApiError("unprocessable", "бенчмарк — для LLM; ComfyUI не тестируется")
    run_id = r.start(m, tests, body.conc, body.force, p.username, body.confirm_protected)
    return get_run(run_id, request)


@router.get("/models/{model_id}/bench")
def model_history(model_id: str, request: Request, limit: int = Query(30, ge=1, le=200),
                  _: Principal = require("viewer")) -> dict:
    m = get_model(request.app.state.db, model_id)
    return {"tests": list(ALL_TESTS), "default_tests": list(DEFAULT_TESTS), "load_tests": list(LOAD_TESTS),
            "protected": bool(m["protected"]), **runner(request).history(m["id"], limit)}


@router.get("/bench/latest")
def latest(request: Request, _: Principal = require("viewer")) -> list[dict]:
    return runner(request).latest()


@router.get("/bench/runs/{run_id}")
def get_run(run_id: str, request: Request, _: Principal = require("viewer")) -> dict:
    r = request.app.state.db.execute("SELECT * FROM bench_run WHERE id=?", (run_id,)).fetchone()
    if not r:
        raise ApiError("not_found", "нет такого прогона")
    return {**row_out(r, full=True), "log": runner(request).log_tail(run_id)}


@router.delete("/bench/runs/{run_id}", status_code=204)
def cancel(run_id: str, request: Request, _: Principal = require("operator")) -> Response:
    runner(request).cancel(run_id)
    return Response(status_code=204)
