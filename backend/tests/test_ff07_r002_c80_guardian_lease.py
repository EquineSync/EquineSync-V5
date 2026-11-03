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


@pytest.mark.requires_mongo
def test_the_guardians_lease_only_adds_to_what_the_minor_may_already_do(_require_mongo, monkeypatch):
    async def check(db):
        await _seed(db, terms=lease_terms.clean({"rights": {"riding": {"mode": "none"},
                                                            "other_riders": {"named_user_ids": ["kid-1"]}}}))
        await _minor(db, monkeypatch)
        # Named on the lease as another rider: still allowed though the guardian's own lease has no riding.
        assert (await _permits(db, "kid-1", "ride"))["allowed"] is True
        # A co-owner minor keeps the owner's standing for shows.
        await db.horses.update_one({"id": "h-bella"}, {"$set": {"secondary_owner_ids": ["kid-1"]}})
        assert await _permits(db, "kid-1", "compete") == {"restricted": False, "allowed": True, "role": "owner"}
    run_db(check)


@pytest.mark.requires_mongo
def test_a_guardian_whose_link_stops_standing_loses_the_minors_rides(_require_mongo, monkeypatch):
    async def check(db):
        await _seed(db)
        await _minor(db, monkeypatch)
        ride = (await _call(db, KID, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(48)})).json()["ride"]
        assert (await _call(db, LESSEE, "GET", "/horses/h-bella/planned-rides")).json()["count"] == 1
        await db.guardian_links.update_one({"id": "gl-kid-1"}, {"$set": {"status": "suspended"}})
        assert (await _call(db, LESSEE, "GET", "/horses/h-bella/planned-rides")).json()["count"] == 0
        assert (await _call(db, LESSEE, "POST", f"/horses/h-bella/planned-rides/{ride['id']}/cancel")).status_code == 403
        # The minor still sees their own ride.
        assert (await _call(db, KID, "GET", "/horses/h-bella/planned-rides")).json()["count"] == 1
    run_db(check)


@pytest.mark.requires_mongo
def test_a_guardian_books_for_their_minor_on_their_own_lease(_require_mongo, monkeypatch):
    async def check(db):
        from core import leasee_grants as lg
        await _seed(db)
        second_guardian = {"id": "dad-1", "role": "horse_owner", "barn_id": BARN, "email": "dad@example.com",
                           "account_status": "active"}
        await db.users.insert_one(dict(second_guardian))
        await db.horses.update_one({"id": "h-bella"}, {"$push": {"lessee_user_ids": "dad-1"}})
        dads = lg.new_grant(horse=rides_t.HORSE, grantor=OWNER, grantor_kind="owner", grantee_user_id="dad-1",
                            grantee_email="dad@example.com", ends_at=None, note=None, now=lg.now_utc())
        dads["lease_terms_v2"] = lease_terms.clean({"rights": {"riding": {"mode": "unlimited"}}})
        await db[lg.COLLECTION].insert_one(dads)
        await _minor(db, monkeypatch)
        await db.guardian_links.insert_one({"id": "gl-kid-1-dad", "student_profile_id": "sp-kid-1",
                                            "guardian_user_id": "dad-1", "barn_id": BARN, "status": "active",
                                            "authority_scopes": ["COMMUNICATION"]})
        _minor.table["kid-1"]["guardian_user_ids"] = ["lessee-1", "dad-1"]
        made = await _call(db, second_guardian, "POST", "/horses/h-bella/planned-rides",
                           {"start_time": _at(48), "rider_user_id": "kid-1"})
        assert made.status_code == 200, made.text
        stored = await db[planned_rides.COLLECTION].find_one({"id": made.json()["ride"]["id"]})
        assert (stored["lease_id"], stored["lessee_user_id"]) == (dads["id"], "dad-1")
        # The first guardian's lease grants no riding: booking on it is refused, though the other lease allows it.
        await db[lg.COLLECTION].update_one({"grantee_user_id": "lessee-1"}, {"$set": {
            "lease_terms_v2": lease_terms.clean({"rights": {"riding": {"mode": "none"}}})}})
        refused = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides",
                              {"start_time": _at(60), "rider_user_id": "kid-1"})
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "riding_not_granted"
        # Removed from the horse's lessees, the guardian's lease row no longer lets them book for the minor.
        await db.horses.update_one({"id": "h-bella"}, {"$pull": {"lessee_user_ids": "dad-1"}})
        again = await _call(db, second_guardian, "POST", "/horses/h-bella/planned-rides",
                            {"start_time": _at(80), "rider_user_id": "kid-1"})
        assert again.status_code == 403
    run_db(check)


@pytest.mark.requires_mongo
def test_a_ride_recorded_not_ridden_frees_the_rest_of_its_window(_require_mongo):
    async def check(db):
        from datetime import datetime, timezone
        await _seed(db, terms=lease_terms.clean({"rights": {"riding": {"mode": "unlimited"}}}))
        # The two rides must fall inside one barn day for their overlap to be read, at whatever hour this runs: the
        # barn's clock is set so that now is around midday there (Etc/GMT-N is N hours ahead of UTC), as in #1041.
        ahead = 12 - datetime.now(timezone.utc).hour
        await db.barns.update_one({"id": BARN}, {"$set": {"timezone": f"Etc/GMT{-ahead:+d}"}})
        first = (await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides",
                              {"start_time": _at(30), "duration_min": 120})).json()["ride"]
        # The ride has started (moved into the past) and is still running.
        await db[planned_rides.COLLECTION].update_one({"id": first["id"]}, {"$set": {"start_time": _at(-0.5)}})
        busy = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(0.5)})
        assert busy.status_code == 409 and busy.json()["detail"]["code"] == "horse_busy"
        assert (await _call(db, LESSEE, "POST", f"/horses/h-bella/planned-rides/{first['id']}/outcome",
                            {"ridden": False})).status_code == 200
        free = await _call(db, LESSEE, "POST", "/horses/h-bella/planned-rides", {"start_time": _at(0.5)})
        assert free.status_code == 200, free.text
    run_db(check)



@pytest.mark.requires_mongo
def test_a_covered_minor_shows_only_under_an_approval_of_the_guardians_request(_require_mongo, monkeypatch):
    """C80 with slice S: the guardian's lease needs the owner's approval for each show; the minor it covers is
    answered from it, and an approval the owner gave the guardian for that show covers the minor too."""
    async def check(db):
        from datetime import datetime, timedelta, timezone
        from core import hlc_features, show_approvals
        from routes.show_approvals import build_router as shows_router
        import httpx
        from fastapi import FastAPI
        monkeypatch.setenv(hlc_features.ENV_VAR, f"{hlc_features.PLANNED_RIDES},{hlc_features.SHOW_APPROVALS}")
        await _seed(db, terms=lease_terms.clean({"rights": {"riding": {"mode": "unlimited"}}}))
        await db.users.update_one({"id": "owner-1"}, {"$set": {"phone": "+15550100"}})
        await _minor(db, monkeypatch)
        day = (datetime.now(timezone.utc) + timedelta(days=10)).date().isoformat()
        asked = await lease_terms.permits(db, horse_id="h-bella", person_user_id="kid-1", use="compete", on_date=day)
        assert (asked["role"], asked["allowed"], asked["reason"]) == ("lessee_minor", False, "owner_approval_needed")

        async def call(user, method, path, body=None):
            app = FastAPI()
            app.include_router(shows_router(db=db, get_current_user=lambda: dict(user)), prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                return await client.request(method, f"/api{path}", json=body)
        row = (await call(LESSEE, "POST", "/horses/h-bella/show-approvals",
                          {"name": "County Fair", "starts_on": day})).json()["approval"]
        assert (await lease_terms.permits(db, horse_id="h-bella", person_user_id="kid-1", use="compete",
                                          on_date=day))["allowed"] is False   # asked, not yet approved
        await call(OWNER, "POST", f"/horses/h-bella/show-approvals/{row['id']}/decide",
                   {"approve": True, "contact_kind": "none"})
        covered = await lease_terms.permits(db, horse_id="h-bella", person_user_id="kid-1", use="compete", on_date=day)
        assert covered == {"restricted": True, "role": "lessee_minor", "allowed": True, "lease_id": row["lease_id"],
                           "lessee_user_id": "lessee-1", "show_approval_id": row["id"]}
        other_day = (datetime.now(timezone.utc) + timedelta(days=20)).date().isoformat()
        assert (await lease_terms.permits(db, horse_id="h-bella", person_user_id="kid-1", use="compete",
                                          on_date=other_day))["allowed"] is False
        assert show_approvals.COLLECTION == "show_approvals"
    run_db(check)
