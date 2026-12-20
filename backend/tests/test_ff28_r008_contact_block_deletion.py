"""FF-28-R008 follow-up (the lead's ruling on #2071, 7788536474): deleting an account removes the contact blocks that
person made and the blocks made of them, in every barn, and their own contact gates. It follows the deletion's pattern:
a legal hold keeps the rows, a failed step is recorded and the hourly pass finishes it, and the deletion page names it.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest

from core import account_lifecycle as al
from core import contact_blocks, contact_gates, retention
from core.mongo import mongo_client_kwargs

BARN, OTHER = "barn-cbd", "barn-cbd-other"
SUPPORT = {"id": "support-cbd", "role": "super_admin", "full_name": "Synthetic Support"}


def person(uid):
    return {"id": uid, "role": "horse_owner", "barn_id": BARN, "minor_status": "adult",
            "email": f"{uid}@example.test", "full_name": f"Synthetic {uid}"}


GONE, KEPT, THIRD = person("u-gone"), person("u-kept"), person("u-third")


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient

    async def quiet(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", quiet)

    async def no_purge(db_, user_id, *, at):
        return {}
    monkeypatch.setattr("core.rider_health.purge_for_account", no_purge)
    monkeypatch.delenv("COMMS_FEATURES", raising=False)   # rows written while the switch was on go whatever it is now

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_ff28_cbd_" + uuid.uuid4().hex]
            try:
                for barn_id in (BARN, OTHER):
                    await db.barns.insert_one({"id": barn_id, "name": "Willow", "status": "active"})
                for who in (GONE, KEPT, THIRD):
                    await db.users.insert_one({**who, "account_status": "active"})
                await scenario(db)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def block(db, barn, blocker, blocked):
    row = {"id": f"cb-{barn}-{blocker}-{blocked}", "barn_id": barn, "blocker_user_id": blocker,
           "blocked_user_id": blocked, "created_at": "2026-12-17T10:00:00+00:00"}
    await db[contact_blocks.BLOCKS].insert_one(dict(row))
    return row["id"]


async def gate(db, barn, uid):
    await db[contact_gates.COLLECTION].insert_one({"barn_id": barn, "user_id": uid, "revision": 1})


async def blocks_left(db):
    return sorted([r["id"] async for r in db[contact_blocks.BLOCKS].find({}, {"_id": 0, "id": 1})])


async def gates_left(db):
    return sorted([(r["barn_id"], r["user_id"]) async for r in db[contact_gates.COLLECTION].find({}, {"_id": 0})])


async def some_of_each(db):
    """The person blocks someone in one barn and is blocked in another; two others block each other; everyone has
    gates."""
    await block(db, BARN, GONE["id"], KEPT["id"])
    await block(db, OTHER, KEPT["id"], GONE["id"])
    await block(db, BARN, THIRD["id"], GONE["id"])
    theirs = await block(db, BARN, KEPT["id"], THIRD["id"])
    for barn in (BARN, OTHER):
        for who in (GONE, KEPT):
            await gate(db, barn, who["id"])
    return theirs


async def user_row(db, who):
    return await db.users.find_one({"id": who["id"]}, {"_id": 0})


def test_deleting_an_account_removes_its_blocks_both_ways_in_every_barn_and_its_gates_and_no_one_elses(on_mongo):
    async def scenario(db):
        theirs = await some_of_each(db)
        await al.anonymize_and_deactivate_user(db, await user_row(db, GONE), performed_by=SUPPORT)
        assert await blocks_left(db) == [theirs]
        assert await gates_left(db) == [(BARN, KEPT["id"]), (OTHER, KEPT["id"])]
        row = await user_row(db, GONE)
        assert row["account_status"] == "deleted" and not row.get("deletion_cleanup_incomplete")
    on_mongo(scenario)


def test_the_deletion_page_names_blocks_as_removed_and_the_hold_check_knows_both_collections():
    removed = next(s for s in al.DELETION_PREVIEW if s["kind"] == "removed")["items"]
    assert "The people you blocked from messaging you, and any block that names you." in removed
    rows = al.deletion_rows()
    assert rows[contact_blocks.BLOCKS] == ("blocker_user_id", "blocked_user_id")
    assert rows[contact_gates.COLLECTION] == ("user_id",)


class _FailingBlocks:
    """The real database, except that removing contact blocks fails."""

    def __init__(self, real):
        self._real = real

    def __getitem__(self, name):
        real = self._real[name]
        if name != contact_blocks.BLOCKS:
            return real

        class _Failing:
            async def delete_many(self, *args, **kwargs):
                raise RuntimeError("synthetic database failure")

            def __getattr__(self, attr):
                return getattr(real, attr)
        return _Failing()

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_a_failed_removal_is_recorded_and_the_hourly_pass_finishes_it_and_a_raced_row(on_mongo):
    async def scenario(db):
        theirs = await some_of_each(db)
        await al.anonymize_and_deactivate_user(_FailingBlocks(db), await user_row(db, GONE), performed_by=SUPPORT)
        stamped = await user_row(db, GONE)
        assert stamped["account_status"] == "deleted"
        assert stamped["deletion_cleanup_incomplete"] == [al.CONTACT_BLOCKS_STEP]
        assert len(await blocks_left(db)) == 4

        # The step stopped at the blocks, so the person's two gates are left too: five rows.
        dry = await al.finish_removals_of_deleted_accounts(db, apply=False)
        assert dry["contact_blocks_open"] == 5 and dry["contact_blocks_cleared"] == 0
        assert len(await blocks_left(db)) == 4 and len(await gates_left(db)) == 4
        done = await al.finish_removals_of_deleted_accounts(db)
        assert done["contact_blocks_cleared"] == 5 and done["failed"] == 0
        assert await blocks_left(db) == [theirs]
        assert not (await user_row(db, GONE)).get("deletion_cleanup_incomplete")

        # A block naming them, then a gate of theirs, each written by a request racing the deletion with no step
        # recorded, goes on the next pass: each is enough on its own for the pass to find the account.
        await block(db, OTHER, THIRD["id"], GONE["id"])
        again = await al.finish_removals_of_deleted_accounts(db)
        assert again["contact_blocks_open"] == 1 and again["contact_blocks_cleared"] == 1
        assert await blocks_left(db) == [theirs]
        await gate(db, OTHER, GONE["id"])
        again = await al.finish_removals_of_deleted_accounts(db)
        assert again["contact_blocks_open"] == 1 and again["contact_blocks_cleared"] == 1
        assert await gates_left(db) == [(BARN, KEPT["id"]), (OTHER, KEPT["id"])]
    on_mongo(scenario)


@pytest.mark.parametrize("held", ["the-person", "the-other-person"])
def test_a_legal_hold_keeps_the_rows_until_it_is_lifted(on_mongo, held):
    """A hold naming the deleted person keeps all their rows. A hold naming the other person keeps the block between
    them, so the deleted person's rows wait too (a hold covers a block it names, as either side)."""
    async def scenario(db):
        theirs = await some_of_each(db)
        await db.users.update_one({"id": GONE["id"]}, {"$set": {"account_status": "deleted"}})   # deleted before this
        on = GONE if held == "the-person" else KEPT
        hold = await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                                scope={"user_id": on["id"]}, placed_by=SUPPORT)
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert counts["contact_blocks_held"] == 1 and counts["contact_blocks_cleared"] == 0
        assert len(await blocks_left(db)) == 4
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert counts["contact_blocks_cleared"] == 5 and "contact_blocks_held" not in counts
        assert await blocks_left(db) == [theirs]
        assert await gates_left(db) == [(BARN, KEPT["id"]), (OTHER, KEPT["id"])]
    on_mongo(scenario)


def test_a_hold_on_a_person_reaches_the_blocks_they_made_or_are_named_by():
    assert {"blocker_user_id", "blocked_user_id"} <= set(retention._USER_FIELDS)
    clauses = retention.hold_clauses(contact_blocks.BLOCKS, [{"status": retention.HOLD_ACTIVE,
                                                               "scope": {"user_id": "u-x"}}])
    assert {"blocker_user_id": "u-x"} in clauses and {"blocked_user_id": "u-x"} in clauses
