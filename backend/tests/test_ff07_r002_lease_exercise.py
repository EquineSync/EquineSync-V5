"""FF-07-R002: the lease's exercise minimum, as the owner sees it (founder checklist, 3 Nov 2026: "the horse must be
ridden or worked at least N times a week; it uses the same planned-ride schedule, and the owner can see it").

Lead ruling, 3 Nov: every session counts where the horse was ridden or worked while the lease was in effect, by kind:
planned rides recorded ridden, and lessons and training sessions that took place (completed, or past their start and
not cancelled). Upcoming: planned rides on the horse, and lessons booked on it for the lessee. Counts only. Owner and
management see every lessee; a lessee sees their own; others are refused.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "backend", ROOT / "backend" / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core import lease_terms  # noqa: E402
from core import leasee_grants as lg  # noqa: E402
from core import planned_rides  # noqa: E402
import test_ff07_r002_planned_rides as rides_t  # noqa: E402
from test_ff07_r002_planned_rides import BARN, LESSEE, MANAGER, OWNER, STRANGER, _at, _call, _seed  # noqa: E402
from test_onboarding_recovery_commands import run_db  # noqa: E402

_env = rides_t._env
PATH = "/horses/h-bella/planned-rides/exercise"
TERMS = lease_terms.clean({"rights": {"riding": {"mode": "unlimited"}},
                           "requirements": {"exercise_minimum_per_week": 4}})


async def _ride(db, lease_id, hours, status, rider="lessee-1"):
    await db[planned_rides.COLLECTION].insert_one({
        "id": f"pr_{hours}_{status}_{rider}", "barn_id": BARN, "horse_id": "h-bella", "lease_id": lease_id,
        "rider_user_id": rider, "start_time": _at(hours), "duration_min": 60, "status": status})


def _day(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).date().isoformat()


async def _backdate(db, lease_id, days=30):
    began = (lg.now_utc() - timedelta(days=days)).isoformat()
    await db[lg.COLLECTION].update_one({"id": lease_id}, {"$set": {"created_at": began, "activated_at": began},
                                                          "$unset": {"starts_on": ""}})


@pytest.mark.requires_mongo
def test_every_session_the_horse_was_worked_counts_by_kind(_require_mongo):
    async def check(db):
        lease = await _seed(db, terms=TERMS)
        await _backdate(db, lease)
        for hours, status in ((-30, "ridden"), (-200, "ridden"), (-50, "not_ridden"), (-60, "cancelled"), (20, "planned")):
            await _ride(db, lease, hours, status)
        await _ride(db, "another-lease", -40, "ridden", rider="rider-7")   # another rider's ride on the horse counts
        await db.riders.insert_one({"id": "rec-lee", "barn_id": BARN, "user_id": "lessee-1"})
        await db.lessons.insert_many([
            {"id": "l-done", "barn_id": BARN, "horse_id": "h-bella", "rider_id": "rec-x", "start_time": _at(-20), "status": "completed"},
            {"id": "l-past", "barn_id": BARN, "horse_id": "h-bella", "rider_id": "rec-x", "start_time": _at(-5), "status": "scheduled"},
            {"id": "l-off", "barn_id": BARN, "horse_id": "h-bella", "rider_id": "rec-x", "start_time": _at(-8), "status": "cancelled"},
            {"id": "l-sub", "barn_id": BARN, "horse_id": "h-other", "substitute_horse_id": "h-bella", "rider_id": "rec-x",
             "start_time": _at(-9), "status": "scheduled"},
            {"id": "l-moved", "barn_id": BARN, "horse_id": "h-bella", "substitute_horse_id": "h-other", "rider_id": "rec-x",
             "start_time": _at(-9), "status": "scheduled"},
            {"id": "l-mine", "barn_id": BARN, "horse_id": "h-bella", "rider_id": "rec-lee", "start_time": _at(30), "status": "scheduled"},
            {"id": "l-theirs", "barn_id": BARN, "horse_id": "h-bella", "rider_id": "rec-x", "start_time": _at(30), "status": "scheduled"}])
        await db.training.insert_many([
            {"id": "t-1", "barn_id": BARN, "horse_id": "h-bella", "date": _day(-2)},
            {"id": "t-off", "barn_id": BARN, "horse_id": "h-bella", "date": _day(-1), "cancelled": True},
            {"id": "t-old", "barn_id": BARN, "horse_id": "h-bella", "date": _day(-12)},
            {"id": "t-next", "barn_id": BARN, "horse_id": "h-bella", "date": _day(3)}])
        [row] = (await _call(db, OWNER, "GET", PATH)).json()["items"]
        assert row["worked_last_7_days"] == {"planned_rides": 2, "lessons": 3, "training": 1, "total": 6}
        assert row["upcoming_next_7_days"] == {"planned_rides": 1, "lessons": 1}
        assert (row["minimum_per_week"], row["met"], row["lease_id"]) == (4, True, lease)
        # Counts only: nobody who rode or taught is named.
        assert not ({"rider_id", "trainer_id", "rider_user_id"} & set(str(row).split("'")))
        assert (await _call(db, MANAGER, "GET", PATH)).json()["items"][0]["worked_last_7_days"]["total"] == 6
        assert (await _call(db, LESSEE, "GET", PATH)).json()["items"][0]["lessee_user_id"] == "lessee-1"
        assert (await _call(db, STRANGER, "GET", PATH)).status_code == 403
    run_db(check)


@pytest.mark.requires_mongo
def test_only_sessions_since_the_lease_began_count_and_a_renewal_continues_it(_require_mongo):
    async def check(db):
        old = await _seed(db, terms=TERMS)
        await _backdate(db, old, days=4)
        await db[lg.COLLECTION].update_one({"id": old}, {"$set": {"status": lg.STATUS_EXPIRED,
                                                                  "ends_at": (lg.now_utc() - timedelta(days=1)).isoformat()}})
        renewal = lg.new_grant(horse=rides_t.HORSE, grantor=OWNER, grantor_kind="owner", grantee_user_id="lessee-1",
                               grantee_email=LESSEE["email"], ends_at=None, note=None, now=lg.now_utc())
        renewal["lease_terms_v2"] = TERMS
        await db[lg.COLLECTION].insert_one(renewal)
        await _ride(db, old, -24 * 5, "ridden")    # before the first lease began: not counted
        await _ride(db, old, -24 * 3, "ridden")    # under the earlier lease of the same arrangement: counted
        await _ride(db, renewal["id"], -2, "ridden")
        row = (await _call(db, OWNER, "GET", PATH)).json()["items"][0]
        assert (row["worked_last_7_days"]["total"], row["met"], row["lease_id"]) == (2, False, renewal["id"])
        await db[lg.COLLECTION].update_one({"id": renewal["id"]}, {"$set": {
            "lease_terms_v2": lease_terms.clean({"rights": {"riding": {"mode": "unlimited"}}})}})
        assert (await _call(db, OWNER, "GET", PATH)).json()["items"] == []
    run_db(check)


@pytest.mark.requires_mongo
def test_a_lease_left_in_another_barn_is_not_shown(_require_mongo):
    async def check(db):
        lease = await _seed(db, terms=TERMS)
        await db[lg.COLLECTION].update_one({"id": lease}, {"$set": {"barn_id": "barn-old"}})
        assert (await _call(db, OWNER, "GET", PATH)).json()["items"] == []
    run_db(check)



@pytest.mark.requires_mongo
def test_the_recorded_start_day_and_a_pending_invite_set_the_window_right(_require_mongo):
    async def check(db):
        lease = await _seed(db, terms=TERMS)
        # Recorded today, but the lease's terms say it started three days ago: those days count.
        await db[lg.COLLECTION].update_one({"id": lease}, {"$set": {"lease_terms": {"starts_on": _day(-3)}}})
        await _ride(db, lease, -24 * 2, "ridden")
        await _ride(db, lease, -24 * 5, "ridden")   # before the recorded start: not counted
        # An invitation that never took effect does not move the start earlier.
        stale = lg.new_grant(horse=rides_t.HORSE, grantor=OWNER, grantor_kind="owner", grantee_user_id="lessee-1",
                             grantee_email=LESSEE["email"], ends_at=None, note=None, now=lg.now_utc() - timedelta(days=30))
        stale.update({"status": lg.STATUS_PENDING, "created_at": (lg.now_utc() - timedelta(days=30)).isoformat(),
                      "lease_terms": {"starts_on": _day(-30)}})   # an invitation carries its proposed start day
        stale.pop("activated_at", None)
        revoked = dict(stale, id="hag_never_started", status=lg.STATUS_REVOKED)   # revoked before it took effect
        await db[lg.COLLECTION].insert_one(revoked)
        await db[lg.COLLECTION].insert_one(stale)
        # A lesson stored with a space before its time is read at that time, not as a bare day.
        # Written on the barn's clock (a time with no offset is read on it), whatever zone _seed set.
        barn = await db.barns.find_one({"id": BARN})
        when = (datetime.now(timezone.utc) - timedelta(hours=3)).astimezone(ZoneInfo(barn["timezone"])).strftime("%Y-%m-%d %H:%M")
        await db.lessons.insert_one({"id": "l-space", "barn_id": BARN, "horse_id": "h-bella", "rider_id": "rec-x",
                                     "start_time": when, "status": "scheduled"})
        row = (await _call(db, OWNER, "GET", PATH)).json()["items"][0]
        assert row["worked_last_7_days"] == {"planned_rides": 1, "lessons": 1, "training": 0, "total": 2}
    run_db(check)


@pytest.mark.requires_mongo
def test_a_busy_horses_old_history_never_crowds_out_this_week(_require_mongo):
    async def check(db):
        from core import lease_exercise
        lease = await _seed(db, terms=TERMS)
        await _backdate(db, lease, days=400)
        old = [{"id": f"l-old-{i}", "barn_id": BARN, "horse_id": "h-bella", "rider_id": "rec-x",
                "start_time": (datetime.now(timezone.utc) - timedelta(days=30 + i % 300)).isoformat(), "status": "completed"}
               for i in range(lease_exercise.ROW_LIMIT + 50)]
        await db.lessons.insert_many(old)
        await db.lessons.insert_one({"id": "l-now", "barn_id": BARN, "horse_id": "h-bella", "rider_id": "rec-x",
                                     "start_time": _at(-4), "status": "completed"})
        row = (await _call(db, OWNER, "GET", PATH)).json()["items"][0]
        assert row["worked_last_7_days"]["lessons"] == 1
    run_db(check)
