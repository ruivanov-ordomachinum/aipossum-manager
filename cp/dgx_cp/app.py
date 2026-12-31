"""Сборка FastAPI-приложения CP (ADR-001)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import __version__, errors
from .agent_channel import Hub, StatusMonitor, start_server
from .agentbin import AgentBinary
from .alerts import AlertWatcher
from .auth import AuthService, LoginLimiter, load_or_create_key
from .backup import Backup
from .bench.runner import BenchRunner
from .commands import Dispatcher
from .config import Settings
from .db import close as close_db
from .db import connect, migrate
from .envimage import ImageLinks
from .gateway import Gateway, gateway_config
from .hf import Cipher
from .logjson import TraceMiddleware
from .metrics import Prometheus, prometheus_config, start_exporter
from .pki import CertificateAuthority
from .relocation import Relocator
from .requestlog import RequestLog
from .routes import (
    access_keys,
    alerts,
    auth,
    bench,
    cluster,
    engines,
    gateway,
    gateway_proxy,
    hf,
    models,
    network,
    nodes,
    operations,
    requests,
    streams,
    system,
    ui,
    updates,
    users,
    weights,
)
from .routes.models import request_stop, start_model
from .selfupdate import SelfUpdate
from .thermal import ThermalPolicy
from .updates import UpdateChecker
from .webguard import OriginGuard, trust_proxies

API_PREFIX = "/api/v1"
log = logging.getLogger("dgx_cp.app")


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    con = connect(s.db_path)
    migrate(con, s.migrations_dir)
    from .routes.nodes import purge_revoked_nodes
    purge_revoked_nodes(con)

    # openapi.yaml в корне репозитория — канон контракта; встроенную схему FastAPI не публикуем.
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        monitor = StatusMonitor(con, s.status_period_s, app.state.hub.telemetry)
        monitor.start()
        server = svc = None
        if s.grpc_listen:
            server, app.state.grpc_port, svc = start_server(con, app.state.ca, app.state.hub, s, s.grpc_listen,
                                                       app.state.dispatcher, app.state.agent_binary)
        gw_cfg = gateway_config(con, s.data_dir)
        gw = Gateway(con, gw_cfg) if gw_cfg else None
        if gw:
            gw.start()
        app.state.gateway = gw
        reqlog = RequestLog(con, gw_cfg.log_dir) if gw_cfg else None
        if reqlog:
            reqlog.start()
        exporter = start_exporter(con, app.state.hub, s.metrics_listen) if s.metrics_listen else None
        pr_cfg = prometheus_config(s.data_dir, s.metrics_listen)
        prom = Prometheus(pr_cfg, con) if pr_cfg else None
        if prom:
            prom.start()
        app.state.prometheus = prom
        backup = Backup(con, s.data_dir) if s.backups else None
        if backup:
            backup.start()
        app.state.backup = backup
        thermal = ThermalPolicy(con, app.state.hub.telemetry,
                                lambda mid, nid, why: request_stop(con, app.state.dispatcher, mid, nid, why))
        thermal.start()
        app.state.thermal = thermal
        app.state.dispatcher.thermal = thermal
        relocator = Relocator(con, lambda m, why: start_model(app.state, m, None, why))
        relocator.start()
        app.state.relocator = relocator
        watcher = AlertWatcher(con, s.prometheus_url) if s.prometheus_url else None
        if watcher:
            watcher.start()
        app.state.updates.start()
        try:
            yield
        finally:
            app.state.bench.shutdown()                     # первым: прогон держит docker-процессы и не должен держать стоп CP
            monitor.stop_event.set()
            app.state.updates.stop_event.set()
            app.state.self_update.close()
            if gw:
                gw.stop_event.set()
                gw.join(timeout=10)
            if backup:
                backup.stop_event.set()
                backup.join(timeout=30)
            relocator.stop_event.set()
            relocator.join(timeout=5)
            thermal.stop_event.set()
            thermal.join(timeout=5)
            if reqlog:
                reqlog.stop_event.set()
                reqlog.join(timeout=5)
            if watcher:
                watcher.stop_event.set()
                watcher.join(timeout=5)
            if prom:
                prom.stop_event.set()
                prom.join(timeout=10)
            if exporter:
                exporter.shutdown()
            if server:
                server.stop(grace=2).wait()
            if svc and not svc.wait_idle(10):
                log.warning("обработчики gRPC не завершились за 10 с")
            monitor.join(timeout=5)
            app.state.updates.join(timeout=12)             # запрос к GitHub — не дольше 10 с
            close_db(con)

    app = FastAPI(title="AIPossum Manager CP", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = s
    app.state.db = con
    app.state.auth = AuthService(con, load_or_create_key(s.keys_dir / "jwt.key"), s.access_ttl_s, s.session_ttl_s)
    app.state.login_limiter = LoginLimiter(s.login_max_failures, s.login_window_s)
    app.state.pair_limiter = LoginLimiter(10, s.login_window_s)
    app.state.ca = CertificateAuthority(s.pki_dir)
    app.state.cipher = Cipher(load_or_create_key(s.keys_dir / "secrets.key"))
    app.state.hub = Hub()
    app.state.dispatcher = Dispatcher(con, app.state.hub)
    app.state.dispatcher.image_links = ImageLinks()
    app.state.agent_binary = AgentBinary(s.data_dir.parent / "agent" / "dist" / "dgx-agent")
    app.state.dispatcher.cipher = app.state.cipher
    app.state.grpc_port = None
    app.state.gateway = None
    app.state.bench = BenchRunner(con, s.data_dir)
    app.state.updates = UpdateChecker(con)
    app.state.self_update = SelfUpdate(con, s.data_dir)
    errors.install(app)
    app.add_middleware(OriginGuard, prefix=API_PREFIX)
    app.add_middleware(TraceMiddleware)
    trust_proxies(app, s.trusted_proxies)                 # последним — самый внешний: адрес клиента нужен всем

    app.include_router(system.router)                      # /healthz, /readyz для healthcheck
    for r in (system.router, system.about_router, auth.router, users.router, nodes.router, network.router, operations.router,
              engines.router, models.router, gateway.router, alerts.router, cluster.router, hf.router, weights.router,
              bench.router, requests.router, streams.router, access_keys.router, updates.router):
        app.include_router(r, prefix=API_PREFIX)
    app.include_router(gateway_proxy.router)              # /gateway/v1 → LiteLLM (RT-27), до SPA
    ui.mount(app, s.ui_dir)                                # последним: catch-all SPA

    return app
