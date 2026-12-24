"""FF-13-R002 C3: a horse's planned days off on its training week (founder, 24 Dec 2026).

The owner side as turnout counts it, or the program trainer assigned on that day, plans a day off where the week shows
that day; each shows who planned it; a day off with a session on it is flagged, never blocked; nobody is notified.
Uses test_training_program_week's barn: today is Wednesday 2026-11-04 in Chicago, and h1's two trainers are enrolled
from Monday 2026-11-02 to Sunday 2026-11-08. Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timezone

from core import training_days_off as days_off
from core import training_program_week as program_week
from core import training_programs as tp
from test_c81_merge_run import BARN as MERGE_BARN, _finish, _headers, _merge, _seed
from test_training_program_week import BARN, MON, db, h, ok  # noqa: F401

THU, FRI, TUE = "2026-11-05", "2026-11-06", "2026-11-03"


def plan(client, day, user="owner_wk", horse="h1"):
    return client.post(f"/api/horses/{horse}/training-week/days-off", json={"date": day}, headers=h(user))


def remove(client, day_off_id, user="owner_wk", horse="h1"):
    return client.post(f"/api/horses/{horse}/training-week/days-off/{day_off_id}/remove", headers=h(user))


def week(client, user="trainer_wk", horse="h1", shown=True):
    params = f"week_of={MON}" + ("&days_off=shown" if shown else "")
    return ok(client.get(f"/api/horses/{horse}/training-week?{params}", headers=h(user)))


def day(view, date):
    return next(d for d in view["days"] if d["date"] == date)


def test_an_owner_plans_a_day_off_and_every_reader_of_the_day_sees_who_planned_it(client, db):
    out = ok(plan(client, THU), 201)
    assert out["date"] == THU and out["day_off"]["recorded_as"] == "owner" and out["day_off"]["recorded_by_name"] == "owner_wk"
    mine = day(week(client, user="owner_wk"), THU)
    assert mine["day_off"]["recorded_by_name"] == "owner_wk" and mine["day_off"]["may_remove"] is True
    assert mine["may_plan_day_off"] is False
    theirs = day(week(client), THU)
    assert theirs["day_off"] == {**mine["day_off"], "may_remove": False}
    assert program_week.DAYS_OFF_SHOWN in week(client)["limits"]
    row = db[days_off.COLLECTION].find_one({"date": THU}, {"_id": 0})
    assert row["recorded_by"] == "owner_wk" and row["horse_id"] == "h1" and row["live_key"] == "live"
    assert db.notifications.count_documents({}) == 0


def test_the_assigned_trainer_plans_only_the_days_the_week_shows_them(client, db):
    assert ok(plan(client, FRI, user="trainer_wk"), 201)["day_off"]["recorded_as"] == "trainer"
    assert plan(client, "2026-11-10", user="trainer_wk").status_code == 404     # past the enrollment's last day
    assert plan(client, FRI, user="trainer_wk", horse="h2").status_code == 201  # their other enrolled horse
    view = week(client)
    assert [d["may_plan_day_off"] for d in view["days"]] == [False, False, True, True, False, True, True]


def test_a_day_off_with_a_session_on_it_is_flagged_and_neither_is_blocked(client, db):
    assert day(week(client), "2026-11-04")["review"] == "More than one session is recorded for this day; a person should check it."
    ok(plan(client, "2026-11-04"), 201)                                         # today, with two sessions recorded
    assert day(week(client), "2026-11-04")["review"] == program_week.DAY_OFF_CLASH
    ok(plan(client, FRI), 201)
    assert day(week(client), FRI)["review"] is None
    db.lessons.insert_one({"id": "l_fri", "barn_id": BARN, "rider_id": "r1", "trainer_id": "trainer_wk", "trainer_name": "T",
                           "horse_id": "h1", "start_time": "2026-11-06T15:00:00Z", "duration_min": 45})
    assert day(week(client), FRI)["review"] == program_week.DAY_OFF_CLASH
    no_show = {"$set": {"attendance": "no_show"}}
    db.lessons.update_one({"id": "l_fri"}, no_show)
    assert day(week(client), FRI)["review"] is None                              # a no-show doesn't count, as on any day


def test_one_day_off_per_horse_per_day(client, db):
    ok(plan(client, THU), 201)
    again = plan(client, THU)
    assert again.status_code == 409 and again.json()["detail"] == days_off.TAKEN
    second = plan(client, THU, user="trainer_wk")
    assert second.status_code == 409 and second.json()["detail"] == days_off.TAKEN
    assert db[days_off.COLLECTION].count_documents({"date": THU}) == 1


def test_a_day_off_is_planned_for_today_or_a_later_day(client, db):
    past = plan(client, TUE)
    assert past.status_code == 422 and past.json()["detail"] == days_off.PAST
    assert plan(client, "2026-11-31").status_code == 422 and plan(client, "soon").status_code == 422
    assert day(week(client, user="owner_wk"), TUE)["may_plan_day_off"] is False
    assert db[days_off.COLLECTION].count_documents({}) == 0


def test_only_those_who_read_the_day_and_are_on_a_side_plan_one(client, db, monkeypatch):
    assert plan(client, THU, user="groom_wk").status_code == 404
    assert plan(client, THU, user="other_bm").status_code == 404
    assert plan(client, THU, horse="h2").status_code == 404                     # not this owner's horse
    # Barn management that isn't the horse's program trainer doesn't read the week, so it has no day to plan on.
    assert plan(client, THU, user="manager_wk").status_code == 404

    async def resolve(db_, *, barn_id, user_ids):
        return [{"user_id": "owner_wk", "guardian_user_ids": ["parent_wk"]}] if "owner_wk" in list(user_ids) else []
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    refused = plan(client, THU)                                                 # a minor's own account reads, never plans
    assert refused.status_code == 403 and refused.json()["detail"] == days_off.NO_SIDE
    assert not any(d["may_plan_day_off"] for d in week(client, user="owner_wk")["days"])
    assert db[days_off.COLLECTION].count_documents({}) == 0


def test_the_planner_removes_it_another_reader_cannot_and_the_removal_is_kept(client, db):
    planned = ok(plan(client, THU), 201)["day_off"]["id"]
    refused = remove(client, planned, user="trainer_wk")
    assert refused.status_code == 403 and refused.json()["detail"] == days_off.NOT_YOURS
    assert ok(remove(client, planned)) == {"date": THU, "day_off": None}
    assert day(week(client), THU)["day_off"] is None
    row = db[days_off.COLLECTION].find_one({"id": planned}, {"_id": 0})
    assert row["live_key"] == planned and row["removed_by"] == "owner_wk" and row["removed_at"]
    again = remove(client, planned)
    assert again.status_code == 409 and again.json()["detail"] == days_off.GONE
    assert remove(client, "dof_none").status_code == 404
    assert remove(client, planned, horse="h2").status_code == 404
    assert ok(plan(client, THU, user="trainer_wk"), 201)["day_off"]["recorded_as"] == "trainer"   # the day is free again


def test_barn_management_removes_a_day_off_it_did_not_plan_on_a_day_it_reads(client, db):
    # A barn manager enrolled as one of h1's program trainers reads those days (the week's own reader rule).
    db.training_enrollments.insert_one({
        "id": "enrollment-h1-manager_wk", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "manager_wk",
        "program_id": "program-manager_wk", "create_request_id": "enrollment-h1-manager_wk", "live_key": "live",
        "state": "accepted", "effective_from": MON, "effective_to": "2026-11-08"})
    planned = ok(plan(client, THU), 201)["day_off"]["id"]
    assert day(week(client, user="manager_wk"), THU)["day_off"]["may_remove"] is True
    assert ok(remove(client, planned, user="manager_wk"))["day_off"] is None
    assert db[days_off.COLLECTION].find_one({"id": planned})["removed_by"] == "manager_wk"


def test_a_day_off_that_has_passed_stays_as_it_was_recorded(client, db, monkeypatch):
    planned = ok(plan(client, THU), 201)["day_off"]["id"]
    monkeypatch.setattr(tp, "_utc_now", lambda: datetime(2026, 11, 6, 18, tzinfo=timezone.utc))
    assert day(week(client, user="owner_wk"), THU)["day_off"]["may_remove"] is False
    passed = remove(client, planned)
    assert passed.status_code == 409 and passed.json()["detail"] == days_off.PASSED
    assert db[days_off.COLLECTION].find_one({"id": planned})["live_key"] == "live"


def test_a_closed_account_shows_only_the_side_that_planned_it(client, db):
    ok(plan(client, THU), 201)
    db.users.update_one({"id": "owner_wk"}, {"$set": {"account_status": "deleted"}})
    shown = day(week(client), THU)["day_off"]
    assert shown["recorded_by_name"] is None and shown["recorded_as"] == "owner"


def test_an_app_that_does_not_ask_for_days_off_sees_none_and_is_told_so(client, db):
    ok(plan(client, "2026-11-04"), 201)
    old = week(client, shown=False)
    assert all("day_off" not in d and "may_plan_day_off" not in d for d in old["days"])
    assert day(old, "2026-11-04")["review"] == "More than one session is recorded for this day; a person should check it."
    assert program_week.DAYS_OFF_NOT_IN_THIS_APP in old["limits"] and program_week.DAYS_OFF_SHOWN not in old["limits"]


def test_the_programs_switch_hides_both_routes(client, db, monkeypatch):
    planned = ok(plan(client, THU), 201)["day_off"]["id"]
    monkeypatch.setenv("TRAINING_FEATURES", "events")
    assert plan(client, FRI).status_code == 404 and plan(client, FRI).json()["detail"] == "Not found"
    assert remove(client, planned).status_code == 404
    assert db[days_off.COLLECTION].find_one({"id": planned})["live_key"] == "live"


def test_a_merge_moves_a_day_off_still_ahead_and_leaves_the_rest(client, isolated_app_database, monkeypatch):
    """A live day off still ahead moves to the kept horse, with who planned it. One on a day the kept horse already has
    one stays behind (the unique key refuses a second), as do a removed one and one that has passed
    (core/horse_merge_registry MOVE_SCOPES). Uses test_c81_merge_run's barn and merge, at the real clock."""
    from core import hlc_features

    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")
    mdb = isolated_app_database
    _seed(mdb)
    owner = _headers("c81r_owner", "horse_owner")

    def planned(horse, day):
        out = client.post(f"/api/horses/{horse}/training-week/days-off", json={"date": day}, headers=owner)
        return ok(out, 201)["day_off"]["id"]
    moves, kept_own, clash, gone = (planned("h_dup", "2099-01-05"), planned("h_main", "2099-01-06"),
                                    planned("h_dup", "2099-01-06"), planned("h_dup", "2099-01-07"))
    ok(client.post(f"/api/horses/h_dup/training-week/days-off/{gone}/remove", headers=owner))
    mdb[days_off.COLLECTION].insert_one({   # planned while it was ahead; that day has passed since
        "id": "dof_passed", "barn_id": MERGE_BARN, "horse_id": "h_dup", "date": "2020-01-06", "live_key": "live",
        "recorded_by": "c81r_owner", "recorded_as": "owner", "recorded_at": "2020-01-01T00:00:00+00:00",
        "removed_at": None, "removed_by": None})

    run = _finish(client, ok(_merge(client))["run"]["id"])
    assert run["state"] == "completed_with_items_left" and run["left"] == 1
    where = {row["id"]: row["horse_id"] for row in mdb[days_off.COLLECTION].find({}, {"_id": 0, "id": 1, "horse_id": 1})}
    assert where == {moves: "h_main", kept_own: "h_main", clash: "h_dup", gone: "h_dup", "dof_passed": "h_dup"}
    kept = ok(client.get("/api/horses/h_main/training-week?week_of=2099-01-05&days_off=shown", headers=owner))
    assert [d["day_off"] and d["day_off"]["id"] for d in kept["days"][:3]] == [moves, kept_own, None]
    assert kept["days"][0]["day_off"]["recorded_by_name"] == "c81r_owner" and kept["days"][0]["day_off"]["recorded_as"] == "owner"
