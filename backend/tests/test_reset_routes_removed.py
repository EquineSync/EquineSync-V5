"""The tenant reset (POST /api/admin/tenant-reset) and the seed route (POST /api/seed) are removed.

Both could clear every barn's setup data. These tests ask the real app as the one caller who used to pass every
gate: a super admin with a proven session and a fresh step-up, holding the barn role admin too, outside production,
with ALLOW_SEED_ROUTE on and the old confirmation words sent."""
from __future__ import annotations

from datetime import timedelta

import pytest

from core.config import is_production
from routes.system import dependencies_snapshot
from test_privileged_session_p01d import _bearer, _code, _counts, _iso, _now, _platform_account, _sid

RESETS = [("/api/admin/tenant-reset", {"confirm": "RESET", "scope": "onboarding"}),
          ("/api/admin/tenant-reset", {"confirm": "RESET", "scope": "all_setup_data"}),
          ("/api/seed", {"confirm": "SEED"})]


@pytest.fixture
def super_admin(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setenv("ALLOW_SEED_ROUTE", "true")
    assert not is_production()
    email, _secret, _codes, sess = _platform_account(client, db, role="super_admin")
    me = db.users.find_one({"email": email})
    db.users.update_one({"id": me["id"]}, {"$set": {"role": "admin"}})
    db.privileged_sessions.update_one({"sid": _sid(sess["token"])}, {"$set": {"step_up_at": _iso(_now())}})
    return _bearer(sess["token"])


@pytest.mark.parametrize("switch", ["", "platform_role_matrix"], ids=["matrix_off", "matrix_on"])
def test_both_resets_answer_not_found_to_a_super_admin_and_clear_nothing(client, isolated_app_database, monkeypatch,
                                                                         super_admin, switch):
    db = isolated_app_database
    monkeypatch.setenv("IDENTITY_FEATURES", switch)
    db.onboarding_progress.insert_one({"id": "op-kept", "user_id": "u-kept", "barn_id": "barn-kept"})
    db.feed_templates.insert_one({"id": "ft-kept", "barn_id": "barn-kept"})
    before = _counts(db)
    for path, body in RESETS:
        r = client.post(path, headers=super_admin, json=body)
        assert r.status_code == 404, (path, body, r.status_code, r.text)
    after = _counts(db)
    changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
    # The audit log may grow, and a session may record that it was used; nothing else moves.
    assert changed <= {"audit_log", "privileged_sessions"}, changed
    assert db.audit_log.count_documents({"action": {"$in": ["admin.tenant_reset", "admin.seed.attempt"]}}) == 0
    # The same session runs a route that needs the step-up, so the 404s are the missing routes and not a refusal.
    ran = client.post("/api/admin/billing/kyc/reminders/run", headers=super_admin, json={})
    assert ran.status_code == 200, ran.text
    db.privileged_sessions.update_many({}, {"$set": {"step_up_at": _iso(_now() - timedelta(minutes=11))}})
    stale = client.post("/api/admin/billing/kyc/reminders/run", headers=super_admin, json={})
    assert stale.status_code == 403 and _code(stale) == "step_up_required", stale.text


def test_no_route_of_any_method_serves_either_path():
    from server import app

    paths = {route.path for route in app.routes}
    assert not {p for p in paths if "tenant-reset" in p or p.rstrip("/").endswith("/seed")}
    assert "/api/admin/barns" in paths  # the app's own routes were read


def test_no_status_line_reports_the_seed_route(client, super_admin):
    r = client.get("/api/admin/portal/settings", headers=super_admin)
    assert r.status_code == 200, r.text
    assert set(r.json()["feature_flags"]) == {"enforce_email_verification", "login_lockout_enabled",
                                              "rate_limit_enabled", "auto_seed_enabled"}
    assert "seed_route_enabled" not in dependencies_snapshot({"ALLOW_SEED_ROUTE": "true"})
    health = client.get("/api/health").json()["dependencies"]
    assert "auto_seed_enabled" in health and "seed_route_enabled" not in health
