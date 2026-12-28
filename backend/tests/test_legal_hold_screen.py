"""FF-43-R003 PR 2: the portal's legal hold screen, behind IDENTITY_FEATURES=legal_hold_screen.

The hold routes answer as before either way. With the switch on, the list also says what its reader may do on the
screen, as the place and lift routes decide it (super_admin only, with step-up): every role that reads holds gets the
list; only a super admin is offered place and lift.
"""
from __future__ import annotations

import uuid

import pytest

from core import privileged_session, retention
from core.auth import create_token

ROLES = ("super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor")


@pytest.fixture
def admins(isolated_app_database, monkeypatch):
    monkeypatch.setattr(privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(privileged_session, "touch_activity", lambda user, db=None: None)
    monkeypatch.setattr(privileged_session, "enforce_step_up", lambda user, now=None: {"ok": True})
    headers = {}
    for role in ROLES:
        uid = f"hold-{role}-{uuid.uuid4().hex[:6]}"
        isolated_app_database.users.insert_one({"id": uid, "role": "admin", "platform_role": role,
                                                "email": uid + "@example.invalid", "full_name": role,
                                                "account_status": "active", "role_status": "active"})
        headers[role] = {"Authorization": "Bearer " + create_token(uid, "admin", None)}
    return headers


def _switch(monkeypatch, on):
    monkeypatch.setenv("IDENTITY_FEATURES", retention.HOLD_SCREEN_FEATURE if on else "")


def test_the_switch_is_its_own_token():
    assert retention.hold_screen_enabled({"IDENTITY_FEATURES": "audit_context, legal_hold_screen"}) is True
    assert retention.hold_screen_enabled({"IDENTITY_FEATURES": "audit_context"}) is False
    assert retention.hold_screen_enabled({}) is False


def test_with_the_switch_off_the_list_answers_as_before(client, admins, monkeypatch):
    _switch(monkeypatch, False)
    for role in ROLES:
        r = client.get("/api/admin/retention/legal-holds", headers=admins[role])
        assert r.status_code == 200 and set(r.json()) == {"holds"}, (role, r.text)


@pytest.mark.parametrize("role", ROLES)
def test_with_the_switch_on_each_reader_is_told_what_it_may_do(client, admins, monkeypatch, role):
    _switch(monkeypatch, True)
    r = client.get("/api/admin/retention/legal-holds", headers=admins[role])
    assert r.status_code == 200, r.text
    allowed = role == "super_admin"
    assert r.json()["screen"] == {"can_place": allowed, "can_lift": allowed}


def test_what_the_screen_offers_is_what_the_routes_admit(client, admins, monkeypatch):
    _switch(monkeypatch, True)
    body = {"reference": "Notice 2026-12", "reason": "Synthetic hold for the screen test", "scope": {"user_id": "u-1"}}
    for role in ROLES:
        offered = client.get("/api/admin/retention/legal-holds", headers=admins[role]).json()["screen"]["can_place"]
        placed = client.post("/api/admin/retention/legal-holds", headers=admins[role], json=body)
        assert (placed.status_code == 201) is offered, (role, placed.text)
        if offered:
            hold = placed.json()
            listed = client.get("/api/admin/retention/legal-holds", headers=admins[role]).json()
            assert [h["id"] for h in listed["holds"]] == [hold["id"]]
            for other in ROLES:
                lifts = client.get("/api/admin/retention/legal-holds", headers=admins[other]).json()["screen"]["can_lift"]
                if not lifts:
                    refused = client.post(f"/api/admin/retention/legal-holds/{hold['id']}/lift", headers=admins[other],
                                          json={})
                    assert refused.status_code == 403, (other, refused.text)
            lifted = client.post(f"/api/admin/retention/legal-holds/{hold['id']}/lift", headers=admins[role],
                                 json={"note": "Done"})
            assert lifted.status_code == 200 and lifted.json()["status"] == retention.HOLD_LIFTED, lifted.text
