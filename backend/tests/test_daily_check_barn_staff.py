"""Every barn staff role records daily checks: a barn owner running their own barn and a working student too, as
everywhere else in Care (barn_scope.BARN_STAFF_ROLES). Owners, guardians and riders still read, never write.
Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import pytest

from test_owner_sees_everything import OWNER, _client, _db

BARN_OWNER = {"id": "bo-1", "role": "barn_owner", "barn_id": "barn-1", "email": "bo@x.test", "full_name": "Barn Owner"}
STUDENT = {"id": "ws-1", "role": "working_student", "barn_id": "barn-1", "email": "ws@x.test", "full_name": "Student"}
RIDER = {"id": "rider-9", "role": "rider", "barn_id": "barn-1", "email": "r9@x.test"}
PARENT = {"id": "parent-9", "role": "parent", "barn_id": "barn-1", "email": "p9@x.test"}


def _check(client, i):
    return client.post("/api/horse-ledger/h-bella/daily-checks",
                       json={"check_type": "water", "status": "ok", "client_write_id": f"bs-check-{i:06d}"})


@pytest.mark.parametrize("staff", [BARN_OWNER, STUDENT])
def test_a_barn_owner_and_a_working_student_record_daily_checks(staff):
    db = _db()
    db.users.rows.append(dict(staff))
    r = _check(_client(db, staff), 1)
    assert r.status_code in (200, 201), r.text
    row = next(c for c in db.horse_daily_check_logs.rows if c.get("checked_by_user_id") == staff["id"])
    assert row["check_type"] == "water" and row["status"] == "ok"


@pytest.mark.parametrize("reader", [OWNER, RIDER, PARENT])
def test_owners_riders_and_guardians_still_cannot_record_one(reader):
    db = _db()
    db.users.rows.append(dict(reader))
    before = len(db.horse_daily_check_logs.rows)
    assert _check(_client(db, reader), 2).status_code in (403, 404)
    assert len(db.horse_daily_check_logs.rows) == before


def test_the_vet_and_staff_roles_the_gate_always_admitted_still_record():
    for staff in ({"id": "vet-1", "role": "vet", "barn_id": "barn-1", "email": "v@x.test"},
                  {"id": "st-1", "role": "staff", "barn_id": "barn-1", "email": "s@x.test"}):
        db = _db()
        db.users.rows.append(dict(staff))
        assert _check(_client(db, staff), 3).status_code in (200, 201), staff["role"]
