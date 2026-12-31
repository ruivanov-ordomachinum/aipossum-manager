"""Каждый роут CP под /api/v1 существует в openapi.yaml с тем же методом (контракт — канон)."""

from pathlib import Path

import yaml

from .routes_util import api_routes

SPEC = yaml.safe_load((Path(__file__).resolve().parents[2] / "openapi.yaml").read_text(encoding="utf-8"))


def test_routes_match_openapi(app):
    have = {(m.lower(), p) for m, p, _ in api_routes(app)}
    want = {(m, p) for p, ops in SPEC["paths"].items() for m in ops if m in ("get", "post", "put", "patch", "delete")}
    assert not have - want, f"роуты вне контракта: {sorted(have - want)}"
    assert not want - have, f"в контракте есть, в коде нет: {sorted(want - have)}"


def test_status_codes_declared(app):
    bad = [(m, p, code) for m, p, code in api_routes(app)
           if code and str(code) not in SPEC["paths"].get(p, {}).get(m.lower(), {}).get("responses", {})]
    assert not bad, bad
