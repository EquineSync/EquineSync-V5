"""Public configuration and mailbox-only delivery of recovery credentials."""
import asyncio
import logging
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml

from core.config import ConfigError, auth_rate_limit, validate_config

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("filename", ["auth.py", "student_guardians.py"])
def test_routes_do_not_export_debug_credentials(filename):
    source = (ROOT / "backend" / "routes" / filename).read_text()
    for field in ("dev_token", "dev_verification_token"):
        if f'"{field}"' in source:
            pytest.fail(f"{filename} still references a debug proof response field")


def test_public_blueprint_throttles_auth():
    service = yaml.safe_load((ROOT / "render.yaml").read_text())["services"][0]
    values = {v["key"]: v.get("value") for v in service["envVars"]}
    assert values["RATE_LIMIT_ENABLED"] == "true"
    assert values["AUTH_RATE_LIMIT"] == "5/minute"
    assert values["AUTH_RECOVERY_CLIENT_LIMIT"] == "300/hour"
    assert values["AUTH_RECOVERY_CLIENT_BURST"] == "10/minute"
    assert values["AUTH_RECOVERY_ADDRESS_CAP"] == "20/hour"
    assert values.get("APP_BASE_URL") is None



# The pairs in core.config._RECOVERY_FRONTENDS, as V5_PRODUCTION_CUTOVER_PLAN section 1 records them: the
# main-branch web origin pairs the Gate D API. The rehearsal API that build was first pointed at (section 4.7,
# 17 Sep 2026) is paired with no origin.
PRODUCTION = ("srv-d8uc4eraml3c73dd2mng", "https://www.equine-sync.com")
GATE_D = ("srv-dac5ttp5efls73flnsgg", "https://equine-sync-v5-git-main-equine-sync.vercel.app")
FORMER_STAGING = "srv-d9ls2fe417fc73dgpri0"


@pytest.mark.parametrize("sender,field,path", [
    ("_send_reset_email", "reset_url", "/reset-password"),
    ("_send_verification_email", "verify_url", "/verify-email"),
])
@pytest.mark.parametrize("service,base,should_send", [
    (*PRODUCTION, True),
    (*GATE_D, True),
    (PRODUCTION[0], GATE_D[1], False),
    (GATE_D[0], PRODUCTION[1], False),
    (FORMER_STAGING, PRODUCTION[1], False),
    (FORMER_STAGING, GATE_D[1], False),
    (FORMER_STAGING, "", False),
    (GATE_D[0], "", False),
    (PRODUCTION[0], "", False),
    (PRODUCTION[0], "http://www.equine-sync.com", False),
    ("", PRODUCTION[1], False),
])
def test_render_recovery_mail_requires_paired_frontend(monkeypatch, sender, field, path, service, base, should_send):
    from routes import auth

    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setenv("RENDER_SERVICE_ID", service)
    monkeypatch.setenv("APP_BASE_URL", base)
    monkeypatch.delenv("PUBLIC_APP_URL", raising=False)
    transport = AsyncMock(return_value={"status": "sent"})
    monkeypatch.setattr(auth, "send_email", transport)
    result = asyncio.run(getattr(auth, sender)({"email": "owner@example.com"}, "synthetic-proof", 1))
    assert result is should_send
    if should_send:
        transport.assert_awaited_once()
        assert transport.await_args.kwargs["variables"][field] == f"{base}{path}?token=synthetic-proof"
    else:
        transport.assert_not_awaited()


@pytest.mark.parametrize("attested_service,origin,expected", [
    ("srv-synthetic", "https://recovery.example.test", "https://recovery.example.test"),
    ("srv-other", "https://recovery.example.test", ""),
    ("", "https://recovery.example.test", ""),
    ("srv-synthetic", "", ""),
    ("srv-synthetic", PRODUCTION[1], ""),
    ("srv-synthetic", "https://app.equine-sync.com", ""),
    ("srv-synthetic", "https://equine-sync-v5.vercel.app", ""),
    ("srv-synthetic", GATE_D[1], ""),
    ("srv-synthetic", "http://recovery.example.test", ""),
    ("srv-synthetic", "https://recovery.example.test/path", ""),
    ("srv-synthetic", "https://recovery.example.test?next=elsewhere", ""),
    ("srv-synthetic", "https://user@recovery.example.test", ""),
    ("srv-synthetic", "https://www.equine-sync.com.", ""),
])
def test_explicit_recovery_pairing_is_scoped_to_issuing_service(monkeypatch, attested_service, origin, expected):
    from routes import auth

    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setenv("RENDER_SERVICE_ID", "srv-synthetic")
    monkeypatch.setenv("APP_BASE_URL", PRODUCTION[1])
    monkeypatch.setenv("RECOVERY_FRONTEND_SERVICE_ID", attested_service)
    monkeypatch.setenv("RECOVERY_FRONTEND_ORIGIN", origin)
    transport = AsyncMock(return_value={"status": "sent"})
    monkeypatch.setattr(auth, "send_email", transport)
    result = asyncio.run(auth._send_reset_email({"email": "user@example.com"}, "synthetic-proof", 1))
    assert result is bool(expected)
    if expected:
        assert transport.await_args.kwargs["variables"]["reset_url"] == f"{expected}/reset-password?token=synthetic-proof"
    else:
        transport.assert_not_awaited()


@pytest.mark.parametrize("service,expected", [(GATE_D[0], True), (FORMER_STAGING, False)])
@pytest.mark.parametrize("explicit", [False, True])
def test_main_branch_recovery_origin_belongs_to_gate_d(service, expected, explicit):
    """One origin pairs one service. The main-branch web build's origin pairs the Gate D API, whether the service
    names it as its base URL or records the pair explicitly; the rehearsal API claiming it either way is refused."""
    from core.config import recovery_mail_paired

    env = {"RENDER": "true", "RENDER_SERVICE_ID": service}
    if explicit:
        env.update(RECOVERY_FRONTEND_SERVICE_ID=service, RECOVERY_FRONTEND_ORIGIN=GATE_D[1])
    else:
        env["APP_BASE_URL"] = GATE_D[1]
    assert recovery_mail_paired(env) is expected


@pytest.mark.parametrize("template", ["verify_email", "password_reset"])
@pytest.mark.parametrize("case,expected", [
    ("missing_provider", "dev_logged"),
    ("transport_exception", "error"),
    ("ambiguous_transport_exception", "unknown"),
])
def test_real_recovery_mailer_redacts_proofs(monkeypatch, caplog, template, case, expected):
    import mailer
    import resend

    sentinel = "synthetic-proof-for-mailer-redaction"
    link = f"https://inbox.example.test/recovery?token={sentinel}"
    attempts = []

    def fake_transport(message):
        attempts.append(sentinel in message["html"])
        raise RuntimeError(link)

    monkeypatch.setattr(resend.Emails, "send", fake_transport)
    monkeypatch.setattr(resend, "api_key", "")
    monkeypatch.setenv("RESEND_API_KEY", "" if case == "missing_provider" else "synthetic-test-key")
    with caplog.at_level(logging.DEBUG):
        result = asyncio.run(mailer.send(
            to="mailbox@example.com", subject="Recovery", template=template, base="_base_auth",
            variables={"verify_url": link, "verify_url_html": link, "reset_url": link,
                       "full_name": "Synthetic", "ttl_label": "1 hour"},
            preserve_ambiguity=case == "ambiguous_transport_exception",
        ))
    assert attempts == ([] if case == "missing_provider" else [True])
    assert result["status"] == expected
    assert sentinel not in repr(result)
    assert sentinel not in caplog.text
    assert "mailbox@example.com" not in caplog.text


@pytest.mark.parametrize("mode", ["prod", "production", "development", "staging", "test", None])
def test_render_cannot_disable_auth_limits(mode):
    env = {"RENDER": "true", "MONGO_URL": "mongodb://localhost", "DB_NAME": "codex_config",
           "JWT_SECRET": "a-synthetic-example-key-with-sufficient-length", "CORS_ORIGINS": "https://example.com",
           "RATE_LIMIT_ENABLED": "false"}
    if mode:
        env["APP_ENV"] = mode
    assert auth_rate_limit(env) == "5/minute"
    with pytest.raises(ConfigError, match="RATE_LIMIT_ENABLED"):
        validate_config(env)


@pytest.mark.parametrize("route", ["register", "signup"])
@pytest.mark.parametrize("enforced", [False, True])
def test_registration_delivers_proof_only_to_inbox(client, recovery_inbox, monkeypatch, caplog, route, enforced):
    from _signup_fixtures import signup_fields

    monkeypatch.setenv("ENFORCE_EMAIL_VERIFICATION", str(enforced))
    email = "recovery-contract@example.com"
    payload = {"email": email, "password": "SyntheticPass123", "full_name": "Synthetic Owner", "role": "horse_owner"}
    if route == "signup":
        payload.update(signup_fields("horse_owner"))
    response = client.post(f"/api/auth/{route}", json=payload)
    assert response.status_code == 200
    proof = recovery_inbox(email, "/verify-email")
    if any(proof in output for output in (response.text, str(response.headers), caplog.text)):
        pytest.fail("Verification proof left the synthetic inbox")
    body = response.json()
    assert bool(body.get("token") and body.get("refresh_token")) is (not enforced)


@pytest.mark.parametrize("action,link", [("forgot-password", "/reset-password"), ("resend-verification", "/verify-email")])
def test_recovery_responses_match_and_proof_stays_in_mail(client, recovery_inbox, caplog, action, link):
    email = "recovery-contract@example.com"
    assert client.post("/api/auth/register", json={
        "email": email, "password": "SyntheticPass123", "full_name": "Synthetic Owner",
    }).status_code == 200
    known = client.post(f"/api/auth/{action}", json={"email": email})
    unknown = client.post(f"/api/auth/{action}", json={"email": "absent@example.com"})
    proof = recovery_inbox(email, link)
    if any(proof in output for output in (known.text, str(known.headers), caplog.text)):
        pytest.fail("Recovery proof left the synthetic inbox")
    assert known.status_code == unknown.status_code == 200
    assert known.json() == unknown.json()
