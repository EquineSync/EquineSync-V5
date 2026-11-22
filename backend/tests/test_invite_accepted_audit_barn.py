"""The lead's ruling A and lead E (13 Nov 2026), after #1457.

A. ``invite.accepted`` is filed under the INVITING barn, as invite.created, resent and revoked are. Filed under the
person's home barn (core/audit resolves the actor's barn when none is given), it told the home barn's managers that
their member had accepted an invitation elsewhere, and its absence from the inviting barn's view told that barn the
person already had an account. A barn reader still never sees ``existing_user`` (core/audit_barn_view).

E. The invitation routes answer with a projection that drops named fields (core.invitation_operations
.RESPONSE_PROJECTION), so a field added to invitation rows later would reach the sender by default. These pin the exact
key set each route answers with, so any new field is a decision, not an accident.

Real app and Mongo; no mail is sent (the key is blanked, so the mailer only logs and the dev link is returned).
"""
from __future__ import annotations

from _signup_fixtures import presented_versions

import pytest

from core.auth import create_token, hash_pwd
from test_c103_minor_owner_writes import BARN, _headers, _seed

OTHER = "barn_c103_b"
MANAGER = _headers("manager", "barn_manager")
KNOWN = "known-person@example.com"


@pytest.fixture(autouse=True)
def _no_mail(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")


def _world(db, client):
    _seed(db, client)
    db.users.insert_many([
        {"id": "known-acct", "email": KNOWN, "full_name": "Known Person", "role": "horse_owner", "barn_id": OTHER,
         "workspace": "barn", "email_verified": True, "account_status": "active", "role_status": "active",
         "minor_status": "adult", "password_hash": hash_pwd("known-pass-123")},
        {"id": "manager_b", "email": "manager_b@example.test", "full_name": "Other Manager", "role": "barn_manager",
         "barn_id": OTHER, "email_verified": True, "account_status": "active", "role_status": "active",
         "minor_status": "adult"},
    ])


def _audit(client, uid, barn):
    headers = {"Authorization": "Bearer " + create_token(uid, "barn_manager", barn)}
    got = client.get("/api/audit-logs", headers=headers, params={"limit": 200, "action": "invite.accepted"})
    assert got.status_code == 200, got.text
    return [r for r in got.json()["items"] if r["action"] == "invite.accepted"]


def test_an_accepted_invitation_is_filed_under_the_inviting_barn_not_the_persons_home(client, isolated_app_database):
    db = isolated_app_database
    _world(db, client)
    made = client.post("/api/invites", headers=MANAGER, json={"email": KNOWN, "role": "horse_owner", "barn_id": BARN})
    assert made.status_code in (200, 201), made.text
    token = made.json()["dev_accept_url"].split("token=", 1)[1]
    accepted = client.post("/api/invites/accept", json={**presented_versions(), "accept_terms": True, "accept_privacy": True, "token": token, "password": "known-pass-123"})
    assert accepted.status_code == 200, accepted.text

    stored = [r for r in db.audit_log.find({"action": "invite.accepted"})]
    assert [r["barn_id"] for r in stored] == [BARN]
    inviting, home = _audit(client, "manager", BARN), _audit(client, "manager_b", OTHER)
    assert [r["resource_id"] for r in inviting] == [made.json()["id"]] and home == []
    assert inviting[0]["metadata"] == {"role": "horse_owner"}          # existing_user is never shown to a barn reader



def test_the_inviting_barn_sees_the_role_accepted_there_never_the_persons_home_role(client, isolated_app_database):
    """CodeRabbit on #1464: the row's actor_role was the account's home role, so a barn that invited an existing trainer
    as an owner saw "trainer" beside role "horse_owner": the account existed, and what it is elsewhere. The actor's role
    is now the one held in this barn, as a new account's would be."""
    db = isolated_app_database
    _world(db, client)
    db.users.insert_one({"id": "known-trainer", "email": "known-trainer@example.com", "full_name": "Known Trainer",
                         "role": "trainer", "barn_id": OTHER, "workspace": "barn", "email_verified": True,
                         "account_status": "active", "role_status": "active", "minor_status": "adult",
                         "password_hash": hash_pwd("trainer-pass-123")})
    made = client.post("/api/invites", headers=MANAGER, json={"email": "known-trainer@example.com", "role": "horse_owner",
                                                               "barn_id": BARN})
    assert made.status_code in (200, 201), made.text
    token = made.json()["dev_accept_url"].split("token=", 1)[1]
    assert client.post("/api/invites/accept", json={**presented_versions(), "accept_terms": True, "accept_privacy": True, "token": token, "password": "trainer-pass-123"}).status_code == 200
    assert db.users.find_one({"id": "known-trainer"})["role"] == "trainer"          # the home role is kept (BN4)
    stored = db.audit_log.find_one({"action": "invite.accepted"}, {"_id": 0})
    assert (stored["barn_id"], stored["actor_role"]) == (BARN, "horse_owner")
    shown = _audit(client, "manager", BARN)
    assert [(r["actor_role"], r["metadata"]) for r in shown] == [("horse_owner", {"role": "horse_owner"})]


# ---------------------------------------------------------------- E: the exact keys each route answers with

INVITE_KEYS = {"id", "email", "full_name", "role", "barn_id", "status", "message", "invited_by_id", "invited_by_name",
               "expires_at", "created_at", "sends"}


def test_each_invitation_route_answers_with_exactly_its_keys(client, isolated_app_database):
    db = isolated_app_database
    _world(db, client)
    made = client.post("/api/invites", headers=MANAGER, json={"email": "pinned@example.com", "role": "horse_owner",
                                                               "barn_id": BARN})
    assert made.status_code in (200, 201), made.text
    assert set(made.json()) == INVITE_KEYS | {"dev_accept_url"}
    listed = next(r for r in client.get("/api/invites", headers=MANAGER).json() if r["id"] == made.json()["id"])
    assert set(listed) == INVITE_KEYS | {"mail_available_at"}    # #1461: when the address can be mailed again
    resent = client.post(f"/api/invites/{made.json()['id']}/resend", headers=MANAGER)
    assert set(resent.json()) == INVITE_KEYS | {"updated_at", "dev_accept_url"}
    token = resent.json()["dev_accept_url"].split("token=", 1)[1]
    verified = client.get(f"/api/invites/verify?token={token}").json()
    assert set(verified) == INVITE_KEYS | {"updated_at", "barn", "birthdate_required"}
    guardian = client.post("/api/student-profiles/stu_minor/guardian-invites", headers=MANAGER,
                           json={"email": "pinned-parent@example.com", "relationship": "parent"})
    assert guardian.status_code in (200, 201), guardian.text
    assert set(guardian.json()) == INVITE_KEYS | {"intended_student_profile_ids", "guardian_relationship", "dev_accept_url"}
    reused = client.post("/api/student-profiles/stu_minor/guardian-invites", headers=MANAGER,
                         json={"email": "pinned-parent@example.com", "relationship": "parent"})
    assert set(reused.json()) == INVITE_KEYS | {"intended_student_profile_ids", "guardian_relationship", "updated_at"}


# ---------------------------------------------------------------- A1: a refused child's attempt is filed under neither barn

def test_a_guardian_managed_childs_refused_accept_is_filed_under_the_platform_not_either_barn(
        client, isolated_app_database, monkeypatch):
    """Lead, 13 Nov 2026. Under the child's home barn the row told those managers the child tried to join another barn;
    under the inviting barn it would tell that barn the address is a child's account. The platform's own audit barn
    holds it, and the child's own export still finds it. Behind ``under_13_guardian_profiles`` (off today)."""
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4
    from core.audit import PLATFORM_AUDIT_BARN_ID
    from routes.invites import hash_token
    from test_c47_minor_sender_policy import BARN as HOME, _seed as seed_c47
    from test_under_13_login_lock import PASSWORD, _kid

    monkeypatch.setenv("IDENTITY_FEATURES", "under_13_guardian_profiles")
    db = isolated_app_database
    seed_c47(db, client)
    _kid(db)
    inviting = "barn_c47_inviting"
    db.barns.insert_one({"id": inviting, "name": "Inviting Barn", "status": "active"})
    db.users.insert_one({"id": "inviting_mgr", "email": "inviting_mgr@example.test", "full_name": "Inviting Manager",
                         "role": "barn_manager", "barn_id": inviting, "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    token = uuid4().hex
    db.invites.insert_one({"id": "inv_elsewhere", "token_hash": hash_token(token), "email": "c47_kid@example.test",
                           "full_name": "Kid", "role": "rider", "barn_id": inviting, "status": "pending",
                           "invited_by_id": "inviting_mgr", "invited_by": "Inviting Manager",
                           "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()})

    refused = client.post("/api/invites/accept", json={**presented_versions(), "accept_terms": True, "accept_privacy": True, "token": token, "password": PASSWORD})
    assert refused.status_code == 403, refused.text
    stored = list(db.audit_log.find({"action": "invite.accept_blocked"}, {"_id": 0}))
    assert [(r["barn_id"], r["resource_id"], r["actor_user_id"]) for r in stored] == [
        (PLATFORM_AUDIT_BARN_ID, "inv_elsewhere", "c47_kid")]

    def barn_view(uid, barn):
        headers = {"Authorization": "Bearer " + create_token(uid, "barn_manager", barn)}
        got = client.get("/api/audit-logs", headers=headers, params={"limit": 200, "action": "invite.accept_blocked"})
        assert got.status_code == 200, got.text
        return [r for r in got.json()["items"] if r["action"] == "invite.accept_blocked"]

    assert barn_view("c47_admin", HOME) == [] and barn_view("inviting_mgr", inviting) == []

    # The child's own export reads its rows under its home barn and the platform's. A locked child cannot sign in, so
    # the export is read with the switch off, as it would be once the lock lifts.
    monkeypatch.delenv("IDENTITY_FEATURES")
    exported = client.get("/api/account/export",
                          headers={"Authorization": "Bearer " + create_token("c47_kid", "rider", HOME)})
    assert exported.status_code == 200, exported.text
    mine = [r for r in exported.json()["audit_log_about_me"] if r["action"] == "invite.accept_blocked"]
    assert [r.get("resource_id") for r in mine] == ["inv_elsewhere"]
