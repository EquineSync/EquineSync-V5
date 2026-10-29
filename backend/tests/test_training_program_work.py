"""FF-13-R003/R004/R005/R008/R010: dated program work, actual work, notes pending, exceptions, corrections.

Real app and MongoDB.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from core.auth import create_token

# Dates relative to today, so the suite never ages out: work happened on a Monday two weeks ago.
_today = date.today()
MON = _today - timedelta(days=_today.weekday() + 14)
D = lambda n: (MON + timedelta(days=n)).isoformat()  # noqa: E731

BARN = "barn_pw"
ROLES = {"trainer_pw": "trainer", "trainer_2": "trainer", "manager_pw": "barn_manager", "groom_pw": "groom",
         "owner_pw": "horse_owner", "other_bm": "barn_manager"}
TERMS = {"name": "Two-day program", "discipline": "Hunter", "commitment": {"sessions_per_week": 2, "days": ["mon", "wed"]},
         "update_cadence": "after_each_session", "exception_policy": "Trainer-cancelled sessions are made up the same week."}


@pytest.fixture(autouse=True)
def _dates_now():
    """Read when each test starts, in UTC like the test barns: a long run can cross midnight, and the barn
    judges "today" in its own zone."""
    global _today, MON
    _today = datetime.now(timezone.utc).date()
    MON = _today - timedelta(days=_today.weekday() + 14)


def h(user="trainer_pw"):
    barn = "barn_pw_other" if user == "other_bm" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def code(response):
    return response.json()["detail"]["code"]


@pytest.fixture
def enrollment(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "PW", "status": "active", "timezone": "UTC"},
                         {"id": "barn_pw_other", "name": "O", "status": "active", "timezone": "UTC"}])
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                            "barn_id": "barn_pw_other" if uid == "other_bm" else BARN, "email_verified": True,
                            "account_status": "active", "role_status": "active", "minor_status": "adult"})
    d.horses.insert_one({"id": "h1", "barn_id": BARN, "name": "Apple", "owner_id": "owner_pw"})
    prog = ok(client.post("/api/training-programs", headers=h(), json={"request_id": "pw-prog", **TERMS}))
    enr = ok(client.post("/api/training-enrollments", headers=h(), json={
        "request_id": "pw-enr", "program_id": prog["id"], "horse_id": "h1", "terms_version": 1,
        "effective_from": D(0), "effective_to": (_today + timedelta(days=60)).isoformat()}))
    return ok(client.post(f"/api/training-enrollments/{enr['id']}/decision", headers=h("owner_pw"), json={
        "request_id": "pw-dec", "version": enr["version"], "decision": "accept", "terms_version": 1}))


def plan(client, enr, rid="pw-plan", user="trainer_pw", **body):
    return client.post(f"/api/training-enrollments/{enr['id']}/work", headers=h(user), json={"request_id": rid, **body})


def act(client, item, path, rid, user="trainer_pw", **body):
    return client.post(f"/api/training-work/{item['id']}/{path}", headers=h(user), json={"request_id": rid, "version": item["version"], **body})


def queue(client, day, user="trainer_pw"):
    return ok(client.get(f"/api/training-work/queue?date={day}", headers=h(user)))


def test_a_week_is_planned_from_the_committed_days_once(client, enrollment):
    week = ok(plan(client, enrollment, week_of=D(0), planned_category="ride"))
    assert [i["date"] for i in week["items"]] == [D(0), D(2)]
    again = ok(plan(client, enrollment, rid="pw-plan-2", week_of=D(0), planned_category="ride"))
    assert [i["id"] for i in again["items"]] == [i["id"] for i in week["items"]]
    assert plan(client, enrollment, rid="pw-plan-3", week_of=D(1)).status_code == 422  # not a Monday
    assert code(plan(client, enrollment, rid="pw-plan-4", date=(_today + timedelta(days=200)).isoformat())) == "outside_enrollment"


def test_open_work_stays_in_the_queue_with_its_original_date_until_an_outcome(client, enrollment):
    [monday] = ok(plan(client, enrollment, date=D(0)))["items"]
    later = queue(client, D(4))
    assert [(i["date"], i["carried_from_earlier_day"]) for i in later["open"]] == [(D(0), True)]
    assert "never marks it missed" in later["note"]
    ok(act(client, monday, "complete", "pw-done", performer_user_id="groom_pw", segments=[{"category": "lunge"}]))
    assert queue(client, D(4))["open"] == []
    assert [i["id"] for i in queue(client, D(0))["settled_for_this_day"]] == [monday["id"]]


def test_actual_work_names_the_real_performer_and_measured_minutes_only(client, enrollment):
    [item] = ok(plan(client, enrollment, date=D(0), planned_category="ride"))["items"]
    done = ok(act(client, item, "complete", "pw-done", performer_user_id="groom_pw",
                  segments=[{"category": "lunge", "measured_minutes": 15}, {"category": "hand_walk"}]))
    assert done["planned_category"] == "ride" and done["state"] == "completed"
    assert done["completion"]["performer_user_id"] == "groom_pw" and done["completion"]["recorded_by_user_id"] == "trainer_pw"
    assert done["completion"]["segments"] == [{"category": "lunge", "measured_minutes": 15}, {"category": "hand_walk", "measured_minutes": None}]
    assert done["suggested_update"] == f"{D(0)}: lunge 15 min, hand walk."
    assert ok(act(client, item, "complete", "pw-done", performer_user_id="groom_pw",
                  segments=[{"category": "lunge", "measured_minutes": 15}, {"category": "hand_walk"}]))["version"] == done["version"]
    assert code(act(client, done, "complete", "pw-done-2", performer_user_id="groom_pw", segments=[{"category": "ride"}])) == "not_open"


@pytest.mark.parametrize("bad", [{"segments": []}, {"segments": [{"category": "jumping"}]},
                                 {"segments": [{"category": "ride", "measured_minutes": 0}]},
                                 {"segments": [{"category": "ride", "measured_minutes": 30.5}]},
                                 {"segments": [{"category": "ride"}], "performer_user_id": "owner_pw"},
                                 {"segments": [{"category": "ride"}], "performer_user_id": None}])
def test_completion_values_are_checked(client, enrollment, bad):
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    assert act(client, item, "complete", "pw-bad", **{"performer_user_id": "groom_pw", **bad}).status_code == 422


def test_notes_may_be_pending_and_attach_to_the_same_completion(client, enrollment):
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    done = ok(act(client, item, "complete", "pw-done", performer_user_id="trainer_pw", segments=[{"category": "ride"}]))
    assert done["completion"]["notes_pending"] is True
    noted = ok(client.put(f"/api/training-work/{item['id']}/notes", headers=h(),
                          json={"request_id": "pw-notes", "version": done["version"], "notes": "Settled after ten minutes."}))
    assert noted["completion"]["notes"] == "Settled after ten minutes." and noted["completion"]["notes_pending"] is False
    assert noted["id"] == item["id"]
    again = client.put(f"/api/training-work/{item['id']}/notes", headers=h(),
                       json={"request_id": "pw-notes-2", "version": noted["version"], "notes": "Other"})
    assert again.json()["detail"]["code"] == "notes_recorded"


def test_the_brief_update_is_accepted_or_declined_once_and_never_published_here(client, enrollment):
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    done = ok(act(client, item, "complete", "pw-done", performer_user_id="trainer_pw", segments=[{"category": "ride"}]))
    accepted = ok(act(client, done, "brief-update", "pw-bu-pad", decision="accept"))
    assert accepted["completion"]["brief_update"] == {**accepted["completion"]["brief_update"], "state": "accepted",
                                                      "text": f"{D(0)}: ride.", "published": False, "stale": False}
    assert code(act(client, accepted, "brief-update", "pw-bu-2", decision="decline")) == "already_decided"


def test_an_exception_records_reason_policy_and_any_work_without_touching_fees(client, enrollment):
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    assert act(client, item, "exception", "pw-ex-0", kind="weather").status_code == 422  # a reason is required
    ex = ok(act(client, item, "exception", "pw-ex-pad", kind="weather", reason="Arena flooded", makeup="offered",
                actual_segments=[{"category": "hand_walk", "measured_minutes": 10}]))
    assert ex["state"] == "exception"
    assert ex["exception"]["policy"] == {"terms_version": 1, "text": TERMS["exception_policy"]}
    assert ex["exception"]["fees_changed"] is False and ex["exception"]["commitment_changed"] is False
    assert ex["exception"]["actual_segments"] == [{"category": "hand_walk", "measured_minutes": 10}]
    assert queue(client, D(0))["open"] == []


def test_a_correction_keeps_the_old_value_who_when_and_why(client, enrollment):
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    done = ok(act(client, item, "complete", "pw-done", performer_user_id="trainer_pw", segments=[{"category": "ride"}]))
    assert act(client, done, "correction", "pw-c0-pad", field="performer_user_id", value="groom_pw").status_code == 422  # reason
    fixed = ok(act(client, done, "correction", "pw-c1-pad", field="performer_user_id", value="groom_pw", reason="Groom rode, not me"))
    assert fixed["completion"]["performer_user_id"] == "groom_pw"
    [entry] = fixed["corrections"]
    assert (entry["old"], entry["new"], entry["reason"], entry["by_user_id"]) == ("trainer_pw", "groom_pw", "Groom rode, not me", "trainer_pw")
    assert code(act(client, fixed, "correction", "pw-c2-pad", field="performer_user_id", value="groom_pw", reason="x")) == "no_change"


def test_history_stays_after_the_enrollment_ends(client, enrollment, isolated_app_database):
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    ok(act(client, item, "complete", "pw-done", performer_user_id="trainer_pw", segments=[{"category": "ride"}]))
    ok(client.post(f"/api/training-enrollments/{enrollment['id']}/end", headers=h("owner_pw"), json={
        "request_id": "pw-end", "version": enrollment["version"], "effective_to": D(13), "reason": "Sold"}))
    assert isolated_app_database.training_program_work.find_one({"id": item["id"]})["state"] == "completed"
    assert code(plan(client, {**enrollment}, rid="pw-plan-late", date=D(18))) == "outside_enrollment"


def test_only_management_or_the_programs_trainer_act_and_only_on_accepted_enrollments(client, enrollment, isolated_app_database):
    assert plan(client, enrollment, user="trainer_2").status_code == 403
    assert plan(client, enrollment, user="owner_pw").status_code == 403
    assert plan(client, enrollment, user="other_bm").status_code == 404
    [item] = ok(plan(client, enrollment, user="manager_pw", date=D(0)))["items"]
    assert act(client, item, "complete", "pw-x-pad", user="trainer_2", performer_user_id="trainer_2",
               segments=[{"category": "ride"}]).status_code == 403
    assert client.get(f"/api/training-work/queue?date={D(0)}", headers=h("owner_pw")).status_code == 403
    assert queue(client, D(0), user="trainer_2")["open"] == []
    isolated_app_database.training_enrollments.update_one({"id": enrollment["id"]}, {"$set": {"state": "proposed"}})
    assert code(plan(client, enrollment, rid="pw-plan-p", date=D(7))) == "not_accepted"


def test_work_changes_are_audited_and_the_switch_hides_them(client, enrollment, isolated_app_database, monkeypatch):
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    ok(act(client, item, "complete", "pw-done", performer_user_id="trainer_pw", segments=[{"category": "ride"}]))
    actions = {r["action"] for r in isolated_app_database.audit_log.find({"resource_id": {"$in": [item["id"], enrollment["id"]]}})}
    assert {"training_work.planned", "training_work.completed"} <= actions
    monkeypatch.setenv("TRAINING_FEATURES", "events")
    assert client.get(f"/api/training-work/queue?date={D(0)}", headers=h()).status_code == 404



def test_planning_tells_the_truth_about_what_changed(client, enrollment):
    first = ok(plan(client, enrollment, date=D(0), planned_category="ride"))
    assert first["created_dates"] == [D(0)]
    replay = ok(plan(client, enrollment, date=D(0), planned_category="ride"))
    assert replay["created_dates"] == [] and replay["items"][0]["id"] == first["items"][0]["id"]
    assert code(plan(client, enrollment, date=D(1), planned_category="ride")) == "request_id_reused"
    assert code(plan(client, enrollment, rid="pw-plan-lunge", date=D(0), planned_category="lunge")) == "already_planned"
    second = ok(plan(client, enrollment, rid="pw-plan-slot2", date=D(0), slot=2, planned_category="lunge"))
    assert second["items"][0]["slot"] == 2 and second["created_dates"] == [D(0)]
    assert plan(client, enrollment, rid="pw-plan-both", date=D(0), week_of=D(0)).status_code == 422
    assert plan(client, enrollment, rid="pw-plan-slot9", date=D(0), slot=9).status_code == 422


def test_no_actual_work_before_its_date_or_after_the_enrollment_ended(client, enrollment, isolated_app_database):
    future = (_today + timedelta(days=10)).isoformat()
    [ahead] = ok(plan(client, enrollment, rid="pw-plan-ahead", date=future))["items"]
    assert code(act(client, ahead, "complete", "pw-early", performer_user_id="trainer_pw", segments=[{"category": "ride"}])) == "not_yet"
    [past] = ok(plan(client, enrollment, date=D(7)))["items"]
    isolated_app_database.training_enrollments.update_one({"id": enrollment["id"]}, {"$set": {"effective_to": D(5), "state": "ended",
                                                                                              "ended_from_state": "accepted"}})
    assert code(act(client, past, "complete", "pw-late", performer_user_id="trainer_pw", segments=[{"category": "ride"}])) == "outside_enrollment"
    view = queue(client, (_today).isoformat())
    assert [i["id"] for i in view["outside_enrollment"]] == [past["id"]] and view["open"] == []
    assert ok(act(client, past, "exception", "pw-late-ex", kind="other", reason="Enrollment ended"))["state"] == "exception"


def test_an_exception_can_be_corrected_with_history(client, enrollment):
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    ex = ok(act(client, item, "exception", "pw-ex-1", kind="weather", reason="Rain"))
    fixed = ok(act(client, ex, "correction", "pw-exc-1", field="kind", value="horse_unavailable", reason="It was the horse, not rain"))
    assert fixed["exception"]["kind"] == "horse_unavailable" and fixed["corrections"][0]["record"] == "exception"
    assert act(client, fixed, "correction", "pw-exc-2", field="kind", value="flood", reason="x").status_code == 422
    assert act(client, fixed, "notes", "pw-exc-3", notes="x").status_code in (404, 405)  # notes are a PUT on a completed session


def test_correcting_the_work_marks_an_accepted_brief_update_stale(client, enrollment):
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    done = ok(act(client, item, "complete", "pw-done", performer_user_id="trainer_pw", segments=[{"category": "ride"}]))
    accepted = ok(act(client, done, "brief-update", "pw-bu-pad", decision="accept"))
    fixed = ok(act(client, accepted, "correction", "pw-c-seg", field="segments", value=[{"category": "lunge"}], reason="It was a lunge"))
    assert fixed["completion"]["brief_update"]["stale"] is True
    assert act(client, fixed, "brief-update", "pw-bu-dec", decision="decline", text="nope").status_code == 422


def test_notes_pending_are_added_not_corrected_and_another_barn_cannot_touch_work(client, enrollment):
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    done = ok(act(client, item, "complete", "pw-done", performer_user_id="trainer_pw", segments=[{"category": "ride"}]))
    assert code(act(client, done, "correction", "pw-c-n", field="notes", value="x", reason="y")) == "notes_pending"
    assert act(client, done, "correction", "pw-c-o", user="other_bm", field="segments", value=[{"category": "ride"}],
               reason="y").status_code == 404


def test_a_performer_from_another_barn_is_refused(client, enrollment, isolated_app_database):
    isolated_app_database.users.insert_one({"id": "groom_far", "role": "groom", "barn_id": "barn_pw_other", "account_status": "active", "role_status": "active"})
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    assert act(client, item, "complete", "pw-far", performer_user_id="groom_far", segments=[{"category": "ride"}]).status_code == 422


def test_a_week_plan_with_a_clash_writes_nothing(client, enrollment, isolated_app_database):
    ok(plan(client, enrollment, rid="pw-plan-wed", date=D(2), planned_category="ride"))
    refused = plan(client, enrollment, rid="pw-plan-week", week_of=D(0), planned_category="lunge")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "already_planned"
    assert isolated_app_database.training_program_work.count_documents({"date": D(0)}) == 0


def test_a_request_that_only_found_existing_days_still_owns_its_id(client, enrollment):
    ok(plan(client, enrollment, rid="pw-plan-first", date=D(0), planned_category="ride"))
    kept = ok(plan(client, enrollment, rid="pw-plan-kept", date=D(0), planned_category="ride"))
    assert kept["created_dates"] == []
    assert code(plan(client, enrollment, rid="pw-plan-kept", date=D(1), planned_category="ride")) == "request_id_reused"


def test_a_replay_writes_no_new_audit_row(client, enrollment, isolated_app_database):
    ok(plan(client, enrollment, date=D(0)))
    ok(plan(client, enrollment, date=D(0)))
    assert isolated_app_database.audit_log.count_documents({"action": "training_work.planned", "resource_id": enrollment["id"]}) == 1


def test_a_stale_brief_update_is_decided_again(client, enrollment):
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    done = ok(act(client, item, "complete", "pw-done", performer_user_id="trainer_pw", segments=[{"category": "ride"}]))
    accepted = ok(act(client, done, "brief-update", "pw-bu-pad", decision="accept"))
    fixed = ok(act(client, accepted, "correction", "pw-c-seg", field="segments", value=[{"category": "lunge"}], reason="Lunge"))
    again = ok(act(client, fixed, "brief-update", "pw-bu-again", decision="accept"))
    assert again["completion"]["brief_update"]["stale"] is False and again["completion"]["brief_update"]["text"] == f"{D(0)}: lunge."


def test_exception_reason_and_actual_work_are_correctable_and_notes_never_attach(client, enrollment):
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    ex = ok(act(client, item, "exception", "pw-ex-1", kind="weather", reason="Rain"))
    assert act(client, ex, "correction", "pw-exc-r0", field="reason", value="  ", reason="x").status_code == 422
    fixed = ok(act(client, ex, "correction", "pw-exc-r1", field="actual_segments", value=[{"category": "hand_walk"}], reason="Walked"))
    assert fixed["exception"]["actual_segments"] == [{"category": "hand_walk", "measured_minutes": None}]
    assert code(act(client, fixed, "correction", "pw-exc-r2", field="actual_segments", value=[{"category": "hand_walk"}], reason="x")) == "no_change"
    notes = client.put(f"/api/training-work/{item['id']}/notes", headers=h(), json={"request_id": "pw-ex-notes", "version": fixed["version"], "notes": "x"})
    assert notes.status_code == 409 and notes.json()["detail"]["code"] == "not_completed"


def test_the_same_request_sent_to_another_enrollment_is_refused(client, enrollment, isolated_app_database):
    isolated_app_database.horses.insert_one({"id": "h2", "barn_id": BARN, "name": "Berry", "owner_id": "owner_pw"})
    enr2 = ok(client.post("/api/training-enrollments", headers=h(), json={
        "request_id": "pw-enr-2", "program_id": enrollment["program_id"], "horse_id": "h2", "terms_version": 1,
        "effective_from": D(0), "effective_to": (_today + timedelta(days=60)).isoformat()}))
    enr2 = ok(client.post(f"/api/training-enrollments/{enr2['id']}/decision", headers=h("owner_pw"), json={
        "request_id": "pw-dec-2", "version": enr2["version"], "decision": "accept", "terms_version": 1}))
    ok(plan(client, enrollment, rid="pw-plan-shared", date=D(0)))
    assert code(plan(client, enr2, rid="pw-plan-shared", date=D(0))) == "request_id_reused"
