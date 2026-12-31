"""Бинарник агента, который CP раздаёт узлам (обновление агента кнопкой на странице «Узлы»).

Это тот же файл, что ставят install.sh и stage-deploy.sh для агента узла CP: <каталог>/agent/dist/dgx-agent. Все узлы —
DGX Spark (arm64), поэтому он подходит и второму. Версию файл сообщает сам (`dgx-agent version`).
"""

from __future__ import annotations

import hashlib
import logging
import subprocess
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("dgx_cp.agentbin")
CHUNK = 256 * 1024          # меньше лимита сообщения gRPC (4 МБ)


@dataclass(frozen=True)
class Info:
    version: str
    sha256: str
    size: int


class AgentBinary:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._key: tuple | None = None
        self._info: Info | None = None

    def info(self) -> Info | None:
        """None — файла нет или он здесь не запускается (dev на другой архитектуре). Пересчёт — только если файл сменился."""
        with self._lock:
            try:
                st = self.path.stat()
            except OSError:
                self._key = self._info = None
                return None
            key = (st.st_ino, st.st_size, st.st_mtime_ns)
            if key != self._key:
                self._info, self._key = self._read(), key
            return self._info

    def _read(self) -> Info | None:
        try:
            data = self.path.read_bytes()
            r = subprocess.run([str(self.path), "version"], capture_output=True, text=True, timeout=10)  # noqa: S603
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("agent binary %s unusable: %s", self.path, e)
            return None
        ver = r.stdout.strip()
        if r.returncode or not ver:
            log.warning("agent binary %s: `version` failed (%s)", self.path, r.returncode)
            return None
        return Info(ver, hashlib.sha256(data).hexdigest(), len(data))

    def stream(self, sha256: str) -> Iterator[bytes] | None:
        """Содержимое файла, если это всё ещё та версия, которую назвали узлу; иначе None."""
        try:
            data = self.path.read_bytes()
        except OSError:
            return None
        if hashlib.sha256(data).hexdigest() != sha256:
            return None
        return (data[i:i + CHUNK] for i in range(0, len(data), CHUNK))
