"""One transaction per comp grant, comp end and free-period write (the lead, 7693571225 on #1981; PR D).

Each action puts its subscription row, the workspace's pointer, the account records and its ``billing_actions`` row
in one MongoDB transaction, so a failure before the commit leaves nothing written and the retry does the whole
action; a write in the same instant on the same plan conflicts with it, and one of the two wins whole.

The four cases the lead named, each failing on ``main`` before this change, and a control:
- a barn-plan move in the same instant as a grant: the grant is refused and the moved plan is unchanged, or the
  grant wins and the moved plan is the grant's; never refused and changed;
- a new grant on the same record racing an end: the new grant keeps the pointer;
- a ``billing_actions`` insert that fails: nothing is changed, and a retry completes the action;
- an end whose release fails: a retry completes the release, rather than answering noop with the pointer left;
- a plain grant and a plain end are as they were.

Real Mongo, a replica set (transactions); the admin billing router alone.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timezone
import uuid

import httpx
import pytest
from fastapi import FastAPI
from pymongo.errors import PyMongoError

from core import audit
from core import comped_plans as cp
from core.mongo import mongo_client_kwargs
from privileged_session_support import proven_verdict

SUPER = {"id": "sa-1", "role": "admin", "barn_id": "hq", "email": "sa-1@equinesync.test",
         "platform_role": "super_admin", "_privileged_session": proven_verdict()}
WHY = "Pilot facility, free through the spring"
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
END_TEXT = "2027-03-01T17:00:00Z"
LATER_TEXT = "2027-06-01T17:00:00Z"
COMPS = "/api/admin/billing/comps"
FREE_PERIODS = "/api/admin/billing/free-periods"
STATE = ("subscriptions", "barns", "account_subscriptions", "account_usage_limits", "billing_actions")


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import free_periods
    monkeypatch.setattr(audit, "_state", deepcopy(audit._state))
    monkeypatch.setenv("FINANCE_FEATURES", "free_period")
    monkeypatch.setattr(free_periods, "now", lambda: NOW)

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_comp_transactions_test_" + uuid.uuid4().hex]
            monkeypatch.setattr(audit, "db", db)
            try:
                await db.barns.insert_one({"id": "facility", "name": "Spring Facility", "created_by": "mgr-1",
                                           "created_at": "2026-10-01T00:00:00+00:00"})
                from routes.admin_billing_actions import build_router

                async def current():
                    return dict(SUPER)

                @asynccontextmanager
                async def api(router_db=None):
                    """The admin billing router over ``router_db`` (the database, or one that fails a write)."""
                    app = FastAPI()
                    app.include_router(build_router(db=router_db or db, get_current_user=current), prefix="/api")
                    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
                    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client_:
                        yield client_

                await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


class _Through:
    """The database the routes write through, with ``before[(collection, method)]`` run once just before that call:
    a hook that does something in the same instant, or ``FAIL`` to make the call fail (a write that never happened)."""

    def __init__(self, db, before):
        self._db, self._before = db, dict(before)

    def __getitem__(self, name):
        return self._wrap(name, self._db[name])

    def __getattr__(self, name):
        return self._wrap(name, getattr(self._db, name))

    def _wrap(self, name, collection):
        before = self._before
        if not any(c == name for c, _ in before):
            return collection

        class _Collection:
            def __getattr__(self, attribute):
                real = getattr(collection, attribute)
                if (name, attribute) not in before:
                    return real

                async def once(*args, **kwargs):
                    hook = before.pop((name, attribute), None)
                    if hook is FAIL:
                        raise PyMongoError(f"{name}.{attribute} failed (injected)")
                    if hook is not None:
                        await hook()
                    return await real(*args, **kwargs)
                return once
        return _Collection()


FAIL = object()


async def _state(db):
    """Everything an action writes, as stored (``_id`` left out, rows in a fixed order)."""
    out = {}
    for name in STATE:
        rows = await db[name].find({}, {"_id": 0}).to_list(length=None)
        out[name] = sorted(rows, key=lambda r: str(r.get("id") or r.get("account_id")))
    return out


def _grant_comp(tier="starter_barn"):
    return ("POST", COMPS, {"plan_tier_code": tier, "barn_id": "facility", "reason": WHY})


# --- a billing_actions insert that fails: nothing changed, and a retry completes ------------------------------------

async def _with_a_free_period(db, api):
    async with api() as office:
        given = await office.post(FREE_PERIODS, json={"plan_tier_code": "starter_barn", "barn_id": "facility",
                                                      "ends_at": END_TEXT, "reason": WHY})
        assert given.status_code == 200, given.text


async def _with_a_comp(db, api):
    async with api() as office:
        given = await office.post(COMPS, json={"plan_tier_code": "starter_barn", "barn_id": "facility",
                                               "reason": WHY})
        assert given.status_code == 200, given.text


ACTIONS = {
    "comp_grant": (None, "POST", COMPS, {"plan_tier_code": "starter_barn", "barn_id": "facility", "reason": WHY},
                   "comp.grant"),
    "comp_end": (_with_a_comp, "POST", COMPS + "/comp_facility/end", {"reason": "The pilot finished, back to free"},
                 "comp.end"),
    "free_period_grant": (None, "POST", FREE_PERIODS, {"plan_tier_code": "starter_barn", "barn_id": "facility",
                                                       "ends_at": END_TEXT, "reason": WHY}, "free_period.grant"),
    "free_period_end_date": (_with_a_free_period, "POST", FREE_PERIODS + "/comp_facility/end-date",
                             {"ends_at": LATER_TEXT, "reason": "Extended for the pilot's second phase"},
                             "free_period.extend"),
    "free_period_end": (_with_a_free_period, "POST", FREE_PERIODS + "/comp_facility/end",
                        {"reason": "The pilot finished early, back to free"}, "free_period.end"),
}


@pytest.mark.parametrize("action", list(ACTIONS))
def test_a_ledger_row_that_fails_leaves_nothing_written_and_the_retry_completes(on_mongo, action):
    """The lead's third case. On main the plan, its pointer and the account records were written and the ledger row
    was not; the retry then found the plan as asked and answered noop (or "exists"), and the action had no ledger row
    for good. Now nothing is written until all of it is, so the retry does the whole action."""
    given, method, path, body, recorded = ACTIONS[action]

    async def scenario(db, api):
        if given:
            await given(db, api)
        before = await _state(db)
        async with api(_Through(db, {("billing_actions", "insert_one"): FAIL})) as office:
            failed = await office.request(method, path, json=body)
        assert failed.status_code == 500, failed.text
        assert await _state(db) == before, "the failed action left something written"
        async with api() as office:
            again = await office.request(method, path, json=body)
        assert again.status_code == 200 and not again.json().get("noop"), again.text
        assert await db.billing_actions.count_documents({"action": recorded}) == 1
    on_mongo(scenario)


# --- an end whose release fails: a retry completes the release ---------------------------------------------------

@pytest.mark.parametrize("given,path", [(_with_a_comp, COMPS + "/comp_facility/end"),
                                        (_with_a_free_period, FREE_PERIODS + "/comp_facility/end")],
                         ids=["comp_end", "free_period_end"])
def test_an_end_whose_release_fails_is_completed_by_the_retry(on_mongo, given, path):
    """The lead's fourth case. On main the plan was cancelled and the release of the workspace's pointer failed; the
    retry found the plan cancelled and answered noop, and the workspace kept pointing at a cancelled plan."""
    async def scenario(db, api):
        await given(db, api)
        before = await _state(db)
        async with api(_Through(db, {("barns", "update_one"): FAIL})) as office:
            failed = await office.post(path, json={"reason": "The pilot finished, back to free"})
        assert failed.status_code == 500, failed.text
        assert await _state(db) == before, "the failed end left something written"
        async with api() as office:
            again = await office.post(path, json={"reason": "The pilot finished, back to free"})
        assert again.status_code == 200 and not again.json().get("noop"), again.text
        barn = await db.barns.find_one({"id": "facility"})
        assert (barn.get("subscription_id"), barn.get("last_inactive_subscription_id")) == (None, "comp_facility")
        assert (await db.subscriptions.find_one({"id": "comp_facility"}))["status"] == "canceled"
    on_mongo(scenario)


# --- a new grant on the same record racing an end: the new grant keeps the pointer --------------------------------

def test_a_new_grant_on_the_same_record_racing_an_end_keeps_the_pointer(on_mongo):
    """The lead's second case. The end read the plan, then a new grant on the same record (the record's id is the
    workspace's) landed before the end wrote. On main the end cancelled the record by its id, the new grant with it,
    and released the pointer the new grant had set. The end now ends only the plan it read; the new one stays."""
    async def scenario(db, api):
        await _with_a_comp(db, api)

        async def a_new_grant_lands():
            async with api() as office:
                newer = await office.post(COMPS, json={"plan_tier_code": "elite_barn", "barn_id": "facility",
                                                       "reason": WHY})
            assert newer.status_code == 200, newer.text

        async with api(_Through(db, {("subscriptions", "update_one"): a_new_grant_lands})) as office:
            ended = await office.post(COMPS + "/comp_facility/end", json={"reason": "The pilot finished, back to free"})
        assert ended.status_code == 409 and ended.json()["detail"]["code"] == "comp_changed", ended.text
        row = await db.subscriptions.find_one({"id": "comp_facility"})
        assert (row["status"], row["plan_tier_code"]) == ("active", "elite_barn")
        assert (await db.barns.find_one({"id": "facility"}))["subscription_id"] == "comp_facility"
        account = await db.account_subscriptions.find_one({"account_id": "facility"})
        assert (account["plan_code"], account["subscription_status"]) == ("elite_barn", "active")
        assert await db.billing_actions.count_documents({"action": "comp.end"}) == 0
    on_mongo(scenario)


# --- a barn-plan move in the same instant as a grant: one wins whole ---------------------------------------------

async def _move_in_a_transaction(db, barn_id):
    """What core/barn_plan.py does to a comped barn plan when its holder creates a barn, in its own transaction, tried
    again on a conflict as the move is: the row takes the id made from the barn and is filed on it, the barn points at
    it, and the account it left points at nothing."""
    from core import barn_plan
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern

    async def move(session):
        await db.barns.insert_one({"id": barn_id, "name": "Created Barn", "subscription_id": cp.comp_id(barn_id)},
                                  session=session)
        await db.subscriptions.update_one({"id": "comp_facility"},
                                          {"$set": {"id": cp.comp_id(barn_id), "barn_id": barn_id}}, session=session)
        await db.barns.update_one({"id": "facility"}, {"$set": {"subscription_id": None}}, session=session)

    for wait in (0, *barn_plan.TRANSIENT_WAITS, 2.0, 2.0):
        await asyncio.sleep(wait)
        try:
            async with await db.client.start_session() as session:
                async with session.start_transaction(read_concern=ReadConcern("snapshot"),
                                                     write_concern=WriteConcern("majority")):
                    await move(session)
            return
        except PyMongoError as error:
            if not error.has_error_label("TransientTransactionError"):
                raise
    raise AssertionError("the move never committed")


def test_a_barn_plan_move_in_the_same_instant_as_a_grant_never_leaves_a_refused_grant_written(on_mongo):
    """The lead's first case (the KNOWN LIMIT core/comped_plans.apply_grant named, which tests/test_admin_comped_plans
    pinned in test_a_grant_that_loses_the_pointer_does_not_take_back_a_comp_that_moved_meanwhile until now). The
    grant wrote its plan over the comp row, the row then moved to the barn its holder created, and the grant lost the
    pointer: on main it answered "refused" and the moved plan was the grant's. Now the grant and the move each run in
    one transaction and conflict on the row, so one of them wins whole: a refused grant leaves the moved plan as it
    was, and a grant that is answered done is the plan the barn holds."""
    async def scenario(db, api):
        await _with_a_comp(db, api)
        moving = {}

        async def the_move_starts():
            moving["task"] = asyncio.ensure_future(_move_in_a_transaction(db, "barn_created"))
            await asyncio.sleep(0.3)     # the move reaches the row while the grant is between its write and its pointer

        target = await cp.workspace_for(db, tier="elite_barn", user_id=None, barn_id="facility")
        row = cp.comp_row(barn_id="facility", owner_user_id=None, tier="elite_barn", snapshot={}, admin=SUPER,
                          reason=WHY, now="2026-12-14T12:30:00+00:00")
        granted = await cp.apply_grant(_Through(db, {("barns", "update_one"): the_move_starts}), target=target, row=row)
        await moving["task"]
        moved = await db.subscriptions.find_one({"id": cp.comp_id("barn_created")})
        assert moved and moved["barn_id"] == "barn_created"
        assert (await db.barns.find_one({"id": "barn_created"}))["subscription_id"] == moved["id"]
        assert await db.subscriptions.count_documents({}) == 1
        if granted:
            assert moved["plan_tier_code"] == "elite_barn", "the grant was answered done; the barn holds another"
        else:
            assert moved["plan_tier_code"] == "starter_barn", "the grant was answered refused and its plan was written"
    on_mongo(scenario)


# --- the control: a plain grant and a plain end -------------------------------------------------------------------

def test_a_plain_grant_and_end_write_what_they_always_wrote(on_mongo):
    async def scenario(db, api):
        async with api() as office:
            given = await office.post(COMPS, json={"plan_tier_code": "starter_barn", "barn_id": "facility",
                                                   "reason": WHY})
            assert given.status_code == 200, given.text
            row = await db.subscriptions.find_one({"id": "comp_facility"}, {"_id": 0})
            assert (row["status"], row["billing_provider"], row["plan_tier_code"]) == (
                "active", "comped", "starter_barn")
            barn = await db.barns.find_one({"id": "facility"})
            assert (barn["subscription_id"], barn["subscription_tier_code"]) == ("comp_facility", "starter_barn")
            account = await db.account_subscriptions.find_one({"account_id": "facility"})
            assert (account["plan_code"], account["subscription_status"]) == ("starter_barn", "active")
            assert await db.account_usage_limits.count_documents({"account_id": "facility"}) == 1
            assert [a["action"] for a in await db.billing_actions.find({}).to_list(length=None)] == ["comp.grant"]
            ended = await office.post(COMPS + "/comp_facility/end", json={"reason": "The pilot finished, back to free"})
            assert ended.status_code == 200, ended.text
            row = await db.subscriptions.find_one({"id": "comp_facility"})
            assert (row["status"], row["comp_ended_by"]) == ("canceled", "sa-1")
            barn = await db.barns.find_one({"id": "facility"})
            assert (barn["subscription_id"], barn["last_inactive_subscription_id"], barn["subscription_tier_code"]) == (
                None, "comp_facility", "free")
            account = await db.account_subscriptions.find_one({"account_id": "facility"})
            assert account["subscription_status"] == "canceled"
            assert sorted(a["action"] for a in await db.billing_actions.find({}).to_list(length=None)) == [
                "comp.end", "comp.grant"]
            again = await office.post(COMPS + "/comp_facility/end", json={"reason": "The pilot finished, back to free"})
            assert again.status_code == 200 and again.json()["noop"] is True
    on_mongo(scenario)
