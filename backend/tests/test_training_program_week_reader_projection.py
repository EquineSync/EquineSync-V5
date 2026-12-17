"""#1811. The authorized date range and owner-specific projection, using real app routes and MongoDB."""
from datetime import datetime, timezone

import pytest

from core import hlc_features, training_program_work, training_programs
from tests.test_training_program_week_readers import (
    BARN, FRI, INSTANT, MON, OTHER_BARN, SUN, THU, TUE, WED, clock, days, db, enrollment,
    h, lesson, log, ok, on, person, plan, refuse, week, withheld,
)


def day_ids(view, date):
    return [row.get("id") for row in days(view)[date]["sessions"]]


def snapshot(database):
    # The harness owns this entire disposable DB. Include audit history, grant counters and receipts.
    return {name: list(database[name].find().sort("_id", 1)) for name in database.list_collection_names()
            if not name.startswith("system.")}


def test_assignment_boundaries_apply_to_each_record_and_keep_empty_and_withheld_dates_distinct(client, db, clock):
    # Home role and trainer name alone already read both horses on the old route.
    row = enrollment(client, start=TUE, end=THU)
    planned = ok(plan(client, row, TUE))["items"][0]
    db.training.insert_one(log("thursday-own", THU))
    before = ok(week(client, "trainer_tp"))
    assert day_ids(before, TUE) == [planned["id"]]
    assert day_ids(before, THU) == ["thursday-own"]
    empty = days(before)[WED]
    assert empty["sessions"] == [] and empty["review"] is None and not empty.get("withheld")
    for outside in (MON, FRI, "2026-11-07", SUN):
        withheld(before, outside)

    # Add detail, a second session, and more than an entire source page before the first allowed day.
    # The visible week, including its dates, counters, review lines and truncation, must be identical.
    other = enrollment(client, trainer="trainer_2", label="earlier")
    ok(plan(client, other, MON))
    db.training.insert_many([log(f"early-{n:03d}", MON) for n in range(201)])
    db.lessons.insert_many([lesson("late-lesson", FRI + "T15:00:00Z"),
                            lesson("sunday-lesson", SUN + "T18:00:00Z")])
    assert ok(week(client, "trainer_tp")) == before
    assert before["truncated"] is False


def test_lessons_before_assignment_cannot_displace_an_authorized_lesson_or_change_the_week(client, db, clock):
    from datetime import timedelta

    enrollment(client, start=WED)
    db.lessons.insert_one(lesson("within-assignment", WED + "T17:00:00Z"))
    baseline = ok(week(client, "trainer_tp"))
    assert day_ids(baseline, WED) == ["within-assignment"]
    assert days(baseline)[WED]["review"] is None
    assert baseline["truncated"] is False

    # Distinct five-minute lessons from Monday midnight in Chicago through Tuesday afternoon.
    first = datetime(2026, 11, 2, 6, tzinfo=timezone.utc)
    db.lessons.insert_many([
        lesson(f"before-assignment-{i:03d}", (first + timedelta(minutes=5 * i)).isoformat(), duration_min=5)
        for i in range(501)
    ])
    after = ok(week(client, "trainer_tp"))
    assert after == baseline
    for outside in (MON, TUE):
        withheld(after, outside)


def test_current_assignment_cannot_open_a_disjoint_historical_week(client, db, clock):
    enrollment(client, start=TUE)
    monday = "2026-10-26"
    before = week(client, "trainer_tp", monday=monday)
    db.training.insert_one(log("own-log-in-former-week", day=monday))
    after = week(client, "trainer_tp", monday=monday)
    assert (after.status_code, after.json()) == (before.status_code, before.json())
    if after.status_code == 200:
        for entry in after.json()["days"]:
            withheld(after.json(), entry["date"])
        assert after.json()["truncated"] is False
    else:
        assert after.status_code in (403, 404)


def test_in_range_own_and_covered_details_stay_visible_other_sessions_only_count_as_present(client, db, clock, person):
    enrollment(client, start=TUE)
    person("uncovered-trainer", "trainer")
    db.barn_privilege_grants.insert_one({"id": "accepted-cover", "barn_id": BARN, "kind": "lesson_cover",
                                         "grantor_user_id": "trainer_2", "grantee_user_id": "trainer_tp", "status": "active"})
    db.lessons.insert_many([lesson("covered", WED + "T17:00:00Z", trainer="trainer_2"),
                            lesson("masked", WED + "T18:00:00Z", trainer="uncovered-trainer"),
                            lesson("covered-on-unauthorized-day", MON + "T17:00:00Z", trainer="trainer_2")])
    db.training.insert_one(log("own", WED))
    response = week(client, "trainer_tp")
    view = ok(response)
    items = days(view)[WED]["sessions"]
    assert {s.get("id") for s in items} == {"covered", "own", None}
    assert next(s for s in items if s.get("id") == "covered")["trainer_name"] == "trainer_2"
    assert [s for s in items if s.get("kind") == "other_trainer_session"] == [
        {"kind": "other_trainer_session", "counts_toward_review": True}]
    assert days(view)[WED]["review"] and "uncovered-trainer" not in response.text
    withheld(view, MON)


def test_owner_week_groups_only_effective_horse_and_local_days_and_keeps_review_limits(client, db, clock):
    db.horses.update_one({"id": "h2"}, {"$set": {"owner_id": "owner_tp"}})
    db.lessons.insert_many([
        lesson("actual-here", TUE + "T01:30:00Z", horse_id="h2", actual_horse_id="h1", owner_visible=True),
        lesson("sub-here", THU + "T16:00:00Z", horse_id="h2", substitute_horse_id="h1", visibility="shared_with_owner"),
        lesson("actual-elsewhere", WED + "T16:00:00Z", substitute_horse_id="h1", actual_horse_id="h2", owner_visible=True),
        lesson("cancelled", WED + "T18:00:00Z", owner_visible=True, cancelled=True),
        lesson("prior-sunday", MON + "T02:00:00Z", owner_visible=True),
        lesson("next-monday", "2026-11-09T12:00:00Z", owner_visible=True),
    ])
    db.training.insert_many([log("subbed-log", horse_id="h2", substitute_horse_id="h1", owner_visible=True),
                             log("moved-log", WED, substitute_horse_id="h2", owner_visible=True),
                             log("cancelled-log", WED, owner_visible=True, status="cancelled")])
    view = ok(week(client))
    assert view["horse"] == {"id": "h1", "name": "Apple"}
    assert view["week_of"] == MON and view["barn_timezone"] == "America/Chicago"
    assert list(days(view)) == [MON, TUE, WED, THU, FRI, "2026-11-07", SUN]
    assert day_ids(view, MON) == ["actual-here", "subbed-log"]
    assert day_ids(view, THU) == ["sub-here"]
    assert all(not day_ids(view, d) for d in (TUE, WED, FRI, "2026-11-07", SUN))
    assert [d for d, row in days(view).items() if row["review"]] == [MON]
    assert any("Owner rides are not recorded" in limit for limit in view["limits"])
    assert any("Days off" in limit for limit in view["limits"])
    assert any("no workload" in limit for limit in view["limits"])
    moved = ok(week(client, horse="h2"))
    assert day_ids(moved, WED) == ["actual-elsewhere", "moved-log"]


def test_owner_gets_only_safe_work_lesson_and_log_summaries(client, db, clock, monkeypatch):
    row = enrollment(client)
    item = ok(plan(client, row))["items"][0]
    # Exercise the real completion, brief and correction writes at an already-recordable work date.
    monkeypatch.setattr(training_program_work, "_barn_today", training_programs._today)
    path = f"/api/training-work/{item['id']}"

    def change(step, previous, **fields):
        return ok(client.post(f"{path}/{step}", headers=h("trainer_tp"), json={
            "request_id": "record-" + step, "version": previous["version"], **fields}))

    completed = change("complete", item, performer_user_id="groom_tp",
                       segments=[{"category": "ride", "measured_minutes": 15}], notes="PRIVATE work notes")
    corrected = change("correction", completed, field="segments", value=[{"category": "ride", "measured_minutes": 20}],
                       reason="PRIVATE recorded correction")
    change("brief-update", corrected, decision="accept", text="PRIVATE unpublished owner draft")
    db.lessons.insert_one(lesson("shared-lesson", TUE + "T15:00:00Z", visibility="owner_visible",
                                 attendance="attended", rider_id="PRIVATE rider", guardian_user_id="PRIVATE guardian"))
    db.training.insert_one(log("shared-log", WED, owner_visible=True, notes="PRIVATE notes", gps_track="PRIVATE GPS"))
    response = week(client)
    view = ok(response)
    assert "PRIVATE" not in response.text and "groom_tp" not in response.text
    assert days(view)[MON]["sessions"] == [{"kind": "program_work", "id": item["id"], "state": "completed",
                                            "planned": "ride", "slot": 1, "counts_toward_review": True}]
    [offered_lesson] = days(view)[TUE]["sessions"]
    assert offered_lesson["id"] == "shared-lesson" and offered_lesson["kind"] == "lesson"
    assert offered_lesson.keys() <= {"kind", "id", "start_time", "duration_min", "trainer_name",
                                     "actual_recorded", "counts_toward_review"}
    [offered_log] = days(view)[WED]["sessions"]
    assert offered_log["id"] == "shared-log" and offered_log["kind"] == "training_log"
    assert offered_log.keys() <= {"kind", "id", "discipline", "trainer_name", "counts_toward_review"}


def test_log_publication_requires_exact_boolean_and_withdrawing_it_removes_the_row(client, db, clock):
    db.training.insert_one(log("published", owner_visible=True))
    baseline = ok(week(client))
    assert day_ids(baseline, MON) == ["published"] and days(baseline)[MON]["review"] is None
    hidden = [log("default-private"), log("legacy-text-only", visibility="shared_with_owner"),
              log("legacy-owner-visible", visibility="owner_visible")]
    for i, flag in enumerate([False, None, 1, "true", [True], [False, True]]):
        hidden.append(log(f"invalid-{i}", owner_visible=flag, visibility="owner_visible"))
    db.training.insert_many(hidden)
    assert ok(week(client)) == baseline
    ok(client.post("/api/training/published/share", headers=h("trainer_tp"), json={"owner_visible": False}))
    after = ok(week(client))
    assert day_ids(after, MON) == [] and days(after)[MON]["review"] is None


@pytest.mark.parametrize("source", ["lessons", "training"])
def test_private_rows_cannot_exhaust_the_source_page_or_disclose_their_presence(client, db, clock, source):
    if source == "lessons":
        visible = lesson("visible", FRI + "T17:00:00Z", owner_visible=True)
        hidden = [lesson(f"internal-{i}", MON + "T12:00:00Z") for i in range(501)]
    else:
        visible = log("visible", FRI, owner_visible=True)
        # Scalar Mongo equality can match arrays containing True. These must not consume the visible page.
        hidden = [log(f"internal-{i}", MON, owner_visible=[True]) for i in range(201)]
    db[source].insert_one(visible)
    before = ok(week(client))
    assert day_ids(before, FRI) == ["visible"] and before["truncated"] is False
    db[source].insert_many(hidden)
    assert ok(week(client)) == before


def test_genuinely_visible_overflow_still_marks_the_week_partial(client, db, clock):
    db.training.insert_many([log(f"shared-{i:03d}", owner_visible=True) for i in range(201)])
    view = ok(week(client))
    assert view["truncated"] is True
    assert day_ids(view, MON) == [f"shared-{i:03d}" for i in range(200)]
    assert days(view)[MON]["review"]


def test_transfer_retains_shareable_training_history_only_and_removes_former_owner_access(client, db, clock, monkeypatch):
    from routes import horses

    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    monkeypatch.setattr(horses, "_now_utc", lambda: INSTANT)
    db.training.insert_many([log("shared-before-sale", owner_visible=True), log("former-private", owner_visible=False),
                             log("former-barn", barn_id=OTHER_BARN, owner_visible=True)])
    db.lessons.insert_many([lesson("private-lesson", MON + "T15:00:00Z"),
                            lesson("old-barn-lesson", MON + "T19:00:00Z", barn_id=OTHER_BARN, owner_visible=True)])
    db.owner_updates.insert_one({"id": "previous-billing", "horse_id": "h1", "barn_id": BARN, "kind": "billing",
                                 "created_at": MON, "text": "PRIVATE previous owner's bill"})
    owner_token = h("owner_tp")
    before = ok(week(client, headers=owner_token))
    assert day_ids(before, MON) == ["shared-before-sale"]
    assert "PRIVATE" not in str(before) and "previous-billing" not in str(before)
    transfer = ok(client.post("/api/horses/h1/transfer", headers=h("manager_tp"), json={
        "to_owner_id": "owner_other", "transfer_status": "completed", "reason": "Change of ownership"}))
    assert db.horses.find_one({"id": "h1"})["ownership_transfer_last_id"] == transfer["id"]
    refuse(client, "owner_tp", headers=owner_token)
    assert ok(week(client, "owner_other")) == before


def test_merged_profile_reads_by_id_without_following_or_combining_history(client, db, clock):
    db.horses.update_one({"id": "h1"}, {"$set": {"lifecycle_state": "merged", "merged_into_horse_id": "h2"}})
    db.training.insert_many([log("own-old-profile", owner_visible=True), log("kept-profile", horse_id="h2", owner_visible=True)])
    view = ok(week(client))
    assert view["horse"] == {"id": "h1", "name": "Apple"}
    assert day_ids(view, MON) == ["own-old-profile"]
    refuse(client, "owner_tp", horse="h2")


def test_week_gets_leave_grants_enrollment_work_receipts_and_audit_history_unchanged(client, db, clock, monkeypatch):
    from tests.test_training_secondary_grants import _give

    monkeypatch.setenv("TRAINING_FEATURES", "programs,secondary_trainers")
    clock(datetime(2026, 11, 2, 15, tzinfo=timezone.utc))
    row = enrollment(client)
    ok(plan(client, row))
    grant = ok(_give(client, session_limit=None, date_from=MON, date_to=TUE))
    # The secondary command created a valid date-limited grant. Even then it grants no independent week read.
    while_current = snapshot(db)
    refuse(client, "trainer_2")
    assert snapshot(db) == while_current
    clock(INSTANT)
    assert db.training_secondary_grants.find_one({"id": grant["id"]})["state"] == "active"
    before = snapshot(db)
    for _ in range(2):
        assert week(client, "owner_tp").status_code == 200
        assert week(client, "trainer_tp").status_code == 200
        refuse(client, "trainer_2")
    assert snapshot(db) == before


def test_historical_assignment_does_not_extend_a_different_current_assignment(client, db, clock):
    clock(datetime(2026, 10, 19, 12, tzinfo=timezone.utc))
    former = enrollment(client, start="2026-10-19", end=MON, label="former")
    ok(plan(client, former, MON))
    clock(INSTANT)
    enrollment(client, start=TUE, label="current")
    db.training.insert_one(log("inside-current-assignment", WED))
    view = ok(week(client, "trainer_tp"))
    withheld(view, MON)
    assert day_ids(view, WED) == ["inside-current-assignment"]


def test_a_horse_move_does_not_follow_the_old_barns_assignment_or_records(client, db, clock):
    old = enrollment(client)
    ok(plan(client, old))
    db.training.insert_one(log("old-barn-log", owner_visible=True))
    db.lessons.insert_one(lesson("old-barn-lesson", MON + "T16:00:00Z", owner_visible=True))
    # A move preserves the horse ID; its old barn's training collections stay behind.
    db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": OTHER_BARN}})
    for actor, role in (("trainer_tp", "trainer"), ("owner_tp", "horse_owner")):
        db.account_memberships.insert_one({"id": "membership-" + actor, "user_id": actor, "barn_id": OTHER_BARN,
                                          "account_type": "facility", "role": role, "role_status": "active",
                                          "membership_status": "active"})
    db.training.insert_one(log("new-barn-log", barn_id=OTHER_BARN, owner_visible=True))
    reader = {**h("owner_tp"), "X-Active-Barn": OTHER_BARN}
    assert day_ids(ok(week(client, headers=reader)), MON) == ["new-barn-log"]
    refuse(client, "trainer_tp", headers={**h("trainer_tp"), "X-Active-Barn": OTHER_BARN})
    refuse(client, "owner_tp")  # Original active barn cannot read the moved horse.


def test_owner_and_trainer_standing_are_applied_independently_on_each_date(client, db, clock):
    enrollment(client, start=TUE)
    db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["trainer_tp"]}})
    db.training.insert_many([log("before-shared", MON, owner_visible=True),
                             log("before-internal", MON, owner_visible=False),
                             log("during-internal", WED, owner_visible=False)])
    view = ok(week(client, "trainer_tp"))
    assert day_ids(view, MON) == ["before-shared"]
    assert days(view)[MON]["review"] is None
    assert day_ids(view, WED) == ["during-internal"]
