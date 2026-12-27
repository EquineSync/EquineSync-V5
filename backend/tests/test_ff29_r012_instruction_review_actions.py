"""FF-29-R012 PR 1 (`instruction_review_actions`, dormant behind ``COMMS_FEATURES=instruction_review_actions``): a care
instruction review notice needs action while the reader's own need for the change it names is open.

Care (FF-08-R005, behind ``CARE_INSTRUCTION_REVIEWS_ENABLED``) sends ``care_instruction_review.review_needed`` to each
worker with a new need and ``care_instruction_review.urgent_change`` to management; both carry the change's id as
``event_id``. The need is Care's row in ``care_instruction_reviews`` for that change and worker. Nothing here writes to
Care's records.

Real MongoDB, private database, through the notifications router, as in test_notification_actions.py.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

import notifications as N
from core import notification_actions as actions
from core.mongo import mongo_client_kwargs

GROOM = {"id": "groom_a", "role": "groom", "barn_id": "barn-a"}
OTHER = {"id": "groom_b", "role": "groom", "barn_id": "barn-a"}
MANAGER = {"id": "mgr_a", "role": "barn_manager", "barn_id": "barn-a"}
REVIEW_NEEDED = "care_instruction_review.review_needed"
URGENT = "care_instruction_review.urgent_change"


def note(nid, user, event_type, change_id, read=False):
    return {"id": nid, "user_id": user["id"], "event_type": event_type, "event_id": change_id, "summary": nid,
            "category": "care_instruction_review", "barn_id": "barn-a", "subject_horse_ids": ["h1"],
            "read_at": "2026-12-01T09:00:00+00:00" if read else None, "created_at": "2026-12-01T08:00:00+00:00"}


def need(worker, change_id, version, status):
    return {"id": f"cir_{change_id}_{worker['id']}", "horse_id": "h1", "barn_id": "barn-a", "worker_id": worker["id"],
            "version": version, "change_id": change_id, "status": status, "urgent": False, "urgent_carried": False,
            "opened_at": "2026-12-01T08:00:00+00:00", "closed_at": None, "reviewed_at": None}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "instruction_review_actions")
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "true")


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_ff29_r012_" + uuid.uuid4().hex]
            acting = {"user": GROOM}
            try:
                await db.horses.insert_one({"id": "h1", "barn_id": "barn-a", "name": "Comet"})   # the needs' horse, here
                await db.users.insert_many([{"id": u["id"], "role": u["role"], "barn_id": u["barn_id"],   # current staff
                                             "account_status": "active", "role_status": "active"}
                                            for u in (GROOM, OTHER, MANAGER)])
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


async def listed(api, view="all"):
    r = await api.get(f"/api/notifications?view={view}")
    assert r.status_code == 200, r.text
    return r.json()["items"]


async def waiting(api):
    return [n["id"] for n in await listed(api, "action")]


def test_a_review_notice_waits_while_the_readers_need_is_open_read_or_not(on, on_mongo):
    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_one(need(GROOM, "cic_1", 1, "open"))
        await db.notifications.insert_one(note("n1", GROOM, REVIEW_NEEDED, "cic_1", read=True))
        api = as_(GROOM)
        assert await waiting(api) == ["n1"]
        [item] = await listed(api)
        assert item["action_needed"] is True
    on_mongo(scenario)


def test_v2_supersedes_v1_so_only_the_newer_notice_waits(on, on_mongo):
    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_many([need(GROOM, "cic_1", 1, "superseded"), need(GROOM, "cic_2", 2, "open")])
        await db.notifications.insert_many([note("n1", GROOM, REVIEW_NEEDED, "cic_1"), note("n2", GROOM, REVIEW_NEEDED, "cic_2")])
        assert await waiting(as_(GROOM)) == ["n2"]
    on_mongo(scenario)


def test_a_reviewed_or_unassigned_need_waits_no_longer_and_a_reopened_one_waits_again(on, on_mongo):
    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_many([need(GROOM, "cic_1", 1, "reviewed"), need(GROOM, "cic_2", 1, "unassigned")])
        await db.notifications.insert_many([note("n1", GROOM, REVIEW_NEEDED, "cic_1"), note("n2", GROOM, REVIEW_NEEDED, "cic_2")])
        api = as_(GROOM)
        assert await waiting(api) == []
        await db.care_instruction_reviews.update_one({"change_id": "cic_2"}, {"$set": {"status": "open"}})   # back on the horse
        assert await waiting(api) == ["n2"]
    on_mongo(scenario)


def test_only_the_readers_own_need_counts(on, on_mongo):
    async def scenario(db, as_):
        # Someone else's open need for the same change doesn't make the reader's notice wait.
        await db.care_instruction_reviews.insert_many([need(OTHER, "cic_1", 1, "open"), need(GROOM, "cic_1", 1, "reviewed")])
        await db.notifications.insert_many([note("n1", GROOM, REVIEW_NEEDED, "cic_1"), note("n2", OTHER, REVIEW_NEEDED, "cic_1")])
        assert await waiting(as_(GROOM)) == []
        assert await waiting(as_(OTHER)) == ["n2"]
    on_mongo(scenario)


def test_the_urgent_notice_to_management_is_information_only(on, on_mongo):
    """A manager who also works the horse is asked by their own review notice; the urgent notice never waits, in any
    view, so whether it waits can't depend on which other notices are on the page or read."""
    async def scenario(db, as_):
        await db.notifications.insert_many([note("u1", MANAGER, URGENT, "cic_1"), note("u2", MANAGER, URGENT, "cic_2")])
        await db.care_instruction_reviews.insert_one(need(MANAGER, "cic_2", 2, "open"))   # a manager who works the horse
        api = as_(MANAGER)
        assert await waiting(api) == []
        for view in ("all", "unread"):
            for item in await listed(api, view):
                assert "action_needed" not in item
        assert URGENT not in actions.tracked()
    on_mongo(scenario)


def test_with_cares_reviews_off_nothing_waits(on, on_mongo, monkeypatch):
    """There is no review page to act on."""
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "false")

    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_one(need(GROOM, "cic_1", 1, "open"))
        await db.notifications.insert_one(note("n1", GROOM, REVIEW_NEEDED, "cic_1"))
        api = as_(GROOM)
        assert await waiting(api) == []
        [item] = await listed(api)
        assert item["action_needed"] is False
    on_mongo(scenario)


@pytest.mark.parametrize("features", ["", "message_corrections,opened_state"])
def test_switched_off_the_notices_are_not_tracked_and_nothing_changes(on_mongo, monkeypatch, features):
    monkeypatch.setenv("COMMS_FEATURES", features)
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "true")

    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_one(need(GROOM, "cic_1", 1, "open"))
        await db.notifications.insert_many([note("n1", GROOM, REVIEW_NEEDED, "cic_1"), note("u1", GROOM, URGENT, "cic_1")])
        api = as_(GROOM)
        assert await waiting(api) == []
        for item in await listed(api):
            assert "action_needed" not in item   # untracked, exactly as before
        assert REVIEW_NEEDED not in actions.tracked() and URGENT not in actions.tracked()
    on_mongo(scenario)


def test_the_switch_is_read_when_the_list_is_read(on_mongo, monkeypatch):
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "true")
    monkeypatch.setenv("COMMS_FEATURES", "")

    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_one(need(GROOM, "cic_1", 1, "open"))
        await db.notifications.insert_one(note("n1", GROOM, REVIEW_NEEDED, "cic_1"))
        api = as_(GROOM)
        assert await waiting(api) == []
        monkeypatch.setenv("COMMS_FEATURES", "instruction_review_actions")
        assert await waiting(api) == ["n1"]
    on_mongo(scenario)


def test_a_page_of_notices_costs_one_read_each_of_needs_horses_and_the_readers_place(on, on_mongo):
    async def scenario(db, as_):
        notes = []
        for i in range(60):
            await db.care_instruction_reviews.insert_one(need(GROOM, f"cic_{i}", i, "open" if i % 3 == 0 else "reviewed"))
            notes.append(note(f"n{i}", GROOM, REVIEW_NEEDED if i % 2 else URGENT, f"cic_{i}"))
        reads = {}

        class Counting:
            def __getitem__(self, name):
                collection = db[name]

                class Counted:
                    def find(self, *args, **kwargs):
                        reads[name] = reads.get(name, 0) + 1
                        return collection.find(*args, **kwargs)
                return Counted()

            def __getattr__(self, name):
                return self[name]
        annotated = await actions.annotate(Counting(), notes, GROOM)
        # One read of the needs, one of their horses, and the reader's staff check once for their one barn.
        assert reads == {"care_instruction_reviews": 1, "horses": 1, "users": 1}
        assert {n["id"] for n in annotated if n.get("action_needed")} == {f"n{i}" for i in range(60) if i % 3 == 0 and i % 2}
    on_mongo(scenario)


def test_an_unreadable_need_never_claims_an_action(on, on_mongo, monkeypatch):
    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_one(need(GROOM, "cic_1", 1, "open"))   # it would wait if read
        await db.notifications.insert_one(note("n1", GROOM, REVIEW_NEEDED, "cic_1"))

        async def broken(*args, **kwargs):
            raise RuntimeError("store unavailable")
        monkeypatch.setitem(actions.SWITCHED_RESOLVERS, REVIEW_NEEDED, broken)
        api = as_(GROOM)
        assert await waiting(api) == []
        [item] = await listed(api)
        assert item["action_needed"] is False
    on_mongo(scenario)



def test_a_need_left_in_an_earlier_barn_or_stay_never_waits(on, on_mongo):
    """Care closes such a need only when that worker next reads that barn's list; until then it is still stored open,
    and the review page of the barn the reader is in won't list it."""
    async def scenario(db, as_):
        await db.horses.insert_many([{"id": "h_moved", "barn_id": "barn-b"},
                                     {"id": "h_back", "barn_id": "barn-a", "moved_at": "2026-12-05T00:00:00+00:00"}])
        await db.care_instruction_reviews.insert_many([
            {**need(GROOM, "cic_m", 1, "open"), "horse_id": "h_moved"},     # the horse has gone to barn-b
            {**need(GROOM, "cic_b", 1, "open"), "horse_id": "h_back"},      # opened before it came back to barn-a
            {**need(GROOM, "cic_gone", 1, "open"), "horse_id": "h_none"},   # no such horse
            {**need(GROOM, "cic_ok", 2, "open"), "horse_id": "h_back", "opened_at": "2026-12-06T00:00:00+00:00"}])
        await db.notifications.insert_many([note(f"n_{c}", GROOM, REVIEW_NEEDED, f"cic_{c}") for c in ("m", "b", "gone", "ok")])
        assert await waiting(as_(GROOM)) == ["n_ok"]
    on_mongo(scenario)


def test_a_manager_sent_both_notices_for_one_change_sees_it_once_in_every_view(on, on_mongo):
    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_one(need(MANAGER, "cic_1", 1, "open"))
        await db.notifications.insert_many([note("r1", MANAGER, REVIEW_NEEDED, "cic_1", read=True),
                                            note("u1", MANAGER, URGENT, "cic_1")])
        api = as_(MANAGER)
        assert await waiting(api) == ["r1"]
        [unread] = await listed(api, "unread")   # the review notice is read: the urgent one still doesn't wait
        assert unread["id"] == "u1" and "action_needed" not in unread
    on_mongo(scenario)


def test_a_need_the_reader_can_no_longer_review_never_waits(on, on_mongo):
    """Care closes these only when the barn's list is next read: a horse whose owner removed the reader from it, and a
    barn the reader is no longer staff of."""
    async def scenario(db, as_):
        await db.horses.insert_many([{"id": "h_fenced", "barn_id": "barn-a", "removed_custodian_user_ids": ["groom_a"]},
                                     {"id": "h_owned", "barn_id": "barn-a", "owner_id": "groom_a",
                                      "removed_custodian_user_ids": ["groom_a"]},   # an owner is never fenced
                                     {"id": "h_c", "barn_id": "barn-c"}])
        await db.care_instruction_reviews.insert_many([
            {**need(GROOM, "cic_f", 1, "open"), "horse_id": "h_fenced"},
            {**need(GROOM, "cic_o", 1, "open"), "horse_id": "h_owned"},
            {**need(GROOM, "cic_c", 1, "open"), "horse_id": "h_c", "barn_id": "barn-c"},   # not their barn (any more)
            need(GROOM, "cic_ok", 1, "open")])
        await db.notifications.insert_many([note(f"n_{c}", GROOM, REVIEW_NEEDED, f"cic_{c}") for c in ("f", "o", "c", "ok")])
        assert sorted(await waiting(as_(GROOM))) == ["n_o", "n_ok"]
        await db.users.update_one({"id": "groom_a"}, {"$set": {"account_status": "suspended"}})
        assert await waiting(as_(GROOM)) == []   # no longer current staff anywhere
    on_mongo(scenario)


def test_a_second_barn_need_waits_whichever_barn_the_reader_is_in(on, on_mongo):
    """The bell opens a notice from another barn by switching into it, where the review page lists the need."""
    async def scenario(db, as_):
        await db.horses.insert_one({"id": "h_b", "barn_id": "barn-b"})
        await db.account_memberships.insert_one({"user_id": "groom_a", "barn_id": "barn-b", "account_type": "facility",
                                                 "membership_status": "active", "role": "groom", "role_status": "active"})
        await db.care_instruction_reviews.insert_one({**need(GROOM, "cic_b", 1, "open"), "horse_id": "h_b", "barn_id": "barn-b"})
        await db.notifications.insert_one(note("n_b", GROOM, REVIEW_NEEDED, "cic_b"))
        assert await waiting(as_(GROOM)) == ["n_b"]                          # in barn-a, their home
        assert await waiting(as_({**GROOM, "barn_id": "barn-b"})) == ["n_b"]  # switched into barn-b
    on_mongo(scenario)


def test_a_member_who_is_not_staff_in_the_needs_barn_is_not_asked(on, on_mongo):
    """Care's review page is for staff; a membership there as an owner, say, gives nothing to review."""
    async def scenario(db, as_):
        await db.horses.insert_one({"id": "h_b", "barn_id": "barn-b"})
        await db.account_memberships.insert_one({"user_id": "groom_a", "barn_id": "barn-b", "account_type": "facility",
                                                 "membership_status": "active", "role": "horse_owner", "role_status": "active"})
        await db.care_instruction_reviews.insert_one({**need(GROOM, "cic_b", 1, "open"), "horse_id": "h_b", "barn_id": "barn-b"})
        await db.notifications.insert_one(note("n_b", GROOM, REVIEW_NEEDED, "cic_b"))
        assert await waiting(as_(GROOM)) == []
        await db.users.update_one({"id": "groom_a"}, {"$set": {"role": "horse_owner"}})   # and at home
        await db.care_instruction_reviews.insert_one(need(GROOM, "cic_a", 1, "open"))
        await db.notifications.insert_one(note("n_a", GROOM, REVIEW_NEEDED, "cic_a"))
        assert await waiting(as_({**GROOM, "role": "horse_owner"})) == []
    on_mongo(scenario)


class _ReadsOnly:
    """A database that answers reads of its collections and refuses anything else, by item or by attribute (a helper,
    a getattr). Anything on the database that is not a collection (command, drop_collection, get_collection, its own
    aggregate) is refused too. Every refusal is also recorded, so a helper that swallows the error can't hide one.
    Not covered: a cursor's own ``.collection``, which code would have to reach for on purpose."""
    READS = {"find", "find_one", "count_documents", "distinct", "aggregate"}

    def __init__(self, db):
        self._db, self.refused = db, []

    def __getitem__(self, name):
        return _ReadsOnlyCollection(self, self._db[name])

    def __getattr__(self, name):
        from motor.motor_asyncio import AsyncIOMotorCollection
        found = getattr(self._db, name)
        if not isinstance(found, AsyncIOMotorCollection):
            self.refused.append(name)
            raise AssertionError(f"{name} is not a collection to read")
        return _ReadsOnlyCollection(self, found)


class _ReadsOnlyCollection:
    def __init__(self, owner, collection):
        self._owner, self._collection = owner, collection

    def __getitem__(self, name):   # a sub-collection reads and refuses as its parent does
        return _ReadsOnlyCollection(self._owner, self._collection[name])

    def __getattr__(self, name):
        if name not in _ReadsOnly.READS:
            self._owner.refused.append(name)
            raise AssertionError(f"{name} is not a read")
        if name == "aggregate":
            def aggregate(pipeline, *args, **kwargs):
                if any("$out" in stage or "$merge" in stage for stage in pipeline):
                    self._owner.refused.append("aggregate with $out or $merge")
                    raise AssertionError("an aggregate that writes is not a read")
                return self._collection.aggregate(pipeline, *args, **kwargs)
            return aggregate
        return getattr(self._collection, name)


def test_the_review_resolver_only_reads(on, on_mongo):
    """Care's guard test lists this module as one that writes nothing. A write anywhere on the resolver's path,
    helpers included, would be refused here, the batch would answer no, and these notices would not wait."""
    async def scenario(db, as_):
        await db.horses.insert_one({"id": "h_b", "barn_id": "barn-b"})
        await db.account_memberships.insert_one({"user_id": "groom_a", "barn_id": "barn-b", "account_type": "facility",
                                                 "membership_status": "active", "role": "groom", "role_status": "active"})
        await db.care_instruction_reviews.insert_many([need(GROOM, "cic_a", 1, "open"),
                                                       {**need(GROOM, "cic_b", 1, "open"), "horse_id": "h_b", "barn_id": "barn-b"}])
        notes = [note("n_a", GROOM, REVIEW_NEEDED, "cic_a"), note("n_b", GROOM, REVIEW_NEEDED, "cic_b")]
        reads_only = _ReadsOnly(db)
        annotated = await actions.annotate(reads_only, notes, GROOM)
        assert reads_only.refused == []
        assert [n["action_needed"] for n in annotated] == [True, True]   # home barn and a second barn, read only
    on_mongo(scenario)


def test_the_read_only_check_records_a_refusal_however_it_is_reached(on_mongo):
    """Review 7: the check above relies on every non-read being recorded, also when a helper swallows the error."""
    async def scenario(db, as_):
        reads_only = _ReadsOnly(db)
        attempts = [
            ("insert_one", lambda: reads_only.horses.insert_one({"id": "h_x"})),
            ("delete_many", lambda: reads_only["horses"].delete_many({})),
            ("aggregate with $out or $merge", lambda: reads_only.horses.aggregate([{"$merge": "elsewhere"}])),
            ("command", lambda: reads_only.command({"delete": "horses", "deletes": [{"q": {}, "limit": 0}]})),
            ("drop_collection", lambda: reads_only.drop_collection("horses")),
            ("create_collection", lambda: reads_only.create_collection("made")),
            ("get_collection", lambda: reads_only.get_collection("horses").delete_many({})),
            ("aggregate", lambda: reads_only.aggregate([{"$documents": [{}]}, {"$merge": "elsewhere"}])),
            ("insert_one", lambda: reads_only.horses["history"].insert_one({"id": "h_y"})),
        ]
        for expected, attempt in attempts:
            before = len(reads_only.refused)
            try:
                result = attempt()
                if asyncio.iscoroutine(result):
                    await result
            except Exception:  # noqa: BLE001 - a helper that swallows the refusal, as the check must survive
                pass
            assert reads_only.refused[before:] == [expected], expected
        # Reads still answer, by item, by attribute and through a sub-collection.
        assert (await reads_only.horses.find_one({"id": "h1"}, {"_id": 0}))["name"] == "Comet"
        assert await reads_only["horses"].count_documents({}) == 1
        assert await reads_only.horses["history"].count_documents({}) == 0
        assert await db.horses.count_documents({}) == 1 and "made" not in await db.list_collection_names()
    on_mongo(scenario)


def test_a_guardians_copy_never_waits(on, on_mongo):
    """The worker's own notice waits; the copy sent to their guardian has nothing for the guardian to do."""
    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_one(need(GROOM, "cic_1", 1, "open"))
        await db.notifications.insert_one({**note("g1", GROOM, REVIEW_NEEDED, "cic_1"), "guardian_copy_for": "groom_minor"})
        assert await waiting(as_(GROOM)) == []
    on_mongo(scenario)


def test_the_stay_is_counted_as_care_counts_it(on, on_mongo):
    async def scenario(db, as_):
        back = "2026-12-05T00:00:00+00:00"
        await db.horses.insert_many([{"id": "h_back", "barn_id": "barn-a", "moved_at": back},
                                     {"id": "h_merged", "barn_id": "barn-a", "lifecycle_state": "merged"}])
        await db.care_instruction_reviews.insert_many([
            {**need(GROOM, "cic_same", 1, "open"), "horse_id": "h_back", "opened_at": back},   # opened as it arrived
            {**need(GROOM, "cic_none", 1, "open"), "horse_id": "h_back", "opened_at": None},   # a null time: mine() lists it
            {**need(GROOM, "cic_m", 1, "open"), "horse_id": "h_merged"}])                      # design B: still reviewed
        await db.notifications.insert_many([note(f"n_{c}", GROOM, REVIEW_NEEDED, f"cic_{c}") for c in ("same", "none", "m")])
        assert sorted(await waiting(as_(GROOM))) == ["n_m", "n_none", "n_same"]
    on_mongo(scenario)


def test_the_one_notice_helper_follows_the_switch(on_mongo, monkeypatch):
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "true")

    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_one(need(GROOM, "cic_1", 1, "open"))
        n = note("n1", GROOM, REVIEW_NEEDED, "cic_1")
        monkeypatch.setenv("COMMS_FEATURES", "")
        assert await actions.action_needed(db, n, GROOM) is None   # not tracked
        monkeypatch.setenv("COMMS_FEATURES", "instruction_review_actions")
        assert await actions.action_needed(db, n, GROOM) is True
    on_mongo(scenario)

# ---------------- end to end, with Care's own writers, notices and review ----------------
# The care-profile writer runs in the real app (Care records the change, opens the needs and sends the notices); the
# notices are read through the real notifications route; the review runs through Care's router.
from tests.test_care_instruction_reviews import (PROFILE, db, h, review_now, run, task, urgent)  # noqa: E402,F401  (db is a fixture)


@pytest.fixture
def care_on(monkeypatch):
    from core import care_instruction_reviews as cir
    monkeypatch.setenv(cir.ENV, "1")
    monkeypatch.setattr(cir, "_indexed", set())
    monkeypatch.setenv("COMMS_FEATURES", "instruction_review_actions")


def waiting_for(client, uid):
    r = client.get("/api/notifications?view=action", headers=h(uid))
    assert r.status_code == 200, r.text
    return [(n["event_type"], n["event_id"]) for n in r.json()["items"]]


def test_with_cares_own_records_v1_stops_waiting_when_v2_lands_and_reviewing_v2_ends_it(client, care_on, db):
    task(db, "t_a", user="groom_a")
    assert client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}}).status_code == 200
    v1 = db.care_instruction_changes.find_one({"version": 1})["id"]
    assert waiting_for(client, "groom_a") == [(REVIEW_NEEDED, v1)]
    assert client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "4 qt"}}).status_code == 200
    v2 = db.care_instruction_changes.find_one({"version": 2})["id"]
    assert {n["event_id"] for n in db.notifications.find({"user_id": "groom_a", "event_type": REVIEW_NEEDED})} == {v1, v2}
    assert waiting_for(client, "groom_a") == [(REVIEW_NEEDED, v2)]   # V1's need is superseded

    async def review(as_, mdb):
        r = await as_("groom_a", "post", "/api/care/instruction-reviews/horses/h_comet/review", json={"version": 2})
        assert r.status_code == 200, r.text
    run(db, review)
    assert waiting_for(client, "groom_a") == []


def listed_for(client, uid):
    r = client.get("/api/notifications?view=all", headers=h(uid))
    assert r.status_code == 200, r.text
    return {n["event_id"]: n.get("action_needed") for n in r.json()["items"] if n["event_type"] == REVIEW_NEEDED}


def test_with_cares_own_records_a_reviewed_v1_stays_historical_and_only_unreviewed_v2_waits(client, care_on, db):
    """FF-29-AC012: V1 read and acknowledged, then V2 materially changes the required action; Refresh Action needed.
    V1's receipt stays historical, V2's action is present, nothing acknowledges V2 for the reader, and no care
    completion is written. The V1-history check that the Q8 answer (7118317563) makes the condition for switching
    ``instruction_review_actions`` on. Care's records only; no Care file is changed."""
    task(db, "t_a", user="groom_a")
    assert client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}}).status_code == 200
    v1 = db.care_instruction_changes.find_one({"version": 1})["id"]
    review_now(db, "groom_a", 1)
    receipt = db.care_instruction_reviews.find_one({"worker_id": "groom_a", "version": 1}, {"_id": 0})
    assert receipt["status"] == "reviewed" and receipt["reviewed_at"] and len(receipt["review_digest"]) == 64
    assert waiting_for(client, "groom_a") == []

    assert client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "4 qt"}}).status_code == 200
    v2 = db.care_instruction_changes.find_one({"version": 2})["id"]

    # Refresh Action needed: V2's notice waits, and V1's is still listed as information only.
    assert waiting_for(client, "groom_a") == [(REVIEW_NEEDED, v2)]
    assert listed_for(client, "groom_a") == {v1: False, v2: True}
    # V1's receipt is historical: its row is exactly as the review left it, never superseded or reopened by V2.
    assert db.care_instruction_reviews.find_one({"worker_id": "groom_a", "version": 1}, {"_id": 0}) == receipt
    # V2 is not acknowledged for the reader: its need is open and nothing reviewed it.
    fresh = db.care_instruction_reviews.find_one({"worker_id": "groom_a", "version": 2})
    assert (fresh["status"], fresh["reviewed_at"], fresh["review_digest"]) == ("open", None, None)
    assert db.audit_log.count_documents({"action": "care.instruction_review.reviewed"}) == 1
    # No care completion is written for the reader, and the task stays as it was.
    assert db.task_completions.count_documents({}) == 0
    assert db.tasks.find_one({"id": "t_a"})["status"] == "scheduled"

    async def mine(as_, mdb):
        r = await as_("groom_a", "get", "/api/care/instruction-reviews/mine")
        assert r.status_code == 200, r.text
        return r.json()["items"]
    [item] = run(db, mine)
    # Care's own list asks for V2, and shows only the change since the reader's V1 review.
    assert (item["version"], [c["version"] for c in item["changes"]]) == (2, [2])


def test_with_cares_own_records_an_urgent_change_waits_for_the_worker_and_not_the_manager_told_of_it(client, care_on, db):
    task(db, "t_a", user="groom_a")
    urgent(client, user="admin_cir")
    change = db.care_instruction_changes.find_one({"version": 1})["id"]
    assert db.notifications.count_documents({"user_id": "mgr_cir", "event_type": URGENT, "event_id": change}) == 1
    assert waiting_for(client, "groom_a") == [(REVIEW_NEEDED, change)]
    assert waiting_for(client, "mgr_cir") == []   # told, but no need of their own


def test_with_cares_own_records_a_manager_who_works_the_horse_sees_one_entry(client, care_on, db):
    task(db, "t_m", user="mgr_cir")
    urgent(client, user="admin_cir")
    change = db.care_instruction_changes.find_one({"version": 1})["id"]
    assert {n["event_type"] for n in db.notifications.find({"user_id": "mgr_cir", "event_id": change})} == {REVIEW_NEEDED, URGENT}
    assert waiting_for(client, "mgr_cir") == [(REVIEW_NEEDED, change)]


def test_with_cares_own_records_a_moved_horses_old_need_never_waits(client, care_on, db):
    task(db, "t_a", user="groom_a")
    urgent(client)
    db.barns.insert_one({"id": "barn_cir2", "name": "Other Barn", "status": "active"})
    db.horses.update_one({"id": "h_comet"}, {"$set": {"barn_id": "barn_cir2"}})
    assert db.care_instruction_reviews.find_one({"worker_id": "groom_a"})["status"] == "open"   # still stored open
    assert waiting_for(client, "groom_a") == []


def test_with_cares_own_records_a_worker_moved_off_stops_waiting_and_waits_again_when_back(client, care_on, db):
    task(db, "t_a", user="groom_a")
    assert client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}}).status_code == 200
    change = db.care_instruction_changes.find_one({"version": 1})["id"]
    assert waiting_for(client, "groom_a") == [(REVIEW_NEEDED, change)]
    db.tasks.update_one({"id": "t_a"}, {"$set": {"assignee_user_id": "groom_b"}})

    def read_as(uid):
        async def steps(as_, mdb):
            assert (await as_(uid, "get", "/api/care/instruction-reviews/mine")).status_code == 200
        run(db, steps)
    read_as("groom_b")   # Care's read closes groom_a's need as unassigned
    assert waiting_for(client, "groom_a") == []
    db.tasks.update_one({"id": "t_a"}, {"$set": {"assignee_user_id": "groom_a"}})
    read_as("groom_a")   # and reopens it
    assert waiting_for(client, "groom_a") == [(REVIEW_NEEDED, change)]
