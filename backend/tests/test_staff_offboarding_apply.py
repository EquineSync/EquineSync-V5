"""FF-22-R008 apply (FACILITY_FEATURES=offboarding + IDENTITY_FEATURES=barn_staff_end).

Management confirms the preview it reviewed, names a current staff member to take the work over and gives a
reason. Guards run before anything moves; work moves only through each module's governed path; what has no
such path is left and listed; turnout designations end; Identity ends the staff membership (home-barn staff
move to a private workspace, founder 31 Oct). A run replays by its request id. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_offa"
ROOT = "/api/staff-offboarding"
USERS = {"mgr_a": "barn_manager", "mgr_b": "barn_manager", "groom_a": "groom", "ws_a": "working_student",
         "owner_a": "barn_owner"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Apply Barn", "status": "active", "timezone": "UTC",
                         "owner_user_id": "owner_a", "created_by": "owner_a"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "offboarding,maintenance")
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end")
    monkeypatch.setenv("TRAINING_FEATURES", "events")
    monkeypatch.setenv("CARE_REASSIGNMENT_ENABLED", "1")


def work_for_groom(client, db):
    """One of each kind, assigned to groom_a through the real paths where the module has one."""
    db.tasks.insert_one({"id": "t1", "tenant_id": "default", "barn_id": BARN, "title": "Night check",
                         "assignee_user_id": "groom_a", "assignee_role": None, "status": "scheduled",
                         "scheduled_at": "2030-01-01T20:00:00+00:00"})
    db.task_templates.insert_one({"id": "tt1", "barn_id": BARN, "title": "Evening hay", "default_assignee_user_id": "groom_a",
                                  "active": True})
    issue = ok(client.post("/api/facility-maintenance/issues", headers=h("mgr_a"), json={
        "request_id": "offa-issue", "target": {"kind": "place", "label": "Wash rack"}, "description": "Drain blocked.",
        "observed_at": "2026-10-30T08:00:00+00:00"}))["issue"]
    ok(client.post(f"/api/facility-maintenance/issues/{issue['id']}/actions", headers=h("mgr_a"), json={
        "action": "assign", "assignee_id": "groom_a", "request_id": "offa-assign", "version": issue["version"]}))
    event = ok(client.post("/api/training-events", headers=h("mgr_a"), json={
        "request_id": "offa-event", "title": "Show", "divisions": [{"name": "Open"}]}))
    event = ok(client.post(f"/api/training-events/{event['id']}/status", headers=h("mgr_a"), json={
        "request_id": "offa-open", "version": event["version"], "status": "open"}))
    duties = ok(client.get(f"/api/training-events/{event['id']}/duties", headers=h("mgr_a")))
    item = duties["sections"][0]["items"][0]
    ok(client.post(f"/api/training-events/{event['id']}/duties/items/{item['id']}/assign", headers=h("mgr_a"), json={
        "request_id": "offa-duty", "version": duties["version"], "assignee": {"user_id": "groom_a"}}))
    db.turnout_plan_designees.insert_many([
        {"barn_id": BARN, "user_id": "groom_a", "designated_by": "mgr_a", "revoked_at": None},
        {"barn_id": BARN, "user_id": "ws_a", "designated_by": "groom_a", "revoked_at": None}])
    db.staff_task_assignments.insert_one({"id": "st1", "barn_id": BARN, "assigned_user_id": "groom_a",
                                          "data": {"title": "Sweep aisle", "status": "open"}})
    db.shift_handoff_reports.insert_one({"id": "ho1", "barn_id": BARN,
                                         "data": {"outgoing_staff_user_id": "groom_a", "status": "submitted"}})
    return issue["id"], event["id"], item["id"]


def preview(client, who="groom_a"):
    return ok(client.post(f"{ROOT}/preview", headers=h("mgr_a"), json={"staff_user_id": who}))


def apply(client, version, who="groom_a", to="ws_a", rid="offa-run-1", user="mgr_a", **extra):
    return client.post(f"{ROOT}/apply", headers=h(user), json={"staff_user_id": who, "replacement_user_id": to,
                                                               "reason": "Left the barn", "request_id": rid,
                                                               "preview_version": version, **extra})


def test_off_apply_is_not_found_and_without_identity_nothing_moves(client, db, monkeypatch):
    assert apply(client, "x").status_code == 404
    monkeypatch.setenv("FACILITY_FEATURES", "offboarding")
    caps = ok(client.get(f"{ROOT}/capabilities", headers=h("mgr_a")))
    assert caps["can_preview"] and caps["can_apply"] is False
    db.tasks.insert_one({"id": "t1", "tenant_id": "default", "barn_id": BARN, "title": "Night check",
                         "assignee_user_id": "groom_a", "status": "scheduled"})
    version = preview(client)["preview_version"]
    r = apply(client, version)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "identity_switch_off"
    assert db.tasks.find_one({"id": "t1"})["assignee_user_id"] == "groom_a"


def _review_notices(db):
    """FF-22-R010: a leaver's "review shared with you" notices here end with their access; other barns' stay."""
    db.notifications.insert_many([{"id": f"n_{b}", "user_id": "groom_a", "barn_id": b, "event_type": "staff_review.visible",
                                   "event_id": f"srv_{b}"} for b in (BARN, "other_barn")])


def test_apply_moves_governed_work_leaves_the_rest_ends_designations_and_the_membership(client, db, on):
    issue_id, event_id, item_id = work_for_groom(client, db)
    _review_notices(db)
    assert ok(client.get(f"{ROOT}/capabilities", headers=h("mgr_a")))["can_apply"] is True
    version = preview(client)["preview_version"]
    result = ok(apply(client, version))
    assert result["outcome"] == "ended"
    assert {(m["kind"], m["id"]) for m in result["moved"]} == {
        ("task_template", "tt1"), ("task", "t1"), ("maintenance_issue", issue_id), ("event_duty", item_id)}
    assert result["refused"] == []
    assert {(left["kind"], left["id"]) for left in result["left"]} == {("staff_task", "st1"), ("handoff", "ho1")}
    assert all(left["how"] for left in result["left"])
    assert result["turnout_designations_ended"] == {"held": 1, "given": 1}
    # Each module now names the replacement.
    assert db.tasks.find_one({"id": "t1"})["assignee_user_id"] == "ws_a"
    assert db.task_templates.find_one({"id": "tt1"})["default_assignee_user_id"] == "ws_a"
    assert db.maintenance_issues.find_one({"id": issue_id})["assignee"]["user_id"] == "ws_a"
    sections = db.training_event_duties.find_one({"event_id": event_id})["sections"]
    assert [i for s in sections for i in s["items"] if i["id"] == item_id][0]["assignee"] == {"user_id": "ws_a"}
    assert db.turnout_plan_designees.count_documents({"barn_id": BARN, "revoked_at": None}) == 0
    # What has no governed path is untouched.
    assert db.staff_task_assignments.find_one({"id": "st1"})["assigned_user_id"] == "groom_a"
    # Identity ended the home-barn staff membership: a private workspace, role kept.
    assert result["identity"]["outcome"] == "ended" and result["identity"]["moved_to_private_workspace"] is True
    groom = db.users.find_one({"id": "groom_a"})
    assert groom["barn_id"] != BARN and groom["role"] == "groom"
    assert db.audit_log.find_one({"action": "staff_offboarding.applied", "resource_id": "groom_a"})
    assert db.audit_log.find_one({"action": "membership.staff_ended", "resource_id": "groom_a"})
    assert [n["barn_id"] for n in db.notifications.find({"user_id": "groom_a", "event_type": "staff_review.visible"})] == ["other_barn"]


def test_the_same_request_replays_and_another_person_on_it_is_refused(client, db, on):
    db.tasks.insert_one({"id": "t1", "tenant_id": "default", "barn_id": BARN, "title": "Night check",
                         "assignee_user_id": "groom_a", "assignee_role": None, "status": "scheduled"})
    version = preview(client)["preview_version"]
    first = ok(apply(client, version))
    again = ok(apply(client, version))
    assert again["replayed"] is True and again["outcome"] == first["outcome"] == "ended"
    assert db.audit_log.count_documents({"action": "membership.staff_ended", "resource_id": "groom_a"}) == 1
    r = apply(client, version, who="ws_a", to="mgr_b")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "request_id_reused"


def test_a_changed_preview_is_refused_with_the_current_one_and_nothing_moves(client, db, on):
    version = preview(client)["preview_version"]
    db.tasks.insert_one({"id": "t2", "tenant_id": "default", "barn_id": BARN, "title": "New",
                         "assignee_user_id": "groom_a", "assignee_role": None, "status": "scheduled"})
    r = apply(client, version)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "preview_changed"
    assert r.json()["detail"]["preview"]["counts"]["open_work"] == 1
    assert db.tasks.find_one({"id": "t2"})["assignee_user_id"] == "groom_a"
    assert db.users.find_one({"id": "groom_a"})["barn_id"] == BARN


@pytest.mark.parametrize("who,status", [("owner_a", 403), ("mgr_a", 403)])
def test_identity_guards_refuse_before_anything_moves(client, db, on, who, status):
    # The barn's owner, and the manager themselves (nobody ends themselves), are refused by Identity's check.
    db.tasks.insert_one({"id": "t1", "tenant_id": "default", "barn_id": BARN, "title": "Night check",
                         "assignee_user_id": who, "assignee_role": None, "status": "scheduled"})
    version = ok(client.post(f"{ROOT}/preview", headers=h("mgr_b"), json={"staff_user_id": who}))["preview_version"] \
        if who == "mgr_a" else None
    r = apply(client, version, who=who, to="ws_a")
    assert r.status_code == status
    assert db.tasks.find_one({"id": "t1"})["assignee_user_id"] == who


def test_the_replacement_must_be_current_staff_here(client, db, on):
    db.tasks.insert_one({"id": "t1", "tenant_id": "default", "barn_id": BARN, "title": "Night check",
                         "assignee_user_id": "groom_a", "assignee_role": None, "status": "scheduled"})
    version = preview(client)["preview_version"]
    for to in ("groom_a", "owner_x", None):
        assert apply(client, version, to=to, rid=f"offa-bad-{to}").status_code == 422
    assert db.tasks.find_one({"id": "t1"})["assignee_user_id"] == "groom_a"


def test_a_refused_move_stops_before_the_end_unless_confirmed(client, db, on, monkeypatch):
    db.tasks.insert_one({"id": "t1", "tenant_id": "default", "barn_id": BARN, "title": "Night check",
                         "assignee_user_id": "groom_a", "assignee_role": None, "status": "scheduled"})
    version = preview(client)["preview_version"]
    from core import care_task_reassignment

    async def refuse(*_args, **_kwargs):
        from fastapi import HTTPException
        raise HTTPException(409, {"code": "care_reassign_stale", "message": "changed"})
    monkeypatch.setattr(care_task_reassignment, "reassign", refuse)
    stopped = ok(apply(client, version))
    assert stopped["outcome"] == "work_refused" and stopped["refused"][0]["code"] == "care_reassign_stale"
    assert db.users.find_one({"id": "groom_a"})["barn_id"] == BARN  # not ended
    ended = ok(apply(client, version, end_even_if_refused=True))  # the same run, confirmed: it resumes
    assert ended["outcome"] == "ended"
    assert db.users.find_one({"id": "groom_a"})["barn_id"] != BARN


def test_a_row_with_an_empty_barn_id_is_previewed_and_really_ended(client, db, on):
    db.users.insert_one({"id": "far_a", "email": "far_a@example.test", "full_name": "far_a", "role": "groom",
                         "barn_id": "elsewhere", "email_verified": True, "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "am_far", "user_id": "far_a", "barn_id": "", "account_id": BARN,
                                       "account_type": "facility", "source": "invite", "role": "groom",
                                       "membership_status": "active"})
    shown = preview(client, "far_a")
    assert shown["person"]["membership_here"] == "second_barn" and shown["person"]["current"] is True
    result = ok(apply(client, shown["preview_version"], who="far_a"))
    assert result["outcome"] == "ended"
    assert db.account_memberships.find_one({"id": "am_far"})["membership_status"] == "ended"


def test_someone_who_is_not_staff_here_is_reported_not_ended(client, db, on):
    db.users.insert_one({"id": "far_a", "email": "far_a@example.test", "full_name": "far_a", "role": "groom",
                         "barn_id": "elsewhere", "email_verified": True, "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "am_far", "user_id": "far_a", "barn_id": BARN, "account_id": BARN,
                                       "account_type": "facility", "source": "invite", "role": "groom",
                                       "membership_status": "ended"})
    version = preview(client, "far_a")["preview_version"]
    result = ok(apply(client, version, who="far_a", to=None))
    assert result["outcome"] == "not_staff_here" and result["moved"] == []


def test_work_past_the_read_limit_is_all_moved_before_the_end(client, db, on):
    db.tasks.insert_many([{"id": f"tl{n}", "tenant_id": "default", "barn_id": BARN, "title": f"Old {n}",
                           "assignee_user_id": "groom_a", "assignee_role": None, "status": "overdue"} for n in range(205)])
    body = preview(client)
    assert body["truncated"] == ["tasks"]
    result = ok(apply(client, body["preview_version"]))
    assert result["outcome"] == "ended" and len([m for m in result["moved"] if m["kind"] == "task"]) == 205
    assert db.tasks.count_documents({"assignee_user_id": "groom_a"}) == 0


@pytest.mark.parametrize("actor,to,code", [("owner_a", "ws_a", "duties_need_training_write"),
                                           ("mgr_a", "far_b", "duties_need_home_staff")])
def test_event_duties_that_cannot_move_are_refused_before_anything_moves(client, db, on, actor, to, code):
    issue_id, event_id, item_id = work_for_groom(client, db)
    # far_b is current staff here through a second-barn membership: a candidate, but not for event duties.
    db.users.insert_one({"id": "far_b", "email": "far_b@example.test", "full_name": "far_b", "role": "groom",
                         "barn_id": "elsewhere", "email_verified": True, "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "am_far_b", "user_id": "far_b", "barn_id": BARN, "account_id": BARN,
                                       "account_type": "facility", "source": "invite", "role": "groom",
                                       "membership_status": "active"})
    version = preview(client)["preview_version"]
    r = client.post(f"{ROOT}/apply", headers=h(actor), json={"staff_user_id": "groom_a", "replacement_user_id": to,
                                                             "reason": "Left the barn", "request_id": f"offa-{code}",
                                                             "preview_version": version})
    assert r.status_code == 422 and r.json()["detail"]["code"] == code
    assert db.tasks.find_one({"id": "t1"})["assignee_user_id"] == "groom_a"
    assert db.maintenance_issues.find_one({"id": issue_id})["assignee"]["user_id"] == "groom_a"
    assert db.users.find_one({"id": "groom_a"})["barn_id"] == BARN


def test_a_resume_rechecks_the_preview_the_reason_and_the_replacement(client, db, on, monkeypatch):
    db.tasks.insert_one({"id": "t1", "tenant_id": "default", "barn_id": BARN, "title": "Night check",
                         "assignee_user_id": "groom_a", "assignee_role": None, "status": "scheduled"})
    version = preview(client)["preview_version"]
    from core import care_task_reassignment

    async def refuse(*_args, **_kwargs):
        from fastapi import HTTPException
        raise HTTPException(409, {"code": "care_reassign_stale", "message": "changed"})
    monkeypatch.setattr(care_task_reassignment, "reassign", refuse)
    assert ok(apply(client, version))["outcome"] == "work_refused"
    # Work assigned since: the reviewed version no longer matches.
    db.task_templates.insert_one({"id": "tt9", "barn_id": BARN, "title": "Later", "default_assignee_user_id": "groom_a",
                                  "active": True})
    r = apply(client, version, end_even_if_refused=True)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "preview_changed"
    version = r.json()["detail"]["preview"]["preview_version"]
    # The same request id with another reason is another request.
    r = client.post(f"{ROOT}/apply", headers=h("mgr_a"), json={"staff_user_id": "groom_a", "replacement_user_id": "ws_a",
                                                               "reason": "Something else", "request_id": "offa-run-1",
                                                               "preview_version": version})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "request_id_reused"
    # The replacement has left since: nothing more moves to them.
    db.users.update_one({"id": "ws_a"}, {"$set": {"account_status": "suspended"}})
    assert apply(client, version, end_even_if_refused=True).status_code == 422
    assert db.task_templates.find_one({"id": "tt9"})["default_assignee_user_id"] == "groom_a"


def test_a_resume_after_identity_moved_the_account_finishes_the_end(client, db, on, monkeypatch):
    db.tasks.insert_one({"id": "t1", "tenant_id": "default", "barn_id": BARN, "title": "Night check",
                         "assignee_user_id": "groom_a", "assignee_role": None, "status": "scheduled"})
    # A grant here is what Identity still has to end after the home move.
    db.barn_privilege_grants.insert_one({"id": "bg1", "barn_id": BARN, "kind": "invoice_draft_preparation",
                                         "grantee_user_id": "groom_a", "grantor_user_id": "mgr_a", "status": "active"})
    version = preview(client)["preview_version"]
    from core import barn_staff_end

    async def broken(*_args, **_kwargs):
        raise RuntimeError("store unavailable")
    real = barn_staff_end._finish
    monkeypatch.setattr(barn_staff_end, "_finish", broken)
    first = ok(apply(client, version))
    assert first["outcome"] == "work_moved_not_ended"
    assert db.users.find_one({"id": "groom_a"})["barn_id"] != BARN  # the home move landed
    monkeypatch.setattr(barn_staff_end, "_finish", real)
    second = ok(apply(client, version))  # no preview of a person who is no longer this barn's home staff
    assert second["outcome"] == "ended" and second["identity"]["outcome"] == "ended"
    assert db.barn_privilege_grants.find_one({"id": "bg1"})["status"] == "revoked"
    assert ok(apply(client, version))["replayed"] is True


def test_a_move_that_replays_but_did_not_stick_is_not_reported_moved(client, db, on, monkeypatch):
    db.tasks.insert_many([{"id": t, "tenant_id": "default", "barn_id": BARN, "title": t, "assignee_user_id": "groom_a",
                           "assignee_role": None, "status": "scheduled"} for t in ("t1", "t2")])
    from core import care_task_reassignment
    real = care_task_reassignment.reassign

    async def only_t1(db_, engine, **kwargs):
        if kwargs["scope"]["id"] == "t2":
            from fastapi import HTTPException
            raise HTTPException(409, {"code": "care_reassign_stale", "message": "changed"})
        return await real(db_, engine, **kwargs)
    monkeypatch.setattr(care_task_reassignment, "reassign", only_t1)
    first = ok(apply(client, preview(client)["preview_version"]))
    assert first["outcome"] == "work_refused" and ("task", "t1") in {(m["kind"], m["id"]) for m in first["moved"]}
    # Someone gives t1 back; the same run replays its committed move, which changes nothing.
    db.tasks.update_one({"id": "t1"}, {"$set": {"assignee_user_id": "groom_a"}})
    again = ok(apply(client, preview(client)["preview_version"]))
    assert again["outcome"] == "work_refused"
    assert ("task", "t1") not in {(m["kind"], m["id"]) for m in again["moved"]}
    assert {(r["id"], r["code"]) for r in again["refused"]} >= {("t1", "still_assigned")}
    assert db.users.find_one({"id": "groom_a"})["barn_id"] == BARN


def test_finishing_an_identity_end_started_elsewhere_also_ends_turnout_designations(client, db, on, monkeypatch):
    import asyncio
    from core import barn_staff_end
    db.barn_privilege_grants.insert_one({"id": "bg1", "barn_id": BARN, "kind": "invoice_draft_preparation",
                                         "grantee_user_id": "groom_a", "grantor_user_id": "mgr_a", "status": "active"})
    db.turnout_plan_designees.insert_one({"barn_id": BARN, "user_id": "groom_a", "designated_by": "mgr_a", "revoked_at": None})
    _review_notices(db)
    version = preview(client)["preview_version"]

    async def broken(*_args, **_kwargs):
        raise RuntimeError("store unavailable")
    real = barn_staff_end._finish
    monkeypatch.setattr(barn_staff_end, "_finish", broken)

    async def direct_end():  # Identity's own end, not this offboarding: the home move lands, the rest fails
        from motor.motor_asyncio import AsyncIOMotorClient
        import os
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await barn_staff_end.end_barn_staff_membership(motor[db.name], person={"id": "groom_a"}, barn_id=BARN,
                                                           actor={"id": "mgr_a", "role": "barn_manager", "barn_id": BARN},
                                                           reason="Left")
        finally:
            motor.close()
    with pytest.raises(RuntimeError):
        asyncio.run(direct_end())
    monkeypatch.setattr(barn_staff_end, "_finish", real)
    result = ok(apply(client, version, rid="offa-elsewhere"))
    assert result["outcome"] == "ended" and result["turnout_designations_ended"] == {"held": 1, "given": 0}
    assert db.turnout_plan_designees.count_documents({"barn_id": BARN, "revoked_at": None}) == 0
    assert [n["barn_id"] for n in db.notifications.find({"user_id": "groom_a", "event_type": "staff_review.visible"})] == ["other_barn"]
    assert ok(apply(client, version, rid="offa-elsewhere"))["replayed"] is True
    assert db.audit_log.find_one({"action": "staff_offboarding.applied", "metadata.resumed_identity_end": True})
