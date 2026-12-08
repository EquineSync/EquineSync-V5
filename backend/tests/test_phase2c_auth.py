"""In-process HTTP integration tests for verification, password reset and login."""
import time


def _register(client, role="trainer", password="origPass123"):
    email = f"phase2c_{time.time_ns()}@example.com"
    r = client.post("/api/auth/register", json={
        "email": email, "password": password, "full_name": "Test User", "role": role,
    })
    assert r.status_code == 200, r.text
    return email, r.json()


def test_register_creates_unverified_user_and_session(client, recovery_inbox):
    _, data = _register(client)
    assert data["user"]["email_verified"] is False
    assert "dev_verification_token" not in data
    # auto-login on register is preserved
    assert data.get("token") and data.get("refresh_token")


def test_email_verification_flow(client, recovery_inbox):
    email, data = _register(client)
    tok = recovery_inbox(email, "/verify-email")
    r = client.post("/api/auth/verify-email", json={"token": tok})
    assert r.status_code == 200 and r.json()["ok"] is True
    # reused token is rejected
    r2 = client.post("/api/auth/verify-email", json={"token": tok})
    assert r2.status_code == 400


def test_verify_email_invalid_token(client, recovery_inbox):
    r = client.post("/api/auth/verify-email", json={"token": "bogus-token"})
    assert r.status_code == 400


def test_password_reset_flow(client, recovery_inbox):
    email, _ = _register(client, password="origPass123")
    fp = client.post("/api/auth/forgot-password", json={"email": email})
    assert fp.status_code == 200
    tok = recovery_inbox(email, "/reset-password")
    assert tok
    rp = client.post("/api/auth/reset-password", json={
        "token": tok, "new_password": "newPass456",
    })
    assert rp.status_code == 200 and rp.json()["ok"] is True
    # old password no longer works
    old = client.post("/api/auth/login", json={"email": email, "password": "origPass123"})
    assert old.status_code == 401
    # new password works
    new = client.post("/api/auth/login", json={"email": email, "password": "newPass456"})
    assert new.status_code == 200


def test_reset_with_invalid_token(client, recovery_inbox):
    r = client.post("/api/auth/reset-password", json={
        "token": "bogus", "new_password": "whatever123",
    })
    assert r.status_code == 400


def test_reset_rejects_short_password(client, recovery_inbox):
    email, _ = _register(client)
    assert client.post("/api/auth/forgot-password", json={"email": email}).status_code == 200
    tok = recovery_inbox(email, "/reset-password")
    r = client.post("/api/auth/reset-password", json={"token": tok, "new_password": "short"})
    assert r.status_code == 400


def test_forgot_password_unknown_email_does_not_leak(client, recovery_inbox):
    r = client.post("/api/auth/forgot-password", json={
        "email": f"nonexistent_{time.time_ns()}@example.com",
    })
    assert r.status_code == 200
    # no token issued for a non-existent account
    assert "dev_token" not in r.json()


def test_health_endpoint(client, recovery_inbox):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["database"] == "connected"
    assert body["config"]["jwt_configured"] is True
    # never leaks secret values
    assert "JWT_SECRET" not in r.text and "change-me" not in r.text


def test_existing_user_not_locked_out(client, recovery_inbox):
    # A freshly registered (unverified) user can still log in (enforcement OFF by default).
    email, data = _register(client, password="loginPass123")
    assert data["user"]["email_verified"] is False
    r = client.post("/api/auth/login", json={"email": email, "password": "loginPass123"})
    assert r.status_code == 200
