"""A platform administrator's free period (core/free_periods.py; the routes in routes/admin_billing_actions.py).

A free period is a comped plan with an end: the comp row (core/comped_plans.py) carries ``free_period_ends_at``, a
UTC instant. The lead's answer on the design (slice 1):
- the switch ``FINANCE_FEATURES=free_period`` decides only whether the routes exist; a row that carries an end is
  read with it whatever the switch says;
- in force means ``now < free_period_ends_at``: at the instant itself it is over;
- a barn plan or one of the three trainer plans, nothing else (422);
- an end more than 36 months after the request is 422, and an extension may again reach 36 months from its own day;
- an open-ended comp already on the workspace is refused (409 ``free_period_would_replace_comp``);
- an end that has passed may be moved again, recorded as ``free_period.reopen``; one ended with ``/end`` is not;
- a list for the admin screen, newest end first, with a cursor and a state filter;
- after the end, ``free_periods.after_end`` says what the account is: ``never_paid`` for now.

Real Mongo, the admin billing router alone, the clock pinned. Every test imports the module it tests itself, so a
missing module fails the test by name rather than stopping collection.
"""
from __future__ import annotations

import asyncio
import importlib
import logging
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core import audit
from core.billing_workspace import personal_workspace_id
from core.mongo import mongo_client_kwargs
from privileged_session_support import proven_verdict

SUPER = {"id": "sa-1", "role": "admin", "barn_id": "hq", "email": "sa-1@equinesync.test",
         "platform_role": "super_admin", "_privileged_session": proven_verdict()}
BILLING_ADMIN = {**SUPER, "id": "ba-1", "platform_role": "billing_admin"}
AUDITOR = {**SUPER, "id": "aud-1", "platform_role": "read_only_auditor"}
STALE_STEP_UP = {**SUPER, "id": "sa-2", "_privileged_session": proven_verdict(step_up=False)}


def _person(**fields):
    person = {"email": f"{fields['id']}@example.test", "full_name": fields["id"].title(), "email_verified": True,
              "workspace": "private", **fields}
    person.setdefault("barn_id", personal_workspace_id(person))
    return person


TRAINER = _person(id="trainer-1", role="trainer")
BARN_OWNER = _person(id="bo-1", role="barn_owner")               # a barn owner with no barn yet
BARN_OWNER_IN_A_BARN = _person(id="bo-2", role="barn_owner", workspace=None, barn_id="facility")
BARN_OWNER_IN_A_BARN_STILL_PRIVATE = _person(id="bo-3", role="barn_owner", barn_id="facility")
BARN_OWNER_NOT_IN_THEIR_WORKSPACE = _person(id="bo-4", role="barn_owner", workspace=None)
OWNER = _person(id="owner-1", role="horse_owner")
MINOR_TRAINER = _person(id="kid-1", role="trainer", minor_status="minor")
WHY = "Pilot facility, free through the spring"

GRANT = "/api/admin/billing/free-periods"
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
END = datetime(2027, 3, 1, 17, 0, tzinfo=timezone.utc)
END_TEXT = "2027-03-01T17:00:00Z"
SECOND = timedelta(seconds=1)
LATER_GRANT = "2026-12-14T12:30:00.000000+00:00"   # when a plan given on the same record meanwhile was given
BARN_PLANS = ("starter_barn", "advanced_barn", "elite_barn")
TRAINER_PLANS = ("trainer_no_lesson", "trainer_lesson_15", "trainer_lesson_50")


def fp():
    return importlib.import_module("core.free_periods")


def stored(instant: datetime) -> str:
    """How an end is stored: UTC, to the microsecond, so stored ends sort as text in time order."""
    return instant.astimezone(timezone.utc).isoformat(timespec="microseconds")


class Clock:
    """The request's clock, pinned: core.free_periods.now() answers ``at``."""

    def __init__(self, at: datetime):
        self.at = at

    def __call__(self) -> datetime:
        return self.at


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setattr(audit, "_state", deepcopy(audit._state))
    monkeypatch.setenv("FINANCE_FEATURES", "free_period")
    # The authority and paywall settings start known, not inherited (CodeRabbit on #1981): the role matrix off, so an
    # auditor is refused the reads, and the paywall gate on. A test that needs either other way sets it.
    for name in ("IDENTITY_FEATURES", "PAYWALL_GATE_DISABLED"):
        monkeypatch.delenv(name, raising=False)

    def run(scenario, user=SUPER, at=NOW):
        clock = Clock(at)
        monkeypatch.setattr(fp(), "now", clock)

        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_free_periods_test_" + uuid.uuid4().hex]
            monkeypatch.setattr(audit, "db", db)
            try:
                # barns.id is unique, as startup makes it on the app's database (core/tenancy): this test's own
                # database gets it here (the lead's fourth point on #2101, 7807824714).
                from core import tenancy
                await tenancy.ensure_barn_id_index(db)
                await db.users.insert_many([dict(p) for p in (
                    TRAINER, BARN_OWNER, BARN_OWNER_IN_A_BARN, BARN_OWNER_IN_A_BARN_STILL_PRIVATE,
                    BARN_OWNER_NOT_IN_THEIR_WORKSPACE, OWNER, MINOR_TRAINER)])
                await db.barns.insert_one({"id": "facility", "name": "Spring Facility", "created_by": "mgr-1",
                                           "created_at": "2026-10-01T00:00:00+00:00"})
                from routes.admin_billing_actions import build_router
                who = {"user": user}

                async def current():
                    return dict(who["user"])
                app = FastAPI()
                app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    api.clock, api.who = clock, who
                    await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


def grant(api, **body):
    return api.post(GRANT, json={"reason": WHY, "ends_at": END_TEXT, **body})


def end_date(api, row_id, ends_at, reason="Extended for the pilot's second phase"):
    return api.post(f"{GRANT}/{row_id}/end-date", json={"ends_at": ends_at, "reason": reason})


def end(api, row_id, reason="The pilot finished early, back to free"):
    return api.post(f"{GRANT}/{row_id}/end", json={"reason": reason})


def give_comp(api, tier="advanced_barn"):
    """An open-ended comp on the facility, through the comp route."""
    return api.post("/api/admin/billing/comps", json={"plan_tier_code": tier, "barn_id": "facility",
                                                      "reason": "Open-ended comp for the pilot cohort"})


def code(response):
    return response.json()["detail"]["code"]


# --- core/free_periods.py ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("offset,in_force", [(-SECOND, True), (timedelta(0), False), (SECOND, False)],
                         ids=["a_second_before", "at_the_end", "a_second_after"])
def test_a_free_period_is_in_force_before_its_end_and_over_at_it(offset, in_force):
    row = {"billing_provider": "comped", "free_period_ends_at": stored(END)}
    assert fp().in_force(row, END + offset) is in_force


def test_a_row_without_an_end_is_in_force_at_any_instant():
    """R6: today's open-ended comp reads exactly as now."""
    for row in ({"billing_provider": "comped"}, {"billing_provider": "comped", "free_period_ends_at": None},
                {"billing_provider": "stripe", "status": "active"}):
        assert fp().in_force(row, NOW) and fp().in_force(row, datetime(2099, 1, 1, tzinfo=timezone.utc))


def test_an_end_that_cannot_be_read_is_read_as_over():
    """Nothing but the routes writes the end, as stored() writes it; a value that is not one is never read as a
    free period without an end."""
    assert fp().in_force({"free_period_ends_at": "next spring"}, NOW) is False
    assert fp().in_force({"free_period_ends_at": 20270301}, NOW) is False


def test_an_end_that_cannot_be_put_in_utc_is_not_an_instant():
    """CodeRabbit on #1981: the first instant Python's datetime holds, written an hour east of UTC, passes the shape
    and the zone and then cannot be moved to UTC. It is not an instant the routes take; an hour later it is."""
    assert fp().parse_end("0001-01-01T00:00+01:00") is None
    assert fp().parse_end("0001-01-01T01:00+01:00") == datetime(1, 1, 1, tzinfo=timezone.utc)


def test_every_end_the_routes_store_has_the_shape_the_list_takes():
    """The list's filter and cursor take only ends of STORED_SHAPE, so every end stored() writes must have it."""
    import re
    for instant in (END, NOW, datetime(1, 1, 1, tzinfo=timezone.utc),
                    datetime(9999, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc),
                    datetime(2027, 3, 1, 12, 0, tzinfo=timezone(timedelta(hours=-5)))):
        assert re.match(fp().STORED_SHAPE, fp().stored(instant)), fp().stored(instant)
    assert not re.match(fp().STORED_SHAPE, "next spring") and not re.match(fp().STORED_SHAPE, END_TEXT)


def test_an_end_that_cannot_be_put_in_utc_is_refused_not_an_error(on_mongo):
    async def scenario(db, api):
        r = await grant(api, plan_tier_code="starter_barn", barn_id="facility", ends_at="0001-01-01T00:00+01:00")
        assert r.status_code == 422 and code(r) == "free_period_ends_at", r.text
        r = await api.get(GRANT, params={"cursor": "0001-01-01T00:00+01:00|comp_facility"})
        assert r.status_code == 422 and code(r) == "free_period_cursor", r.text
    on_mongo(scenario)


@pytest.mark.parametrize("row,counts", [
    ({"barn_id": "a", "open_ended_comp_given_at": {"account_id": "a", "comped_at": "2026-11-01"}}, True),
    ({"barn_id": "b", "open_ended_comp_given_at": {"account_id": "a", "comped_at": "2026-11-01"}}, False),
    ({"open_ended_comp_given_at": {"comped_at": "2026-11-01"}}, False),
    ({"barn_id": None, "open_ended_comp_given_at": {"account_id": None}}, False),
    ({"barn_id": "", "open_ended_comp_given_at": {"account_id": ""}}, False),
    ({"barn_id": "a", "open_ended_comp_given_at": "2026-11-01"}, False),
    ({"barn_id": "a"}, False),
], ids=["its_own_account", "another_account", "no_account_on_a_row_without_one", "none_and_none", "empty_and_empty",
        "a_bare_date", "nothing_kept"])
def test_an_open_ended_comp_counts_only_on_the_account_it_names(row, counts):
    assert fp().open_ended_comp_counts(row) is counts
    assert fp().open_ended_comp("a", "2026-11-01") == {"account_id": "a", "comped_at": "2026-11-01"}


def test_after_the_end_the_account_is_read_as_one_that_never_paid():
    assert fp().after_end({"free_period_ends_at": stored(END)}) == fp().NEVER_PAID == "never_paid"


def test_the_plans_are_a_barns_and_a_trainers_as_the_paywall_gate_names_them():
    from core import paywall_gate
    assert fp().BARN_PLANS == paywall_gate.ROLE_PLANS["barn_owner"] == frozenset(BARN_PLANS)
    assert fp().TRAINER_PLANS == paywall_gate.ROLE_PLANS["trainer"] == frozenset(TRAINER_PLANS)
    assert fp().PLANS == fp().BARN_PLANS | fp().TRAINER_PLANS


@pytest.mark.parametrize("text,instant", [
    ("2027-03-01T17:00:00Z", END),
    ("2027-03-01T17:00:00+00:00", END),
    ("2027-03-01T12:00:00-05:00", END),
    ("2027-03-01T17:00:00.250000Z", END + timedelta(microseconds=250000)),
    ("2027-03-01T17:00:00z", END),
])
def test_an_end_is_a_utc_instant_with_a_time_and_a_zone(text, instant):
    assert fp().parse_end(text) == instant
    assert fp().stored(fp().parse_end(text)) == stored(instant)


@pytest.mark.parametrize("text", ["2027-03-01", "2027-03-01T17:00:00", "March 1st", "", "2027-02-30T00:00:00Z",
                                  "20270301T170000Z", "2027-W09-1T17:00Z", "2027-03-01T17+00:00", "2027-03-01T17Z"])
def test_a_date_or_an_instant_without_a_zone_is_not_an_end(text):
    """Only the extended form, with hours and minutes at least: Python reads the basic form, a week date and an hour
    alone as instants too, and an end is never written so."""
    assert fp().parse_end(text) is None


@pytest.mark.parametrize("now,latest", [
    (NOW, datetime(2029, 12, 14, 12, 0, tzinfo=timezone.utc)),
    (datetime(2028, 2, 29, 9, 30, tzinfo=timezone.utc), datetime(2031, 2, 28, 9, 30, tzinfo=timezone.utc)),
])
def test_the_latest_end_is_36_months_from_the_request(now, latest):
    assert fp().latest_end(now) == latest


# --- the switch -------------------------------------------------------------------------------------------------

def test_with_the_switch_off_no_free_period_route_exists(on_mongo, monkeypatch):
    async def scenario(db, api):
        monkeypatch.delenv("FINANCE_FEATURES", raising=False)
        answers = [await grant(api, plan_tier_code="starter_barn", barn_id="facility"),
                   await end_date(api, "comp_facility", END_TEXT), await end(api, "comp_facility"),
                   await api.get(f"{GRANT}/comp_facility"), await api.get(GRANT)]
        assert [r.status_code for r in answers] == [404] * 5, [r.text for r in answers]
        assert await db.subscriptions.count_documents({}) == 0 and await db.billing_actions.count_documents({}) == 0
        assert await db.audit_log.count_documents({"action": {"$regex": "free_period"}}) == 0
    on_mongo(scenario)


NO_BILLING_ROLE = {"id": "plain-1", "role": "trainer", "barn_id": "ws_plain-1"}


@pytest.mark.parametrize("caller", [NO_BILLING_ROLE, AUDITOR, STALE_STEP_UP],
                         ids=["no_billing_role", "an_auditor_while_the_role_matrix_is_off", "a_stale_step_up"])
def test_with_the_switch_off_every_caller_gets_the_same_404(on_mongo, monkeypatch, caller):
    """The lead, accepting #1981: the reads checked the billing-read role and the writes their authority and step-up
    before the switch, so while it was off a caller without them got 403 rather than 404. The switch comes first in
    all five, for one answer while it is off."""
    async def scenario(db, api):
        monkeypatch.delenv("FINANCE_FEATURES", raising=False)
        api.who["user"] = caller
        answers = [await grant(api, plan_tier_code="starter_barn", barn_id="facility"),
                   await end_date(api, "comp_facility", END_TEXT), await end(api, "comp_facility"),
                   await api.get(f"{GRANT}/comp_facility"), await api.get(GRANT)]
        assert [r.status_code for r in answers] == [404] * 5, [(r.status_code, r.text[:80]) for r in answers]
        assert await db.subscriptions.count_documents({}) == 0 and await db.billing_actions.count_documents({}) == 0
    on_mongo(scenario)


# --- the grant --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("tier", BARN_PLANS)
def test_a_barn_plan_is_given_to_a_facility_until_its_end(on_mongo, tier):
    async def scenario(db, api):
        r = await grant(api, plan_tier_code=tier, barn_id="facility")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["audit_outcome"] == "success" and body["audit_outcome_recorded"] is True
        row = await db.subscriptions.find_one({"id": "comp_facility"}, {"_id": 0})
        assert (row["status"], row["billing_provider"], row["amount_cents"], row["plan_tier_code"]) == (
            "active", "comped", 0, tier)
        assert row["free_period_ends_at"] == row["current_period_end"] == stored(END)
        assert row["stripe_subscription_id"] is None and row["comped_by"] == "sa-1" and row["comp_reason"] == WHY
        barn = await db.barns.find_one({"id": "facility"})
        assert (barn["subscription_id"], barn["subscription_tier_code"]) == ("comp_facility", tier)
        assert body["free_period"] == {
            "id": "comp_facility", "barn_id": "facility", "owner_user_id": "mgr-1", "plan_tier_code": tier,
            "status": "active", "ends_at": stored(END), "state": "in_force", "comped_by": "sa-1",
            "comped_at": row["comped_at"], "comp_reason": WHY, "canceled_at": None, "comp_ended_by": None,
            "comp_end_reason": None,
            # Slice 1b: a barn not made by sign-up is one the payment gate does not cover, and the admin is told.
            "payment_gate_covers": False,
            "payment_gate_note": "Not covered by the payment gate: nothing changes when this free period ends."}
        ledger = await db.billing_actions.find_one({"action": "free_period.grant"}, {"_id": 0})
        assert ledger == body["action"]
        assert (ledger["subscription_id"], ledger["barn_id"], ledger["plan_tier_code"], ledger["previous_ends_at"],
                ledger["ends_at"], ledger["reason"], ledger["performed_by"]) == (
            "comp_facility", "facility", tier, None, stored(END), WHY, "sa-1")
        intents = await db.audit_log.count_documents({"action": "admin.billing.free_period.grant.intent"})
        assert intents == 1
    on_mongo(scenario)


@pytest.mark.parametrize("tier", TRAINER_PLANS)
def test_a_trainer_plan_goes_on_the_trainers_own_workspace(on_mongo, tier):
    async def scenario(db, api):
        r = await grant(api, plan_tier_code=tier, user_id=TRAINER["id"])
        assert r.status_code == 200, r.text
        workspace = personal_workspace_id(TRAINER)
        row = await db.subscriptions.find_one({"id": f"comp_{workspace}"}, {"_id": 0})
        assert (row["barn_id"], row["owner_user_id"], row["plan_tier_code"]) == (workspace, TRAINER["id"], tier)
        assert row["free_period_ends_at"] == stored(END)
        assert (await db.barns.find_one({"id": workspace}))["subscription_id"] == row["id"]
    on_mongo(scenario)


@pytest.mark.parametrize("tier", BARN_PLANS)
def test_a_barn_plan_goes_to_a_barn_owner_with_no_barn_yet_where_checkout_would_bill_it(on_mongo, tier):
    """R5: a facility owner with no barn yet. core/barn_plan.py moves it to the barn they create."""
    async def scenario(db, api):
        r = await grant(api, plan_tier_code=tier, user_id=BARN_OWNER["id"])
        assert r.status_code == 200, r.text
        workspace = personal_workspace_id(BARN_OWNER)
        row = await db.subscriptions.find_one({"id": f"comp_{workspace}"}, {"_id": 0})
        assert (row["barn_id"], row["owner_user_id"], row["free_period_ends_at"]) == (
            workspace, BARN_OWNER["id"], stored(END))
        assert (await db.barns.find_one({"id": workspace}))["subscription_id"] == row["id"]
        assert (await db.barns.find_one({"id": "facility"})).get("subscription_id") is None
    on_mongo(scenario)


@pytest.mark.parametrize("who", [BARN_OWNER_IN_A_BARN, BARN_OWNER_IN_A_BARN_STILL_PRIVATE,
                                 BARN_OWNER_NOT_IN_THEIR_WORKSPACE, TRAINER, OWNER],
                         ids=["barn_owner_in_a_barn", "barn_owner_in_a_barn_still_private",
                              "barn_owner_not_in_their_workspace", "trainer", "horse_owner"])
def test_a_barn_plan_goes_to_a_person_only_while_they_are_a_barn_owner_with_no_barn(on_mongo, who):
    async def scenario(db, api):
        r = await grant(api, plan_tier_code="starter_barn", user_id=who["id"])
        assert r.status_code == 422 and code(r) == "free_period_target", r.text
        assert await db.subscriptions.count_documents({}) == 0
    on_mongo(scenario)


@pytest.mark.parametrize("row", [
    {"id": personal_workspace_id(BARN_OWNER), "owner_user_id": BARN_OWNER["id"]},
    {"id": personal_workspace_id(BARN_OWNER_IN_A_BARN), "owner_user_id": BARN_OWNER_IN_A_BARN["id"]},
    {"id": personal_workspace_id(TRAINER), "owner_user_id": TRAINER["id"]},
    {"id": "solo-1", "billing_scope": "standalone_individual_owner", "owner_user_id": OWNER["id"]},
    {"id": "solo-2", "account_type": "individual_owner", "owner_user_id": OWNER["id"]},
], ids=["a_barn_owner_with_no_barn_yet", "a_barn_owner_in_a_barn", "a_trainer", "by_its_billing_scope",
        "by_its_account_type"])
def test_a_barn_plan_by_barn_id_goes_only_to_a_barn_not_to_a_persons_own_account(on_mongo, row):
    """A person's own account (billing_workspace.is_personal_row) takes a barn plan only by user_id, under the rules
    above; named by barn_id it is refused, so those rules are not stepped around."""
    async def scenario(db, api):
        await db.barns.insert_one(dict(row))
        r = await grant(api, plan_tier_code="starter_barn", barn_id=row["id"])
        assert r.status_code == 422 and code(r) == "free_period_target", r.text
        assert "user_id" in r.json()["detail"]["message"]
        assert await db.subscriptions.count_documents({}) == 0 and await db.billing_actions.count_documents({}) == 0
    on_mongo(scenario)


@pytest.mark.parametrize("who,gated_roles", [
    (_person(id="owner-2", role="horse_owner", signup_source="marketplace", subscription_plan_code="individual_owner"),
     None),
    (_person(id="bo-5", role="barn_owner", signup_source="marketplace", subscription_plan_code="starter_barn"),
     "barn_owner"),
], ids=["a_horse_owner_the_gate_covers", "a_barn_owner_the_gate_covers"])
def test_a_trainer_plan_is_refused_where_the_accounts_own_checkout_would_refuse_it(
        on_mongo, monkeypatch, who, gated_roles):
    """An account the paywall gate covers is sold only its own family's plans (paywall_gate.checkout_refuses_tier):
    any paid plan in force counts as paid, so a trainer plan would open the product and barn creation to it."""
    async def scenario(db, api):
        if gated_roles:
            monkeypatch.setenv("PAYWALL_GATE_ROLES", gated_roles)
        await db.users.insert_one(dict(who))
        r = await grant(api, plan_tier_code="trainer_lesson_15", user_id=who["id"])
        assert r.status_code == 422 and code(r) == "free_period_target", r.text
        assert "trainer plan" in r.json()["detail"]["message"]
        assert await db.subscriptions.count_documents({}) == 0 and await db.billing_actions.count_documents({}) == 0
    on_mongo(scenario)


def test_a_trainer_plan_goes_to_a_trainer_the_gate_covers(on_mongo, monkeypatch):
    async def scenario(db, api):
        monkeypatch.setenv("PAYWALL_GATE_ROLES", "trainer")
        trainer = _person(id="trainer-2", role="trainer", signup_source="marketplace",
                          subscription_plan_code="trainer_no_lesson")
        await db.users.insert_one(dict(trainer))
        r = await grant(api, plan_tier_code="trainer_lesson_50", user_id=trainer["id"])
        assert r.status_code == 200, r.text
        assert r.json()["free_period"]["barn_id"] == personal_workspace_id(trainer)
    on_mongo(scenario)


@pytest.mark.parametrize("who", [OWNER, BARN_OWNER, _person(id="mgr-2", role="barn_manager"),
                                 _person(id="groom-2", role="groom")],
                         ids=["a_horse_owner_the_gate_does_not_cover", "a_barn_owner_with_no_barn_yet",
                              "a_barn_manager", "a_groom"])
def test_a_trainer_plan_goes_only_to_an_account_with_a_trainer_role(on_mongo, who):
    """The lead, accepting #1981 (7694507600): a free period is for a facility or a trainer of any type, so a trainer
    plan goes only to an account whose role is a trainer's, as well as one whose own Checkout would sell it that plan.
    Anything else is refused with a 422 that says why. An account the paywall gate does not cover was given one."""
    async def scenario(db, api):
        if not await db.users.find_one({"id": who["id"]}):
            await db.users.insert_one(dict(who))
        r = await grant(api, plan_tier_code="trainer_lesson_15", user_id=who["id"])
        assert r.status_code == 422 and code(r) == "free_period_target", r.text
        message = r.json()["detail"]["message"]
        assert "trainer plan" in message and who["role"] in message, message
        assert await db.subscriptions.count_documents({}) == 0 and await db.billing_actions.count_documents({}) == 0
    on_mongo(scenario)


@pytest.mark.parametrize("tier", ["individual_owner", "private_owner_plus", "service_provider_premium", "enterprise",
                                  "community_program", "free", "platinum"])
def test_any_other_plan_is_refused(on_mongo, tier):
    async def scenario(db, api):
        target = {"barn_id": "facility"} if tier in ("enterprise", "community_program") else {"user_id": TRAINER["id"]}
        r = await grant(api, plan_tier_code=tier, **target)
        assert r.status_code == 422 and code(r) == "free_period_plan", r.text
        assert "barn plan" in r.json()["detail"]["message"] and "trainer plan" in r.json()["detail"]["message"]
        assert await db.subscriptions.count_documents({}) == 0 and await db.billing_actions.count_documents({}) == 0
    on_mongo(scenario)


@pytest.mark.parametrize("ends_at", ["2027-03-01", "2027-03-01T17:00:00", "soon", "2027-13-01T00:00:00Z"])
def test_an_end_must_be_an_instant_with_a_zone(on_mongo, ends_at):
    async def scenario(db, api):
        r = await grant(api, plan_tier_code="starter_barn", barn_id="facility", ends_at=ends_at)
        assert r.status_code == 422 and code(r) == "free_period_ends_at", r.text
        assert await db.subscriptions.count_documents({}) == 0
    on_mongo(scenario)


@pytest.mark.parametrize("offset,answer", [(-SECOND, "free_period_end_not_future"),
                                           (timedelta(0), "free_period_end_not_future"),
                                           (SECOND, None)], ids=["a_second_ago", "now", "a_second_from_now"])
def test_an_end_must_be_after_now(on_mongo, offset, answer):
    async def scenario(db, api):
        r = await grant(api, plan_tier_code="starter_barn", barn_id="facility", ends_at=stored(NOW + offset))
        if answer:
            assert r.status_code == 422 and code(r) == answer, r.text
            assert await db.subscriptions.count_documents({}) == 0
        else:
            assert r.status_code == 200, r.text
    on_mongo(scenario)


@pytest.mark.parametrize("offset,ok", [(timedelta(0), True), (timedelta(microseconds=1), False), (SECOND, False)],
                         ids=["36_months", "a_microsecond_more", "a_second_more"])
def test_an_end_more_than_36_months_away_is_refused_as_a_mistyped_year(on_mongo, offset, ok):
    async def scenario(db, api):
        latest = datetime(2029, 12, 14, 12, 0, tzinfo=timezone.utc)
        r = await grant(api, plan_tier_code="starter_barn", barn_id="facility", ends_at=stored(latest + offset))
        if ok:
            assert r.status_code == 200, r.text
        else:
            assert r.status_code == 422 and code(r) == "free_period_end_too_far", r.text
            assert "2029-12-14" in r.json()["detail"]["message"]
    on_mongo(scenario)


def test_the_reason_is_required(on_mongo):
    async def scenario(db, api):
        r = await grant(api, plan_tier_code="starter_barn", barn_id="facility", reason="short")
        assert r.status_code == 422
        assert await db.subscriptions.count_documents({}) == 0
    on_mongo(scenario)


@pytest.mark.parametrize("body,status,answer", [
    ({"user_id": "nobody"}, 404, "comp_target_missing"),
    ({"user_id": MINOR_TRAINER["id"]}, 422, "comp_target_minor"),
    ({"barn_id": "facility"}, 422, "comp_target"),
])
def test_the_comp_grants_own_refusals_hold_for_a_trainer_plan(on_mongo, body, status, answer):
    async def scenario(db, api):
        r = await grant(api, plan_tier_code="trainer_no_lesson", **body)
        assert r.status_code == status and code(r) == answer, r.text
        assert await db.subscriptions.count_documents({}) == 0
    on_mongo(scenario)


@pytest.mark.parametrize("body,status,answer", [
    ({"barn_id": "no-such-barn"}, 404, "comp_target_missing"),
    ({"user_id": "nobody"}, 404, "comp_target_missing"),
    ({"user_id": BARN_OWNER["id"], "barn_id": "facility"}, 422, "comp_target"),
])
def test_the_comp_grants_own_refusals_hold_for_a_barn_plan(on_mongo, body, status, answer):
    async def scenario(db, api):
        r = await grant(api, plan_tier_code="starter_barn", **body)
        assert r.status_code == status and code(r) == answer, r.text
        assert await db.subscriptions.count_documents({}) == 0
    on_mongo(scenario)


def test_a_minor_barn_owner_is_refused(on_mongo):
    async def scenario(db, api):
        minor = _person(id="kid-2", role="barn_owner", minor_status="minor")
        await db.users.insert_one(dict(minor))
        r = await grant(api, plan_tier_code="starter_barn", user_id=minor["id"])
        assert r.status_code == 422 and code(r) == "comp_target_minor", r.text
    on_mongo(scenario)


def test_an_open_ended_comp_already_there_is_refused_and_named(on_mongo):
    async def scenario(db, api):
        comp = await give_comp(api)
        assert comp.status_code == 200, comp.text
        before = await db.subscriptions.find_one({"id": "comp_facility"}, {"_id": 0})
        r = await grant(api, plan_tier_code="starter_barn", barn_id="facility")
        assert r.status_code == 409 and code(r) == "free_period_would_replace_comp", r.text
        message = r.json()["detail"]["message"]
        assert "End the comp first" in message and "/api/admin/billing/comps/comp_facility/end" in message
        assert await db.subscriptions.find_one({"id": "comp_facility"}, {"_id": 0}) == before
        assert await db.billing_actions.count_documents({"action": {"$regex": "^free_period"}}) == 0
    on_mongo(scenario)


def test_a_paid_plan_is_never_replaced(on_mongo):
    async def scenario(db, api):
        await db.subscriptions.insert_one({"id": "sub_paid", "barn_id": "facility", "status": "active",
                                           "plan_tier_code": "starter_barn", "billing_provider": "stripe",
                                           "stripe_subscription_id": "sub_stripe_paid"})
        await db.barns.update_one({"id": "facility"}, {"$set": {"subscription_id": "sub_paid"}})
        r = await grant(api, plan_tier_code="elite_barn", barn_id="facility")
        assert r.status_code == 409 and code(r) == "comp_would_replace_paid_plan", r.text
        assert await db.subscriptions.count_documents({"id": "comp_facility"}) == 0
    on_mongo(scenario)


def test_a_second_free_period_on_the_same_workspace_is_refused(on_mongo):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        r = await grant(api, plan_tier_code="elite_barn", barn_id="facility", ends_at="2027-06-01T00:00:00Z")
        assert r.status_code == 409 and code(r) == "free_period_exists", r.text
        assert "/api/admin/billing/free-periods/comp_facility/end-date" in r.json()["detail"]["message"]
        row = await db.subscriptions.find_one({"id": "comp_facility"})
        assert (row["plan_tier_code"], row["free_period_ends_at"]) == ("starter_barn", stored(END))
        # Past its end and not ended, it is still the workspace's free period: moved, not given again.
        api.clock.at = END + SECOND
        again = await grant(api, plan_tier_code="elite_barn", barn_id="facility", ends_at="2027-06-01T00:00:00Z")
        assert again.status_code == 409 and code(again) == "free_period_exists", again.text
    on_mongo(scenario)


def test_a_new_free_period_may_follow_one_that_was_ended(on_mongo):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        assert (await end(api, "comp_facility")).status_code == 200
        r = await grant(api, plan_tier_code="elite_barn", barn_id="facility", ends_at="2027-06-01T00:00:00Z")
        assert r.status_code == 200, r.text
        row = await db.subscriptions.find_one({"id": "comp_facility"})
        assert (row["status"], row["plan_tier_code"], row["free_period_ends_at"]) == (
            "active", "elite_barn", stored(datetime(2027, 6, 1, tzinfo=timezone.utc)))
        assert "canceled_at" not in row and "comp_ended_by" not in row
        assert (await db.barns.find_one({"id": "facility"}))["subscription_id"] == "comp_facility"
    on_mongo(scenario)


@pytest.mark.parametrize("user,status", [(BILLING_ADMIN, 403), (AUDITOR, 403), (STALE_STEP_UP, 403)],
                         ids=["billing_admin", "auditor", "super_admin_without_a_fresh_step_up"])
def test_only_a_super_admin_with_a_fresh_step_up_writes(on_mongo, user, status):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        api.who["user"] = user
        answers = [await grant(api, plan_tier_code="starter_barn", barn_id="facility"),
                   await end_date(api, "comp_facility", "2027-04-01T00:00:00Z"), await end(api, "comp_facility")]
        assert [r.status_code for r in answers] == [status] * 3, [r.text for r in answers]
        row = await db.subscriptions.find_one({"id": "comp_facility"})
        assert (row["status"], row["free_period_ends_at"]) == ("active", stored(END))
        assert await db.billing_actions.count_documents({}) == 1
    on_mongo(scenario)


# --- the end date: extend, shorten, reopen ---------------------------------------------------------------------

@pytest.mark.parametrize("ends_at,change", [("2027-06-01T00:00:00Z", "extend"), ("2027-01-15T00:00:00Z", "shorten")])
def test_the_end_moves_while_the_free_period_is_in_force(on_mongo, ends_at, change):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        r = await end_date(api, "comp_facility", ends_at)
        assert r.status_code == 200, r.text
        new = stored(fp().parse_end(ends_at))
        assert r.json()["change"] == change and r.json()["free_period"]["ends_at"] == new
        row = await db.subscriptions.find_one({"id": "comp_facility"})
        assert row["free_period_ends_at"] == row["current_period_end"] == new and row["status"] == "active"
        account = await db.account_subscriptions.find_one({"account_id": "facility"}, {"_id": 0})
        assert account["current_period_end"] == new
        ledger = await db.billing_actions.find_one({"action": f"free_period.{change}"}, {"_id": 0})
        assert (ledger["previous_ends_at"], ledger["ends_at"], ledger["subscription_id"]) == (
            stored(END), new, "comp_facility")
        assert await db.audit_log.count_documents({"action": f"admin.billing.free_period.{change}.intent"}) == 1
    on_mongo(scenario)


@pytest.mark.parametrize("past", [timedelta(0), SECOND, timedelta(days=40)], ids=["at_the_end", "a_second_after",
                                                                                  "weeks_after"])
def test_an_end_that_has_passed_may_be_moved_again_and_is_recorded_as_a_reopen(on_mongo, past):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        api.clock.at = END + past
        r = await end_date(api, "comp_facility", "2027-09-01T00:00:00Z")
        assert r.status_code == 200 and r.json()["change"] == "reopen", r.text
        assert r.json()["free_period"]["state"] == "in_force"
        assert await db.billing_actions.count_documents({"action": "free_period.reopen"}) == 1
        assert await db.billing_actions.count_documents({"action": "free_period.extend"}) == 0
    on_mongo(scenario)


def test_an_extension_may_again_reach_36_months_from_the_day_it_is_made(on_mongo):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        api.clock.at = datetime(2027, 2, 1, 8, 0, tzinfo=timezone.utc)
        latest = datetime(2030, 2, 1, 8, 0, tzinfo=timezone.utc)
        refused = await end_date(api, "comp_facility", stored(latest + SECOND))
        assert refused.status_code == 422 and code(refused) == "free_period_end_too_far", refused.text
        assert (await end_date(api, "comp_facility", stored(latest))).status_code == 200
    on_mongo(scenario)


@pytest.mark.parametrize("ends_at,answer", [(stored(NOW), "free_period_end_not_future"),
                                            (stored(NOW - SECOND), "free_period_end_not_future"),
                                            ("2027-04-01", "free_period_ends_at")])
def test_a_new_end_must_be_a_future_instant(on_mongo, ends_at, answer):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        r = await end_date(api, "comp_facility", ends_at)
        assert r.status_code == 422 and code(r) == answer, r.text
        assert (await db.subscriptions.find_one({"id": "comp_facility"}))["free_period_ends_at"] == stored(END)
    on_mongo(scenario)


def test_the_same_end_changes_nothing(on_mongo):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        r = await end_date(api, "comp_facility", "2027-03-01T12:00:00-05:00")
        assert r.status_code == 200 and r.json()["noop"] is True, r.text
        assert await db.billing_actions.count_documents({}) == 1
    on_mongo(scenario)


def test_a_free_period_ended_with_end_is_not_reopened(on_mongo):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        assert (await end(api, "comp_facility")).status_code == 200
        r = await end_date(api, "comp_facility", "2027-06-01T00:00:00Z")
        assert r.status_code == 409 and code(r) == "free_period_ended", r.text
        assert "Give a new one" in r.json()["detail"]["message"]
        assert (await db.subscriptions.find_one({"id": "comp_facility"}))["status"] == "canceled"
    on_mongo(scenario)


@pytest.mark.parametrize("change", ["extend", "reopen"])
def test_a_paid_plan_that_arrived_in_between_is_never_replaced(on_mongo, change):
    """Paying during a free period is allowed: the paid plan takes the pointer, as over a comp. The free period is not
    extended or reopened over it."""
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        await db.subscriptions.insert_one({"id": "sub_paid", "barn_id": "facility", "status": "active",
                                           "plan_tier_code": "advanced_barn", "billing_provider": "stripe",
                                           "stripe_subscription_id": "sub_stripe_paid"})
        await db.barns.update_one({"id": "facility"}, {"$set": {"subscription_id": "sub_paid"}})
        if change == "reopen":
            api.clock.at = END + SECOND
        r = await end_date(api, "comp_facility", "2027-09-01T00:00:00Z")
        assert r.status_code == 409 and code(r) == "comp_would_replace_paid_plan", r.text
        assert (await db.subscriptions.find_one({"id": "comp_facility"}))["free_period_ends_at"] == stored(END)
    on_mongo(scenario)


@pytest.mark.parametrize("change,ends_at,refused", [("extend", "2027-06-01T00:00:00Z", True),
                                                    ("reopen", "2027-09-01T00:00:00Z", True),
                                                    ("shorten", "2027-01-15T00:00:00Z", False)])
def test_an_end_moves_later_only_while_the_free_period_is_the_workspaces_plan(on_mongo, change, ends_at, refused):
    """The workspace's plan moved off it (a paid plan since lapsed, say): its end is not moved later or reopened, which
    would date a plan the workspace no longer has. Shortening still is."""
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        await db.subscriptions.insert_one({"id": "sub_lapsed", "barn_id": "facility", "status": "canceled",
                                           "plan_tier_code": "advanced_barn", "billing_provider": "stripe",
                                           "stripe_subscription_id": "sub_stripe_lapsed"})
        await db.barns.update_one({"id": "facility"}, {"$set": {"subscription_id": "sub_lapsed"}})
        if change == "reopen":
            api.clock.at = END + SECOND
        r = await end_date(api, "comp_facility", ends_at)
        row = await db.subscriptions.find_one({"id": "comp_facility"})
        if refused:
            assert r.status_code == 409 and code(r) == "free_period_not_the_workspaces_plan", r.text
            assert "/api/admin/billing/free-periods/comp_facility/end" in r.json()["detail"]["message"]
            assert row["free_period_ends_at"] == stored(END)
            assert await db.billing_actions.count_documents({}) == 1
        else:
            assert r.status_code == 200 and r.json()["change"] == "shorten", r.text
            assert row["free_period_ends_at"] == stored(fp().parse_end(ends_at))
    on_mongo(scenario)


@pytest.mark.parametrize("meanwhile", ["moved", "ended", "replaced_by_a_free_period_with_the_same_end"])
def test_an_end_moved_or_ended_meanwhile_is_never_written_over(on_mongo, monkeypatch, meanwhile):
    """The move writes only over the free period and the end it read, on a row still active: a move, an end, or an end
    followed by another free period on the same record with the same end, landing between its read and its write,
    keeps its own write, and this one is refused (409 free_period_changed) and recorded refused."""
    async def scenario(db, api):
        from core import comped_plans
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        racing = stored(datetime(2027, 5, 1, tzinfo=timezone.utc))
        real = comped_plans.current_paid_source
        change = {"moved": {"free_period_ends_at": racing}, "ended": {"status": "canceled"},
                  "replaced_by_a_free_period_with_the_same_end": {"plan_tier_code": "elite_barn",
                                                                  "comped_at": LATER_GRANT}}[meanwhile]

        async def a_write_lands_meanwhile(*args, **kwargs):
            await db.subscriptions.update_one({"id": "comp_facility"}, {"$set": change})
            return await real(*args, **kwargs)
        monkeypatch.setattr(comped_plans, "current_paid_source", a_write_lands_meanwhile)
        r = await end_date(api, "comp_facility", "2027-06-01T00:00:00Z")
        assert r.status_code == 409 and code(r) == "free_period_changed", r.text
        row = await db.subscriptions.find_one({"id": "comp_facility"})
        if meanwhile == "moved":
            assert (row["status"], row["free_period_ends_at"]) == ("active", racing)
        elif meanwhile == "ended":
            assert (row["status"], row["free_period_ends_at"]) == ("canceled", stored(END))
        else:
            assert (row["status"], row["free_period_ends_at"], row["plan_tier_code"]) == (
                "active", stored(END), "elite_barn")
        assert await db.billing_actions.count_documents({"action": "free_period.extend"}) == 0
        outcome = await db.audit_log.find_one({"action": "admin.billing.free_period.extend",
                                               "metadata.phase": "outcome"})
        assert outcome["outcome"] == "refused" and outcome["metadata"]["reason_code"] == "free_period_changed"
    on_mongo(scenario)


def test_only_a_free_period_has_an_end_date_to_move(on_mongo):
    async def scenario(db, api):
        comp = await give_comp(api)
        assert comp.status_code == 200, comp.text
        for r in (await end_date(api, "comp_facility", "2027-06-01T00:00:00Z"), await end(api, "comp_facility"),
                  await api.get(f"{GRANT}/comp_facility"), await end_date(api, "nothing", END_TEXT)):
            assert r.status_code == 404 and code(r) == "free_period_not_found", r.text
        row = await db.subscriptions.find_one({"id": "comp_facility"})
        assert row["status"] == "active" and "free_period_ends_at" not in row
    on_mongo(scenario)


# --- the end ----------------------------------------------------------------------------------------------------

def test_ending_a_free_period_cancels_it_and_releases_the_barn(on_mongo):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        r = await end(api, "comp_facility")
        assert r.status_code == 200, r.text
        assert r.json()["free_period"]["state"] == "ended" and r.json()["free_period"]["status"] == "canceled"
        row = await db.subscriptions.find_one({"id": "comp_facility"})
        assert (row["status"], row["comp_ended_by"], row["free_period_ends_at"]) == ("canceled", "sa-1", stored(END))
        barn = await db.barns.find_one({"id": "facility"})
        assert barn.get("subscription_id") is None and barn["subscription_tier_code"] == "free"
        ledger = await db.billing_actions.find_one({"action": "free_period.end"}, {"_id": 0})
        assert (ledger["previous_ends_at"], ledger["subscription_id"]) == (stored(END), "comp_facility")
        assert await db.audit_log.count_documents({"action": "admin.billing.free_period.end.intent"}) == 1
        again = await end(api, "comp_facility")
        assert again.status_code == 200 and again.json()["noop"] is True
        assert await db.billing_actions.count_documents({"action": "free_period.end"}) == 1
    on_mongo(scenario)


@pytest.mark.parametrize("meanwhile", ["moved", "ended", "its_end_moved", "replaced_by_a_free_period_with_the_same_end",
                                       "replaced_by_an_open_ended_comp"])
def test_an_end_that_finds_its_free_period_moved_or_ended_meanwhile_is_refused(on_mongo, monkeypatch, meanwhile):
    """The end writes only over the free period it read, still active under its id with the end it read: one that
    moved to its holder's new barn (core/barn_plan.py: a new id), was ended, had its end moved, or was ended and
    followed by another plan on the same record (the record's id is the workspace's), between the read and the write
    is not ended here. 409 free_period_changed, recorded refused, and no end in its history."""
    async def scenario(db, api):
        from core import comped_plans
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        real = comped_plans.apply_end
        change = {
            "moved": {"$set": {"id": "comp_new-barn", "barn_id": "new-barn", "moved_from_row_id": "comp_facility"}},
            "ended": {"$set": {"status": "canceled"}},
            "its_end_moved": {"$set": {"free_period_ends_at": stored(datetime(2027, 5, 1, tzinfo=timezone.utc))}},
            "replaced_by_a_free_period_with_the_same_end": {
                "$set": {"plan_tier_code": "elite_barn", "comped_at": LATER_GRANT}},
            "replaced_by_an_open_ended_comp": {"$set": {"plan_tier_code": "elite_barn", "comped_at": LATER_GRANT,
                                                        "current_period_end": None},
                                               "$unset": {"free_period_ends_at": ""}},
        }[meanwhile]

        async def a_write_lands_meanwhile(db_, **kwargs):
            await db.subscriptions.update_one({"id": "comp_facility"}, change)
            return await real(db_, **kwargs)
        monkeypatch.setattr(comped_plans, "apply_end", a_write_lands_meanwhile)
        r = await end(api, "comp_facility")
        assert r.status_code == 409 and code(r) == "free_period_changed", r.text
        if meanwhile == "moved":
            moved = await db.subscriptions.find_one({"id": "comp_new-barn"})
            assert (moved["status"], moved.get("canceled_at")) == ("active", None)
        elif meanwhile.startswith("replaced"):
            later = await db.subscriptions.find_one({"id": "comp_facility"})
            assert (later["status"], later.get("canceled_at"), later["plan_tier_code"]) == (
                "active", None, "elite_barn")
            assert (await db.barns.find_one({"id": "facility"}))["subscription_id"] == "comp_facility"
        assert await db.billing_actions.count_documents({"action": "free_period.end"}) == 0
        outcome = await db.audit_log.find_one({"action": "admin.billing.free_period.end", "metadata.phase": "outcome"})
        assert outcome["outcome"] == "refused" and outcome["metadata"]["reason_code"] == "free_period_changed"
    on_mongo(scenario)


# --- reads: one free period and its history, and the list --------------------------------------------------------

def test_a_free_period_is_read_with_its_history_oldest_first(on_mongo):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        assert (await end_date(api, "comp_facility", "2027-06-01T00:00:00Z")).status_code == 200
        api.clock.at = datetime(2027, 6, 2, tzinfo=timezone.utc)
        assert (await end_date(api, "comp_facility", "2027-07-01T00:00:00Z")).status_code == 200
        assert (await end(api, "comp_facility")).status_code == 200
        api.who["user"] = BILLING_ADMIN          # a read, as the reads beside it
        r = await api.get(f"{GRANT}/comp_facility")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["free_period"]["id"] == "comp_facility" and body["free_period"]["state"] == "ended"
        assert [h["action"] for h in body["history"]] == [
            "free_period.grant", "free_period.extend", "free_period.reopen", "free_period.end"]
        assert [h["ends_at"] for h in body["history"][:3]] == [
            stored(END), stored(datetime(2027, 6, 1, tzinfo=timezone.utc)),
            stored(datetime(2027, 7, 1, tzinfo=timezone.utc))]
        assert all("_id" not in h for h in body["history"])
    on_mongo(scenario)


def test_a_free_periods_history_starts_at_its_own_grant_and_shows_its_end_by_either_route(on_mongo):
    """A second free period on the same record has its own history: not the first's, given and ended before it. Ended
    through the comp route (which ends any comp row, a free period's included), that end is in it too."""
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        assert (await end(api, "comp_facility")).status_code == 200
        second = datetime(2027, 6, 1, tzinfo=timezone.utc)
        again = await grant(api, plan_tier_code="elite_barn", barn_id="facility", ends_at=stored(second))
        assert again.status_code == 200, again.text
        history = (await api.get(f"{GRANT}/comp_facility")).json()["history"]
        assert [(h["action"], h["ends_at"]) for h in history] == [("free_period.grant", stored(second))]
        assert (await api.post("/api/admin/billing/comps/comp_facility/end",
                               json={"reason": "Ended through the comp route"})).status_code == 200
        history = (await api.get(f"{GRANT}/comp_facility")).json()["history"]
        assert [h["action"] for h in history] == ["free_period.grant", "comp.end"]
    on_mongo(scenario)


def test_a_free_periods_history_is_its_own_not_an_earlier_comps_on_the_same_record(on_mongo):
    async def scenario(db, api):
        assert (await give_comp(api)).status_code == 200
        assert (await api.post("/api/admin/billing/comps/comp_facility/end",
                               json={"reason": "Pilot finished, back to free"})).status_code == 200
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        assert await db.billing_actions.count_documents({"subscription_id": "comp_facility",
                                                         "action": {"$regex": "^comp\\."}}) == 2
        # Another billing action on the same record after the grant (a resync) is not the free period's either.
        await db.billing_actions.insert_one({"id": "billing_action_resync", "action": "resync", "tier": "platform",
                                             "subscription_id": "comp_facility",
                                             "created_at": datetime.now(timezone.utc).isoformat()})
        history = (await api.get(f"{GRANT}/comp_facility")).json()["history"]
        assert [h["action"] for h in history] == ["free_period.grant"]
    on_mongo(scenario)


def test_a_free_periods_history_says_whether_it_is_complete(on_mongo):
    """CodeRabbit on #1981: the read shows the first 500 of a free period's actions, and said nothing when there were
    more; its end, the last of them, could be the one left out. It now says whether the history is all there."""
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        comped_at = (await db.subscriptions.find_one({"id": "comp_facility"}))["comped_at"]

        async def moves(count, first=0):
            await db.billing_actions.insert_many([
                {"id": f"billing_action_move_{n}", "action": "free_period.extend", "subscription_id": "comp_facility",
                 "created_at": comped_at} for n in range(first, first + count)])

        await moves(499)                                       # with the grant's own: 500
        read = (await api.get(f"{GRANT}/comp_facility")).json()
        assert (len(read["history"]), read["history_complete"]) == (500, True)
        await moves(1, first=499)                              # 501
        read = (await api.get(f"{GRANT}/comp_facility")).json()
        assert (len(read["history"]), read["history_complete"]) == (500, False)
    on_mongo(scenario)


@pytest.mark.parametrize("offset,state", [(-SECOND, "in_force"), (timedelta(0), "ended"), (SECOND, "ended")],
                         ids=["a_second_before", "at_the_end", "a_second_after"])
def test_the_state_read_is_the_requests_own_clock(on_mongo, offset, state):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        api.clock.at = END + offset
        assert (await api.get(f"{GRANT}/comp_facility")).json()["free_period"]["state"] == state
        listed = (await api.get(GRANT, params={"state": state})).json()["items"]
        assert [item["id"] for item in listed] == ["comp_facility"]
        other = "ended" if state == "in_force" else "in_force"
        assert (await api.get(GRANT, params={"state": other})).json()["items"] == []
    on_mongo(scenario)


def test_an_auditor_is_refused_the_reads_while_the_role_matrix_is_off(on_mongo):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        api.who["user"] = AUDITOR
        assert (await api.get(f"{GRANT}/comp_facility")).status_code == 403
        assert (await api.get(GRANT)).status_code == 403
    on_mongo(scenario)


async def _free_periods(db, ends):
    """Free period rows as the grant writes them, one per workspace, ending at ``ends`` (barn id -> end); the
    first is ended with /end's fields, so the state filter has both kinds."""
    for n, (barn_id, ends_at) in enumerate(ends.items()):
        await db.subscriptions.insert_one({
            "id": f"comp_{barn_id}", "barn_id": barn_id, "owner_user_id": f"owner-{barn_id}",
            "plan_tier_code": "starter_barn", "status": "canceled" if n == 0 else "active",
            "billing_provider": "comped", "amount_cents": 0, "comped_by": "sa-1", "comped_at": stored(NOW),
            "comp_reason": WHY, "free_period_ends_at": stored(ends_at), "current_period_end": stored(ends_at)})
    # An open-ended comp is not a free period, and is never listed.
    await db.subscriptions.insert_one({"id": "comp_open", "barn_id": "open", "plan_tier_code": "elite_barn",
                                       "status": "active", "billing_provider": "comped"})


def test_the_list_is_newest_end_first_and_pages_by_end_and_id(on_mongo):
    async def scenario(db, api):
        ends = {"b-cancelled": END + timedelta(days=30), "b-a": END, "b-b": END, "b-c": END - timedelta(days=60),
                "b-d": END + timedelta(days=90), "b-past": NOW - timedelta(days=1)}
        await _free_periods(db, ends)
        everything = (await api.get(GRANT)).json()
        order = ["comp_b-d", "comp_b-cancelled", "comp_b-b", "comp_b-a", "comp_b-c", "comp_b-past"]
        assert [item["id"] for item in everything["items"]] == order and everything["next_cursor"] is None
        pages, cursor = [], None
        for _ in range(len(order)):   # at most a page per item: a cursor that repeats a page fails here, never hangs
            params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
            page = (await api.get(GRANT, params=params)).json()
            pages.append([item["id"] for item in page["items"]])
            cursor = page["next_cursor"]
            if cursor is None:
                break
            assert "+" not in cursor and cursor.split("|")[0].endswith("Z"), cursor
        assert pages == [order[0:2], order[2:4], order[4:6]], pages
        in_force = (await api.get(GRANT, params={"state": "in_force"})).json()["items"]
        assert [item["id"] for item in in_force] == ["comp_b-d", "comp_b-b", "comp_b-a", "comp_b-c"]
        ended = (await api.get(GRANT, params={"state": "ended"})).json()["items"]
        assert [item["id"] for item in ended] == ["comp_b-cancelled", "comp_b-past"]
        # The same pages with a filter: the cursor carries on in the filtered order.
        first = (await api.get(GRANT, params={"state": "in_force", "limit": 3})).json()
        rest = (await api.get(GRANT, params={"state": "in_force", "limit": 3, "cursor": first["next_cursor"]})).json()
        assert [i["id"] for i in first["items"] + rest["items"]] == ["comp_b-d", "comp_b-b", "comp_b-a", "comp_b-c"]
        assert rest["next_cursor"] is None
    on_mongo(scenario)


@pytest.mark.parametrize("written", [END_TEXT, "2027-03-01T12:00:00-05:00", "2027-03-01T17:00:00+00:00"])
def test_a_cursor_names_its_end_as_an_instant_however_it_is_written(on_mongo, written):
    """The end in a cursor is read as the instant it names, not as text: written any way the routes accept, it
    starts the page at the same place as the next_cursor itself."""
    async def scenario(db, api):
        await _free_periods(db, {"b-x": END + timedelta(days=1), "b-a": END, "b-b": END,
                                 "b-c": END - timedelta(days=60)})
        page = (await api.get(GRANT, params={"cursor": f"{written}|comp_b-b"})).json()
        assert [item["id"] for item in page["items"]] == ["comp_b-a", "comp_b-c"]
    on_mongo(scenario)


@pytest.mark.parametrize("params", [{"state": "active"}, {"cursor": "nonsense"}, {"cursor": "2027-03-01|"},
                                    {"cursor": "nonsense|comp_b-a"}, {"cursor": "2027-03-01|comp_b-a"},
                                    {"cursor": END_TEXT}, {"cursor": END_TEXT + "|"}, {"limit": 0}, {"limit": 201}],
                         ids=["state", "cursor_nonsense", "cursor_with_a_date", "cursor_nonsense_with_an_id",
                              "cursor_with_a_date_and_an_id", "cursor_without_an_id", "cursor_with_an_empty_id",
                              "limit_0", "limit_201"])
def test_a_list_asked_for_what_it_does_not_have_is_refused(on_mongo, params):
    async def scenario(db, api):
        r = await api.get(GRANT, params=params)
        assert r.status_code == 422, r.text
    on_mongo(scenario)


def test_an_end_the_routes_did_not_write_is_left_out_of_the_list_and_read_by_its_id(on_mongo):
    """CodeRabbit on #1981: only the routes write an end, as stored() writes it, so one of another shape is damage.
    Compared as text, "next spring" sorted above every stored end: the in-force filter took it though it reads as
    ended, and as the last of a page its cursor was refused. The list's filters and cursor now take only ends of the
    stored shape; the damaged row is still read by its id, as ended."""
    async def scenario(db, api):
        await _free_periods(db, {"b-a": END, "b-b": END - timedelta(days=60)})
        await db.subscriptions.insert_one({
            "id": "comp_b-damaged", "barn_id": "b-damaged", "owner_user_id": "owner-b-damaged",
            "plan_tier_code": "starter_barn", "status": "active", "billing_provider": "comped",
            "comped_at": stored(NOW), "free_period_ends_at": "next spring"})
        for params in ({}, {"state": "in_force"}, {"state": "ended"}):
            listed = (await api.get(GRANT, params=params)).json()["items"]
            assert "comp_b-damaged" not in [item["id"] for item in listed], (params, listed)
        seen, cursor = [], None
        for _ in range(3):      # a page each, and one more: a cursor refused or repeated fails here
            page = await api.get(GRANT, params={"limit": 1, **({"cursor": cursor} if cursor else {})})
            assert page.status_code == 200, page.text
            seen += [item["id"] for item in page.json()["items"]]
            cursor = page.json()["next_cursor"]
            if cursor is None:
                break
        assert seen == ["comp_b-a", "comp_b-b"], seen
        one = await api.get(f"{GRANT}/comp_b-damaged")
        assert one.status_code == 200 and one.json()["free_period"]["state"] == "ended", one.text
    on_mongo(scenario)


# --- the gate: core/paywall_gate.py's three reads ----------------------------------------------------------------

@pytest.mark.parametrize("offset,paid", [(-SECOND, True), (timedelta(0), False), (SECOND, False)],
                         ids=["a_second_before", "at_the_end", "a_second_after"])
def test_a_workspace_with_a_free_period_has_paid_until_its_end(on_mongo, offset, paid):
    async def scenario(db, api):
        from core import paywall_gate
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        api.clock.at = END + offset
        assert await paywall_gate.workspace_has_paid(db, "facility") is paid
    on_mongo(scenario)


@pytest.mark.parametrize("offset,in_force", [(-SECOND, True), (timedelta(0), False), (SECOND, False)],
                         ids=["a_second_before", "at_the_end", "a_second_after"])
def test_a_barn_plan_free_period_on_its_holders_own_account_counts_until_its_end(on_mongo, offset, in_force):
    """The barn rule's read of the creator's own account (``_barn_plan_in_force_on``)."""
    async def scenario(db, api):
        from core import paywall_gate
        assert (await grant(api, plan_tier_code="advanced_barn", user_id=BARN_OWNER["id"])).status_code == 200
        api.clock.at = END + offset
        assert await paywall_gate._barn_plan_in_force_on(db, personal_workspace_id(BARN_OWNER)) is in_force
    on_mongo(scenario)


def test_an_end_that_cannot_be_read_is_logged_with_its_row_by_the_gate(on_mongo, caplog):
    async def scenario(db, api):
        from core import paywall_gate
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        await db.subscriptions.update_one({"id": "comp_facility"}, {"$set": {"free_period_ends_at": "next spring"}})
        with caplog.at_level(logging.ERROR, logger="core.free_periods"):
            assert await paywall_gate.workspace_has_paid(db, "facility") is False
            assert await paywall_gate._barn_plan_in_force_on(db, "facility") is False
        logged = [r.getMessage() for r in caplog.records if r.name == "core.free_periods"]
        assert len(logged) >= 2 and all("comp_facility" in m for m in logged), logged
    on_mongo(scenario)


def test_an_ended_free_period_is_never_money_once_collected(on_mongo):
    async def scenario(db, api):
        from core import paywall_gate
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        assert (await end(api, "comp_facility")).status_code == 200
        assert await paywall_gate._ever_paid(db, "facility") is False
        assert await paywall_gate.workspace_has_paid(db, "facility") is False     # before its end, too
    on_mongo(scenario)


def test_what_an_ended_free_period_is_is_answered_by_after_end(on_mongo, monkeypatch):
    """One function decides (``free_periods.after_end``); the gate asks it, so a later answer changes the gate alone."""
    async def scenario(db, api):
        from core import paywall_gate
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        api.clock.at = END + SECOND
        assert await paywall_gate.workspace_has_paid(db, "facility") is False
        monkeypatch.setattr(fp(), "after_end", lambda row: "some later answer")
        assert await paywall_gate._ever_paid(db, "facility") is True
    on_mongo(scenario)


@pytest.mark.parametrize("ended", [False, True], ids=["in_force", "ended"])
def test_an_open_ended_comp_reads_exactly_as_now(on_mongo, ended):
    """R6, and dormant: a row without an end counts at any instant, in force or ended, as today."""
    async def scenario(db, api):
        from core import paywall_gate
        comp = await give_comp(api)
        assert comp.status_code == 200, comp.text
        if ended:
            assert (await api.post("/api/admin/billing/comps/comp_facility/end",
                                   json={"reason": "Pilot finished, back to free"})).status_code == 200
        api.clock.at = datetime(2099, 1, 1, tzinfo=timezone.utc)
        assert await paywall_gate.workspace_has_paid(db, "facility") is True
        assert await paywall_gate._ever_paid(db, "facility") is True
    on_mongo(scenario)


def test_a_free_period_keeps_what_an_earlier_open_ended_comp_counted_for(on_mongo):
    """An open-ended comp, ended, counts as money once collected (R6). A free period given on its record afterwards
    must not take that away: the record keeps when an open-ended comp was first given on it, through every later move
    of the end, its end, and a free period after it."""
    async def scenario(db, api):
        from core import paywall_gate
        assert (await give_comp(api)).status_code == 200
        comped_at = (await db.subscriptions.find_one({"id": "comp_facility"}))["comped_at"]
        assert (await api.post("/api/admin/billing/comps/comp_facility/end",
                               json={"reason": "Pilot finished, back to free"})).status_code == 200
        assert await paywall_gate._ever_paid(db, "facility") is True
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        assert (await end_date(api, "comp_facility", "2027-06-01T00:00:00Z")).status_code == 200
        api.clock.at = datetime(2027, 6, 1, tzinfo=timezone.utc) + SECOND
        assert await paywall_gate._ever_paid(db, "facility") is True
        assert await paywall_gate.workspace_has_paid(db, "facility") is True
        assert (await end(api, "comp_facility")).status_code == 200
        r = await grant(api, plan_tier_code="elite_barn", barn_id="facility", ends_at="2027-09-01T00:00:00Z")
        assert r.status_code == 200, r.text
        assert (await db.subscriptions.find_one({"id": "comp_facility"}))[fp().OPEN_ENDED_COMP] == {
            "account_id": "facility", "comped_at": comped_at}
        api.clock.at = datetime(2027, 9, 1, tzinfo=timezone.utc)
        assert await paywall_gate._ever_paid(db, "facility") is True
    on_mongo(scenario)


def test_what_an_earlier_open_ended_comp_counted_for_stays_with_the_account_it_was_given_on(on_mongo):
    """The record names the account the open-ended comp was given on. A free period on that record that moves to
    another account (core/barn_plan.py's move: a new id and barn_id, every other field kept) does not take it along:
    the account it moves to has never paid, once the free period's end has passed."""
    async def scenario(db, api):
        from core import paywall_gate
        assert (await give_comp(api)).status_code == 200
        assert (await api.post("/api/admin/billing/comps/comp_facility/end",
                               json={"reason": "Pilot finished, back to free"})).status_code == 200
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        await db.subscriptions.update_one({"id": "comp_facility"}, {"$set": {
            "barn_id": "elsewhere", "id": "comp_elsewhere", "moved_from_row_id": "comp_facility"}})
        await db.barns.insert_one({"id": "elsewhere", "name": "Elsewhere", "subscription_id": "comp_elsewhere"})
        api.clock.at = END - SECOND
        assert await paywall_gate.workspace_has_paid(db, "elsewhere") is True
        api.clock.at = END + SECOND
        assert await paywall_gate._ever_paid(db, "elsewhere") is False
        assert await paywall_gate.workspace_has_paid(db, "elsewhere") is False
    on_mongo(scenario)


@pytest.mark.parametrize("evidence", [
    "2026-11-01T00:00:00+00:00", {"comped_at": "2026-11-01T00:00:00+00:00"},
    {"account_id": "", "comped_at": "2026-11-01T00:00:00+00:00"}, {"account_id": "elsewhere"}],
    ids=["a_bare_date", "no_account", "an_empty_account", "another_account"])
def test_an_open_ended_comps_count_is_kept_only_where_it_names_the_rows_own_account(on_mongo, evidence):
    async def scenario(db, api):
        from core import paywall_gate
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        await db.subscriptions.update_one({"id": "comp_facility"}, {"$set": {fp().OPEN_ENDED_COMP: evidence}})
        api.clock.at = END + SECOND
        assert await paywall_gate._ever_paid(db, "facility") is False
        await db.subscriptions.update_one({"id": "comp_facility"}, {"$set": {
            fp().OPEN_ENDED_COMP: {"account_id": "facility", "comped_at": "2026-11-01T00:00:00+00:00"}}})
        assert await paywall_gate._ever_paid(db, "facility") is True
    on_mongo(scenario)


def test_the_end_holds_with_the_switch_off(on_mongo, monkeypatch):
    """The lead's change 1: switched off, the routes go, and a dated free period stays dated."""
    async def scenario(db, api):
        from core import paywall_gate
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        monkeypatch.delenv("FINANCE_FEATURES", raising=False)
        assert (await api.get(f"{GRANT}/comp_facility")).status_code == 404
        api.clock.at = END - SECOND
        assert await paywall_gate.workspace_has_paid(db, "facility") is True
        api.clock.at = END + SECOND
        assert await paywall_gate.workspace_has_paid(db, "facility") is False
    on_mongo(scenario)


# --- the comp grant beside a free period -------------------------------------------------------------------------

def test_a_comp_is_refused_over_a_free_period_that_has_not_been_ended(on_mongo):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        before = await db.subscriptions.find_one({"id": "comp_facility"}, {"_id": 0})
        for at in (NOW, END + SECOND):
            api.clock.at = at
            r = await give_comp(api, "starter_barn")
            assert r.status_code == 409 and code(r) == "comp_would_replace_free_period", r.text
            assert "/api/admin/billing/free-periods/comp_facility/end" in r.json()["detail"]["message"]
        assert await db.subscriptions.find_one({"id": "comp_facility"}, {"_id": 0}) == before
    on_mongo(scenario)


def test_with_the_switch_off_a_comp_refused_over_a_free_period_names_the_route_that_still_ends_it(
        on_mongo, monkeypatch):
    """Switched off, the free-period routes answer 404, so the refusal names the comp route, which ends any comp row."""
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        monkeypatch.delenv("FINANCE_FEATURES", raising=False)
        r = await give_comp(api, "starter_barn")
        assert r.status_code == 409 and code(r) == "comp_would_replace_free_period", r.text
        message = r.json()["detail"]["message"]
        assert "POST /api/admin/billing/comps/comp_facility/end" in message and "free-periods" not in message
        assert (await api.post("/api/admin/billing/comps/comp_facility/end",
                               json={"reason": "Ended through the comp route"})).status_code == 200
        assert (await give_comp(api, "starter_barn")).status_code == 200
    on_mongo(scenario)


def test_a_comp_after_an_ended_free_period_is_open_ended(on_mongo):
    async def scenario(db, api):
        from core import paywall_gate
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        assert (await end(api, "comp_facility")).status_code == 200
        r = await give_comp(api)
        assert r.status_code == 200, r.text
        row = await db.subscriptions.find_one({"id": "comp_facility"})
        assert row["status"] == "active" and "free_period_ends_at" not in row and row["current_period_end"] is None
        api.clock.at = datetime(2099, 1, 1, tzinfo=timezone.utc)
        assert await paywall_gate.workspace_has_paid(db, "facility") is True
        assert (await api.get(f"{GRANT}/comp_facility")).status_code == 404
    on_mongo(scenario)
