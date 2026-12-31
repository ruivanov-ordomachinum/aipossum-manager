"""Копия образа окружения source=build на узел, где его нет (2026-11-14).

Локальные сборки (dgx-kit/llamacpp:gb10, dgx-kit/vllm:0.29-gb10) не лежат ни в одном реестре, поэтому «Установить»
на втором узле раньше только проверял образ и падал. Теперь команда ENV_INSTALL несёт image_url — путь API CP
с одноразовым по сути токеном (живёт 2 ч, привязан к образу). Агент без образа делает GET → `docker load`,
CP отдаёт поток `docker save` из своего docker (CP стоит на узле, где образ собирали). Образ — не секрет,
токен лишь не даёт выкачивать образы кому угодно из LAN."""

from __future__ import annotations

import secrets
import subprocess
import threading
import time
from collections.abc import Iterator

TTL_S = 2 * 3600
CHUNK = 1 << 20


class ImageLinks:
    def __init__(self, ttl_s: float = TTL_S):
        self.ttl_s = ttl_s
        self._links: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def issue(self, image: str) -> str:
        t = secrets.token_urlsafe(24)
        now = time.monotonic()
        with self._lock:
            self._links = {k: v for k, v in self._links.items() if v[1] > now}
            self._links[t] = (image, now + self.ttl_s)
        return t

    def image(self, token: str) -> str | None:
        with self._lock:
            v = self._links.get(token)
        return v[0] if v and v[1] > time.monotonic() else None


def local_image(image: str) -> bool:
    try:
        return subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image],  # noqa: S603,S607
                              capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def image_size(image: str) -> int | None:
    try:
        r = subprocess.run(["docker", "image", "inspect", "--format", "{{.Size}}", image],  # noqa: S603,S607
                           capture_output=True, text=True, timeout=15)
        return int(r.stdout.strip()) if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def save_stream(image: str) -> Iterator[bytes]:
    p = subprocess.Popen(["docker", "save", image], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)  # noqa: S603,S607
    try:
        assert p.stdout is not None
        while chunk := p.stdout.read(CHUNK):
            yield chunk
    finally:
        if p.poll() is None:
            p.kill()
        p.wait()
