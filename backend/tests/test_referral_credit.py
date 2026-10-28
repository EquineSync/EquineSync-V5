"""Referral credits (FF-27-R006, founder row B19). Real Mongo, private
database; the Stripe call is a recording fake, never a real account."""
import asyncio
import os
import uuid

import motor.motor_asyncio
import pytest

from core import referral_credit as rc


def _scenario(monkeypatch, callback, *, features="referral_credit", key="sk_test_local"):
    monkeypatch.setenv("FINANCE_FEATURES", features) if features is not None else monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    monkeypatch.setenv("STRIPE_API_KEY", key)
    monkeypatch.delenv(rc.LIVE_FLAG, raising=False)
    calls = []

    def fake_credit(customer_id, amount_cents, currency, rid, months):
        calls.append({"customer": customer_id, "amount": amount_cents, "rid": rid, "months": months})
        return {"id": f"cbtxn_{len(calls)}", "amount": -amount_cents}

    def fake_existing(customer_id, rid):
        found = [c for c in calls if c["rid"] == rid and c["customer"] == customer_id]
        return {"id": f"cbtxn_found_{rid}"} if found else None
    monkeypatch.setattr(rc, "_stripe_credit", fake_credit)
    monkeypatch.setattr(rc, "_existing_credit", fake_existing)

    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_referral_{uuid.uuid4().hex[:8]}"]
        try:
            await callback(db, calls)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


async def _member(db, uid, *, role="barn_owner", plan="starter_barn", store=False, status="active"):
    await db.users.insert_one({"id": uid, "role": role})
    row = {"id": f"store_{uid}" if store else f"sub_{uid}", "owner_user_id": uid, "barn_id": f"b_{uid}",
           "plan_tier_code": plan, "status": status}
    if not store:
        row["stripe_customer_id"] = f"cus_{uid}"
    await db.subscriptions.insert_one(row)


def test_off_by_default_and_no_money_moves(monkeypatch):
    async def check(db, calls):
        await _member(db, "r1")
        assert await rc.grant(db, referral_id="ref1", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="barn") == {"state": "off"}
        assert calls == [] and await db[rc.RECEIPTS].count_documents({}) == 0
    _scenario(monkeypatch, check, features=None)


def test_two_sided_credit_in_months_of_each_plan(monkeypatch):
    async def check(db, calls):
        await _member(db, "r1")                     # starter_barn, 6999 a month
        await _member(db, "t1", role="trainer")
        referrer = await rc.grant(db, referral_id="ref1", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="trainer")
        referee = await rc.grant(db, referral_id="ref1", beneficiary_user_id="t1", beneficiary_role="referee", referred_kind="trainer")
        assert referrer["state"] == rc.STATE_GRANTED and referrer["months"] == 2 and referrer["amount_cents"] == 2 * 6999
        assert referrer["ordinal"] == 1 and referrer["terms_version"] == rc.TERMS["version"]
        assert referee["state"] == rc.STATE_GRANTED and referee["months"] == 1 and referee["ordinal"] is None
        again = await rc.grant(db, referral_id="ref1", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="trainer")
        assert again["stripe_customer_balance_transaction_id"] == referrer["stripe_customer_balance_transaction_id"]
        assert len(calls) == 2  # the replay paid nothing
    _scenario(monkeypatch, check)


def test_the_tenth_referral_tops_the_total_up_to_twelve_months_once(monkeypatch):
    async def check(db, calls):
        await _member(db, "r1")
        for n in range(1, 10):
            got = await rc.grant(db, referral_id=f"ref{n}", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="barn")
            assert got["months"] == 1 and got["ordinal"] == n
        tenth = await rc.grant(db, referral_id="ref10", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="barn")
        assert tenth["ordinal"] == 10 and tenth["milestone"] == 10 and tenth["months"] == 3  # 9 earned + 3 = 12
        eleventh = await rc.grant(db, referral_id="ref11", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="trainer")
        assert eleventh["months"] == 2 and eleventh["milestone"] is None
    _scenario(monkeypatch, check)


def test_a_referrer_already_past_twelve_months_keeps_the_normal_credit_at_ten(monkeypatch):
    async def check(db, calls):
        await _member(db, "r1")
        for n in range(1, 10):
            await rc.grant(db, referral_id=f"ref{n}", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="trainer")
        tenth = await rc.grant(db, referral_id="ref10", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="trainer")
        assert tenth["months"] == 2 and tenth["milestone"] == 10
    _scenario(monkeypatch, check)


def test_concurrent_trigger_passes_never_share_an_ordinal(monkeypatch):
    async def check(db, calls):
        await _member(db, "r1")
        got = await asyncio.gather(*[rc.grant(db, referral_id=f"ref{n}", beneficiary_user_id="r1", beneficiary_role="referrer",
                                              referred_kind="barn") for n in range(1, 6)])
        assert sorted(g["ordinal"] for g in got) == [1, 2, 3, 4, 5]
    _scenario(monkeypatch, check)


def test_holds_keep_their_receipt_and_a_retry_completes_once(monkeypatch):
    async def check(db, calls):
        await db.users.insert_one({"id": "r1", "role": "barn_owner"})
        held = await rc.grant(db, referral_id="ref1", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="barn")
        assert held["state"] == "held_no_billing_source" and held.get("ordinal") is None
        await db.subscriptions.insert_one({"id": "sub_r1", "owner_user_id": "r1", "plan_tier_code": "starter_barn",
                                           "status": "active", "stripe_customer_id": "cus_r1"})
        done = await rc.grant(db, referral_id="ref1", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="barn")
        assert done["state"] == rc.STATE_GRANTED and done["ordinal"] == 1 and len(calls) == 1
        assert await db[rc.RECEIPTS].count_documents({}) == 1
    _scenario(monkeypatch, check)


def test_mismatched_ordinal_vets_and_store_subscriptions(monkeypatch):
    async def check(db, calls):
        await _member(db, "r1")
        await _member(db, "vet1", role="veterinarian")
        await _member(db, "s1", store=True)
        mismatch = await rc.grant(db, referral_id="ref1", beneficiary_user_id="r1", beneficiary_role="referrer",
                                  referred_kind="barn", expected_ordinal=3)
        assert mismatch["state"] == "held_ordinal_mismatch" and mismatch["ordinal"] == 1
        vet = await rc.grant(db, referral_id="ref2", beneficiary_user_id="vet1", beneficiary_role="referrer", referred_kind="barn")
        assert vet["state"] == "held_excluded_role"
        store = await rc.grant(db, referral_id="ref3", beneficiary_user_id="s1", beneficiary_role="referee", referred_kind="barn")
        assert store["state"] == rc.STATE_STORE_OFFER_OWED and store["months"] == 1
        assert calls == []  # no account credit on an Apple or Google subscription, no money for a hold
    _scenario(monkeypatch, check)


def test_a_live_key_needs_its_own_switch_and_a_provider_error_retries(monkeypatch):
    async def check(db, calls):
        await _member(db, "r1")
        held = await rc.grant(db, referral_id="ref1", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="barn")
        assert held["state"] == "held_live_not_enabled" and calls == []
    _scenario(monkeypatch, check, key="rk_live_local")

    async def flaky(db, calls):
        await _member(db, "r1")

        def boom(*_a, **_k):
            raise RuntimeError("stripe down")
        real = rc._stripe_credit
        rc._stripe_credit = boom
        held = await rc.grant(db, referral_id="ref1", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="barn")
        rc._stripe_credit = real
        assert held["state"] == "held_provider_error"
        done = await rc.grant(db, referral_id="ref1", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="barn")
        assert done["state"] == rc.STATE_GRANTED and done["ordinal"] == 1
    _scenario(monkeypatch, flaky)


def test_a_vet_who_signed_up_as_a_service_provider_is_excluded(monkeypatch):
    async def check(db, calls):
        await db.users.insert_one({"id": "v2", "role": "service_provider",
                                   "profile": {"provider_type": "veterinarian", "profile_type": "veterinarian_equine_health_professional"}})
        await db.subscriptions.insert_one({"id": "sub_v2", "owner_user_id": "v2", "plan_tier_code": "starter_barn",
                                           "status": "active", "stripe_customer_id": "cus_v2"})
        got = await rc.grant(db, referral_id="refv", beneficiary_user_id="v2", beneficiary_role="referrer", referred_kind="barn")
        assert got["state"] == "held_excluded_role" and calls == []
        assert rc.is_veterinarian({"role": "service_provider", "provider_type": "veterinarian"})
        assert rc.is_veterinarian({"role": "service_provider", "profile": {"provider_type": "Veterinarian"}})
        assert not rc.is_veterinarian({"role": "service_provider", "profile": {"provider_type": "farrier"}})
        await _member(db, "f1", role="farrier")
        assert (await rc.grant(db, referral_id="reff", beneficiary_user_id="f1", beneficiary_role="referrer",
                               referred_kind="barn"))["state"] == rc.STATE_GRANTED  # other providers are paid, non-cash
    _scenario(monkeypatch, check)


def test_concurrent_calls_for_one_referral_take_one_ordinal_and_pay_once(monkeypatch):
    async def check(db, calls):
        await _member(db, "r1")
        got = await asyncio.gather(*[rc.grant(db, referral_id="same", beneficiary_user_id="r1", beneficiary_role="referrer",
                                              referred_kind="barn") for _ in range(4)])
        assert len(calls) == 1
        assert (await db[rc.COUNTERS].find_one({"_id": "r1"}))["claimed"] == 1
        final = await db[rc.RECEIPTS].find_one({"_id": "same:referrer"})
        assert final["state"] == rc.STATE_GRANTED and final["ordinal"] == 1
        assert all(g["state"] in (rc.STATE_GRANTED, rc.STATE_IN_FLIGHT) for g in got)
    _scenario(monkeypatch, check)


def test_ordinals_are_assigned_once_per_referral_with_no_gaps(monkeypatch):
    async def check(db, calls):
        first = await rc._claim_ordinal(db, "r9", "refA:referrer", 1)
        again = await rc._claim_ordinal(db, "r9", "refA:referrer", 1)   # a retry after a lost receipt write
        other = await rc._claim_ordinal(db, "r9", "refB:referrer", 2)
        assert first["by_referral"][rc._counter_key("refA:referrer")]["ordinal"] == again["by_referral"][rc._counter_key("refA:referrer")]["ordinal"] == 1
        assert other["by_referral"][rc._counter_key("refB:referrer")] == {"ordinal": 2, "normal_months": 2} and other["claimed"] == 2
        assert rc._counter_key("x.y:referrer") != rc._counter_key("x_y:referrer")
        await asyncio.gather(*[rc._claim_ordinal(db, "r8", f"ref{n}:referrer", 1) for n in range(6)])
        counter = await db[rc.COUNTERS].find_one({"_id": "r8"})
        assert sorted(v["ordinal"] for v in counter["by_referral"].values()) == [1, 2, 3, 4, 5, 6] and counter["claimed"] == 6
        assert rc._earned_before(counter, 4) == 3
    _scenario(monkeypatch, check)


def test_a_lost_answer_is_found_on_retry_not_paid_twice(monkeypatch):
    async def check(db, calls):
        await _member(db, "r1")
        real = rc._stripe_credit

        def committed_then_lost(customer_id, amount_cents, currency, rid, months):
            real(customer_id, amount_cents, currency, rid, months)  # the fake records the credit
            raise TimeoutError("response lost")
        rc._stripe_credit = committed_then_lost
        held = await rc.grant(db, referral_id="ref1", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="barn")
        rc._stripe_credit = real
        assert held["state"] == "held_provider_error" and len(calls) == 1
        done = await rc.grant(db, referral_id="ref1", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="barn")
        assert done["state"] == rc.STATE_GRANTED and done["stripe_customer_balance_transaction_id"] == "cbtxn_found_ref1:referrer"
        assert len(calls) == 1
    _scenario(monkeypatch, check)


def test_a_crash_mid_call_is_found_on_the_next_pass(monkeypatch):
    async def check(db, calls):
        await _member(db, "r1")
        rid = "ref1:referrer"
        calls.append({"customer": "cus_r1", "amount": 6999, "rid": rid, "months": 1})  # Stripe made it; the worker died
        await db[rc.RECEIPTS].insert_one({"_id": rid, "state": rc.STATE_IN_FLIGHT, "attempt_amount_cents": 6999,
                                          "lease_token": "dead", "lease_until": "2000-01-01T00:00:00+00:00"})
        done = await rc.grant(db, referral_id="ref1", beneficiary_user_id="r1", beneficiary_role="referrer", referred_kind="barn")
        assert done["state"] == rc.STATE_GRANTED and done["stripe_customer_balance_transaction_id"] == f"cbtxn_found_{rid}"
        assert len(calls) == 1
    _scenario(monkeypatch, check)


def test_bad_arguments_are_refused():
    with pytest.raises(ValueError):
        asyncio.run(rc.grant(None, referral_id="x", beneficiary_user_id="u", beneficiary_role="friend", referred_kind="barn"))



def test_a_referred_provider_earns_the_provider_months(monkeypatch):
    async def check(db, calls):   # founder P1b; PROVIDER_REFERRER_MONTHS is a one-line change
        await _member(db, "r1")
        await _member(db, "f1", role="farrier", plan="service_provider_premium")
        referrer = await rc.grant(db, referral_id="refp", beneficiary_user_id="r1", beneficiary_role="referrer",
                                  referred_kind="provider")
        referee = await rc.grant(db, referral_id="refp", beneficiary_user_id="f1", beneficiary_role="referee",
                                 referred_kind="provider")
        assert referrer["state"] == rc.STATE_GRANTED and referrer["months"] == rc.PROVIDER_REFERRER_MONTHS
        assert referee["state"] == rc.STATE_GRANTED and referee["months"] == 1
        with pytest.raises(ValueError):
            await rc.grant(db, referral_id="refx", beneficiary_user_id="r1", beneficiary_role="referrer",
                           referred_kind="practice")
    _scenario(monkeypatch, check)



def test_a_provider_referral_takes_no_milestone_ordinal(monkeypatch):
    async def check(db, calls):   # the 10th-referral top-up counts barns and trainers only
        await _member(db, "r1")
        for n in range(1, 10):
            await rc.grant(db, referral_id=f"ref{n}", beneficiary_user_id="r1", beneficiary_role="referrer",
                           referred_kind="barn")
        prov = await rc.grant(db, referral_id="refp", beneficiary_user_id="r1", beneficiary_role="referrer",
                              referred_kind="provider")
        assert prov["ordinal"] is None and prov["milestone"] is None and prov["months"] == rc.PROVIDER_REFERRER_MONTHS
        tenth = await rc.grant(db, referral_id="ref10", beneficiary_user_id="r1", beneficiary_role="referrer",
                               referred_kind="barn")
        assert tenth["ordinal"] == 10 and tenth["milestone"] == 10 and tenth["months"] == 12 - 9
    _scenario(monkeypatch, check)
