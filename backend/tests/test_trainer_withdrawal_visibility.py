"""Which terms the owner can compare and what a named payer can find in My Bills."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Event
from unittest.mock import AsyncMock

import pytest

from core import trainer_billing_authority as tba
from .test_lesson_booking_requests import db, h, ok
from .test_trainer_billing_authority import frozen, terms
from .test_trainer_proposal_withdrawal import PAYER, ROOT, TRAINER, workspace, withdraw


GUARDIAN = "guardian_br"
MINOR = {"kind": "rider", "id": "r_m"}
ADULT = {"kind": "rider", "id": "r_a"}
DAY = date(2031, 4, 15)
KEY = "withdraw-amendment-002"


def offer(client, n, start, *, binding=None, payer=PAYER, beneficiary=ADULT):
    ids = {k: binding[k] for k in ("agreement_id", "program_id")} if binding else {}
    payload = terms(**ids, request_id=f"scope-proposal-{n:03}", source_version=str(n),
                    effective_from=start, payer_user_id=payer, beneficiary=beneficiary,
                    price_cents=n * 12000, allowance_count=n + 2,
                    reviewed_terms=f"Reviewed version {n} includes {n + 2} lessons for this beneficiary.")
    return ok(client.post(ROOT, headers=h(TRAINER), json=payload))


def accept(client, binding, who):
    path = f"{ROOT}/agreements/{binding['agreement_id']}/respond"
    ok(client.post(path, headers=h(who), json={"version": binding["version"], "accept": True, "confirmed": True}))


def revoke_link(client):
    result = ok(client.post("/api/student-profiles/s_m/guardian-links/gl/revoke", headers=h("manager_br")))
    assert result["status"] == "revoked"


def revoke_agreement(client, row):
    result = ok(client.post(f"{ROOT}/agreements/{row['id']}/revoke", headers=h(TRAINER), json={
        "revision": row["revision"], "confirmed": True, "reason": "Synthetic authority ended"}))
    assert result["status"] == "revoked"


@pytest.fixture
def first(client, db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,agreement_changes")
    monkeypatch.setattr(tba, "date", frozen(DAY))
    binding = offer(client, 1, "2031-03-01")
    accept(client, binding, PAYER)
    return binding


@pytest.fixture
def replacement(client, first):
    offer(client, 2, DAY.isoformat(), binding=first, payer=GUARDIAN, beneficiary=MINOR)
    row, = workspace(client, TRAINER)
    return row


def test_hidden_governing_terms_cannot_be_replaced_by_visible_older_terms(client, db, first):
    v2 = offer(client, 2, DAY.isoformat(), binding=first, payer=GUARDIAN, beneficiary=MINOR)
    accept(client, v2, GUARDIAN)
    offer(client, 3, "2031-05-01", binding=first)
    before, = workspace(client, TRAINER)
    assert before["current_version"] == 2 and before["can_withdraw_proposal"]
    older, hidden, proposal = before["versions"]
    assert older["effective_through"] is None and hidden["status"] == "accepted"
    revoke_link(client)
    after, = workspace(client, TRAINER)
    assert after["versions"] == [older, proposal]
    assert hidden["reviewed_terms"] not in str(after)
    assert after.get("current_version") is None
    assert not after.get("can_withdraw_proposal")
    stored = db[tba.AGREEMENTS].find_one({"id": before["id"]})
    assert stored["revision"] == before["revision"]
    assert [v["source_hash"] for v in stored["versions"]] == [v["source_hash"] for v in before["versions"]]


def discover(client, who):
    return ok(client.get("/api/billing/capabilities", headers=h(who)))["trainer_agreements"]


def test_replacement_payer_discovers_only_their_withdrawn_version_from_my_bills(client, replacement, monkeypatch):
    notification = AsyncMock(return_value={"inbox": False, "email": {"status": "disabled"}})
    monkeypatch.setattr("routes.billing.notify_owner_billing", notification)
    invoice = ok(client.post("/api/billing/trainer-invoices", headers=h(TRAINER), json={
        "agreement_id": replacement["id"], "program_id": replacement["program_id"], "agreement_version": 1,
        "service_from": "2031-03-01", "service_through": "2031-03-31", "due_date": "2031-03-31",
        "request_id": "original-payer-march-invoice", "confirmed": True}))
    original_bills = ok(client.get("/api/billing/trainer-invoices", headers=h(PAYER)))
    assert [bill["id"] for bill in original_bills] == [invoice["id"]]
    assert discover(client, GUARDIAN)
    before, = workspace(client, GUARDIAN)
    proposed, = before["versions"]
    assert proposed == replacement["versions"][1]
    ok(withdraw(client, replacement))
    result, = workspace(client, GUARDIAN)
    decided, = result["versions"]
    assert decided["version"] == 2 and decided["status"] == "withdrawn"
    assert {k: decided[k] for k in proposed if k != "status"} == {k: v for k, v in proposed.items() if k != "status"}
    assert not result.get("can_withdraw_proposal") and "current_version" not in result
    assert ok(client.get("/api/billing/trainer-invoices", headers=h(GUARDIAN))) == []
    assert ok(client.get("/api/billing/trainer-invoices", headers=h(PAYER))) == original_bills
    notification.assert_awaited_once()
    assert discover(client, GUARDIAN)


@pytest.mark.parametrize("loss", ["guardian", "program"])
def test_discovery_refuses_withdrawn_version_when_authority_ends(client, db, replacement, loss):
    ok(withdraw(client, replacement))
    if loss == "guardian":
        revoke_link(client)
    else:
        # The existing program authority suite models a subsequently inactive program this way.
        changed = db[tba.PROGRAMS].update_one({"id": replacement["program_id"], "status": "active"},
                                              {"$set": {"status": "revoked"}})
        assert changed.modified_count == 1
    assert not discover(client, GUARDIAN)
    assert workspace(client, GUARDIAN) == []


@pytest.mark.parametrize("loss", ["switch", "agreement", "guardian"])
def test_restricted_receipt_read_preserves_committed_winner(client, db, replacement, monkeypatch, loss):
    ok(withdraw(client, replacement))  # committed response discarded by the caller
    path = f"{ROOT}/receipts/{KEY}"
    lookup = {"headers": h(TRAINER), "params": {"operation": "withdraw_proposal"}}
    assert ok(client.get(path, **lookup))["state"] == "complete"
    if loss == "switch":
        monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    elif loss == "agreement":
        row, = workspace(client, TRAINER)
        revoke_agreement(client, row)
    else:
        revoke_link(client)
    agreement = {"id": replacement["id"]}
    saved = {"request_id": KEY, "agreement_id": replacement["id"]}
    before = db[tba.AGREEMENTS].find_one(agreement)
    original = db[tba.RECEIPTS].find_one(saved)
    assert before["versions"][1]["status"] == "withdrawn" and original["state"] == "complete"
    denied = client.get(path, **lookup)
    assert denied.status_code in (403, 404, 409)
    assert "state" not in denied.json() and replacement["versions"][1]["reviewed_terms"] not in denied.text
    assert db[tba.AGREEMENTS].find_one(agreement) == before and db[tba.RECEIPTS].find_one(saved) == original


def test_guardian_withdrawal_and_revocation_share_a_durable_authority_write(client, db, replacement, monkeypatch):
    """Observe ordinary successful operations. The withdrawal transaction must participate in the
    conflict set of the real manager revocation. This does not prescribe the field used for the fence."""
    from motor.motor_asyncio import AsyncIOMotorClientSession

    docs = [("guardian_links", "gl"), ("student_profiles", "s_m"), ("barns", "barn_br")]
    before = [db[name].find_one({"id": identity}) for name, identity in docs]
    assert all(before)
    snapshots = []
    transact = AsyncIOMotorClientSession.with_transaction

    async def observe(session, callback, *args, **kwargs):
        async def record(s):
            result = await callback(s)
            store = s.client[db.name]
            receipt = await store[tba.RECEIPTS].find_one({"agreement_id": replacement["id"], "request_id": KEY},
                                                         session=s)
            if receipt and receipt["state"] == "complete":
                outside = [db[name].find_one({"id": identity}) for name, identity in docs]
                inside = [await store[name].find_one({"id": identity}, session=s) for name, identity in docs]
                snapshots.append((outside, inside))
            return result
        return await transact(session, record, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorClientSession, "with_transaction", observe)
        ok(withdraw(client, replacement))
    assert snapshots, "Did not observe the committed receipt in its transaction"
    committed = [db[name].find_one({"id": identity}) for name, identity in docs]
    revoke_link(client)
    revoked = [db[name].find_one({"id": identity}) for name, identity in docs]
    assert revoked[0]["status"] == "revoked" and revoked[1] != before[1]
    outside, inside = snapshots[-1]
    assert any(start == prior and prior != seen and saved == seen and saved != end
               for start, prior, seen, saved, end in zip(before, outside, inside, committed, revoked))


def test_revocation_between_owner_review_and_transaction_leaves_proposal_pending(client, db, replacement, monkeypatch):
    # Pause after the real trainer/subject preflight, before the decision snapshot. The manager's
    # normal revoke completes first. The separate session witness checks the transaction's conflict set.
    checked, resume = Event(), Event()
    subject = tba.subject

    async def pause(store, user, *args, **kwargs):
        result = await subject(store, user, *args, **kwargs)
        if user["id"] == TRAINER and not checked.is_set():
            checked.set()
            if not await asyncio.to_thread(resume.wait, 15):
                raise RuntimeError("Test did not release withdrawal")
        return result

    monkeypatch.setattr(tba, "subject", pause)
    agreement = {"id": replacement["id"]}
    before = db[tba.AGREEMENTS].find_one(agreement)
    with ThreadPoolExecutor(max_workers=1) as pool:
        request = pool.submit(withdraw, client, replacement)
        try:
            assert checked.wait(10), "Trainer did not reach the real subject check"
            revoke_link(client)
        finally:
            resume.set()
        result = request.result(timeout=15)
    assert result.status_code in (403, 404, 409)
    assert before["versions"][1]["status"] == "pending" and db[tba.AGREEMENTS].find_one(agreement) == before
    assert db[tba.RECEIPTS].count_documents({"agreement_id": replacement["id"], "request_id": KEY}) == 0
