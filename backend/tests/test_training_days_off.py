"""FF-13-R002 C3: a horse's planned days off on its training week (founder, 24 Dec 2026).

The owner side as turnout counts it, or the program trainer assigned on that day, plans a day off where the week shows
that day; each shows who planned it; a day off with a session on it is flagged, never blocked; nobody is notified.
Ruled 24 Dec 2026, for an app that shows days off: barn management of the horse's barn reads all seven days, every
other trainer's session only as such, and plans there; a minor owner's verified guardian reads as the owner does and
plans; the minor reads and plans nothing. A plan or removal sent again with its request id is made once.
Uses test_training_program_week's barn: today is Wednesday 2026-11-04 in Chicago, and h1's two trainers are enrolled
from Monday 2026-11-02 to Sunday 2026-11-08. Real app and MongoDB.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from core import training_days_off as days_off
from core import training_program_week as program_week
from core import training_programs as tp
from core.auth import create_token
from test_c81_merge_run import BARN as MERGE_BARN, _finish, _headers, _merge, _seed
from test_training_program_week import BARN, MON, db, h, ok  # noqa: F401

THU, FRI, TUE, SAT = "2026-11-05", "2026-11-06", "2026-11-03", "2026-11-07"
KID, GUARD, KID_HORSE = "kid_wk", "guard_wk", "h_kid"


def plan(client, day, user="owner_wk", horse="h1", headers=None, **extra):
    return client.post(f"/api/horses/{horse}/training-week/days-off", json={"date": day, **extra},
                       headers=headers or h(user))


def remove(client, day_off_id, user="owner_wk", horse="h1", headers=None, request_id=None):
    return client.post(f"/api/horses/{horse}/training-week/days-off/{day_off_id}/remove", headers=headers or h(user),
                       json={"request_id": request_id} if request_id else None)


def as_user(uid, role):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def seed_minor_owner(db, link_status="active"):
    """A minor owns h_kid and their guardian's link stands (active, carrying authority, proven to the minor's barn):
    the shape test_provider_visits_owner_side seeds for the same owner-side rule."""
    for uid, role, extra in ((KID, "horse_owner", {"minor_status": "minor_13_to_17", "student_profile_id": "s_kid"}),
                             (GUARD, "parent", {"minor_status": "adult"})):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active", **extra})
    db.student_profiles.insert_one({"id": "s_kid", "barn_id": BARN, "minor_status": "minor_13_to_17", "user_id": KID})
    db.guardian_links.insert_one({"id": "gl_kid", "barn_id": BARN, "guardian_user_id": GUARD, "student_profile_id": "s_kid",
                                  "status": link_status, "authority_scopes": ["COMMUNICATION"]})
    db.horses.insert_one({"id": KID_HORSE, "barn_id": BARN, "name": "Clover", "owner_id": KID})


def kid_week(client, uid, role, shown=True):
    params = f"week_of={MON}" + ("&days_off=shown" if shown else "")
    return client.get(f"/api/horses/{KID_HORSE}/training-week?{params}", headers=as_user(uid, role))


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
    ok(plan(client, THU), 201)                                                   # Thursday: no session recorded on h1
    assert day(week(client), THU)["review"] is None
    db.lessons.insert_one({"id": "l_thu", "barn_id": BARN, "rider_id": "r1", "trainer_id": "trainer_wk", "trainer_name": "T",
                           "horse_id": "h1", "start_time": "2026-11-05T15:00:00Z", "duration_min": 45})
    assert day(week(client), THU)["review"] == program_week.DAY_OFF_CLASH
    no_show = {"$set": {"attendance": "no_show"}}
    db.lessons.update_one({"id": "l_thu"}, no_show)
    assert day(week(client), THU)["review"] is None                              # a no-show doesn't count, as on any day
    ok(plan(client, FRI), 201)                                                   # Friday: the seed's lesson ridden on h1
    assert day(week(client), FRI)["review"] == program_week.DAY_OFF_CLASH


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

    async def resolve(db_, *, barn_id, user_ids):
        return [{"user_id": "owner_wk", "guardian_user_ids": ["parent_wk"]}] if "owner_wk" in list(user_ids) else []
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    refused = plan(client, THU)                                                 # a minor's own account reads, never plans
    assert refused.status_code == 403 and refused.json()["detail"] == days_off.MINOR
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
    # Barn management of the horse's barn reads every day of an app that shows days off (ruled 24 Dec 2026).
    planned = ok(plan(client, THU), 201)["day_off"]["id"]
    assert day(week(client, user="manager_wk"), THU)["day_off"]["may_remove"] is True
    assert ok(remove(client, planned, user="manager_wk"))["day_off"] is None
    assert db[days_off.COLLECTION].find_one({"id": planned})["removed_by"] == "manager_wk"


def test_barn_management_reads_every_day_with_other_trainers_sessions_masked_and_plans_there(client, db):
    mine, staff = week(client, user="manager_wk"), week(client)   # staff: trainer_wk, h1's program trainer every day
    assert len(mine["days"]) == 7 and [d["date"] for d in mine["days"]] == [d["date"] for d in staff["days"]]
    # Every session is there, and flagged as for anyone, but only as another trainer's: no id, kind, time or name.
    assert [len(d["sessions"]) for d in mine["days"]] == [len(d["sessions"]) for d in staff["days"]]
    assert [d["review"] for d in mine["days"]] == [d["review"] for d in staff["days"]]
    sessions = [s for d in mine["days"] for s in d["sessions"]]
    assert sessions and all(s == {"kind": "other_trainer_session", "counts_toward_review": True} for s in sessions)
    text = json.dumps(mine)
    for secret in ("w_mon", "l_mon_evening", "t_wed", "trainer_wk", "Flatwork", "lunge", "start_time"):
        assert secret not in text, secret
    assert program_week.DAYS_OFF_SHOWN in mine["limits"]
    out = ok(plan(client, THU, user="manager_wk"), 201)
    assert out["day_off"]["recorded_as"] == "barn" and out["day_off"]["recorded_by_name"] == "manager_wk"
    assert day(week(client, user="manager_wk"), THU)["day_off"]["may_remove"] is True
    # An app that asks for no days off gets the week as before: no week for management.
    assert client.get(f"/api/horses/h1/training-week?week_of={MON}", headers=h("manager_wk")).status_code == 404


def test_barn_management_reads_its_own_session_as_its_own(client, db):
    lesson = {"barn_id": BARN, "rider_id": "r1", "horse_id": "h1", "start_time": "2026-11-07T15:00:00Z", "duration_min": 30}
    db.lessons.insert_many([{**lesson, "id": "l_mgr", "trainer_id": "manager_wk", "trainer_name": "M"},
                            {**lesson, "id": "l_sat", "trainer_id": "trainer_wk", "trainer_name": "T"}])
    # Its own program work left on a day after its enrollment ended early (ending leaves later work) reads as its own,
    # with no id, so the week opens no work record for it.
    db.training_enrollments.insert_one({
        "id": "enrollment-h1-manager_wk", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "manager_wk",
        "program_id": "program-manager_wk", "create_request_id": "enrollment-h1-manager_wk", "live_key": "closed",
        "state": "ended", "ended_from_state": "accepted", "effective_from": MON, "effective_to": "2026-11-04"})
    db.training_program_work.insert_one({"id": "w_mgr_sat", "barn_id": BARN, "horse_id": "h1", "date": SAT, "slot": 1,
                                         "planned_category": "ride", "state": "open", "trainer_user_id": "manager_wk"})
    saturday = day(week(client, user="manager_wk"), SAT)["sessions"]
    assert sorted(s["kind"] for s in saturday) == ["lesson", "other_trainer_session", "program_work"]
    assert next(s for s in saturday if s["kind"] == "lesson")["id"] == "l_mgr"
    assert next(s for s in saturday if s["kind"] == "program_work") == {
        "kind": "program_work", "slot": 1, "planned": "ride", "state": "open", "counts_toward_review": True}
    assert "l_sat" not in json.dumps(saturday) and "w_mgr_sat" not in json.dumps(saturday)


def test_a_manager_who_is_the_program_trainer_plans_as_the_trainer_on_their_days(client, db):
    db.training_enrollments.insert_one({
        "id": "enrollment-h1-manager_wk", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "manager_wk",
        "program_id": "program-manager_wk", "create_request_id": "enrollment-h1-manager_wk", "live_key": "live",
        "state": "accepted", "effective_from": TUE, "effective_to": FRI})   # current today (Wednesday), as lead_trainers reads
    db.training_program_work.insert_one({"id": "w_mgr", "barn_id": BARN, "horse_id": "h1", "date": THU, "slot": 1,
                                         "planned_category": "ride", "state": "open", "trainer_user_id": "manager_wk"})
    thursday = day(week(client, user="manager_wk"), THU)["sessions"]
    assert {"kind": "program_work", "id": "w_mgr", "slot": 1, "planned": "ride", "state": "open",
            "counts_toward_review": True} in thursday
    assert ok(plan(client, THU, user="manager_wk"), 201)["day_off"]["recorded_as"] == "trainer"
    assert ok(plan(client, SAT, user="manager_wk"), 201)["day_off"]["recorded_as"] == "barn"


def test_a_delegation_or_another_barn_makes_nobody_management(client, db):
    now = datetime.now(timezone.utc)
    delegated = {"barn_id": BARN, "status": "active", "from_user_id": "manager_wk", "from_role": "barn_manager",
                 "to_user_id": "groom_wk", "to_role": "groom", "capabilities": ["training:write", "staff:read"],
                 "reason": "Away at a show", "created_at": (now - timedelta(days=3)).isoformat()}
    db.users.insert_one({"id": "other_admin", "email": "other_admin@example.test", "full_name": "other_admin", "role": "admin",
                         "barn_id": "barn_wk_other", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    readers = {"groom_wk": h("groom_wk"), "other_bm": h("other_bm"),
               "other_admin": {"Authorization": f"Bearer {create_token('other_admin', 'admin', 'barn_wk_other')}"}}

    def all_refused():
        for name, headers in readers.items():
            read = client.get(f"/api/horses/h1/training-week?week_of={MON}&days_off=shown", headers=headers)
            assert read.status_code == 404, name
            assert plan(client, THU, headers=headers).status_code == 404, name

    db.delegations.insert_one({**delegated, "id": "dlg_lapsed", "starts_at": (now - timedelta(days=3)).isoformat(),
                               "ends_at": (now - timedelta(days=1)).isoformat()})
    all_refused()                                                      # a lapsed delegate
    db.delegations.insert_one({**delegated, "id": "dlg_live", "starts_at": (now - timedelta(hours=1)).isoformat(),
                               "ends_at": (now + timedelta(hours=24)).isoformat()})
    all_refused()                                                      # and a live one
    assert db[days_off.COLLECTION].count_documents({}) == 0


def test_a_minor_owners_guardian_reads_the_week_as_the_owner_does_and_plans_a_day_off(client, db):
    seed_minor_owner(db)
    db.training.insert_many([
        {"id": "t_kid_shared", "barn_id": BARN, "horse_id": KID_HORSE, "date": THU, "discipline": "Flatwork",
         "trainer_name": "T", "trainer_id": "trainer_wk", "owner_visible": True},
        {"id": "t_kid_staff", "barn_id": BARN, "horse_id": KID_HORSE, "date": THU, "discipline": "Jumping",
         "trainer_name": "T", "trainer_id": "trainer_wk"}])
    guardian, minor = ok(kid_week(client, GUARD, "parent")), ok(kid_week(client, KID, "horse_owner"))
    assert [d["sessions"] for d in guardian["days"]] == [d["sessions"] for d in minor["days"]]   # the owner's own view
    assert [s["id"] for s in day(guardian, THU)["sessions"]] == ["t_kid_shared"]
    assert day(guardian, THU)["may_plan_day_off"] is True
    out = ok(plan(client, THU, horse=KID_HORSE, headers=as_user(GUARD, "parent")), 201)
    assert out["day_off"]["recorded_as"] == "owner" and out["day_off"]["recorded_by_name"] == GUARD
    assert day(ok(kid_week(client, KID, "horse_owner")), THU)["day_off"]["recorded_by_name"] == GUARD
    assert ok(remove(client, out["day_off"]["id"], horse=KID_HORSE, headers=as_user(GUARD, "parent")))["day_off"] is None
    # An app that asks for no days off gets the week as before: no week for the guardian.
    assert kid_week(client, GUARD, "parent", shown=False).status_code == 404


def test_the_minor_reads_their_horses_week_and_is_refused_a_change_with_its_own_sentence(client, db):
    seed_minor_owner(db)
    assert not any(d["may_plan_day_off"] for d in ok(kid_week(client, KID, "horse_owner"))["days"])
    refused = plan(client, THU, horse=KID_HORSE, headers=as_user(KID, "horse_owner"))
    assert refused.status_code == 403 and refused.json()["detail"] == days_off.MINOR
    planned = ok(plan(client, THU, horse=KID_HORSE, headers=as_user(GUARD, "parent")), 201)["day_off"]["id"]
    refused = remove(client, planned, horse=KID_HORSE, headers=as_user(KID, "horse_owner"))
    assert refused.status_code == 403 and refused.json()["detail"] == days_off.MINOR
    assert db[days_off.COLLECTION].count_documents({"live_key": "live"}) == 1


def test_a_guardian_whose_link_has_lapsed_reads_and_plans_nothing(client, db):
    seed_minor_owner(db, link_status="revoked")
    assert kid_week(client, GUARD, "parent").status_code == 404
    assert plan(client, THU, horse=KID_HORSE, headers=as_user(GUARD, "parent")).status_code == 404
    assert db[days_off.COLLECTION].count_documents({}) == 0


def test_a_plan_sent_again_with_its_request_id_is_made_once(client, db):
    first = ok(plan(client, THU, request_id="req-plan-1"), 201)
    assert ok(plan(client, THU, request_id="req-plan-1"), 201) == first
    assert db[days_off.COLLECTION].count_documents({}) == 1
    assert db.audit_log.count_documents({"action": "training_day_off.planned"}) == 1
    other = plan(client, FRI, request_id="req-plan-1")
    assert other.status_code == 409 and other.json()["detail"] == days_off.OTHER_REQUEST
    # Another person's request with the same id is their own.
    assert ok(plan(client, FRI, user="trainer_wk", request_id="req-plan-1"), 201)["day_off"]["recorded_as"] == "trainer"
    ok(remove(client, first["day_off"]["id"]))
    late = plan(client, THU, request_id="req-plan-1")               # its answer came after the day off was removed
    assert late.status_code == 409 and late.json()["detail"] == days_off.GONE
    assert plan(client, SAT, request_id="no").status_code == 422
    assert db[days_off.COLLECTION].count_documents({"live_key": "live"}) == 1


def test_a_plan_sent_again_after_its_day_has_passed_is_answered_as_the_first(client, db, monkeypatch):
    first = ok(plan(client, THU, request_id="req-plan-late"), 201)
    monkeypatch.setattr(tp, "_utc_now", lambda: datetime(2026, 11, 6, 18, tzinfo=timezone.utc))   # Friday: Thursday passed
    assert ok(plan(client, THU, request_id="req-plan-late"), 201) == first
    late = plan(client, THU, request_id="req-plan-other")                                       # a new request is judged now
    assert late.status_code == 422 and late.json()["detail"] == days_off.PAST
    assert db[days_off.COLLECTION].count_documents({}) == 1


def test_a_removal_sent_again_with_its_request_id_answers_once(client, db):
    planned = ok(plan(client, THU), 201)["day_off"]["id"]
    assert ok(remove(client, planned, request_id="req-remove-1")) == {"date": THU, "day_off": None}
    assert ok(remove(client, planned, request_id="req-remove-1")) == {"date": THU, "day_off": None}
    assert db.audit_log.count_documents({"action": "training_day_off.removed"}) == 1
    for refused in (remove(client, planned, request_id="req-remove-2"), remove(client, planned)):
        assert refused.status_code == 409 and refused.json()["detail"] == days_off.GONE
    assert db[days_off.COLLECTION].find_one({"id": planned})["removed_by"] == "owner_wk"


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


# The merge's clock, pinned (as test_c81_merge_training_open_only pins it); the barn is America/Denver, UTC-6 in June.
LAST_SECOND_OF_2_JUN = datetime(2030, 6, 3, 5, 59, 59, tzinfo=timezone.utc)   # 23:59:59 on 2 Jun in the barn
MIDNIGHT_INTO_3_JUN = datetime(2030, 6, 3, 6, 0, 0, tzinfo=timezone.utc)      # 00:00:00 on 3 Jun in the barn
EVENING_OF_3_JUN = datetime(2030, 6, 4, 3, 0, 0, tzinfo=timezone.utc)         # 21:00 on 3 Jun in the barn, 4 Jun in UTC


def _merge_at(client, mdb, monkeypatch, instant, days):
    """Plans a day off on h_dup for each of ``days`` (all ahead by the real clock), then merges h_dup into h_main with the
    merge's clock pinned at ``instant``. Returns the day offs' ids, the preview's moves and the finished run."""
    from core import hlc_features, horse_merge_preview, horse_merge_run

    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")
    owner = _headers("c81r_owner", "horse_owner")
    ids = [ok(client.post("/api/horses/h_dup/training-week/days-off", json={"date": day}, headers=owner), 201)["day_off"]["id"]
           for day in days]
    monkeypatch.setattr(horse_merge_run, "_now", lambda: instant)
    monkeypatch.setattr(horse_merge_preview, "_now", lambda: instant)
    moves = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers()).json()["moves"]
    return ids, moves, _finish(client, ok(_merge(client))["run"]["id"])


def _horse_of(mdb, day_off_id):
    return mdb[days_off.COLLECTION].find_one({"id": day_off_id})["horse_id"]


def test_a_merge_moves_todays_day_off_until_the_barns_day_ends(client, isolated_app_database, monkeypatch):
    """A day off is a plan in force for the whole of its day: at the last second of 2 Jun in the barn (already 3 Jun in
    UTC) the day off for 2 Jun still moves, and the preview counts it (core/horse_merge_preview.ahead_until; lead, 24 Dec
    2026). Left behind, the kept horse's week would show no day off for the rest of the day, and work planned on it then
    would raise no clash."""
    mdb = isolated_app_database
    _seed(mdb)
    (today,), moves, run = _merge_at(client, mdb, monkeypatch, LAST_SECOND_OF_2_JUN, ["2030-06-02"])
    assert moves == {"work": 1}, moves
    assert run["state"] == "completed" and run["left"] == 0, run
    assert _horse_of(mdb, today) == "h_main"
    kept = ok(client.get("/api/horses/h_main/training-week?week_of=2030-05-27&days_off=shown",   # 2 Jun is that week's Sunday
                         headers=_headers("c81r_owner", "horse_owner")))
    assert [d["day_off"]["id"] for d in kept["days"] if d["day_off"]] == [today]


def test_a_merge_leaves_yesterdays_day_off_once_the_barns_day_has_ended(client, isolated_app_database, monkeypatch):
    """At midnight into 3 Jun in the barn, 2 Jun's day off has passed: it is the record of what was planned, and stays.
    3 Jun's, a moment old, moves."""
    mdb = isolated_app_database
    _seed(mdb)
    (yesterday, today), moves, run = _merge_at(client, mdb, monkeypatch, MIDNIGHT_INTO_3_JUN, ["2030-06-02", "2030-06-03"])
    assert moves == {"work": 1}, moves
    assert run["state"] == "completed" and run["left"] == 0, run
    assert (_horse_of(mdb, yesterday), _horse_of(mdb, today)) == ("h_dup", "h_main")


def test_a_session_that_started_today_still_stays_beside_todays_day_off(client, isolated_app_database, monkeypatch):
    """Only the day off counts to its day's end. A training session is evidence once it starts (C93, lead 11 Nov 2026),
    so on the evening of 3 Jun in the barn one dated that day with no time, or this afternoon, stays; one later tonight
    moves, as today's day off does."""
    mdb = isolated_app_database
    _seed(mdb)
    mdb.training.insert_many([
        {"id": f"trn_{name}", "barn_id": MERGE_BARN, "horse_id": "h_dup", "trainer_id": "c81r_admin", "date": when}
        for name, when in (("dated_today", "2030-06-03"), ("this_afternoon", "2030-06-03T14:00:00"),
                           ("late_tonight", "2030-06-03T22:00:00"))])
    (today,), moves, run = _merge_at(client, mdb, monkeypatch, EVENING_OF_3_JUN, ["2030-06-03"])
    assert moves == {"work": 2}, moves   # the day off and the session later tonight
    assert run["state"] == "completed" and run["left"] == 0, run
    sessions = {row["id"]: row["horse_id"] for row in mdb.training.find({}, {"_id": 0, "id": 1, "horse_id": 1})}
    assert sessions == {"trn_dated_today": "h_dup", "trn_this_afternoon": "h_dup", "trn_late_tonight": "h_main"}
    assert _horse_of(mdb, today) == "h_main"
