"""FF-26-R008: current-authority client-request decisions behind
PROVIDER_FEATURES=client_decision_guard (core/provider_client_decision_policy.py).

Real application, normal JWT and a real Mongo replica set: the decisions run in
snapshot transactions, so a standalone server cannot exercise them.
"""
import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import provider_client_decision_policy as policy
from core import provider_client_decisions as approval
from core.auth import create_token

BARN = "pcl-guard-barn"
REQUEST = "pcr_guarded000000000000001"
OWNER, VET = "pcl-owner", "pcl-vet"


@pytest.fixture
def guarded(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "client_decision_guard")


def headers(uid, role):
    return {"Authorization": "Bearer " + create_token(uid, role, BARN), "X-Active-Barn": BARN}


OWNER_H = lambda: headers(OWNER, "horse_owner")  # noqa: E731
VET_H = lambda: headers(VET, "veterinarian")  # noqa: E731


def seed(db, *, expires_in=timedelta(days=14)):
    db.barns.insert_one({"id": BARN, "name": "Synthetic barn", "status": "active"})
    for uid, role in ((OWNER, "horse_owner"), (VET, "veterinarian"), ("pcl-other", "horse_owner")):
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": f"member-{uid}", "user_id": uid, "account_id": BARN,
                                           "barn_id": BARN, "account_type": "facility", "role": role,
                                           "role_status": "active", "membership_status": "active"})
    db.subscriptions.insert_one({"id": "pcl-sub", "owner_user_id": VET,
                                 "plan_tier_code": "service_provider_premium", "status": "active"})
    db.horses.insert_many([
        {"id": "pcl-h1", "name": "Bella", "barn_id": BARN, "owner_id": OWNER},
        {"id": "pcl-h2", "name": "Comet", "barn_id": BARN, "secondary_owner_ids": [OWNER]},
        {"id": "pcl-h3", "name": "NotMine", "barn_id": BARN, "owner_id": "pcl-other"},
    ])
    now = datetime.now(timezone.utc)
    db.provider_client_requests.insert_one({
        "id": REQUEST, "provider_user_id": VET, "provider_name": "Pcl-Vet", "provider_role": "veterinarian",
        "provider_category": "vet", "provider_barn_id": BARN, "owner_user_id": OWNER,
        "owner_email": OWNER + "@example.invalid", "owner_name": "Pcl-Owner", "awaiting_signup": False,
        "status": "pending", "message": None, "horse_ids": [], "grant_ids": [],
        "created_at": now.isoformat(), "updated_at": now.isoformat(),
        "expires_at": (now + expires_in).isoformat(), "decided_at": None, "cancelled_at": None,
    })
    return db


def approve(client, horses=("pcl-h1", "pcl-h2"), op="op-approve-0001"):
    body = {"horse_ids": list(horses)}
    if op:
        body["operation_id"] = op
    return client.post(f"/api/me/client-requests/{REQUEST}/approve", headers=OWNER_H(), json=body)


def decline(client, op="op-decline-0001"):
    return client.post(f"/api/me/client-requests/{REQUEST}/decline", headers=OWNER_H(), json={"operation_id": op})


def cancel(client, op="op-cancel-00001"):
    return client.post(f"/api/service-provider/client-requests/{REQUEST}/cancel", headers=VET_H(),
                       json={"operation_id": op})


def request_row(db):
    return db.provider_client_requests.find_one({"id": REQUEST})


def provider_grants(db):
    return list(db.horse_access_grants.find({"grantee_user_id": VET}).sort("horse_id", 1))


def notices(db, event):
    return db.notifications.count_documents({"user_id": VET, "event_type": event})


def assert_untouched(db):
    row = request_row(db)
    assert row["status"] == "pending" and approval.PROOF not in row and policy.DECISION not in row
    assert provider_grants(db) == []
    assert VET not in (db.horses.find_one({"id": "pcl-h1"}).get("ledger_viewer_user_ids") or [])
    assert db.notifications.count_documents({"user_id": VET}) == 0


def test_switch_off_keeps_the_legacy_path(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    db = seed(isolated_app_database)
    response = approve(client, op=None)
    assert response.status_code == 200, response.text
    row = request_row(db)
    assert row["status"] == "approved" and approval.PROOF not in row and policy.EFFECTS not in row
    assert [g["id"][:4] for g in provider_grants(db)] == ["hlg_", "hlg_"]


def test_approval_grants_selected_horses_once_with_effects_recorded(client, isolated_app_database, guarded):
    db = seed(isolated_app_database)
    response = approve(client)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "approved" and body["horse_ids"] == ["pcl-h1", "pcl-h2"]
    assert not set(body) & {approval.PROOF, approval.FENCE, policy.DECISION, policy.EFFECTS, "_id"}
    grants = provider_grants(db)
    assert [g["horse_id"] for g in grants] == ["pcl-h1", "pcl-h2"]
    assert all(g["status"] == "active" and g["category"] == "provider" and g["grant_type"] == "ledger_view"
               and g["granted_by_user_id"] == OWNER and g["granted_by_role"] == "owner"
               and g["history"][0]["event"] == "granted" for g in grants)
    assert sorted(body["grant_ids"]) == sorted(g["id"] for g in grants)
    for horse_id in ("pcl-h1", "pcl-h2"):
        assert VET in db.horses.find_one({"id": horse_id})["ledger_viewer_user_ids"]
    row = request_row(db)
    proof = row[approval.PROOF]
    assert proof["actor_id"] == OWNER and proof["operation_id"] == "op-approve-0001"
    assert proof["authority_contract"] == policy.CONTRACT_ID
    assert row[policy.EFFECTS] == {**row[policy.EFFECTS], "operation_id": "op-approve-0001",
                                   "state": "done", "notice": "recorded", "audit": "recorded"}
    assert notices(db, "provider_client_request.approved") == 1
    assert db.audit_log.count_documents({"action": "ledger_grant.created"}) == 2
    assert db.audit_log.count_documents({"action": "provider_client_request.approved"}) == 1
    # Every row the decision depended on was fenced inside the transaction.
    assert db.users.find_one({"id": OWNER})[approval.FENCE] >= 1
    assert db.users.find_one({"id": VET})[approval.FENCE] >= 1
    # The provider now reads the granted horses; the unselected one stays hidden.
    roster = client.get("/api/service-provider/client-requests", headers=VET_H())
    assert roster.status_code == 200 and not set(roster.json()[0]) & {approval.PROOF, policy.EFFECTS}


def test_same_operation_returns_first_outcome_without_second_effect(client, isolated_app_database, guarded):
    db = seed(isolated_app_database)
    first = approve(client)
    assert first.status_code == 200, first.text
    again = approve(client)
    assert again.status_code == 200, again.text
    assert again.json()["grant_ids"] == first.json()["grant_ids"]
    assert len(provider_grants(db)) == 2
    assert notices(db, "provider_client_request.approved") == 1
    assert db.audit_log.count_documents({"action": "provider_client_request.approved"}) == 1
    # A different operation, or the same operation with another selection, conflicts.
    assert approve(client, op="op-approve-0002").status_code == 409
    assert approve(client, horses=("pcl-h1",)).status_code == 409
    assert decline(client).status_code == 409
    assert len(provider_grants(db)) == 2


def test_unowned_horse_in_selection_writes_nothing(client, isolated_app_database, guarded):
    db = seed(isolated_app_database)
    response = approve(client, horses=("pcl-h1", "pcl-h3"))
    assert response.status_code == 403 and "pcl-h3" in response.json()["detail"]
    missing = approve(client, horses=("pcl-h1", "pcl-gone"), op="op-approve-0003")
    assert missing.status_code == 403
    assert_untouched(db)


@pytest.mark.parametrize("change", ["owner_transferred", "provider_suspended", "owner_suspended",
                                    "declined_elsewhere", "expired"])
def test_change_after_review_refuses_without_effect(client, isolated_app_database, guarded, monkeypatch, change):
    db = seed(isolated_app_database)
    original = approval.publish_owner_approval

    async def interleave(*args, **kwargs):
        if change == "owner_transferred":
            db.horses.update_one({"id": "pcl-h2"}, {"$set": {"secondary_owner_ids": ["pcl-other"]}})
        elif change == "provider_suspended":
            db.users.update_one({"id": VET}, {"$set": {"account_status": "suspended"}})
        elif change == "owner_suspended":
            db.users.update_one({"id": OWNER}, {"$set": {"status": "suspended"}})
        elif change == "declined_elsewhere":
            db.provider_client_requests.update_one({"id": REQUEST}, {"$set": {"status": "declined"}})
        else:
            past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
            db.provider_client_requests.update_one({"id": REQUEST}, {"$set": {"expires_at": past}})
        return await original(*args, **kwargs)

    monkeypatch.setattr(approval, "publish_owner_approval", interleave)
    response = approve(client)
    assert response.status_code in {403, 409}, response.text
    assert provider_grants(db) == [] and approval.PROOF not in request_row(db)
    assert VET not in (db.horses.find_one({"id": "pcl-h1"}).get("ledger_viewer_user_ids") or [])
    assert db.notifications.count_documents({"user_id": VET}) == 0


def test_lost_commit_acknowledgement_reads_back_the_committed_outcome(client, isolated_app_database, guarded,
                                                                     monkeypatch):
    db = seed(isolated_app_database)
    original = approval._transaction
    calls = []

    async def lose_ack(database, callback):
        result = await original(database, callback)
        if callback.__name__ == "publish" and not calls:
            calls.append(True)
            raise RuntimeError("synthetic lost commit acknowledgement")
        return result

    monkeypatch.setattr(approval, "_transaction", lose_ack)
    response = approve(client)
    assert calls and response.status_code == 200, response.text
    assert len(provider_grants(db)) == 2
    assert notices(db, "provider_client_request.approved") == 1


def test_unconfirmed_outcome_without_commit_is_503_and_retry_is_safe(client, isolated_app_database, guarded,
                                                                     monkeypatch):
    db = seed(isolated_app_database)
    original = approval._transaction
    state = {"publish": False}

    async def unavailable(database, callback):
        if callback.__name__ == "publish" and not state["publish"]:
            state["publish"] = True
            raise RuntimeError("synthetic commit timeout before any write")
        return await original(database, callback)

    monkeypatch.setattr(approval, "_transaction", unavailable)
    response = approve(client)
    assert response.status_code == 503 and "op-approve-0001" in response.json()["detail"]
    assert_untouched(db)
    retry = approve(client)
    assert retry.status_code == 200, retry.text
    assert len(provider_grants(db)) == 2 and notices(db, "provider_client_request.approved") == 1


def test_decline_is_one_terminal_write_and_notifies_a_current_provider(client, isolated_app_database, guarded):
    db = seed(isolated_app_database)
    response = decline(client)
    assert response.status_code == 200 and response.json()["status"] == "declined", response.text
    row = request_row(db)
    assert row[policy.DECISION]["actor_id"] == OWNER and row[policy.DECISION]["action"] == "decline"
    assert row[policy.EFFECTS]["notice"] == "recorded" and row[policy.EFFECTS]["audit"] == "recorded"
    assert decline(client).status_code == 200  # same operation: first outcome, no second notice
    assert notices(db, "provider_client_request.declined") == 1
    assert decline(client, op="op-decline-0002").status_code == 409
    assert approve(client).status_code == 409
    assert cancel(client).status_code == 409
    assert provider_grants(db) == []


def test_decline_does_not_notify_a_provider_who_is_no_longer_current(client, isolated_app_database, guarded):
    db = seed(isolated_app_database)
    db.users.update_one({"id": VET}, {"$set": {"disabled": True}})
    response = decline(client)
    assert response.status_code == 200, response.text
    assert request_row(db)[policy.EFFECTS]["notice"] == "skipped_recipient_not_current"
    assert db.notifications.count_documents({"user_id": VET}) == 0


def test_provider_cancel_wins_once_and_blocks_approval(client, isolated_app_database, guarded):
    db = seed(isolated_app_database)
    response = cancel(client)
    assert response.status_code == 200 and response.json()["status"] == "cancelled", response.text
    assert request_row(db)[policy.EFFECTS]["notice"] == "not_requested"
    assert approve(client).status_code == 409 and decline(client).status_code == 409
    assert provider_grants(db) == []


def test_only_the_addressed_parties_decide(client, isolated_app_database, guarded):
    db = seed(isolated_app_database)
    other = headers("pcl-other", "horse_owner")
    path = f"/api/me/client-requests/{REQUEST}"
    assert client.post(path + "/approve", headers=other, json={"horse_ids": ["pcl-h3"]}).status_code == 404
    assert client.post(path + "/decline", headers=other, json={}).status_code == 404
    assert client.post(path + "/approve", headers=OWNER_H(), json={"horse_ids": ["pcl-h1"],
                                                                  "operation_id": "bad op"}).status_code == 422
    assert_untouched(db)


def test_expired_request_cannot_be_approved_or_declined(client, isolated_app_database, guarded):
    db = seed(isolated_app_database, expires_in=timedelta(minutes=-1))
    assert approve(client).status_code == 409
    assert decline(client).status_code == 409
    assert_untouched(db)


def test_existing_active_provider_grant_is_reused_not_duplicated(client, isolated_app_database, guarded):
    db = seed(isolated_app_database)
    db.horse_access_grants.insert_one({
        "id": "hlg_existing", "barn_id": BARN, "horse_id": "pcl-h1", "grant_type": "ledger_view",
        "category": "provider", "grantee_user_id": VET, "status": "active", "starts_at": None, "ends_at": None,
        "redactions": [], "scope": ["read"], "history": [], "granted_by_user_id": OWNER})
    response = approve(client)
    assert response.status_code == 200, response.text
    assert "hlg_existing" in response.json()["grant_ids"]
    assert [g["horse_id"] for g in provider_grants(db)] == ["pcl-h1", "pcl-h2"]
    effects = request_row(db)[approval.PROOF]["grants"]
    assert {e["horse_id"]: e["created"] for e in effects} == {"pcl-h1": False, "pcl-h2": True}


def test_concurrent_decisions_have_exactly_one_winner(isolated_app_database):
    """Real interleaving on a separate client: approve, decline and cancel race."""
    db = seed(isolated_app_database)
    owner = db.users.find_one({"id": OWNER}, {"_id": 0})
    vet = db.users.find_one({"id": VET}, {"_id": 0})

    async def race(round_number):
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        adb = client[os.environ["DB_NAME"]]
        try:
            calls = [
                policy.approve(adb, user=owner, request_id=REQUEST, horse_ids=["pcl-h1", "pcl-h2"],
                               op=f"op-race-approve-{round_number}"),
                policy.terminal(adb, action="decline", user=owner, request_id=REQUEST,
                                op=f"op-race-decline-{round_number}"),
                policy.terminal(adb, action="cancel", user=vet, request_id=REQUEST,
                                op=f"op-race-cancel-{round_number}"),
            ]
            return await asyncio.gather(*calls, return_exceptions=True)
        finally:
            client.close()

    for round_number in range(4):
        db.provider_client_requests.update_one(
            {"id": REQUEST}, {"$set": {"status": "pending"},
                              "$unset": {approval.PROOF: "", policy.DECISION: "", "grant_ids": ""}})
        db.horse_access_grants.delete_many({})
        db.horses.update_many({}, {"$unset": {"ledger_viewer_user_ids": ""}})
        results = asyncio.run(race(round_number))
        winners = [r for r in results if not isinstance(r, BaseException)]
        losers = [r for r in results if isinstance(r, BaseException)]
        assert len(winners) == 1, results
        assert all(getattr(r, "status_code", None) == 409 for r in losers), results
        row = request_row(db)
        if row["status"] == "approved":
            assert row[approval.PROOF] and policy.DECISION not in row and len(provider_grants(db)) == 2
        else:
            assert row["status"] in {"declined", "cancelled"} and approval.PROOF not in row
            assert provider_grants(db) == []


@pytest.mark.parametrize("change,status", [({"account_status": "suspended"}, 409), ({"role": "horse_owner"}, 409),
                                           ({"role_status": "pending_review"}, 409)])
def test_provider_who_is_not_a_current_provider_receives_nothing(client, isolated_app_database, guarded,
                                                                  change, status):
    db = seed(isolated_app_database)
    db.users.update_one({"id": VET}, {"$set": change})
    response = approve(client)
    assert response.status_code == status, response.text
    assert_untouched(db)


def test_actor_who_is_no_longer_current_cannot_approve(isolated_app_database):
    """Policy-level: the adapter itself refuses a non-current owner (403), not
    only the session gate or the final proof read."""
    db = seed(isolated_app_database)
    db.users.update_one({"id": OWNER}, {"$set": {"account_status": "suspended"}})
    owner = db.users.find_one({"id": OWNER}, {"_id": 0})

    async def run():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await policy.approve(motor[os.environ["DB_NAME"]], user=owner, request_id=REQUEST,
                                        horse_ids=["pcl-h1"], op="op-suspended-01")
        finally:
            motor.close()

    with pytest.raises(Exception) as caught:
        asyncio.run(run())
    assert getattr(caught.value, "status_code", None) == 403, caught.value
    assert_untouched(db)


@pytest.mark.parametrize("action", ["decline", "cancel"])
def test_actor_suspended_at_the_terminal_fence_conflicts_and_retries_into_refusal(
        client, isolated_app_database, guarded, monkeypatch, action):
    db = seed(isolated_app_database)
    actor = OWNER if action == "decline" else VET
    original = approval._fence
    fired = []

    async def suspend_first(view, bindings):
        if not fired:
            fired.append(True)
            db.users.update_one({"id": actor}, {"$set": {"account_status": "suspended"}})
        return await original(view, bindings)

    monkeypatch.setattr(approval, "_fence", suspend_first)
    if action == "decline":
        response = decline(client)
    else:
        # The session gate runs before the transaction; suspend only inside it.
        response = cancel(client)
    assert fired and response.status_code in {401, 403}, response.text
    assert_untouched(db)


def test_concurrent_approvals_with_two_operations_have_one_winner_and_its_effects(isolated_app_database):
    """A double submit with two operation ids: the loser is a 409, never a success,
    and only the committed operation can claim the notice and audit effects."""
    db = seed(isolated_app_database)
    owner = db.users.find_one({"id": OWNER}, {"_id": 0})

    async def race(round_number):
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        adb = motor[os.environ["DB_NAME"]]
        try:
            results = await asyncio.gather(
                policy.approve(adb, user=owner, request_id=REQUEST, horse_ids=["pcl-h1", "pcl-h2"],
                               op=f"op-double-a-{round_number}"),
                policy.approve(adb, user=owner, request_id=REQUEST, horse_ids=["pcl-h1"],
                               op=f"op-double-b-{round_number}"),
                return_exceptions=True)
            claims = await asyncio.gather(*[
                policy.claim_effects(adb, row=r[0], now=datetime.now(timezone.utc))
                for r in results if not isinstance(r, BaseException)])
            return results, claims
        finally:
            motor.close()

    for round_number in range(4):
        db.provider_client_requests.update_one(
            {"id": REQUEST}, {"$set": {"status": "pending"},
                              "$unset": {approval.PROOF: "", "grant_ids": "", policy.EFFECTS: ""}})
        db.horse_access_grants.delete_many({})
        results, claims = asyncio.run(race(round_number))
        winners = [r for r in results if not isinstance(r, BaseException)]
        assert len(winners) == 1, results
        assert all(getattr(r, "status_code", None) == 409 for r in results if isinstance(r, BaseException))
        row = request_row(db)
        committed = row[approval.PROOF]["operation_id"]
        assert winners[0][0][approval.PROOF]["operation_id"] == committed
        assert [c["operation_id"] for c in claims if c] == [committed]
        assert row[policy.EFFECTS]["operation_id"] == committed


def test_ownership_change_at_the_approval_fence_conflicts_and_retries_into_refusal(
        client, isolated_app_database, guarded, monkeypatch):
    db = seed(isolated_app_database)
    original = approval._fence
    fired = []

    async def transfer_first(view, bindings):
        if not fired and any(b.purpose == "horse:pcl-h2" for b in bindings):
            fired.append(True)
            db.horses.update_one({"id": "pcl-h2"}, {"$set": {"secondary_owner_ids": ["pcl-other"]}})
        return await original(view, bindings)

    monkeypatch.setattr(approval, "_fence", transfer_first)
    response = approve(client)
    assert fired and response.status_code in {403, 409}, response.text
    assert provider_grants(db) == [] and approval.PROOF not in request_row(db)


def test_effects_left_unrun_are_completed_when_the_deciding_owner_retries(client, isolated_app_database, guarded):
    db = seed(isolated_app_database)
    assert approve(client).status_code == 200
    # Simulate a crash after commit and before the effects claim.
    db.provider_client_requests.update_one({"id": REQUEST}, {"$unset": {policy.EFFECTS: ""}})
    db.notifications.delete_many({})
    retry = approve(client, op="op-approve-fresh")  # the UI lost the response and its id
    assert retry.status_code == 409
    row = request_row(db)
    assert row[policy.EFFECTS]["operation_id"] == "op-approve-0001" and row[policy.EFFECTS]["state"] == "done"
    assert notices(db, "provider_client_request.approved") == 1
    # Another party's refusal never runs the owner's effects.
    db.provider_client_requests.update_one({"id": REQUEST}, {"$unset": {policy.EFFECTS: ""}})
    assert cancel(client).status_code == 409
    assert policy.EFFECTS not in request_row(db)


def test_a_suspended_actor_cannot_replay_a_decision(client, isolated_app_database, guarded):
    db = seed(isolated_app_database)
    owner = db.users.find_one({"id": OWNER}, {"_id": 0})
    assert decline(client).status_code == 200
    db.users.update_one({"id": OWNER}, {"$set": {"account_status": "suspended"}})

    async def replay():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await policy.terminal(motor[os.environ["DB_NAME"]], action="decline", user=owner,
                                         request_id=REQUEST, op="op-decline-0001")
        finally:
            motor.close()

    with pytest.raises(Exception) as caught:
        asyncio.run(replay())
    assert getattr(caught.value, "status_code", None) == 403


@pytest.mark.parametrize("action", ["decline", "cancel"])
def test_switch_off_decline_and_cancel_accept_the_optional_body(client, isolated_app_database, monkeypatch, action):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    db = seed(isolated_app_database)
    response = decline(client) if action == "decline" else cancel(client)
    assert response.status_code == 200, response.text
    row = request_row(db)
    assert row["status"] == ("declined" if action == "decline" else "cancelled")
    assert policy.DECISION not in row and policy.EFFECTS not in row


@pytest.mark.parametrize("switch", ["client_decision_guard", None])
def test_a_known_minor_owner_does_not_approve_and_nothing_is_granted(client, isolated_app_database, monkeypatch,
                                                                     switch):
    # FF-07-R001: approving issues the owner's own ledger grant, which a known minor owner does not do.
    if switch:
        monkeypatch.setenv("PROVIDER_FEATURES", switch)
    else:
        monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    db = seed(isolated_app_database)
    db.users.update_one({"id": OWNER}, {"$set": {"minor_status": "under_13"}})
    response = approve(client)
    assert response.status_code == 403, response.text
    assert_untouched(db)


def test_a_minor_owner_with_someone_elses_request_id_gets_the_ordinary_answer(client, isolated_app_database, guarded):
    # The minor-owner refusal applies only to a request addressed to them; another's stays not found.
    db = seed(isolated_app_database)
    db.users.update_one({"id": "pcl-other"}, {"$set": {"minor_status": "under_13"}})
    response = client.post(f"/api/me/client-requests/{REQUEST}/approve", headers=headers("pcl-other", "horse_owner"),
                           json={"horse_ids": ["pcl-h3"], "operation_id": "op-approve-other"})
    assert response.status_code != 403 and response.status_code in (404, 409), response.text
    assert_untouched(db)


def test_on_the_legacy_path_a_minor_owner_with_someone_elses_request_id_gets_not_found(client, isolated_app_database,
                                                                                       monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    db = seed(isolated_app_database)
    db.users.update_one({"id": "pcl-other"}, {"$set": {"minor_status": "under_13"}})
    response = client.post(f"/api/me/client-requests/{REQUEST}/approve", headers=headers("pcl-other", "horse_owner"),
                           json={"horse_ids": ["pcl-h3"]})
    assert response.status_code == 404, response.text
    assert_untouched(db)


# P2 (lead, 12 Nov 2026, option B): the provider reads the guarded paths the same way as the unguarded ones.

def test_a_guarded_cancel_answers_the_provider_without_the_owner(client, isolated_app_database, guarded):
    from core import provider_client_requests as pcr
    seed(isolated_app_database)
    response = cancel(client)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "cancelled" and set(body) <= set(pcr.PROVIDER_FIELDS), body


def test_a_guarded_decline_tells_the_provider_the_address_not_the_name(client, isolated_app_database, guarded):
    db = seed(isolated_app_database)
    assert decline(client).status_code == 200
    notice = db.notifications.find_one({"user_id": VET, "event_type": "provider_client_request.declined"})
    assert OWNER + "@example.invalid" in notice["summary"] and "Pcl-Owner" not in notice["summary"], notice
