"""FF-34-R003: refund phase observations hold on real Mongo.

``observe`` and ``complete`` compare the whole held ``financial_effect``
subdocument. The receipt suite proves the route on fakes; this proves the
compare-and-set on a real server, where an embedded document only matches
when every field and its order are equal.
"""
import asyncio
import uuid

import pytest
from fastapi import HTTPException

from core import financial_effect_claims as effects
from core.mongo import mongo_client_kwargs

PURCHASE = {"id": "purchase-1", "status": "active", "total": 16050, "currency": "usd",
            "stripe_payment_intent_id": "pi_synthetic", "lesson_credits_remaining": 10}
USER = {"id": "trainer-1"}
INTENT = {"format_version": "trainer-package-refund-receipt-v1", "refund_cents": 10500}
REFUND = {"id": "re_synthetic", "amount": 10500, "currency": "usd", "validation": "confirmed", "issues": []}


@pytest.fixture
def run(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def runner(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_financial_effect_test_" + uuid.uuid4().hex]
            try:
                await db.trainer_package_purchases.insert_one(dict(PURCHASE))
                await scenario(db.trainer_package_purchases)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return runner


async def held(collection):
    return await collection.find_one({"id": PURCHASE["id"]}, {"_id": 0})


async def refused(call):
    with pytest.raises(HTTPException) as exc:
        await call
    assert exc.value.status_code == 409
    return exc.value


def test_phases_survive_a_reread_and_completion_archives_exactly_them(run):
    async def scenario(collection):
        effect = await effects.claim(collection, PURCHASE, user=USER, kind="refund", request_id="request-1")
        effect = await effects.observe(collection, PURCHASE, effect, phase="intent", observation=INTENT)
        # A new process holds only what Mongo returns, in Mongo's field order.
        reread = (await held(collection))["financial_effect"]
        assert reread == effect and list(reread) == list(effect)
        effect = await effects.observe(collection, PURCHASE, reread, phase="refund", observation=REFUND)
        proof = await effects.complete(collection, PURCHASE, effect, {"status": "refunded"}, provider_id="re_synthetic")
        row = await held(collection)
        assert row["financial_effect"] is None and row["status"] == "refunded"
        assert row["financial_effects"] == [proof]
        assert proof["observations"] == {"intent": INTENT, "refund": REFUND}
        assert proof["state"] == "completed" and proof["provider_id"] == "re_synthetic"
    run(scenario)


def test_racing_observations_from_one_held_effect_have_one_winner(run):
    async def scenario(collection):
        effect = await effects.claim(collection, PURCHASE, user=USER, kind="refund", request_id="request-1")
        results = await asyncio.gather(
            effects.observe(collection, PURCHASE, effect, phase="intent", observation=INTENT),
            effects.observe(collection, PURCHASE, effect, phase="refund", observation=REFUND),
            return_exceptions=True)
        assert sum(isinstance(r, dict) for r in results) == 1
        assert sum(isinstance(r, HTTPException) and r.status_code == 409 for r in results) == 1
        stored = (await held(collection))["financial_effect"]
        assert len(stored["observations"]) == 1 and stored["state"] == "pending"
    run(scenario)


def test_conflicting_or_stale_phase_facts_keep_the_action_held(run):
    async def scenario(collection):
        first = await effects.claim(collection, PURCHASE, user=USER, kind="refund", request_id="request-1")
        current = await effects.observe(collection, PURCHASE, first, phase="intent", observation=INTENT)
        # A different fact for a saved phase is refused before any write.
        await refused(effects.observe(collection, PURCHASE, current, phase="intent", observation={**INTENT, "refund_cents": 1}))
        # The pre-intent copy is stale: it can neither observe nor complete.
        await refused(effects.observe(collection, PURCHASE, first, phase="refund", observation=REFUND))
        await refused(effects.complete(collection, PURCHASE, {**first, "observations": {}}, {"status": "refunded"}))
        row = await held(collection)
        assert row["financial_effect"] == current and row["status"] == "active"
        assert "financial_effects" not in row
    run(scenario)


def test_reordered_copy_of_the_held_effect_fails_closed(run):
    async def scenario(collection):
        effect = await effects.claim(collection, PURCHASE, user=USER, kind="refund", request_id="request-1")
        effect = await effects.observe(collection, PURCHASE, effect, phase="intent", observation=INTENT)
        reordered = dict(reversed(list(effect.items())))
        assert reordered == effect
        # Equal in Python, not the stored document: held, never released.
        await refused(effects.complete(collection, PURCHASE, reordered, {"status": "refunded"}))
        assert (await held(collection))["financial_effect"] == effect
    run(scenario)


def test_unobserved_effects_keep_their_original_completion_contract(run):
    async def scenario(collection):
        effect = await effects.claim(collection, PURCHASE, user=USER, kind="refund", request_id="request-1")
        proof = await effects.complete(collection, PURCHASE, effect, {"status": "refunded"})
        assert "observations" not in proof
        row = await held(collection)
        assert row["financial_effect"] is None and row["financial_effects"] == [proof]
    run(scenario)
