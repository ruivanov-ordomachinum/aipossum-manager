"""dgx-cp: serve | migrate | create-admin | admin-token | verify-package | gateway-plan."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import logging
import os
import socket
import sys
from pathlib import Path

from .config import Settings
from .db import connect, migrate


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    pw = getpass.getpass("Пароль (≥12 символов): ")
    if pw != getpass.getpass("Повторите: "):
        raise SystemExit("пароли не совпадают")
    return pw


def _listen(host: str, port) -> socket.socket:
    host = host.strip("[]")
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, int(port)))
    sock.set_inheritable(True)
    return sock


def _tls_server(app, s, listen: str, what: str = "HTTPS"):
    import uvicorn

    from .pki import host_names, web_cert

    class Sub(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self):
            yield

    log = logging.getLogger("dgx_cp")
    names = host_names() + [n.strip() for n in os.environ.get("DGX_CP_TLS_NAMES", "").split(",") if n.strip()]
    key, cert, new = web_cert(s.data_dir / "pki", list(dict.fromkeys(names)))
    if new:
        log.warning("HTTPS: выпущен новый сертификат дашборда %s (SAN: %s); на ПК в доверенных должен быть корень"
                    " %s — он не меняется при смене адресов", cert, ", ".join(names), cert.parent / "web-ca.pem")
    try:
        sock = _listen(*listen.rsplit(":", 1))
    except OSError as e:
        log.warning("%s listen %s skipped: %s", what, listen, e)
        return None, None
    cfg = uvicorn.Config(app, lifespan="off", proxy_headers=False, ssl_keyfile=str(key), ssl_certfile=str(cert),
                         log_config=None, access_log=False)
    return Sub(cfg), sock


async def _serve_all(server, socks, subs) -> None:
    """Основной сервер (127.0.0.1 + доп. адреса) ведёт lifespan и сигналы; HTTPS дашборда и прокси ComfyUI стартуют
    после startup приложения и останавливаются вместе с основным."""
    main = asyncio.create_task(server.serve(sockets=socks))
    subs = [(srv, sock) for srv, sock in subs if srv is not None]
    if not subs:
        await main
        return
    while not server.started and not main.done():
        await asyncio.sleep(0.05)
    tasks = [] if main.done() else [(srv, asyncio.create_task(srv.serve(sockets=[sock]))) for srv, sock in subs]
    try:
        await main
    finally:
        for srv, _ in tasks:
            srv.should_exit = True
        for _, t in tasks:
            await t


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="dgx-cp")
    sub = p.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("serve", help="запустить CP (за nginx)")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8080)
    sv.add_argument("--log-format", choices=["json", "text"], default=os.environ.get("DGX_LOG_FORMAT", "json"))
    sub.add_parser("migrate", help="применить миграции реестра")
    ca = sub.add_parser("create-admin", help="создать первого администратора")
    ca.add_argument("--username", default="admin")
    ca.add_argument("--password-stdin", action="store_true", help="прочитать пароль одной строкой из stdin")
    ca.add_argument("--if-missing", action="store_true", help="ничего не делать, если активный администратор уже есть")
    sub.add_parser("admin-token", help="токен API на 15 минут для скриптов узла (нужен доступ к каталогу data/)")
    vp = sub.add_parser("verify-package", help="проверить подпись скачанного пакета (рядом нужны .sha256 и .sha256.sig)")
    vp.add_argument("package", type=Path)
    sub.add_parser("gateway-plan", help="тронет ли этот код работающий шлюз: none | restart | recreate | run | off | blocked")
    a = p.parse_args(argv)
    if a.cmd == "verify-package":
        from .relsig import SignatureError, verify_package
        try:
            print(f"OK: подпись верна, sha256 {verify_package(a.package)}")
        except SignatureError as e:
            print(f"FAIL: {e}", file=sys.stderr)
            return 1
        return 0
    s = Settings()

    if a.cmd == "gateway-plan":                      # код новой версии рядом с работающим CP: реестр — только чтение
        import sqlite3

        from .gateway import Gateway, gateway_config
        ro = sqlite3.connect(f"file:{s.db_path}?mode=ro", uri=True)
        ro.row_factory = sqlite3.Row
        gw = gateway_config(ro, s.data_dir)
        print(Gateway(ro, gw).plan() if gw else "off")
        return 0

    if a.cmd == "serve":
        import uvicorn

        from . import logjson
        from .app import create_app
        logjson.setup(a.log_format)
        # access log пишет middleware CP (с trace_id), у uvicorn — выключен; log_config=None — наш формат для всех
        app = create_app(s)
        # proxy_headers=False: X-Forwarded-* разбирает приложение и только от DGX_TRUSTED_PROXIES (webguard)
        cfg = uvicorn.Config(app, host=a.host, port=a.port, proxy_headers=False, log_config=None, access_log=False)
        extra = [x.strip() for x in os.environ.get("DGX_CP_LISTEN_EXTRA", "").split(",") if x.strip()]
        tls = os.environ.get("DGX_CP_TLS_LISTEN", "").strip()
        from .comfy_proxy import comfy_listen, create_comfy_app
        comfy = comfy_listen()
        if not extra and not tls and not comfy:
            uvicorn.Server(cfg).run()
            return 0
        # второй Spark: API (pairing агента) ещё и на адресе прямого линка, например 10.10.10.1:8080.
        # Доп. адрес может отсутствовать (кабель линка не вставлен, DHCP сменил LAN-адрес) — CP всё равно
        # поднимается на основном адресе, пропущенный адрес — в лог
        socks = [_listen(a.host, a.port)]
        for x in extra:
            try:
                socks.append(_listen(*x.rsplit(":", 1)))
            except OSError as e:
                logging.getLogger("dgx_cp").warning("listen %s skipped: %s", x, e)
        server = uvicorn.Server(cfg)
        subs = [_tls_server(app, s, tls) if tls else (None, None),
                # ComfyUI за входом менеджера — свой порт (свой origin), тот же сертификат дашборда
                _tls_server(create_comfy_app(app), s, comfy, "ComfyUI") if comfy else (None, None)]
        # uvicorn ≥ 0.36: setup_event_loop() убран (AttributeError на старте), вместо него get_loop_factory()
        if hasattr(cfg, "get_loop_factory"):
            asyncio.run(_serve_all(server, socks, subs), loop_factory=cfg.get_loop_factory())
        else:
            cfg.setup_event_loop()
            asyncio.run(_serve_all(server, socks, subs))
        return 0

    from .auth import AuthService, load_or_create_key
    from .errors import ApiError
    if a.cmd == "admin-token":                       # рядом с работающим CP: без миграций и без создания ключей
        key = s.keys_dir / "jwt.key"
        if not s.db_path.exists() or not key.exists():
            print(f"нет установки CP в {s.data_dir} (DGX_DATA_DIR)", file=sys.stderr)
            return 1
        try:
            print(AuthService(connect(s.db_path), key.read_bytes(), s.access_ttl_s, s.session_ttl_s).local_admin_token())
        except ApiError as e:
            print(e.message, file=sys.stderr)
            return 1
        return 0

    s.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    con = connect(s.db_path)
    applied = migrate(con, s.migrations_dir)
    if a.cmd == "migrate":
        print(f"applied: {', '.join(applied) or 'нет'}")
        return 0

    svc = AuthService(con, load_or_create_key(s.keys_dir / "jwt.key"), s.access_ttl_s, s.session_ttl_s)
    if a.if_missing and svc.has_admin():
        print("администратор уже есть")
        return 0
    pw = _read_password(a.password_stdin)
    if len(pw) < 12:
        print("пароль короче 12 символов", file=sys.stderr)
        return 2
    try:
        u = svc.create_user(a.username, pw, "admin")
    except ApiError as e:
        print(e.message, file=sys.stderr)
        return 1
    print(f"создан администратор {u['username']} ({u['id']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
