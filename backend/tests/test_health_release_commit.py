"""FF-44-R001: /api/health/ready names the commit the process runs, so a
deploy can be checked against the merge it was meant to ship. Only a
commit-shaped value is echoed; /api/health stays byte-compatible. Unit tests
drive the router directly with a dummy DB (no server, no MongoDB)."""
import asyncio
import json

import pytest

from routes.system import build_router

_HEALTH_KEYS = {"status", "service", "version", "database", "config", "dependencies"}


class _DummyDB:
    async def command(self, *a, **k):
        raise RuntimeError("db down")


def _call(path):
    router = build_router(_DummyDB())
    endpoint = next(r.endpoint for r in router.routes if r.path == path)
    return json.loads(asyncio.run(endpoint()).body)


@pytest.fixture(autouse=True)
def _no_release(monkeypatch):
    for name in ("RENDER_GIT_COMMIT", "SENTRY_RELEASE", "STRIPE_API_KEY"):
        monkeypatch.delenv(name, raising=False)


SHA_A = "4ee937dd0a1b2c3d4e5f60718293a4b5c6d7e8f9"
SHA_B = "2b57d1260a1b2c3d4e5f60718293a4b5c6d7e8f9"


def test_readiness_names_the_render_commit(monkeypatch):
    monkeypatch.setenv("RENDER_GIT_COMMIT", "  " + SHA_A.upper() + "\n")
    monkeypatch.setenv("SENTRY_RELEASE", SHA_B)
    assert _call("/health/ready")["release"] == {
        "commit": SHA_A, "source": "RENDER_GIT_COMMIT"}


def test_the_sentry_release_is_the_fallback(monkeypatch):
    monkeypatch.setenv("SENTRY_RELEASE", SHA_B)
    assert _call("/health/ready")["release"] == {"commit": SHA_B, "source": "SENTRY_RELEASE"}


@pytest.mark.parametrize("value", ["mongodb+srv://user:secret@cluster.example/db", "release-2026-10-27-candidate",
                                   "2b57d126", "20261027", "g" * 40, "a" * 41])
def test_a_value_that_is_not_a_commit_is_never_echoed(monkeypatch, value):
    monkeypatch.setenv("RENDER_GIT_COMMIT", value)
    body = _call("/health/ready")
    assert body["release"] == {"commit": None, "source": "RENDER_GIT_COMMIT", "unrecognised": True}
    assert value not in json.dumps(body)


def test_an_unrecognised_render_value_does_not_fall_back(monkeypatch):
    monkeypatch.setenv("RENDER_GIT_COMMIT", "not-a-commit-value")
    monkeypatch.setenv("SENTRY_RELEASE", SHA_B)
    body = _call("/health/ready")
    assert body["release"] == {"commit": None, "source": "RENDER_GIT_COMMIT", "unrecognised": True}
    assert SHA_B not in json.dumps(body)


def test_no_release_variable_reports_none():
    assert _call("/health/ready")["release"] == {"commit": None, "source": None}


def test_health_stays_byte_compatible(monkeypatch):
    monkeypatch.setenv("RENDER_GIT_COMMIT", SHA_A)
    assert set(_call("/health").keys()) == _HEALTH_KEYS
