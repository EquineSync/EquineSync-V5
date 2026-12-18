"""A waiting move to adult ends when the profile's own age changes and the rider record doesn't.

Support corrects a barn rider record to an adult date while the rider's account still says a minor, so the profile is
marked and waits. The profile was recorded as a band with no date. The barn's guardian then records the missing date
through core.missing_ages.record_age (the missing-age route; with IDENTITY_FEATURES=birthdate_required a band may be
made exact by a date in that band). That writer changes only the profile: the rider row keeps the mark's date and the
mark stays on the profile. The mark corrects an age the profile no longer holds, so it no longer stands, and the
coming-of-age step must never write the mark's older correction over the newer age. A correction to the rider record
itself ends the wait through the rider-record check, so it can't show this one."""
from __future__ import annotations

import pytest

from core import adulthood
from core import barn_age_corrections as rider_ages
from core import missing_ages
from test_birthdate_corrections import NOTE, PA, REASON
from test_care_editor_recovery import run_db
from test_support_rider_age_corrections import _born, _call, _seed, audit_rows  # noqa: F401 - audit_rows is autouse

BAND = "minor_13_to_17"


@pytest.fixture(autouse=True)
def switches(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition,birthdate_required")


def test_a_date_recorded_on_the_profile_alone_ends_the_wait_and_the_step_keeps_it(audit_rows):
    async def check(db):
        await _seed(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"minor_status": BAND},
                                                                 "$unset": {"birthdate": ""}})
        await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                   "birthdate": _born(15), "minor_status": BAND, "account_status": "active"})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "kid-1"}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and resp.json()["adulthood_step"] == "waiting", resp.text
        marked = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        assert marked[rider_ages.WAITS_FIELD]["over"] == {"birthdate": None, "minor_status": BAND}

        guardian = await db.users.find_one({"id": "par-1"}, {"_id": 0})
        await missing_ages.record_age(db, "barn-1", guardian, kind=missing_ages.KIND_STUDENT_PROFILE,
                                      target_id="stu-1", birthdate=_born(16))
        prof = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        newer = {"birthdate": prof.get("birthdate"), "minor_status": prof.get("minor_status")}
        assert newer["birthdate"] == _born(16) and prof.get(rider_ages.WAITS_FIELD) == marked[rider_ages.WAITS_FIELD]
        assert (await db.riders.find_one({"id": "rider-1"}))["birthdate"] == _born(30)   # the row still holds the date

        assert await rider_ages.why_ended(db, prof) == "newer_age_on_the_profile"
        assert (await rider_ages.waiting_state(db, prof))[0] == rider_ages.ENDED

        # Every other record now agrees, so a mark still standing would be finished: it must not be.
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(30), "minor_status": "adult"}})
        await adulthood.sweep(db)
        after = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        assert {"birthdate": after.get("birthdate"), "minor_status": after.get("minor_status")} == newer
        assert after.get(rider_ages.WAITS_FIELD) is None
        ended = [m for action, m in audit_rows if action == "identity.adulthood.wait_ended"]
        assert [m.get("because") for m in ended] == ["newer_age_on_the_profile"]
    run_db(check)
