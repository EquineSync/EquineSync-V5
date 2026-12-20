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
                # barns.id is unique, as startup makes it on the app's database (core/tenancy): this test's own
                # database gets it here (the lead's fourth point on #2101, 7807824714).
                from core import tenancy
                await tenancy.ensure_barn_id_index(db)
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


NEW_OWNER = {"id": "owner-new", "email": "owner-new@example.test", "full_name": "Nell Newcomer",
             "role": "horse_owner", "barn_id": "facility", "email_verified": True}


async def _with_an_owner_and_no_workspace_yet(db, api):
    """A person whose own plan goes on a private workspace not created yet: the grant creates it, as checkout does."""
    await db.users.insert_one(dict(NEW_OWNER))


ACTIONS = {
    "comp_grant": (None, "POST", COMPS, {"plan_tier_code": "starter_barn", "barn_id": "facility", "reason": WHY},
                   "comp.grant"),
    "comp_grant_new_workspace": (_with_an_owner_and_no_workspace_yet, "POST", COMPS,
                                 {"plan_tier_code": "individual_owner", "user_id": NEW_OWNER["id"], "reason": WHY},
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
        # The transaction was aborted, so the action is known to have written nothing: the audit says failed, not
        # uncertain (the independent review of PR D).
        which = {"action": f"admin.billing.{recorded}", "metadata.phase": "outcome"}
        outcomes = await db.audit_log.distinct("outcome", which)
        assert outcomes == ["failed"], outcomes
        async with api() as office:
            again = await office.request(method, path, json=body)
        assert again.status_code == 200 and not again.json().get("noop"), again.text
        assert await db.billing_actions.count_documents({"action": recorded}) == 1
    on_mongo(scenario)


# --- a commit MongoDB could not confirm: the answer comes from what was committed ---------------------------------

_REAL_IN_TRANSACTION = cp.in_transaction


def _unconfirmed(committed):
    """``comped_plans.in_transaction`` as it behaves when MongoDB cannot confirm the commit: the work committed (or
    not), and the call raises with UnknownTransactionCommitResult either way."""
    real = _REAL_IN_TRANSACTION

    async def in_transaction(db, work):
        if committed:
            await real(db, work)
        error = PyMongoError("the commit was not confirmed (injected)")
        error._add_error_label("UnknownTransactionCommitResult")
        raise error
    return in_transaction


@pytest.mark.parametrize("action", list(ACTIONS))
def test_a_commit_that_was_not_confirmed_is_answered_from_what_was_committed(on_mongo, monkeypatch, action):
    """The independent review of PR D: a commit MongoDB could not confirm answered 500, and the free-period grant sent
    again then read as refused (409 ``free_period_exists``). The action's ledger row is written in the same
    transaction and its id is known before it starts, so it says whether the action was committed: committed, the
    action is answered done; not committed, 503 and nothing was written, so it can be sent again."""
    from core import comped_plans
    given, method, path, body, recorded = ACTIONS[action]

    async def scenario(db, api):
        if given:
            await given(db, api)
        before = await _state(db)
        monkeypatch.setattr(comped_plans, "in_transaction", _unconfirmed(committed=False))
        async with api() as office:
            lost = await office.request(method, path, json=body)
        assert lost.status_code == 503 and lost.json()["detail"]["code"] == "comp_write_unconfirmed", lost.text
        assert await _state(db) == before, "an action not committed left something written"
        monkeypatch.setattr(comped_plans, "in_transaction", _unconfirmed(committed=True))
        async with api() as office:
            landed = await office.request(method, path, json=body)
        assert landed.status_code == 200 and not landed.json().get("noop"), landed.text
        assert await db.billing_actions.count_documents({"action": recorded}) == 1
    on_mongo(scenario)


def test_the_same_free_period_given_again_is_a_noop(on_mongo):
    """A grant whose answer was lost, sent again, finds its free period given: it answers so (noop), as the comp
    grant does, not 409 ``free_period_exists`` (the independent review of PR D)."""
    async def scenario(db, api):
        body = {"plan_tier_code": "starter_barn", "barn_id": "facility", "ends_at": END_TEXT, "reason": WHY}
        async with api() as office:
            first = await office.post(FREE_PERIODS, json=body)
            again = await office.post(FREE_PERIODS, json=body)
            other_end = await office.post(FREE_PERIODS, json={**body, "ends_at": LATER_TEXT})
        assert first.status_code == 200, first.text
        assert again.status_code == 200 and again.json()["noop"] is True, again.text
        assert again.json()["free_period"]["id"] == "comp_facility"
        assert other_end.status_code == 409 and other_end.json()["detail"]["code"] == "free_period_exists"
        assert await db.billing_actions.count_documents({"action": "free_period.grant"}) == 1
    on_mongo(scenario)


def test_a_grant_whose_record_changed_after_it_was_read_is_refused(on_mongo):
    """The independent review of PR D. The grant's checks (not over a free period, not over a paid plan, the same
    grant twice) read the record before the transaction; the pointer's compare-and-set alone did not see a record that
    changed and came back to the same id. Admin B ended the open-ended comp and gave a free period on the same record
    meanwhile: admin A's grant then wrote over it and dropped the free period's end. The record is now read again in
    the transaction and must be the one the checks read."""
    async def scenario(db, api):
        await _with_a_comp(db, api)

        async def b_ends_it_and_gives_a_free_period():
            async with api() as office:
                ended = await office.post(COMPS + "/comp_facility/end", json={"reason": "Moving to a free period"})
                given = await office.post(FREE_PERIODS, json={"plan_tier_code": "starter_barn", "barn_id": "facility",
                                                              "ends_at": END_TEXT, "reason": WHY})
            assert ended.status_code == 200 and given.status_code == 200, (ended.text, given.text)

        async with api(_Through(db, {("subscriptions", "update_one"): b_ends_it_and_gives_a_free_period})) as office:
            a = await office.post(COMPS, json={"plan_tier_code": "elite_barn", "barn_id": "facility", "reason": WHY})
        assert a.status_code == 409 and a.json()["detail"]["code"] == "comp_pointer_moved", a.text
        row = await db.subscriptions.find_one({"id": "comp_facility"})
        assert (row["status"], row["plan_tier_code"], row.get("free_period_ends_at")) == (
            "active", "starter_barn", "2027-03-01T17:00:00.000000+00:00")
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
        # In this order the grant has written the row first, so the move conflicts, tries again once the grant has
        # committed, and carries the grant's plan to the new barn: the grant wins whole. (The other order, the move
        # first, is refused and leaves the moved plan as it was: tests/test_admin_comped_plans.py's
        # test_a_grant_whose_earlier_record_moved_before_it_wrote_leaves_no_record_of_its_own.) On main the grant
        # answered refused here, and the moved plan was the grant's.
        assert granted is True, "the grant was answered refused"
        assert moved["plan_tier_code"] == "elite_barn", "the grant was answered done; the barn holds another plan"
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


# --- the second independent review of PR D ------------------------------------------------------------------------

class _Committing:
    """The database the routes write through, whose transactions commit through ``commit(real)``: ``real`` is the
    session's own commit, so a test can fail it before or after it commits."""

    def __init__(self, db, commit):
        self._db, self._commit = db, commit
        outer = self

        class _Client:
            def __getattr__(self, name):
                return getattr(db.client, name)

            async def start_session(self, *args, **kwargs):
                session = await db.client.start_session(*args, **kwargs)
                session.commit_transaction = outer._commit(session.commit_transaction)
                return session
        self.client = _Client()

    def __getitem__(self, name):
        return self._db[name]

    def __getattr__(self, name):
        return getattr(self._db, name)


def _unknown(message):
    error = PyMongoError(message)
    error._add_error_label("UnknownTransactionCommitResult")
    return error


@pytest.mark.parametrize("action", ["comp_grant", "comp_end", "free_period_end_date"])
def test_a_commit_not_confirmed_once_is_sent_again(on_mongo, action):
    """The review: a commit MongoDB could not confirm (a timeout waiting for a majority, say) went straight to the
    ledger read, and a commit still on its way read as not written. The commit is sent again first, as the driver
    advises; here its first answer is lost before it reaches MongoDB, and the second commits."""
    given, method, path, body, recorded = ACTIONS[action]

    def commit(real):
        lost = []

        async def once(*args, **kwargs):
            if not lost:
                lost.append(True)
                raise _unknown("the first commit's answer was lost (injected)")
            return await real(*args, **kwargs)
        return once

    async def scenario(db, api):
        if given:
            await given(db, api)
        async with api(_Committing(db, commit)) as office:
            done = await office.request(method, path, json=body)
        assert done.status_code == 200 and not done.json().get("noop"), done.text
        assert await db.billing_actions.count_documents({"action": recorded}) == 1
    on_mongo(scenario)


def test_a_commit_that_failed_after_it_was_written_is_answered_from_what_was_written(on_mongo):
    """The review: an error from the commit itself that the driver does not label unknown (a write concern MongoDB
    cannot satisfy, after the primary applied the commit) was read as nothing written: 500, audited failed. Any error
    from the commit is now an unconfirmed commit, answered from the ledger row."""
    from pymongo.errors import OperationFailure

    def commit(real):
        async def then_fail(*args, **kwargs):
            await real(*args, **kwargs)
            raise OperationFailure("the write concern could not be satisfied (injected)", code=100)
        return then_fail

    async def scenario(db, api):
        async with api(_Committing(db, commit)) as office:
            done = await office.post(COMPS, json={"plan_tier_code": "starter_barn", "barn_id": "facility",
                                                  "reason": WHY})
        assert done.status_code == 200, done.text
        assert (await db.barns.find_one({"id": "facility"}))["subscription_id"] == "comp_facility"
        assert await db.billing_actions.count_documents({"action": "comp.grant"}) == 1
    on_mongo(scenario)


def test_a_grant_to_a_person_whose_workspace_appeared_meanwhile_keeps_its_paid_plan(on_mongo):
    """The review: a grant to a person with no workspace yet checked for a paid plan on no workspace. A checkout that
    made the workspace and pointed it at a paid plan meanwhile was then written over: the grant set its pointer from
    the workspace it found in the transaction. It is set only over the pointer the checks read (none)."""
    from core.billing_workspace import personal_workspace_id

    async def scenario(db, api):
        await _with_an_owner_and_no_workspace_yet(db, api)
        workspace = personal_workspace_id(NEW_OWNER)

        async def a_checkout_lands():
            await db.subscriptions.insert_one({"id": "sub_paid", "barn_id": workspace, "owner_user_id": NEW_OWNER["id"],
                                               "plan_tier_code": "individual_owner", "status": "active",
                                               "billing_provider": "stripe", "stripe_subscription_id": "sub_paid"})
            await db.barns.insert_one({"id": workspace, "subscription_id": "sub_paid",
                                       "subscription_tier_code": "individual_owner"})

        async with api(_Through(db, {("subscriptions", "find_one"): a_checkout_lands})) as office:
            refused = await office.post(COMPS, json={"plan_tier_code": "individual_owner", "user_id": NEW_OWNER["id"],
                                                     "reason": WHY})
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "comp_pointer_moved", refused.text
        assert (await db.barns.find_one({"id": workspace}))["subscription_id"] == "sub_paid"
        assert await db.subscriptions.count_documents({"id": cp.comp_id(workspace)}) == 0
        assert await db.billing_actions.count_documents({}) == 0
    on_mongo(scenario)


def test_an_extension_racing_a_checkout_that_repoints_the_workspace_is_refused(on_mongo):
    """The review: an extension checked that the workspace still pointed at the free period before its transaction,
    and the transaction only wrote the free period's row. A checkout that re-pointed the workspace meanwhile did not
    conflict with it, so a free period no longer the workspace's plan was extended. The transaction now writes the
    pointer only while it names the free period, as the check outside it asks."""
    async def scenario(db, api):
        await _with_a_free_period(db, api)

        async def a_checkout_repoints_it():
            await db.barns.update_one({"id": "facility"}, {"$set": {"subscription_id": "sub_paid"}})

        async with api(_Through(db, {("subscriptions", "update_one"): a_checkout_repoints_it})) as office:
            refused = await office.post(FREE_PERIODS + "/comp_facility/end-date",
                                        json={"ends_at": LATER_TEXT, "reason": WHY})
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"]["code"] == "free_period_not_the_workspaces_plan", refused.text
        row = await db.subscriptions.find_one({"id": "comp_facility"})
        assert row["free_period_ends_at"] == "2027-03-01T17:00:00.000000+00:00"
        assert await db.billing_actions.count_documents({"action": "free_period.extend"}) == 0
    on_mongo(scenario)


@pytest.mark.parametrize("given,path,changed", [
    (_with_a_comp, COMPS + "/comp_facility/end", "comp_changed"),
    (_with_a_free_period, FREE_PERIODS + "/comp_facility/end", "free_period_changed"),
], ids=["comp_end", "free_period_end"])
def test_the_same_end_sent_twice_at_once_ends_it_once(on_mongo, given, path, changed):
    """The review asked what a double click does. An end cancels only the plan it read, so the end that loses the race
    to the same end finds the plan changed and writes nothing: 409, as the free period's end has answered since slice
    1 (tests/test_free_periods.py). The plan is ended once, with one ledger row, and read again it answers noop."""
    async def scenario(db, api):
        await given(db, api)
        body = {"reason": "The pilot finished, back to free"}
        answers = []

        async def the_same_end_lands_first():
            async with api() as office:
                answers.append(await office.post(path, json=body))

        async with api(_Through(db, {("subscriptions", "update_one"): the_same_end_lands_first})) as office:
            second = await office.post(path, json=body)
            again = await office.post(path, json=body)
        first = answers[0]
        assert first.status_code == 200 and not first.json().get("noop"), first.text
        assert second.status_code == 409 and second.json()["detail"]["code"] == changed, second.text
        assert again.status_code == 200 and again.json()["noop"] is True, again.text
        assert (await db.subscriptions.find_one({"id": "comp_facility"}))["status"] == "canceled"
        assert await db.billing_actions.count_documents({"action": {"$in": ["comp.end", "free_period.end"]}}) == 1
    on_mongo(scenario)


def _never_confirmed(calls):
    """A commit whose every answer is lost before it reaches MongoDB: nothing is committed, and each try is counted."""
    def commit(real):
        async def lost(*args, **kwargs):
            calls.append(True)
            raise _unknown("the commit's answer was lost (injected)")
        return lost
    return commit


@pytest.mark.parametrize("given,path,changed", [
    (_with_a_comp, COMPS + "/comp_facility/end", "comp_changed"),
    (_with_a_free_period, FREE_PERIODS + "/comp_facility/end", "free_period_changed"),
], ids=["comp_end", "free_period_end"])
def test_an_end_that_wrote_nothing_is_refused_even_when_its_commit_is_not_confirmed(on_mongo, given, path, changed):
    """The third independent review: an end that found its plan changed writes nothing and has no ledger row, so an
    unconfirmed commit sent it to the ledger read, which answered 503 "could not confirm" and audited it uncertain.
    What the work wrote is known (nothing): it is refused, 409, recorded refused."""
    async def scenario(db, api):
        await given(db, api)
        body = {"reason": "The pilot finished, back to free"}

        async def the_same_end_lands_first():
            async with api() as office:
                assert (await office.post(path, json=body)).status_code == 200

        calls = []
        through = _Through(db, {("subscriptions", "update_one"): the_same_end_lands_first})
        async with api(_Committing(through, _never_confirmed(calls))) as office:
            second = await office.post(path, json=body)
        assert second.status_code == 409 and second.json()["detail"]["code"] == changed, second.text
        outcome = await db.audit_log.find_one({"action": {"$regex": r"\.end$"}, "metadata.phase": "outcome",
                                               "outcome": {"$ne": "success"}})
        assert outcome["outcome"] == "refused", outcome
    on_mongo(scenario)


def test_a_commit_that_ran_out_of_time_waiting_for_a_majority_is_not_sent_again(on_mongo):
    """The third independent review: sending the commit again after MaxTimeMSExpired (each try waits up to 10s) could
    hold a request for minutes. As the driver's own with_transaction, it is not sent again: the ledger row decides,
    and an action not seen there answers 503 at once, to be sent again."""
    from pymongo.errors import OperationFailure
    calls = []

    def commit(real):
        async def timed_out(*args, **kwargs):
            calls.append(True)
            error = OperationFailure("operation exceeded time limit (injected)", code=50)
            error._add_error_label("UnknownTransactionCommitResult")
            raise error
        return timed_out

    async def scenario(db, api):
        async with api(_Committing(db, commit)) as office:
            unconfirmed = await office.post(COMPS, json={"plan_tier_code": "starter_barn", "barn_id": "facility",
                                                         "reason": WHY})
        assert unconfirmed.status_code == 503, unconfirmed.text
        assert unconfirmed.json()["detail"]["code"] == "comp_write_unconfirmed"
        assert len(calls) == 1
    on_mongo(scenario)


class _LedgerReadFails:
    """The database the routes write through, whose read of ``billing_actions`` (the ledger read that decides an
    unconfirmed commit) fails; its writes go through."""

    def __init__(self, db):
        self._db = db

    def __getitem__(self, name):
        return getattr(self, name) if name == "billing_actions" else self._db[name]

    def __getattr__(self, name):
        real = getattr(self._db, name)
        if name != "billing_actions":
            return real

        class _Read:
            async def find_one(self, *args, **kwargs):
                raise PyMongoError("the ledger read failed (injected)")

        class _Ledger:
            def __getattr__(self, attribute):
                return getattr(real, attribute)

            def with_options(self, *args, **kwargs):
                return _Read()
        return _Ledger()


@pytest.mark.parametrize("action", ["comp_grant", "comp_end"])
def test_a_ledger_read_that_fails_after_an_unconfirmed_commit_answers_send_it_again(on_mongo, action):
    """The lead, accepting #2101 (7807824714): when the commit is not confirmed and the ledger read that decides it
    fails too (losing the primary can cause both), the read's error went straight out as a plain 500. Whether the
    action was written is unknown, so it is answered as an unconfirmed commit: 503 ``comp_write_unconfirmed``, which
    says the same request can be sent again, and the audit says uncertain."""
    given, method, path, body, recorded = ACTIONS[action]

    async def scenario(db, api):
        if given:
            await given(db, api)
        async with api(_Committing(_LedgerReadFails(db), _never_confirmed([]))) as office:
            unconfirmed = await office.request(method, path, json=body)
        assert unconfirmed.status_code == 503, unconfirmed.text
        assert unconfirmed.json()["detail"]["code"] == "comp_write_unconfirmed"
        outcome = await db.audit_log.find_one({"action": f"admin.billing.{recorded}", "metadata.phase": "outcome"})
        assert outcome["outcome"] == "uncertain", outcome
    on_mongo(scenario)


# --- barns.id is unique (the lead's first point, 7807824714): the grant that loses the race never answers 500 ---

def test_a_grant_racing_a_checkout_for_a_new_workspace_shares_the_one_workspace(on_mongo):
    """A checkout creates the person's workspace after the grant's transaction read none. Under the unique index the
    grant's insert conflicts with it, and the transaction is tried again from the start, where it finds that
    workspace (not yet pointed at a plan) and grants on it: one workspace row, never two with one id."""
    from core.billing_workspace import personal_workspace_id

    async def scenario(db, api):
        await _with_an_owner_and_no_workspace_yet(db, api)
        workspace = personal_workspace_id(NEW_OWNER)

        async def a_checkout_creates_it():
            await db.barns.insert_one({"id": workspace, "name": "Nell Newcomer Membership", "created_by": "checkout"})

        async with api(_Through(db, {("barns", "insert_one"): a_checkout_creates_it})) as office:
            granted = await office.post(COMPS, json={"plan_tier_code": "individual_owner", "user_id": NEW_OWNER["id"],
                                                     "reason": WHY})
        assert granted.status_code == 200, granted.text
        assert await db.barns.count_documents({"id": workspace}) == 1
        barn = await db.barns.find_one({"id": workspace})
        assert (barn["created_by"], barn["subscription_id"]) == ("checkout", cp.comp_id(workspace))
    on_mongo(scenario)


class _BarnReadMisses:
    """The database a grant writes through, whose read of the workspace in the transaction finds nothing although
    the row is there, so the grant inserts it again (a read that missed the row, however that came about)."""

    def __init__(self, db):
        self._db = db

    def __getitem__(self, name):
        return getattr(self, name) if name == "barns" else self._db[name]

    def __getattr__(self, name):
        real = getattr(self._db, name)
        if name != "barns":
            return real

        class _Barns:
            def __getattr__(self, attribute):
                return getattr(real, attribute)

            async def find_one(self, query, *args, **kwargs):
                if kwargs.get("session") is not None:
                    return None
                return await real.find_one(query, *args, **kwargs)
        return _Barns()


def test_a_grant_whose_workspace_insert_hits_the_unique_index_is_refused_not_a_500(on_mongo):
    """Should the grant's insert meet a duplicate-key error rather than a conflict, the transaction is aborted and the
    grant refused (409 ``comp_pointer_moved``, check it and try again), never a 500, and nothing is written."""
    from core.billing_workspace import personal_workspace_id

    async def scenario(db, api):
        await _with_an_owner_and_no_workspace_yet(db, api)
        workspace = personal_workspace_id(NEW_OWNER)
        await db.barns.insert_one({"id": workspace, "name": "Nell Newcomer Membership", "created_by": "checkout"})
        target = {"barn_id": workspace, "barn": None, "person": dict(NEW_OWNER), "owner_user_id": NEW_OWNER["id"]}
        row = cp.comp_row(barn_id=workspace, owner_user_id=NEW_OWNER["id"], tier="individual_owner", snapshot={},
                          admin=SUPER, reason=WHY, now="2026-12-17T12:00:00+00:00")
        assert await cp.apply_grant(_BarnReadMisses(db), target=target, row=row) is False
        assert await db.barns.count_documents({"id": workspace}) == 1
        assert await db.subscriptions.count_documents({}) == 0
    on_mongo(scenario)


# --- at startup: the collections are made only when the database was reached -------------------------------------

@pytest.mark.parametrize("billing_block,ensured", [(True, True), (False, False)])
def test_startup_makes_the_collections_only_when_the_billing_block_reached_the_database(
        monkeypatch, billing_block, ensured):
    """The independent review of PR D: with no database reachable, the startup step waited out one more server
    selection (about 30s) on top of the seven tests/README.md counts. It runs only when the billing block before it,
    which writes two of the same collections, reached the database; each transaction makes them in any case."""
    from core import lifespan, runtime_state
    monkeypatch.setattr(runtime_state, "_index_blocks", dict(runtime_state._index_blocks))
    runtime_state.mark_index_block("stripe_id_uniqueness", billing_block)
    calls = []

    async def ensure_collections(db):
        calls.append(db)
    monkeypatch.setattr(cp, "ensure_collections", ensure_collections)
    asyncio.run(lifespan.ensure_comp_collections("the database"))
    assert calls == (["the database"] if ensured else [])
