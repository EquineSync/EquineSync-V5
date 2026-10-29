"""FF-32-R004: unconfirmed AI invoice preparation recovers privately, on real Mongo.

The bridge suite proves proposal/confirm behavior on a fake store. This file
exercises the registered ``ai_invoice_preparation`` recovery adapter through the
real RecoveryStore, the real fresh-actor/age/issuer chain and a real database:
unfinished input survives, nothing reaches the billing ledger, and current
authority is rechecked before the recovery key is released.
"""
import asyncio
import json
import os
import uuid

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException

from core import input_recovery as recovery
from core.billing_access import REFUSAL
from core.ai_invoice_drafts import CLAIMS, COMMANDS, PROPOSALS, SCHEMA
from test_input_recovery import _require_local_test_mongo, encrypted

ADAPTER = "ai_invoice_preparation"
MANAGER = {"id": "manager", "role": "barn_manager", "barn_id": "barn", "minor_status": "adult",
           "email_verified": True, "status": "active"}
PAYER = {"id": "payer", "role": "horse_owner", "barn_id": "barn", "minor_status": "adult",
         "email_verified": True, "status": "active"}
SCOPE = {"owner_id": "payer", "horse_id": "horse", "service_from": "2026-10-01", "service_through": "2026-10-31"}
LEDGER = {"invoices", "invoice_create_receipts", PROPOSALS, COMMANDS, CLAIMS, "ai_draft_jobs"}
# Raw, unfinished values the review step would reject; recovery keeps them.
UNFINISHED = {
    "preparationId": None,
    "scope": SCOPE,
    "sourceSelection": ["training:training-one"],
    "edits": {"unit-one": {"description": "PRIVATE_UNSENT_CANARY", "unit_amount": "12.3x", "quantity": ""}},
    "selected": ["unit-one"],
    "pendingConfirmation": None,
    "issueDate": "2026-13-45",
}


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
    monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "test-v1")
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"test-v1": recovery.b64(bytes(range(32)))}))
    monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", "test-only-not-production-authority")
    monkeypatch.setenv("AI_BILLING_DRAFTS_ENABLED", "true")


def on_real_mongo(scenario):
    """Run one scenario in a fresh isolated database that is always dropped."""
    uri = os.environ.get("INPUT_RECOVERY_TEST_MONGO_URL")
    if not uri:
        pytest.skip("Set INPUT_RECOVERY_TEST_MONGO_URL to an isolated local Mongo instance")
    _require_local_test_mongo(uri)
    from motor.motor_asyncio import AsyncIOMotorClient

    async def run():
        connection = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=2000, directConnection=True)
        db = connection["es_ai_invoice_recovery_test_" + uuid.uuid4().hex]
        try:
            await connection.admin.command("ping")
            await db.users.insert_many([dict(MANAGER), dict(PAYER)])
            await db.barns.insert_one({"id": "barn", "name": "Synthetic barn", "owner_id": "manager", "status": "active"})
            await db.horses.insert_one({"id": "horse", "owner_id": "payer", "barn_id": "barn"})
            await scenario(db, recovery.RecoveryStore(db))
        finally:
            await connection.drop_database(db.name)
            connection.close()
    asyncio.run(run())


async def denied(call):
    try:
        await call
    except HTTPException as exc:
        return exc
    raise AssertionError("expected the recovery operation to be refused")


def code(exc):
    detail = exc.detail
    return detail.get("code") if isinstance(detail, dict) else detail


def decrypt(opened, revision):
    """What the client does with the released key; no server plaintext."""
    snap = opened["snapshot"]
    return json.loads(AESGCM(recovery.unb64(opened["key_b64"])).decrypt(
        recovery.unb64(snap["nonce_b64"]), recovery.unb64(snap["ciphertext_b64"]),
        recovery.canonical({**opened["binding"], "revision": revision})))


async def ledger_untouched(db):
    assert not set(await db.list_collection_names()) & LEDGER


def test_unfinished_input_round_trips_privately_without_any_billing_effect():
    async def scenario(db, store):
        opened = await store.open(MANAGER, {"adapter": ADAPTER, "record_id": "new", "source_version": SCHEMA})
        saved = await store.save(opened["draft_id"], MANAGER, encrypted(opened, UNFINISHED))
        assert saved["revision"] == 1 and saved["replayed"] is False

        reopened = await store.open(MANAGER, {"adapter": ADAPTER, "record_id": "new", "source_version": SCHEMA})
        assert reopened["draft_id"] == opened["draft_id"] and reopened["key_b64"] == opened["key_b64"]
        assert decrypt(reopened, 1) == UNFINISHED

        stored = json.dumps(await db[recovery.COLLECTION].find({}, {"_id": 0}).to_list(10), default=str)
        assert "PRIVATE_UNSENT_CANARY" not in stored and "12.3x" not in stored
        assert opened["key_b64"] not in stored
        await ledger_untouched(db)
    on_real_mongo(scenario)


def test_exact_pending_confirmation_is_retained_but_never_executed():
    async def scenario(db, store):
        confirm = {"request_id": "confirm_request_one", "expected_version": "a" * 64,
                   "units": {"unit-one": "b" * 64}, "confirm_unsent_drafts": True, "issue_date": "2026-10-17"}
        payload = {**UNFINISHED, "preparationId": None, "pendingConfirmation": {"action": "confirm", "body": confirm}}
        opened = await store.open(MANAGER, {"adapter": ADAPTER, "record_id": "new", "source_version": SCHEMA})
        await store.save(opened["draft_id"], MANAGER, encrypted(opened, payload))
        current = await store.get(opened["draft_id"], MANAGER)
        assert current["revision"] == 1
        assert decrypt(current, 1)["pendingConfirmation"]["body"] == confirm
        # Saving a confirmation body is transport data: no command, claim or draft.
        await ledger_untouched(db)
    on_real_mongo(scenario)


@pytest.mark.parametrize("payload", [
    {**UNFINISHED, "amount_due": "1"},                                       # unregistered field
    {**UNFINISHED, "scope": {**SCOPE, "invoice_status": "sent"}},            # unregistered scope field
    {**UNFINISHED, "edits": {"unit-one": {"status": "paid"}}},               # unregistered line field
    {**UNFINISHED, "pendingConfirmation": {"action": "send", "body": {}}},   # no send/collect action
    {**UNFINISHED, "pendingConfirmation": {"action": "confirm", "body": {"request_id": "x"}}},
    {**UNFINISHED, "selected": ["unit"] * 21},
])
def test_unregistered_or_effectful_shapes_are_refused_before_any_write(payload):
    async def scenario(db, store):
        opened = await store.open(MANAGER, {"adapter": ADAPTER, "record_id": "new", "source_version": SCHEMA})
        exc = await denied(store.save(opened["draft_id"], MANAGER, encrypted(opened, payload)))
        assert exc.status_code == 422 and code(exc) == "recovery_schema_invalid"
        row = await db[recovery.COLLECTION].find_one({"draft_id": opened["draft_id"]})
        assert row["revision"] == 0 and not row.get("snapshot")
        await ledger_untouched(db)
    on_real_mongo(scenario)


def test_wrong_schema_version_cannot_open_recovery():
    async def scenario(db, store):
        exc = await denied(store.open(MANAGER, {"adapter": ADAPTER, "record_id": "new", "source_version": "billing-ai-draft-bridge-v0"}))
        assert exc.status_code == 422 and code(exc) == "recovery_schema_invalid"
        assert await db[recovery.COLLECTION].count_documents({}) == 0
    on_real_mongo(scenario)


@pytest.mark.parametrize("change,status,reason", [
    ("lane_off", 403, "ai_invoice_lane_unavailable"),
    ("groom", 403, "Facility invoice operator authority required"),
    ("minor", 403, REFUSAL),
    ("disabled", 403, "workflow_access_unavailable"),
    ("other_user", 404, "recovery_not_found"),
])
def test_current_authority_is_rechecked_before_the_key_is_released(monkeypatch, change, status, reason):
    async def scenario(db, store):
        opened = await store.open(MANAGER, {"adapter": ADAPTER, "record_id": "new", "source_version": SCHEMA})
        await store.save(opened["draft_id"], MANAGER, encrypted(opened, UNFINISHED))
        # The caller's session dict stays the original manager: only the
        # stored account changes, so a refusal proves a fresh read.
        actor = dict(MANAGER)
        if change == "lane_off":
            monkeypatch.setenv("AI_BILLING_DRAFTS_ENABLED", "false")
        elif change == "groom":
            await db.users.update_one({"id": "manager"}, {"$set": {"role": "groom"}})
        elif change == "minor":
            await db.users.update_one({"id": "manager"}, {"$set": {"minor_status": "minor_13_to_17"}})
        elif change == "disabled":
            await db.users.update_one({"id": "manager"}, {"$set": {"status": "disabled"}})
        elif change == "other_user":
            actor = {**MANAGER, "id": "other-manager"}
            await db.users.insert_one(dict(actor))
        exc = await denied(store.get(opened["draft_id"], actor))
        assert exc.status_code == status
        assert code(exc) == reason
        assert "key_b64" not in json.dumps(getattr(exc, "detail", ""), default=str)
        await ledger_untouched(db)
    on_real_mongo(scenario)


def test_proposal_bound_recovery_follows_current_payer_and_subject_authority():
    async def scenario(db, store):
        proposal = {"_id": "ai_bill_synthetic", "id": "ai_bill_synthetic", "barn_id": "barn", "user_id": "manager",
                    "scope": SCOPE, "version": "c" * 64, "units": []}
        await db[PROPOSALS].insert_one(proposal)
        opened = await store.open(MANAGER, {"adapter": ADAPTER, "record_id": "ai_bill_synthetic", "source_version": SCHEMA})
        await store.save(opened["draft_id"], MANAGER, encrypted(opened, {**UNFINISHED, "preparationId": "ai_bill_synthetic"}))
        assert (await store.get(opened["draft_id"], MANAGER))["revision"] == 1

        # The horse leaves this payer: the saved selection no longer authorizes a key.
        await db.horses.update_one({"id": "horse"}, {"$set": {"owner_id": "someone-else"}})
        assert (await denied(store.get(opened["draft_id"], MANAGER))).status_code == 404
        await db.horses.update_one({"id": "horse"}, {"$set": {"owner_id": "payer"}})

        # The payer is no longer a current adult account.
        await db.users.update_one({"id": "payer"}, {"$set": {"status": "disabled"}})
        assert (await denied(store.get(opened["draft_id"], MANAGER))).status_code == 409
        await db.users.update_one({"id": "payer"}, {"$set": {"status": "active"}})

        # A trainer-program binding stays with its separate invoice owner.
        await db[PROPOSALS].update_one({"_id": "ai_bill_synthetic"}, {"$set": {"scope.billing_agreement_id": "tba_program"}})
        assert (await denied(store.get(opened["draft_id"], MANAGER))).status_code == 409

        assert await db[PROPOSALS].count_documents({}) == 1
        assert not set(await db.list_collection_names()) & {"invoices", "invoice_create_receipts", COMMANDS, CLAIMS}
    on_real_mongo(scenario)
