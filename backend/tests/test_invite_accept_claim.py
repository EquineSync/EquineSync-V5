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

import asyncio
import time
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


def _before_the_claim(monkeypatch, action):
    """Run ``action`` once, just before the accept request's claim: after it has read the invitation as open."""
    original = invite_acceptance.Acceptance.claim
    seen, started = [], []

    async def claim(self, invite):
        if not started:   # once: a second request's own claim passes straight through
            started.append(1)
            seen.append(await action())
        return await original(self, invite)

    monkeypatch.setattr(invite_acceptance.Acceptance, "claim", claim)
    return seen


# ---------------------------------------------------------------- a revoke that lands first wins, with zero grants

def test_a_revoke_after_the_status_check_but_before_the_claim_leaves_it_revoked_with_zero_grants(
        client, isolated_app_database, app, monkeypatch):
    """AC001: revoked after it was emailed, it stays revoked with zero grants. The revoke lands after accept has read
    the invitation as pending and before the claim, so the claim fails and answers as a revoked invitation does. On
    main the acceptance went on and overwrote ``revoked``."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    revoked = _before_the_claim(monkeypatch,
                                lambda: _send(app, "POST", f"/api/invites/{invite_id}/revoke", headers=MANAGER))

    answer = _accept(client, token)

    assert revoked and revoked[0].status_code == 200, revoked and revoked[0].text
    assert answer.status_code == 410 and answer.json()["detail"] == NO_LONGER_VALID, answer.text
    assert db.invites.find_one({"id": invite_id})["status"] == "revoked"
    _granted_nothing(db, invite_id)


def test_a_revoked_invitation_and_a_failed_claim_give_the_same_answer(client, isolated_app_database):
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


def _claim_lands_now(db, invite_id):
    """What ``Acceptance.claim`` writes, landed directly: an acceptance claims the invitation at this instant."""
    now = datetime.now(timezone.utc)
    db.invites.update_one({"id": invite_id, "status": "pending"}, {"$set": {
        "status": "accepting", "accept_claim.id": "other-attempt", "accept_claim.at": now,
        "accept_claim.until": now + timedelta(seconds=invite_acceptance.CLAIM_SECONDS)}})


def test_a_revoke_that_read_pending_loses_to_a_claim_before_its_write(client, isolated_app_database, monkeypatch):
    """Revoke reads the invitation as pending; an acceptance claims it; revoke's write then matches nothing (it matches
    the whole row it read) and it answers that the invitation is being accepted. The claim is untouched."""
    from core import invite_holds

    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    original, calls = invite_holds.without_settlement, []

    def claimed_between(row):
        if not calls:   # revoke's write predicate is built after its read
            _claim_lands_now(db, invite_id)
        calls.append(row.get("status"))
        return original(row)

    monkeypatch.setattr(invite_holds, "without_settlement", claimed_between)
    refused = client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER)

    assert refused.status_code == 409 and refused.json()["detail"] == invite_acceptance.BEING_ACCEPTED, refused.text
    assert calls[0] == "pending"   # revoke read the row as pending: its write is what lost
    stored = db.invites.find_one({"id": invite_id})
    assert (stored["status"], stored["accept_claim"]["id"]) == ("accepting", "other-attempt")


def test_a_resend_that_read_pending_loses_to_a_claim_before_its_write(client, isolated_app_database, app, monkeypatch):
    """Resend reads the invitation as pending; an acceptance claims it before resend replaces the link. Resend's write
    matches the whole row it read, so it changes nothing: same link, the claim untouched."""
    from core import outbound_invites

    monkeypatch.setenv("OUTBOUND_INVITE_ADDRESS_CAP", "2")
    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    before = db.invites.find_one({"id": invite_id})["token_hash"]
    sends_before = len(db.invites.find_one({"id": invite_id})["sends"])

    async def claim_now():
        _claim_lands_now(db, invite_id)

    _during(monkeypatch, outbound_invites, "spend", claim_now)   # resend spends its mail before it writes
    refused = client.post(f"/api/invites/{invite_id}/resend", headers=MANAGER)

    assert refused.status_code == 409 and refused.json()["detail"] == invite_acceptance.BEING_ACCEPTED, refused.text
    stored = db.invites.find_one({"id": invite_id})
    assert (stored["status"], stored["token_hash"], stored["accept_claim"]["id"]) == ("accepting", before, "other-attempt")
    assert len(stored["sends"]) == sends_before   # nothing was sent for the refused resend

    # Its mail was given back: with room for two mails to this address (the invitation took one), a resend still
    # goes once the claim is gone.
    db.invites.update_one({"id": invite_id}, {"$set": {"status": "pending"}, "$unset": {"accept_claim": ""}})
    again = client.post(f"/api/invites/{invite_id}/resend", headers=MANAGER)
    assert again.status_code == 200, again.text


def test_two_accepts_that_both_read_pending_grant_once(client, isolated_app_database, app, monkeypatch):
    """Accepting twice never duplicates authority. Both attempts pass the status check: the second runs, whole, after
    the first has read the invitation as pending and before the first claims. Exactly one of them is accepted."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    second = _before_the_claim(
        monkeypatch, lambda: _send(app, "POST", "/api/invites/accept", json={"token": token, "password": PASSWORD}))

    first = _accept(client, token)

    assert sorted([first.status_code, second[0].status_code]) == [200, 410], (first.text, second[0].text)
    assert first.json()["detail"] == NO_LONGER_VALID
    _granted_once(db, invite_id)


def test_an_attempt_that_read_pending_cannot_take_a_claim_another_attempt_holds(
        client, isolated_app_database, app, monkeypatch):
    """Two attempts on one link, interleaved: A reads the invitation as pending; B then claims it and is mid-way
    through its grants; only then does A try to claim. A's claim fails (B's is live), and B finishes alone. Without the
    live-claim condition A would take the claim over and B's last write would find it gone."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    b_answer, b_in_grants, release = [], asyncio.Event(), asyncio.Event()
    original_upsert = invites_route.upsert_invite_membership
    held_b = []

    async def b_pauses_in_its_grants(*args, **kwargs):
        if not held_b:   # B's first grant step: wait here, holding its claim, until A has tried
            held_b.append(1)
            b_in_grants.set()
            await asyncio.wait_for(release.wait(), timeout=10)
        return await original_upsert(*args, **kwargs)

    async def start_b_and_wait_until_it_holds_the_claim():
        async def b():
            b_answer.append(await _send(app, "POST", "/api/invites/accept", json={"token": token, "password": PASSWORD}))
        asyncio.get_running_loop().create_task(b())
        await asyncio.wait_for(b_in_grants.wait(), timeout=10)
        asyncio.get_running_loop().call_later(0.3, release.set)   # B goes on once A has made its attempt

    monkeypatch.setattr(invites_route, "upsert_invite_membership", b_pauses_in_its_grants)
    _before_the_claim(monkeypatch, start_b_and_wait_until_it_holds_the_claim)

    a_answer = _accept(client, token)

    assert a_answer.status_code == 410 and a_answer.json()["detail"] == NO_LONGER_VALID, a_answer.text
    for _ in range(100):   # B finishes on the app's own loop
        if b_answer:
            break
        time.sleep(0.1)
    assert b_answer and b_answer[0].status_code == 200, b_answer and b_answer[0].text
    _granted_once(db, invite_id)


def test_the_grants_follow_the_invitation_as_claimed_not_as_first_read(client, isolated_app_database, monkeypatch):
    """Something changes the pending invitation without replacing its link, after accept read it and before the claim
    (here its role). Accept grants what the invitation says when it is claimed."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)

    async def role_changed():
        db.invites.update_one({"id": invite_id, "status": "pending"}, {"$set": {"role": "parent"}})

    _before_the_claim(monkeypatch, role_changed)
    assert _accept(client, token).status_code == 200
    user = db.users.find_one({"email": EMAIL})
    assert user["role"] == "parent"
    assert db[MEMBERSHIP_COLLECTION].find_one({"barn_id": BARN, "user_id": user["id"]})["role"] == "parent"


def test_a_link_replaced_by_a_resend_before_the_claim_cannot_be_accepted(client, isolated_app_database, app, monkeypatch):
    """The claim matches the link that was checked: a resend replaces the link, and the old one claims nothing."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    resent = _before_the_claim(monkeypatch,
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
    assert refused.status_code == 409 and refused.json()["detail"] == invite_acceptance.PARTLY_ACCEPTED
    not_resent = client.post(f"/api/invites/{invite_id}/resend", headers=MANAGER)
    assert not_resent.status_code == 409 and not_resent.json()["detail"] == invite_acceptance.PARTLY_ACCEPTED
    assert client.get(f"/api/invites/verify?token={token}").status_code == 200

    assert _accept(client, token).status_code == 200
    _granted_once(db, invite_id)


def test_a_retry_refused_after_a_partial_grant_never_gives_the_claim_back(client, isolated_app_database, monkeypatch):
    """The reviewer's case. The first attempt made the account and its membership, then failed. A retry with the wrong
    password is refused before it grants anything itself, but the claim records that this acceptance already granted,
    so it is never given back: revoke still refuses. The right password then finishes it, as the account this
    invitation made (not as an account that already existed), and its membership stays the account's primary one."""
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
    assert db.invites.find_one({"id": invite_id})["accept_claim"]["granted"] is True

    wrong = _accept(client, token, password="a-different-password")
    assert wrong.status_code == 401 and wrong.json()["detail"] == invite_acceptance.FINISH_WITH_FIRST_PASSWORD
    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == invite_acceptance.ACCEPTING and stored["accept_claim"]["granted"] is True
    refused = client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER)
    assert refused.status_code == 409 and refused.json()["detail"] == invite_acceptance.PARTLY_ACCEPTED

    assert _accept(client, token).status_code == 200
    _granted_once(db, invite_id)
    user = db.users.find_one({"email": EMAIL})
    assert db.invites.find_one({"id": invite_id})["accepted_existing_user"] is False
    assert db[MEMBERSHIP_COLLECTION].find_one({"barn_id": BARN, "user_id": user["id"]})["is_primary"] is True


def _partly_granted(client, db, monkeypatch):
    """An acceptance that wrote the account and membership, then failed: the claim is kept, lapsed, granted."""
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
    assert db.invites.find_one({"id": invite_id})["accept_claim"]["granted"] is True
    return invite_id, token


def test_a_partly_granted_acceptance_is_not_finished_after_the_invitation_expires(client, isolated_app_database,
                                                                                 monkeypatch):
    """The link is never a lasting credential: once the invitation expires, a partly granted acceptance can't be
    finished from it (a retry would re-run the grant steps and could bring back a membership the barn has ended).
    It is settled instead: what it wrote exists, so it is marked accepted, incomplete, and the link answers as an
    accepted invitation does."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _partly_granted(client, db, monkeypatch)
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})

    answer = _accept(client, token)

    assert answer.status_code == 410 and answer.json()["detail"] == NO_LONGER_VALID, answer.text
    stored = db.invites.find_one({"id": invite_id})
    assert (stored["status"], stored.get("accepted_incomplete")) == ("accepted", True)
    assert invite_acceptance.CLAIM_FIELD not in stored
    assert client.get(f"/api/invites/verify?token={token}").status_code == 410


def test_the_barns_list_settles_an_expired_partly_granted_acceptance(client, isolated_app_database, monkeypatch):
    """The barn needn't wait for the invitee: its list settles an expired partly granted acceptance, as accepted
    and incomplete, so the row leaves 'accepting' and the address can be invited again."""
    db = isolated_app_database
    _world(db)
    invite_id, _ = _partly_granted(client, db, monkeypatch)
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})

    listed = next(r for r in client.get("/api/invites", headers=MANAGER).json() if r["id"] == invite_id)
    assert (listed["status"], listed.get("accepted_incomplete")) == ("accepted", True)


def test_the_page_does_not_open_an_expired_partly_granted_acceptance(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db)
    invite_id, token = _partly_granted(client, db, monkeypatch)
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})

    shown = client.get(f"/api/invites/verify?token={token}")

    assert shown.status_code == 410 and shown.json()["detail"] == "This invitation is accepted", shown.text
    stored = db.invites.find_one({"id": invite_id})
    assert (stored["status"], stored.get("accepted_incomplete")) == ("accepted", True)


def test_an_existing_accounts_partly_granted_acceptance_is_settled_accepted_at_expiry(client, isolated_app_database,
                                                                                     monkeypatch):
    """An account from another barn wrote only its membership here before failing: that membership is what was
    granted, so at expiry the invitation is accepted, incomplete, not expired."""
    db = isolated_app_database
    _world(db)
    db.users.insert_one({"id": "known_r001", "email": EMAIL, "full_name": "Known", "role": "horse_owner",
                         "barn_id": "elsewhere", "workspace": "barn", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult", "password_hash": hash_pwd(PASSWORD)})
    invite_id, token = _partly_granted(client, db, monkeypatch)
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})

    assert _accept(client, token).status_code == 410
    assert db.invites.find_one({"id": invite_id})["status"] == "accepted"


def test_an_account_written_before_a_failure_counts_as_access_at_expiry(client, isolated_app_database, monkeypatch):
    """Only the new account landed (its write's acknowledgement was lost, so no membership followed). The account is
    in the invitation's barn, which is access: at expiry the invitation is accepted, incomplete."""
    import core.db

    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    real = core.db.db.users

    class AcknowledgementLost:
        def __getattr__(self, name):
            return getattr(real, name)

        async def insert_one(self, document, *args, **kwargs):
            await real.insert_one(document, *args, **kwargs)
            raise RuntimeError("acknowledgement lost")

    monkeypatch.setitem(core.db.db.__dict__, "users", AcknowledgementLost())
    with pytest.raises(RuntimeError):
        _accept(client, token)
    monkeypatch.delitem(core.db.db.__dict__, "users")
    assert db[MEMBERSHIP_COLLECTION].count_documents({"barn_id": BARN}) == 0
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})

    assert _accept(client, token).status_code == 410
    assert db.invites.find_one({"id": invite_id})["status"] == "accepted"


def test_an_expired_claim_that_recorded_granting_but_wrote_nothing_is_expired(client, isolated_app_database):
    """The granting record is written before the first grant, so it can say more than happened (the first write
    then failed). At expiry, what exists decides: no account, no membership from this invitation, so it is expired."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {
        "status": "accepting", "expires_at": "2026-01-01T00:00:00+00:00", "accept_claim": {
            "id": "stopped", "at": datetime.now(timezone.utc), "granted": True,
            "until": datetime.now(timezone.utc) - timedelta(seconds=1)}}})

    answer = _accept(client, token)

    assert answer.status_code == 410 and answer.json()["detail"] == "Invitation expired", answer.text
    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "expired" and invite_acceptance.CLAIM_FIELD not in stored
    _granted_nothing(db, invite_id)


def test_expiry_is_judged_on_the_invitation_as_claimed(client, isolated_app_database, monkeypatch):
    """The checks run on the claimed invitation, not the first read: one whose expiry passed between accept's read
    and its claim is refused as expired, with nothing written."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    original, calls = invite_acceptance.open_for_acceptance, []

    def expired_meanwhile(row, *args, **kwargs):
        if not calls:   # between accept's read and its claim
            db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})
        calls.append(1)
        return original(row, *args, **kwargs)

    monkeypatch.setattr(invite_acceptance, "open_for_acceptance", expired_meanwhile)
    answer = _accept(client, token)

    assert answer.status_code == 410 and answer.json()["detail"] == "Invitation expired", answer.text
    assert db.invites.find_one({"id": invite_id})["status"] == "expired"
    _granted_nothing(db, invite_id)


def test_a_cancelled_acceptance_still_gives_its_claim_back(client, isolated_app_database):
    """Cancellation (a client gone, a shutdown) must not skip settling the claim: the settle is shielded, so an
    acceptance cancelled after claiming and before granting leaves the invitation pending, not held."""
    import anyio
    import core.db

    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    row = db.invites.find_one({"id": invite_id}, {"_id": 0})

    async def cancelled_after_its_claim():
        with anyio.CancelScope() as scope:
            async with invite_acceptance.Acceptance(core.db.db) as acceptance:
                await acceptance.claim(row)
                scope.cancel()
                await anyio.sleep(5)   # cancelled here, before anything is granted

    client.portal.call(cancelled_after_its_claim)
    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "pending" and invite_acceptance.CLAIM_FIELD not in stored


def _lapsed_ungranted_past_expiry(db, invite_id):
    db.invites.update_one({"id": invite_id}, {"$set": {
        "status": "accepting", "expires_at": "2026-01-01T00:00:00+00:00", "accept_claim": {
            "id": "stopped", "at": datetime.now(timezone.utc),
            "until": datetime.now(timezone.utc) - timedelta(seconds=1)}}})


def test_accept_expires_a_lapsed_claim_that_granted_nothing(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    _lapsed_ungranted_past_expiry(db, invite_id)
    answer = _accept(client, token)
    assert answer.status_code == 410 and answer.json()["detail"] == "Invitation expired"
    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "expired" and invite_acceptance.CLAIM_FIELD not in stored
    _granted_nothing(db, invite_id)


def test_the_page_expires_a_lapsed_claim_that_granted_nothing(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    _lapsed_ungranted_past_expiry(db, invite_id)
    answer = client.get(f"/api/invites/verify?token={token}")
    assert answer.status_code == 410 and answer.json()["detail"] == "This invitation has expired"
    assert db.invites.find_one({"id": invite_id})["status"] == "expired"


def test_an_existing_accounts_failure_after_its_membership_is_kept_for_its_retry(client, isolated_app_database, monkeypatch):
    """The same for an account that already exists: its membership in this barn is written, then a grant step fails.
    The claim stays (lapsed), revoke refuses, and the retry finishes with one membership."""
    db = isolated_app_database
    _world(db)
    db.users.insert_one({"id": "known_r001", "email": EMAIL, "full_name": "Known", "role": "horse_owner",
                         "barn_id": "elsewhere", "workspace": "barn", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult", "password_hash": hash_pwd(PASSWORD)})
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

    assert db.invites.find_one({"id": invite_id})["status"] == invite_acceptance.ACCEPTING
    assert db[MEMBERSHIP_COLLECTION].count_documents({"barn_id": BARN, "user_id": "known_r001"}) == 1
    assert client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER).status_code == 409
    assert _accept(client, token).status_code == 200
    _granted_once(db, invite_id)


def test_a_new_account_write_whose_outcome_is_unknown_is_kept_for_the_retry(client, isolated_app_database, monkeypatch):
    """The new account is in the invitation's barn, so it is access: if writing it raised after the write landed (an
    acknowledgement lost), giving the claim back would let the barn revoke an invitation whose account exists. The
    claim stays, lapsed, and the retry signs in to that account and finishes."""
    import core.db

    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    real = core.db.db.users

    class AcknowledgementLost:
        def __getattr__(self, name):
            return getattr(real, name)

        async def insert_one(self, document, *args, **kwargs):
            await real.insert_one(document, *args, **kwargs)
            raise RuntimeError("acknowledgement lost")

    monkeypatch.setitem(core.db.db.__dict__, "users", AcknowledgementLost())
    with pytest.raises(RuntimeError):
        _accept(client, token)
    monkeypatch.delitem(core.db.db.__dict__, "users")

    assert db.users.count_documents({"email": EMAIL}) == 1
    assert db.invites.find_one({"id": invite_id})["status"] == invite_acceptance.ACCEPTING
    assert client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER).status_code == 409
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
    assert held.status_code == 409 and held.json()["detail"] == invite_acceptance.BEING_ACCEPTED_HERE
    still_held = _accept(client, token)
    assert still_held.status_code == 410 and still_held.json()["detail"] == NO_LONGER_VALID
    refused = client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER)
    assert refused.status_code == 409

    db.invites.update_one({"id": invite_id}, {"$set": {"accept_claim.until": datetime.now(timezone.utc) - timedelta(seconds=1)}})
    assert client.get(f"/api/invites/verify?token={token}").status_code == 200
    assert _accept(client, token).status_code == 200
    _granted_once(db, invite_id)


def test_a_lapsed_claim_that_granted_nothing_is_the_barns_to_withdraw_again(client, isolated_app_database):
    """A process stopped after claiming and before granting anything. Once the claim lapses, the invitation is the
    barn's again: revoke works, leaving zero grants."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"status": "accepting", "accept_claim": {
        "id": "stopped", "at": datetime.now(timezone.utc),
        "until": datetime.now(timezone.utc) - timedelta(seconds=1)}}})

    assert client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER).status_code == 200
    assert db.invites.find_one({"id": invite_id})["status"] == "revoked"
    after = _accept(client, token)
    assert after.status_code == 410 and after.json()["detail"] == NO_LONGER_VALID
    _granted_nothing(db, invite_id)


def test_the_barns_list_shows_a_lapsed_claim_that_granted_nothing_as_pending(client, isolated_app_database):
    """The list is where the barn finds Resend and Revoke, which show only on pending rows."""
    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"status": "accepting", "accept_claim": {
        "id": "stopped", "at": datetime.now(timezone.utc),
        "until": datetime.now(timezone.utc) - timedelta(seconds=1)}}})

    listed = next(r for r in client.get("/api/invites", headers=MANAGER).json() if r["id"] == invite_id)
    assert listed["status"] == "pending"


def test_a_lapsed_claim_that_granted_nothing_can_be_resent(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"status": "accepting", "accept_claim": {
        "id": "stopped", "at": datetime.now(timezone.utc),
        "until": datetime.now(timezone.utc) - timedelta(seconds=1)}}})

    resent = client.post(f"/api/invites/{invite_id}/resend", headers=MANAGER)
    assert resent.status_code == 200, resent.text
    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "pending" and invite_acceptance.CLAIM_FIELD not in stored


def test_an_attempt_whose_claim_was_taken_before_it_granted_writes_nothing(client, isolated_app_database, monkeypatch):
    """The claim is checked again as granting begins: an attempt whose claim another attempt took over (here, while
    it reads the birthdate switch, after its claim and before the new account) writes no account."""
    from core import signup_birthdate

    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    original, calls = signup_birthdate.enabled, []

    def taken_over(*args, **kwargs):
        if not calls:
            db.invites.update_one({"id": invite_id, "status": "accepting"}, {"$set": {"accept_claim.id": "another-attempt"}})
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(signup_birthdate, "enabled", taken_over)
    answer = _accept(client, token)

    assert answer.status_code == 410 and answer.json()["detail"] == NO_LONGER_VALID, answer.text
    assert db.users.find_one({"email": EMAIL}) is None
    assert db.invites.find_one({"id": invite_id})["accept_claim"]["id"] == "another-attempt"


def test_the_claim_is_renewed_as_granting_begins(client, isolated_app_database, monkeypatch):
    """A slow acceptance keeps its claim through its grant steps: each granting step moves the claim's end on, so a
    retry can't take it over while the earlier attempt is still writing. The clock advances a minute per read."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    start, reads = datetime.now(timezone.utc), []

    def clock():
        reads.append(1)
        return start + timedelta(minutes=len(reads))

    monkeypatch.setattr(invite_acceptance, "_now", clock)
    seen = []
    original = provider_client_requests.attach_pending_requests

    async def look(*args, **kwargs):
        seen.append(db.invites.find_one({"id": invite_id})["accept_claim"])
        return await original(*args, **kwargs)

    monkeypatch.setattr(provider_client_requests, "attach_pending_requests", look)
    assert _accept(client, token).status_code == 200
    claim = seen[0]
    # Clock reads: 1 the claim, 2 granting before the new account, 3 granting before the membership.
    renewed = invite_acceptance._as_utc(claim["until"])
    expected = start + timedelta(minutes=3, seconds=invite_acceptance.CLAIM_SECONDS)
    assert abs((renewed - expected).total_seconds()) < 0.01   # BSON keeps milliseconds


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


def test_the_claim_is_never_shown_to_the_invitee(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"status": "accepting", "accept_claim": {
        "id": "lapsed", "at": datetime.now(timezone.utc), "until": datetime.now(timezone.utc) - timedelta(seconds=1),
        "granted": True}}})
    shown = client.get(f"/api/invites/verify?token={token}")
    assert shown.status_code == 200 and "accept_claim" not in shown.json()


def test_an_expiry_never_overwrites_a_revoke(client, isolated_app_database, app, monkeypatch):
    """Accept judges expiry only once it holds the claim, so a revoke that lands just before the claim of an expired
    invitation stays revoked: the claim fails, and nothing marks it expired. On main the expiry write matched the id
    alone, after the status check."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})
    revoked = _before_the_claim(monkeypatch,
                                lambda: _send(app, "POST", f"/api/invites/{invite_id}/revoke", headers=MANAGER))

    answer = _accept(client, token)

    assert revoked[0].status_code == 200, revoked[0].text
    assert answer.status_code == 410 and answer.json()["detail"] == NO_LONGER_VALID
    assert db.invites.find_one({"id": invite_id})["status"] == "revoked"
    _granted_nothing(db, invite_id)


def test_the_invitation_page_never_marks_a_revoked_invitation_expired(client, isolated_app_database, monkeypatch):
    """As on accept: the page marks a lapsed invitation expired only while it is still pending."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})
    original, calls = invites_route._now_utc, []

    def revoked_meanwhile():
        if not calls:   # the page's first clock read is its expiry comparison, after its status check
            db.invites.update_one({"id": invite_id, "status": "pending"}, {"$set": {"status": "revoked"}})
        calls.append(1)
        return original()

    monkeypatch.setattr(invites_route, "_now_utc", revoked_meanwhile)
    answer = client.get(f"/api/invites/verify?token={token}")
    assert answer.status_code == 410 and answer.json()["detail"] == "This invitation has expired"   # reached the write
    assert db.invites.find_one({"id": invite_id})["status"] == "revoked"
