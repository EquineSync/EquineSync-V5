"""FF-13-R002: a horse's week side by side, flagged for review, with no workload verdict. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core import training_programs as tp
from core.auth import create_token

BARN = "barn_wk"
ROLES = {"trainer_wk": "trainer", "trainer_2": "trainer", "manager_wk": "barn_manager", "owner_wk": "horse_owner", "groom_wk": "groom", "other_bm": "barn_manager"}
MON = "2026-11-02"


def h(user="trainer_wk"):
    barn = "barn_wk_other" if user == "other_bm" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    monkeypatch.setattr(tp, "_utc_now", lambda: datetime(2026, 11, 4, 18, tzinfo=timezone.utc))
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "WK", "status": "active", "timezone": "America/Chicago"},
                         {"id": "barn_wk_other", "name": "O", "status": "active"}])
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                            "barn_id": "barn_wk_other" if uid == "other_bm" else BARN, "email_verified": True,
                            "account_status": "active", "role_status": "active", "minor_status": "adult"})
    d.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Apple", "owner_id": "owner_wk"},
                          {"id": "h2", "barn_id": BARN, "name": "Berry"}])
    for horse, trainer in [("h1", "trainer_wk"), ("h2", "trainer_wk"), ("h1", "trainer_2")]:
        enrollment_id = f"enrollment-{horse}-{trainer}"
        d.training_enrollments.insert_one({
            "id": enrollment_id, "barn_id": BARN, "horse_id": horse, "trainer_user_id": trainer,
            "program_id": f"program-{trainer}", "create_request_id": enrollment_id, "live_key": "live",
            "state": "accepted", "effective_from": MON, "effective_to": "2026-11-08",
        })
    d.training_program_work.insert_many([
        {"id": "w_mon", "barn_id": BARN, "horse_id": "h1", "date": "2026-11-02", "slot": 1, "planned_category": "ride", "state": "open",
         "trainer_user_id": "trainer_wk"},
        {"id": "w_wed", "barn_id": BARN, "horse_id": "h1", "date": "2026-11-04", "slot": 1, "planned_category": "lunge", "state": "completed",
         "trainer_user_id": "trainer_wk"}])
    lesson = lambda i, **f: {"id": i, "barn_id": BARN, "rider_id": "r1", "trainer_id": "trainer_wk", "trainer_name": "T", "duration_min": 45, **f}
    d.lessons.insert_many([
        lesson("l_mon_evening", horse_id="h1", start_time="2026-11-03T00:30:00Z"),       # 6:30pm Monday in Chicago
        lesson("l_cancelled", horse_id="h1", start_time="2026-11-04T15:00:00Z", status="cancelled", cancelled=True),
        lesson("l_actual_elsewhere", horse_id="h1", actual_horse_id="h2", start_time="2026-11-05T15:00:00Z"),
        lesson("l_actual_here", horse_id="h2", actual_horse_id="h1", start_time="2026-11-06T15:00:00Z"),
        lesson("l_next_week", horse_id="h1", start_time="2026-11-10T15:00:00Z")])
    d.training.insert_many([
        {"id": "t_wed", "barn_id": BARN, "horse_id": "h1", "date": "2026-11-04", "discipline": "Flatwork", "trainer_name": "T", "trainer_id": "trainer_wk"},
        {"id": "t_moved", "barn_id": BARN, "horse_id": "h1", "substitute_horse_id": "h2", "date": "2026-11-05", "trainer_id": "trainer_wk"}])
    return d


def week(client, user="trainer_wk", horse="h1", week_of=MON):
    return client.get(f"/api/horses/{horse}/training-week?week_of={week_of}", headers=h(user))


def test_the_week_lists_each_recorded_session_on_its_barn_local_day(client, db):
    view = ok(week(client))
    days = {d["date"]: [(s["kind"], s["id"]) for s in d["sessions"]] for d in view["days"]}
    assert days["2026-11-02"] == [("program_work", "w_mon"), ("lesson", "l_mon_evening")]
    assert days["2026-11-04"] == [("program_work", "w_wed"), ("training_log", "t_wed")]
    assert days["2026-11-05"] == [] and days["2026-11-06"] == [("lesson", "l_actual_here")]
    assert len(view["days"]) == 7 and view["barn_timezone"] == "America/Chicago"


def test_busy_days_are_flagged_for_a_person_and_nothing_is_judged(client, db):
    view = ok(week(client))
    flagged = [d["date"] for d in view["days"] if d["review"]]
    assert flagged == ["2026-11-02", "2026-11-04"]
    assert any("no workload" in limit for limit in view["limits"]) and any("Days off" in limit for limit in view["limits"])
    assert "workload_score" not in str(view) and "clearance" not in str({k: v for k, v in view.items() if k != "limits"})


def test_who_may_read_the_week(client, db):
    assert ok(week(client, user="owner_wk"))["horse"]["name"] == "Apple"
    assert week(client, user="owner_wk", horse="h2").status_code == 404
    assert week(client, user="manager_wk").status_code == 404
    assert week(client, user="groom_wk").status_code == 404
    assert week(client, user="other_bm").status_code == 404


def test_the_week_must_start_on_a_monday_and_the_switch_hides_it(client, db, monkeypatch):
    assert week(client, week_of="2026-11-03").status_code == 422
    assert week(client, week_of="soon").status_code == 422
    from core.horse_scope import REMOVED_FIELD
    db.horses.update_one({"id": "h1"}, {"$set": {REMOVED_FIELD: ["trainer_wk"]}})
    assert week(client).status_code == 404
    monkeypatch.setenv("TRAINING_FEATURES", "events")
    assert week(client, user="owner_wk").status_code == 404
    assert week(client, user="manager_wk").status_code == 404



def test_a_trainer_sees_another_trainers_session_only_as_present(client, db):
    db.lessons.insert_one({"id": "l_other", "barn_id": BARN, "rider_id": "r2", "trainer_id": "trainer_2", "trainer_name": "Two",
                           "horse_id": "h1", "start_time": "2026-11-07T15:00:00Z", "duration_min": 30})
    mine = {d["date"]: d["sessions"] for d in ok(week(client))["days"]}
    assert mine["2026-11-07"] == [{"kind": "other_trainer_session", "counts_toward_review": True}]
    full = {d["date"]: d["sessions"] for d in ok(week(client, user="trainer_2"))["days"]}
    assert full["2026-11-07"][0]["trainer_name"] == "Two"


def test_a_moved_training_log_counts_for_the_horse_it_moved_to(client, db):
    h1 = {d["date"]: [s.get("id") for s in d["sessions"]] for d in ok(week(client))["days"]}
    h2 = {d["date"]: [s.get("id") for s in d["sessions"]] for d in ok(week(client, horse="h2"))["days"]}
    assert "t_moved" not in h1["2026-11-05"] and "t_moved" in h2["2026-11-05"]


def test_a_no_show_does_not_make_a_day_busy(client, db):
    db.lessons.update_one({"id": "l_mon_evening"}, {"$set": {"attendance": "no_show"}})
    monday = next(d for d in ok(week(client))["days"] if d["date"] == "2026-11-02")
    assert monday["review"] is None and len(monday["sessions"]) == 2


def test_owner_rides_are_stated_as_not_recorded(client, db):
    assert any("Owner rides are not recorded" in limit for limit in ok(week(client))["limits"])
