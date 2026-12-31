"""Все роуты приложения. FastAPI ≥ 0.165 не копирует роуты подключённых роутеров в app.routes: обход app.routes
давал пустой список, и проверки контракта и ролей проходили, ничего не проверив (2026-12-31)."""

from fastapi.routing import APIRoute, iter_route_contexts

from dgx_cp.app import API_PREFIX


def api_routes(app) -> list[tuple[str, str, int | None]]:
    """[(метод, путь без /api/v1, код успеха)]"""
    out = [(m, c.path[len(API_PREFIX):], c.status_code) for c in iter_route_contexts(app.routes)
           if isinstance(c.original_route, APIRoute) and c.path.startswith(API_PREFIX)
           for m in c.methods - {"HEAD", "OPTIONS"}]
    assert len(out) > 80, "обход роутов сломан"
    return out
