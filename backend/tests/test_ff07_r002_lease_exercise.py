"""FF-07-R002: the lease's exercise minimum, as the owner sees it (founder checklist, 3 Nov 2026: "the horse must be
ridden or worked at least N times a week; it uses the same planned-ride schedule, and the owner can see it").

A read only: rides recorded ridden in the last rolling 7 days and planned rides in the next 7, on the lessee's leases
of the horse, against the minimum. Owner and management see every lessee; a lessee sees their own; others are refused.
"""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "backend", ROOT / "backend" / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core import lease_terms  # noqa: E402
from core import leasee_grants as lg  # noqa: E402
from core import planned_rides  # noqa: E402
import test_ff07_r002_planned_rides as rides_t  # noqa: E402
from test_ff07_r002_planned_rides import LESSEE, MANAGER, OWNER, STRANGER, _at, _call, _seed  # noqa: E402
from test_onboarding_recovery_commands import run_db  # noqa: E402

_env = rides_t._env
PATH = "/horses/h-bella/planned-rides/exercise"
TERMS = lease_terms.clean({"rights": {"riding": {"mode": "unlimited"}},
                           "requirements": {"exercise_minimum_per_week": 3}})


async def _ride(db, lease_id, hours, status, rider="lessee-1"):
    await db[planned_rides.COLLECTION].insert_one({
        "id": f"pr_{hours}_{status}_{lease_id[-4:]}", "barn_id": "barn-1", "horse_id": "h-bella", "lease_id": lease_id,
        "rider_user_id": rider, "start_time": _at(hours), "duration_min": 60, "status": status})


@pytest.mark.requires_mongo
def test_the_owner_sees_rides_ridden_against_the_minimum(_require_mongo):
    async def check(db):
        lease = await _seed(db, terms=TERMS)
        for hours, status in ((-30, "ridden"), (-100, "ridden"), (-200, "ridden"),   # the last is 8+ days ago
                              (-50, "not_ridden"), (-60, "cancelled"), (20, "planned"), (300, "planned")):
            await _ride(db, lease, hours, status)
        await _ride(db, lease, -10, "ridden", rider="kid-1")    # a minor the lease covers rides on it too
        body = (await _call(db, OWNER, "GET", PATH)).json()
        [row] = body["items"]
        assert (row["minimum_per_week"], row["ridden_last_7_days"], row["planned_next_7_days"], row["met"]) == (3, 3, 1, True)
        assert (await _call(db, MANAGER, "GET", PATH)).json()["items"][0]["ridden_last_7_days"] == 3
        assert (await _call(db, LESSEE, "GET", PATH)).json()["items"][0]["lessee_user_id"] == "lessee-1"
        assert (await _call(db, STRANGER, "GET", PATH)).status_code == 403
    run_db(check)


@pytest.mark.requires_mongo
def test_a_renewal_counts_the_rides_on_the_earlier_lease_and_no_minimum_shows_nothing(_require_mongo):
    async def check(db):
        old = await _seed(db, terms=TERMS)
        await db[lg.COLLECTION].update_one({"id": old}, {"$set": {"status": lg.STATUS_EXPIRED,
                                                                  "ends_at": (lg.now_utc() - timedelta(days=2)).isoformat()}})
        renewal = lg.new_grant(horse=rides_t.HORSE, grantor=OWNER, grantor_kind="owner", grantee_user_id="lessee-1",
                               grantee_email=LESSEE["email"], ends_at=None, note=None, now=lg.now_utc())
        renewal["lease_terms_v2"] = TERMS
        await db[lg.COLLECTION].insert_one(renewal)
        await _ride(db, old, -96, "ridden")
        await _ride(db, renewal["id"], -20, "ridden")
        row = (await _call(db, OWNER, "GET", PATH)).json()["items"][0]
        assert (row["ridden_last_7_days"], row["met"], row["lease_id"]) == (2, False, renewal["id"])
        await db[lg.COLLECTION].update_one({"id": renewal["id"]}, {"$set": {
            "lease_terms_v2": lease_terms.clean({"rights": {"riding": {"mode": "unlimited"}}})}})
        assert (await _call(db, OWNER, "GET", PATH)).json()["items"] == []
    run_db(check)
