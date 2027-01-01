"""dgx-cp: serve | migrate | create-admin | admin-token | verify-package | gateway-plan
| backup-key | backup-open."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import logging
import os
import socket
import ssl
import sys
from pathlib import Path

from .config import Settings
from .db import connect, migrate


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    pw = getpass.getpass("Password (at least 12 characters): ")
    if pw != getpass.getpass("Repeat it: "):
        raise SystemExit("the passwords do not match")
    return pw


def _backup_open(archive: Path, out: Path, key_file: Path | None) -> int:
    from .age import AgeError, decrypt
    text = key_file.read_text(encoding="utf-8") if key_file else getpass.getpass("Secret key AGE-SECRET-KEY-1…: ")
    # в файле age-keygen рядом с ключом — строки-комментарии
    key = next((x.strip() for x in text.splitlines() if x.strip() and not x.startswith("#")), "")
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as dst, archive.open("rb") as src:
            decrypt(src, dst, key)
    except (AgeError, OSError) as e:
        out.unlink(missing_ok=True)
        print(f"FAIL: {archive.name}: {e}", file=sys.stderr)
        return 1
    return 0


def _backup_key(s: Settings, action: str, recipient: str) -> int:
    from .age import AgeError, check_recipient, new_identity
    from .backup import encrypt_existing
    from .db import setting, tx
    if not s.db_path.exists():
        print(f"no manager installation in {s.data_dir} (DGX_DATA_DIR)", file=sys.stderr)
        return 1
    con = connect(s.db_path)
    if action == "show":
        now = setting(con, "backup_recipient", "")
        print(f"backups are encrypted with key {now}" if now else
              "backups are not encrypted; turn it on with: dgx-cp backup-key new")
        return 0
    secret, before = "", setting(con, "backup_recipient", "")
    try:
        if action == "new":
            secret, recipient = new_identity()
        elif action == "set":
            recipient = check_recipient(recipient)
    except AgeError as e:
        print(e, file=sys.stderr)
        return 1
    with tx(con):
        if action == "off":
            con.execute("DELETE FROM settings WHERE key='backup_recipient'")
        else:
            con.execute("INSERT INTO settings (key, value) VALUES ('backup_recipient', ?)"
                        " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (recipient,))
    if action == "off":
        print("new backups are not encrypted; the earlier ones (.age) still need the earlier key")
        return 0
    if secret:
        print("Secret key: save it in your password manager now. This machine does not keep it, "
              "and backups cannot be opened without it:\n")
        print(f"  {secret}\n", flush=True)
    print(f"Public key: {recipient}\nEarlier backups encrypted: {encrypt_existing(s.data_dir, recipient)}."
          " New ones are encrypted from now on, no need to restart the manager.")
    if before and before != recipient:
        print("Backups encrypted earlier open only with the earlier secret key, so do not throw it away.")
    return 0


def _listen(host: str, port) -> socket.socket:
    host = host.strip("[]")
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, int(port)))
    sock.set_inheritable(True)
    return sock


def _tls_server(app, s, listen: str, what: str = "HTTPS"):
    import uvicorn

    from .pki import host_names, not_covered, web_cert

    class Sub(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self):
            yield

    log = logging.getLogger("dgx_cp")
    own = [os.environ.get(x, "").strip() for x in ("DGX_CP_TLS_CERT", "DGX_CP_TLS_KEY")]
    if any(own):
        # свой сертификат: корень дашборда не нужен и не создаётся. Не читается — HTTPS не включаем: молча
        # подставить самоподписанный хуже, а вход через туннель на 127.0.0.1 работает
        try:
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(*own, password=lambda: "")
        except (OSError, ValueError) as e:
            log.error("%s не включён: сертификат DGX_CP_TLS_CERT=%s с ключом DGX_CP_TLS_KEY=%s не читается: %s", what, *own, e)
            return None, None
        return _tls_listen(Sub, app, own[1], own[0], listen, what)
    names = host_names() + [n.strip() for n in os.environ.get("DGX_CP_TLS_NAMES", "").split(",") if n.strip()]
    key, cert, new = web_cert(s.data_dir / "pki", list(dict.fromkeys(names)))
    if new:
        log.warning("HTTPS: выпущен новый сертификат дашборда %s (SAN: %s); на ПК в доверенных должен быть корень %s",
                    cert, ", ".join(names), cert.parent / "web-ca.pem")
    if far := not_covered(cert.parent, names):
        log.warning("HTTPS: корень дашборда не действует на %s (узел в другой сети?) — браузер не примет эти"
                    " адреса. Новый корень: удалите %s/web-ca.* и перезапустите менеджер, затем импортируйте web-ca.pem на ПК",
                    ", ".join(far), cert.parent)
    return _tls_listen(Sub, app, key, cert, listen, what)


def _tls_listen(server, app, key, cert, listen: str, what: str):
    import uvicorn
    try:
        sock = _listen(*listen.rsplit(":", 1))
    except OSError as e:
        logging.getLogger("dgx_cp").warning("%s listen %s skipped: %s", what, listen, e)
        return None, None
    cfg = uvicorn.Config(app, lifespan="off", proxy_headers=False, ssl_keyfile=str(key), ssl_certfile=str(cert),
                         log_config=None, access_log=False)
    return server(cfg), sock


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
    sv = sub.add_parser("serve", help="run the manager")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8080)
    sv.add_argument("--log-format", choices=["json", "text"], default=os.environ.get("DGX_LOG_FORMAT", "json"))
    sub.add_parser("migrate", help="apply database migrations")
    ca = sub.add_parser("create-admin", help="create the first administrator")
    ca.add_argument("--username", default="admin")
    ca.add_argument("--password-stdin", action="store_true", help="read the password as one line from stdin")
    ca.add_argument("--if-missing", action="store_true", help="do nothing if an active administrator exists")
    sub.add_parser("admin-token", help="15-minute API token for scripts on this machine (needs access to data/)")
    vp = sub.add_parser("verify-package", help="check the signature of a package (needs .sha256 and .sha256.sig next to it)")
    vp.add_argument("package", type=Path)
    sub.add_parser("gateway-plan", help="effect of this version on the gateway: none | restart | recreate | run | off | blocked")
    bk = sub.add_parser("backup-key", help="backup encryption: show | new | set age1… | off")
    bk.add_argument("action", choices=["show", "new", "set", "off"])
    bk.add_argument("recipient", nargs="?", default="", help="public key age1… (for set; your own from age-keygen on your PC)")
    bo = sub.add_parser("backup-open", help="decrypt a backup (.age)")
    bo.add_argument("archive", type=Path)
    bo.add_argument("out", type=Path)
    bo.add_argument("--key", type=Path, help="file with the secret key; without it you are asked for the key")
    a = p.parse_args(argv)
    if a.cmd == "verify-package":
        from .relsig import SignatureError, verify_package
        try:
            print(f"OK: signature is valid, sha256 {verify_package(a.package)}")
        except SignatureError as e:
            print(f"FAIL: {e}", file=sys.stderr)
            return 1
        return 0
    if a.cmd == "backup-open":
        return _backup_open(a.archive, a.out, a.key)
    s = Settings()
    if a.cmd == "backup-key":
        return _backup_key(s, a.action, a.recipient)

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
            print(f"no manager installation in {s.data_dir} (DGX_DATA_DIR)", file=sys.stderr)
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
        print(f"applied: {', '.join(applied) or 'none'}")
        return 0

    svc = AuthService(con, load_or_create_key(s.keys_dir / "jwt.key"), s.access_ttl_s, s.session_ttl_s)
    if a.if_missing and svc.has_admin():
        print("an administrator already exists")
        return 0
    pw = _read_password(a.password_stdin)
    if len(pw) < 12:
        print("the password is shorter than 12 characters", file=sys.stderr)
        return 2
    try:
        u = svc.create_user(a.username, pw, "admin")
    except ApiError as e:
        print(e.message, file=sys.stderr)
        return 1
    print(f"administrator created: {u['username']} ({u['id']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
