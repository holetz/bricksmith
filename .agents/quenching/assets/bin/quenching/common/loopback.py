"""The loopback rules every local server shares: which hosts it may bind, and how a failed bind
refuses. `cq portal serve` (and its alias `cq specs serve`) and `cq specs sync serve` read them
from here."""
from __future__ import annotations

import ipaddress


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def bind_refusal(host: str, port: int, exc: Exception) -> dict:
    """The refusal of a server whose bind failed: a busy or forbidden port, or one out of range."""
    return {"code": "sp-serve-bind", "exit": 2, "host": host, "port": port,
            "message": f"cannot listen on {host} port {port}: {getattr(exc, 'strerror', None) or exc}"
                       "; stop what holds it, or pass another --port (0 picks a free one)"}
