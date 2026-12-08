"""Public configuration and mailbox-only delivery of recovery credentials."""
from pathlib import Path

import pytest
import yaml

from core.config import ConfigError, app_base_url, auth_rate_limit, validate_config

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
    assert app_base_url(values) == values["PUBLIC_FRONTEND_URL"]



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
