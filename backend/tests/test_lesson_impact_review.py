"""FF-15-R006: horse-unavailable impact review lists recorded lessons and training for a horse in a period.

Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_li"
ROLES = {"trainer_li": "trainer", "trainer_2": "trainer", "manager_li": "barn_manager", "owner_li": "horse_owner", "other_bm": "barn_manager"}


def h(user="manager_li"):
    barn = "barn_li_other" if user == "other_bm" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "LI", "status": "active"}, {"id": "barn_li_other", "name": "Other", "status": "active"}])
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                            "barn_id": "barn_li_other" if uid == "other_bm" else BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active"})
    d.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Apple"}, {"id": "h2", "barn_id": BARN, "name": "Berry"}])
    d.riders.insert_one({"id": "r1", "barn_id": BARN, "full_name": "Ada", "minor_status": "adult"})
    lesson = lambda i, **f: {"id": i, "barn_id": BARN, "rider_id": "r1", "trainer_id": "trainer_li", "trainer_name": "T One",
                             "duration_min": 45, "start_time": "2026-11-03T10:00", "horse_id": "h1", **f}
    d.lessons.insert_many([
        lesson("l_planned"),
        lesson("l_other_trainer", trainer_id="trainer_2", trainer_name="T Two", start_time="2026-11-03T11:00"),
        lesson("l_cancelled", status="cancelled", cancelled=True, start_time="2026-11-03T12:00"),
        lesson("l_done", completed=True, start_time="2026-11-03T09:00"),
        lesson("l_next_week", start_time="2026-11-10T10:00"),
        lesson("l_sub_in", horse_id="h2", substitute_horse_id="h1", start_time="2026-11-03T13:00"),
        lesson("l_sub_out", substitute_horse_id="h2", start_time="2026-11-03T14:00"),
        lesson("l_no_horse", horse_id=None, start_time="2026-11-03T15:00"),
    ])
    d.training.insert_many([{"id": "t1", "barn_id": BARN, "horse_id": "h1", "trainer_id": "trainer_li", "trainer_name": "T One",
                             "date": "2026-11-03", "discipline": "Flatwork"},
                            {"id": "t_cancelled", "barn_id": BARN, "horse_id": "h1", "trainer_id": "trainer_li", "date": "2026-11-03",
                             "cancelled": True, "status": "cancelled"}])
    return d


def impact(client, user="manager_li", **params):
    query = "&".join(f"{k}={v}" for k, v in {"start": "2026-11-03", **params}.items())
    return client.get(f"/api/horses/h1/lesson-impact?{query}", headers=h(user))


def test_management_sees_every_live_recorded_session_for_the_day(client, db):
    view = ok(impact(client))
    assert [(l["id"], l["horse_role"]) for l in view["lessons"]] == [
        ("l_planned", "planned"), ("l_other_trainer", "planned"), ("l_sub_in", "substitute"), ("l_sub_out", "replaced_by_substitute")]
    assert view["lessons"][0]["rider_name"] == "Ada" and [t["id"] for t in view["training"]] == ["t1"]
    assert any("no horse yet" in limit for limit in view["limits"]) and any("suitability" in limit for limit in view["limits"])


def test_a_period_includes_later_days_and_is_bounded(client, db):
    assert "l_next_week" in [l["id"] for l in ok(impact(client, end="2026-11-10"))["lessons"]]
    assert impact(client, end="2026-12-31").status_code == 422
    assert impact(client, end="2026-11-01").status_code == 422
    assert impact(client, start="tomorrow").status_code == 422


def test_a_trainer_sees_only_their_own_and_covered_sessions(client, db):
    ids = [l["id"] for l in ok(impact(client, user="trainer_li"))["lessons"]]
    assert "l_other_trainer" not in ids and "l_planned" in ids


def test_families_and_other_barns_cannot_read_it(client, db):
    assert impact(client, user="owner_li").status_code == 403
    assert impact(client, user="other_bm").status_code == 404


def test_reading_changes_nothing(client, db):
    before = list(db.lessons.find({}, {"_id": 0}).sort("id", 1))
    ok(impact(client))
    assert list(db.lessons.find({}, {"_id": 0}).sort("id", 1)) == before


def test_switch_off_hides_it(client, db, monkeypatch):
    monkeypatch.delenv("TRAINING_FEATURES")
    assert impact(client).status_code == 404


def test_a_utc_evening_lesson_counts_on_the_barns_local_day(client, db):
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Chicago"}})
    # 6:30pm in Chicago on 3 Nov is 00:30 UTC on 4 Nov, as the lesson page saves it.
    db.lessons.insert_one({"id": "l_evening", "barn_id": BARN, "rider_id": "r1", "trainer_id": "trainer_li", "horse_id": "h1",
                           "duration_min": 45, "start_time": "2026-11-04T00:30:00.000Z"})
    db.lessons.insert_one({"id": "l_prev_evening", "barn_id": BARN, "rider_id": "r1", "trainer_id": "trainer_li", "horse_id": "h1",
                           "duration_min": 45, "start_time": "2026-11-03T00:30:00.000Z"})  # 2 Nov evening locally
    view = ok(impact(client))
    ids = [l["id"] for l in view["lessons"]]
    assert "l_evening" in ids and "l_prev_evening" not in ids and view["barn_timezone"] == "America/Chicago"


def test_a_removed_custodian_cannot_read_the_horse(client, db):
    from core.horse_scope import REMOVED_FIELD
    db.horses.update_one({"id": "h1"}, {"$set": {REMOVED_FIELD: ["manager_li"]}})
    assert impact(client).status_code == 404


def test_a_covering_trainer_sees_the_covered_trainers_sessions(client, db, monkeypatch):
    from core import barn_grants

    async def covers(db_, user):
        return ["trainer_2"] if user.get("id") == "trainer_li" else []
    monkeypatch.setattr(barn_grants, "cover_grantor_ids", covers)
    assert "l_other_trainer" in [l["id"] for l in ok(impact(client, user="trainer_li"))["lessons"]]


def test_a_substituted_rider_is_named_and_another_barns_rows_never_appear(client, db):
    db.riders.insert_one({"id": "r2", "barn_id": BARN, "full_name": "Bea", "minor_status": "adult"})
    db.lessons.update_one({"id": "l_planned"}, {"$set": {"substitute_rider_id": "r2"}})
    db.lessons.insert_one({"id": "l_foreign", "barn_id": "barn_li_other", "rider_id": "r1", "trainer_id": "trainer_li",
                           "horse_id": "h1", "duration_min": 45, "start_time": "2026-11-03T10:30"})
    view = ok(impact(client))
    assert next(l for l in view["lessons"] if l["id"] == "l_planned")["rider_name"] == "Bea"
    assert "l_foreign" not in [l["id"] for l in view["lessons"]]


def test_a_non_staff_holder_of_training_write_still_cannot_read_the_roster(client, db, monkeypatch):
    """training:write can be delegated to a family member; this read is for barn staff only."""
    from core import permissions
    monkeypatch.setitem(permissions.CAPABILITIES, "training:write", permissions.CAPABILITIES["training:write"] | {"horse_owner"})
    assert impact(client, user="owner_li").status_code == 403
