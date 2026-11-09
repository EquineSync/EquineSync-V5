"""FF-07-R002 slice R: a lessee's planned rides (founder, 3 Nov 2026), dormant behind HLC_FEATURES=planned_rides.

- The lessee of an active lease books a ride for themselves (barn management may book on their behalf); the lease's
  rights decide (permits ride); the owner is told of every booking and cancellation.
- Less notice than the lease asks for is allowed and flagged to the owner (founder); a per-week limit counts over a
  rolling 7 days and refuses a ride beyond it.
- Booking is fenced like a lesson: a recorded overlap with a lesson or another planned ride on the horse refuses it
  (409 horse_busy), and a Safety Stop on the horse refuses it; a cancelled ride frees the time.
- Switch off: every route is absent.

Real Mongo (the booking is one snapshot transaction); the authenticated dependency is synthetic.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core import audit, hlc_features, lease_terms  # noqa: E402
from core import leasee_grants as lg  # noqa: E402
from core import planned_rides  # noqa: E402
from routes.planned_rides import build_router  # noqa: E402
from test_onboarding_recovery_commands import run_db  # noqa: E402

BARN = "barn-1"
OWNER = {"id": "owner-1", "role": "horse_owner", "barn_id": BARN, "email": "olive@example.com", "full_name": "Olive"}
LESSEE = {"id": "lessee-1", "role": "horse_owner", "barn_id": BARN, "email": "lee@example.com", "full_name": "Lee",
          "account_status": "active"}
MANAGER = {"id": "mgr-1", "role": "barn_manager", "barn_id": BARN, "email": "m@example.com", "full_name": "Mo"}
STRANGER = {"id": "rider-9", "role": "rider", "barn_id": BARN, "email": "r9@example.com", "minor_status": "adult"}
HORSE = {"id": "h-bella", "barn_id": BARN, "name": "Bella", "primary_owner_id": "owner-1", "lessee_user_ids": ["lessee-1"]}
TERMS = lease_terms.clean({"rights": {"riding": {"mode": "per_week", "rides_per_week": 2}},
                           "requirements": {"ride_notice_hours": 24}})


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    async def noop(**kwargs):
        return None
    monkeypatch.setattr(audit, "record", noop)
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.PLANNED_RIDES)


async def _seed(db, terms=TERMS):
    await db.users.insert_many([dict(u) for u in (OWNER, LESSEE, MANAGER, STRANGER)])
    await db.horses.insert_one(dict(HORSE))
    # These tests book relative to now, and an overlap is only checked inside one barn day: a booking that crosses
    # barn midnight comes back "unknown", not refused. So the barn's clock is set so that now is around midday there,
    # at whatever hour this runs (Etc/GMT-N is N hours ahead of UTC), as test_lesson_planned_ride_busy does.
    ahead = 12 - datetime.now(timezone.utc).hour
    await db.barns.insert_one({"id": BARN, "name": "Barn", "timezone": f"Etc/GMT{-ahead:+d}"})
    grant = lg.new_grant(horse=HORSE, grantor=OWNER, grantor_kind="owner", grantee_user_id="lessee-1",
                         grantee_email=LESSEE["email"], ends_at=None, note=None, now=lg.now_utc())
    grant["lease_terms_v2"] = terms
    await db[lg.COLLECTION].insert_one(grant)
    return grant["id"]


async def _call(db, user, method, path, body=None):
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=lambda: dict(user)), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, f"/api{path}", json=body)


def _at(hours):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).replace(microsecond=0).isoformat()


@pytest.mark.requires_mongo
def test_the_lessee_books_a_ride_the_owner_is_told_and_short_notice_is_flagged(_require_mongo):
    async def check(db):
        await _seed(db)
        made = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(48), "duration_min": 45})
        assert made.status_code == 200, made.text
        assert made.json()["ride"]["short_notice"] is False
        soon = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(5)})
        assert soon.status_code == 200 and soon.json()["ride"]["short_notice"] is True    # allowed and flagged
        told = [n for n in [n async for n in db.notifications.find({"user_id": "owner-1"})]]
        assert len(told) == 2 and any("less than the 24 hours' notice" in n["summary"] for n in told)
        mine = (await _call(db, LESSEE, "GET", "/horses/h-bella/planned-rides")).json()
        assert mine["count"] == 2
        assert (await _call(db, OWNER, "GET", "/horses/h-bella/planned-rides")).json()["count"] == 2
        assert (await _call(db, STRANGER, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(72)})).status_code == 403
    run_db(check)


@pytest.mark.requires_mongo
def test_the_rolling_seven_day_limit_refuses_a_ride_beyond_it(_require_mongo):
    async def check(db):
        await _seed(db)
        for hours in (30, 54):
            assert (await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(hours)})).status_code == 200
        third = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(100)})
        assert third.status_code == 409 and third.json()["detail"]["code"] == "ride_limit_reached"
        later = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(30 + 24 * 7 + 1)})
        assert later.status_code == 200                       # the first ride has left that 7-day window
    run_db(check)


@pytest.mark.requires_mongo
def test_a_ride_overlapping_a_lesson_or_another_ride_is_refused_and_cancelling_frees_the_time(_require_mongo):
    async def check(db):
        await _seed(db, lease_terms.clean({"rights": {"riding": {"mode": "unlimited"}}}))
        start = _at(48)
        await db.lessons.insert_one({"id": "les-1", "barn_id": BARN, "horse_id": "h-bella", "start_time": _at(72),
                                     "duration_min": 60, "status": "scheduled"})
        clash = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(72)})
        assert clash.status_code == 409 and clash.json()["detail"]["code"] == "horse_busy"
        assert "lesson" in clash.json()["detail"]["overlaps"][0]["with"]
        first = (await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": start})).json()["ride"]
        again = await _call(db, MANAGER, "POST", "/horses/h-bella/planned-rides",
                            {"start_time": start, "rider_user_id": "lessee-1"})
        assert again.status_code == 409 and "planned_ride" in again.json()["detail"]["overlaps"][0]["with"]
        assert (await _call(db, LESSEE, "POST", f"/horses/h-bella/planned-rides/{first['id']}/cancel")).status_code == 200
        assert (await _call(db, MANAGER, "POST", "/horses/h-bella/planned-rides",
                            {"start_time": start, "rider_user_id": "lessee-1"})).status_code == 200
    run_db(check)


@pytest.mark.requires_mongo
def test_a_safety_stop_refuses_booking_and_recording_a_ride(_require_mongo):
    async def check(db):
        await _seed(db)
        ride = (await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(48)})).json()["ride"]
        await db[planned_rides.COLLECTION].update_one({"id": ride["id"]}, {"$set": {"start_time": _at(-2)}})  # now past
        await db.safety_stops.insert_one({"id": "stop-1", "barn_id": BARN, "subject_id": "h-bella", "status": "active"})
        blocked = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(90)})
        assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "safety_stop"
        ridden = await _call(db, LESSEE, "POST", f"/horses/h-bella/planned-rides/{ride['id']}/outcome", {"ridden": True})
        assert ridden.status_code == 409
        not_ridden = await _call(db, LESSEE, "POST", f"/horses/h-bella/planned-rides/{ride['id']}/outcome", {"ridden": False})
        assert not_ridden.status_code == 200 and not_ridden.json()["ride"]["status"] == "not_ridden"
    run_db(check)


@pytest.mark.requires_mongo
def test_a_lease_without_riding_refuses_and_the_switch_off_hides_everything(_require_mongo, monkeypatch):
    async def check(db):
        await _seed(db, lease_terms.clean({"rights": {"riding": {"mode": "none"}, "lessons": True}}))
        refused = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(48)})
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "riding_not_granted"
        monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
        assert (await _call(db, LESSEE, "GET", "/horses/h-bella/planned-rides")).status_code == 404
    run_db(check)


def test_the_rolling_window_counts_any_seven_days():
    base = datetime(2026, 11, 3, tzinfo=timezone.utc)
    rides = [base, base + timedelta(days=3)]
    assert planned_rides.over_rolling_limit(rides, base + timedelta(days=5), 2) is True
    assert planned_rides.over_rolling_limit(rides, base + timedelta(days=7, hours=1), 2) is False
    assert planned_rides.over_rolling_limit(rides, base + timedelta(days=9, hours=23), 2) is False
    assert planned_rides.over_rolling_limit([base + timedelta(days=6)], base, 1) is True


@pytest.mark.requires_mongo
def test_times_are_stored_in_utc_and_the_owner_reads_them_in_the_barns_zone(_require_mongo):
    async def check(db):
        await _seed(db)
        await db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/New_York"}})
        start = (datetime.now(timezone.utc) + timedelta(days=3)).replace(hour=18, minute=0, second=0, microsecond=0)
        sent = start.astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat()        # the booker's own offset
        ride = (await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": sent})).json()["ride"]
        assert ride["start_time"] == start.isoformat()                                         # stored as UTC
        from zoneinfo import ZoneInfo
        barn_time = start.astimezone(ZoneInfo("America/New_York")).strftime("%H:%M")
        notice = await db.notifications.find_one({"user_id": "owner-1"})
        assert barn_time in notice["summary"]
    run_db(check)


@pytest.mark.requires_mongo
def test_an_outcome_waits_for_the_ride_and_strangers_change_nothing(_require_mongo):
    async def check(db):
        await _seed(db)
        ride = (await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(48)})).json()["ride"]
        early = await _call(db, LESSEE, "POST", f"/horses/h-bella/planned-rides/{ride['id']}/outcome", {"ridden": False})
        assert early.status_code == 409 and early.json()["detail"]["code"] == "not_yet"
        assert (await _call(db, STRANGER, "POST", f"/horses/h-bella/planned-rides/{ride['id']}/cancel")).status_code == 403
        await db[planned_rides.COLLECTION].update_one({"id": ride["id"]}, {"$set": {"start_time": _at(-1)}})
        assert (await _call(db, STRANGER, "POST", f"/horses/h-bella/planned-rides/{ride['id']}/outcome",
                            {"ridden": True})).status_code == 403
        assert (await _call(db, LESSEE, "POST", f"/horses/h-bella/planned-rides/{ride['id']}/outcome",
                            {"ridden": True})).json()["ride"]["status"] == "ridden"
    run_db(check)


@pytest.mark.requires_mongo
def test_a_retried_booking_answers_with_its_ride_and_management_books_for_the_lessee(_require_mongo):
    async def check(db):
        await _seed(db)
        body = {"start_time": _at(48), "rider_user_id": "lessee-1", "request_id": "pr-req-0001"}
        first = (await _call(db, MANAGER, "POST", "/horses/h-bella/planned-rides", body)).json()
        again = (await _call(db, MANAGER, "POST", "/horses/h-bella/planned-rides", body)).json()
        assert again["replayed"] is True and again["ride"]["id"] == first["ride"]["id"]
        assert await db[planned_rides.COLLECTION].count_documents({}) == 1
        owner = await db.notifications.find_one({"user_id": "owner-1"})
        assert owner["summary"].startswith("Barn management planned a ride for the lessee on ")
        assert await db.notifications.find_one({"user_id": "lessee-1", "event_type": "planned_ride.booked_for_you"})
    run_db(check)


@pytest.mark.requires_mongo
def test_a_ride_overlapping_the_riders_own_lesson_is_refused(_require_mongo):
    async def check(db):
        await _seed(db, lease_terms.clean({"rights": {"riding": {"mode": "unlimited"}}}))
        await db.riders.insert_one({"id": "rider-row-1", "barn_id": BARN, "user_id": "lessee-1"})
        await db.lessons.insert_one({"id": "les-2", "barn_id": BARN, "rider_id": "rider-row-1", "horse_id": "h-other",
                                     "start_time": _at(60), "duration_min": 60, "status": "scheduled"})
        busy = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(60)})
        assert busy.status_code == 409 and busy.json()["detail"]["code"] == "rider_busy"
    run_db(check)


@pytest.mark.requires_mongo
def test_the_list_says_who_may_plan_a_ride(_require_mongo):
    async def check(db):
        await _seed(db)
        assert (await _call(db, LESSEE, "GET", "/horses/h-bella/planned-rides")).json()["can_plan"] is True
        # The screen books as the viewer, so management (who books for a lessee through the API) gets no form.
        manager = (await _call(db, MANAGER, "GET", "/horses/h-bella/planned-rides")).json()
        assert manager["can_plan"] is False and manager["viewer_manages"] is True
        owner = (await _call(db, OWNER, "GET", "/horses/h-bella/planned-rides")).json()
        assert owner["can_plan"] is False and owner["viewer_manages"] is False
        # Anyone else would read an empty list as "no rides", so they are refused and the panel hides.
        assert (await _call(db, STRANGER, "GET", "/horses/h-bella/planned-rides")).status_code == 403
    run_db(check)


@pytest.mark.requires_mongo
def test_c76_the_limit_counts_rides_across_a_renewal_of_the_lease(_require_mongo):
    """Founder C76 (3 Nov): the same arrangement continuing does not restart the rolling 7-day count."""
    async def check(db):
        old = await _seed(db)
        for hours in (30, 54):
            assert (await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(hours)})).status_code == 200
        await db[lg.COLLECTION].update_one({"id": old}, {"$set": {"status": "expired"}})       # the old lease ends
        renewal = lg.new_grant(horse=HORSE, grantor=OWNER, grantor_kind="owner", grantee_user_id="lessee-1",
                               grantee_email=LESSEE["email"], ends_at=None, note=None, now=lg.now_utc())
        renewal["lease_terms_v2"] = TERMS
        await db[lg.COLLECTION].insert_one(renewal)
        third = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(100)})
        assert third.status_code == 409 and third.json()["detail"]["code"] == "ride_limit_reached"
    run_db(check)


@pytest.mark.requires_mongo
def test_c74_a_cancellation_records_whether_it_fell_inside_the_notice_window(_require_mongo):
    """Founder C74: Finance charges a per-ride lease from these facts (ridden; a late cancel at the owner's choice)."""
    async def check(db):
        await _seed(db)
        soon = (await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(10)})).json()["ride"]
        later = (await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(60)})).json()["ride"]
        late = (await _call(db, LESSEE, "POST", f"/horses/h-bella/planned-rides/{soon['id']}/cancel")).json()["ride"]
        early = (await _call(db, LESSEE, "POST", f"/horses/h-bella/planned-rides/{later['id']}/cancel")).json()["ride"]
        assert late["cancelled_inside_notice"] is True and late["cancelled_at"]
        assert early["cancelled_inside_notice"] is False
        assert later["notice_hours_required"] == 24
    run_db(check)


@pytest.mark.requires_mongo
def test_a_lease_that_ends_cancels_its_rides_still_to_come_and_never_as_a_late_cancel(_require_mongo):
    async def check(db):
        lease = await _seed(db)
        ride = (await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(10)})).json()["ride"]
        row = await db[lg.COLLECTION].find_one({"id": lease}, {"_id": 0})
        await lg.revoke(db, grant_row=row, actor=OWNER, reason="lease ended early")
        ended = await db[planned_rides.COLLECTION].find_one({"id": ride["id"]})
        assert (ended["status"], ended["cancelled_reason"], ended["cancelled_inside_notice"]) == ("cancelled", "lease_ended", False)
        # The screen shows the reason, so nobody reads the lease's end as a late cancel.
        listed = (await _call(db, OWNER, "GET", "/horses/h-bella/planned-rides")).json()["items"]
        assert [(r["id"], r["cancelled_reason"]) for r in listed] == [(ride["id"], "lease_ended")]
    run_db(check)


@pytest.mark.requires_mongo
def test_another_lessees_rides_never_count_and_the_window_edges(_require_mongo):
    async def check(db):
        await _seed(db)
        other = {"id": "lessee-2", "role": "horse_owner", "barn_id": BARN, "email": "l2@example.com"}
        await db.users.insert_one(dict(other))
        await db.horses.update_one({"id": "h-bella"}, {"$push": {"lessee_user_ids": "lessee-2"}})
        second = lg.new_grant(horse=HORSE, grantor=OWNER, grantor_kind="owner", grantee_user_id="lessee-2",
                              grantee_email=other["email"], ends_at=None, note=None, now=lg.now_utc())
        second["lease_terms_v2"] = lease_terms.clean({"rights": {"riding": {"mode": "unlimited"}}})
        await db[lg.COLLECTION].insert_one(second)
        for hours in (30, 54, 78):
            assert (await _call(db, other, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(hours)})).status_code == 200
        for hours in (102, 126):          # the first lessee's own limit of 2 is untouched by the other's rides
            assert (await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(hours)})).status_code == 200
        free = (await _call(db, other, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(150)})).json()["ride"]
        assert (await _call(db, other, "POST", f"/horses/h-bella/planned-rides/{free['id']}/cancel")).json()["ride"]["cancelled_inside_notice"] is False
        passed = (await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(300)})).json()["ride"]
        await db[planned_rides.COLLECTION].update_one({"id": passed["id"]}, {"$set": {"start_time": _at(-1)}})
        assert (await _call(db, LESSEE, "POST", f"/horses/h-bella/planned-rides/{passed['id']}/cancel")).json()["ride"]["cancelled_inside_notice"] is True
    run_db(check)


@pytest.mark.requires_mongo
def test_expiry_ends_rides_still_to_come_keeps_a_started_ride_and_no_ride_is_booked_past_the_lease(_require_mongo):
    async def check(db):
        lease = await _seed(db)
        ends = _at(30)
        await db[lg.COLLECTION].update_one({"id": lease}, {"$set": {"ends_at": ends}})
        after = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(40)})
        assert after.status_code == 409 and after.json()["detail"]["code"] == "after_lease_ends"
        future = (await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(20)})).json()["ride"]
        started = (await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(10)})).json()["ride"]
        await db[planned_rides.COLLECTION].update_one({"id": started["id"]}, {"$set": {"start_time": _at(-1)}})
        result = await lg.run_expiry_pass(db, barn_id=BARN, now=datetime.now(timezone.utc) + timedelta(hours=31))
        assert result["expired"] == 1
        assert (await db[planned_rides.COLLECTION].find_one({"id": future["id"]}))["status"] == "planned"   # pass ran at +31h
        await db[planned_rides.COLLECTION].update_one({"id": future["id"]}, {"$set": {"start_time": _at(5)}})
        assert await planned_rides.end_lease_rides(db, lease_id=lease) == 1
        assert (await db[planned_rides.COLLECTION].find_one({"id": future["id"]}))["cancelled_reason"] == "lease_ended"
        assert (await db[planned_rides.COLLECTION].find_one({"id": started["id"]}))["status"] == "planned"   # started: kept
    run_db(check)


def test_a_failure_ending_rides_never_fails_the_revoke(monkeypatch):
    import asyncio
    import test_leasee_grants as fd08t
    async def boom(*args, **kwargs):
        raise RuntimeError("store unavailable")
    monkeypatch.setattr(planned_rides, "end_lease_rides", boom)
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]["id"]
    row = fd08t._grant_row(db, gid)
    assert asyncio.run(lg.revoke(db, grant_row=row, actor=fd08t.OWNER, reason="ended"))["status"] == "revoked"
