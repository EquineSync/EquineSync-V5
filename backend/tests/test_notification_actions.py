"""FF-29-R001: All / Unread / Action needed use an independent read marker
and domain action state.

Real MongoDB, private database, through the notifications router. Action
needed is read from each record's own domain when the list is read: a read
notification whose record still waits stays in Action needed, an unread one
whose record is settled leaves it, and a type with no resolver never appears.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

import notifications as N
from core import notification_actions as actions
from core.mongo import mongo_client_kwargs

OWNER = {"id": "own1", "role": "horse_owner", "barn_id": "barn-a"}
STAFF = {"id": "staff1", "role": "barn_manager", "barn_id": "barn-a"}
TRAINER = {"id": "tr1", "role": "trainer", "barn_id": "barn-a"}
OPERATOR = {"id": "op1", "role": "admin", "barn_id": "barn-a", "platform_role": "super_admin"}


def note(nid, user, event_type, event_id, read=False, created="2026-11-01T08:00:00+00:00", **extra):
    return {"id": nid, "user_id": user["id"], "event_type": event_type, "event_id": event_id, "summary": nid,
            "read_at": "2026-11-01T09:00:00+00:00" if read else None, "created_at": created, **extra}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_notification_actions_" + uuid.uuid4().hex]
            acting = {"user": OWNER}
            try:
                app = FastAPI()
                app.include_router(N.build_router(db, lambda: acting["user"], include_sms_webhooks=False), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    def as_(user):
                        acting["user"] = user
                        return api
                    await scenario(db, as_)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def ids(api, view):
    r = await api.get(f"/api/notifications?view={view}")
    assert r.status_code == 200, r.text
    return [n["id"] for n in r.json()["items"]]


def test_a_document_request_needs_action_until_fulfilled_read_or_not(on_mongo):
    async def scenario(db, as_):
        await db.horses.insert_one({"id": "h1", "barn_id": "barn-a", "name": "Halo", "owner_id": "own1"})
        await db.horse_document_requests.insert_many([
            {"id": "req-open", "horse_id": "h1", "status": "open"},
            {"id": "req-done", "horse_id": "h1", "status": "fulfilled"}])
        await db.notifications.insert_many([
            note("n-open-read", OWNER, "document.requested", "req-open", read=True),
            note("n-done-unread", OWNER, "document.requested", "req-done"),
            note("n-plain", OWNER, "owner_request.updated", "x")])
        api = as_(OWNER)
        assert await ids(api, "action") == ["n-open-read"]               # read, but the request still waits
        assert sorted(await ids(api, "unread")) == ["n-done-unread", "n-plain"]
        listed = {n["id"]: n for n in (await api.get("/api/notifications")).json()["items"]}
        assert listed["n-open-read"]["action_needed"] is True and listed["n-done-unread"]["action_needed"] is False
        assert "action_needed" not in listed["n-plain"]                   # not tracked: never claimed
    on_mongo(scenario)


def test_a_former_owner_is_not_asked_to_upload(on_mongo):
    async def scenario(db, as_):
        await db.horses.insert_one({"id": "h1", "barn_id": "barn-a", "name": "Halo", "owner_id": "someone-else"})
        await db.horse_document_requests.insert_one({"id": "req-open", "horse_id": "h1", "status": "open"})
        await db.notifications.insert_one(note("n1", OWNER, "document.requested", "req-open"))
        assert await ids(as_(OWNER), "action") == []
    on_mongo(scenario)


def test_a_help_request_needs_action_until_someone_takes_it_or_it_is_closed(on_mongo):
    """'Seen' is a separate fact in care help: one recipient's acknowledgement leaves it waiting for everyone."""
    async def scenario(db, as_):
        base = {"recipients": [{"user_id": "staff1"}], "acknowledged_at": None, "responsibility": None, "closure": None}
        await db.care_help_requests.insert_many([
            {**base, "_id": "c1", "id": "c1"},
            {**base, "_id": "c2", "id": "c2", "acknowledged_at": "2026-11-01T08:05:00+00:00", "acknowledged_by": {"user_id": "staff2"}},
            {**base, "_id": "c3", "id": "c3", "responsibility": {"user_id": "staff2"}},
            {**base, "_id": "c4", "id": "c4", "closure": {"kind": "resolved"}},
            {**base, "_id": "c5", "id": "c5", "recipients": [{"user_id": "someone-else"}]}])
        await db.notifications.insert_many([note(f"n-{c}", STAFF, "care.help_requested", c) for c in ("c1", "c2", "c3", "c4", "c5")])
        assert sorted(await ids(as_(STAFF), "action")) == ["n-c1", "n-c2"]
    on_mongo(scenario)


def test_expired_credits_to_return_need_action_while_due(on_mongo):
    async def scenario(db, as_):
        await db.trainer_package_purchases.insert_one({"id": "p1", "trainer_user_id": "tr1", "refund_due": [
            {"id": "e-due", "state": "due", "refund_form": "cash"}, {"id": "e-done", "state": "refunded", "refund_form": "cash"},
            {"id": "e-credit", "state": "due", "refund_form": "account_credit"}]})
        await db.notifications.insert_many([note(f"n-{e}", TRAINER, "trainer_package.expiry_refund_due", f"e-{e}")
                                            for e in ("due", "done", "credit")])
        # Account-credit returns cannot be confirmed yet, so they are not claimed as actionable.
        assert await ids(as_(TRAINER), "action") == ["n-due"]
    on_mongo(scenario)


def test_an_overdue_review_needs_action_only_for_a_current_operator(on_mongo):
    async def scenario(db, as_):
        await db.break_glass_grants.insert_many([{"id": "g1", "review_status": "pending"},
                                                 {"id": "g2", "review_status": "reviewed"}])
        await db.notifications.insert_many([note("n-g1", OPERATOR, "break_glass_review_overdue", "g1"),
                                            note("n-g2", OPERATOR, "break_glass_review_overdue", "g2")])
        assert await ids(as_(OPERATOR), "action") == ["n-g1"]
        assert await ids(as_({**OPERATOR, "platform_role": None}), "action") == []   # demoted since
    on_mongo(scenario)


def test_each_handover_notice_waits_on_its_own_horse_for_its_current_owner(on_mongo):
    """One notice per horse, all sharing the succession id; a sale ends the request."""
    async def scenario(db, as_):
        await db.horses.insert_many([{"id": "halo", "barn_id": "barn-a", "owner_id": "own1"},
                                     {"id": "comet", "barn_id": "barn-a", "owner_id": "own1"},
                                     {"id": "sold", "barn_id": "barn-a", "owner_id": "buyer"},
                                     {"id": "theirs", "barn_id": "barn-a", "owner_id": "own2"}])
        await db.provider_succession_requests.insert_many([
            {"id": "r1", "succession_id": "s1", "horse_id": "halo", "owner_user_id": "own1", "status": "accepted"},
            {"id": "r2", "succession_id": "s1", "horse_id": "comet", "owner_user_id": "own1", "status": "pending"},
            {"id": "r3", "succession_id": "s1", "horse_id": "sold", "owner_user_id": "own1", "status": "pending"},
            {"id": "r4", "succession_id": "s1", "horse_id": "theirs", "owner_user_id": "own2", "status": "pending"}])
        await db.notifications.insert_many([
            note(f"n-{h}", OWNER, "provider_succession.requested", "s1", subject_horse_ids=[h]) for h in ("halo", "comet", "sold")])
        # Halo was decided, the sold horse is no longer theirs, another owner's request does not count.
        assert await ids(as_(OWNER), "action") == ["n-comet"]
    on_mongo(scenario)


def test_a_cancelled_document_request_needs_nothing_and_a_reopened_one_waits_again(on_mongo):
    async def scenario(db, as_):
        await db.horses.insert_one({"id": "h1", "barn_id": "barn-a", "name": "Halo", "owner_id": "own1"})
        await db.horse_document_requests.insert_one({"id": "req", "horse_id": "h1", "status": "cancelled"})
        await db.notifications.insert_one(note("n1", OWNER, "document.requested", "req"))
        api = as_(OWNER)
        assert await ids(api, "action") == []
        await db.horse_document_requests.update_one({"id": "req"}, {"$set": {"status": "open"}})   # a declined upload reopens it
        assert await ids(api, "action") == ["n1"]
    on_mongo(scenario)


def test_unread_only_with_the_action_view_lists_unread_items_that_still_wait(on_mongo):
    async def scenario(db, as_):
        await db.horses.insert_one({"id": "h1", "barn_id": "barn-a", "name": "Halo", "owner_id": "own1"})
        await db.horse_document_requests.insert_many([{"id": "a", "horse_id": "h1", "status": "open"},
                                                      {"id": "b", "horse_id": "h1", "status": "open"}])
        await db.notifications.insert_many([note("n-read", OWNER, "document.requested", "a", read=True),
                                            note("n-unread", OWNER, "document.requested", "b")])
        r = await as_(OWNER).get("/api/notifications?view=action&unread_only=true")
        assert [n["id"] for n in r.json()["items"]] == ["n-unread"]
    on_mongo(scenario)


def test_only_the_readers_own_notifications_and_an_unknown_view_is_refused(on_mongo):
    async def scenario(db, as_):
        await db.horses.insert_one({"id": "h1", "barn_id": "barn-a", "name": "Halo", "owner_id": "own1"})
        await db.horse_document_requests.insert_one({"id": "req-open", "horse_id": "h1", "status": "open"})
        await db.notifications.insert_one(note("theirs", STAFF, "document.requested", "req-open"))
        api = as_(OWNER)
        assert await ids(api, "action") == [] and await ids(api, "all") == []
        assert (await api.get("/api/notifications?view=everything")).status_code == 422
    on_mongo(scenario)


def test_an_unreadable_record_never_claims_an_action(on_mongo, monkeypatch):
    async def broken(db, n, user):
        raise RuntimeError("store unavailable")
    monkeypatch.setitem(actions.RESOLVERS, "document.requested", broken)

    async def scenario(db, as_):
        await db.notifications.insert_one(note("n1", OWNER, "document.requested", "req"))
        api = as_(OWNER)
        assert await ids(api, "action") == []
        [item] = (await api.get("/api/notifications")).json()["items"]
        assert item["action_needed"] is False
    on_mongo(scenario)


class _Counting:
    """Counts every read the resolvers make, through db[name] or db.name."""
    def __init__(self, db):
        self._db, self.calls = db, 0

    def __getitem__(self, name):
        return _CountedCollection(self, self._db[name])

    def __getattr__(self, name):
        return _CountedCollection(self, getattr(self._db, name))


class _CountedCollection:
    def __init__(self, counter, collection):
        self._counter, self._collection = counter, collection

    def find(self, *args, **kwargs):
        self._counter.calls += 1
        return self._collection.find(*args, **kwargs)

    def find_one(self, *args, **kwargs):
        self._counter.calls += 1
        return self._collection.find_one(*args, **kwargs)


def test_two_hundred_notifications_cost_at_most_two_reads_per_type(on_mongo):
    """Opening Action needed reads each type's records in one batch, not one by one."""
    reader = {"id": "own1", "role": "horse_owner", "barn_id": "barn-a", "platform_role": "super_admin"}

    async def scenario(db, as_):
        await db.horses.insert_many([{"id": f"h{i}", "barn_id": "barn-a", "owner_id": "own1"} for i in range(40)])
        notes = []
        for i in range(40):
            waiting = i % 2 == 0
            await db.horse_document_requests.insert_one({"id": f"doc{i}", "horse_id": f"h{i}", "status": "open" if waiting else "fulfilled"})
            await db.care_help_requests.insert_one({"_id": f"help{i}", "id": f"help{i}", "recipients": [{"user_id": "own1"}],
                                                    "responsibility": None if waiting else {"user_id": "x"}, "closure": None})
            await db.trainer_package_purchases.insert_one({"id": f"p{i}", "trainer_user_id": "own1", "refund_due": [
                {"id": f"due{i}", "state": "due" if waiting else "refunded", "refund_form": "cash"}]})
            await db.break_glass_grants.insert_one({"id": f"g{i}", "review_status": "pending" if waiting else "reviewed"})
            await db.provider_succession_requests.insert_one({"id": f"r{i}", "succession_id": "s1", "horse_id": f"h{i}",
                                                              "owner_user_id": "own1", "status": "pending" if waiting else "accepted"})
            await db.provider_succession_requests.insert_one({"id": f"u{i}", "succession_id": "s2", "horse_id": f"h{i}",
                                                              "owner_user_id": "own1", "successor_user_id": None,
                                                              "status": "pending" if waiting else "withdrawn"})
            await db.delegations.insert_one({"id": f"dlg{i}", "to_user_id": "own1", "status": "pending" if waiting else "active",
                                             "ends_at": "9999-01-01T00:00:00+00:00"})
            notes += [note(f"n-doc{i}", reader, "document.requested", f"doc{i}"),
                      note(f"n-help{i}", reader, "care.help_requested", f"help{i}"),
                      note(f"n-due{i}", reader, "trainer_package.expiry_refund_due", f"due{i}"),
                      note(f"n-g{i}", reader, "break_glass_review_overdue", f"g{i}"),
                      note(f"n-s{i}", reader, "provider_succession.requested", "s1", subject_horse_ids=[f"h{i}"]),
                      note(f"n-u{i}", reader, "provider_succession.name_requested", "s2", subject_horse_ids=[f"h{i}"]),
                      note(f"n-dlg{i}", reader, "delegation.offered", f"dlg{i}")]   # FF-04-R004 PR 2
        counted = _Counting(db)
        import os
        before = os.environ.get("PROVIDER_FEATURES")
        before_identity = os.environ.get("IDENTITY_FEATURES")
        os.environ["PROVIDER_FEATURES"] = "succession,succession_naming"   # naming asks only while it's on
        os.environ["IDENTITY_FEATURES"] = "delegation_acceptance"          # offers wait for an answer only while it's on
        try:
            annotated = await actions.annotate(counted, notes, reader)
        finally:
            if before is None:
                os.environ.pop("PROVIDER_FEATURES", None)
            else:
                os.environ["PROVIDER_FEATURES"] = before
            if before_identity is None:
                os.environ.pop("IDENTITY_FEATURES", None)
            else:
                os.environ["IDENTITY_FEATURES"] = before_identity
        assert counted.calls <= 2 * len(actions.TRACKED)
        needed = {n["id"] for n in annotated if n["action_needed"]}
        assert len(needed) == 140 and all(int("".join(c for c in nid.split("-")[1] if c.isdigit())) % 2 == 0 for nid in needed)
    on_mongo(scenario)


def test_a_big_handover_costs_a_guardian_reads_only_for_the_horse_on_their_notice(on_mongo):
    """Everyone's rows share the handover's id: one notice mustn't pay for every owner's horses."""
    reader = {"id": "gdn1", "role": "parent", "barn_id": "barn-a"}

    async def scenario(db, as_):
        await db.horses.insert_many([{"id": f"h{i}", "barn_id": "barn-a", "owner_id": f"own{i}"} for i in range(150)])
        await db.provider_succession_requests.insert_many([
            {"id": f"r{i}", "succession_id": "s1", "horse_id": f"h{i}", "owner_user_id": f"own{i}", "status": "pending"}
            for i in range(150)])
        counted = _Counting(db)
        annotated = await actions.annotate(counted, [note("n", reader, "provider_succession.requested", "s1", subject_horse_ids=["h3"])], reader)
        assert counted.calls <= 20 and annotated[0]["action_needed"] is False   # one horse's checks, not 150
    on_mongo(scenario)


def test_a_successor_who_co_owns_isnt_told_to_act_on_their_own_handover(on_mongo):
    reader = {"id": "own1", "role": "veterinarian", "barn_id": "barn-a"}

    async def scenario(db, as_):
        await db.horses.insert_one({"id": "h1", "barn_id": "barn-a", "owner_id": "own2", "secondary_owner_ids": ["own1"]})
        await db.provider_succession_requests.insert_one({"id": "r1", "succession_id": "s1", "horse_id": "h1", "owner_user_id": "own2",
                                                          "successor_user_id": "own1", "status": "pending"})
        annotated = await actions.annotate(db, [note("n", reader, "provider_succession.requested", "s1", subject_horse_ids=["h1"])], reader)
        assert annotated[0]["action_needed"] is False
    on_mongo(scenario)


def test_the_bells_read_of_a_handover_asks_only_for_the_horses_on_its_notices(on_mongo):
    """Every owner's rows share the handover's id, and calls alone can't show what one call loads."""
    async def scenario(db, as_):
        await db.horses.insert_many([{"id": f"h{i}", "barn_id": "barn-a", "owner_id": "own1"} for i in range(3)])
        await db.provider_succession_requests.insert_many([
            {"id": f"r{i}", "succession_id": "s1", "horse_id": f"h{i}", "owner_user_id": "own1", "status": "pending", "note": "typed"}
            for i in range(3)])
        queries = []

        class Spy:
            def __getitem__(self, name):
                collection = db[name]
                if name != "provider_succession_requests":
                    return collection
                def find(query, projection=None):
                    queries.append((query, projection))
                    return collection.find(query, projection)
                return type("Requests", (), {"find": staticmethod(find)})

            def __getattr__(self, name):
                return getattr(db, name)
        await actions.annotate(Spy(), [note("n", OWNER, "provider_succession.requested", "s1", subject_horse_ids=["h1"])], OWNER)
        (query, projection), = queries
        assert query["horse_id"] == {"$in": ["h1"]} and query["status"] == {"$in": ["pending", "accepting"]}
        assert projection["note"] == 0
        queries.clear()
        await actions.annotate(Spy(), [note("n", OWNER, "provider_succession.requested", "s1")], OWNER)
        assert "horse_id" not in queries[0][0]                  # an older notice names no horse
    on_mongo(scenario)


def test_a_sale_ends_the_wait_for_a_co_owner_who_stays(on_mongo):
    """The owner who was asked must still own the horse, as decide() requires."""
    async def scenario(db, as_):
        await db.horses.insert_one({"id": "h1", "barn_id": "barn-a", "owner_id": "own1"})   # own2, who was asked, sold
        await db.provider_succession_requests.insert_one({"id": "r1", "succession_id": "s1", "horse_id": "h1", "owner_user_id": "own2", "status": "pending"})
        annotated = await actions.annotate(db, [note("n", OWNER, "provider_succession.requested", "s1", subject_horse_ids=["h1"])], OWNER)
        assert annotated[0]["action_needed"] is False
    on_mongo(scenario)


def test_a_handover_with_more_horses_than_any_cap_answers_for_every_one(on_mongo):
    """All horses in a handover share its id: one batch must read every row, not the first hundred."""
    async def scenario(db, as_):
        await db.horses.insert_many([{"id": f"h{i}", "barn_id": "barn-a", "owner_id": "own1"} for i in range(150)])
        await db.provider_succession_requests.insert_many([
            {"id": f"r{i}", "succession_id": "s1", "horse_id": f"h{i}", "owner_user_id": "own1", "status": "pending"}
            for i in range(150)])
        notes = [note(f"n{i}", OWNER, "provider_succession.requested", "s1", subject_horse_ids=[f"h{i}"]) for i in range(150)]
        annotated = await actions.annotate(db, notes, OWNER)
        assert sum(1 for n in annotated if n["action_needed"]) == 150
    on_mongo(scenario)


def test_duplicate_event_ids_each_get_their_own_answer(on_mongo):
    async def scenario(db, as_):
        await db.horses.insert_one({"id": "h1", "barn_id": "barn-a", "owner_id": "own1"})
        await db.horse_document_requests.insert_one({"id": "req", "horse_id": "h1", "status": "open"})
        notes = [note("a", OWNER, "document.requested", "req"), note("b", OWNER, "document.requested", "req"),
                 {**note("c", OWNER, "document.requested", "req"), "id": None}]
        annotated = await actions.annotate(db, notes, OWNER)
        assert [n["action_needed"] for n in annotated] == [True, True, False]   # no id: cannot be answered for
    on_mongo(scenario)
