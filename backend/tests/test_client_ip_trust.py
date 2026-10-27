"""The client address used for rate limits and audit rows cannot be chosen by the client.

Found on staging, 27 Oct 2026: a login sent with ``X-Forwarded-For: 203.0.113.77``
was logged as 203.0.113.77. Uvicorn, trusting the proxy, takes the first
forwarded entry, which the client controls. The trusted entry is
``TRUSTED_PROXY_HOPS`` from the right (core/client_ip.py).
"""
from __future__ import annotations

import asyncio
import logging

import httpx
import pytest
from fastapi import Depends, FastAPI, Request
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from core import audit, client_ip as cip, helpers
from core.rate_limit import build_rate_limiter
from routes import auth as auth_routes


@pytest.fixture(autouse=True)
def _one_hop(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    monkeypatch.setattr(cip, "_logged", 0)


@pytest.mark.parametrize("lines, expected", [
    ([], "10.0.0.5"),                                       # no header: the socket peer
    (["75.87.1.1"], "75.87.1.1"),                           # the edge's own entry
    (["203.0.113.77, 75.87.1.1"], "75.87.1.1"),             # a forged first entry is ignored
    (["9.9.9.9", "203.0.113.7, 75.87.1.1"], "75.87.1.1"),   # every header line is read, in order
    (["203.0.113.77,   "], None),                           # empty trusted entry: no forged fallback
    (["not-an-ip"], None),
    (["x" * 500], None),                                    # overlong entry
    (["203.0.113.77, 75.87.1.1:5678"], "75.87.1.1"),        # a port is stripped
    (["2001:db8::9, [2001:db8::1]:443"], "2001:db8::1"),
    (["2001:db8::1"], "2001:db8::1"),
])
def test_the_trusted_entry_is_counted_from_the_right(lines, expected):
    assert cip.from_forwarded(lines, "10.0.0.5") == expected


def test_trusted_proxy_hops_picks_further_from_the_right(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "2")
    assert cip.from_forwarded(["203.0.113.77, 75.87.1.1, 10.1.2.3"], "10.0.0.5") == "75.87.1.1"
    assert cip.from_forwarded(["75.87.1.1"], "10.0.0.5") is None, "fewer entries than hops: unknown"
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "nonsense")
    assert cip.trusted_hops() == 1


def _app():
    app = FastAPI()

    @app.get("/seen")
    async def seen(request: Request):
        return {"client_ip": cip.client_ip(request), "audit": audit._client_meta(request)[1],
                "helpers": (await helpers._client_meta(request))[1],
                "auth": (await auth_routes.client_meta(request))[1], "uvicorn": request.client.host}
    return app


def _stack(app):
    # Production order: uvicorn's proxy handling outermost, then the app's own middleware.
    return ProxyHeadersMiddleware(cip.ClientIpMiddleware(app), trusted_hosts="*")


async def _get(app, path, header_lines):
    headers = [("x-forwarded-for", line) for line in header_lines]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        return await c.get(path, headers=headers)


def test_every_reader_agrees_behind_the_production_middleware_stack():
    r = asyncio.run(_get(_stack(_app()), "/seen", ["203.0.113.77, 75.87.1.1"]))
    body = r.json()
    assert body["uvicorn"] == "203.0.113.77", "reproduces uvicorn trusting the forged entry"
    assert body["client_ip"] == body["audit"] == body["helpers"] == body["auth"] == "75.87.1.1"


def test_an_empty_trusted_entry_never_falls_back_to_the_forged_address():
    body = asyncio.run(_get(_stack(_app()), "/seen", ["203.0.113.77,   "])).json()
    assert body["uvicorn"] == "203.0.113.77"
    assert body["client_ip"] is None and body["audit"] is None and body["auth"] is None


def test_rotating_a_forged_address_does_not_escape_the_auth_limit():
    app = FastAPI()
    limiter = build_rate_limiter("3/minute")

    @app.post("/api/auth/login", dependencies=[Depends(limiter)])
    async def login(request: Request):
        return {"seen_as": request.client.host}

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_stack(app)), base_url="http://test") as c:
            out = []
            for n in range(5):
                r = await c.post("/api/auth/login", headers={"X-Forwarded-For": f"203.0.113.{n}, 75.87.1.1"})
                out.append((r.status_code, r.json().get("seen_as") if r.status_code == 200 else None))
            return out
    out = asyncio.run(run())
    assert out[0][1] == "203.0.113.0", "uvicorn alone would have keyed on the forgery"
    assert [code for code, _ in out] == [200, 200, 200, 429, 429], out


def test_different_real_clients_keep_separate_limits():
    app = FastAPI()
    limiter = build_rate_limiter("1/minute")

    @app.post("/api/auth/login", dependencies=[Depends(limiter)])
    async def login():
        return {}

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_stack(app)), base_url="http://test") as c:
            a = await c.post("/api/auth/login", headers={"X-Forwarded-For": "75.87.1.1"})
            b = await c.post("/api/auth/login", headers={"X-Forwarded-For": "98.0.0.2"})
            a2 = await c.post("/api/auth/login", headers={"X-Forwarded-For": "75.87.1.1"})
            return a.status_code, b.status_code, a2.status_code
    assert asyncio.run(run()) == (200, 200, 429), "one client's limit does not lock out another"


def test_the_chain_shape_is_logged_without_any_address(caplog):
    caplog.set_level(logging.INFO, logger="core.client_ip")
    asyncio.run(_get(_stack(_app()), "/seen", ["203.0.113.77, 75.87.1.1"]))
    lines = [r.getMessage() for r in caplog.records if r.name == "core.client_ip"]
    assert lines == ["forwarded chain shape: lines=1 entries=2 trusted_hops=1 chosen=public"]
    assert not any("75.87" in line or "203.0" in line for line in lines)


def test_without_the_middleware_the_audit_reads_the_peer():
    class Req:
        headers = {"user-agent": "probe"}
        client = type("C", (), {"host": "10.0.0.5"})()
        scope = {"type": "http"}
    assert audit._client_meta(Req()) == ("probe", "10.0.0.5")
    assert audit._client_meta(None) == (None, None)


def test_the_app_installs_the_client_ip_middleware_outermost():
    """Without it, rate limits still recompute the address, but audit rows
    would quietly fall back to uvicorn's forged first entry."""
    import server
    assert server.app.user_middleware[0].cls is cip.ClientIpMiddleware
