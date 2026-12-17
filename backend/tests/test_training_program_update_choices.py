"""Dated publication choices and effective family standing through the real program routes."""
from datetime import date, timedelta
from unittest.mock import AsyncMock

from core import training_program_work
from tests.test_training_program_update_family import PATH, account, family, link, next_session, owners, share
from tests.test_training_program_updates import BARN, EMAIL_ON, _dates_now, act, code, done, h, ok, preview, publish


def choices(client, horse, day, user="trainer_pu"):
    return client.get(f"/api/horses/{horse}/training-update-options", params={"date": day}, headers=h(user))


def test_profile_choices_scope_before_the_work_limit_and_return_only_selection_fields(client, done, monkeypatch):
    # Two accepted enrollments in the same trainer's program. The other horse's slot 1 fills the broad page.
    day = done["date"]
    enrollment = ok(client.post("/api/training-enrollments", headers=h(), json={
        "request_id": "second-horse", "program_id": done["program_id"], "horse_id": "h2",
        "terms_version": 1, "effective_from": day,
        "effective_to": (date.fromisoformat(day) + timedelta(days=60)).isoformat(),
    }))
    ok(client.post(f"/api/training-enrollments/{enrollment['id']}/decision", headers=h("owner_b"),
                   json={"request_id": "second-accept", "version": enrollment["version"],
                         "decision": "accept", "terms_version": 1}))
    target = next_session(client, {"enrollment_id": enrollment["id"], "date": day}, 2)
    monkeypatch.setattr(training_program_work, "QUEUE_LIMIT", 1)
    broad = ok(client.get("/api/training-work/queue", headers=h(), params={"date": day}))
    assert broad["truncated"] and [w["id"] for w in broad["settled_for_this_day"]] == [done["id"]]

    expected = {"horse_id": "h2", "date": day, "truncated": False, "items": [
        {key: target[key] for key in ("id", "enrollment_id", "date", "slot")},
    ]}
    scoped = choices(client, "h2", day)
    assert scoped.status_code == 200, scoped.text
    assert scoped.json() == expected
    assert ok(choices(client, "h2", day, "manager_pu")) == expected
    assert ok(choices(client, "h2", day, "trainer_2"))["items"] == []
    earlier = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    assert ok(choices(client, "h2", earlier))["items"] == []
    assert choices(client, "h2", day, "owner_b").status_code == 403
    assert choices(client, "h2", day, "other_bm").status_code == 404
    monkeypatch.setenv("TRAINING_FEATURES", "")
    assert choices(client, "h2", day).status_code == 404


def test_choices_exclude_shared_and_stale_decisions_and_restore_a_new_private_acceptance(client, done):
    shared = next_session(client, done, 2)
    share(client, shared, "shared-second")

    def ids():
        result = choices(client, "h1", done["date"])
        assert result.status_code == 200, result.text
        return {row["id"] for row in result.json()["items"]}

    [third] = ok(client.post(f"/api/training-enrollments/{done['enrollment_id']}/work", headers=h(),
                             json={"request_id": "plan-third", "slot": 3, "date": done["date"]}))["items"]
    assert ids() == {done["id"]}
    third = ok(act(client, third, "complete", "complete-third", performer_user_id="trainer_pu",
                   segments=[{"category": "ride", "measured_minutes": 15}]))
    assert ids() == {done["id"]}
    third = ok(act(client, third, "brief-update", "accept-third", decision="accept"))
    assert ids() == {done["id"], third["id"]}
    changed = ok(act(client, third, "correction", "change-third", field="segments",
                     value=[{"category": "lunge", "measured_minutes": 20}], reason="Correct the activity"))
    assert ids() == {done["id"]}
    ok(act(client, changed, "brief-update", "decline-third", decision="decline"))
    assert ids() == {done["id"]}
    # The prior publication remains in history. A newly accepted correction can be previewed again.
    revised = ok(act(client, shared, "correction", "change-second", field="segments",
                     value=[{"category": "lunge", "measured_minutes": 15}], reason="Correct the activity"))
    ok(act(client, revised, "brief-update", "accept-second-again", decision="accept"))
    assert ids() == {done["id"], shared["id"]}


def test_preview_with_only_a_sender_blocked_minor_and_no_guardian_preserves_the_private_brief(
        client, done, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy," + EMAIL_ON)
    account(db, "kid_1", "rider", "Tia Lee", minor=True)
    owners(db, "kid_1")
    result = preview(client, done, "manager_pu")
    assert result.status_code == 409 and code(result) == "no_audience"
    assert db.training_program_work.find_one({"id": done["id"]})["completion"]["brief_update"] == done["completion"]["brief_update"]
    assert db.training_owner_updates.count_documents({"work_id": done["id"]}) == 0


def test_last_reader_loss_preserves_an_exact_receipt_and_refuses_a_new_publication(
        client, done, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    account(db, "kid_1", "rider", "Tia Lee", minor=True)
    parent = account(db, "parent_a3", "parent", "Kim Lee")
    # Supported C47 import: only the rider row connects this login to the linked profile.
    db.student_profiles.update_one({"id": "sp-kid_1"}, {"$unset": {"user_id": ""}})
    db.riders.insert_one({"id": "r-tia", "barn_id": BARN, "user_id": "kid_1", "student_profile_id": "sp-kid_1"})
    link(db, "kid_1", "parent_a3")
    owners(db, "kid_1")
    user = "manager_pu"
    first = ok(preview(client, done, user))
    assert first["in_app_audience"] == {"reader_count": 1, "owners": [], "wards": [
        {"user_id": "kid_1", "name": "Tia Lee", "guardian_count": 1}]}

    def replay():
        return ok(publish(client, done, first["preview_version"], rid="first-approved", user=user))

    receipt = replay()
    assert [(r["id"], r["for_child"]) for r in ok(family(client, parent))["items"]] == [(receipt["id"], "Tia")]
    pending = next_session(client, done, 2)
    approved = ok(preview(client, pending, user))
    db.guardian_links.update_one({"id": "link-kid_1-parent_a3"}, {"$set": {"status": "revoked"}})
    assert publish(client, done, first["preview_version"], rid="first-approved", user="trainer_2").status_code == 403
    assert replay() == receipt
    refused = publish(client, pending, approved["preview_version"], rid="second-approved", user=user)
    assert refused.status_code == 409 and code(refused) == "no_audience"
    assert db.training_program_work.find_one({"id": pending["id"]})["completion"]["brief_update"] == pending["completion"]["brief_update"]
    assert db.training_owner_updates.count_documents({"work_id": pending["id"]}) == 0
    assert family(client, parent).status_code == 404


def test_default_and_explicit_family_reads_refuse_a_legacy_ended_owner(client, done, isolated_app_database):
    shared = share(client, done, "before-account-ended")
    owner = h("owner_pu")
    assert [r["id"] for r in ok(client.get(PATH, headers=owner))["items"]] == [shared["id"]]
    isolated_app_database.users.update_one({"id": "owner_pu"}, {"$unset": {"account_status": ""}, "$set": {"status": "disabled"}})
    explicit = family(client, owner)
    assert explicit.status_code == 404
    default = client.get(PATH, headers=owner)
    assert default.status_code == explicit.status_code and default.json() == explicit.json()


def test_undated_choices_return_the_barn_day_and_only_its_ready_work(client, done, monkeypatch):
    # Two real private acceptances within the same enrollment, on different dates.
    today = (date.fromisoformat(done["date"]) + timedelta(days=2)).isoformat()
    current = next_session(client, done, 2, work_date=today)
    barn_today = AsyncMock(return_value=today)
    monkeypatch.setattr(training_program_work, "_barn_today", barn_today)
    response = client.get("/api/horses/h1/training-update-options", headers=h())
    assert response.status_code == 200, response.text
    assert response.json() == {"horse_id": "h1", "date": today, "truncated": False, "items": [
        {key: current[key] for key in ("id", "enrollment_id", "date", "slot")},
    ]}
    assert barn_today.await_count == 1 and barn_today.await_args.args[1] == BARN
    explicit = ok(choices(client, "h1", done["date"]))
    assert explicit["date"] == done["date"] and [row["id"] for row in explicit["items"]] == [done["id"]]


def test_explicit_invalid_choice_dates_do_not_use_the_barn_default(client, done, monkeypatch):
    barn_today = AsyncMock(return_value=done["date"])
    monkeypatch.setattr(training_program_work, "_barn_today", barn_today)
    for invalid in ("", "2026-02-30"):
        response = choices(client, "h1", invalid)
        assert response.status_code == 422 and response.json()["detail"] == "date must be a date (YYYY-MM-DD)."
    barn_today.assert_not_awaited()


def test_undated_choices_check_switch_actor_and_horse_before_reading_today(client, done, monkeypatch):
    barn_today = AsyncMock(return_value=done["date"])
    monkeypatch.setattr(training_program_work, "_barn_today", barn_today)
    path = "/api/horses/h1/training-update-options"
    assert client.get(path, headers=h("owner_pu")).status_code == 403
    outside = client.get(path, headers=h("other_bm"))
    missing = client.get("/api/horses/absent/training-update-options", headers=h())
    assert outside.status_code == missing.status_code == 404
    assert outside.json() == missing.json() == {"detail": "Horse not found"}
    monkeypatch.setenv("TRAINING_FEATURES", "")
    off = client.get(path, headers=h())
    assert off.status_code == 404 and off.json() == {"detail": "Not found"}
    barn_today.assert_not_awaited()


def test_profile_choices_continue_past_1000_eligible_sessions(client, done, isolated_app_database, monkeypatch):
    db = isolated_app_database
    day = done["date"]
    later_day = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    monkeypatch.setattr(training_program_work, "_barn_today", AsyncMock(return_value=day))
    program = db.training_programs.find_one({"id": done["program_id"]}, {"_id": 0})
    enrollment = db.training_enrollments.find_one({"id": done["enrollment_id"]}, {"_id": 0})
    work = db.training_program_work.find_one({"id": done["id"]}, {"_id": 0})
    programs, enrollments, sessions = [], [], []

    def seed(key, *, horse="h1", trainer="trainer_pu", session_day=day, declined=False):
        program_id, enrollment_id, work_id = (f"{prefix}_chooser_{key}" for prefix in ("tpg", "ten", "tpw"))
        owner = "owner_pu" if horse == "h1" else "owner_b"
        programs.append({**program, "id": program_id, "trainer_user_id": trainer,
                         "created_by_user_id": trainer, "create_request_id": f"chooser-program-{key}"})
        enrollments.append({**enrollment, "id": enrollment_id, "program_id": program_id, "horse_id": horse,
                            "trainer_user_id": trainer, "proposed_by_user_id": trainer, "decided_by_user_id": owner,
                            "create_request_id": f"chooser-enrollment-{key}", "request_log": []})
        brief = {**work["completion"]["brief_update"], "text": f"Accepted session {key}.",
                 "decided_by_user_id": trainer}
        if declined:
            brief.update(state="declined", text=None)
        row = {**work, "id": work_id, "program_id": program_id, "enrollment_id": enrollment_id,
               "horse_id": horse, "trainer_user_id": trainer, "created_by_user_id": trainer,
               "date": session_day, "slot": 2, "create_request_id": f"chooser-work-{key}", "request_log": [],
               "completion": {**work["completion"], "performer_user_id": trainer, "recorded_by_user_id": trainer,
                              "brief_update": brief}}
        sessions.append(row)
        return row

    seed("0000-declined", declined=True)
    other_horse = seed("0000-horse", horse="h2")
    other_day = seed("0000-day", session_day=later_day)
    other_trainer = seed("0000-trainer", trainer="trainer_2")
    eligible = [done, *(seed(f"{i:04d}") for i in range(1, 1001))]
    db.training_programs.insert_many(programs)
    db.training_enrollments.insert_many(enrollments)
    db.training_program_work.insert_many(sessions)

    path = "/api/horses/h1/training-update-options"

    def item(row):
        return {key: row[key] for key in ("id", "enrollment_id", "date", "slot")}

    for horse, requested, user, row in [
        ("h2", day, "trainer_pu", other_horse),
        ("h1", later_day, "trainer_pu", other_day),
        ("h1", day, "trainer_2", other_trainer),
    ]:
        assert ok(choices(client, horse, requested, user))["items"] == [item(row)]

    first = ok(client.get(path, headers=h()))
    assert first["horse_id"] == "h1" and first["date"] == day and first["truncated"] is True
    assert first["items"] == [item(row) for row in eligible[:1000]]
    cursor = first.get("next_cursor")
    assert isinstance(cursor, str) and cursor

    params = {"date": day, "cursor": cursor}
    second = ok(client.get(path, params=params, headers=h()))
    assert second["horse_id"] == "h1" and second["date"] == day
    assert second["truncated"] is False and not second.get("next_cursor")
    assert second["items"] == [item(eligible[-1])]
    assert ok(client.get(path, params=params, headers=h())) == second
    assert client.get(path, params=params, headers=h("other_bm")).status_code == 404

    target = eligible[-1]
    shown = ok(preview(client, second["items"][0]))
    assert (shown["work_id"], shown["date"], shown["text"]) == (
        target["id"], day, target["completion"]["brief_update"]["text"],
    )
    assert db.training_owner_updates.count_documents({"work_id": target["id"]}) == 0


def test_profile_choice_cursor_requires_the_original_publisher_horse_and_day(client, done, monkeypatch):
    day = done["date"]
    later = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    second = next_session(client, done, 2)
    monkeypatch.setattr(training_program_work, "QUEUE_LIMIT", 1)
    cursor = ok(choices(client, "h1", day))["next_cursor"]

    def page(token, horse="h1", requested=day, user="trainer_pu"):
        return client.get(f"/api/horses/{horse}/training-update-options",
                          headers=h(user), params={"date": requested, "cursor": token})

    assert [row["id"] for row in ok(page(cursor))["items"]] == [second["id"]]
    for response in (page(""), page("malformed"), page(cursor, horse="h2"),
                     page(cursor, requested=later), page(cursor, user="manager_pu")):
        assert response.status_code == 422
    assert page(cursor, user="owner_pu").status_code == 403
