"""The client's address as the platform's edge proxy saw it.

Every proxy hop appends the address it received the connection from to
``X-Forwarded-For``; whatever comes before the trusted hops is whatever the
client sent. Uvicorn's own proxy-header handling picks the FIRST entry once it
trusts the proxy, which lets a client choose its address: on 27 Oct 2026 a
staging login sent with ``X-Forwarded-For: 203.0.113.77`` was logged, and
rate-limited, as 203.0.113.77.

The trusted entry is ``TRUSTED_PROXY_HOPS`` from the right (default 1: the
entry Render's edge appends). ``ClientIpMiddleware`` works it out once per
request, stores it in the request state, and logs the chain's shape (entry
count and the kind of address chosen, never an address) for the first
requests after start, so the hop count can be confirmed on a real deploy.

Use ``client_ip(request)``, never ``request.client.host``, for rate-limit keys
and audit rows. With no header (local runs, tests) the socket peer is used. A
header that is present but whose trusted entry is missing or not an IP gives
None: the forged first entry is never used as a fallback.
"""
from __future__ import annotations

import ipaddress
import logging
import os
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

HEADER = "x-forwarded-for"
STATE_KEY = "client_ip"
MAX_ENTRY = 64
_LOG_SHAPES = 20
_logged = 0

# Cloudflare's published edge ranges, used only to label the chain's shape in
# the diagnostic log, never to decide anything.
_CLOUDFLARE = tuple(ipaddress.ip_network(n) for n in (
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18",
    "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17",
    "162.158.0.0/15", "104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
    "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32", "2405:8100::/32",
    "2a06:98c0::/29", "2c0f:f248::/32"))


def trusted_hops() -> int:
    try:
        hops = int(os.environ.get("TRUSTED_PROXY_HOPS") or 1)
    except ValueError:
        return 1
    return min(max(hops, 1), 5)


def _clean(entry: str) -> Optional[str]:
    value = (entry or "").strip()
    if not value or len(value) > MAX_ENTRY:
        return None
    if value.startswith("[") and "]" in value:      # [2001:db8::1]:443
        value = value[1:value.index("]")]
    elif value.count(":") == 1:                     # 1.2.3.4:5678
        value = value.split(":", 1)[0]
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def from_forwarded(values: Iterable[str], peer: Optional[str]) -> Optional[str]:
    """The trusted address from every ``X-Forwarded-For`` line, in order."""
    lines = [v for v in values if v is not None]
    if not lines:
        return peer
    entries = [part.strip() for line in lines for part in line.split(",")]
    hops = trusted_hops()
    if len(entries) < hops:
        return None
    return _clean(entries[-hops])


def _kind(address: Optional[str]) -> str:
    if address is None:
        return "none"
    ip = ipaddress.ip_address(address)
    if any(ip in net for net in _CLOUDFLARE):
        return "cloudflare"
    if ip.is_loopback:
        return "loopback"
    if ip.is_private:
        return "private"
    return "public"


def client_ip(request: Any) -> Optional[str]:
    if request is None:
        return None
    scope = getattr(request, "scope", None)
    state = scope.get("state") if isinstance(scope, dict) else None
    if isinstance(state, dict) and STATE_KEY in state:
        return state[STATE_KEY]
    headers = getattr(request, "headers", None)
    if headers is not None and hasattr(headers, "getlist"):
        values = headers.getlist(HEADER)
    else:
        one = headers.get(HEADER) if headers is not None else None
        values = [one] if one is not None else []
    client = getattr(request, "client", None)
    return from_forwarded(values, client.host if client else None)


class ClientIpMiddleware:
    """Store the trusted client address in the request state, once."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") in ("http", "websocket"):
            values = [v.decode("latin-1") for k, v in scope.get("headers", []) if k == b"x-forwarded-for"]
            peer = (scope.get("client") or (None,))[0]
            address = from_forwarded(values, peer)
            scope.setdefault("state", {})[STATE_KEY] = address
            global _logged
            if values and _logged < _LOG_SHAPES:
                _logged += 1
                entries = sum(len(v.split(",")) for v in values)
                logger.info("forwarded chain shape: lines=%d entries=%d trusted_hops=%d chosen=%s",
                            len(values), entries, trusted_hops(), _kind(address))
        await self.app(scope, receive, send)
