"""Programs-gated planning and performer options through the real app and MongoDB."""
from datetime import datetime, timedelta, timezone
from time import monotonic, sleep

# Import the existing route fixture and its module-local date refresh hook.
from test_training_program_work import BARN, D, TERMS, _dates_now, act, enrollment, h, ok, plan  # noqa: F401

PLANNING = "/api/training-work/planning-options"


def performer_path(item):
    return f"/api/training-work/{item['id']}/performer-options"


def end(client, row, day, request_id, *, actor="owner_pw"):
    return ok(client.post(f"/api/training-enrollments/{row['id']}/end", headers=h(actor), json={
        "request_id": request_id, "version": row["version"], "effective_to": day, "reason": "Schedule changed.",
    }))


def propose(client, db, key, *, trainer="trainer_pw"):
    db.horses.insert_one({"id": key, "name": key, "barn_id": BARN, "owner_id": "owner_pw"})
    program = ok(client.post("/api/training-programs", headers=h(trainer), json={
        **TERMS, "request_id": f"program-{key}",
    }))
    return ok(client.post("/api/training-enrollments", headers=h(trainer), json={
        "request_id": f"enrollment-{key}", "horse_id": key, "program_id": program["id"],
        "terms_version": 1, "effective_from": D(0), "effective_to": D(30),
    }))


def accept(client, row, request_id):
    return ok(client.post(f"/api/training-enrollments/{row['id']}/decision", headers=h("owner_pw"), json={
        "request_id": request_id, "version": row["version"], "decision": "accept", "terms_version": 1,
    }))


def planning_row(row, horse_name):
    return {"id": row["id"], "label": TERMS["name"], "horse_id": row["horse_id"], "horse_name": horse_name,
            "effective_from": row["effective_from"], "effective_to": row["effective_to"]}


def pages(client, path, headers, *, limit=100):
    """Follow the route's continuation and fail on duplicate items or repeating cursors."""
    items, seen_cursors = [], set()
    params = {"limit": limit}
    for _ in range(20):
        page = ok(client.get(path, headers=headers, params=params))
        assert len(page["items"]) <= limit
        items.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            assert len({row["id"] for row in items}) == len(items)
            return items
        assert page["items"] and cursor not in seen_cursors
        seen_cursors.add(cursor)
        params["cursor"] = cursor
    raise AssertionError("The scoped options must reach a final page.")


def assert_owner_capability_denial(client, db, path):
    new_event = {"id": {"$nin": db.audit_log.distinct("id")}}
    assert client.get(path, headers=h("owner_pw")).status_code == 403
    # The centralized capability gate schedules this write on the app event loop.
    expected = {
        **new_event, "action": "permission.denied", "actor_user_id": "owner_pw", "barn_id": BARN,
        "resource_type": "capability", "resource_id": "training:write",
        "outcome": "denied", "status_code": 403, "metadata.capability": "training:write",
    }
    deadline = monotonic() + 5
    count = db.audit_log.count_documents(expected)
    while count == 0 and monotonic() < deadline:
        sleep(0.05)
        count = db.audit_log.count_documents(expected)
    assert count == 1, "The owner refusal must emit exactly one training:write capability denial."
    assert db.audit_log.count_documents(new_event) == 1


def test_planning_options_follow_the_command_actor_and_accepted_source_state(client, enrollment, isolated_app_database):
    db = isolated_app_database
    # These lifecycle fixtures only need an eligible ending actor. An owner ending
    # probes the staff gate first and can leave an asynchronous capability audit.
    ended = end(client, enrollment, D(5), "end-accepted", actor="trainer_pw")
    never_accepted = propose(client, db, "never-accepted")
    end(client, never_accepted, D(5), "end-proposed", actor="trainer_pw")
    current = accept(client, propose(client, db, "current"), "accept-current")
    other = accept(client, propose(client, db, "other-trainer", trainer="trainer_2"), "accept-other")
    removed = accept(client, propose(client, db, "removed"), "accept-removed")
    merged = end(client, accept(client, propose(client, db, "merged"), "accept-merged"), D(5), "end-merged", actor="trainer_pw")
    db.horses.update_one({"id": "removed"}, {"$set": {"removed_custodian_user_ids": ["trainer_pw"]}})
    db.horses.update_one({"id": "merged"}, {"$set": {
        "lifecycle_state": "merged", "merged_into_horse_id": "current",
    }})

    audit_count = db.audit_log.count_documents({})
    options = pages(client, PLANNING, h())
    assert pages(client, PLANNING, h(), limit=1) == options
    assert {row["id"]: row for row in options} == {
        ended["id"]: planning_row(ended, "Apple"), current["id"]: planning_row(current, "current"),
    }
    assert {row["id"] for row in pages(client, PLANNING, h("manager_pw"))} == {
        ended["id"], current["id"], other["id"], removed["id"],
    }
    assert pages(client, PLANNING, h("trainer_2")) == [planning_row(other, "other-trainer")]
    assert pages(client, PLANNING, h("other_bm")) == []
    assert merged["id"] not in {row["id"] for row in options}
    assert db.audit_log.count_documents({}) == audit_count
    assert_owner_capability_denial(client, db, PLANNING)
    assert db.training_program_work.count_documents({}) == 0
    assert db.training_program_work_requests.count_documents({}) == 0

    assert ok(plan(client, ended, rid="eligible-start", date=D(0)))["created_dates"] == [D(0)]
    assert ok(plan(client, ended, rid="eligible-end", date=D(5)))["created_dates"] == [D(5)]
    assert plan(client, ended, rid="before-start", date=D(-1)).status_code == 409
    assert plan(client, ended, rid="after-end", date=D(6)).status_code == 409
    assert plan(client, never_accepted, rid="prior-proposed", date=D(5)).status_code == 409


def test_planning_options_continue_past_both_old_picker_limits(client, enrollment, isolated_app_database):
    db = isolated_app_database
    stored = db.training_enrollments.find_one({"id": enrollment["id"]}, {"_id": 0})
    # Past, nonoverlapping accepted terms for the same horse/program. These are the
    # same stored shape as repeated historical enrollments, distinct by date and request.
    db.training_enrollments.insert_many([
        {**stored, "id": f"historical-{i:03}", "create_request_id": f"seed-history-{i:03}",
         "state": "ended", "ended_from_state": "accepted", "live_key": "closed",
         "proposed_at": f"{D(-i)}T08:00:00Z", "decided_at": f"{D(-i)}T09:00:00Z",
         "ended_at": f"{D(-i)}T10:00:00Z", "ended_by_user_id": "owner_pw", "end_reason": "Day finished.",
         "effective_from": D(-i), "effective_to": D(-i)}
        for i in range(1, 202)
    ])
    db.horses.insert_many([
        {"id": f"unassigned-{i:03}", "name": f"Unassigned {i:03}", "barn_id": BARN, "owner_id": "owner_pw"}
        for i in range(500)
    ])
    later_horse = accept(client, propose(client, db, "later-horse"), "accept-later-horse")

    assert len(ok(client.get("/api/horses", headers=h()))) == 500
    old = ok(client.get("/api/horses/h1/training-enrollments", headers=h()))["items"]
    assert len(old) == 200 and enrollment["id"] not in {row["id"] for row in old}
    result = pages(client, PLANNING, h(), limit=73)
    assert {row["id"] for row in result} == {
        enrollment["id"], later_horse["id"], *(f"historical-{i:03}" for i in range(1, 202)),
    }
    assert result == pages(client, PLANNING, h(), limit=41)


def test_performer_options_use_current_membership_and_complete_rechecks_it(client, enrollment, isolated_app_database):
    db = isolated_app_database
    db.users.insert_many([
        {"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role,
         "barn_id": "barn_pw_other", "email_verified": True, "account_status": "active", "role_status": "active"}
        for uid, name, role in [("guest", "Visiting Groom", "horse_owner"), ("lapsed", "Former Groom", "groom")]
    ])
    db.account_memberships.insert_many([
        {"id": f"{uid}-membership", "user_id": uid, "barn_id": BARN, "account_type": "facility",
         "role": "groom", "role_status": "active", "membership_status": state}
        for uid, state in [("guest", "active"), ("lapsed", "ended")]
    ])
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    path = performer_path(item)
    stored_work = db.training_program_work.find_one({"id": item["id"]})
    audit_count = db.audit_log.count_documents({})
    options = pages(client, path, h(), limit=2)
    assert {person["id"] for person in options} == {"trainer_pw", "trainer_2", "manager_pw", "groom_pw", "guest"}
    assert {"id": "guest", "full_name": "Visiting Groom"} in options
    assert all(row.keys() == {"id", "full_name"} for row in options)
    assert pages(client, path, h("manager_pw")) == options
    assert db.audit_log.count_documents({}) == audit_count
    assert client.get(path, headers=h("trainer_2")).status_code == 403
    assert client.get(path, headers=h("other_bm")).status_code == 404
    assert db.audit_log.count_documents({}) == audit_count
    assert_owner_capability_denial(client, db, path)
    assert db.training_program_work.find_one({"id": item["id"]}) == stored_work

    db.account_memberships.update_one({"id": "guest-membership"}, {"$set": {"membership_status": "ended"}})
    assert "guest" not in {p["id"] for p in pages(client, path, h())}
    actual = {"performer_user_id": "guest", "segments": [{"category": "hand_walk"}]}
    assert act(client, item, "complete", "lapsed-guest-complete", **actual).status_code == 422
    db.account_memberships.update_one({"id": "guest-membership"}, {"$set": {"membership_status": "active"}})
    done = ok(act(client, item, "complete", "current-guest-complete", **actual))
    assert done["completion"]["performer_user_id"] == "guest"
    assert done["completion"]["recorded_by_user_id"] == "trainer_pw"
    assert done["completion"]["notes_pending"] is True


def test_performer_options_continue_past_the_staff_directory_limit(client, enrollment, isolated_app_database):
    db = isolated_app_database
    db.users.insert_many([
        {"id": f"groom-{i:03}", "full_name": f"Aide {i:03}", "email": f"aide-{i:03}@example.test",
         "role": "groom", "barn_id": BARN, "account_status": "active", "role_status": "active", "email_verified": True}
        for i in range(501)
    ])
    [item] = ok(plan(client, enrollment, date=D(0)))["items"]
    directory = ok(client.get("/api/staff-portal/staff-directory", headers=h("manager_pw")))["items"]
    assert len(directory) == 500 and "groom-500" not in {person["id"] for person in directory}
    options = pages(client, performer_path(item), h("manager_pw"))
    assert len(options) == 505
    assert {"id": "groom-500", "full_name": "Aide 500"} in options
    assert options == pages(client, performer_path(item), h("manager_pw"), limit=71)


def test_performer_options_preserve_work_state_date_and_period_checks(client, enrollment, monkeypatch):
    future = (datetime.now(timezone.utc).date() + timedelta(days=10)).isoformat()
    [due] = ok(plan(client, enrollment, rid="options-due", date=D(0)))["items"]
    [outside] = ok(plan(client, enrollment, rid="options-lapsed", date=D(8)))["items"]
    [ahead] = ok(plan(client, enrollment, rid="options-future", date=future))["items"]
    assert pages(client, performer_path(due), h())
    assert client.get(performer_path(ahead), headers=h()).status_code == 409
    end(client, enrollment, D(5), "options-end-period")
    assert client.get(performer_path(outside), headers=h()).status_code == 409
    assert pages(client, performer_path(due), h())
    ok(act(client, due, "complete", "options-complete", performer_user_id="groom_pw", segments=[{"category": "ride"}]))
    assert client.get(performer_path(due), headers=h()).status_code == 409

    assert pages(client, PLANNING, h())
    monkeypatch.setenv("TRAINING_FEATURES", "events")
    assert client.get(PLANNING, headers=h()).status_code == 404
    assert client.get(performer_path(due), headers=h()).status_code == 404
