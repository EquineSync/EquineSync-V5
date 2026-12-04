"""Real scoped POSTs, persisted receipts, and program locks on the runner's synthetic replica."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from motor.motor_asyncio import AsyncIOMotorClientSession, AsyncIOMotorCollection
from pymongo.errors import OperationFailure

from core import trainer_billing_authority as tba
from .test_lesson_booking_requests import db, h, ok
from .test_trainer_billing_authority import terms
from .test_trainer_proposal_withdrawal import PAYER, ROOT, TRAINER, both_read, pending, withdraw


KEY = "withdraw-amendment-002"


def receipt(client):
    return client.get(f"{ROOT}/receipts/{KEY}", params={"operation": "withdraw_proposal"}, headers=h(TRAINER))


def next_terms(row, key):
    return terms(program_id=row["program_id"], agreement_id=row["id"], request_id=key,
                 source_version="3", payer_user_id=PAYER, beneficiary={"kind": "rider", "id": "r_a"},
                 effective_from=row["versions"][1]["effective_from"])


def test_exact_reconciliation_unblocks_next_proposal_after_postcommit_interruption(client, db, pending, monkeypatch):
    program = {"id": pending["program_id"]}
    saved = {"request_id": KEY, "agreement_id": pending["id"], "state": "complete"}
    committed = []
    real = AsyncIOMotorClientSession.with_transaction

    async def interrupt_after_commit(session, *args, **kwargs):
        outcome = await real(session, *args, **kwargs)
        if db[tba.RECEIPTS].count_documents(saved) == 1 and not committed:
            committed.append(db[tba.AGREEMENTS].find_one({"id": pending["id"]}))
            # Losing this worker after commit prevents its normal successful lock cleanup.
            raise RuntimeError("Synthetic postcommit worker interruption")
        return outcome

    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorClientSession, "with_transaction", interrupt_after_commit)
        patch.setattr(client._transport, "raise_server_exceptions", False)
        interrupted = withdraw(client, pending)
    assert len(committed) == 1 and committed[0]["versions"][1]["status"] == "withdrawn"
    assert interrupted.status_code >= 500
    before_get = db[tba.PROGRAMS].find_one(program)
    original = ok(receipt(client))
    assert db[tba.PROGRAMS].find_one(program) == before_get
    assert ok(withdraw(client, pending)) == original
    both_read(client, pending, "withdrawn")
    next_proposal = client.post(ROOT, headers=h(TRAINER), json=next_terms(pending, "subsequent-proposal-003"))
    assert next_proposal.status_code == 200, next_proposal.text
    assert next_proposal.json()["version"] == 3
    assert ok(receipt(client)) == original and db[tba.RECEIPTS].count_documents(saved) == 1


def test_replay_leaves_other_program_command_in_place(client, db, pending, monkeypatch):
    original = ok(withdraw(client, pending))
    claimed, resume = Event(), Event()
    insert = AsyncIOMotorCollection.insert_one
    grant = {"grantee_user_id": "trainer_2", "actions": ["read_issuer"], "effective_from": "2020-01-01",
             "source_reference": "Synthetic independent grant", "confirmed": True, "request_id": KEY}

    async def pause_claim(collection, document, *args, **kwargs):
        if collection.name == tba.GRANTS and document.get("program_id") == pending["program_id"]:
            claimed.set()
            if not await asyncio.to_thread(resume.wait, 15):
                raise RuntimeError("Test did not release grant")
        return await insert(collection, document, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", pause_claim)
    with ThreadPoolExecutor(max_workers=1) as pool:
        request = pool.submit(client.post, f"{ROOT}/programs/{pending['program_id']}/grants", headers=h(TRAINER), json=grant)
        try:
            assert claimed.wait(10), "Grant did not acquire its ordinary program claim"
            before = db[tba.PROGRAMS].find_one({"id": pending["program_id"]})
            lock = before["authority_command"]
            assert (lock["action"], lock["actor_id"], lock["request_id"]) == ("grant_authority", TRAINER, KEY)
            assert ok(receipt(client)) == original
            assert ok(withdraw(client, pending)) == original
            assert db[tba.PROGRAMS].find_one({"id": pending["program_id"]}) == before
        finally:
            resume.set()
        assert ok(request.result(timeout=15))["status"] == "active"


def test_receipt_insert_failure_aborts_withdrawal_and_exact_retry_succeeds(client, db, pending, monkeypatch):
    agreement = {"id": pending["id"]}
    before = db[tba.AGREEMENTS].find_one(agreement)
    insert = AsyncIOMotorCollection.insert_one
    faults = []

    async def fail_receipt(collection, document, *args, **kwargs):
        if collection.name == tba.RECEIPTS and document.get("request_id") == KEY and not faults:
            faults.append(document["agreement_id"])
            raise OperationFailure("Synthetic receipt insert failure", code=8)
        return await insert(collection, document, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorCollection, "insert_one", fail_receipt)
        response = withdraw(client, pending)
    assert faults == [pending["id"]]
    assert response.status_code == 503
    assert db[tba.AGREEMENTS].find_one(agreement) == before
    assert db[tba.RECEIPTS].count_documents({"request_id": KEY}) == 0
    assert ok(withdraw(client, pending)) == ok(receipt(client))
    both_read(client, pending, "withdrawn")


def test_legacy_create_collision_cannot_acknowledge_withdrawal_as_creation(client, db, pending):
    original = ok(withdraw(client, pending))
    refused = client.post(ROOT, headers=h(TRAINER), json=next_terms(pending, KEY))
    assert refused.status_code == 409
    # The deployed creation client clears its draft on an unqualified GET with state=complete.
    legacy = client.get(f"{ROOT}/receipts/{KEY}", headers=h(TRAINER))
    assert not (legacy.is_success and legacy.json().get("state") == "complete")
    assert ok(receipt(client)) == original
    creation = ok(client.get(f"{ROOT}/receipts/revised-contract-002", headers=h(TRAINER)))
    explicit = ok(client.get(f"{ROOT}/receipts/revised-contract-002", params={"operation": "create_binding"}, headers=h(TRAINER)))
    assert explicit == creation and creation["state"] == "complete" and creation["version"] == 2
    assert not client.get(f"{ROOT}/receipts/{KEY}", params={"operation": "create_binding"}, headers=h(TRAINER)).is_success
    both_read(client, pending, "withdrawn")


def test_delegate_reads_terms_without_owner_command_metadata(client, db, pending, monkeypatch):
    program_id = pending["program_id"]
    grants = f"{ROOT}/programs/{program_id}/grants"
    grant = {"grantee_user_id": "trainer_2", "actions": ["read_issuer"], "effective_from": "2020-01-01",
             "source_reference": "Synthetic program reader", "confirmed": True}
    assert ok(client.post(grants, headers=h(TRAINER), json=grant))["status"] == "active"
    marker = "b9f30c1e-93f4-4e97-87c0-f51ffae8dc77"
    manager_grant = {**grant, "grantee_user_id": "manager_br", "request_id": marker}
    reached, resume = Event(), Event()
    insert = AsyncIOMotorCollection.insert_one

    async def pause(collection, document, *args, **kwargs):
        if (collection.name == tba.GRANTS and document.get("program_id") == program_id
                and document.get("request_id") == marker):
            reached.set()
            if not await asyncio.to_thread(resume.wait, 15):
                raise RuntimeError("Test did not release the owner command")
        return await insert(collection, document, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", pause)
    scope = {"id": program_id, "trainer_user_id": TRAINER}
    with ThreadPoolExecutor(max_workers=1) as pool:
        command = pool.submit(client.post, grants, headers=h(TRAINER), json=manager_grant)
        try:
            assert reached.wait(10), "Owner did not reach the manager grant insert"
            claim = db[tba.PROGRAMS].find_one(scope)["authority_command"]
            assert (claim["action"], claim["actor_id"], claim["request_id"]) == ("grant_authority", TRAINER, marker)
            projection = ok(client.get(ROOT, headers=h("trainer_2")))
            assert db[tba.PROGRAMS].find_one(scope)["authority_command"] == claim
        finally:
            resume.set()
        settled = ok(command.result(timeout=15))
    assert (settled["grantee_user_id"], settled["request_id"], settled["status"]) == ("manager_br", marker, "active")
    assert db[tba.PROGRAMS].find_one(scope)["authority_command"] is None
    delegated, = projection["agreements"]
    program, = projection["programs"]
    assert program["id"] == pending["program_id"] and delegated["versions"] == pending["versions"]
    assert not delegated.get("can_withdraw_proposal")
    assert not program.get("authority_command")
    assert marker not in str(projection)
