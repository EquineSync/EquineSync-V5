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
    """The revoked half: a revoked link gets NO_LONGER_VALID. The failed-claim half (a revoke landing just before the
    claim) is the test above, which asserts the same answer."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    assert client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER).status_code == 200
    plain = _accept(client, token)
    assert plain.status_code == 410 and plain.json()["detail"] == NO_LONGER_VALID
    _granted_nothing(db, invite_id)


# ---------------------------------------------------------------- once claimed, revoke and resend refuse

def test_a_revoke_right_after_the_claim_is_refused_and_the_acceptance_is_whole(client, isolated_app_database, app,
                                                                               monkeypatch):
    """The lead's case at its first instant: the revoke lands just after the claim, before the account is written."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    original, revoked = invite_acceptance.Acceptance.claim, []

    async def claim_then_revoke(self, invite):
        row = await original(self, invite)
        if not revoked:
            revoked.append(await _send(app, "POST", f"/api/invites/{invite_id}/revoke", headers=MANAGER))
        return row

    monkeypatch.setattr(invite_acceptance.Acceptance, "claim", claim_then_revoke)
    answer = _accept(client, token)

    assert answer.status_code == 200, answer.text
    assert revoked[0].status_code == 409 and revoked[0].json()["detail"] == invite_acceptance.BEING_ACCEPTED
    _granted_once(db, invite_id)


def test_a_revoke_between_the_claim_and_the_grants_is_refused_and_the_acceptance_is_whole(
        client, isolated_app_database, app, monkeypatch):
    """The lead's case, mid-way: the revoke lands after the account is written and before the membership and grants.
    It is refused, and the invitation ends fully accepted: one account, one membership, the lease active. On main the
    revoke succeeded and was then overwritten."""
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
    monkeypatch.setattr(outbound_invites, "enabled", lambda: True)   # tests run with limits off; this one counts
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
    through its grants; only then does A try to claim. A's claim fails (B's is live), and B finishes alone. B is held
    in its grants until A's claim attempt has completed, whatever its outcome, so the order never depends on timing."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    b_answer, b_errors, b_in_grants, a_tried = [], [], asyncio.Event(), asyncio.Event()
    original_upsert, original_claim = invites_route.upsert_invite_membership, invite_acceptance.Acceptance.claim
    held_b, claims = [], []

    async def b_pauses_in_its_grants(*args, **kwargs):
        if not held_b:   # B's first grant step: wait here, holding its claim, until A has tried to claim
            held_b.append(1)
            b_in_grants.set()
            await asyncio.wait_for(a_tried.wait(), timeout=10)
        return await original_upsert(*args, **kwargs)

    async def b():
        try:
            b_answer.append(await _send(app, "POST", "/api/invites/accept", json={"token": token, "password": PASSWORD}))
        except BaseException as error:   # reported below rather than lost on the app's loop
            b_errors.append(error)

    async def claim(self, invite):
        claims.append(1)
        if len(claims) > 1:   # B's own claim
            return await original_claim(self, invite)
        asyncio.get_running_loop().create_task(b())   # A has read the invitation as pending; B goes first
        await asyncio.wait_for(b_in_grants.wait(), timeout=10)
        try:
            return await original_claim(self, invite)
        finally:
            a_tried.set()   # B goes on once A's claim attempt has completed

    monkeypatch.setattr(invites_route, "upsert_invite_membership", b_pauses_in_its_grants)
    monkeypatch.setattr(invite_acceptance.Acceptance, "claim", claim)

    a_answer = _accept(client, token)

    assert a_answer.status_code == 410 and a_answer.json()["detail"] == NO_LONGER_VALID, a_answer.text
    for _ in range(100):   # B finishes on the app's own loop
        if b_answer or b_errors:
            break
        time.sleep(0.1)
    assert not b_errors, b_errors
    assert b_answer and b_answer[0].status_code == 200, b_answer and b_answer[0].text
    _granted_once(db, invite_id)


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


def _fails_once(monkeypatch, module, name, what):
    original, calls = getattr(module, name), []

    async def fails_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError(what)
        return await original(*args, **kwargs)

    monkeypatch.setattr(module, name, fails_once)


def _settled_accepted(db, invite_id, user_id):
    stored = db.invites.find_one({"id": invite_id})
    assert (stored["status"], stored.get("accepted_incomplete"), stored.get("accepted_user_id")) == \
        ("accepted", True, user_id), stored
    assert invite_acceptance.CLAIM_FIELD not in stored
    return stored


def test_a_failure_after_granting_began_is_settled_as_accepted_never_revoked_half_done(client, isolated_app_database,
                                                                                      monkeypatch):
    """The account and membership are written, then a grant step fails. Giving the claim back would let the barn
    revoke an invitation that already granted access, so the acceptance is settled as what it is: accepted, marked
    incomplete, for that account, and audited. The link opens nothing more, so it can never bring back access later."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    _fails_once(monkeypatch, provider_client_requests, "attach_pending_requests", "provider requests unavailable")
    with pytest.raises(RuntimeError):
        _accept(client, token)

    user = db.users.find_one({"email": EMAIL})
    _settled_accepted(db, invite_id, user["id"])
    assert db[MEMBERSHIP_COLLECTION].count_documents({"barn_id": BARN, "user_id": user["id"]}) == 1
    audited = db.audit_log.find_one({"action": "invite.accepted", "resource_id": invite_id}, {"_id": 0})
    assert audited["barn_id"] == BARN and audited["metadata"] == {"role": "horse_owner", "incomplete": True}
    assert client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER).status_code == 404
    assert client.post(f"/api/invites/{invite_id}/resend", headers=MANAGER).status_code == 400
    again = _accept(client, token)
    assert again.status_code == 410 and again.json()["detail"] == NO_LONGER_VALID
    page = client.get(f"/api/invites/verify?token={token}")
    assert page.status_code == 410 and page.json()["detail"] == "This invitation is accepted"
    assert db.users.count_documents({"email": EMAIL}) == 1


def test_an_existing_accounts_failure_after_its_membership_is_settled_as_accepted(client, isolated_app_database,
                                                                                 monkeypatch):
    """An account from another barn wrote only its membership here: that membership is the access, so the
    invitation is accepted, incomplete, for that account."""
    db = isolated_app_database
    _world(db)
    db.users.insert_one({"id": "known_r001", "email": EMAIL, "full_name": "Known", "role": "horse_owner",
                         "barn_id": "elsewhere", "workspace": "barn", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult", "password_hash": hash_pwd(PASSWORD)})
    invite_id, token = _invite(client)
    _fails_once(monkeypatch, provider_client_requests, "attach_pending_requests", "provider requests unavailable")
    with pytest.raises(RuntimeError):
        _accept(client, token)

    _settled_accepted(db, invite_id, "known_r001")
    assert db[MEMBERSHIP_COLLECTION].count_documents({"barn_id": BARN, "user_id": "known_r001"}) == 1


def test_a_private_account_moved_in_before_a_failure_is_settled_as_accepted(client, isolated_app_database, monkeypatch):
    """An account still in its private workspace is moved into the barn, then the membership write fails. Being
    moved in is access, so the invitation is accepted, incomplete, for that account."""
    db = isolated_app_database
    _world(db)
    db.users.insert_one({"id": "private_r001", "email": EMAIL, "full_name": "Private", "role": "horse_owner",
                         "barn_id": "ws_private_r001", "workspace": "private", "email_verified": True,
                         "account_status": "active", "role_status": "active", "minor_status": "adult",
                         "password_hash": hash_pwd(PASSWORD)})
    invite_id, token = _invite(client)
    _fails_once(monkeypatch, invites_route, "upsert_invite_membership", "membership write unavailable")
    with pytest.raises(RuntimeError):
        _accept(client, token)

    assert db.users.find_one({"id": "private_r001"})["joined_via_invite_id"] == invite_id
    assert db[MEMBERSHIP_COLLECTION].count_documents({"barn_id": BARN}) == 0
    _settled_accepted(db, invite_id, "private_r001")


class _Users:
    """The users collection, with an insert that fails: after landing (an acknowledgement lost), or before."""

    def __init__(self, real, lands):
        self.real, self.lands = real, lands

    def __getattr__(self, name):
        return getattr(self.real, name)

    async def insert_one(self, document, *args, **kwargs):
        if self.lands:
            await self.real.insert_one(document, *args, **kwargs)
        raise RuntimeError("acknowledgement lost" if self.lands else "insert refused")


def test_a_new_account_that_landed_before_a_failure_is_settled_as_accepted(client, isolated_app_database, monkeypatch):
    """The new account's write landed but its acknowledgement was lost, so no membership followed. The account is in
    the invitation's barn, which is access: accepted, incomplete, for that account."""
    import core.db

    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    monkeypatch.setitem(core.db.db.__dict__, "users", _Users(core.db.db.users, lands=True))
    with pytest.raises(RuntimeError):
        _accept(client, token)
    monkeypatch.delitem(core.db.db.__dict__, "users")

    user = db.users.find_one({"email": EMAIL})
    assert user and db[MEMBERSHIP_COLLECTION].count_documents({"barn_id": BARN}) == 0
    _settled_accepted(db, invite_id, user["id"])


def test_a_grant_write_that_failed_with_nothing_landed_waits_for_its_claim_to_lapse(client, isolated_app_database,
                                                                                   monkeypatch):
    """Granting was recorded on the claim, and the new account's write raised with nothing landed yet. A write that
    raised can still land (an acknowledgement lost, a server still applying it), so its claim isn't given back at once:
    it is left to lapse, and the barn is told it is being accepted. Once it lapses, nothing grants access, so the
    invitation is the barn's again: revoke works, leaving zero grants."""
    import core.db

    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    monkeypatch.setitem(core.db.db.__dict__, "users", _Users(core.db.db.users, lands=False))
    with pytest.raises(RuntimeError):
        _accept(client, token)
    monkeypatch.delitem(core.db.db.__dict__, "users")

    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "accepting" and stored[invite_acceptance.CLAIM_FIELD]["granted"] is True, stored
    held = client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER)
    assert held.status_code == 409 and held.json()["detail"] == invite_acceptance.BEING_ACCEPTED
    _lapse(db, invite_id)
    assert client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER).status_code == 200
    _granted_nothing(db, invite_id)


def test_a_renewal_that_fails_before_any_grant_write_gives_the_claim_back_at_once(client, isolated_app_database,
                                                                                monkeypatch):
    """granting() records the grant on the claim and renews it just before the grant write. If that write raises, the
    grant write was never sent, so nothing can land: the claim is given back at once, and the barn can revoke."""
    import core.db

    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    real = core.db.db.invites

    class Invites:
        def __getattr__(self, name):
            return getattr(real, name)

        async def update_one(self, filter, update, *args, **kwargs):
            if f"{invite_acceptance.CLAIM_FIELD}.granted" in (update.get("$set") or {}):
                raise RuntimeError("renewal unavailable")
            return await real.update_one(filter, update, *args, **kwargs)

    monkeypatch.setitem(core.db.db.__dict__, "invites", Invites())
    with pytest.raises(RuntimeError):
        _accept(client, token)
    monkeypatch.delitem(core.db.db.__dict__, "invites")

    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "pending" and invite_acceptance.CLAIM_FIELD not in stored, stored
    assert client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER).status_code == 200
    _granted_nothing(db, invite_id)


def test_a_grant_write_the_database_refused_gives_the_claim_back_at_once(client, isolated_app_database, monkeypatch):
    """The new account's insert was refused by the database itself (a write error): it did not and will not land, so
    there is nothing to wait for. The claim is given back at once, and the barn can revoke."""
    import core.db
    from pymongo.errors import WriteError

    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    real = core.db.db.users

    class Refused:
        def __getattr__(self, name):
            return getattr(real, name)

        async def insert_one(self, document, *args, **kwargs):
            raise WriteError("Document failed validation", 121)

    monkeypatch.setitem(core.db.db.__dict__, "users", Refused())
    with pytest.raises(WriteError):
        _accept(client, token)
    monkeypatch.delitem(core.db.db.__dict__, "users")

    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "pending" and invite_acceptance.CLAIM_FIELD not in stored, stored
    assert client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER).status_code == 200
    _granted_nothing(db, invite_id)


def test_a_grant_write_that_may_have_been_applied_keeps_its_claim_even_on_a_server_error(client, isolated_app_database,
                                                                                         monkeypatch):
    """A server error labelled retryable (here a mongos losing the shard's reply) does not say the write was refused:
    the shard may be applying it. The claim is left to lapse, as for any grant write that may still land."""
    import core.db
    from pymongo.errors import OperationFailure

    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    real = core.db.db.users

    class MaybeApplied:
        def __getattr__(self, name):
            return getattr(real, name)

        async def insert_one(self, document, *args, **kwargs):
            raise OperationFailure("shard reply lost", 262, {"errorLabels": ["RetryableWriteError"]})

    monkeypatch.setitem(core.db.db.__dict__, "users", MaybeApplied())
    with pytest.raises(OperationFailure):
        _accept(client, token)
    monkeypatch.delitem(core.db.db.__dict__, "users")

    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "accepting" and stored[invite_acceptance.CLAIM_FIELD]["granted"] is True, stored


def test_a_write_error_labelled_retryable_keeps_its_claim(client, isolated_app_database, monkeypatch):
    """A write error is taken as a refusal only when the database doesn't label it retryable: a labelled one may
    follow a write that was applied, so the claim is left to lapse."""
    import core.db
    from pymongo.errors import WriteError

    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    real = core.db.db.users

    class Labelled:
        def __getattr__(self, name):
            return getattr(real, name)

        async def insert_one(self, document, *args, **kwargs):
            raise WriteError("interrupted", 11602, {"errorLabels": ["RetryableWriteError"]})

    monkeypatch.setitem(core.db.db.__dict__, "users", Labelled())
    with pytest.raises(WriteError):
        _accept(client, token)
    monkeypatch.delitem(core.db.db.__dict__, "users")

    assert db.invites.find_one({"id": invite_id})["status"] == "accepting"


def test_the_settle_on_the_way_out_has_its_own_bound(client, isolated_app_database, monkeypatch):
    """The settle that runs as a request ends is bounded too, so a database that stops answering can't hold the request
    open past its claim. A settle cut off this way leaves the claim to lapse."""
    import time

    import anyio
    import core.db

    monkeypatch.setattr(invite_acceptance, "SETTLE_SECONDS", 0.2, raising=False)
    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    row = db.invites.find_one({"id": invite_id}, {"_id": 0})
    real = core.db.db.invites

    class Invites:
        def __getattr__(self, name):
            return getattr(real, name)

        async def find_one(self, filter, *args, **kwargs):
            if filter.get("status") == invite_acceptance.ACCEPTING:   # the settle's read, and the database stops
                await anyio.sleep(12)
            return await real.find_one(filter, *args, **kwargs)

    async def refused_then_settled():
        started = time.monotonic()
        try:
            async with invite_acceptance.Acceptance(_DbWith(Invites())) as acceptance:
                await acceptance.claim(row)
                raise RuntimeError("refused before granting")
        except RuntimeError:
            pass
        return time.monotonic() - started

    elapsed = client.portal.call(refused_then_settled)
    assert elapsed < 6, elapsed
    assert db.invites.find_one({"id": invite_id})["status"] == "accepting"   # left to lapse, settled later


def _lapse(db, invite_id):
    """The claim's time runs out, as it would CLAIM_SECONDS after its last renewal."""
    db.invites.update_one({"id": invite_id},
                          {"$set": {f"{invite_acceptance.CLAIM_FIELD}.until": datetime.now(timezone.utc) - timedelta(seconds=1)}})


def test_an_account_insert_in_flight_at_the_cut_off_is_read_only_after_its_claim_lapses(client, isolated_app_database,
                                                                                       monkeypatch):
    """The request is stopped at its bound while the new account's insert is still on its way; the insert lands after.
    Its claim is left to lapse rather than given back, so nothing reads what it wrote until the write has landed. Once
    it lapses, the barn's list finds the account and settles the invitation as accepted, never pending with an
    account behind it."""
    import threading

    import core.db

    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    end_now, _ = _bound_ends_when_told(monkeypatch)
    real, lands, abandoned, landing = core.db.db.users, threading.Event(), [], []

    class InFlight:
        def __getattr__(self, name):
            return getattr(real, name)

        async def insert_one(self, document, *args, **kwargs):
            copy = dict(document)

            def server_applies_it_later():
                lands.wait(10)
                if not abandoned:
                    db.users.insert_one(copy)

            landing.append(threading.Thread(target=server_applies_it_later, daemon=True))
            landing[0].start()
            end_now()   # the request is stopped at its bound while the insert is on its way
            await asyncio.sleep(30)

    monkeypatch.setitem(core.db.db.__dict__, "users", InFlight())
    try:
        with pytest.raises(TimeoutError):
            _accept(client, token)
        monkeypatch.delitem(core.db.db.__dict__, "users")
        stored = db.invites.find_one({"id": invite_id})
        assert stored["status"] == "accepting", stored   # given back here, it would be pending with an account landing
        assert client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER).status_code == 409
    except BaseException:
        abandoned.append(1)   # a failed test never lets the insert land in a later test's database
        raise
    finally:
        lands.set()
        if landing:
            landing[0].join(5)
    user = db.users.find_one({"email": EMAIL})
    assert user and user["via_invite_id"] == invite_id
    _lapse(db, invite_id)
    assert client.get("/api/invites", headers=MANAGER).status_code == 200
    _settled_accepted(db, invite_id, user["id"])
    assert client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER).status_code == 404


def test_a_cancelled_acceptance_that_began_granting_keeps_its_claim_until_it_lapses(client, isolated_app_database):
    """Cancelled after granting began, with no access visible yet: a grant write it sent may still land, so its claim
    is left to lapse instead of being given back."""
    import anyio
    import core.db

    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    row = db.invites.find_one({"id": invite_id}, {"_id": 0})
    holder = {}

    async def cancelled_after_granting_began():
        with anyio.CancelScope() as scope:
            async with invite_acceptance.Acceptance(core.db.db) as acceptance:
                await acceptance.claim(row)
                holder["claim_id"] = acceptance.claim_id
                await acceptance.granting("someone_r001")
                scope.cancel()
                await anyio.sleep(5)   # cancelled here, as a grant write would be

    client.portal.call(cancelled_after_granting_began)
    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "accepting" and stored[invite_acceptance.CLAIM_FIELD]["id"] == holder["claim_id"], stored


def test_a_lapsed_claim_renewed_while_it_is_being_settled_stays_its_holders(client, isolated_app_database):
    """A sweep reads a lapsed claim; before it writes, the claim's holder renews it at its next grant step. The
    sweep settles only the claim as it read it, so it leaves the renewed claim alone, and the holder goes on to
    finish."""
    import core.db

    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    row = db.invites.find_one({"id": invite_id}, {"_id": 0})

    async def renewed_mid_settle():
        holder = invite_acceptance.Acceptance(core.db.db)
        await holder.claim(row)
        _lapse(db, invite_id)
        lapsed = await core.db.db.invites.find_one({"id": invite_id}, {"_id": 0})
        assert invite_acceptance.claim_lapsed(lapsed)

        class Invites:
            def __getattr__(self, name):
                return getattr(core.db.db.invites, name)

            async def find_one(self, *args, **kwargs):
                found = await core.db.db.invites.find_one(*args, **kwargs)
                await holder.granting("someone_r001")   # the holder's next grant step renews the claim meanwhile
                return found

        after = await invite_acceptance.settle_lapsed(_DbWith(Invites()), lapsed)
        holder.finish(await core.db.db.invites.update_one(holder.held(), {
            "$set": {"status": "accepted"}, "$unset": {invite_acceptance.CLAIM_FIELD: ""}}))
        return after, holder.claim_id

    after, claim_id = client.portal.call(renewed_mid_settle)
    assert after["status"] == "accepting" and after[invite_acceptance.CLAIM_FIELD]["id"] == claim_id, after
    assert db.invites.find_one({"id": invite_id})["status"] == "accepted"


class _DbWith:
    """The app's database, with ``invites`` replaced; everything else, ``db[name]`` included, is the real one."""

    def __init__(self, invites):
        self.invites = invites

    def __getattr__(self, name):
        import core.db
        return getattr(core.db.db, name)

    def __getitem__(self, name):
        import core.db
        return core.db.db[name]


def test_a_lapsed_claim_with_an_account_renewed_while_it_is_being_settled_stays_its_holders(client,
                                                                                         isolated_app_database):
    """As above, after the holder has written the new account: the sweep reads a lapsed claim that granted, finds the
    account, and would settle the invitation as accepted, incomplete. The holder renews it meanwhile, at its next grant
    step, so the sweep leaves it alone and the holder finishes its acceptance whole."""
    import core.db

    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    row = db.invites.find_one({"id": invite_id}, {"_id": 0})

    async def renewed_mid_settle():
        holder = invite_acceptance.Acceptance(core.db.db)
        await holder.claim(row)
        await holder.granting("made_r001")
        db.users.insert_one({"id": "made_r001", "email": EMAIL, "full_name": "Made", "role": "horse_owner",
                             "barn_id": BARN, "via_invite_id": invite_id, "password_hash": hash_pwd(PASSWORD)})
        _lapse(db, invite_id)
        lapsed = await core.db.db.invites.find_one({"id": invite_id}, {"_id": 0})
        assert invite_acceptance.claim_lapsed(lapsed) and lapsed[invite_acceptance.CLAIM_FIELD]["granted"] is True

        class Invites:
            def __getattr__(self, name):
                return getattr(core.db.db.invites, name)

            async def find_one(self, *args, **kwargs):
                found = await core.db.db.invites.find_one(*args, **kwargs)
                await holder.granting("made_r001")   # the membership's grant step renews the claim meanwhile
                return found

        after = await invite_acceptance.settle_lapsed(_DbWith(Invites()), lapsed)
        holder.finish(await core.db.db.invites.update_one(holder.held(), {
            "$set": {"status": "accepted"}, "$unset": {invite_acceptance.CLAIM_FIELD: ""}}))
        return after, holder.claim_id

    after, claim_id = client.portal.call(renewed_mid_settle)
    assert after["status"] == "accepting" and after[invite_acceptance.CLAIM_FIELD]["id"] == claim_id, after
    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "accepted" and "accepted_incomplete" not in stored, stored


def test_a_claim_that_cant_be_settled_is_tried_once_and_the_sweep_ends(client, isolated_app_database, monkeypatch):
    """A lapsed claim whose settle keeps failing is tried once per sweep, so a sweep in batches always ends."""
    import core.db

    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    _stopped(db, invite_id, lapsed=True)
    tried = []

    async def never_settles(db_, row):
        tried.append(row["id"])
        raise RuntimeError("could not settle")

    monkeypatch.setattr(invite_acceptance, "settle_lapsed", never_settles)

    async def sweep():
        await asyncio.wait_for(invite_acceptance.release_lapsed(core.db.db, {"barn_id": BARN}, batch=1), 5)

    client.portal.call(sweep)
    assert tried == [invite_id]


def test_a_stopped_claim_with_no_deadline_is_settled_by_the_barns_list(client, isolated_app_database):
    """A claim with no deadline reads as lapsed (``claim_lapsed``), so the barn's list settles it too."""
    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    _stopped(db, invite_id, lapsed=True)
    db.invites.update_one({"id": invite_id}, {"$set": {f"{invite_acceptance.CLAIM_FIELD}.until": None}})

    listed = next(r for r in client.get("/api/invites", headers=MANAGER).json() if r["id"] == invite_id)
    assert listed["status"] == "pending"


def test_every_lapsed_claim_the_barns_list_shows_is_settled(client, isolated_app_database):
    """More lapsed claims than one batch: every row the list returns is settled, so none shows as being accepted with
    its Resend and Revoke hidden."""
    db = isolated_app_database
    _world(db)
    first, _ = _invite(client)
    doc = db.invites.find_one({"id": first}, {"_id": 0})
    db.invites.insert_many([{**doc, "id": f"inv_lapsed_{i}", "email": f"lapsed-{i}@example.com",
                             "token_hash": f"lapsed-hash-{i}"} for i in range(120)])
    now = datetime.now(timezone.utc)
    db.invites.update_many({"barn_id": BARN}, {"$set": {"status": "accepting", "accept_claim": {
        "id": "stopped", "at": now, "until": now - timedelta(seconds=1)}}})

    listed = client.get("/api/invites", headers=MANAGER)
    assert listed.status_code == 200, listed.text
    statuses = {r["status"] for r in listed.json()}
    assert len(listed.json()) == 121 and statuses == {"pending"}, statuses


def _stopped(db, invite_id, *, lapsed, granted=False, user_id=None, expired=False):
    """What a process that stopped mid-acceptance leaves: the claim, and (if it had begun) its granting record."""
    now = datetime.now(timezone.utc)
    claim = {"id": "stopped", "at": now, "until": now + timedelta(seconds=-1 if lapsed else invite_acceptance.CLAIM_SECONDS)}
    if granted:
        claim.update(granted=True, user_id=user_id)
    fields = {"status": "accepting", "accept_claim": claim}
    if expired:
        fields["expires_at"] = "2026-01-01T00:00:00+00:00"
    db.invites.update_one({"id": invite_id}, {"$set": fields})


def _stopped_after_its_account(db, invite_id):
    db.users.insert_one({"id": "made_r001", "email": EMAIL, "full_name": "Made", "role": "horse_owner", "barn_id": BARN,
                         "via_invite_id": invite_id, "password_hash": hash_pwd(PASSWORD)})
    _stopped(db, invite_id, lapsed=True, granted=True, user_id="made_r001")


def test_a_claim_left_by_a_stopped_process_holds_until_it_lapses_then_the_invitee_goes_on(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    _stopped(db, invite_id, lapsed=False)

    # Still held: the page says so, an accept fails its claim, and the barn is told it is being accepted.
    held = client.get(f"/api/invites/verify?token={token}")
    assert held.status_code == 409 and held.json()["detail"] == invite_acceptance.BEING_ACCEPTED_HERE
    still_held = _accept(client, token)
    assert still_held.status_code == 410 and still_held.json()["detail"] == NO_LONGER_VALID
    refused = client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER)
    assert refused.status_code == 409 and refused.json()["detail"] == invite_acceptance.BEING_ACCEPTED

    # Lapsed, having granted nothing: settled back to pending by the page, and the invitee accepts.
    db.invites.update_one({"id": invite_id}, {"$set": {"accept_claim.until": datetime.now(timezone.utc) - timedelta(seconds=1)}})
    assert client.get(f"/api/invites/verify?token={token}").status_code == 200
    assert _accept(client, token).status_code == 200
    _granted_once(db, invite_id)


def test_a_stopped_acceptance_that_wrote_an_account_is_settled_as_accepted_by_the_barns_list(client,
                                                                                            isolated_app_database):
    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    _stopped_after_its_account(db, invite_id)

    listed = next(r for r in client.get("/api/invites", headers=MANAGER).json() if r["id"] == invite_id)
    assert (listed["status"], listed.get("accepted_incomplete")) == ("accepted", True)
    _settled_accepted(db, invite_id, "made_r001")


def test_a_stopped_acceptance_that_wrote_an_account_is_settled_as_accepted_by_the_invitee(client, isolated_app_database):
    """Past expiry too: it is accepted, not expired, and the link answers as an accepted invitation does."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    _stopped_after_its_account(db, invite_id)
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})

    answer = _accept(client, token)

    assert answer.status_code == 410 and answer.json()["detail"] == NO_LONGER_VALID
    _settled_accepted(db, invite_id, "made_r001")


def test_a_stopped_claim_that_recorded_granting_but_wrote_nothing_is_the_barns_again(client, isolated_app_database):
    """The record says granting began; nothing exists from it. The barn's revoke settles it back to pending first,
    then revokes it, with zero grants."""
    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    _stopped(db, invite_id, lapsed=True, granted=True, user_id="never-made")

    assert client.post(f"/api/invites/{invite_id}/revoke", headers=MANAGER).status_code == 200
    assert db.invites.find_one({"id": invite_id})["status"] == "revoked"
    _granted_nothing(db, invite_id)


def test_a_link_replaced_while_its_stopped_claim_was_settled_is_never_claimed(client, isolated_app_database, monkeypatch):
    """Accept meets a claim a stopped process left; while it settles that claim, the barn resends the invitation (a new
    link). The old link must not then be claimed on the new link's behalf: accept answers as for an unknown link."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    _stopped(db, invite_id, lapsed=True)
    original = invite_acceptance.settle

    async def resent_meanwhile(*args, **kwargs):
        result = await original(*args, **kwargs)
        db.invites.update_one({"id": invite_id}, {"$set": {"token_hash": "resent-link"}})
        return result

    monkeypatch.setattr(invite_acceptance, "settle", resent_meanwhile)
    answer = _accept(client, token)

    assert answer.status_code == 404, answer.text
    stored = db.invites.find_one({"id": invite_id})
    assert (stored["status"], stored["token_hash"]) == ("pending", "resent-link")
    _granted_nothing(db, invite_id)


def test_the_page_never_shows_a_resent_invitation_to_the_old_link(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    _stopped(db, invite_id, lapsed=True)
    original = invite_acceptance.settle

    async def resent_meanwhile(*args, **kwargs):
        result = await original(*args, **kwargs)
        db.invites.update_one({"id": invite_id}, {"$set": {"token_hash": "resent-link"}})
        return result

    monkeypatch.setattr(invite_acceptance, "settle", resent_meanwhile)
    assert client.get(f"/api/invites/verify?token={token}").status_code == 404


def _bound_ends_when_told(monkeypatch):
    """Accept's bound (``REQUEST_SECONDS``) as the route sets it, ended when the test says: at the stalled step, so how
    long the steps before it take on this machine never decides where the request is stopped. Returns the function
    that ends it now, and the delays the route asked for."""
    import anyio
    from contextlib import contextmanager

    scopes, delays = [], []

    @contextmanager
    def fail_after(delay, shield=False):
        delays.append(delay)
        with anyio.fail_after(delay, shield) as scope:
            scopes.append(scope)
            yield scope

    class Anyio:
        def __getattr__(self, name):
            return getattr(anyio, name)

    patched = Anyio()
    patched.fail_after = fail_after
    monkeypatch.setattr(invites_route, "anyio", patched)

    def end_now():
        scopes[-1].deadline = anyio.current_time()

    return end_now, delays


def test_an_acceptance_never_outlives_its_claim(client, isolated_app_database, monkeypatch):
    """A request is stopped at its bound, which is shorter than its claim (here the bound is ended while a grant step
    stalls), and its claim is settled on what it wrote. No other request can settle the claim while this one may
    still write, because this one never runs that long."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    end_now, delays = _bound_ends_when_told(monkeypatch)
    original, wrote = invites_route.upsert_invite_membership, []

    async def stalls(*args, **kwargs):
        end_now()
        await asyncio.sleep(5)
        wrote.append(1)
        return await original(*args, **kwargs)

    monkeypatch.setattr(invites_route, "upsert_invite_membership", stalls)
    with pytest.raises(TimeoutError):
        _accept(client, token)

    assert delays == [invite_acceptance.REQUEST_SECONDS] and invite_acceptance.REQUEST_SECONDS < invite_acceptance.CLAIM_SECONDS
    # the settle on the way out has its own bound, and the two together fit inside the claim
    assert invite_acceptance.REQUEST_SECONDS + invite_acceptance.SETTLE_SECONDS <= invite_acceptance.CLAIM_SECONDS
    assert wrote == [] and db[MEMBERSHIP_COLLECTION].count_documents({"barn_id": BARN}) == 0
    _settled_accepted(db, invite_id, db.users.find_one({"email": EMAIL})["id"])   # its account is in the barn


def test_one_claim_that_cant_be_settled_never_breaks_the_barns_list(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db)
    first, _ = _invite(client)
    second, _ = _invite(client, email="second-r001@example.com")
    _stopped(db, first, lapsed=True)
    _stopped(db, second, lapsed=True)
    original = invite_acceptance.settle_lapsed

    async def first_fails(db_, row):
        if row["id"] == first:
            raise RuntimeError("could not settle")
        return await original(db_, row)

    monkeypatch.setattr(invite_acceptance, "settle_lapsed", first_fails)
    listed = client.get("/api/invites", headers=MANAGER)

    assert listed.status_code == 200, listed.text
    statuses = {r["id"]: r["status"] for r in listed.json()}
    assert statuses == {first: "accepting", second: "pending"}


def test_the_page_says_being_accepted_when_an_acceptance_claims_it_mid_check(client, isolated_app_database, monkeypatch):
    """The page reads an expired invitation; before its expiry write, an acceptance claims it. The page says it is
    being accepted, never "This invitation is accepting"."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})
    original, calls = invites_route._now_utc, []

    def claimed_meanwhile():
        if not calls:
            _claim_lands_now(db, invite_id)
        calls.append(1)
        return original()

    monkeypatch.setattr(invites_route, "_now_utc", claimed_meanwhile)
    answer = client.get(f"/api/invites/verify?token={token}")
    assert answer.status_code == 409 and answer.json()["detail"] == invite_acceptance.BEING_ACCEPTED_HERE, answer.text


def test_a_lapsed_claim_that_granted_nothing_is_the_barns_to_withdraw_again(client, isolated_app_database):
    """A process stopped after claiming and before granting anything. Once the claim lapses, the invitation is the
    barn's again: revoke works, leaving zero grants."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    _stopped(db, invite_id, lapsed=True)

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
    _stopped(db, invite_id, lapsed=True)

    listed = next(r for r in client.get("/api/invites", headers=MANAGER).json() if r["id"] == invite_id)
    assert listed["status"] == "pending"


def test_a_lapsed_claim_that_granted_nothing_can_be_resent(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    _stopped(db, invite_id, lapsed=True)

    resent = client.post(f"/api/invites/{invite_id}/resend", headers=MANAGER)
    assert resent.status_code == 200, resent.text
    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "pending" and invite_acceptance.CLAIM_FIELD not in stored


def test_accept_expires_a_lapsed_claim_that_granted_nothing(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    _stopped(db, invite_id, lapsed=True, expired=True)
    answer = _accept(client, token)
    assert answer.status_code == 410 and answer.json()["detail"] == "Invitation expired"
    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "expired" and invite_acceptance.CLAIM_FIELD not in stored
    _granted_nothing(db, invite_id)


def test_the_page_expires_a_lapsed_claim_that_granted_nothing(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    _stopped(db, invite_id, lapsed=True, expired=True)
    answer = client.get(f"/api/invites/verify?token={token}")
    assert answer.status_code == 410 and answer.json()["detail"] == "This invitation has expired"
    assert db.invites.find_one({"id": invite_id})["status"] == "expired"


def test_expiry_is_judged_on_the_invitation_as_claimed(client, isolated_app_database, monkeypatch):
    """The checks run on the claimed invitation, not the first read: one whose expiry passed between accept's read
    and its claim is refused as expired, with nothing written."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)

    async def expired_meanwhile():
        db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})

    _before_the_claim(monkeypatch, expired_meanwhile)
    answer = _accept(client, token)

    assert answer.status_code == 410 and answer.json()["detail"] == "Invitation expired", answer.text
    assert db.invites.find_one({"id": invite_id})["status"] == "expired"
    _granted_nothing(db, invite_id)


def test_an_invitation_that_expired_before_its_claim_is_judged_expired_before_any_other_check(
        client, isolated_app_database, monkeypatch):
    """The claimed invitation's deadline is the first check after the claim. An invitation whose expiry passed between
    accept's read and its claim is answered as expired, and ends expired, even when the request would be refused for
    another reason (here a password too short for a new account). Judged on the first read instead, that refusal
    would answer and give the claim back, leaving an expired invitation pending."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)

    async def expired_meanwhile():
        db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})

    _before_the_claim(monkeypatch, expired_meanwhile)
    answer = _accept(client, token, password="short")

    assert answer.status_code == 410 and answer.json()["detail"] == "Invitation expired", answer.text
    row = db.invites.find_one({"id": invite_id})
    assert row["status"] == "expired" and "accept_claim" not in row
    _granted_nothing(db, invite_id)


def test_a_cancelled_acceptance_still_gives_its_claim_back(client, isolated_app_database):
    """Cancellation (a client gone, a shutdown) must not skip settling the claim: the settle is shielded. The settling
    write here yields before it records anything, so an unshielded settle would be cancelled at that point."""
    import anyio
    import core.db

    db = isolated_app_database
    _world(db)
    invite_id, _ = _invite(client)
    row = db.invites.find_one({"id": invite_id}, {"_id": 0})
    settled = []

    class Invites:
        def __getattr__(self, name):
            return getattr(core.db.db.invites, name)

        async def update_one(self, *args, **kwargs):
            await anyio.sleep(0)   # a cancelled, unshielded caller stops here
            settled.append(1)
            return await core.db.db.invites.update_one(*args, **kwargs)

    class Db:
        invites = Invites()

        def __getattr__(self, name):
            return getattr(core.db.db, name)

    async def cancelled_after_its_claim():
        with anyio.CancelScope() as scope:
            async with invite_acceptance.Acceptance(Db()) as acceptance:
                await acceptance.claim(row)
                scope.cancel()
                await anyio.sleep(5)   # cancelled here, before anything is granted

    client.portal.call(cancelled_after_its_claim)
    assert settled == [1]
    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "pending" and invite_acceptance.CLAIM_FIELD not in stored


def test_a_deadline_that_passes_before_the_first_grant_write_writes_nothing(client, isolated_app_database, monkeypatch):
    """The deadline is judged again just before the first write that grants access: a request whose invitation
    expired while it was being checked writes nothing and expires the invitation. (Once it has begun writing, it
    completes as one acceptance.)"""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    original, reads = invite_acceptance._now, []

    def clock():   # the claim reads the real time; every later read is after the invitation's deadline
        reads.append(1)
        return original() if len(reads) == 1 else original() + timedelta(days=30)

    monkeypatch.setattr(invite_acceptance, "_now", clock)
    answer = _accept(client, token)

    assert answer.status_code == 410 and answer.json()["detail"] == "Invitation expired", answer.text
    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "expired" and invite_acceptance.CLAIM_FIELD not in stored
    _granted_nothing(db, invite_id)


def test_a_claim_whose_acknowledgement_was_lost_is_given_back(client, isolated_app_database, monkeypatch):
    """The claim's write landed but its answer never came back: the request still knows which claim it tried, so on
    its way out it gives that claim back rather than leaving the invitation held."""
    import core.db

    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    real = core.db.db.invites

    class Invites:
        def __getattr__(self, name):
            return getattr(real, name)

        async def find_one_and_update(self, *args, **kwargs):
            await real.find_one_and_update(*args, **kwargs)
            raise RuntimeError("acknowledgement lost")

    monkeypatch.setitem(core.db.db.__dict__, "invites", Invites())
    with pytest.raises(RuntimeError):
        _accept(client, token)
    monkeypatch.delitem(core.db.db.__dict__, "invites")

    stored = db.invites.find_one({"id": invite_id})
    assert stored["status"] == "pending" and invite_acceptance.CLAIM_FIELD not in stored
    _granted_nothing(db, invite_id)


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
    # Clock reads: 1 the claim, 2 the deadline check before the first grant, 3 granting before the new account,
    # 4 granting before the membership.
    renewed = invite_acceptance._as_utc(claim["until"])
    expected = start + timedelta(minutes=4, seconds=invite_acceptance.CLAIM_SECONDS)
    assert abs((renewed - expected).total_seconds()) < 0.01   # BSON keeps milliseconds


def test_the_last_write_marks_accepted_only_under_its_own_claim(client, isolated_app_database, monkeypatch):
    """A guard on the last write's filter. The claim is swapped mid-way (no live path does this now; a request never
    outlives its claim), and the last write must then change nothing. On main that write matched the id alone."""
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


def test_the_invitation_page_never_expires_a_link_resent_meanwhile(client, isolated_app_database, monkeypatch):
    """The page reads an expired invitation; before it marks it expired, the barn resends it (a new link and a new
    deadline). The expiry write matches only the deadline the page saw, so the resent invitation stays pending, and the
    old link is answered as no link at all, as when a resend replaces it during a settle."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})
    fresh = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    original, calls = invites_route._now_utc, []

    def resent_meanwhile():
        if not calls:   # the page's first clock read is its expiry comparison
            db.invites.update_one({"id": invite_id}, {"$set": {"token_hash": "resent-link", "expires_at": fresh}})
        calls.append(1)
        return original()

    monkeypatch.setattr(invites_route, "_now_utc", resent_meanwhile)
    answer = client.get(f"/api/invites/verify?token={token}")
    assert answer.status_code == 404 and answer.json()["detail"] == "Invalid invitation link", answer.text
    stored = db.invites.find_one({"id": invite_id})
    assert (stored["status"], stored["expires_at"]) == ("pending", fresh)


def test_the_page_says_expired_when_its_own_link_is_still_pending_after_its_expiry_write(client, isolated_app_database,
                                                                                         monkeypatch):
    """The page reads an expired invitation, and its expiry write finds it still pending on the same link (an
    acceptance claimed it and gave it back meanwhile). The link did expire, so the page says so; only a link a resend
    replaced is answered as no link at all."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})

    async def still_pending(*args, **kwargs):
        return "pending"

    monkeypatch.setattr(invite_acceptance, "expire", still_pending)
    answer = client.get(f"/api/invites/verify?token={token}")
    assert answer.status_code == 410 and answer.json()["detail"] == "This invitation has expired", answer.text


def test_the_page_answers_its_own_link_as_it_now_stands_after_its_expiry_write(client, isolated_app_database,
                                                                                monkeypatch):
    """As above, but the barn revoked the invitation before the page looked again: the page says it is revoked."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})

    async def pending_then_revoked(*args, **kwargs):
        db.invites.update_one({"id": invite_id}, {"$set": {"status": "revoked"}})
        return "pending"

    monkeypatch.setattr(invite_acceptance, "expire", pending_then_revoked)
    answer = client.get(f"/api/invites/verify?token={token}")
    assert answer.status_code == 410 and answer.json()["detail"] == "This invitation is revoked", answer.text


def test_the_page_answers_a_replaced_link_as_no_link_even_while_the_new_one_is_being_accepted(client,
                                                                                               isolated_app_database,
                                                                                               monkeypatch):
    """The page reads an expired invitation; before its expiry write, the barn resends it and the new link is claimed.
    The old link is no link at all (404), not an invitation being accepted."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})

    async def resent_then_claimed(*args, **kwargs):
        now = datetime.now(timezone.utc)
        db.invites.update_one({"id": invite_id}, {"$set": {"token_hash": "resent-link", "status": "accepting",
            "accept_claim": {"id": "new-link", "at": now, "until": now + timedelta(seconds=300)}}})
        return "accepting"

    monkeypatch.setattr(invite_acceptance, "expire", resent_then_claimed)
    answer = client.get(f"/api/invites/verify?token={token}")
    assert answer.status_code == 404 and answer.json()["detail"] == "Invalid invitation link", answer.text


def test_the_page_answers_a_replaced_link_as_no_link_even_when_the_new_one_reads_expired(client, isolated_app_database,
                                                                                         monkeypatch):
    """As above, but the expiry write's fallback read finds the replacement expired. A link a resend replaced is no
    link at all, whatever the replacement's status, so the page checks its own link whatever the expiry write says."""
    db = isolated_app_database
    _world(db)
    invite_id, token = _invite(client)
    db.invites.update_one({"id": invite_id}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})

    async def resent_then_expired(*args, **kwargs):
        db.invites.update_one({"id": invite_id}, {"$set": {"token_hash": "resent-link", "status": "expired"}})
        return "expired"

    monkeypatch.setattr(invite_acceptance, "expire", resent_then_expired)
    answer = client.get(f"/api/invites/verify?token={token}")
    assert answer.status_code == 404 and answer.json()["detail"] == "Invalid invitation link", answer.text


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
    assert answer.status_code == 410 and answer.json()["detail"] == "This invitation is revoked"   # reached the write
    assert db.invites.find_one({"id": invite_id})["status"] == "revoked"


@pytest.mark.requires_mongo
def test_the_editors_revoke_says_an_acceptance_holds_the_invitation(_require_mongo):
    """The invitations editor (the barn's revoke and resend from the people screen) refuses an invitation an
    acceptance holds with the same words as the direct route, saving nothing, rather than "not found"."""
    from test_onboarding_recovery_commands import actor, run_db, setup_app
    from test_workspace_editor_commands import command, source

    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as c:
            made = await c.post("/editor-commands/workspace_invite/create", json=command(
                "workspace_invite", user["barn_id"], {"email": "held-r001@example.com", "role": "horse_owner"},
                await source(c, "workspace_invite", user["barn_id"]), request="workspace-request-r001a"))
            assert made.status_code == 200, made.text
            target = made.json()["result"]["id"]
            now = datetime.now(timezone.utc)
            await db.invites.update_one({"id": target}, {"$set": {"status": "accepting", "accept_claim": {
                "id": "held", "at": now, "until": now + timedelta(seconds=invite_acceptance.CLAIM_SECONDS)}}})
            refused = await c.post("/editor-commands/workspace_invite_action/revoke", json=command(
                "workspace_invite_action", user["barn_id"], {"target_id": target},
                await source(c, "workspace_invite_action", user["barn_id"]), request="workspace-request-r001b"))
            assert invite_acceptance.BEING_ACCEPTED in refused.text, refused.text
            assert (await db.invites.find_one({"id": target}))["status"] == "accepting"
    run_db(check)


@pytest.mark.requires_mongo
def test_the_editor_settles_a_lapsed_claim_when_it_loads_its_invitations(_require_mongo):
    """The people screen's editor reads its own source, not the barn's list. Loading it settles a claim a stopped
    process left, as the list does, so the barn can revoke straight away."""
    from test_onboarding_recovery_commands import actor, run_db, setup_app
    from test_workspace_editor_commands import command, source

    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as c:
            made = await c.post("/editor-commands/workspace_invite/create", json=command(
                "workspace_invite", user["barn_id"], {"email": "lapsed-r001@example.com", "role": "horse_owner"},
                await source(c, "workspace_invite", user["barn_id"]), request="workspace-request-r001c"))
            assert made.status_code == 200, made.text
            target = made.json()["result"]["id"]
            now = datetime.now(timezone.utc)
            await db.invites.update_one({"id": target}, {"$set": {"status": "accepting", "accept_claim": {
                "id": "stopped", "at": now, "until": now - timedelta(seconds=1)}}})
            revoked = await c.post("/editor-commands/workspace_invite_action/revoke", json=command(
                "workspace_invite_action", user["barn_id"], {"target_id": target},
                await source(c, "workspace_invite_action", user["barn_id"]), request="workspace-request-r001d"))
            assert revoked.status_code == 200 and revoked.json()["state"] == "completed", revoked.text
            assert (await db.invites.find_one({"id": target}))["status"] == "revoked"
    run_db(check)
