"""The client address used for rate limits and audit rows cannot be chosen by the client.

Found on staging, 27 Oct 2026: a login sent with ``X-Forwarded-For: 203.0.113.77``
was logged as 203.0.113.77. Uvicorn, trusting the proxy, takes the first
forwarded entry, which the client controls. Render's edge appends the real peer
last, so the last entry is the trusted one (core/client_ip.py).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Depends, FastAPI, Request
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from core import audit, helpers
from core.client_ip import client_ip
from core.rate_limit import build_rate_limiter
from routes import auth as auth_routes


def _request(forwarded=None, peer="10.0.0.5"):
    headers = {"user-agent": "probe"}
    if forwarded is not None:
        headers["x-forwarded-for"] = forwarded
    return SimpleNamespace(headers=headers, client=SimpleNamespace(host=peer))


@pytest.mark.parametrize("forwarded, expected", [
    (None, "10.0.0.5"),                              # no proxy: the socket peer
    ("75.87.1.1", "75.87.1.1"),                      # the edge's own entry
    ("203.0.113.77, 75.87.1.1", "75.87.1.1"),        # a forged first entry is ignored
    ("1.1.1.1, 2.2.2.2, 75.87.1.1", "75.87.1.1"),
    ("203.0.113.77,   ", "10.0.0.5"),                # empty last entry: fall back, never trust the forgery
])
def test_the_last_forwarded_entry_is_the_client(forwarded, expected):
    assert client_ip(_request(forwarded)) == expected
    assert audit._client_meta(_request(forwarded)) == ("probe", expected)
    assert asyncio.run(helpers._client_meta(_request(forwarded))) == ("probe", expected)
    assert asyncio.run(auth_routes.client_meta(_request(forwarded))) == ("probe", expected)


def test_no_request_has_no_address():
    assert client_ip(None) is None
    assert audit._client_meta(None) == (None, None)


def test_rotating_a_forged_address_does_not_escape_the_auth_limit():
    """Behind uvicorn's proxy-header middleware trusting every proxy (as on
    Render), request.client.host becomes the forged first entry. The limiter
    must still count every request from the same real client together."""
    app = FastAPI()
    limiter = build_rate_limiter("3/minute")

    @app.post("/api/auth/login", dependencies=[Depends(limiter)])
    async def login(request: Request):
        return {"seen_as": request.client.host}

    wrapped = ProxyHeadersMiddleware(app, trusted_hosts="*")

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=wrapped), base_url="http://test") as c:
            codes, seen = [], []
            for n in range(5):
                r = await c.post("/api/auth/login", headers={"X-Forwarded-For": f"203.0.113.{n}, 75.87.1.1"})
                codes.append(r.status_code)
                if r.status_code == 200:
                    seen.append(r.json()["seen_as"])
            return codes, seen
    codes, seen = asyncio.run(run())
    assert seen and seen[0].startswith("203.0.113."), "the test reproduces uvicorn trusting the forged entry"
    assert codes == [200, 200, 200, 429, 429], codes


def test_different_real_clients_keep_separate_limits():
    app = FastAPI()
    limiter = build_rate_limiter("1/minute")

    @app.post("/api/auth/login", dependencies=[Depends(limiter)])
    async def login():
        return {}

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            a = await c.post("/api/auth/login", headers={"X-Forwarded-For": "75.87.1.1"})
            b = await c.post("/api/auth/login", headers={"X-Forwarded-For": "98.0.0.2"})
            a2 = await c.post("/api/auth/login", headers={"X-Forwarded-For": "75.87.1.1"})
            return a.status_code, b.status_code, a2.status_code
    assert asyncio.run(run()) == (200, 200, 429), "one client's limit does not lock out another"
