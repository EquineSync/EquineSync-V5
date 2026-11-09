"""A run-now pass reaches every barn, so it's a platform operator's, and the job's own off switch stops it too (lead, 4 Nov
2026). One barn manager mustn't be able to run a cross-tenant pass, and production's DISABLE_ switches are the off switch.
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from privileged_session_support import establish_privileged_session, proven_verdict
from routes import digests

PATHS = [("/api/admin/digest/run-now", "DISABLE_OWNER_DIGEST", "run_daily_digest_pass"),
         ("/api/admin/weekly-recap/run-now", "DISABLE_OWNER_WEEKLY_RECAP", "run_weekly_recap_pass")]


def as_user(user):
    async def current():
        return dict(user)
    app = FastAPI()
    app.include_router(digests.build_router(db=object(), get_current_user=current), prefix="/api")
    return TestClient(app)


@pytest.fixture
def ran(monkeypatch):
    calls = []

    async def pass_(db, mailer):
        calls.append("ran")
        return {"sent": 0, "skipped": 0}
    for _path, switch, name in PATHS:
        monkeypatch.setattr(digests, name, pass_)
        monkeypatch.delenv(switch, raising=False)
    return calls


@pytest.mark.parametrize("path,switch,name", PATHS)
@pytest.mark.parametrize("user", [{"id": "m", "role": "barn_manager"}, {"id": "a", "role": "admin"},
                                  {"id": "s", "role": "horse_owner", "platform_role": "support_admin", "_privileged_session": proven_verdict()},
                                  {"id": "r", "role": "horse_owner", "platform_role": "read_only_auditor", "_privileged_session": proven_verdict()}])
def test_nobody_but_a_platform_operator_runs_a_pass(ran, path, switch, name, user):
    assert as_user(user).post(path).status_code == 403
    assert ran == []


@pytest.mark.parametrize("path,switch,name", PATHS)
def test_the_role_alone_isnt_a_session(ran, path, switch, name):
    assert as_user({"id": "p", "role": "horse_owner", "platform_role": "platform_admin"}).post(path).status_code == 403
    assert ran == []


@pytest.mark.parametrize("path,switch,name", PATHS)
@pytest.mark.parametrize("role", ["super_admin", "platform_admin"])
def test_a_platform_operator_runs_it_and_the_switch_stops_them(ran, monkeypatch, path, switch, name, role):
    operator = {"id": "p", "role": "horse_owner", "platform_role": role, "_privileged_session": proven_verdict()}
    assert as_user(operator).post(path).status_code == 200
    assert ran == ["ran"]
    monkeypatch.setenv(switch, "true")
    assert as_user(operator).post(path).status_code == 409
    assert ran == ["ran"]


@pytest.mark.parametrize("path,switch,name", PATHS)
def test_through_the_real_app_an_operator_reaches_the_switch(client, isolated_app_database, monkeypatch, path, switch, name):
    # A 409 is past the role and the session, on the real get_current_user, and sends nothing.
    db = isolated_app_database
    db.users.insert_one({"id": "op-1", "email": "op@example.test", "full_name": "Op", "role": "horse_owner", "platform_role": "super_admin",
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    monkeypatch.setenv(switch, "true")
    token = establish_privileged_session(db, "op-1")
    assert client.post(path, headers={"Authorization": f"Bearer {token}"}).status_code == 409


@pytest.mark.parametrize("path,switch,name", PATHS)
def test_a_barn_account_learns_nothing_about_the_switch(ran, monkeypatch, path, switch, name):
    monkeypatch.setenv(switch, "true")
    assert as_user({"id": "m", "role": "barn_manager"}).post(path).status_code == 403


def test_both_routes_are_a_named_gap_in_the_audit_inventory_not_unclassified():
    from core import audit_policy as ap
    for path, _switch, _name in PATHS:
        assert ap.classify("POST", path) == "outside_p01e"


@pytest.mark.parametrize("path,switch,name", PATHS)
def test_a_stale_second_factor_runs_nothing(ran, path, switch, name):
    stale = proven_verdict(step_up=False)
    assert as_user({"id": "p", "role": "horse_owner", "platform_role": "super_admin", "_privileged_session": stale}).post(path).status_code == 403
    assert ran == []


@pytest.mark.parametrize("path,switch,name", PATHS)
def test_a_pass_says_who_ran_it(ran, monkeypatch, path, switch, name):
    recorded = []

    async def record(*, action, **kwargs):
        recorded.append((action, kwargs["user"]["id"]))
    monkeypatch.setattr(digests.audit, "record", record)
    operator = {"id": "p", "role": "horse_owner", "platform_role": "platform_admin", "_privileged_session": proven_verdict()}
    assert as_user(operator).post(path).status_code == 200
    assert recorded and recorded[0][1] == "p" and recorded[0][0].endswith(".pass")

