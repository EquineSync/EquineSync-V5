"""The owner's grant of health-records review to the barn owner (FF-10-R007 slice 3, founder C90), behind
CARE_DOCUMENT_REVIEW_ENABLED: closed by default, set by the owner side only, kept with its history, ended by a move or a
sale, and withdrawn at once. Routes run through their router over a real MongoDB."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import account_lifecycle
from core import care_health_review_grant as grants
from routes.care_document_review import build_router

BARN = "barn_hrg"
OWNER = {"id": "o1", "role": "horse_owner", "barn_id": BARN, "full_name": "Olive Owner"}
BARN_OWNER = {"id": "bo1", "role": "barn_owner", "barn_id": BARN, "full_name": "Barry Barn"}
MANAGER = {"id": "m1", "role": "barn_manager", "barn_id": BARN, "full_name": "Mia Manager"}
GONE = {"id": "m2", "role": "barn_manager", "barn_id": BARN, "full_name": "Removed Manager"}
GROOM = {"id": "g1", "role": "groom", "barn_id": BARN, "full_name": "Gus Groom"}
OTHER = {"id": "o2", "role": "horse_owner", "barn_id": BARN, "full_name": "Other Owner"}
URL = "/api/horses/h1/health-review-grant"


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    from core import care_document_review as review
    monkeypatch.setenv(review.ENV, "1")
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Grant Barn", "status": "active"})
    db.users.insert_many([{**u, "email": f"{u['id']}@example.test", "account_status": "active"} for u in (OWNER, BARN_OWNER, MANAGER, GONE, GROOM, OTHER)])
    db.horses.insert_one({"id": "h1", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": "o1",
                          "removed_custodian_user_ids": ["m2"]})
    return db


def run(db, steps):
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        actor = {}
        app = FastAPI()
        app.include_router(build_router(db=mongo[db.name], get_current_user=lambda: dict(actor)), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                async def as_(person, method, path=URL, **kw):
                    actor.clear()
                    actor.update(person)
                    return await getattr(client, method)(path, **kw)
                return await steps(as_, mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(go())


def horse(db):
    return db.horses.find_one({"id": "h1"}, {"_id": 0})


def guarded(db, status="minor_13_to_17", link="active"):
    """The owner is a minor with this age, and OTHER holds a real guardian link to them."""
    db.users.update_one({"id": "o1"}, {"$set": {"minor_status": status, "student_profile_id": "s1"}})
    db.student_profiles.insert_one({"id": "s1", "barn_id": BARN, "minor_status": status, "user_id": "o1"})
    db.guardian_links.insert_one({"id": "gl1", "barn_id": BARN, "guardian_user_id": "o2", "student_profile_id": "s1",
                                  "status": link, "authority_scopes": ["CARE"]})


def in_force(db):
    async def steps(as_, _db):
        return await grants.in_force(_db, horse(db))
    return run(db, steps)


def give(db, who=OWNER, version=0, granted=True):
    async def steps(as_, _db):
        return await as_(who, "put", json={"granted": granted, "version": version})
    return run(db, steps)


def test_it_is_closed_by_default_and_the_owner_gives_it(db):
    async def steps(as_, _db):
        return (await as_(OWNER, "get")).json()
    assert run(db, steps) == {"horse_id": "h1", "granted": False, "lapsed": None, "version": 0, "set_at": None, "can_set": True,
                               "can_withdraw": True}
    assert in_force(db) is False
    given = give(db)
    assert given.status_code == 200 and given.json()["granted"] is True and given.json()["version"] == 1
    assert in_force(db) is True
    row = db.horse_health_review_grants.find_one({"horse_id": "h1"})
    assert row["set_by_user_id"] == "o1" and [h["granted"] for h in row["history"]] == [True] and row["history"][0]["by_name"] == "Olive Owner"
    assert db.audit_log.count_documents({"action": "care.health_review_grant.set", "resource_id": "h1"}) == 1


def test_only_the_owner_side_sets_it(db):
    for who in (BARN_OWNER, MANAGER, GROOM, OTHER):
        assert give(db, who).status_code == 403, who["id"]
    assert give(db, GONE).status_code == 404   # as any other horse (FD-27)
    assert db.horse_health_review_grants.count_documents({}) == 0
    assert give(db, granted="yes").status_code == 422


def test_a_paying_account_link_on_an_adults_record_never_sets_it(db):
    db.owners.insert_one({"id": "rec1", "barn_id": BARN, "user_id": "adult", "account_user_id": "o2"})
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "rec1"}})
    assert give(db, OTHER).status_code == 403
    assert db.horse_health_review_grants.count_documents({}) == 0

    async def steps(as_, _db):
        return (await as_(OTHER, "get")).json()
    seen = run(db, steps)
    assert seen["can_set"] is False and seen["granted"] is False   # reads it, as the owner side does
    assert seen["can_withdraw"] is False
    assert give(db, OTHER, granted=False).status_code == 403   # founder C27: not an owner, to withdraw either


def test_someone_on_the_owner_record_sets_it(db):
    db.owners.insert_one({"id": "rec1", "barn_id": BARN, "user_id": "o2"})
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "rec1"}})
    assert give(db, OTHER).status_code == 200
    assert in_force(db) is True


def test_a_paying_link_is_no_way_past_the_fence(db):
    db.owners.insert_one({"id": "rec1", "barn_id": BARN, "user_id": "adult", "account_user_id": "o2"})
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "rec1", "removed_custodian_user_ids": ["m2", "o2"]}})

    async def steps(as_, _db):
        return (await as_(OTHER, "get")).status_code
    assert run(db, steps) == 404
    assert give(db, OTHER).status_code == 404


def test_an_adult_whose_age_is_not_recorded_acts_and_can_always_withdraw(db):
    give(db)
    db.riders.insert_one({"id": "r1", "barn_id": BARN, "user_id": "o1"})   # an owner who takes lessons
    assert in_force(db) is True

    async def steps(as_, _db):
        return (await as_(OWNER, "get")).json()
    assert run(db, steps)["can_set"] is True
    assert give(db, version=1, granted=False).status_code == 200
    assert in_force(db) is False


def test_a_grant_stops_counting_when_its_granter_is_recorded_as_a_minor(db):
    give(db)
    db.users.update_one({"id": "o1"}, {"$set": {"minor_status": "minor_13_to_17"}})
    assert in_force(db) is False

    async def steps(as_, _db):
        return (await as_(MANAGER, "get")).json()
    assert run(db, steps)["lapsed"] == "granter_cannot_act"


def test_a_minors_own_account_never_sets_it(db):
    db.users.update_one({"id": "o1"}, {"$set": {"minor_status": "minor_13_to_17"}})
    assert give(db).status_code == 403
    assert db.horse_health_review_grants.count_documents({}) == 0

    async def steps(as_, _db):
        return (await as_(OWNER, "get")).json()
    assert run(db, steps)["can_set"] is False   # they are never shown a switch that refuses them


def test_a_minor_owner_neither_gives_nor_withdraws(db):
    db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["o2"]}})
    assert give(db).status_code == 200                                      # the adult owner gave it
    db.users.update_one({"id": "o2"}, {"$set": {"minor_status": "minor_13_to_17"}})

    async def steps(as_, _db):
        return (await as_(OTHER, "get")).json()
    seen = run(db, steps)
    assert seen["can_set"] is False and seen["can_withdraw"] is False
    assert give(db, OTHER, version=1).status_code == 403
    assert give(db, OTHER, version=1, granted=False).status_code == 403
    assert in_force(db) is True


def test_a_guardian_gives_and_withdraws_and_their_grant_stops_with_their_link(db):
    guarded(db)
    assert give(db).status_code == 403                                      # the minor does not
    assert give(db, OTHER).status_code == 200
    assert in_force(db) is True
    db.guardian_links.update_one({"id": "gl1"}, {"$set": {"status": "suspended"}})
    assert in_force(db) is False
    assert give(db, OTHER, version=1, granted=False).status_code == 403
    db.guardian_links.update_one({"id": "gl1"}, {"$set": {"status": "active"}})
    assert in_force(db) is True                                             # the same grant, while their link stands again
    assert give(db, OTHER, version=1, granted=False).status_code == 200
    assert in_force(db) is False


def test_a_guardian_signed_in_at_another_barn_can_still_withdraw_but_not_give(db):
    guarded(db)
    give(db, OTHER)
    away = {**OTHER, "barn_id": "barn_other"}
    assert give(db, away, version=1).status_code == 403
    assert give(db, away, version=1, granted=False).status_code == 200


def test_a_guardian_of_someone_of_unknown_age_does_not_act_for_them(db):
    guarded(db, status="unknown")
    assert give(db, OTHER).status_code == 403
    assert give(db).status_code == 200                                      # an adult whose age is not recorded acts


def test_a_guardian_who_is_a_minor_does_not_act(db):
    guarded(db)
    db.users.update_one({"id": "o2"}, {"$set": {"minor_status": "minor_13_to_17"}})
    assert give(db, OTHER).status_code == 403


def test_a_guardian_the_owner_side_removed_gets_the_answer_of_any_other_horse(db):
    guarded(db)
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["o2"]}})

    async def steps(as_, _db):
        return (await as_(OTHER, "get")).status_code
    assert run(db, steps) == 404
    assert give(db, OTHER).status_code == 404


def test_a_minor_owner_on_the_list_still_reads_it_as_an_owner(db):
    db.users.update_one({"id": "o1"}, {"$set": {"minor_status": "minor_13_to_17"}})
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["o1"]}})

    async def steps(as_, _db):
        return (await as_(OWNER, "get")).status_code
    assert run(db, steps) == 200


def test_a_minor_owner_signed_in_elsewhere_still_reads_it(db):
    db.users.update_one({"id": "o1"}, {"$set": {"minor_status": "minor_13_to_17"}})

    async def steps(as_, _db):
        return (await as_({**OWNER, "barn_id": "barn_other"}, "get")).status_code
    assert run(db, steps) == 200


def test_an_owner_whose_barn_is_elsewhere_can_still_withdraw_but_not_give(db):
    away = {**OWNER, "barn_id": "barn_other"}
    give(db)

    async def steps(as_, _db):
        return (await as_(away, "get")).json()
    seen = run(db, steps)
    assert seen["granted"] is True and seen["can_set"] is False and seen["can_withdraw"] is True
    assert give(db, away, version=1, granted=True).status_code == 403
    done = give(db, away, granted=False)
    assert done.status_code == 200 and done.json()["can_set"] is False
    assert in_force(db) is False
    assert db.horse_health_review_grants.count_documents({}) == 1   # the horse's barn's row, not a second one


def test_someone_else_in_another_barn_finds_nothing(db):
    async def steps(as_, _db):
        return (await as_({**MANAGER, "barn_id": "barn_other"}, "get")).status_code
    assert run(db, steps) == 404


def test_who_reads_it(db):
    give(db)

    async def steps(as_, _db):
        read = {}
        for name, who in (("barn_owner", BARN_OWNER), ("manager", MANAGER), ("groom", GROOM), ("other", OTHER), ("gone", GONE)):
            read[name] = await as_(who, "get")
        return read
    out = run(db, steps)
    assert out["barn_owner"].status_code == 200 and out["barn_owner"].json()["granted"] is True and out["barn_owner"].json()["can_set"] is False
    assert out["manager"].status_code == 200
    assert out["groom"].status_code == 403 and out["other"].status_code == 403
    assert out["gone"].status_code == 404   # as any other horse (FD-27)


def test_withdrawing_takes_effect_at_once_and_is_never_refused_as_out_of_date(db):
    give(db)
    give(db, version=1, granted=False)                 # withdrawn
    assert in_force(db) is False
    give(db, version=2)                                # given again
    assert in_force(db) is True
    stale = give(db, version=0, granted=False)         # a screen opened before any of this
    assert stale.status_code == 200 and stale.json()["granted"] is False
    assert in_force(db) is False                       # the very next read: the owner's only control over a barn owner
    assert give(db, version=0, granted=False).status_code == 200   # withdrawing twice is harmless
    row = db.horse_health_review_grants.find_one({"horse_id": "h1"})
    assert [h["granted"] for h in row["history"]] == [True, False, True, False, False]


def test_giving_it_is_checked_against_the_version_read(db):
    give(db)
    give(db, version=1, granted=False)
    stale = give(db, version=0)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "grant_changed"
    assert in_force(db) is False


def test_two_first_grants_at_once_leave_one_and_a_withdrawal_at_the_same_moment_still_lands(db):
    # The first grant inserts. A second one holding version 0 is refused by the insert-only write.
    async def race(as_, _db):
        from unittest.mock import patch
        await grants.set_grant(_db, OWNER, BARN, "h1", {"granted": True, "version": 0})
        async def nothing_there(*_a, **_k):
            return None
        with patch.object(grants, "_row", nothing_there):
            try:
                await grants.set_grant(_db, OWNER, BARN, "h1", {"granted": True, "version": 0})
            except Exception as refused:
                first = getattr(refused, "status_code", None)
            await grants.set_grant(_db, OWNER, BARN, "h1", {"granted": False})
        return first
    assert run(db, race) == 409
    row = db.horse_health_review_grants.find_one({"horse_id": "h1"})
    assert [h["granted"] for h in row["history"]] == [True, False] and row["granted"] is False


def test_a_move_ends_it_for_good(db):
    give(db)
    later = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
    db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": "barn_new", "moved_at": later}})
    assert in_force(db) is False                       # gone to another barn
    db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": BARN}})
    assert in_force(db) is False                       # back again: not revived

    async def steps(as_, _db):
        return (await as_(OWNER, "get")).json()
    seen = run(db, steps)
    assert seen["granted"] is False and seen["lapsed"] == "moved"


def test_a_grant_given_after_a_move_counts_and_one_from_the_same_instant_does_not(db):
    give(db)
    set_at = db.horse_health_review_grants.find_one({"horse_id": "h1"})["set_at"]
    db.horses.update_one({"id": "h1"}, {"$set": {"moved_at": set_at}})
    assert in_force(db) is False
    earlier = (datetime.fromisoformat(set_at) - timedelta(seconds=1)).isoformat()
    db.horses.update_one({"id": "h1"}, {"$set": {"moved_at": earlier}})
    assert in_force(db) is True


def test_a_sale_ends_it_and_the_new_owner_decides(db):
    give(db)
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "o2"}})
    assert in_force(db) is False

    async def steps(as_, _db):
        return (await as_(OTHER, "get")).json()
    seen = run(db, steps)
    assert seen["lapsed"] == "granter_cannot_act" and seen["can_set"] is True   # the seller, with no stamp on the horse
    assert give(db, OWNER, version=1).status_code == 403   # the seller no longer decides
    assert give(db, OTHER, version=1).status_code == 200
    assert in_force(db) is True


def test_a_sale_that_is_undone_does_not_bring_it_back(db):
    give(db)
    later = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "o2", "ownership_transfer_last_at": later}})
    assert in_force(db) is False
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "o1"}})
    assert in_force(db) is False

    async def steps(as_, _db):
        return (await as_(OWNER, "get")).json()
    assert run(db, steps)["lapsed"] == "owner_changed"


@pytest.mark.parametrize("change", [{"account_status": "deleted"}, {"status": "disabled"}, {"disabled": True}],
                         ids=["deleted", "status_disabled", "disabled"])
def test_a_grant_from_an_ended_account_stops_counting(db, change):
    give(db)
    db.users.update_one({"id": "o1"}, {"$set": change})
    assert in_force(db) is False

    async def steps(as_, _db):
        return (await as_(MANAGER, "get")).json()
    assert run(db, steps)["lapsed"] == "granter_ended"


def test_an_account_reactivated_after_the_grant_ended_does_not_bring_it_back(db):
    give(db)
    db.users.update_one({"id": "o1"}, {"$set": {"account_status": "deleted"}})
    assert in_force(db) is False                                            # read while ended: recorded on the row
    assert db.horse_health_review_grants.find_one({"horse_id": "h1"})["ended"]["reason"] == grants.GRANTER_ENDED
    db.users.update_one({"id": "o1"}, {"$set": {"account_status": "active"}})
    assert in_force(db) is False


def test_closing_the_account_ends_the_grant_with_no_read_in_between(db):
    give(db)

    async def close():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await account_lifecycle.anonymize_and_deactivate_user(mongo[db.name], db.users.find_one({"id": "o1"}, {"_id": 0}),
                                                                  performed_by={"id": "a1"}, reason="test")
        finally:
            mongo.close()
    asyncio.run(close())
    db.users.update_one({"id": "o1"}, {"$set": {"account_status": "active"}})
    assert in_force(db) is False


def test_a_new_grant_clears_the_recorded_end(db):
    give(db)
    db.users.update_one({"id": "o1"}, {"$set": {"account_status": "deleted"}})
    in_force(db)
    db.users.update_one({"id": "o1"}, {"$set": {"account_status": "active"}})
    assert give(db, version=1).status_code == 200
    assert "ended" not in db.horse_health_review_grants.find_one({"horse_id": "h1"})
    assert in_force(db) is True


def test_recording_an_end_leaves_a_grant_given_since_standing(db):
    give(db)

    async def stale(as_, _db):
        row = await grants._row(_db, horse(db))
        await _db[grants.COLLECTION].update_one({"id": row["id"]}, {"$inc": {"version": 1}})
        await grants._record_end(_db, row)
    run(db, stale)
    assert "ended" not in db.horse_health_review_grants.find_one({"horse_id": "h1"})


def test_a_standing_grant_holds_a_horse_merge_and_an_ended_one_does_not(db):
    """Authority never moves by merge, so a person ends it first."""
    from core import horse_merge_registry as registry
    hold = registry.HOLDS[grants.COLLECTION]
    give(db)
    query = {"barn_id": BARN, "horse_id": "h1", **hold["open"]}
    assert db.horse_health_review_grants.count_documents(query) == 1
    db.horse_health_review_grants.update_one({"horse_id": "h1"}, {"$set": {"ended": {"reason": grants.GRANTER_ENDED}}})
    assert db.horse_health_review_grants.count_documents(query) == 0
    assert grants.COLLECTION not in registry.MOVES


def test_a_grant_keeps_running_through_a_suspension(db):
    give(db)
    db.users.update_one({"id": "o1"}, {"$set": {"account_status": "suspended"}})
    assert in_force(db) is True


def test_withdrawals_at_the_same_moment_all_land(db):
    async def steps(as_, _db):
        await asyncio.gather(*(grants.set_grant(_db, OWNER, BARN, "h1", {"granted": False}) for _ in range(6)))
    run(db, steps)
    row = db.horse_health_review_grants.find_one({"horse_id": "h1"})
    assert row["version"] == 6 and len(row["history"]) == 6 and row["granted"] is False
