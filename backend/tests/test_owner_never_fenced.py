"""FD-27 fences a custodian the owner removed, never the horse's owner (FD-28). The list may still name someone who is
now an owner, so every read of the fence checks all five owner fields, over a real MongoDB."""
from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import horse_ledger_grants as hlg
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


# ---- is_removed_custodian, the direct check ----

@pytest.mark.parametrize("field,value", [("owner_id", "u1"), ("primary_owner_id", "u1"), ("owner_user_id", "u1"),
                                         ("secondary_owner_ids", ["u1"]), ("owner_user_ids", ["u1"])])
def test_the_direct_check_never_reaches_an_owner(field, value):
    horse = {"id": "h1", "removed_custodian_user_ids": ["u1"], field: value}
    assert hlg.is_removed_custodian({"id": "u1"}, horse) is False


def test_the_direct_check_still_reaches_someone_who_owns_nothing():
    horse = {"id": "h1", "owner_id": "u9", "removed_custodian_user_ids": ["u1"]}
    assert hlg.is_removed_custodian({"id": "u1"}, horse) is True
    assert hlg.is_removed_custodian({"id": "u2"}, horse) is False
    assert hlg.is_removed_custodian({}, horse) is False


def test_an_owner_left_on_the_list_may_still_grant_and_revoke():
    owner = {"id": "u1", "role": "horse_owner"}
    horse = {"id": "h1", "owner_id": "u1", "removed_custodian_user_ids": ["u1"]}
    assert hlg.grantor_role(owner, horse, owner=True) == "owner"
    assert hlg.may_revoke(owner, horse, {"granted_by_user_id": "someone"}, owner=True) is True


def test_every_direct_read_of_the_list_is_on_the_owner_rule_or_an_audience_listed_here():
    """A new refusal must use is_removed_custodian. These choose who to tell or assign, or keep the list itself."""
    audiences = {"core/broadcast_audiences.py", "core/care_dose_outcomes.py", "core/care_instruction_reviews.py",
                 "core/care_lifecycle.py",
                 "core/care_owner_requests.py", "core/care_rehab_limits.py", "core/horse_documents.py",
                 "core/horse_ledger_grants.py", "core/horse_ownership_transfers.py", "core/horse_relationships.py",
                 "core/horse_scope.py", "core/message_recipients.py", "routes/horse_ledger_grants.py",
                 # The move gap (15 Nov 2026): the access editor's review shows the list as its reader may see it.
                 "core/recovery_access_editors.py"}
    backend = Path(__file__).resolve().parents[1]
    reads = re.compile(r"""(?:\.get\(|\[)\s*(?:["']removed_custodian_user_ids["']|(?:\w+\.)?REMOVED_FIELD)"""
                       r"""|(?:["']removed_custodian_user_ids["']|(?:\w+\.)?REMOVED_FIELD)\s*:(?!\s*[01]\b)""")
    found = {str(p.relative_to(backend)) for folder in ("core", "routes") for p in (backend / folder).rglob("*.py")
             if reads.search(p.read_text())}
    assert found - audiences == set()
