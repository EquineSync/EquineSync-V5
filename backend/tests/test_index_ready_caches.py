"""G-100: the Care pair's caches of built indexes (core/care_task_outcomes.py) keep the database they built them on,
not ``id(db)``, and conftest forgets every registered cache before each test. The pair: the closing-claim index behind
one closing completion per task, and the occurrence index behind one log per dose.

Once a test's database handle is collected, Python may hand its id to the next one. With ``id(db)`` keys that new
database counts as indexed with no index built, so a second claim is stored where it should conflict. No cache can see
a database dropped under it either, so conftest forgets every registered cache before each test, and a test that drops
one during its run and goes on using that database clears them itself, as the drop test here does with
``core.index_ready.forget_all``.

Real MongoDB. A conflict is checked where it is made: a second row with the same claim, or for the same dose, is refused
(DuplicateKeyError).
"""
import asyncio
import uuid

import pytest
from pymongo.errors import DuplicateKeyError

from core import care_task_outcomes as outcomes
from core.mongo import mongo_client_kwargs

BARN = "barn_index_ready"


def _run(mongo_url, scenario):
    """``scenario(client, name)`` against a database of its own (and ``name + "_old"``), both dropped afterwards."""
    from motor.motor_asyncio import AsyncIOMotorClient

    async def go():
        client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
        name = "es_index_ready_" + uuid.uuid4().hex
        try:
            await scenario(client, name)
        finally:
            await client.drop_database(name)
            await client.drop_database(name + "_old")
            client.close()
    asyncio.run(go())


async def _build_both(db) -> None:
    assert await outcomes.ensure_claim_index(db, strict=True)
    assert await outcomes.ensure_med_occurrence_index(db, strict=True)


async def _refuses_a_second_claim(db, task_id: str) -> None:
    def row(row_id):
        return {"id": row_id, "tenant_id": "default", "barn_id": BARN, "task_id": task_id,
                outcomes.CLAIM_FIELD: task_id}
    await db.task_completions.insert_one(row(task_id + "-first"))
    with pytest.raises(DuplicateKeyError) as caught:
        await db.task_completions.insert_one(row(task_id + "-second"))
    assert outcomes.is_claim_conflict(caught.value)


async def _refuses_a_second_dose(db, occurrence: str) -> None:
    await db.medication_logs.insert_one({"id": occurrence + "-first", outcomes.MED_OCCURRENCE_FIELD: occurrence})
    with pytest.raises(DuplicateKeyError):
        await db.medication_logs.insert_one({"id": occurrence + "-second", outcomes.MED_OCCURRENCE_FIELD: occurrence})


def test_a_database_that_takes_an_old_ones_id_still_builds_both_care_indexes(mongo_url, _require_mongo, monkeypatch):
    """Two databases, one id: Python may give a collected object's id to a later one, and with id(db) keys the later
    database counts as indexed. Reuse isn't guaranteed, so the id is pinned here to stand in for it."""
    monkeypatch.setattr(outcomes, "id", lambda _obj: 1, raising=False)

    async def scenario(client, name):
        await _build_both(client[name + "_old"])
        await client.drop_database(name + "_old")
        fresh = client[name]
        await _build_both(fresh)
        await _refuses_a_second_claim(fresh, "task-taken-id")
        await _refuses_a_second_dose(fresh, "order-taken-id:2026-12-24T08:00")
    _run(mongo_url, scenario)


def test_after_a_drop_the_same_handle_and_another_clients_each_build_both_again(mongo_url, _require_mongo):
    """A database dropped under the cache loses its indexes while the cache still holds it. Once the built indexes are
    forgotten, as conftest does before every test, the handle that built them and a handle to the same name from another
    client each build them again, and each refuses a second claim and a second dose. So both Care sets must be in the
    registry. The other client's handle is equal to the first, so without the forgetting it would find them built."""
    from motor.motor_asyncio import AsyncIOMotorClient

    from core import index_ready

    async def scenario(client, name):
        same = client[name]
        await _build_both(same)
        await client.drop_database(name)
        index_ready.forget_all()
        await _build_both(same)
        await _refuses_a_second_claim(same, "task-same-handle")
        await _refuses_a_second_dose(same, "order-same:2026-12-24T08:00")

        await client.drop_database(name)
        index_ready.forget_all()
        other = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
        try:
            theirs = other[name]
            assert theirs == same and hash(theirs) == hash(same)   # one entry in a set, whichever client made it
            await _build_both(theirs)
            await _refuses_a_second_claim(theirs, "task-other-client")
            await _refuses_a_second_dose(theirs, "order-other:2026-12-24T08:00")
        finally:
            other.close()
    _run(mongo_url, scenario)


@pytest.fixture(scope="module")
def sets_filled_before_the_test():
    """Both Care sets hold an entry before the test's function fixtures run, as startup or an earlier test leaves them.
    pytest sets up a module fixture before any function fixture, conftest's included."""
    entry = "filled before the test"
    outcomes._claim_index_ready.add(entry)
    outcomes._med_occurrence_index_ready.add(entry)
    yield
    outcomes._claim_index_ready.discard(entry)
    outcomes._med_occurrence_index_ready.discard(entry)


def test_each_test_starts_with_no_built_index_remembered(client, sets_filled_before_the_test):
    """Both sets hold an entry when the test's function fixtures start. conftest forgets every registered set before
    each test, so the test starts with neither set holding one."""
    assert outcomes._claim_index_ready == set()
    assert outcomes._med_occurrence_index_ready == set()
