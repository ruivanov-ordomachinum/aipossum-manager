"""Есть ли новая версия менеджера: раз в сутки анонимный запрос последнего выпуска на GitHub.

Уходит только сам запрос: без версии, имени узла и идентификаторов. Ничего не скачивается и не ставится: это делает
кнопка администратора (selfupdate.py). Выключить — переключатель на странице «Узлы» или DGX_UPDATE_CHECK=0 в
cp.local.env. Описание выпуска — чужой текст: UI показывает его как обычный текст. Нет сети — тихо: прежний результат
остаётся, причина видна на той же странице.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import urllib.error
import urllib.request

from . import __version__
from .db import now_ms, setting, tx

log = logging.getLogger("dgx_cp.updates")
DAY_MS = 24 * 3600 * 1000
_VER = re.compile(r"v?(\d{1,5})\.(\d{1,5})\.(\d{1,5})")


def repo() -> str:
    return os.environ.get("DGX_UPDATE_REPO", "").strip() or "ruivanov-ordomachinum/aipossum-manager"


def locked_off() -> bool:
    return os.environ.get("DGX_UPDATE_CHECK", "").strip().lower() in ("0", "false", "no", "off")


def parse_version(s: str) -> tuple[int, int, int] | None:
    m = _VER.fullmatch(s.strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def fetch_latest(timeout: float = 10) -> dict:
    """Последний опубликованный выпуск (без черновиков и предварительных). Ошибка — исключение с понятным текстом."""
    req = urllib.request.Request(f"https://api.github.com/repos/{repo()}/releases/latest",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "aipossum-manager"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 — https api.github.com
        return parse_release(json.loads(r.read(2 << 20)))


def http_error(e: urllib.error.HTTPError) -> str:
    if e.code in (403, 429):      # без входа — 60 запросов в час на внешний адрес, общий для всей сети
        return f"GitHub ответил {e.code}: похоже, исчерпан лимит запросов с вашего адреса — повторите через час"
    return f"GitHub ответил {e.code}"


def parse_release(d: dict) -> dict:
    v = parse_version(str(d.get("tag_name", "")))
    url = str(d.get("html_url", ""))
    if not v or not url.startswith("https://github.com/"):
        raise ValueError("выпуск без версии вида v1.2.3")
    ver = ".".join(map(str, v))
    names = {str(a.get("name", "")) for a in d.get("assets") or []}
    tars = [n for n in names if re.fullmatch(rf"dgx-spark-manager-{re.escape(ver)}-[0-9a-f]+-arm64\.tar", n)]
    ready = sorted(n for n in tars if {n + ".sha256", n + ".sha256.sig"} <= names)
    return {"version": ver, "tag": str(d["tag_name"]), "url": url, "published_at": str(d.get("published_at") or "")[:20],
            "notes": str(d.get("body") or "").replace("\r\n", "\n")[:20_000],
            # готовый пакет: сам файл, его сумма и подпись владельца
            "package": bool(ready), "file": ready[-1] if ready else None}


class UpdateChecker(threading.Thread):
    def __init__(self, con: sqlite3.Connection, fetch=fetch_latest, first_s: float = 120, period_s: float = 3600):
        super().__init__(name="updates", daemon=True)
        self.con, self.fetch, self.first, self.period = con, fetch, first_s, period_s
        self.stop_event = threading.Event()

    def enabled(self) -> bool:
        return not locked_off() and setting(self.con, "update_check", "1") == "1"

    def _state(self) -> dict:
        return json.loads(setting(self.con, "update_state") or "{}")

    def _save(self, key: str, value: str) -> None:
        with tx(self.con):
            self.con.execute("INSERT INTO settings (key, value) VALUES (?, ?)"
                             " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def set_enabled(self, on: bool) -> None:
        self._save("update_check", "1" if on else "0")

    def status(self) -> dict:
        st = self._state()
        latest = {k: v for k, v in (st.get("latest") or {}).items() if k not in ("tag", "file")} or None
        return {"current": __version__, "enabled": self.enabled(), "locked": locked_off(),
                "checked_at_ms": st.get("checked_at_ms"), "error": st.get("error"), "latest": latest,
                "available": bool(latest) and (parse_version(latest["version"]) or (0,)) > (parse_version(__version__) or (0,))}

    def check(self) -> dict:
        st = {**self._state(), "checked_at_ms": now_ms(), "error": None}
        try:
            st["latest"] = self.fetch()
        except urllib.error.HTTPError as e:
            st["error"] = http_error(e)
        except (OSError, ValueError) as e:
            st["error"] = str(getattr(e, "reason", None) or e)[:200]
        self._save("update_state", json.dumps(st, ensure_ascii=False))
        return self.status()

    def due(self) -> bool:
        return self.enabled() and now_ms() - (self._state().get("checked_at_ms") or 0) >= DAY_MS

    def run(self) -> None:
        wait = self.first
        while not self.stop_event.wait(wait):
            wait = self.period
            try:
                if self.due():
                    s = self.check()
                    log.info("update check: latest=%s error=%s", (s["latest"] or {}).get("version"), s["error"])
            except Exception:  # noqa: BLE001
                log.exception("update check failed")
