"""The client's address as the platform's edge proxy saw it.

Render's edge proxy appends the address it received the connection from to
``X-Forwarded-For``, so the LAST entry is the one a client cannot forge; any
earlier entries are whatever the client itself sent. Uvicorn's own proxy-header
handling picks the first entry once it trusts the proxy, which lets a client
choose its address: on 27 Oct 2026 a staging login sent with
``X-Forwarded-For: 203.0.113.77`` was logged, and rate-limited, as 203.0.113.77.

Use this, never ``request.client.host``, for rate-limit keys and audit rows.
With no header (local runs, tests) the socket peer is used. ``core/audit.py``
inlines the same rule because two test harnesses load it with a fixed import
allowlist.
"""
from __future__ import annotations

from typing import Any, Optional


def client_ip(request: Any) -> Optional[str]:
    if request is None:
        return None
    headers = getattr(request, "headers", None)
    forwarded = headers.get("x-forwarded-for") if headers is not None else None
    if forwarded:
        last = forwarded.rsplit(",", 1)[-1].strip()
        if last:
            return last
    client = getattr(request, "client", None)
    return client.host if client else None
