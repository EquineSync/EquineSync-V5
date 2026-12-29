"""FF-04-R001 (purpose-bound invitation lifecycle): "Invitations show purpose/context/recipient/expiry and remaining
checks. Verified identity linkage activates only still-valid pending grant after all checks; resend/revoke never
duplicates authority." Built to the lead's answer on #1672 (8128195438).

**Remaining checks** (IDENTITY_FEATURES=invite_checks, off by default). ``GET /api/invites`` gives each pending row
``remaining_checks``: what still stands between it and the invitee's joining, read from what the accept itself asks.
- ``terms``: IDENTITY_FEATURES=account_terms asks for the agreement;
- ``guardian``: the accept waits for a parent or guardian (IDENTITY_FEATURES=guardian_first_joins);
- ``expired``: the link has passed its deadline and needs Send Again.

A row that isn't pending carries none. With the switch off no row carries the field. No date of birth is named (the
product answer of 29 Dec 2026, 8175279150, card 3, with 8145105059): the accept asks for one only when the address has
no account on the platform, so naming it would tell whoever sent the invitation whether an address has an account.
Management sees the checks, and so does a trainer, on the invitations they sent.

**The two lifecycle clauses**, pinned here end to end on the routes: a revoke that lands after the invitee opened the
link refuses the accept and activates nothing, and a resend followed by an accept grants once, with the old link
refused (a replaced link names no invitation, so it answers as an unknown one).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core import guardian_first_joins, invite_acceptance
from core.auth import create_token
from routes import invites as invites_route
from test_invite_accept_claim import (  # noqa: F401  (the autouse fixture keeps mail off)
    BARN, EMAIL, MANAGER, NO_LONGER_VALID, _accept, _granted_nothing, _granted_once, _invite, _no_mail, _world)


def _features(monkeypatch, *tokens):
    monkeypatch.setenv("IDENTITY_FEATURES", ",".join(tokens))


def _rows(client):
    listed = client.get("/api/invites", headers=MANAGER)
    assert listed.status_code == 200, listed.text
    return {row["id"]: row for row in listed.json()}


def test_the_switch_is_its_own_token():
    assert invites_route.remaining_checks_enabled({"IDENTITY_FEATURES": "account_terms, invite_checks"}) is True
    assert invites_route.remaining_checks_enabled({"IDENTITY_FEATURES": "account_terms"}) is False


def test_with_the_switch_off_no_row_carries_remaining_checks(client, isolated_app_database, monkeypatch):
    _features(monkeypatch, "birthdate_required", "account_terms")
    _world(isolated_app_database)
    invite_id, _ = _invite(client)
    assert "remaining_checks" not in _rows(client)[invite_id]


def test_the_agreement_is_named_and_no_date_of_birth(client, isolated_app_database, monkeypatch):
    _features(monkeypatch, "invite_checks", "birthdate_required", "account_terms")
    _world(isolated_app_database)
    invite_id, _ = _invite(client)
    assert _rows(client)[invite_id].get("remaining_checks") == ["terms"]


def test_whether_the_address_has_an_account_changes_nothing_here(client, isolated_app_database, monkeypatch):
    # A date of birth is asked only of a new account, so the list must read the same for both addresses.
    _features(monkeypatch, "invite_checks", "birthdate_required", "account_terms")
    db = isolated_app_database
    _world(db)
    db.users.insert_one({"id": "u_existing", "email": EMAIL, "full_name": "Already Here", "role": "horse_owner",
                         "barn_id": "elsewhere", "account_status": "active", "role_status": "active"})
    known, _ = _invite(client)
    unknown, _ = _invite(client, email="nobody-r001@example.com")
    rows = _rows(client)
    assert rows[known]["remaining_checks"] == rows[unknown]["remaining_checks"] == ["terms"]


def test_a_trainer_sees_the_checks_on_the_invitations_they_sent(client, isolated_app_database, monkeypatch):
    _features(monkeypatch, "invite_checks", "account_terms")
    db = isolated_app_database
    _world(db)
    db.users.insert_one({"id": "trn_r001", "email": "trn-r001@example.test", "full_name": "Trainer R001",
                         "role": "trainer", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    trainer = {"Authorization": "Bearer " + create_token("trn_r001", "trainer", BARN)}
    theirs = client.post("/api/invites", headers=trainer,
                         json={"email": "client-r001@example.com", "role": "horse_owner", "barn_id": BARN})
    assert theirs.status_code in (200, 201), theirs.text
    managers, _ = _invite(client)
    listed = client.get("/api/invites", headers=trainer)
    assert listed.status_code == 200, listed.text
    assert {row["id"]: row.get("remaining_checks") for row in listed.json()} == {theirs.json()["id"]: ["terms"]}
    assert _rows(client)[managers]["remaining_checks"] == ["terms"]


def test_with_none_of_the_accept_s_checks_on_nothing_remains(client, isolated_app_database, monkeypatch):
    _features(monkeypatch, "invite_checks")
    _world(isolated_app_database)
    invite_id, _ = _invite(client)
    assert _rows(client)[invite_id].get("remaining_checks") == []


def test_a_wait_for_a_parent_or_guardian_is_named(client, isolated_app_database, monkeypatch):
    _features(monkeypatch, "invite_checks", "guardian_first_joins")
    _world(isolated_app_database)
    invite_id, _ = _invite(client)

    async def waiting(db, kind, rows):
        return {invite_id}
    monkeypatch.setattr(guardian_first_joins, "awaiting_ids", waiting)
    row = _rows(client)[invite_id]
    assert (row.get("awaiting_guardian"), row.get("remaining_checks")) == (True, ["guardian"])


def test_a_lapsed_link_is_named_as_expired(client, isolated_app_database, monkeypatch):
    _features(monkeypatch, "invite_checks")
    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {
        "expires_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()}})
    assert _rows(client)[invite_id].get("remaining_checks") == ["expired"]


@pytest.mark.parametrize("status", ["accepted", "revoked"])
def test_a_row_that_is_not_pending_carries_none(client, isolated_app_database, monkeypatch, status):
    _features(monkeypatch, "invite_checks", "account_terms")
    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"status": status}})
    assert "remaining_checks" not in _rows(client)[invite_id]


# ------------------------------------------------------------------ the lifecycle clauses

def test_a_revoke_after_the_invitee_opened_the_link_refuses_the_accept_and_activates_nothing(
        client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    opened = client.get(f"/api/invites/verify?token={token}")
    assert opened.status_code == 200, opened.text
    assert client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER).status_code == 200
    answer = _accept(client, token)
    assert (answer.status_code, answer.json().get("detail")) == (410, NO_LONGER_VALID)
    assert db.invites.find_one({"id": invite_id})["status"] == "revoked"
    _granted_nothing(db, invite_id)


def test_a_resend_then_an_accept_grants_once_and_the_old_link_is_refused(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    invite_id, old_token = _invite(client)
    resent = client.post(f"/api/invites/{invite_id}/resend", headers=MANAGER)
    assert resent.status_code == 200, resent.text
    new_token = resent.json()["dev_accept_url"].split("token=", 1)[1]
    assert new_token != old_token
    accepted = _accept(client, new_token)
    assert accepted.status_code == 200, accepted.text
    _granted_once(db, invite_id)
    again = _accept(client, old_token)   # the resend replaced its link: it names no invitation any more
    assert (again.status_code, again.json().get("detail")) == (404, "Invalid invitation")
    _granted_once(db, invite_id)   # still one account, one membership, the lease once
    assert invite_acceptance.CLAIM_FIELD not in db.invites.find_one({"id": invite_id})
