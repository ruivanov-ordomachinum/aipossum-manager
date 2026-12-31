"""Настройки процесса CP. Значения из окружения (DGX_*); бизнес-настройки — таблица settings."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _bool(v: str | None, default: bool) -> bool:
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("DGX_DATA_DIR", "/var/lib/dgx")))
    migrations_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("DGX_MIGRATIONS_DIR", str(REPO_ROOT / "db" / "migrations")))
    )
    cookie_secure: bool = field(default_factory=lambda: _bool(os.environ.get("DGX_COOKIE_SECURE"), True))
    access_ttl_s: int = 900            # JWT API (ADR-001 §4)
    session_ttl_s: int = 12 * 3600     # session-cookie / refresh
    pairing_ttl_s: int = 900           # ADR-000 B3
    # leaf агента, ротация на 80%. Было 3600: узел, выключенный дольше часа (перевозка, ночь), не поднимался —
    # «leaf истёк». Отзыв не зависит от срока: CP проверяет node.revoked на каждом Connect/Rotate.
    leaf_ttl_s: int = field(default_factory=lambda: int(os.environ.get("DGX_LEAF_TTL_S", str(30 * 86400))))
    # свой reverse proxy перед CP (адреса/подсети через запятую): только от него верим X-Forwarded-For/-Proto
    trusted_proxies: str = field(default_factory=lambda: os.environ.get("DGX_TRUSTED_PROXIES", ""))
    login_max_failures: int = 5        # integrations.md A.1
    login_window_s: int = 300
    prometheus_url: str | None = field(default_factory=lambda: os.environ.get("DGX_PROMETHEUS_URL"))
    backups: bool = field(default_factory=lambda: os.environ.get("DGX_BACKUPS", "1") != "0")
    litellm_url: str | None = field(default_factory=lambda: os.environ.get("DGX_LITELLM_URL"))
    # gRPC агентов (mTLS). Пустая строка — не поднимать (тесты REST, утилиты CLI).
    grpc_listen: str = field(default_factory=lambda: os.environ.get("DGX_GRPC_LISTEN", "0.0.0.0:18443"))
    status_period_s: float = 1.0
    # экспортёр /metrics/nodes и http_sd для Prometheus (только localhost). Пустая строка — не поднимать.
    metrics_listen: str = field(default_factory=lambda: os.environ.get("DGX_METRICS_LISTEN", "127.0.0.1:9091"))
    ui_dir: Path = field(default_factory=lambda: Path(os.environ.get("DGX_UI_DIR", str(REPO_ROOT / "ui" / "dist"))))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "registry.sqlite"

    @property
    def keys_dir(self) -> Path:
        return self.data_dir / "keys"

    @property
    def pki_dir(self) -> Path:
        return self.data_dir / "pki"
