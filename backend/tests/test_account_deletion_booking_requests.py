"""Deleting an account clears the person from the booking requests they sent to providers in the directory, and
withdraws one still open (core/provider_booking_requests.py, ``forget_person``). A planned visit stays. And a barn that
declines a request to join at the moment it is withdrawn no longer writes over the withdrawal (core/barn_joining.py,
``decide``).

Through the real app and a real MongoDB where a route is what matters; the races and the failures call the code on a
fresh database each.
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from core import account_lifecycle as al
from core import barn_joining as bj
from core import provider_booking_requests as pbr
from test_account_deletion_billing import _delete
from test_care_editor_recovery import run_db
from tests.test_provider_booking_accept import ON, accept, premium, share, visits
from tests.test_provider_booking_requests import (  # noqa: F401  (step_ups is a fixture)
    BARN, MANAGER, OWNER, OWNER2, VET, h, provider_list, ready, seed, send, step_ups)

REQUESTS, VISITS = pbr.COLLECTION, pbr.pv.COLLECTION
NAME = "Deleted User"
GONE = {"requester_name": NAME, "custom_title": None, "details": None, "note": None}
THEN = "2026-12-01T00:00:00+00:00"
LEE = {"id": "u-1", "email": "lee@example.com", "full_name": "Lee Leaver", "account_status": "active"}


@pytest.fixture
def world(isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    db = seed(isolated_app_database)
    premium(db)
    return db


def _row(db, rid):
    return db[REQUESTS].find_one({"id": rid}, {"_id": 0})


def _sent(client, lid, **kw):
    made = send(client, lid, **kw)
    assert made.status_code == 201, made.text
    return made.json()["id"]


def _withdrawn(before, after, **more):
    """``before`` as the deletion leaves one it withdraws, at its own time."""
    assert after["withdrawn_at"] == after["updated_at"] > before["updated_at"]
    return {**before, "status": "withdrawn", "withdrawn_at": after["withdrawn_at"], "updated_at": after["updated_at"],
            "version": before["version"] + 1, **more}


# ---- through the app -------------------------------------------------------------------------------------------------

def test_a_waiting_booking_request_is_withdrawn_without_the_name_or_the_words(client, world):
    db, lid = world, ready(client)
    rid, theirs = _sent(client, lid), _sent(client, lid, uid=OWNER2, horse_ids=["bk-h4"])
    before, others = _row(db, rid), _row(db, theirs)
    assert (before["requester_name"], before["custom_title"], before["note"]) \
        == ("Bk-Owner", "Spring vaccinations", "Gate code at the office")
    assert _delete(client, h(OWNER)).status_code == 200
    after = _row(db, rid)
    assert after == _withdrawn(before, after, **GONE)   # the horses, the times and the provider stay
    assert _row(db, theirs) == others
    listed = {r["id"]: r for r in provider_list(client).json()["items"]}
    assert (listed[rid]["status"], listed[rid]["requester_name"], listed[rid]["details"]) == ("withdrawn", NAME, None)
    assert accept(client, rid).status_code == 409 and visits(db) == []


def test_an_accepted_request_not_yet_planned_is_withdrawn_and_the_visit_left_by_a_stopped_plan_is_cancelled(
        client, world):
    db, rid = world, _sent(client, ready(client))
    assert accept(client, rid).json()["status"] == "accepted"
    before = _row(db, rid)
    day = (datetime.now(timezone.utc) + timedelta(days=2)).date().isoformat()
    db[VISITS].insert_one(_planned(rid, VET, BARN, day=day, horse="bk-h1"))
    assert _delete(client, h(OWNER)).status_code == 200
    after = _row(db, rid)
    assert after == _withdrawn(before, after, **GONE)   # the mark that a visit was due to be cancelled is off again
    [visit] = visits(db)
    assert (visit["status"], visit["cancel_reason"]) == ("cancelled", "The booking request closed.")


def test_a_planned_visit_stays_with_its_title_and_the_request_behind_it_loses_the_name_and_the_words(client, world):
    db, rid = world, _sent(client, ready(client))
    assert accept(client, rid).status_code == 200 and share(client, rid).status_code == 200
    planned = client.post(f"/api/service-provider/booking-requests/{rid}/plan", headers=h(VET))
    assert planned.status_code == 200, planned.text
    before, [visit] = _row(db, rid), visits(db)
    assert (before["status"], visit["status"], visit["service"]) == ("planned", "planned", "Spring vaccinations")
    assert _delete(client, h(OWNER)).status_code == 200
    assert (_row(db, rid), visits(db)) == ({**before, **GONE}, [visit])


def test_a_request_sent_for_a_barn_is_withdrawn_too_and_keeps_the_barns_words(client, world):
    db = world
    db.users.insert_one({"id": "bk-stays", "barn_id": BARN, "role": "admin", "full_name": "Stays",
                         "email": "stays@example.invalid", "account_status": "active", "role_status": "active"})
    rid = _sent(client, ready(client), uid=MANAGER)
    before = _row(db, rid)
    assert before["requested_as"] == pbr.MANAGEMENT
    assert _delete(client, h(MANAGER)).status_code == 200
    after = _row(db, rid)
    assert after == _withdrawn(before, after, requester_name=NAME)
    assert (after["custom_title"], after["note"]) == ("Spring vaccinations", "Gate code at the office")


# ---- on a fresh database ---------------------------------------------------------------------------------------------

def _at(**delta):
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat()


def _booking(rid="r", uid="u-1", **over):
    """As provider_booking_requests.create stores an owner's request."""
    return {"id": rid, "provider_user_id": "p-1", "provider_name": "Dr Avery", "listing_id": "l-1", "barn_id": "b_far",
            "horse_ids": ["h-1"], "horse_names": ["Bella"], "category": "vet", "service_id": None, "service": None,
            "custom_title": "Help for Lee's mare", "details": "Call me on 555-0100", "note": "Gate code 4411",
            "preferred_timing": {"mode": "day", "day": "2099-01-04"}, "respond_by": _at(days=3),
            "requester_user_id": uid, "requester_name": "Lee Leaver", "requested_as": "owner", "status": "requested",
            "visit_id": None, "operation_id": None, "version": 1, "created_at": THEN, "updated_at": THEN, **over}


def _planned(rid, provider="p-1", barn="b_far", *, day="2099-01-04", horse="h-1", **over):
    """The visit a plan wrote for a request and never recorded on it: the process stopped in between."""
    return {"id": f"pvisit-{rid}", "operation_id": f"booking-{rid}", "provider_user_id": provider, "barn_id": barn,
            "horse_ids": [horse], "category": "vet", "service": "Spring vaccinations",
            "timing": {"mode": "day", "day": day}, "timing_history": [], "status": "planned", "results": [],
            "revision": 0, "created_at": THEN, "updated_at": THEN, **over}


@pytest.mark.parametrize("over", [{"status": "declined", "decision_reason": "Fully booked"}, {"status": "planned"},
                                  {"status": "lapsed"}, {"respond_by": _at(days=-1)}],
                         ids=["declined", "planned", "lapsed", "past-its-deadline"])
def test_one_that_is_no_longer_open_keeps_how_it_ended_and_loses_the_name_and_the_words(over):
    async def check(db):
        row = _booking(**over)
        await db[REQUESTS].insert_one(dict(row))
        await pbr.forget_person(db, "u-1")
        assert await db[REQUESTS].find_one({}, {"_id": 0}) == {**row, **GONE}
        assert await db[REQUESTS].count_documents(pbr.unforgotten("u-1")) == 0
    run_db(check)


def test_a_visit_with_results_on_it_is_the_providers_and_stays():
    async def check(db):
        await db[REQUESTS].insert_one(_booking(status="accepted"))
        visit = _planned("r", results=[{"horse_id": "h-1", "outcome": "done"}])
        await db[VISITS].insert_one(dict(visit))
        assert await db[VISITS].count_documents((await pbr.copies(db, "u-1"))[VISITS][0]) == 0
        await pbr.forget_person(db, "u-1")
        assert await db[VISITS].find_one({}, {"_id": 0}) == visit
        row = await db[REQUESTS].find_one({})
        assert (row["status"], pbr.CANCEL_DUE in row) == ("withdrawn", False)
    run_db(check)


def test_a_visit_that_cannot_be_cancelled_never_stops_the_deletion_and_the_hourly_pass_cancels_it(monkeypatch):
    real = pbr.pv.cancel

    async def unreachable(*args, **kwargs):
        raise RuntimeError("synthetic database failure")

    async def check(db):
        await db.users.insert_one(dict(LEE))
        await db[REQUESTS].insert_one(_booking(status="accepted"))
        await db[VISITS].insert_one(_planned("r"))

        async def now():
            row = await db[REQUESTS].find_one({})
            return row["status"], row.get(pbr.CANCEL_DUE), (await db[VISITS].find_one({}))["status"]
        monkeypatch.setattr(pbr.pv, "cancel", unreachable)
        await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        assert (await db.users.find_one({"id": "u-1"}))["account_status"] == "deleted"
        assert await now() == ("withdrawn", True, "planned")
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert (counts["requests_open"], counts["requests_cleared"], counts["failed"]) == (1, 0, 1)
        monkeypatch.setattr(pbr.pv, "cancel", real)
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert (counts["requests_open"], counts["requests_cleared"], counts["failed"]) == (1, 1, 0)
        assert await now() == ("withdrawn", None, "cancelled")
        assert (await al.finish_removals_of_deleted_accounts(db))["requests_open"] == 0
    run_db(check)


class _DeclinedFirst:
    """The database, with the provider's decline landing just before the deletion's first write to the request."""
    ANSWER = {"status": "declined", "decision_reason": "Fully booked", "version": 2, "updated_at": THEN}

    def __init__(self, db):
        self._db, self.landed = db, False

    def __getitem__(self, name):
        outer, real = self, self._db[name]
        if name != REQUESTS:
            return real

        class _Requests:
            find, update_many = real.find, real.update_many

            async def update_one(self, *args, **kwargs):
                if not outer.landed:
                    outer.landed = True
                    await real.update_one({"id": "r"}, {"$set": outer.ANSWER})
                return await real.update_one(*args, **kwargs)
        return _Requests()


def test_a_decline_that_lands_first_stands_and_the_words_still_go():
    async def check(db):
        row = _booking()
        await db[REQUESTS].insert_one(dict(row))
        await db[VISITS].insert_one(_planned("r"))
        through = _DeclinedFirst(db)
        await pbr.forget_person(through, "u-1")
        assert through.landed
        assert await db[REQUESTS].find_one({}, {"_id": 0}) == {**row, **_DeclinedFirst.ANSWER, **GONE}
        assert (await db[VISITS].find_one({}))["status"] == "planned"   # only a withdrawal takes a visit with it
    run_db(check)


# ---- declining a request to join -------------------------------------------------------------------------------------

JOIN = bj.COLLECTION
BOSS = {"id": "m-1", "barn_id": "b_far", "role": "barn_manager", "full_name": "Mo Manager", "email": "mo@example.com",
        "account_status": "active", "role_status": "active"}


def _join():
    return {"id": "j", "barn_id": "b_far", "barn_name": "Far Barn", "user_id": "u-1", "requester_name": "Lee Leaver",
            "requester_email": "lee@example.com", "role": "rider", "message": None, "status": "pending",
            "created_at": THEN}


def test_a_decline_never_writes_over_a_request_withdrawn_while_it_was_being_declined(monkeypatch):
    real = bj.te.claim_join

    async def check(db):
        await db.users.insert_one(dict(LEE))
        await db[JOIN].insert_one(_join())

        async def then_deleted(handle, row):
            await real(handle, row)
            await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        monkeypatch.setattr(bj.te, "claim_join", then_deleted)
        with pytest.raises(HTTPException) as refused:
            await bj.decide(db, BOSS, "j", approve=False, reason="We are full")
        assert (refused.value.status_code, refused.value.detail) == (409, "This request has already been answered")
        row = await db[JOIN].find_one({}, {"_id": 0})
        assert (row["status"], row["requester_name"]) == ("withdrawn", NAME)
        assert "decided_by_user_id" not in row and "decline_reason" not in row
    run_db(check)


def test_a_decline_with_nothing_in_its_way_is_saved_as_before():
    async def check(db):
        await db[JOIN].insert_one(_join())
        out = await bj.decide(db, BOSS, "j", approve=False, reason="We are full")
        assert (out["status"], out["decided_by_user_id"]) == ("declined", "m-1")
        with pytest.raises(HTTPException) as again:
            await bj.decide(db, BOSS, "j", approve=False)
        assert again.value.status_code == 409
    run_db(check)
