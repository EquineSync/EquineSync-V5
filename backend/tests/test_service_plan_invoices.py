"""Service plans drive the provider's recurring invoices (founder, 28 Oct 2026).

Real Mongo, private database per test. Providers' ``billing_terms`` /
``billable_plan_ids`` are stood in for, so these tests pin Finance's half: the
period schedule, what each period bills, one invoice per period, and that an
end stops only later periods. The invoice is built by the real provider-invoice
daily pass (routes/service_provider_payments.run_invoice_automation).
"""
import asyncio
import os
import uuid
from datetime import date

import motor.motor_asyncio
import pytest

from core import provider_service_plans as sp
from core import service_plan_invoices as spi

PLAN = "plan_1"


def _terms(on, **changes):
    base = {"plan_id": PLAN, "horse_id": "horse_1", "barn_id": "barn_1", "provider_user_id": "u_prov",
            "payee_user_id": "u_prov", "owner_user_id": "u_owner", "payer_user_id": "u_owner", "version": 1,
            "terms_ref": "ref_v1", "service": "Farrier trim", "category": "farrier", "cadence": "monthly",
            "price_cents": 8000, "effective_from": "2026-09-15", "anchor": "2026-09-15", "state": "active", "pause": None}
    return {**base, **changes}


def _scenario(monkeypatch, callback, *, features="service_plan_invoices", schedule=None):
    """``schedule(on)`` returns the terms for day ``on`` (None = not billable)."""
    if features is None:
        monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    else:
        monkeypatch.setenv("FINANCE_FEATURES", features)
    state = {"schedule": schedule or (lambda on: _terms(on))}

    async def billable(db, on):
        return [PLAN]

    async def terms(db, plan_id, on):
        got = state["schedule"](on)
        return dict(got) if got else None
    monkeypatch.setattr(sp, "billable_plan_ids", billable, raising=False)
    monkeypatch.setattr(sp, "billing_terms", terms, raising=False)

    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_spi_{uuid.uuid4().hex[:8]}"]
        await db.users.insert_many([{"id": "u_prov", "role": "farrier", "full_name": "Pat Farrier", "barn_id": "barn_1"},
                                    {"id": "u_owner", "role": "horse_owner", "full_name": "Owner", "barn_id": "barn_1",
                                     "email": "owner@example.com"}])
        await db.horses.insert_one({"id": "horse_1", "name": "Comet", "barn_id": "barn_1", "owner_id": "u_owner"})
        from routes.service_provider_payments import build_router

        async def nobody():
            return {}
        automation = build_router(db=db, get_current_user=nobody).run_invoice_automation
        try:
            await callback(db, automation, state)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


@pytest.mark.parametrize("cadence,anchor,day,expected", [
    ("weekly", "2026-10-01", "2026-10-15", "2026-10-15"),
    ("weekly", "2026-10-01", "2026-10-17", "2026-10-15"),
    ("every_2_weeks", "2026-10-01", "2026-10-20", "2026-10-15"),
    ("every_8_weeks", "2026-10-01", "2026-11-20", "2026-10-01"),
    ("monthly", "2026-09-15", "2026-10-14", "2026-09-15"),
    ("monthly", "2026-09-15", "2026-10-15", "2026-10-15"),
    ("monthly", "2026-01-31", "2026-02-28", "2026-02-28"),
    ("monthly", "2026-01-31", "2026-03-30", "2026-02-28"),
    ("monthly", "2026-01-31", "2026-03-31", "2026-03-31"),
    ("quarterly", "2026-01-15", "2026-06-30", "2026-04-15"),
])
def test_period_schedule(cadence, anchor, day, expected):
    got = spi.period_start_on_or_before(date.fromisoformat(anchor), cadence, date.fromisoformat(day))
    assert got.isoformat() == expected
    assert spi.period_start_on_or_before(date.fromisoformat(anchor), cadence, date(2025, 1, 1)) is None


def test_switch_off_bills_nothing(monkeypatch):
    async def check(db, run, state):
        result = await run(date(2026, 10, 15))
        assert "service_plans" not in result and await db.provider_invoices.count_documents({}) == 0
    _scenario(monkeypatch, check, features=None)


def test_one_invoice_per_period_at_the_agreed_price(monkeypatch):
    async def check(db, run, state):
        await run(date(2026, 10, 15))
        await run(date(2026, 10, 15))
        await run(date(2026, 10, 20))   # same period
        rows = await db.provider_invoices.find({}, {"_id": 0}).to_list(None)
        assert len(rows) == 1
        inv = rows[0]
        assert inv["total"] == 80.0 and inv["owner_id"] == "u_owner" and inv["source"] == "service_plan"
        assert inv["service_plan_id"] == PLAN and inv["period_key"] == "2026-10-15" and inv["status"] == "open"
        assert inv["id"] == spi.invoice_id_for(PLAN, "2026-10-15")
        await run(date(2026, 11, 15))
        assert await db.provider_invoices.count_documents({}) == 2
    _scenario(monkeypatch, check)


def test_concurrent_passes_create_one_invoice(monkeypatch):
    async def check(db, run, state):
        await asyncio.gather(run(date(2026, 10, 15)), run(date(2026, 10, 15)), run(date(2026, 10, 16)))
        assert await db.provider_invoices.count_documents({}) == 1
    _scenario(monkeypatch, check)


def test_a_pause_bills_as_agreed(monkeypatch):
    for charges, expected in (("paused", None), ("reduced", 25.0), ("continue", 80.0)):
        def schedule(on, charges=charges):
            return _terms(on, state="paused", pause={"charges": charges, "reduced_price_cents": 2500,
                                                      "starts_on": "2026-10-01", "returns_on": "2026-12-01"})

        async def check(db, run, state, expected=expected, charges=charges):
            await run(date(2026, 10, 15))
            rows = await db.provider_invoices.find({}, {"_id": 0}).to_list(None)
            if expected is None:
                assert rows == []
            else:
                assert len(rows) == 1 and rows[0]["total"] == expected
                assert ("reduced pause charge of $25.00" in rows[0]["items"][0]["description"]) == (charges == "reduced")
        _scenario(monkeypatch, check, schedule=schedule)


# --- A reduced charge bills the lower of it and the period's price (FF-46-R006 Q60, approved 28 Dec 2026) -------------
CAPPED = "billed at the plan's price, which is lower than the reduced pause charge of $80.00"


def _paused(on, price_cents=9000, **changes):
    pause = {"charges": "reduced", "reduced_price_cents": 8000, "starts_on": "2026-09-15", "returns_on": "2026-12-31"}
    return _terms(on, state="paused", pause=pause, price_cents=price_cents, **changes)


async def _billed(db):
    rows = sorted(await db.provider_invoices.find({}, {"_id": 0}).to_list(None), key=lambda r: r["period_key"])
    return [(r["period_key"], r["total"], r["items"][0]["description"]) for r in rows]


def test_a_reduced_charge_bills_the_lower_of_it_and_the_period_price():
    assert spi.period_amount_cents(_paused("2026-10-15", 9000)) == 8000   # below the price: the reduced charge
    assert spi.period_amount_cents(_paused("2026-10-15", 8000)) == 8000
    assert spi.period_amount_cents(_paused("2026-10-15", 7500)) == 7500   # the price is lower: the price
    assert spi.period_amount_cents(_paused("2026-10-15", None)) is None   # a price of nothing bills nothing
    assert spi.period_amount_cents(_paused("2026-10-15", 0)) is None
    other = dict(_paused("2026-10-15", 7500)["pause"], charges="paused")
    assert spi.period_amount_cents(_terms("2026-10-15", state="paused", pause=other, price_cents=7500)) is None
    other["charges"] = "continue"
    assert spi.period_amount_cents(_terms("2026-10-15", state="paused", pause=other, price_cents=7500)) == 7500


def test_a_reduced_charge_below_the_price_is_billed_and_named_as_before(monkeypatch):
    for price in (9000, 8000):
        async def check(db, run, state):
            await run(date(2026, 10, 15))
            [(_, total, line)] = await _billed(db)
            assert total == 80.0 and line.endswith(": reduced pause charge of $80.00") and CAPPED not in line
        _scenario(monkeypatch, check, schedule=lambda on, price=price: _paused(on, price))


def test_a_price_agreed_below_the_reduced_charge_is_billed_instead(monkeypatch):
    """A: the 9000 plan's pause at 8000, then a version at 7500 that governs the paused periods."""
    async def check(db, run, state):
        await run(date(2026, 10, 15))
        await run(date(2026, 11, 15))
        billed = await _billed(db)
        assert [(k, t) for k, t, _ in billed] == [("2026-10-15", 75.0), ("2026-11-15", 75.0)]
        assert all(line.endswith(": " + CAPPED) for _, _, line in billed)
    _scenario(monkeypatch, check, schedule=lambda on: _paused(on, 7500, version=2, terms_ref="ref_v2"))


def test_a_price_drop_inside_the_pause_bills_from_its_period_and_leaves_earlier_invoices(monkeypatch):
    """A2: the pause from 15 Sep at 8000; a version at 7500 governs from 15 Oct."""
    def schedule(on):
        return _paused(on, 7500, version=2, terms_ref="ref_v2") if on >= "2026-10-15" else _paused(on, 9000)

    async def check(db, run, state):
        await run(date(2026, 9, 15))
        await run(date(2026, 10, 15))
        await run(date(2026, 9, 20))   # the first period again, after the drop
        billed = await _billed(db)
        assert [(k, t) for k, t, _ in billed] == [("2026-09-15", 80.0), ("2026-10-15", 75.0)]
        assert billed[0][2].endswith(": reduced pause charge of $80.00") and billed[1][2].endswith(": " + CAPPED)
    _scenario(monkeypatch, check, schedule=schedule)


def test_a_continuation_below_the_reduced_charge_bills_its_price_after_the_clipped_last_term_period(monkeypatch):
    """B: the term at 9000 ends 20 Oct during a pause at 8000; the month-to-month continuation at 7000 starts 21 Oct."""
    def schedule(on):
        if on >= "2026-10-21":
            return _paused(on, 7000, anchor="2026-10-21", term_ends_on=None)
        return _paused(on, 9000, term_ends_on="2026-10-20")

    async def check(db, run, state):
        for day in (date(2026, 9, 15), date(2026, 10, 15), date(2026, 10, 21), date(2026, 11, 21)):
            await run(day)
        billed = await _billed(db)
        assert [(k, t) for k, t, _ in billed] == [("2026-09-15", 80.0), ("2026-10-15", round(8000 * 6 / 31) / 100),
                                                  ("2026-10-21", 70.0), ("2026-11-21", 70.0)]
        assert billed[1][2].endswith("to the term's end on 2026-10-20: reduced pause charge of $15.48")
        assert billed[2][2].endswith(": " + CAPPED) and billed[3][2].endswith(": " + CAPPED)
    _scenario(monkeypatch, check, schedule=schedule)


def test_a_clipped_last_term_period_clips_the_lower_amount(monkeypatch):
    def schedule(on):
        if on >= "2026-10-21":
            return _paused(on, 7000, anchor="2026-10-21", term_ends_on=None)
        return _paused(on, 7500, version=2, terms_ref="ref_v2", term_ends_on="2026-10-20")

    async def check(db, run, state):
        await run(date(2026, 10, 15))
        [(_, total, line)] = await _billed(db)
        assert total == round(7500 * 6 / 31) / 100
        assert line.endswith("to the term's end on 2026-10-20: " + CAPPED)
    _scenario(monkeypatch, check, schedule=schedule)


def test_an_end_stops_later_periods_and_leaves_past_invoices(monkeypatch):
    async def check(db, run, state):
        await run(date(2026, 10, 15))
        before = await db.provider_invoices.find_one({}, {"_id": 0})
        state["schedule"] = lambda on: None if on >= "2026-11-01" else _terms(on)   # ended 1 Nov (or sold, suspended)
        await run(date(2026, 11, 15))
        await run(date(2026, 12, 15))
        assert await db.provider_invoices.count_documents({}) == 1
        assert await db.provider_invoices.find_one({}, {"_id": 0}) == before
    _scenario(monkeypatch, check)


def test_a_mid_period_change_applies_from_the_next_period(monkeypatch):
    def schedule(on):
        return _terms(on, version=2, terms_ref="ref_v2", price_cents=9000) if on >= "2026-10-20" else _terms(on)

    async def check(db, run, state):
        await run(date(2026, 10, 25))   # first pass after the change, inside the period that began 15 Oct
        await run(date(2026, 11, 15))
        totals = sorted((r["period_key"], r["total"]) for r in await db.provider_invoices.find({}, {"_id": 0}).to_list(None))
        assert totals == [("2026-10-15", 80.0), ("2026-11-15", 90.0)]
    _scenario(monkeypatch, check, schedule=schedule)


def test_a_pass_that_died_mid_creation_is_finished_once(monkeypatch):
    async def check(db, run, state):
        key = f"{PLAN}:2026-10-15"
        await db[spi.CLAIMS].insert_one({"_id": key, "plan_id": PLAN, "period_start": "2026-10-15", "state": "creating",
                                         "invoice_id": spi.invoice_id_for(PLAN, "2026-10-15"),
                                         "lease_until": "2999-01-01T00:00:00+00:00"})
        await run(date(2026, 10, 15))
        assert await db.provider_invoices.count_documents({}) == 0   # another pass still holds it
        await db[spi.CLAIMS].update_one({"_id": key}, {"$set": {"lease_until": "2000-01-01T00:00:00+00:00"}})
        await run(date(2026, 10, 15))
        await run(date(2026, 10, 15))
        assert await db.provider_invoices.count_documents({}) == 1
        assert (await db[spi.CLAIMS].find_one({"_id": key}))["state"] == "done"
    _scenario(monkeypatch, check)


def test_an_old_period_is_not_billed_as_a_backlog(monkeypatch):
    async def check(db, run, state):
        state["schedule"] = lambda on: _terms(on, cadence="quarterly", anchor="2026-01-15", effective_from="2026-01-15")
        await run(date(2026, 6, 30))   # period began 15 Apr, more than 31 days earlier
        assert await db.provider_invoices.count_documents({}) == 0
    _scenario(monkeypatch, check)


def test_the_last_term_period_stops_at_the_term_end_and_the_continuation_starts_its_own_chain(monkeypatch):
    """Providers' example: a 6-week plan from 1 Jan whose term ends 30 Jun; the
    last term period 18 Jun..29 Jul is clipped at 30 Jun, and the
    month-to-month continuation bills its own month from 1 Jul."""
    def schedule(on):
        if on >= "2026-07-01":
            return _terms(on, cadence="monthly", anchor="2026-07-01", price_cents=9000, state="active", term_ends_on=None)
        return _terms(on, cadence="every_6_weeks", anchor="2026-01-01", effective_from="2026-01-01",
                      term_ends_on="2026-06-30")

    async def check(db, run, state):
        await run(date(2026, 6, 18))
        await run(date(2026, 7, 1))
        rows = sorted(await db.provider_invoices.find({}, {"_id": 0}).to_list(None), key=lambda r: r["period_key"])
        assert [(r["period_key"], r["total"]) for r in rows] == [("2026-06-18", round(8000 * 13 / 42) / 100), ("2026-07-01", 90.0)]
        assert "to the term's end on 2026-06-30" in rows[0]["items"][0]["description"]
    _scenario(monkeypatch, check, schedule=schedule)


def test_a_period_ending_exactly_at_the_term_end_is_not_clipped():
    anchor = date(2026, 1, 1)
    assert spi.clipped_cents(8000, anchor, "every_6_weeks", date(2026, 6, 18), "2026-07-29") == (8000, None)
    assert spi.clipped_cents(8000, anchor, "every_6_weeks", date(2026, 6, 18), None) == (8000, None)
    assert spi.clipped_cents(8000, date(2026, 1, 31), "monthly", date(2026, 2, 28), "2026-03-30") == (8000, None)


def test_one_failing_plan_neither_stops_the_others_nor_the_reminders(monkeypatch):
    from routes import service_provider_payments as spp
    from core.provider_payee import PayeeError
    real = spp.payee_rules.resolve_payee

    async def payee(db, user, requested, **kw):
        if user.get("id") == "u_bad":
            raise PayeeError(422, "choose a payee")
        return await real(db, user, requested, **kw)
    monkeypatch.setattr(spp.payee_rules, "resolve_payee", payee)

    async def check(db, run, state):
        await db.users.insert_one({"id": "u_bad", "role": "farrier", "full_name": "Two Practices", "barn_id": "barn_1"})

        async def billable(db_, on):
            return ["plan_bad", PLAN]

        async def terms(db_, plan_id, on):
            return _terms(on, plan_id=plan_id, provider_user_id="u_bad" if plan_id == "plan_bad" else "u_prov")
        monkeypatch.setattr(sp, "billable_plan_ids", billable, raising=False)
        monkeypatch.setattr(sp, "billing_terms", terms, raising=False)
        result = await run(date(2026, 10, 15))
        assert result["service_plans"]["failed"] == 1 and result["service_plans"]["generated"] == 1
        assert "reminders" in result
        assert [r["service_plan_id"] for r in await db.provider_invoices.find({}, {"_id": 0}).to_list(None)] == [PLAN]
        claim = await db[spi.CLAIMS].find_one({"_id": "plan_bad:2026-10-15"})
        assert claim["state"] == "creating" and claim["last_error"] == "PayeeError" and claim["attempts"] == 1
    _scenario(monkeypatch, check)


def test_due_date_notice_retry_and_the_unique_period_index(monkeypatch):
    from pymongo.errors import DuplicateKeyError

    async def check(db, run, state):
        today = date(2026, 10, 15)
        await run(today)
        inv = await db.provider_invoices.find_one({}, {"_id": 0})
        assert inv["owner_notified_at"]
        assert inv["due_date"] >= (date.today()).isoformat()  # due DUE_DAYS after the day it is made, never in the past
        # a pass that inserted but died before the notice: the next pass tells the owner, once
        await db.provider_invoices.update_one({"id": inv["id"]}, {"$unset": {"owner_notified_at": ""}})
        await db[spi.CLAIMS].update_one({"_id": f"{PLAN}:2026-10-15"}, {"$set": {"state": "creating", "lease_until": None}})
        await run(today)
        assert (await db.provider_invoices.find_one({"id": inv["id"]}))["owner_notified_at"]
        assert await db.provider_invoices.count_documents({}) == 1
        with pytest.raises(DuplicateKeyError):
            await db.provider_invoices.insert_one({"id": "other", "service_plan_id": PLAN, "period_key": "2026-10-15"})
    _scenario(monkeypatch, check)


def test_a_same_cadence_renewal_keeps_the_last_term_period_whole(monkeypatch):
    """v1 runs to 30 Jun; a renewal from 1 Jul keeps the monthly chain anchored
    on 15 Jan, so the 15 Jun period is billed whole, never clipped to 30 Jun
    (clipping would leave 1-14 Jul unbilled)."""
    def schedule(on):
        if on >= "2027-07-01":
            return _terms(on, version=2, terms_ref="ref_v2", anchor="2027-01-15", effective_from="2027-07-01",
                          term_ends_on="2027-12-31")
        return _terms(on, anchor="2027-01-15", effective_from="2027-01-15", term_ends_on="2027-06-30")

    async def check(db, run, state):
        await run(date(2027, 6, 15))
        await run(date(2027, 7, 15))
        totals = sorted((r["period_key"], r["total"]) for r in await db.provider_invoices.find({}, {"_id": 0}).to_list(None))
        assert totals == [("2027-06-15", 80.0), ("2027-07-15", 80.0)]
    _scenario(monkeypatch, check, schedule=schedule)


def test_a_plan_whose_terms_cannot_be_read_does_not_stop_the_others(monkeypatch):
    async def check(db, run, state):
        async def billable(db_, on):
            return ["plan_broken", PLAN]

        async def terms(db_, plan_id, on):
            if plan_id == "plan_broken":
                raise KeyError("pause")
            return _terms(on)
        monkeypatch.setattr(sp, "billable_plan_ids", billable, raising=False)
        monkeypatch.setattr(sp, "billing_terms", terms, raising=False)
        result = await run(date(2026, 10, 15))
        assert result["service_plans"]["failed"] == 1 and result["service_plans"]["generated"] == 1
    _scenario(monkeypatch, check)


def test_the_real_billing_terms_drive_one_invoice_per_period(client, isolated_app_database, monkeypatch):
    """End to end against Providers' real billing_terms / billable_plan_ids
    (#728): an offered and accepted 6-week plan bills its first period once,
    and the next period six weeks later, at the agreed price, to the owner."""
    from datetime import timedelta
    from tests.test_provider_service_plans import OWNER, accept_v, day, offer, seed
    monkeypatch.setenv("PROVIDER_FEATURES", "service_plans")
    monkeypatch.setenv("FINANCE_FEATURES", "service_plan_invoices")
    seed(isolated_app_database)
    made = offer(client)
    assert made.status_code in (200, 201), made.text
    accepted = accept_v(client, made.json())
    assert accepted.status_code in (200, 201), accepted.text
    billed = []

    async def create(terms, start, amount, invoice_id, reduced, clipped_to):
        billed.append((start, amount, terms["owner_user_id"], clipped_to))

    first = date.fromisoformat(day(7))

    async def go():
        mongo = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = mongo[isolated_app_database.name]
        try:
            await spi.materialize(db, first, create_invoice=create)
            await spi.materialize(db, first, create_invoice=create)
            await spi.materialize(db, first + timedelta(days=42), create_invoice=create)
        finally:
            mongo.close()
    asyncio.run(go())
    assert billed == [(first.isoformat(), 9000, OWNER, None), ((first + timedelta(days=42)).isoformat(), 9000, OWNER, None)]
