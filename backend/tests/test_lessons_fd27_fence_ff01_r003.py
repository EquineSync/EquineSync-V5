"""FF-01-R003 (R003-3): FD-27 on the staff lessons list.

The lead's ruling (23 Nov 2026, 06:40Z), SQ2: "add the FD-27 fence to staff GET /lessons server-side. It's FD-27 applied
where it was missing". A lesson names its horse, a substitute and the horse actually ridden; a staff reader whose
removal the horse's owner recorded (``removed_custodian_user_ids``) sees no lesson naming that horse in any of the three,
as on the barn board (routes/dashboard.py). Everyone else reads the list as before.
"""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "ff01r003l_barn"
WHEN = "2026-11-23T15:00:00+00:00"


def _person(db, uid, role):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.fixture
def seeded(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Ff Lessons Barn", "status": "active"})
    db.horses.insert_many([
        {"id": "h_fenced", "barn_id": BARN, "name": "Fenced", "removed_custodian_user_ids": ["removed_mgr", "removed_tr"]},
        {"id": "h_open", "barn_id": BARN, "name": "Open"}])
    trainer = {"trainer_id": "removed_tr", "trainer_user_id": "removed_tr"}
    db.lessons.insert_many([
        {"id": "l_fenced", "barn_id": BARN, "horse_id": "h_fenced", "start_time": WHEN, **trainer},
        {"id": "l_sub", "barn_id": BARN, "horse_id": "h_open", "substitute_horse_id": "h_fenced", "start_time": WHEN, **trainer},
        {"id": "l_ridden", "barn_id": BARN, "horse_id": "h_open", "actual_horse_id": "h_fenced", "start_time": WHEN, **trainer},
        {"id": "l_open", "barn_id": BARN, "horse_id": "h_open", "start_time": WHEN, **trainer},
        {"id": "l_no_horse", "barn_id": BARN, "start_time": WHEN, **trainer}])
    return db


def _ids(client, headers):
    response = client.get("/api/lessons", headers=headers)
    assert response.status_code == 200, response.text[:300]
    return sorted(row["id"] for row in response.json())


def test_a_removed_manager_sees_no_lesson_naming_the_fenced_horse_in_any_of_its_three_fields(client, seeded):
    assert _ids(client, _person(seeded, "removed_mgr", "barn_manager")) == ["l_no_horse", "l_open"]


def test_a_manager_the_owner_did_not_remove_reads_every_lesson_as_before(client, seeded):
    assert _ids(client, _person(seeded, "other_mgr", "barn_manager")) == [
        "l_fenced", "l_no_horse", "l_open", "l_ridden", "l_sub"]


def test_a_removed_trainer_reading_their_own_lessons_is_fenced_too(client, seeded):
    assert _ids(client, _person(seeded, "removed_tr", "trainer")) == ["l_no_horse", "l_open"]


@pytest.mark.parametrize("role", ["groom", "working_student", "admin", "barn_owner"])
def test_every_staff_role_is_fenced(client, seeded, role):
    seeded.horses.update_one({"id": "h_fenced"}, {"$push": {"removed_custodian_user_ids": f"removed_{role}"}})
    assert _ids(client, _person(seeded, f"removed_{role}", role)) == ["l_no_horse", "l_open"]
