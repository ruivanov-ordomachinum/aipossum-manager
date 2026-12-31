"""/healthz, /readyz — и в корне (для nginx/compose healthcheck), и под /api/v1 (контракт); /about — только под /api/v1."""

from __future__ import annotations

import asyncio
import os
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Request

from .. import __version__
from ..auth import Principal, require
from ..comfy_proxy import comfy_port
from ..errors import ApiError

router = APIRouter(tags=["system"])
about_router = APIRouter(tags=["system"])

PRODUCT = "AIPossum Manager"


def _probe(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as r:  # noqa: S310 — URL из конфигурации процесса
            return 200 <= r.status < 300
    except OSError:
        return False


@router.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request) -> dict:
    st = request.app.state
    checks: dict[str, bool] = {}
    try:
        st.db.execute("SELECT 1").fetchone()
        checks["registry"] = True
    except Exception:  # noqa: BLE001
        checks["registry"] = False
    probes = {"prometheus": st.settings.prometheus_url and st.settings.prometheus_url.rstrip("/") + "/-/ready",
              "litellm": st.settings.litellm_url and st.settings.litellm_url.rstrip("/") + "/health/liveliness"}
    results = await asyncio.gather(*(asyncio.to_thread(_probe, u) for u in probes.values() if u))
    checks.update(zip([k for k, u in probes.items() if u], results, strict=True))
    if not all(checks.values()):
        raise ApiError("unavailable", "зависимости недоступны", {"checks": checks})
    return {"status": "ready", "checks": checks}


def build_info(install_dir: Path) -> dict:
    """Версия сборки: VERSION «ver commit time» (пакет release.sh и stage-deploy), иначе REVISION (старый стенд), иначе
    __version__ из кода (dev). Читается на каждый запрос — после развёртывания без перезапуска CP не врёт."""
    info: dict = {"version": __version__, "commit": None, "built_at": None}
    vf, rf = install_dir / "VERSION", install_dir / "REVISION"
    try:
        if vf.is_file():
            parts = vf.read_text(encoding="utf-8").split()
            info.update(zip(("version", "commit", "built_at"), parts[:3], strict=False))
        elif rf.is_file():
            info["commit"] = rf.read_text(encoding="utf-8").strip() or None
            info["built_at"] = datetime.fromtimestamp(rf.stat().st_mtime, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except OSError:
        pass
    if info["commit"] in ("", "unknown"):
        info["commit"] = None
    return info


@about_router.get("/about")
def about(request: Request, _: Principal = require("viewer")) -> dict:
    """Только после входа: точная сборка анониму облегчает подбор уязвимостей."""
    image = os.environ.get("DGX_GATEWAY_IMAGE", "").strip()
    return {"product": PRODUCT, **build_info(request.app.state.settings.data_dir.parent),
            "gateway_image": image.split("@", 1)[0] or None, "comfy_port": comfy_port()}
