"""Ordinary competing commands and a bounded interruption on the disposable replica."""
import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from motor.motor_asyncio import AsyncIOMotorClientSession, AsyncIOMotorCollection

from core import trainer_billing_authority as tba
from .privileged_session_support import establish_privileged_session
from .test_lesson_booking_requests import BARN, db, h, ok
from .test_trainer_proposal_withdrawal import ROOT, TRAINER, withdraw
from .test_trainer_withdrawal_reconciliation import KEY, next_terms, receipt
from .test_trainer_withdrawal_visibility import GUARDIAN, first, replacement


def test_interruption_at_transaction_entry_can_retry_then_propose(client, db, replacement, monkeypatch):
    row = replacement
    query = {"id": row["id"]}
    before = db[tba.AGREEMENTS].find_one(query)
    entered = []

    async def stop_before_callback(session, *args, **kwargs):
        entered.append(True)
        raise RuntimeError("Synthetic worker interruption at transaction entry")

    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorClientSession, "with_transaction", stop_before_callback)
        patch.setattr(client._transport, "raise_server_exceptions", False)
        interrupted = withdraw(client, row)
    assert entered == [True] and interrupted.status_code >= 500
    assert db[tba.AGREEMENTS].find_one(query) == before
    saved = {"agreement_id": row["id"], "request_id": KEY}
    assert not db[tba.RECEIPTS].find_one(saved)
    assert receipt(client).status_code == 404
    retried = withdraw(client, row)
    assert retried.status_code == 200, retried.text
    assert ok(withdraw(client, row)) == ok(receipt(client)) == retried.json()
    after = db[tba.AGREEMENTS].find_one(query)
    assert after["revision"] == before["revision"] + 1
    assert after["versions"][0] == before["versions"][0] and after["versions"][1]["status"] == "withdrawn"
    assert db[tba.RECEIPTS].count_documents(saved) == 1
    proposal = client.post(ROOT, headers=h(TRAINER), json=next_terms(row, "next-after-interruption"))
    assert proposal.status_code == 200 and proposal.json()["version"] == 3


def test_new_withdrawal_leaves_live_grant_claim_intact(client, db, replacement, monkeypatch):
    acquired, resume = Event(), Event()
    insert = AsyncIOMotorCollection.insert_one
    program = {"id": replacement["program_id"]}
    agreement = {"id": replacement["id"]}
    before = db[tba.AGREEMENTS].find_one(agreement)

    async def pause(collection, document, *args, **kwargs):
        if collection.name == tba.GRANTS and document.get("program_id") == program["id"]:
            acquired.set()
            if not await asyncio.to_thread(resume.wait, 15):
                raise RuntimeError("Grant did not resume")
        return await insert(collection, document, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", pause)
    grant = {"grantee_user_id": "trainer_2", "actions": ["read_issuer"], "effective_from": "2020-01-01",
             "source_reference": "Synthetic reviewed grant", "confirmed": True, "request_id": "live-grant-command"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        sending = pool.submit(client.post, f"{ROOT}/programs/{program['id']}/grants", headers=h(TRAINER), json=grant)
        try:
            assert acquired.wait(10), "Ordinary grant never reached its insert"
            claimed = db[tba.PROGRAMS].find_one(program)
            assert claimed["authority_command"]["action"] == "grant_authority"
            assert withdraw(client, replacement).status_code == 409
            assert db[tba.PROGRAMS].find_one(program) == claimed
            assert db[tba.AGREEMENTS].find_one(agreement) == before
            assert receipt(client).status_code == 404
        finally:
            resume.set()
        assert ok(sending.result(timeout=15))["status"] == "active"
    assert withdraw(client, replacement).status_code == 200


def test_suspension_winning_after_positive_snapshot_refuses_withdrawal(client, db, replacement, monkeypatch):
    # The ordinary platform suspension requires a stepped-up super-admin. The barn role alone cannot do this.
    db.users.update_one({"id": "manager_br"}, {"$set": {"platform_role": "super_admin"}})
    manager = {"Authorization": "Bearer " + establish_privileged_session(db, "manager_br", barn_id=BARN)}
    before = db[tba.AGREEMENTS].find_one({"id": replacement["id"]})
    read_active, resume = Event(), Event()
    find = AsyncIOMotorCollection.find_one

    async def after_payer_read(collection, *args, **kwargs):
        row = await find(collection, *args, **kwargs)
        if (kwargs.get("session") is not None and collection.name == "users" and row
                and row.get("id") == GUARDIAN and row.get("account_status") == "active" and not read_active.is_set()):
            read_active.set()
            if not await asyncio.to_thread(resume.wait, 15):
                raise RuntimeError("Suspension did not release the transaction snapshot")
        return row

    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", after_payer_read)
    with ThreadPoolExecutor(max_workers=1) as pool:
        changing = pool.submit(withdraw, client, replacement)
        try:
            assert read_active.wait(10), "Did not observe the named payer's positive transaction read"
            # G6: the suspension runs under the action runner, which needs the action's own key
            ok(client.post(f"/api/admin/portal/users/{GUARDIAN}/suspend",
                           headers={**manager, "Idempotency-Key": "contention-suspend-" + uuid.uuid4().hex[:12]}))
            suspended = db.users.find_one({"id": GUARDIAN})
            assert suspended["account_status"] == "suspended" and suspended["suspended_by"] == "manager_br"
        finally:
            resume.set()
        result = changing.result(timeout=15)
    assert result.status_code in (403, 404, 409), result.text
    assert db[tba.AGREEMENTS].find_one({"id": replacement["id"]}) == before
    assert not db[tba.RECEIPTS].find_one({"request_id": KEY, "agreement_id": replacement["id"]})
