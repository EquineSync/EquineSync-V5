"""G-100: the Care pair's caches of built indexes (core/care_task_outcomes.py) keep the database they built them on,
not ``id(db)``, and conftest forgets every registered cache before each test. The pair: the closing-claim index behind
one closing completion per task, and the occurrence index behind one log per dose.

Once a test's database handle is collected, Python may hand its id to the next one. With ``id(db)`` keys that new
database counts as indexed with no index built, so a second claim is stored where it should conflict. Keyed on the
handle, a database is asked for its indexes once, through any client built with the same URL and keyword options (an
SRV URL aside). No cache can see a database dropped under it, so conftest forgets every registered cache before each
test.

Real MongoDB, except in the starts-empty test, which reads only the sets. A conflict is checked where it is made: a
second row with the same claim, or for the same dose, is refused (DuplicateKeyError).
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


def test_a_database_built_once_is_not_asked_again_through_another_client(mongo_url, _require_mongo, monkeypatch):
    """Once both indexes are built, the next claimed write asks MongoDB for neither again: not through the handle that
    built them, nor through a handle to the same database from another client, since the two are one entry."""
    from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection

    async def scenario(client, name):
        same = client[name]
        await _build_both(same)
        asked = []

        async def counted(self, *_args, **_kwargs):
            asked.append(self.name)
            return "counted"
        monkeypatch.setattr(AsyncIOMotorCollection, "create_index", counted)
        other = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
        try:
            for db in (same, other[name]):
                await _build_both(db)
        finally:
            other.close()
        assert asked == []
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


def test_each_test_starts_with_no_built_index_remembered(sets_filled_before_the_test):
    """Both sets hold an entry when the test's function fixtures start. conftest forgets every registered set before
    each test, so the test starts with neither set holding one."""
    assert outcomes._claim_index_ready == set()
    assert outcomes._med_occurrence_index_ready == set()
