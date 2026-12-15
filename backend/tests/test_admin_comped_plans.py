"""Comped plans (core/comped_plans.py, POST /api/admin/billing/comps and .../end).

Real Mongo; the routes, the workspace rule, the readers that must honour a comp,
and the refusals.
"""
import asyncio
from copy import deepcopy
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core import audit
from core import comped_plans as cp
from core.billing_workspace import personal_workspace_id
from core.mongo import mongo_client_kwargs
from privileged_session_support import proven_verdict

SUPER = {"id": "sa-1", "role": "admin", "barn_id": "hq", "email": "founder@equinesync.test",
         "platform_role": "super_admin", "_privileged_session": proven_verdict()}
BILLING_ADMIN = {**SUPER, "id": "ba-1", "platform_role": "billing_admin"}
OWNER = {"id": "owner-1", "email": "owner@example.test", "full_name": "Olive Owner", "role": "horse_owner",
         "barn_id": "facility", "email_verified": True}
PROVIDER = {"id": "vet-1", "email": "vet@example.test", "full_name": "Val Vet", "role": "service_provider",
            "barn_id": "facility", "email_verified": True}
MINOR = {"id": "kid-1", "email": "kid@example.test", "role": "rider", "barn_id": "facility", "minor_status": "minor",
         "email_verified": True}
WHY = "Founder comp for the pilot cohort"


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setattr(audit, "_state", deepcopy(audit._state))

    def run(scenario, user=SUPER):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_comped_plans_test_" + uuid.uuid4().hex]
            monkeypatch.setattr(audit, "db", db)
            try:
                await db.users.insert_many([dict(OWNER), dict(PROVIDER), dict(MINOR)])
                await db.barns.insert_one({"id": "facility", "name": "Free Facility", "created_by": "mgr-1",
                                           "created_at": "2026-10-01T00:00:00+00:00"})
                from routes.admin_billing_actions import build_router

                async def current():
                    return dict(user)
                app = FastAPI()
                app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


def grant(api, **body):
    return api.post("/api/admin/billing/comps", json={"reason": WHY, **body})


@pytest.mark.parametrize("tier", sorted(cp.FACILITY_TIERS))
def test_a_barn_plan_is_comped_to_the_facility_and_reads_as_an_active_free_plan(on_mongo, tier):
    async def scenario(db, api):
        r = await grant(api, plan_tier_code=tier, barn_id="facility")
        assert r.status_code == 200, r.text
        assert r.json()["audit_outcome"] == "success" and r.json()["audit_outcome_recorded"] is True
        row = await db.subscriptions.find_one({"id": "comp_facility"}, {"_id": 0})
        assert (row["status"], row["billing_provider"], row["amount_cents"], row["plan_tier_code"]) == ("active", "comped", 0, tier)
        assert row["stripe_subscription_id"] is None and row["pending_emails"] == [] and row["comped_by"] == "sa-1"
        barn = await db.barns.find_one({"id": "facility"})
        assert (barn["subscription_id"], barn["subscription_tier_code"]) == ("comp_facility", tier)
        assert barn["subscription_entitlements"]  # the plan's limits, not the free ones
        account = await db.account_subscriptions.find_one({"account_id": "facility"})
        assert account and account.get("billing_provider") == "comped"
        ledger = await db.billing_actions.find_one({"action": "comp.grant"})
        assert ledger["subscription_id"] == "comp_facility" and ledger["performed_by"] == "sa-1"
        intents = await db.audit_log.count_documents({"action": "admin.billing.comp.grant.intent"})
        assert intents == 1
    on_mongo(scenario)


def test_a_comp_is_refused_when_the_record_under_this_workspaces_id_is_filed_on_another_account(on_mongo):
    """The lead's review of #1466, 15 Nov 2026: a backstop. A comp row's id is made from its account; a row found
    under this account's id but filed on another account (a comped plan that moved to a barn and kept its id) must
    not be written back here: that account would lose its plan."""
    async def scenario(db, api):
        workspace = personal_workspace_id(OWNER)
        moved = {"id": f"comp_{workspace}", "barn_id": "a-barn-it-moved-to", "owner_user_id": OWNER["id"],
                 "plan_tier_code": "starter_barn", "status": "active", "billing_provider": "comped"}
        await db.subscriptions.insert_one(dict(moved))
        r = await grant(api, plan_tier_code="individual_owner", user_id=OWNER["id"])
        assert r.status_code == 409 and r.json()["detail"]["code"] == "comp_record_on_another_account", r.text
        # It says what happens next: nobody can put this right from a screen.
        assert "Nothing was changed." in r.json()["detail"]["message"] and "repaired" in r.json()["detail"]["message"]
        assert await db.subscriptions.find_one({"id": moved["id"]}, {"_id": 0}) == moved      # untouched
        assert await db.subscriptions.count_documents({}) == 1
        assert not ((await db.barns.find_one({"id": workspace})) or {}).get("subscription_id")
    on_mongo(scenario)


@pytest.mark.parametrize("tier", sorted(cp.PERSONAL_TIERS))
def test_a_persons_plan_goes_on_their_private_workspace_as_checkout_would(on_mongo, tier):
    async def scenario(db, api):
        person = PROVIDER if tier == "service_provider_premium" else OWNER
        r = await grant(api, plan_tier_code=tier, user_id=person["id"])
        assert r.status_code == 200, r.text
        workspace = personal_workspace_id(person)
        row = await db.subscriptions.find_one({"id": f"comp_{workspace}"}, {"_id": 0})
        assert row["barn_id"] == workspace and row["owner_user_id"] == person["id"] and row["status"] == "active"
        assert (await db.barns.find_one({"id": workspace}))["subscription_id"] == row["id"]  # created, as checkout does
        facility = await db.barns.find_one({"id": "facility"})
        assert facility.get("subscription_id") is None  # never the barn the person works in (#708)
    on_mongo(scenario)


def test_the_readers_honour_a_comp(on_mongo):
    async def scenario(db, api):
        from core import ai_horse_week
        from core.provider_entitlements import resolve_provider_entitlements
        assert (await grant(api, plan_tier_code="service_provider_premium", user_id="vet-1")).status_code == 200
        assert (await resolve_provider_entitlements(db, dict(PROVIDER)))["premium"] is True
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        assert await ai_horse_week.paid_coverage(db, dict(OWNER)) == "starter_barn"
    on_mongo(scenario)


def test_ending_a_comp_drops_the_workspace_to_free_and_is_idempotent(on_mongo):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="elite_barn", barn_id="facility")).status_code == 200
        r = await api.post("/api/admin/billing/comps/comp_facility/end", json={"reason": "Pilot finished, back to free"})
        assert r.status_code == 200, r.text
        row = await db.subscriptions.find_one({"id": "comp_facility"})
        assert row["status"] == "canceled" and row["comp_ended_by"] == "sa-1"
        barn = await db.barns.find_one({"id": "facility"})
        assert barn["subscription_id"] is None and barn["subscription_tier_code"] == "free"
        again = await api.post("/api/admin/billing/comps/comp_facility/end", json={"reason": "Pilot finished, back to free"})
        assert again.json()["noop"] is True
        # granting again revives the same row
        assert (await grant(api, plan_tier_code="advanced_barn", barn_id="facility")).status_code == 200
        row = await db.subscriptions.find_one({"id": "comp_facility"})
        assert row["status"] == "active" and row["plan_tier_code"] == "advanced_barn" and "canceled_at" not in row
    on_mongo(scenario)


def test_ending_a_comp_clears_the_mark_of_a_plan_a_move_left_behind(on_mongo):
    """A comped barn plan that a barn-plan move left on its holder's account is marked for support
    (core/barn_plan.py). Ended, it is nobody's concern any more, and no plan event will ever come to say so."""
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        from core.barn_plan import LEFT_FIELD
        await db.subscriptions.update_one({"id": "comp_facility"}, {"$set": {
            LEFT_FIELD: {"reason": "barn_has_its_own_comped_plan", "barn_id": "barn_created", "at": "2026-11-15T00:00:00+00:00"}}})
        assert (await api.post("/api/admin/billing/comps/comp_facility/end", json={"reason": "Pilot finished"})).status_code == 200
        ended = await db.subscriptions.find_one({"id": "comp_facility"})
        assert ended["status"] == "canceled" and LEFT_FIELD not in ended
    on_mongo(scenario)


def test_the_same_grant_twice_is_a_noop(on_mongo):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        again = await grant(api, plan_tier_code="starter_barn", barn_id="facility")
        assert again.json()["noop"] is True and await db.billing_actions.count_documents({}) == 1
    on_mongo(scenario)


def test_a_comp_never_replaces_a_plan_someone_pays_for(on_mongo):
    async def scenario(db, api):
        await db.subscriptions.insert_one({"id": "sub_stripe_1", "barn_id": "facility", "plan_tier_code": "starter_barn",
                                           "status": "active", "billing_provider": "stripe",
                                           "stripe_subscription_id": "sub_stripe_1"})
        await db.barns.update_one({"id": "facility"}, {"$set": {"subscription_id": "sub_stripe_1"}})
        r = await grant(api, plan_tier_code="elite_barn", barn_id="facility")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "comp_would_replace_paid_plan"
        assert await db.subscriptions.count_documents({"billing_provider": "comped"}) == 0
    on_mongo(scenario)


@pytest.mark.parametrize("body,status,code", [
    ({"plan_tier_code": "free", "barn_id": "facility"}, 422, "comp_plan_not_paid"),
    ({"plan_tier_code": "service_provider_free", "user_id": "vet-1"}, 422, "comp_plan_not_paid"),
    ({"plan_tier_code": "starter_barn", "user_id": "owner-1"}, 422, "comp_target"),
    ({"plan_tier_code": "individual_owner", "barn_id": "facility"}, 422, "comp_target"),
    ({"plan_tier_code": "starter_barn", "barn_id": "no-such-barn"}, 404, "comp_target_missing"),
    ({"plan_tier_code": "individual_owner", "user_id": "no-such-user"}, 404, "comp_target_missing"),
    ({"plan_tier_code": "individual_owner", "user_id": "kid-1"}, 422, "comp_target_minor"),
])
def test_refusals_write_nothing(on_mongo, body, status, code):
    async def scenario(db, api):
        r = await grant(api, **body)
        assert r.status_code == status and r.json()["detail"]["code"] == code, r.text
        assert await db.subscriptions.count_documents({}) == 0 and await db.billing_actions.count_documents({}) == 0
        assert await db.barns.count_documents({}) == 1  # no workspace created on a refusal
    on_mongo(scenario)


def test_only_a_super_admin_may_comp(on_mongo):
    async def scenario(db, api):
        r = await grant(api, plan_tier_code="starter_barn", barn_id="facility")
        assert r.status_code == 403
        assert await db.subscriptions.count_documents({}) == 0
    on_mongo(scenario, user=BILLING_ADMIN)


def test_stripe_money_actions_refuse_a_comp(on_mongo):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        for action, body in (("void", {"reason": "x", "operation_id": "op_comp_void_01"}),
                             ("refund", {"reason": "x", "operation_id": "op_comp_refund_01"}),
                             ("credit", {"amount_cents": 100, "reason": "x", "operation_id": "op_comp_credit_01"})):
            r = await api.post(f"/api/admin/billing/subscriptions/comp_facility/{action}", json=body)
            assert r.status_code == 409 and r.json()["detail"]["code"] == "comped_plan", (action, r.text)
        assert (await db.subscriptions.find_one({"id": "comp_facility"}))["status"] == "active"
    on_mongo(scenario)


def test_a_stripe_plan_that_can_still_bill_blocks_a_comp_even_when_the_barn_does_not_point_at_it(on_mongo):
    async def scenario(db, api):
        await db.subscriptions.insert_one({"id": "sub_paused", "barn_id": "facility", "plan_tier_code": "starter_barn",
                                           "status": "paused", "billing_provider": "stripe",
                                           "stripe_subscription_id": "sub_paused"})
        r = await grant(api, plan_tier_code="elite_barn", barn_id="facility")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "comp_would_replace_paid_plan"
        await db.subscriptions.update_one({"id": "sub_paused"}, {"$set": {"status": "canceled"}})
        assert (await grant(api, plan_tier_code="elite_barn", barn_id="facility")).status_code == 200
    on_mongo(scenario)


def test_a_comp_replaced_by_a_paid_plan_stops_granting_through_the_owner_readers(on_mongo):
    async def scenario(db, api):
        from core import ai_horse_week
        from core.provider_entitlements import resolve_provider_entitlements
        assert (await grant(api, plan_tier_code="service_provider_premium", user_id="vet-1")).status_code == 200
        assert (await grant(api, plan_tier_code="individual_owner", user_id="owner-1")).status_code == 200
        for person in (PROVIDER, OWNER):  # a paid plan takes each workspace, then is cancelled
            ws = personal_workspace_id(person)
            await db.subscriptions.insert_one({"id": f"sub_{ws}", "barn_id": ws, "owner_user_id": person["id"],
                                               "plan_tier_code": "individual_owner", "status": "canceled",
                                               "billing_provider": "stripe", "stripe_subscription_id": f"sub_{ws}"})
            await db.barns.update_one({"id": ws}, {"$set": {"subscription_id": f"sub_{ws}"}})
        assert (await resolve_provider_entitlements(db, dict(PROVIDER)))["premium"] is False
        assert await ai_horse_week._owner_plan(db, dict(OWNER, subscription_plan_code=None)) is None
    on_mongo(scenario)


def test_ending_a_comp_that_no_longer_holds_the_barn_leaves_the_barn_alone(on_mongo):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        await db.barns.update_one({"id": "facility"}, {"$set": {"subscription_id": None,
                                                                "last_inactive_subscription_id": "sub_stripe_old"}})
        r = await api.post("/api/admin/billing/comps/comp_facility/end", json={"reason": "Tidying an orphaned comp"})
        assert r.status_code == 200
        barn = await db.barns.find_one({"id": "facility"})
        assert barn["last_inactive_subscription_id"] == "sub_stripe_old"  # another plan's marker untouched
    on_mongo(scenario)


def test_the_pointer_is_compare_and_set_so_a_checkout_that_lands_first_wins(on_mongo):
    async def scenario(db, api):
        target = await cp.workspace_for(db, tier="starter_barn", user_id=None, barn_id="facility")
        await db.barns.update_one({"id": "facility"}, {"$set": {"subscription_id": "sub_stripe_new"}})  # lands meanwhile
        row = cp.comp_row(barn_id="facility", owner_user_id=None, tier="starter_barn", snapshot={}, admin=SUPER,
                          reason=WHY, now="2026-10-28T00:00:00+00:00")
        assert await cp.apply_grant(db, target=target, row=row) is False
        assert (await db.barns.find_one({"id": "facility"}))["subscription_id"] == "sub_stripe_new"
        assert await db.subscriptions.count_documents({}) == 0  # a new comp row is removed again
    on_mongo(scenario)


def test_a_lost_pointer_puts_an_ended_comp_back_exactly_as_it_was(on_mongo):
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        assert (await api.post("/api/admin/billing/comps/comp_facility/end", json={"reason": "Pilot finished"})).status_code == 200
        before = await db.subscriptions.find_one({"id": "comp_facility"})
        target = await cp.workspace_for(db, tier="elite_barn", user_id=None, barn_id="facility")
        await db.barns.update_one({"id": "facility"}, {"$set": {"subscription_id": "sub_stripe_new"}})
        row = cp.comp_row(barn_id="facility", owner_user_id=None, tier="elite_barn", snapshot={}, admin=SUPER,
                          reason=WHY, now="2026-10-28T01:00:00+00:00")
        assert await cp.apply_grant(db, target=target, row=row) is False
        assert await db.subscriptions.find_one({"id": "comp_facility"}) == before
    on_mongo(scenario)


class _WhileTheGrantRuns:
    """The database a grant writes through, with one thing happening just before its next write to a collection:
    ``_WhileTheGrantRuns(db, barns=hook)`` runs ``hook()`` between the grant's write of the comp row and its
    compare-and-set on the account's pointer (the window in which a barn plan moves to the barn its holder creates,
    core/barn_plan.py); ``subscriptions=hook`` runs it between the grant's read of the earlier row and its write."""

    def __init__(self, db, **before):
        self._db, self._before = db, before

    def __getitem__(self, name):
        return self._db[name]

    def __getattr__(self, name):
        collection = getattr(self._db, name)
        if name not in self._before:
            return collection
        before = self._before

        class _Collection:
            def __getattr__(self, attribute):
                return getattr(collection, attribute)

            async def update_one(self, *args, **kwargs):
                hook = before.pop(name, None)          # once
                if hook:
                    await hook()
                return await collection.update_one(*args, **kwargs)
        return _Collection()


def _moved_to(db, barn_id):
    """What the move does to a comped barn plan: the row takes the id made from the barn and is filed on it, the barn
    points at it, and the account it left points at nothing."""
    async def move():
        await db.barns.insert_one({"id": barn_id, "name": "Created Barn", "subscription_id": cp.comp_id(barn_id)})
        await db.subscriptions.update_one({"id": "comp_facility"}, {"$set": {"id": cp.comp_id(barn_id), "barn_id": barn_id}})
        await db.barns.update_one({"id": "facility"}, {"$set": {"subscription_id": None}})
    return move


def test_a_grant_that_loses_the_pointer_does_not_take_back_a_comp_that_moved_meanwhile(on_mongo):
    """The lead's review of #1466, 15 Nov 2026. A grant that loses the pointer put the earlier comp row back by its
    ``_id`` alone. If that row had moved to a barn in the same instant, the row was pulled back off the barn, with
    its old id, and the barn was left pointing at a record that no longer existed."""
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        before = await db.subscriptions.find_one({"id": "comp_facility"})
        target = await cp.workspace_for(db, tier="elite_barn", user_id=None, barn_id="facility")
        row = cp.comp_row(barn_id="facility", owner_user_id=None, tier="elite_barn", snapshot={}, admin=SUPER,
                          reason=WHY, now="2026-10-28T01:00:00+00:00")
        assert await cp.apply_grant(_WhileTheGrantRuns(db, barns=_moved_to(db, "barn_created")), target=target, row=row) is False
        moved = await db.subscriptions.find_one({"id": cp.comp_id("barn_created")})
        assert moved and moved["barn_id"] == "barn_created"              # the barn still has the record it points at
        assert await db.subscriptions.count_documents({"id": "comp_facility"}) == 0
        assert await db.subscriptions.count_documents({}) == 1
        # KNOWN LIMIT (core/comped_plans.apply_grant): the grant had written its own plan over the row before the row
        # moved, and that stays. A refused grant has changed the comp the barn holds; closing it needs the grant in
        # one transaction. Pinned here so the day it is closed this line is the one that changes.
        assert moved["_id"] == before["_id"] and moved["plan_tier_code"] == "elite_barn"
    on_mongo(scenario)


def test_a_grant_whose_earlier_record_moved_before_it_wrote_leaves_no_record_of_its_own(on_mongo):
    """Independent review, 15 Nov 2026. The earlier comp row was read, then moved to a barn before the grant wrote.
    The grant's write found no row under that id and made a new one; losing the pointer, it put "the earlier row"
    back (which matched nothing) and left the new one: an active comp on the account that nothing pointed at."""
    async def scenario(db, api):
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
        before = await db.subscriptions.find_one({"id": "comp_facility"})
        target = await cp.workspace_for(db, tier="elite_barn", user_id=None, barn_id="facility")
        row = cp.comp_row(barn_id="facility", owner_user_id=None, tier="elite_barn", snapshot={}, admin=SUPER,
                          reason=WHY, now="2026-10-28T01:00:00+00:00")
        assert await cp.apply_grant(_WhileTheGrantRuns(db, subscriptions=_moved_to(db, "barn_created")), target=target, row=row) is False
        rows = await db.subscriptions.find({}).to_list(length=5)
        assert [(r["id"], r["barn_id"], r["plan_tier_code"]) for r in rows] == [(cp.comp_id("barn_created"), "barn_created", "starter_barn")]
        assert rows[0]["_id"] == before["_id"]
    on_mongo(scenario)


def test_a_grant_that_loses_the_pointer_removes_only_a_row_it_made(on_mongo):
    """With no earlier comp, the row the grant made is removed again when it loses the pointer. It was removed by
    its ``id``, which also matched a row ANOTHER grant made in the same instant: the account then pointed at a
    record that had been deleted. Only a row this grant inserted is removed, by its own ``_id``."""
    async def scenario(db, api):
        target = await cp.workspace_for(db, tier="starter_barn", user_id=None, barn_id="facility")
        row = cp.comp_row(barn_id="facility", owner_user_id=None, tier="starter_barn", snapshot={}, admin=SUPER,
                          reason=WHY, now="2026-10-28T00:00:00+00:00")

        async def another_grant_lands():
            other = cp.comp_row(barn_id="facility", owner_user_id=None, tier="elite_barn", snapshot={}, admin=SUPER,
                                reason=WHY, now="2026-10-28T00:00:00+00:00")
            await db.subscriptions.insert_one({**other, "created_at": other["comped_at"]})
            await db.barns.update_one({"id": "facility"}, {"$set": {"subscription_id": other["id"]}})
        assert await cp.apply_grant(_WhileTheGrantRuns(db, subscriptions=another_grant_lands), target=target, row=row) is False
        assert (await db.barns.find_one({"id": "facility"}))["subscription_id"] == "comp_facility"
        assert await db.subscriptions.count_documents({"id": "comp_facility"}) == 1    # what the account points at is there
    on_mongo(scenario)


def test_a_persons_old_plan_left_on_a_facility_does_not_block_the_barns_comp(on_mongo):
    async def scenario(db, api):
        await db.subscriptions.insert_one({"id": "sub_old_trainer", "barn_id": "facility", "owner_user_id": "trainer-x",
                                           "plan_tier_code": "trainer_lesson_15", "status": "active",
                                           "billing_provider": "stripe", "stripe_subscription_id": "sub_old_trainer"})
        assert (await grant(api, plan_tier_code="starter_barn", barn_id="facility")).status_code == 200
    on_mongo(scenario)


def test_an_unpaid_owner_plan_on_a_private_workspace_without_a_scope_blocks_a_comp(on_mongo):
    async def scenario(db, api):
        ws = personal_workspace_id(OWNER)
        await db.barns.insert_one({"id": ws, "created_at": "2026-10-01T00:00:00+00:00"})  # made by a webhook: no billing_scope
        await db.subscriptions.insert_one({"id": "sub_unpaid", "barn_id": ws, "owner_user_id": "owner-1",
                                           "plan_tier_code": "individual_owner", "status": "unpaid",
                                           "billing_provider": "stripe", "stripe_subscription_id": "sub_unpaid"})
        r = await grant(api, plan_tier_code="individual_owner", user_id="owner-1")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "comp_would_replace_paid_plan"
    on_mongo(scenario)


def test_a_dated_comp_is_over_at_its_utc_end_and_an_open_ended_comp_given_after_it_is_not(on_mongo, monkeypatch):
    """#1670: a comp that ends on a date (a free period, core/free_periods.py) and an open-ended comp given later on the
    same record, each written by its own route. The clock is pinned, so the instants are the same whatever day this
    runs: the gate reads the dated comp as in force one second before its end, and not at it or one second after.
    The workspace never paid, so once the end has passed it has no paid plan. The open-ended comp given after the
    free period was ended carries no end: after the old end the gate reads it as in force, and _ever_paid counts it,
    as it counts every comp that is not a free period."""
    from datetime import datetime, timedelta, timezone

    from core import free_periods
    from core import paywall_gate as gate

    given = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    end = datetime(2027, 3, 1, 17, 0, tzinfo=timezone.utc)
    instants = (end - timedelta(seconds=1), end, end + timedelta(seconds=1))
    clock = {"at": given}
    monkeypatch.setattr(free_periods, "now", lambda: clock["at"])
    monkeypatch.setenv("FINANCE_FEATURES", "free_period")

    async def at_each(read):
        answers = []
        for at in instants:
            clock["at"] = at
            answers.append(await read())
        clock["at"] = given
        return answers

    async def scenario(db, api):
        r = await api.post("/api/admin/billing/free-periods", json={
            "plan_tier_code": "starter_barn", "barn_id": "facility", "ends_at": "2027-03-01T17:00:00Z", "reason": WHY})
        assert r.status_code == 200, r.text
        dated = await db.subscriptions.find_one({"id": "comp_facility"}, {"_id": 0})
        assert (dated["billing_provider"], dated["status"]) == ("comped", "active")
        assert dated[free_periods.FIELD] == "2027-03-01T17:00:00.000000+00:00"   # UTC, to the microsecond
        assert [free_periods.in_force(dated, at) for at in instants] == [True, False, False]
        assert await at_each(lambda: gate._in_force_status(db, "facility")) == ["active", None, None]
        assert await gate._ever_paid(db, "facility") is False
        assert await at_each(lambda: gate.workspace_has_paid(db, "facility")) == [True, False, False]

        r = await api.post("/api/admin/billing/free-periods/comp_facility/end", json={"reason": WHY})
        assert r.status_code == 200, r.text
        r = await grant(api, plan_tier_code="starter_barn", barn_id="facility")
        assert r.status_code == 200, r.text
        open_ended = await db.subscriptions.find_one({"id": "comp_facility"}, {"_id": 0})
        assert open_ended["status"] == "active" and free_periods.FIELD not in open_ended
        clock["at"] = end + timedelta(seconds=1)
        assert await gate._in_force_status(db, "facility") == "active"
        assert await gate.workspace_has_paid(db, "facility") is True
        assert await gate._ever_paid(db, "facility") is True

    on_mongo(scenario)
