"""FD-27 fences a custodian the owner removed, never the horse's owner (FD-28). The list may still name someone who is
now an owner, so every read of the fence checks all five owner fields, over a real MongoDB."""
from __future__ import annotations

import asyncio
import os

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import horse_scope as scope

BARN = "barn_never_fenced"
PERSON = {"id": "pat", "role": "barn_manager", "barn_id": BARN}
OWNER_FIELDS = [("owner_id", "pat"), ("primary_owner_id", "pat"), ("owner_user_id", "pat"),
                ("secondary_owner_ids", ["olive", "pat"]), ("owner_user_ids", ["pat"])]


@pytest.fixture
def db(isolated_app_database):
    return isolated_app_database


def horse(db, horse_id="h1", **fields):
    db.horses.insert_one({"id": horse_id, "barn_id": BARN, "name": "Comet", "owner_id": "olive",
                          "removed_custodian_user_ids": ["pat"], **fields})


def ids(db, query):
    return sorted(row["id"] for row in db.horses.find(query))


def wait(db, make):
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await make(mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(go())


def test_someone_removed_who_owns_nothing_stays_fenced(db):
    horse(db)
    assert ids(db, scope.horse_read_filter(PERSON)) == []
    assert wait(db, lambda d: scope.fenced_horse_ids(d, PERSON)) == ["h1"]
    assert wait(db, lambda d: scope.fence_clause(d, PERSON, "horse_id")) == {"horse_id": {"$nin": ["h1"]}}
    with pytest.raises(HTTPException) as refused:
        wait(db, lambda d: scope.care_read_filter(d, PERSON, horse_id="h1"))
    assert refused.value.status_code == 404


@pytest.mark.parametrize("field,value", OWNER_FIELDS, ids=[f for f, _ in OWNER_FIELDS])
def test_anyone_named_in_an_owner_field_is_never_fenced(db, field, value):
    horse(db, **{field: value})
    assert ids(db, scope.horse_read_filter(PERSON)) == ["h1"]
    assert wait(db, lambda d: scope.account_horse_read_filter(d, PERSON)) and \
        ids(db, wait(db, lambda d: scope.account_horse_read_filter(d, PERSON))) == ["h1"]
    assert wait(db, lambda d: scope.fenced_horse_ids(d, PERSON)) == []
    assert wait(db, lambda d: scope.fence_clause(d, PERSON, "horse_id")) == {}
    assert wait(db, lambda d: scope.care_read_filter(d, PERSON, horse_id="h1"))["horse_id"] == "h1"


def test_the_fence_never_replaces_a_callers_own_clauses(db):
    horse(db, "mine", secondary_owner_ids=["pat"], stall="A1")
    horse(db, "other_stall", secondary_owner_ids=["pat"], stall="C3")
    horse(db, "fenced", stall="A1")
    db.horses.insert_one({"id": "open", "barn_id": BARN, "name": "Dot", "owner_id": "olive", "stall": "B2"})
    db.horses.insert_one({"id": "left_out", "barn_id": BARN, "name": "Hidden", "owner_id": "olive", "stall": "A1"})
    wanted = {"$or": [{"stall": "A1"}, {"stall": "B2"}], "$and": [{"name": {"$ne": "Hidden"}}]}
    query = scope.horse_read_filter(PERSON, wanted)
    assert query["$or"] == wanted["$or"] and query["barn_id"] == BARN
    assert ids(db, query) == ["mine", "open"]
    assert len(wanted["$and"]) == 1   # the caller's own query is left as it was


def test_an_owner_is_exempt_only_in_their_own_barn(db):
    horse(db, secondary_owner_ids=["pat"])
    db.horses.insert_one({"id": "elsewhere", "barn_id": "barn_other", "name": "Far", "owner_id": "pat"})
    assert ids(db, scope.horse_read_filter(PERSON)) == ["h1"]


def test_the_care_instruction_read_goes_through_the_same_rule(db):
    from core.care_instruction_reviews import _horse_query
    horse(db, secondary_owner_ids=["pat"])
    horse(db, "fenced")
    assert ids(db, _horse_query(PERSON, BARN, {"id": {"$in": ["h1", "fenced"]}})) == ["h1"]


def test_the_lesson_horse_list_goes_through_the_same_rule(db):
    from core.lesson_horse_choice import _current_horses
    horse(db, secondary_owner_ids=["pat"])
    horse(db, "fenced")
    rows = wait(db, lambda d: _current_horses(d, BARN, "pat", ["h1", "fenced"]))
    assert [row["id"] for row in rows] == ["h1"]


def test_someone_with_no_id_adds_nothing(db):
    assert "$and" not in scope.horse_read_filter({"role": "barn_manager", "barn_id": BARN})
