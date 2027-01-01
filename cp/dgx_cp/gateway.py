"""Gateway: CP управляет LiteLLM (ADR-001 §9, dev-plan Этап 3).

- Конфиг LiteLLM рендерится из реестра: каждая published-модель в loading/serving → записи model_list под
  slug-именем gateway_model.name и всеми aliases модели (RT-28: например `ornith-1.5`).
- Модели — из config-file; ключ клиента — master key из data_dir/gateway/gateway.env
  (`LITELLM_MASTER_KEY=...`, 0600). Если там же есть `DATABASE_URL`, LiteLLM работает с Postgres (virtual keys,
  UI, журнал); свой Postgres dgx-gateway-db (127.0.0.1:15432, том dgx-gateway-pg) поднимает и наполняет из БД
  прототипа scripts/spark/gateway-db.sh; ежедневный бэкап CP включает его pg_dump (backup.py).
  Файл создаётся на узле; CP не разбирает и не логирует его — передаёт docker `--env-file` и берёт хэш
  содержимого для метки контейнера. Без файла шлюз не запускается (иначе :4000 был бы открыт).
- Reconciler раз в period_s сравнивает желаемое с фактом: нет контейнера → run, изменились параметры запуска →
  пересоздать, изменился конфиг → docker restart (LiteLLM без БД не перечитывает конфиг на лету).
  Рестарт рвёт текущие запросы ко всем моделям шлюза — приемлемо для 1.0 (≤ несколько моделей);
  без рестартов — режим с БД (ниже).
- Режим «модели в БД шлюза» (settings.gateway_models_in_db=1, нужен DATABASE_URL): config.yaml без model_list и с
  store_model_in_db; CP синхронизирует модели через admin API LiteLLM (/model/info, /model/new, /model/delete) —
  публикация, переименование и псевдонимы без рестарта шлюза. CP ведёт только свои записи (model_info.dgx_managed).
  Master key CP берёт из gateway.env только в память для этих вызовов (не логирует, не отдаёт в API).
- Модели слушают 127.0.0.1 с host network (Этап 2), шлюз на том же узле (CP) → api_base 127.0.0.1:port.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import subprocess
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .db import setting
from .nodeaddr import engine_base

log = logging.getLogger("dgx_cp.gateway")
CONTAINER = "dgx-gateway"
LABEL = "dgx.gateway.spec"
Runner = Callable[[list[str]], subprocess.CompletedProcess]


def _docker(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120, check=False)  # noqa: S603, S607 — docker из PATH, аргументы из конфига CP


def inspect(run: Runner, name: str) -> dict | None:
    """Контейнер; None — его точно нет. Нет ответа (dockerd занят, CP останавливают вместе с дочерним docker) — ошибка:
    принять это за «контейнера нет» значило бы создавать его заново поверх работающего."""
    r = run(["inspect", name])
    if r.returncode == 0:
        return json.loads(r.stdout)[0]
    if "no such" in r.stderr.lower():
        return None
    raise RuntimeError(f"docker inspect {name}: {r.stderr.strip()[:500] or f'код {r.returncode}'}")


def model_names(con: sqlite3.Connection) -> list[tuple[str, sqlite3.Row]]:
    """[(имя в шлюзе, модель)] для published-моделей, которые сейчас запущены (есть порт). needs_relocation с портом
    остаётся: агент пропал, а контейнер, возможно, жив — убирать модель из шлюза значило бы рестарт шлюза зря.
    Реплики (model.replica_of) идут под именами основной модели — одно имя, несколько deployment; основная модель
    может быть остановлена, имя живёт на репликах."""
    rows = con.execute(
        "SELECT g.name AS gw_name, g.aliases AS gw_aliases, p.aliases AS p_aliases, m.*"
        " FROM gateway_model g JOIN model p ON p.id=g.model_id JOIN model m ON (m.id=p.id OR m.replica_of=p.id)"
        " WHERE g.published=1 AND m.status IN ('queued','loading','serving','needs_relocation') AND m.port IS NOT NULL"
        " ORDER BY g.name, m.replica_of IS NOT NULL, m.name").fetchall()
    out, seen = [], set()
    for r in rows:
        names = [r["gw_name"], *json.loads(r["p_aliases"] or "[]"), *json.loads(r["gw_aliases"] or "[]")]
        for n in names:
            if (n, r["id"]) not in seen:
                seen.add((n, r["id"]))
                out.append((n, r))
    return out


def models_in_db(con: sqlite3.Connection) -> bool:
    return (setting(con, "gateway_models_in_db", "0") or "0") == "1"


def _entry(con: sqlite3.Connection, name: str, m: sqlite3.Row, **extra) -> dict:
    return {
        "model_name": name,
        "litellm_params": {"model": f"openai/{m['name']}", "api_base": f"{engine_base(con, m)}/v1",
                           "api_key": "none", "timeout": 1800, "stream_timeout": 600, **extra},
        "model_info": {"id": f"{m['id']}:{name}", "dgx_managed": True},
    }


def desired_entries(con: sqlite3.Connection) -> list[dict]:
    """Имена моделей + маршруты (RT-25): маршрут alias → по deployment на каждую запущенную цель с весом (доля
    трафика внутри группы) и order (1 — основная; 2, 3 — запасные: LiteLLM берёт их, только когда целей с меньшим
    order нет в списке — CP убирает остановленные; с settings gateway_cooldowns=1 ещё и после ошибок, cooldown)."""
    named = model_names(con)
    out = [_entry(con, name, m) for name, m in named]
    by_name: dict[str, list[sqlite3.Row]] = {}
    for name, m in named:
        by_name.setdefault(name, []).append(m)
    for r in con.execute("SELECT alias, targets FROM gateway_route ORDER BY alias"):
        seen = set()
        for tg in json.loads(r["targets"]):
            for m in by_name.get(tg["name"], []):     # цель не запущена — маршрут живёт на остальных
                if m["id"] in seen:
                    continue
                seen.add(m["id"])
                extra = {"weight": tg["weight"]} if tg.get("weight") else {}
                if tg.get("order"):
                    extra["order"] = int(tg["order"])
                out.append(_entry(con, r["alias"], m, **extra))
    return out


def render_config(con: sqlite3.Connection, in_db: bool = False) -> str:
    """Конфиг LiteLLM. JSON — подмножество YAML, LiteLLM читает его через yaml.safe_load.
    in_db — модели живут в БД шлюза (model_list пуст, store_model_in_db), их ведёт sync_models."""
    model_list = [] if in_db else desired_entries(con)
    cooldowns = (setting(con, "gateway_cooldowns", "0") or "0") == "1"
    cfg = {
        "model_list": model_list,
        # как у прототипа
        # callbacks: журнал запросов (requestlog.py); файл dgx_log.py кладёт Gateway рядом с конфигом
        "litellm_settings": {"drop_params": True, "cache": False, "request_timeout": 1800,
                             "callbacks": ["dgx_log.proxy_handler_instance"]},
        # журнал LiteLLM (UI → Logs/Usage): 7 дней, без текстов промптов и ответов — чистит сам LiteLLM раз в сутки
        "general_settings": {"master_key": "os.environ/LITELLM_MASTER_KEY", "disable_spend_logs": False,
                             "store_prompts_in_spend_logs": False, "maximum_spend_logs_retention_period": "7d",
                             **({"store_model_in_db": True} if in_db else {})},
        # cooldown роутера выключен: одна ошибка клиента (404 на embeddings у чат-модели, битый запрос) иначе
        # снимает deployment на 5 с для всех — у модели один deployment, и клиент получает 429 «No deployments
        # available» (gate6_iron contract, 2026-11-10). Запасные цели маршрутов (order 2+) по-прежнему подменяют
        # остановленные модели: CP убирает их deployment из списка. Вернуть: settings gateway_cooldowns=1.
        "router_settings": {"disable_cooldowns": not cooldowns},
    }
    return json.dumps(cfg, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


@dataclass(frozen=True)
class GatewayConfig:
    image: str
    host: str
    port: int
    dir: Path

    @property
    def env_file(self) -> Path:
        return self.dir / "gateway.env"

    @property
    def etc_dir(self) -> Path:
        """Монтируется в контейнер как /etc/dgx-gateway: только несекретные config.yaml и dgx_log.py (0755/0644).
        Образы LiteLLM ≥ 1.11x работают не от root (65532): в data/gateway (0700, там gateway.env и db.env) им не
        зайти, «Config file not found» (2026-12-28). Master key и DATABASE_URL — только через --env-file."""
        return self.dir.parent / "gateway-etc"

    @property
    def config_file(self) -> Path:
        return self.etc_dir / "config.yaml"

    @property
    def callback_file(self) -> Path:
        return self.etc_dir / "dgx_log.py"

    @property
    def log_dir(self) -> Path:
        """JSONL журнала запросов: пишет callback в контейнере (rw), забирает requestlog.RequestLog."""
        return self.dir.parent / "gateway-log"

    def run_args(self) -> list[str]:
        return ["--network", "host", "--memory", "4g", "--restart", "unless-stopped",
                "--env-file", str(self.env_file), "-v", f"{self.etc_dir}:/etc/dgx-gateway:ro",
                "-v", f"{self.log_dir}:/var/log/dgx-gateway", "-e", "DGX_REQUEST_LOG=/var/log/dgx-gateway/requests.jsonl",
                self.image,
                "--config", "/etc/dgx-gateway/config.yaml", "--host", self.host, "--port", str(self.port),
                "--num_workers", "1"]

    def spec_hash(self) -> str:
        """Параметры запуска + содержимое gateway.env: docker restart не перечитывает --env-file, поэтому смена
        ключа или DATABASE_URL должна пересоздать контейнер. В метку попадает только хэш, не значения."""
        h = hashlib.sha256(json.dumps(self.run_args()).encode())
        if self.env_file.exists():
            h.update(self.env_file.read_bytes())
        return h.hexdigest()[:16]


def gateway_config(con: sqlite3.Connection, data_dir: Path) -> GatewayConfig | None:
    """None — шлюз не управляется (DGX_GATEWAY_IMAGE не задан: тесты, dev, стенд без cutover)."""
    image = os.environ.get("DGX_GATEWAY_IMAGE", "").strip()
    if not image:
        return None
    port = int(os.environ.get("DGX_GATEWAY_PORT") or setting(con, "gateway_compat_port", "4000") or 4000)
    return GatewayConfig(image=image, host=os.environ.get("DGX_GATEWAY_HOST", "0.0.0.0"), port=port,  # noqa: S104 — :4000 открыт в LAN (ADR-001 §9)
                         dir=data_dir / "gateway")


CALLBACK_SRC = (Path(__file__).parent / "litellm_dgx_log.py").read_text(encoding="utf-8")


def _put(path: Path, text: str) -> bool:
    """Атомарная запись, если содержимое изменилось → изменилось ли."""
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return False
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.chmod(0o644)     # читает пользователь контейнера (не root); секретов в этих файлах нет
    tmp.replace(path)
    return True


def _sig(e: dict) -> tuple:
    p = e.get("litellm_params") or {}
    return (e.get("model_name"), p.get("model"), p.get("api_base"), p.get("weight"), p.get("order"))


class LiteLLMAdmin:
    """Admin API LiteLLM на localhost (режим моделей в БД)."""

    def __init__(self, port: int, key: str, timeout: float = 10):
        self.base, self.key, self.timeout = f"http://127.0.0.1:{port}", key, timeout

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(self.base + path, method=method,  # noqa: S310 — localhost
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:  # noqa: S310
            return json.loads(r.read() or b"{}")

    def db_models(self) -> list[dict]:
        return [e for e in self._call("GET", "/model/info").get("data", [])
                if (e.get("model_info") or {}).get("db_model")]

    def add(self, e: dict) -> None:
        self._call("POST", "/model/new", e)

    def delete(self, model_id: str) -> None:
        self._call("POST", "/model/delete", {"id": model_id})

    # виртуальные ключи (RT-26): источник правды — БД шлюза, поэтому видны и ключи, заведённые в UI LiteLLM
    def list_keys(self) -> list[dict]:
        out: list[dict] = []
        for page in range(1, 51):
            r = self._call("GET", f"/key/list?return_full_object=true&size=100&page={page}")
            out += [k for k in r.get("keys", []) if isinstance(k, dict)]
            if page >= int(r.get("total_pages") or 1):
                break
        return out

    def generate_key(self, alias: str, models: list[str], metadata: dict) -> dict:
        return self._call("POST", "/key/generate", {"key_alias": alias, "models": models, "metadata": metadata})

    def update_key(self, token: str, **fields) -> dict:
        return self._call("POST", "/key/update", {"key": token, **fields})

    def delete_key(self, token: str) -> None:
        self._call("POST", "/key/delete", {"keys": [token]})


def sync_models(con: sqlite3.Connection, api: LiteLLMAdmin) -> tuple[int, int]:
    """Привести db-модели LiteLLM к реестру: лишние удалить, недостающие добавить. → (добавлено, удалено).
    Удаляет только заведённые CP (model_info.dgx_managed) — модели, добавленные руками в UI LiteLLM, не трогает.
    Совпадающая чужая запись тоже считается «есть»: если LiteLLM потеряет метку, CP не будет плодить дубли."""
    want = {_sig(e): e for e in desired_entries(con)}
    removed, seen = 0, set()
    for e in api.db_models():
        s = _sig(e)
        if s in want and s not in seen:
            seen.add(s)
        elif (e.get("model_info") or {}).get("dgx_managed"):
            api.delete(e["model_info"]["id"])
            removed += 1
    added = 0
    for s, e in want.items():
        if s not in seen:
            api.add(e)
            added += 1
    return added, removed


def env_value(env_file: Path, key: str) -> str:
    """Значение из env-файла шлюза — только в память (master key для admin API), не логировать."""
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


class Gateway(threading.Thread):
    def __init__(self, con: sqlite3.Connection, cfg: GatewayConfig, runner: Runner = _docker, period_s: float = 3.0,
                 admin: Callable[[int, str], LiteLLMAdmin] = LiteLLMAdmin):
        super().__init__(name="gateway", daemon=True)
        self.con, self.cfg, self.run_docker, self.period = con, cfg, runner, period_s
        self.admin = admin
        self.stop_event = threading.Event()
        self.last_error: str | None = None
        cfg.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        cfg.etc_dir.mkdir(parents=True, exist_ok=True)
        cfg.etc_dir.chmod(0o755)
        cfg.log_dir.mkdir(parents=True, exist_ok=True)
        cfg.log_dir.chmod(0o777)     # пользователь контейнера LiteLLM может быть не root; внутри только числа

    def _inspect(self) -> dict | None:
        return inspect(self.run_docker, CONTAINER)

    def _ok(self, args: list[str]) -> None:
        r = self.run_docker(args)
        if r.returncode != 0:
            raise RuntimeError(f"docker {args[0]}: {r.stderr.strip()[:500]}")

    def plan(self) -> str:
        """Что сделал бы tick() с контейнером при этом коде — ничего не меняя (dgx-cp gateway-plan, обновление менеджера)."""
        if not self.cfg.env_file.exists():
            return "blocked"
        c = self._inspect()
        if c is None:
            return "run"
        if (c.get("Config", {}).get("Labels") or {}).get(LABEL) != self.cfg.spec_hash():
            return "recreate"
        in_db = models_in_db(self.con) and bool(env_value(self.cfg.env_file, "DATABASE_URL"))
        same = [p.exists() and p.read_text(encoding="utf-8") == t for p, t in (
            (self.cfg.config_file, render_config(self.con, in_db)), (self.cfg.callback_file, CALLBACK_SRC))]
        return "none" if all(same) else "restart"

    def tick(self) -> str:
        """→ действие: none|run|recreate|restart|start|sync|blocked."""
        if not self.cfg.env_file.exists():
            self.last_error = f"нет {self.cfg.env_file} (LITELLM_MASTER_KEY) — шлюз не запущен"
            return "blocked"
        in_db = models_in_db(self.con)
        warn = None
        if in_db and not env_value(self.cfg.env_file, "DATABASE_URL"):
            in_db, warn = False, "gateway_models_in_db=1, но в gateway.env нет DATABASE_URL — модели в config.yaml"
        text = render_config(self.con, in_db)
        changed = _put(self.cfg.config_file, text)
        changed = _put(self.cfg.callback_file, CALLBACK_SRC) or changed
        c = self._inspect()
        want = self.cfg.spec_hash()
        if c is None:
            action = "run"
        elif (c.get("Config", {}).get("Labels") or {}).get(LABEL) != want:
            self._ok(["rm", "-f", CONTAINER])
            action = "recreate"
        elif changed:
            self._ok(["restart", "-t", "10", CONTAINER])
            action = "restart"
        elif not c.get("State", {}).get("Running"):
            self._ok(["start", CONTAINER])
            action = "start"
        else:
            action = "none"
        if action in ("run", "recreate"):
            self._ok(["run", "-d", "--name", CONTAINER, "--label", f"{LABEL}={want}", "--label", "dgx.managed=gateway",
                      *self.cfg.run_args()])
        if action != "none":
            log.info("gateway %s: %d имён в model_list", action, len(json.loads(text)["model_list"]))
        self.last_error = warn
        if in_db and action == "none":
            # после (ре)старта LiteLLM ещё поднимается — синхронизация на следующем тике, когда он ответит
            try:
                key = env_value(self.cfg.env_file, "LITELLM_MASTER_KEY")
                added, removed = sync_models(self.con, self.admin(self.cfg.port, key))
            except (OSError, ValueError, urllib.error.URLError) as e:
                self.last_error = f"синхронизация моделей шлюза: {str(e)[:200]}"
                return action
            if added or removed:
                log.info("gateway: модели в БД шлюза +%d −%d", added, removed)
                return "sync"
        return action

    def run(self) -> None:
        while True:
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001
                self.last_error = str(e)
                log.exception("gateway reconcile failed")
            if self.stop_event.wait(self.period):
                return
