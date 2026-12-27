"""A barn's own age correction (PUT /api/riders/{id}/age) tells no guardian who is withheld for any of the rider's
profiles. On this path guardians_for_profile_ids is the only guard: the route sends what guardians_for_rider returns
straight to tell_guardians, which reads no withholding of its own. Support's and the account route's notices read
the withholding again before sending, so a test there can't see this line.

The report is a real open protected report row, not a patched read. The rider's account links two student profiles;
the same guardian stands for both and is withheld on the first only. A second guardian, on the second profile only,
shows the notice path ran."""
from __future__ import annotations

import time

import pytest

from core import barn_age_corrections as corrections
from test_barn_age_corrections import MANAGER, REASON, _audit, _born, _notices_settle, _put, _told, _world  # noqa: F401
from test_c103_minor_owner_writes import BARN, _person


def _notice_row(db, rider_id):
    """The counts-only audit row the notice task writes after it runs (at most 3 s)."""
    rows = []
    for _ in range(30):
        rows = _audit(db, rider_id, corrections.AUDIT_ACTION + ".notice")
        if rows:
            break
        time.sleep(0.1)
    assert len(rows) == 1, rows
    return rows[0]["metadata"]


@pytest.mark.parametrize("second_guardian", [False, True])
def test_a_barn_correction_tells_no_guardian_withheld_on_another_of_the_riders_profiles(client, isolated_app_database,
                                                                                       second_guardian):
    db = isolated_app_database
    _world(db, client)   # rider-minor's own profile is stu_minor, where "guardian" stands
    db.riders.update_one({"id": "rider-minor"}, {"$set": {"user_id": "minor_rider"}})
    db.student_profiles.insert_one({"id": "stu_other", "barn_id": BARN, "full_name": "Other", "birthdate": _born(15),
                                    "minor_status": "minor_13_17", "user_id": "minor_rider", "status": "lesson_ready",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    linked = client.post("/api/student-profiles/stu_other/guardian-links", headers=MANAGER,
                         json={"guardian_user_id": "guardian", "relationship": "parent", "is_primary": True})
    assert linked.status_code in (200, 201), linked.text
    if second_guardian:
        db.users.insert_one(_person("guardian_b", "parent", minor_status="adult"))
        linked = client.post("/api/student-profiles/stu_other/guardian-links", headers=MANAGER,
                             json={"guardian_user_id": "guardian_b", "relationship": "parent", "is_primary": False})
        assert linked.status_code in (200, 201), linked.text
    db.safeguarding_reports.insert_one({"id": "rep-w6", "student_profile_id": "stu_minor", "about_user_id": "guardian",
                                        "guardian_notice_exception": True, "status": "open"})

    resp = _put(client, "rider-minor", birthdate=_born(14), reason=REASON)
    assert resp.status_code == 200, resp.text

    told = 1 if second_guardian else 0
    counts = _notice_row(db, "rider-minor")
    assert (counts["guardians"], counts["told"], counts.get("failed")) == (told, told, None)
    assert _told(db, "guardian") == []
    if second_guardian:
        assert len(_told(db, "guardian_b", expect=1)) == 1
