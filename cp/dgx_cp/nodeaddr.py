"""Адрес движка модели (второй Spark, 2026-11-13).

Движки слушают адрес своего узла: на узле CP — 127.0.0.1, на втором Spark — его LAN-адрес (агент: DGX_AGENT_BIND).
CP узнаёт адрес из gRPC-соединения агента (node.address) и по нему ходят шлюз, Prometheus, чат и бенчмарк.
"""

from __future__ import annotations

import ipaddress
import sqlite3

LOOPBACK = "127.0.0.1"


def peer_ip(peer: str | None) -> str | None:
    """grpc context.peer() → IP: 'ipv4:192.168.1.40:5123' / 'ipv6:[::ffff:127.0.0.1]:5123' / 'ipv6:[::1]:5123'.
    loopback → 127.0.0.1; иначе None, если не разобрать."""
    if not peer or ":" not in peer:
        return None
    kind, rest = peer.split(":", 1)
    if kind == "ipv4":
        host = rest.rsplit(":", 1)[0]
    elif kind == "ipv6" and rest.startswith("["):
        host = rest[1:rest.index("]")]
    else:
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return LOOPBACK if ip.is_loopback else str(ip)


def _fmt(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def node_host(con: sqlite3.Connection, node_id: str | None) -> str:
    if not node_id:
        return LOOPBACK
    r = con.execute("SELECT address FROM node WHERE id=?", (node_id,)).fetchone()
    return _fmt(r["address"]) if r and r["address"] else LOOPBACK


def engine_base(con: sqlite3.Connection, m) -> str:
    """http://<адрес узла модели>:<порт> — без /v1."""
    return f"http://{node_host(con, m['node_id'])}:{m['port']}"
