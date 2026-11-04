"""FF-22-R008 (FACILITY_FEATURES=offboarding): a read-only offboarding preview.

Management sees, for one staff member of the barn (current or not), the grants they hold and
gave with what a suspension or an account end does to each (founder, 25 Oct 2026, as the
modules enforce it), their open work and scheduled duties, and the current staff who could
take each over. The preview changes nothing but its own audit row. Real app and MongoDB."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN, OTHER = "barn_off", "barn_off_other"
ROOT = "/api/staff-offboarding"
USERS = {"mgr_o": "barn_manager", "groom_o": "groom", "ws_o": "working_student", "trainer_o": "trainer",
         "gone_o": "groom", "owner_o": "horse_owner"}
SOON = (date.today() + timedelta(days=2)).isoformat()
FUTURE = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Offboard Barn", "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    # The groom being offboarded is already suspended; another groom has ended.
    db.users.update_one({"id": "groom_o"}, {"$set": {"account_status": "suspended"}})
    db.users.update_one({"id": "gone_o"}, {"$set": {"disabled": True}})
    db.users.insert_one({"id": "far_o", "email": "far_o@example.test", "full_name": "far_o", "role": "groom",
                         "barn_id": OTHER, "email_verified": True, "account_status": "active", "role_status": "active"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "offboarding")


def seed(db):
    g = "groom_o"
    db.barn_privilege_grants.insert_many([
        {"id": "bg_in", "barn_id": BARN, "kind": "invoice_draft_preparation", "grantee_user_id": g,
         "grantor_user_id": "mgr_o", "status": "active"},
        {"id": "bg_cover", "barn_id": BARN, "kind": "lesson_cover", "grantee_user_id": "trainer_o",
         "grantor_user_id": g, "status": "active"},
        {"id": "bg_inv", "barn_id": BARN, "kind": "invoice_authority", "grantee_user_id": "ws_o",
         "grantor_user_id": g, "status": "pending"},
        {"id": "bg_old", "barn_id": BARN, "kind": "lesson_cover", "grantee_user_id": g, "grantor_user_id": "mgr_o",
         "status": "revoked"},
    ])
    db.trainer_billing_action_grants.insert_many([
        {"id": "tb_in", "barn_id": BARN, "grantee_user_id": g, "grantor_user_id": "trainer_o", "status": "active"},
        {"id": "tb_out", "barn_id": BARN, "grantee_user_id": "ws_o", "grantor_user_id": g, "status": "active"},
    ])
    db.delegations.insert_many([
        {"id": "dl_out", "barn_id": BARN, "from_user_id": g, "to_user_id": "ws_o", "status": "active",
         "starts_at": "2026-01-01T00:00:00+00:00", "ends_at": FUTURE, "capabilities": ["operations:write"]},
        {"id": "dl_past", "barn_id": BARN, "from_user_id": "mgr_o", "to_user_id": g, "status": "active",
         "starts_at": "2026-01-01T00:00:00+00:00", "ends_at": "2026-01-02T00:00:00+00:00", "capabilities": []},
    ])
    db.horse_access_grants.insert_many([
        {"id": "hg_out", "barn_id": BARN, "horse_id": "h1", "grant_type": "lessee", "grantee_user_id": "owner_o",
         "granted_by_user_id": g, "status": "active"},
        {"id": "hg_far", "barn_id": OTHER, "horse_id": "h9", "grant_type": "lessee", "grantee_user_id": g,
         "granted_by_user_id": "far_o", "status": "active"},
    ])
    db.horse_provider_assignments.insert_one({"id": "hpa1", "barn_id": BARN, "horse_id": "h1", "provider_user_id": g,
                                              "status": "active"})
    db.turnout_plan_designees.insert_many([
        {"barn_id": BARN, "user_id": g, "designated_by": "mgr_o", "revoked_at": None},
        {"barn_id": BARN, "user_id": "ws_o", "designated_by": g, "revoked_at": None},
    ])
    db.tasks.insert_many([
        {"id": "t_open", "barn_id": BARN, "title": "Night check", "assignee_user_id": g, "status": "scheduled",
         "scheduled_at": FUTURE},
        {"id": "t_done", "barn_id": BARN, "title": "Done", "assignee_user_id": g, "status": "completed"},
    ])
    db.task_templates.insert_many([
        {"id": "tt_on", "barn_id": BARN, "title": "Evening hay", "default_assignee_user_id": g, "active": True},
        {"id": "tt_off", "barn_id": BARN, "title": "Old routine", "default_assignee_user_id": g, "active": False},
    ])
    db.staff_task_assignments.insert_many([
        {"id": "st_open", "barn_id": BARN, "assigned_user_id": g, "data": {"title": "Sweep aisle", "status": "blocked"}},
        {"id": "st_done", "barn_id": BARN, "assigned_user_id": g, "data": {"title": "Old", "status": "complete"}},
    ])
    db.shift_handoff_reports.insert_many([
        {"id": "ho_open", "barn_id": BARN, "data": {"outgoing_staff_user_id": g, "status": "submitted"}},
        {"id": "ho_done", "barn_id": BARN, "data": {"incoming_staff_user_id": g, "status": "reviewed"}},
    ])
    db.maintenance_issues.insert_many([
        # Real issues carry their reporter and create request (a unique index once maintenance has run).
        {"id": "mi_open", "barn_id": BARN, "status": "assigned", "assignee": {"user_id": g, "name": g},
         "reporter": {"user_id": "mgr_o"}, "create_request_id": "mi-open", "target": {"kind": "place", "label": "Wash rack"}},
        {"id": "mi_closed", "barn_id": BARN, "status": "closed", "assignee": {"user_id": g, "name": g},
         "reporter": {"user_id": "mgr_o"}, "create_request_id": "mi-closed", "target": {"kind": "place", "label": "Gate"}},
    ])
    db.training_event_duties.insert_one({"event_id": "ev1", "barn_id": BARN, "sections": [{"key": "arrival", "items": [
        {"id": "dty_a", "label": "Unload horses", "assignee": {"user_id": g}, "status": "open"},
        {"id": "dty_b", "label": "Feed and water", "assignee": {"user_id": g}, "status": "done"},
        {"id": "dty_c", "label": "Clean trailer", "assignee": {"user_id": "ws_o"}, "status": "open"}]}]})
    db.staff_shifts.insert_many([
        {"id": "sh_soon", "barn_id": BARN, "staff_user_id": g, "data": {"shift_start": f"{SOON}T06:00", "area": "Barn A"}},
        {"id": "sh_old", "barn_id": BARN, "staff_user_id": g,
         "data": {"shift_start": "2020-01-01T06:00", "shift_end": "2020-01-01T14:00"}},
        {"id": "sh_text", "barn_id": BARN, "data": {"staff_user_id": g, "shift_start": "Tuesday mornings"}},
    ])
    db.time_clock_entries.insert_many([
        {"id": "tc_open", "barn_id": BARN, "data": {"staff_user_id": g, "clock_in": "2026-10-30T06:00:00Z"}},
        {"id": "tc_done", "barn_id": BARN, "data": {"staff_user_id": g, "clock_in": "2026-10-29T06:00:00Z",
                                                    "clock_out": "2026-10-29T14:00:00Z"}},
    ])


def _snapshot(db):
    return {name: sorted(str(sorted(d.items())) for d in db[name].find({}, {"_id": 0}))
            for name in db.list_collection_names() if name != "audit_log"}


def test_off_the_preview_is_not_found_and_capabilities_say_so(client, db):
    assert client.get(f"{ROOT}/capabilities", headers=h("mgr_o")).json() == {
        "enabled": False, "can_preview": False, "can_apply": False, "not_built": {}}
    assert client.post(f"{ROOT}/preview", headers=h("mgr_o"), json={"staff_user_id": "groom_o"}).status_code == 404


def test_management_sees_access_work_schedule_and_who_could_take_over(client, db, on):
    seed(db)
    before = _snapshot(db)
    caps = client.get(f"{ROOT}/capabilities", headers=h("mgr_o")).json()
    assert caps["enabled"] and caps["can_preview"] and caps["can_apply"] is False
    r = client.post(f"{ROOT}/preview", headers=h("mgr_o"), json={"staff_user_id": "groom_o"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["person"] == {"id": "groom_o", "name": "groom_o", "role": "groom", "membership_here": "home_barn",
                              "membership_status": "suspended", "current": False}
    received = {(i["kind"], i["id"]): (i["on_suspend"], i["on_account_end"]) for i in body["access"]["received"]}
    assert received == {
        ("staff_grant", "bg_in"): ("unusable", "ends"),
        ("trainer_billing_grant", "tb_in"): ("unusable", "ends"),
        ("provider_assignment", "hpa1"): ("unusable", "ends"),
        ("turnout_designation", "mgr_o"): ("unusable", "ends"),
    }  # the revoked grant, the expired delegation and the other barn's horse grant are not listed
    given = {(i["kind"], i["id"]): (i["on_suspend"], i["on_account_end"]) for i in body["access"]["given"]}
    assert given == {
        ("staff_grant", "bg_cover"): ("keeps_running", "ends"),     # lesson cover: FF-04-R009
        ("staff_grant", "bg_inv"): ("unchanged", "unchanged"),      # invoice authority follows the grantee
        ("delegation", "dl_out"): ("paused", "ends"),
        ("trainer_billing_grant", "tb_out"): ("paused", "ends"),  # the program refuses a suspended trainer
        ("horse_grant", "hg_out"): ("keeps_running", "ends"),
        ("turnout_designation", "ws_o"): ("paused", "ends"),
    }
    work = {(w["kind"], w["id"]) for w in body["open_work"]}
    assert work == {("task", "t_open"), ("task_template", "tt_on"), ("staff_task", "st_open"),
                    ("handoff", "ho_open"), ("maintenance_issue", "mi_open"), ("event_duty", "dty_a")}
    assert next(w for w in body["open_work"] if w["id"] == "ho_open")["label"] == "Shift handoff (outgoing)"
    scheduled = {s["id"]: s for s in body["scheduled"]}
    assert set(scheduled) == {"sh_soon", "sh_text", "tc_open"}  # the 2020 shift is history
    assert scheduled["sh_soon"]["time_readable"] and not scheduled["sh_text"]["time_readable"]
    # Current staff only, never the person being offboarded, an ended account or another barn's staff.
    assert [p["id"] for p in body["replacement_candidates"]] == ["mgr_o", "trainer_o", "ws_o"]
    assert body["counts"] == {"received": 4, "given": 6, "open_work": 6, "scheduled": 3}
    assert body["truncated"] == []
    assert body["changes_nothing"] is True
    assert _snapshot(db) == before
    audit = db.audit_log.find_one({"action": "staff_offboarding.previewed"}, {"_id": 0})
    assert audit and audit["resource_id"] == "groom_o"


def test_a_current_staff_member_with_nothing_open_previews_empty(client, db, on):
    r = client.post(f"{ROOT}/preview", headers=h("mgr_o"), json={"staff_user_id": "ws_o"})
    assert r.status_code == 200
    body = r.json()
    assert body["person"]["current"] is True and body["person"]["membership_status"] == "active"
    assert body["counts"] == {"received": 0, "given": 0, "open_work": 0, "scheduled": 0}
    assert "ws_o" not in [p["id"] for p in body["replacement_candidates"]]


@pytest.mark.parametrize("who", ["ws_o", "trainer_o", "owner_o"])
def test_only_barn_management_may_preview(client, db, on, who):
    r = client.post(f"{ROOT}/preview", headers=h(who), json={"staff_user_id": "groom_o"})
    assert r.status_code == 403
    caps = client.get(f"{ROOT}/capabilities", headers=h(who)).json()
    assert caps["can_preview"] is False


@pytest.mark.parametrize("target,status", [("far_o", 404), ("owner_o", 404), ("nobody", 404), ("", 422)])
def test_the_target_must_be_staff_of_this_barn(client, db, on, target, status):
    r = client.post(f"{ROOT}/preview", headers=h("mgr_o"), json={"staff_user_id": target})
    assert r.status_code == status
    assert not db.audit_log.find_one({"action": "staff_offboarding.previewed"})


def test_an_ended_staff_member_can_still_be_previewed(client, db, on):
    r = client.post(f"{ROOT}/preview", headers=h("mgr_o"), json={"staff_user_id": "gone_o"})
    assert r.status_code == 200
    assert r.json()["person"]["membership_status"] == "ended"


def test_a_second_barn_staff_member_is_previewed_here_and_can_take_work_over(client, db, on):
    db.account_memberships.insert_one({"id": "am_far", "user_id": "far_o", "barn_id": BARN, "account_id": BARN,
                                       "account_type": "facility", "source": "invite", "role": "groom",
                                       "membership_status": "active"})
    r = client.post(f"{ROOT}/preview", headers=h("mgr_o"), json={"staff_user_id": "far_o"})
    assert r.status_code == 200
    assert r.json()["person"]["membership_here"] == "second_barn"
    r = client.post(f"{ROOT}/preview", headers=h("mgr_o"), json={"staff_user_id": "groom_o"})
    assert "far_o" in [p["id"] for p in r.json()["replacement_candidates"]]


def test_an_ended_second_barn_membership_reads_as_ended_here_and_is_no_candidate(client, db, on):
    db.account_memberships.insert_one({"id": "am_far_ended", "user_id": "far_o", "barn_id": BARN, "account_id": BARN,
                                       "account_type": "facility", "source": "invite", "role": "groom",
                                       "membership_status": "ended"})
    r = client.post(f"{ROOT}/preview", headers=h("mgr_o"), json={"staff_user_id": "far_o"})
    assert r.status_code == 200
    assert r.json()["person"]["membership_status"] == "ended" and r.json()["person"]["current"] is False
    r = client.post(f"{ROOT}/preview", headers=h("mgr_o"), json={"staff_user_id": "groom_o"})
    assert "far_o" not in [p["id"] for p in r.json()["replacement_candidates"]]


def test_past_the_read_limit_the_newest_records_are_shown_and_the_cut_is_named(client, db, on):
    db.staff_shifts.insert_many([{"id": f"old{n}", "barn_id": BARN, "staff_user_id": "ws_o",
                                  "data": {"shift_start": "2020-01-01T06:00"}} for n in range(205)])
    db.staff_shifts.insert_one({"id": "next", "barn_id": BARN, "staff_user_id": "ws_o",
                                "data": {"shift_start": f"{SOON}T06:00"}})
    body = client.post(f"{ROOT}/preview", headers=h("mgr_o"), json={"staff_user_id": "ws_o"}).json()
    assert [s["id"] for s in body["scheduled"]] == ["next"]
    assert body["truncated"] == ["staff_shifts"]


def test_an_active_staff_membership_here_wins_over_an_ended_one_and_non_staff_rows_do_not_count(client, db, on):
    db.account_memberships.insert_many([
        {"id": "am_g", "user_id": "far_o", "barn_id": BARN, "account_type": "facility", "source": "invite",
         "role": "groom", "membership_status": "ended"},
        {"id": "am_t", "user_id": "far_o", "barn_id": BARN, "account_type": "facility", "source": "invite",
         "role": "trainer", "membership_status": "active"},
        {"id": "am_o", "user_id": "far_o", "barn_id": BARN, "account_type": "facility", "source": "invite",
         "role": "horse_owner", "membership_status": "active"},
    ])
    person = client.post(f"{ROOT}/preview", headers=h("mgr_o"), json={"staff_user_id": "far_o"}).json()["person"]
    assert (person["role"], person["membership_status"], person["current"]) == ("trainer", "active", True)


def test_event_duties_are_matched_by_an_open_item_of_the_person(client, db, on):
    db.training_event_duties.insert_many([
        # This person's item is done; an open item is someone else's: nothing to list.
        {"event_id": "ev2", "barn_id": BARN, "sections": [{"key": "arrival", "items": [
            {"id": "dty_d", "label": "Done", "assignee": {"user_id": "ws_o"}, "status": "done"},
            {"id": "dty_e", "label": "Theirs", "assignee": {"user_id": "trainer_o"}, "status": "open"}]}]},
        {"event_id": "ev3", "barn_id": BARN, "sections": [{"key": "a", "items": []}, {"key": "b", "items": [
            {"id": "dty_f", "label": "Load tack", "assignee": {"user_id": "ws_o"}, "status": "open"}]}]},
    ])
    work = client.post(f"{ROOT}/preview", headers=h("mgr_o"), json={"staff_user_id": "ws_o"}).json()["open_work"]
    assert [(w["kind"], w["id"], w["event_id"]) for w in work] == [("event_duty", "dty_f", "ev3")]


def member_row(user_id, role, status="active", **extra):
    return {"id": f"m_{user_id}_{role}", "user_id": user_id, "barn_id": BARN, "account_id": BARN, "account_type": "facility",
            "membership_status": status, "source": "invite", "role": role, **extra}


def test_people_is_off_with_the_switch_and_for_anyone_but_management(client, db, monkeypatch):
    assert client.get(f"{ROOT}/people", headers=h("mgr_o")).status_code == 404
    monkeypatch.setenv("FACILITY_FEATURES", "offboarding")
    for user in ("ws_o", "trainer_o", "owner_o"):
        assert client.get(f"{ROOT}/people", headers=h(user)).status_code == 403


def test_people_lists_who_can_be_offboarded_here(client, db, on):
    """Everyone the preview admits who hasn't ended: suspended stays on the list, a guest appears with the role held here."""
    db.users.insert_many([
        {"id": f"{uid}_o", "email": f"{uid}@example.test", "full_name": f"{uid}_o", "role": "horse_owner", "barn_id": OTHER,
         "email_verified": True, "account_status": "active", "role_status": "active"} for uid in ("guest", "second", "left", "held")])
    db.account_memberships.insert_many([
        member_row("guest_o", "trainer"), member_row("second_o", "rider"), member_row("second_o", "groom"),
        member_row("left_o", "groom", "ended"), member_row("held_o", "groom", "ended", id="m_held_first"), member_row("held_o", "groom", "suspended"),
        member_row("far_o", "groom", barn_id=OTHER, account_id=OTHER), member_row("mirror_o", "groom", source="users_mirror")])
    people = client.get(f"{ROOT}/people", headers=h("mgr_o")).json()["people"]
    by_id = {p["id"]: p for p in people}
    assert sorted(by_id) == ["groom_o", "guest_o", "held_o", "second_o", "trainer_o", "ws_o"]  # not ended, far, an owner or the caller
    assert (by_id["guest_o"]["role"], by_id["guest_o"]["membership_here"]) == ("trainer", "second_barn")
    assert by_id["second_o"]["role"] == "groom"                                # a staff row after a rider row is still offboarded
    assert by_id["groom_o"]["membership_status"] == "suspended"
    assert by_id["held_o"]["membership_status"] == "suspended"
    assert [p["name"] for p in people] == sorted(p["name"] for p in people)
    assert set(people[0]) == {"id", "name", "role", "membership_here", "membership_status"}    # no email leaves here
    for person in people:                                                      # the list and the preview agree
        assert client.post(f"{ROOT}/preview", headers=h("mgr_o"), json={"staff_user_id": person["id"]}).status_code == 200
