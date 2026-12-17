"""GET /api/health/ready says whether this service is paired for recovery mail.

A service with no paired frontend withholds verification and password-reset
mail while register and forgot-password answer as usual, so the pairing has to
be readable from outside. One boolean, ``dependencies.recovery_mail_paired``,
beside ``rate_limiting_enabled``: no origin, service ID or other value.

True says the pair is set, not that mail leaves. The mail transport is replaced
in these tests; a service also needs a mail provider key (``mailer_configured``
in the same block) and the provider to accept the message.

The router is driven directly with a dummy database (no server, no MongoDB).
Every state is an environment a deployed service can be started with.
"""
import asyncio
import json
import logging
from unittest.mock import AsyncMock

import pytest

from core.config import _RECOVERY_FRONTENDS, recovery_mail_paired
from routes.system import build_router, dependencies_snapshot

SERVICE = "srv-synthetic-readiness"   # stands in for the ID the host injects; matches no built-in pair
ORIGIN = "https://recovery.example.test"
PAIR_SETTINGS = ("RECOVERY_FRONTEND_ORIGIN", "RECOVERY_FRONTEND_SERVICE_ID", "APP_BASE_URL", "PUBLIC_APP_URL")


class _ReachableDB:
    async def command(self, *args, **kwargs):
        return {"ok": 1}


def _call(path):
    router = build_router(_ReachableDB())
    endpoint = next(route.endpoint for route in router.routes if route.path == path)
    return json.loads(asyncio.run(endpoint()).body)


@pytest.fixture(autouse=True)
def hosted_service_without_a_pair(monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setenv("RENDER_SERVICE_ID", SERVICE)
    for name in PAIR_SETTINGS:
        monkeypatch.delenv(name, raising=False)


def _pair(monkeypatch, service=SERVICE, origin=ORIGIN):
    monkeypatch.setenv("RECOVERY_FRONTEND_SERVICE_ID", service)
    monkeypatch.setenv("RECOVERY_FRONTEND_ORIGIN", origin)


def test_readiness_says_recovery_mail_is_not_paired(caplog):
    with caplog.at_level(logging.WARNING, logger="equinesync.config"):
        deps = _call("/health/ready")["dependencies"]
    assert deps["recovery_mail_paired"] is False
    assert isinstance(deps["rate_limiting_enabled"], bool)   # beside the field the deploy step already reads
    # A probe withholds no mail, so it must not write the line that means one was withheld.
    assert "Recovery email withheld" not in caplog.text


def test_readiness_says_recovery_mail_is_paired_and_exposes_no_value(monkeypatch):
    _pair(monkeypatch)
    body = _call("/health/ready")
    assert body["dependencies"]["recovery_mail_paired"] is True
    text = json.dumps(body)
    for value in (ORIGIN, "recovery.example.test", SERVICE):
        assert value not in text


def test_a_pair_recorded_for_another_service_is_not_paired(monkeypatch):
    _pair(monkeypatch, service="srv-synthetic-other")
    assert _call("/health/ready")["dependencies"]["recovery_mail_paired"] is False


def test_the_field_is_only_in_the_readiness_answer(monkeypatch):
    _pair(monkeypatch)
    health, ready = _call("/health")["dependencies"], _call("/health/ready")["dependencies"]
    # /health keeps the block it has always had; readiness is that block plus this boolean (and the one that
    # test_readiness_input_recovery.py covers).
    assert health == dependencies_snapshot()
    assert {name: value for name, value in ready.items() if name != "input_recovery_configured"} == {
        **health, "recovery_mail_paired": True}


def _states():
    """(name, settings on top of the hosted service above, whether a sender hands mail to the transport)."""
    yield "no-pair", {}, False
    yield "explicit-pair", {"RECOVERY_FRONTEND_SERVICE_ID": SERVICE, "RECOVERY_FRONTEND_ORIGIN": ORIGIN}, True
    yield "pair-for-another-service", {"RECOVERY_FRONTEND_SERVICE_ID": "srv-synthetic-other",
                                       "RECOVERY_FRONTEND_ORIGIN": ORIGIN}, False
    yield "origin-without-service", {"RECOVERY_FRONTEND_ORIGIN": ORIGIN}, False
    yield "base-url-alone", {"APP_BASE_URL": ORIGIN}, False
    for number, (service, origin) in enumerate(sorted(_RECOVERY_FRONTENDS.items())):
        yield f"built-in-pair-{number}", {"RENDER_SERVICE_ID": service, "APP_BASE_URL": origin}, True
        yield f"built-in-service-{number}-other-origin", {"RENDER_SERVICE_ID": service, "APP_BASE_URL": ORIGIN}, False


@pytest.mark.parametrize(("settings", "mail_goes_out"), [state[1:] for state in _states()],
                         ids=[state[0] for state in _states()])
@pytest.mark.parametrize("sender", ["_send_reset_email", "_send_verification_email"])
def test_the_field_is_the_decision_the_senders_make(monkeypatch, settings, mail_goes_out, sender):
    """True exactly when a sender hands a verification or reset mail to the transport (replaced here); false exactly
    when it withholds one. Whether the transport then delivers is not this field's to say."""
    from routes import auth

    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    transport = AsyncMock(return_value={"status": "sent"})
    monkeypatch.setattr(auth, "send_email", transport)
    reported = _call("/health/ready")["dependencies"]["recovery_mail_paired"]
    sent = asyncio.run(getattr(auth, sender)({"email": "owner@example.com"}, "synthetic-proof", 1))
    assert reported is sent is mail_goes_out
    assert recovery_mail_paired() is mail_goes_out
    assert transport.await_count == (1 if mail_goes_out else 0)
