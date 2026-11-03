"""Founder C80 (3 Nov 2026): a guardian's lease covers the minors they are a verified guardian of, for every use the
lease grants its lessee.

- lease_terms.permits answers a covered minor from the guardian's lease rights (role "lessee_minor"), through the same
  standing-guardian check HLC notices use; a link that no longer stands covers nothing.
- Planned rides: a covered minor books on the guardian's lease (or the guardian books for them), counting toward the
  same rolling limit; the guardian sees and may cancel those rides.

Real Mongo; the minor rules are resolved as the message path resolves them (stubbed), the link check is real.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "backend", ROOT / "backend" / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core import lease_terms  # noqa: E402
from core import minor_communication as mc  # noqa: E402
from core import planned_rides  # noqa: E402
import test_ff07_r002_planned_rides as rides_t  # noqa: E402
from test_ff07_r002_planned_rides import BARN, LESSEE, OWNER, _at, _call, _seed  # noqa: E402,F401
from test_onboarding_recovery_commands import run_db  # noqa: E402

_env = rides_t._env   # the same switch and audit stub as the planned-rides tests
KID = {"id": "kid-1", "role": "rider", "barn_id": BARN, "email": "kid@example.com", "full_name": "Kit",
       "account_status": "active"}
OTHER_KID = {"id": "kid-2", "role": "rider", "barn_id": BARN, "email": "kid2@example.com", "account_status": "active"}


async def _minor(db, monkeypatch, *, link_status="active", guardian="lessee-1", uid="kid-1"):
    await db.users.insert_one(dict(KID if uid == "kid-1" else OTHER_KID))
    await db.student_profiles.insert_one({"id": f"sp-{uid}", "barn_id": BARN, "user_id": uid})
    await db.guardian_links.insert_one({"id": f"gl-{uid}", "student_profile_id": f"sp-{uid}", "guardian_user_id": guardian,
                                        "barn_id": BARN, "status": link_status, "authority_scopes": ["COMMUNICATION"]})
    table = getattr(_minor, "table", {})
    table[uid] = {"rule": mc.RULE_GUARDIAN_ONLY, "guardian_user_ids": [guardian], "minor_status": "minor_under_13"}
    _minor.table = table

    async def resolve(db_, *, barn_id, user_ids):
        return [{"user_id": u, "student_profile_id": f"sp-{u}", **_minor.table[u]} for u in user_ids if u in _minor.table]
    monkeypatch.setattr(mc, "resolve_minor_recipients", resolve)


@pytest.fixture(autouse=True)
def _reset_table():
    _minor.table = {}


async def _permits(db, person, use):
    return await lease_terms.permits(db, horse_id="h-bella", person_user_id=person, use=use)


@pytest.mark.requires_mongo
def test_a_covered_minor_is_answered_from_the_guardians_lease(_require_mongo, monkeypatch):
    async def check(db):
        lease = await _seed(db, terms=lease_terms.clean({"rights": {"riding": {"mode": "per_week", "rides_per_week": 2},
                                                                    "lessons": False}}))
        await _minor(db, monkeypatch)
        ride = await _permits(db, "kid-1", "ride")
        assert ride == {"restricted": True, "role": "lessee_minor", "allowed": True, "rides_per_week": 2,
                        "independent": True, "lease_id": lease, "lessee_user_id": "lessee-1"}
        lesson = await _permits(db, "kid-1", "lesson")
        assert (lesson["role"], lesson["allowed"], lesson["reason"]) == ("lessee_minor", False, "lessons_not_granted")
        # Not the guardian's minor: still another rider under the lease.
        assert (await _permits(db, "rider-9", "ride"))["role"] == "other"
    run_db(check)


@pytest.mark.requires_mongo
def test_a_link_that_no_longer_stands_covers_nothing(_require_mongo, monkeypatch):
    async def check(db):
        await _seed(db)
        await _minor(db, monkeypatch, link_status="suspended")
        answer = await _permits(db, "kid-1", "ride")
        assert answer["role"] == "other" and answer["allowed"] is False
    run_db(check)


@pytest.mark.requires_mongo
def test_a_guardians_lease_without_terms_limits_nothing_for_the_minor(_require_mongo, monkeypatch):
    async def check(db):
        await _seed(db)   # the guardian's lease carries terms; another lease on the horse without them is the guardian's
        await db.horse_access_grants.update_many({}, {"$unset": {"lease_terms_v2": ""}})
        from core import leasee_grants as lg
        other = lg.new_grant(horse=rides_t.HORSE, grantor=OWNER, grantor_kind="owner", grantee_user_id="lessee-9",
                             grantee_email="l9@example.com", ends_at=None, note=None, now=lg.now_utc())
        other["lease_terms_v2"] = lease_terms.clean({"rights": {"riding": {"mode": "none"}}})
        await db[lg.COLLECTION].insert_one(other)
        await _minor(db, monkeypatch)
        assert await _permits(db, "kid-1", "ride") == {"restricted": False, "allowed": True, "role": "lessee_minor"}
    run_db(check)


@pytest.mark.requires_mongo
def test_a_minor_books_on_the_guardians_lease_and_shares_its_limit(_require_mongo, monkeypatch):
    async def check(db):
        await _seed(db)   # 2 rides in any 7 days, 24 hours' notice
        await _minor(db, monkeypatch)
        # Before booking anything, the minor reads the list and may plan (the panel shows its form).
        first = (await _call(db, KID, "GET", "/horses/h-bella/planned-rides")).json()
        assert first["can_plan"] is True and first["count"] == 0
        mine = await _call(db, KID, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(48)})
        assert mine.status_code == 200, mine.text
        assert (await db[planned_rides.COLLECTION].find_one({"id": mine.json()["ride"]["id"]}))["lessee_user_id"] == "lessee-1"
        for_kid = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides",
                              {"start_time": _at(72), "rider_user_id": "kid-1"})
        assert for_kid.status_code == 200, for_kid.text
        # The guardian's own ride is the third on the same lease in 7 days.
        third = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(96)})
        assert third.status_code == 409 and third.json()["detail"]["code"] == "ride_limit_reached"
        # The guardian sees both and may cancel the minor's own booking; the minor sees theirs.
        assert (await _call(db, LESSEE, "GET", "/horses/h-bella/planned-rides")).json()["count"] == 2
        assert (await _call(db, KID, "GET", "/horses/h-bella/planned-rides")).json()["count"] == 2
        done = await _call(db, LESSEE, "POST", f"/horses/h-bella/planned-rides/{mine.json()['ride']['id']}/cancel")
        assert done.status_code == 200, done.text
        told = [n["summary"] async for n in db.notifications.find({"user_id": "owner-1", "event_type": "planned_ride.booked"})]
        assert any("A minor on the lessee's lease" in s for s in told)
        assert any("for a minor on their lease" in s for s in told)
    run_db(check)


@pytest.mark.requires_mongo
def test_a_lessee_books_only_for_a_minor_their_lease_covers(_require_mongo, monkeypatch):
    async def check(db):
        await _seed(db)
        await _minor(db, monkeypatch, uid="kid-2", guardian="someone-else")
        refused = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides",
                              {"start_time": _at(48), "rider_user_id": "kid-2"})
        assert refused.status_code == 403
        assert (await _call(db, OTHER_KID, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(48)})).status_code == 403
    run_db(check)
