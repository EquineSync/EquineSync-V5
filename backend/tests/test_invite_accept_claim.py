"""FF-04-R001 (#1616): accepting an invitation claims it first, so a revoke can never lose to an acceptance in flight.

Before this, accept read the status once, wrote the account, the membership and the grants, then marked the invitation
``accepted`` with no status condition: a revoke landing in between left a membership and grants, and the revoked
invitation was overwritten as accepted. Now accept claims it with one compare-and-set from ``pending`` to
``accepting`` before anything is written, its last write matches only that claim, and revoke and resend match only
``pending``. The outcome is whole: accepted, or revoked with zero grants (core/invite_acceptance).

The concurrent revoke, resend or second accept is a real request to the same app, sent from inside the accept request
(through an ASGI transport on the same event loop) at the point named in each test. Real app and Mongo; no mail is sent.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

import routes.invites as invites_route
from core import invite_acceptance, leasee_grants, provider_client_requests
from core.account_memberships import MEMBERSHIP_COLLECTION
from core.auth import create_token, hash_pwd

BARN = "barn_r001"
EMAIL = "invitee-r001@example.com"
PASSWORD = "invitee-pass-123"
MANAGER = {"Authorization": "Bearer " + create_token("mgr_r001", "barn_manager", BARN)}
NO_LONGER_VALID = invite_acceptance.NO_LONGER_VALID


@pytest.fixture(autouse=True)
def _no_mail(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")


def _world(db):
    db.barns.insert_one({"id": BARN, "name": "R001 Barn", "status": "active", "timezone": "America/Denver"})
    db.users.insert_one({"id": "mgr_r001", "email": "mgr-r001@example.test", "full_name": "Manager R001",
                         "role": "barn_manager", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    db.horses.insert_one({"id": "h_r001", "barn_id": BARN, "name": "Leased", "status": "active", "owner_id": "mgr_r001"})
    # A lease waiting for this address: accepting the invitation is what activates it (core/leasee_grants).
    db[leasee_grants.COLLECTION].insert_one({
        "id": "lg_r001", "grant_type": leasee_grants.GRANT_TYPE, "status": leasee_grants.STATUS_PENDING,
        "grantee_email": EMAIL, "grantee_user_id": None, "barn_id": BARN, "horse_id": "h_r001", "history": []})


def _invite(client, email=EMAIL):
    made = client.post("/api/invites", headers=MANAGER, json={"email": email, "role": "horse_owner", "barn_id": BARN})
    assert made.status_code in (200, 201), made.text
    return made.json()["id"], made.json()["dev_accept_url"].split("token=", 1)[1]


def _accept(client, token, password=PASSWORD):
    return client.post("/api/invites/accept", json={"token": token, "password": password, "full_name": "Invitee"})


def _granted_nothing(db, invite_id):
    """Zero grants: no account, no membership, and the waiting lease still waiting for an account."""
    assert db.users.find_one({"email": EMAIL}) is None
    assert db[MEMBERSHIP_COLLECTION].count_documents({"barn_id": BARN}) == 0
    lease = db[leasee_grants.COLLECTION].find_one({"id": "lg_r001"})
    assert (lease["status"], lease["grantee_user_id"]) == ("pending", None)
    assert "accepted_user_id" not in db.invites.find_one({"id": invite_id})


def _granted_once(db, invite_id):
    user = db.users.find_one({"email": EMAIL})
    stored = db.invites.find_one({"id": invite_id})
    assert (stored["status"], stored["accepted_user_id"]) == ("accepted", user["id"])
    assert invite_acceptance.CLAIM_FIELD not in stored
    assert db[MEMBERSHIP_COLLECTION].count_documents({"barn_id": BARN, "user_id": user["id"]}) == 1
    assert db.users.count_documents({"email": EMAIL}) == 1
    assert db[leasee_grants.COLLECTION].find_one({"id": "lg_r001"})["status"] == "active"


async def _send(app, method, path, **kwargs):
    """A second request to the same app, on the accept request's own event loop."""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as other:
        return await other.request(method, path, **kwargs)


def _during(monkeypatch, module, name, action):
    """Run ``action`` (a coroutine function) the first time the accept request calls ``module.name``."""
    original = getattr(module, name)
    seen, started = [], []

    async def wrapper(*args, **kwargs):
        if not started:   # once: the second request may call the same helper itself
            started.append(1)
            seen.append(await action())
        return await original(*args, **kwargs)

    monkeypatch.setattr(module, name, wrapper)
    return seen


# ---------------------------------------------------------------- a revoke that lands first wins, with zero grants

def test_a_revoke_after_the_status_check_but_before_the_claim_leaves_it_revoked_with_zero_grants(
        client, isolated_app_database, app, monkeypatch):
    """AC001: revoked after it was emailed, it stays revoked with zero grants. The revoke lands after accept has read
    the invitation as pending (here, while accept looks up the invitation's barn) and before the claim, so the claim
    fails and answers as a revoked invitation does. On main the acceptance went on and overwrote ``revoked``."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    revoked = _during(monkeypatch, invites_route, "find_barn_doc",
                      lambda: _send(app, "POST", f"/api/invites/{invite_id}/revoke", headers=MANAGER))

    answer = _accept(client, token)

    assert revoked and revoked[0].status_code == 200, revoked and revoked[0].text
    assert answer.status_code == 410 and answer.json()["detail"] == NO_LONGER_VALID, answer.text
    assert db.invites.find_one({"id": invite_id})["status"] == "revoked"
    _granted_nothing(db, invite_id)


def test_a_revoked_invitation_and_a_failed_claim_give_the_same_answer(client, isolated_app_database, app, monkeypatch):
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    assert client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER).status_code == 200
    plain = _accept(client, token)
    assert plain.status_code == 410 and plain.json()["detail"] == NO_LONGER_VALID
    _granted_nothing(db, invite_id)


# ---------------------------------------------------------------- once claimed, revoke and resend refuse

def test_a_revoke_between_the_claim_and_the_grants_is_refused_and_the_acceptance_is_whole(
        client, isolated_app_database, app, monkeypatch):
    """The lead's case: revoke between the claim and the grants. It is refused, and the invitation ends fully
    accepted: one account, one membership, the lease active. On main the revoke succeeded and was then overwritten."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    revoked = _during(monkeypatch, invites_route, "upsert_invite_membership",
                      lambda: _send(app, "POST", f"/api/invites/{invite_id}/revoke", headers=MANAGER))

    answer = _accept(client, token)

    assert answer.status_code == 200, answer.text
    assert revoked[0].status_code == 409, revoked[0].text
    assert revoked[0].json()["detail"] == invite_acceptance.BEING_ACCEPTED
    _granted_once(db, invite_id)


def test_a_resend_during_acceptance_is_refused_and_never_issues_a_second_link(
        client, isolated_app_database, app, monkeypatch):
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    before = db.invites.find_one({"id": invite_id})["token_hash"]
    resent = _during(monkeypatch, invites_route, "upsert_invite_membership",
                     lambda: _send(app, "POST", f"/api/invites/{invite_id}/resend", headers=MANAGER))

    assert _accept(client, token).status_code == 200
    assert resent[0].status_code == 409 and resent[0].json()["detail"] == invite_acceptance.BEING_ACCEPTED
    assert db.invites.find_one({"id": invite_id})["token_hash"] == before
    _granted_once(db, invite_id)


def test_a_second_accept_while_the_first_holds_the_claim_grants_nothing_twice(
        client, isolated_app_database, app, monkeypatch):
    """Resending or accepting twice never duplicates authority: the second attempt fails its claim."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    second = _during(monkeypatch, invites_route, "upsert_invite_membership",
                     lambda: _send(app, "POST", "/api/invites/accept", json={"token": token, "password": PASSWORD}))

    assert _accept(client, token).status_code == 200
    assert second[0].status_code == 410 and second[0].json()["detail"] == NO_LONGER_VALID
    _granted_once(db, invite_id)


def test_a_link_replaced_by_a_resend_before_the_claim_cannot_be_accepted(client, isolated_app_database, app, monkeypatch):
    """The claim matches the link that was checked: a resend replaces the link, and the old one claims nothing."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    resent = _during(monkeypatch, invites_route, "find_barn_doc",
                     lambda: _send(app, "POST", f"/api/invites/{invite_id}/resend", headers=MANAGER))

    answer = _accept(client, token)

    assert resent[0].status_code == 200, resent[0].text
    assert answer.status_code == 410 and answer.json()["detail"] == NO_LONGER_VALID
    assert db.invites.find_one({"id": invite_id})["status"] == "pending"
    _granted_nothing(db, invite_id)


# ---------------------------------------------------------------- a failure after the claim

def test_a_refusal_before_anything_is_granted_gives_the_claim_back_so_the_barn_can_still_revoke(
        client, isolated_app_database):
    """A wrong password for an existing account is refused after the claim and before any write: the invitation is
    pending again, with no claim left on it, and revoke works."""
    db = isolated_app_database
    _world(db)
    db.users.insert_one({"id": "known_r001", "email": EMAIL, "full_name": "Known", "role": "horse_owner",
                         "barn_id": "elsewhere", "workspace": "barn", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult", "password_hash": hash_pwd(PASSWORD)})
    invite_id, token = _invite(client)

    assert _accept(client, token, password="not-the-password").status_code == 401
    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "pending" and invite_acceptance.CLAIM_FIELD not in stored
    assert client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER).status_code == 200
    assert db[MEMBERSHIP_COLLECTION].count_documents({"barn_id": BARN}) == 0


def test_a_failure_after_granting_began_is_finished_by_a_retry_and_never_revoked_half_done(
        client, isolated_app_database, monkeypatch):
    """The account and membership are written, then a grant step fails. Giving the claim back would let the barn
    revoke an invitation that already granted access, so the claim stays, lapsed: revoke refuses, the page still opens
    for the invitee, and their retry finishes it with one account and one membership."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    original = provider_client_requests.attach_pending_requests
    calls = []

    async def fails_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("provider requests unavailable")
        return await original(*args, **kwargs)

    monkeypatch.setattr(provider_client_requests, "attach_pending_requests", fails_once)
    with pytest.raises(RuntimeError):
        _accept(client, token)

    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == invite_acceptance.ACCEPTING
    assert db[MEMBERSHIP_COLLECTION].count_documents({"barn_id": BARN}) == 1
    refused = client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER)
    assert refused.status_code == 409 and refused.json()["detail"] == invite_acceptance.BEING_ACCEPTED
    assert client.get(f"/api/invites/verify?token={token}").status_code == 200

    assert _accept(client, token).status_code == 200
    _granted_once(db, invite_id)


def test_a_claim_left_by_a_process_that_stopped_lapses_and_the_invitees_retry_takes_it_over(
        client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    live = datetime.now(timezone.utc) + timedelta(seconds=invite_acceptance.CLAIM_SECONDS)
    db.invites.update_one({"id": invite_id}, {"$set": {"status": "accepting", "accept_claim": {
        "id": "stopped", "at": datetime.now(timezone.utc), "until": live}}})

    # Still held: the page says so, and an accept fails its claim.
    held = client.get(f"/api/invites/verify?token={token}")
    assert held.status_code == 410 and held.json()["detail"] == "This invitation is being accepted."
    assert _accept(client, token).json()["detail"] == NO_LONGER_VALID
    refused = client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER)
    assert refused.status_code == 409

    db.invites.update_one({"id": invite_id}, {"$set": {"accept_claim.until": datetime.now(timezone.utc) - timedelta(seconds=1)}})
    assert client.get(f"/api/invites/verify?token={token}").status_code == 200
    assert _accept(client, token).status_code == 200
    _granted_once(db, invite_id)


def test_the_last_write_marks_accepted_only_under_its_own_claim(client, isolated_app_database, monkeypatch):
    """If this attempt's claim is no longer the one on the invitation (it lapsed and another attempt took it over),
    its last write changes nothing and it answers as a failed claim. On main that write matched the id alone."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    original = provider_client_requests.attach_pending_requests

    async def taken_over(*args, **kwargs):
        db.invites.update_one({"id": invite_id}, {"$set": {"accept_claim.id": "another-attempt"}})
        return await original(*args, **kwargs)

    monkeypatch.setattr(provider_client_requests, "attach_pending_requests", taken_over)
    answer = _accept(client, token)

    assert answer.status_code == 410 and answer.json()["detail"] == NO_LONGER_VALID
    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == invite_acceptance.ACCEPTING and "accepted_user_id" not in stored
    assert stored["accept_claim"]["id"] == "another-attempt"


# ---------------------------------------------------------------- what the sender and the invitee are shown

def test_the_claim_is_never_shown_to_the_sender(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"status": "accepting", "accept_claim": {
        "id": "held", "at": datetime.now(timezone.utc), "until": datetime.now(timezone.utc) + timedelta(seconds=60)}}})
    listed = next(r for r in client.get("/api/invites", headers=MANAGER).json() if r["id"] == invite_id)
    assert listed["status"] == "accepting" and "accept_claim" not in listed


def test_an_expiry_never_overwrites_a_revoke(client, isolated_app_database, monkeypatch):
    """Accept marks a lapsed invitation expired only while it is still pending: a revoke that lands between accept's
    status check and its expiry write stays revoked. On main the expiry write matched the id alone."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})
    original, calls = invites_route._now_utc, []

    def revoked_meanwhile():
        if not calls:   # the first clock read is the expiry comparison, after the status check
            db.invites.update_one({"id": invite_id, "status": "pending"}, {"$set": {"status": "revoked"}})
        calls.append(1)
        return original()

    monkeypatch.setattr(invites_route, "_now_utc", revoked_meanwhile)
    assert _accept(client, token).status_code == 410
    assert db.invites.find_one({"id": invite_id})["status"] == "revoked"
    _granted_nothing(db, invite_id)
