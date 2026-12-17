"""FF-20: facility maintenance reports, the work list and work visits.

Real app and MongoDB. The feature is off unless FACILITY_FEATURES names
``maintenance``.
"""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_fm"
ROOT = "/api/facility-maintenance"
USERS = {"manager_fm": "barn_manager", "trainer_fm": "trainer", "groom_fm": "groom",
         "owner_fm": "horse_owner", "owner2_fm": "horse_owner"}


def h(user="trainer_fm", barn=BARN):
    role = USERS.get(user, "trainer")
    return {"Authorization": f"Bearer {create_token(user, role, barn)}", "Content-Type": "application/json"}


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Maintenance Barn", "status": "active"})
    db.barns.insert_one({"id": "barn_other", "name": "Other Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.users.insert_one({"id": "trainer_other", "email": "to@example.test", "full_name": "Other", "role": "trainer",
                         "barn_id": "barn_other", "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    db.equipment_items.insert_many([
        {"id": "eq_trailer", "barn_id": BARN, "data": {"name": "Two-horse trailer", "category": "vehicle"}},
        {"id": "eq_foreign", "barn_id": "barn_other", "data": {"name": "Foreign mower"}},
    ])
    db.stall_assignments.insert_one({"id": "stall_7", "barn_id": BARN, "data": {"stall_id": "Stall 7"}})


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "maintenance")


@pytest.fixture
def db(isolated_app_database):
    seed(isolated_app_database)
    return isolated_app_database


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def report(client, rid="rep-0001", user="owner_fm", **extra):
    body = {"request_id": rid, "target": {"kind": "equipment_item", "id": "eq_trailer"},
            "description": "Left trailer light is out.", "observed_at": "2026-10-25T08:30:00-05:00"}
    body.update(extra)
    return client.post(f"{ROOT}/issues", headers=h(user), json=body)


def act(client, issue, action, rid, user="trainer_fm", **extra):
    return client.post(f"{ROOT}/issues/{issue['id']}/actions", headers=h(user),
                       json={"action": action, "request_id": rid, "version": issue["version"], **extra})


def resolve_body(**extra):
    body = {"work_performed": "Replaced the bulb and cleaned the contact.", "resolution": "Light works.",
            "performed_at": "2026-10-25T10:00:00+00:00", "performer_name": "County Trailer Repair"}
    body.update(extra)
    return body


# ------------------------------------------------------------ switch

def test_switch_off_hides_every_route_but_capabilities(client, db):
    assert report(client).status_code == 404
    assert client.get(f"{ROOT}/issues", headers=h()).status_code == 404
    assert client.get(f"{ROOT}/teams", headers=h("manager_fm")).status_code == 404
    caps = ok(client.get(f"{ROOT}/capabilities", headers=h()))
    assert caps["enabled"] is False and caps["can_report"] is False
    assert db.maintenance_issues.count_documents({}) == 0


def test_capabilities_name_what_is_not_built(client, db, on):
    caps = ok(client.get(f"{ROOT}/capabilities", headers=h("owner_fm")))
    assert caps["can_report"] is True and caps["can_work"] is False and caps["can_manage"] is False
    assert {"photos", "inspections", "contractor_access", "capital_budget", "email_notices", "sms_notices"} <= set(caps["unavailable"])
    assert ok(client.get(f"{ROOT}/capabilities", headers=h("manager_fm")))["can_manage"] is True


# ------------------------------------------------------------ R001 report and receipt

def test_report_commits_one_issue_and_its_receipt_replays(client, db, on):
    first = ok(report(client))
    receipt = first["receipt"]
    assert receipt["status"] == "reported" and receipt["request_id"] == "rep-0001" and first["replayed"] is False
    issue = first["issue"]
    assert issue["target"] == {"kind": "equipment_item", "id": "eq_trailer", "label": "Two-horse trailer"}
    assert issue["observed_at"] == "2026-10-25T13:30:00+00:00"
    assert issue["entered_at"] and issue["reporter"]["user_id"] == "owner_fm"
    again = ok(report(client))
    assert again["replayed"] is True and again["receipt"] == receipt
    assert db.maintenance_issues.count_documents({}) == 1
    reused = report(client, description="Something else entirely")
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "request_id_reused"


def test_unknown_observation_time_stays_unknown_and_offsetless_time_is_refused(client, db, on):
    issue = ok(report(client, rid="rep-unknown", observed_at=None))["issue"]
    assert issue["observed_at"] is None
    assert report(client, rid="rep-naive", observed_at="2026-10-25T08:30:00").status_code == 422


def test_targets_are_checked_in_the_barn(client, db, on):
    assert report(client, rid="rep-foreign", target={"kind": "equipment_item", "id": "eq_foreign"}).status_code == 404
    stall = ok(report(client, rid="rep-stall", target={"kind": "stall", "id": "stall_7"}))["issue"]
    assert stall["target"]["label"] == "Stall 7"
    place = ok(report(client, rid="rep-place", target={"kind": "place", "label": "Hay barn roof"}))["issue"]
    assert place["target"] == {"kind": "place", "id": None, "label": "Hay barn roof"}
    assert report(client, rid="rep-bad", target={"kind": "equipment_item", "id": {"$ne": None}}).status_code == 422


def test_photos_are_refused_rather_than_dropped(client, db, on):
    r = report(client, rid="rep-photo", photo_refs=[{"id": "m1", "source_version": "v1"}])
    assert r.status_code == 422 and "Photo" in r.text
    assert db.maintenance_issues.count_documents({}) == 0


def test_suspended_reporter_cannot_report(client, db, on):
    db.users.update_one({"id": "owner_fm"}, {"$set": {"account_status": "suspended"}})
    assert report(client).status_code in (401, 403)


# ------------------------------------------------------------ R002 routing and privacy

def _team(client, name="Grounds", members=("groom_fm",), rid=None):
    return ok(client.post(f"{ROOT}/teams", headers=h("manager_fm"),
                          json={"request_id": rid or f"team-{name.lower()}", "name": name, "member_ids": list(members)}))


def test_no_team_stays_visibly_unassigned(client, db, on):
    issue = ok(report(client))["issue"]
    assert issue["team"] is None and issue["setup_needed"] is True and issue["status"] == "reported"
    listing = ok(client.get(f"{ROOT}/issues", headers=h()))
    assert listing["unassigned"] == 1


def test_routing_prefers_the_target_rule_then_the_default(client, db, on):
    grounds, vehicles = _team(client, "Grounds"), _team(client, "Vehicles", members=("trainer_fm",))
    ok(client.put(f"{ROOT}/responsibilities", headers=h("manager_fm"), json={"target_kind": "*", "team_id": grounds["id"], "expected_team_id": None}))
    ok(client.put(f"{ROOT}/responsibilities", headers=h("manager_fm"),
                  json={"target_kind": "equipment_item", "target_id": "eq_trailer", "team_id": vehicles["id"], "expected_team_id": None}))
    trailer = ok(report(client))["issue"]
    roof = ok(report(client, rid="rep-roof", target={"kind": "place", "label": "Roof"}))["issue"]
    assert trailer["team"]["id"] == vehicles["id"] and roof["team"]["id"] == grounds["id"]
    # Routed to a team is not assigned to a person.
    assert trailer["status"] == "reported" and trailer["setup_needed"] is False
    # An archived team routes nowhere: the issue is unassigned, not mis-routed.
    ok(client.patch(f"{ROOT}/teams/{grounds['id']}", headers=h("manager_fm"), json={"version": grounds["version"], "archived": True}))
    later = ok(report(client, rid="rep-gate", target={"kind": "place", "label": "Gate"}))["issue"]
    assert later["team"] is None and later["setup_needed"] is True


def test_only_management_configures_routing(client, db, on):
    r = client.post(f"{ROOT}/teams", headers=h("trainer_fm"), json={"request_id": "team-x1", "name": "X"})
    assert r.status_code == 403
    assert client.put(f"{ROOT}/responsibilities", headers=h("trainer_fm"), json={"target_kind": "*", "team_id": None, "expected_team_id": None}).status_code == 403


def test_team_members_must_be_current_staff(client, db, on):
    r = client.post(f"{ROOT}/teams", headers=h("manager_fm"), json={"request_id": "team-own", "name": "T", "member_ids": ["owner_fm"]})
    assert r.status_code == 422
    r = client.post(f"{ROOT}/teams", headers=h("manager_fm"), json={"request_id": "team-for", "name": "T", "member_ids": ["trainer_other"]})
    assert r.status_code == 422


def test_reporter_sees_their_report_without_internal_notes(client, db, on):
    issue = ok(report(client))["issue"]
    issue = ok(act(client, issue, "note", "note-int-1", text="Supplier quoted $40; owner disputes.", visibility="internal"))["issue"]
    issue = ok(act(client, issue, "note", "note-pub-1", text="We are ordering the bulb.", visibility="reporter"))["issue"]
    assert len(issue["notes"]) == 2
    mine = ok(client.get(f"{ROOT}/issues/{issue['id']}", headers=h("owner_fm")))
    assert [n["text"] for n in mine["notes"]] == ["We are ordering the bulb."]
    assert "history" not in mine and "assignee" not in mine and "incident_id" not in mine
    # Another owner and another barn see nothing, with the same answer as missing.
    for user, barn in (("owner2_fm", BARN), ("trainer_other", "barn_other")):
        r = client.get(f"{ROOT}/issues/{issue['id']}", headers=h(user, barn))
        assert r.status_code == 404 and "Left trailer" not in r.text
    assert ok(client.get(f"{ROOT}/issues", headers=h("owner2_fm")))["items"] == []
    assert len(ok(client.get(f"{ROOT}/issues", headers=h("owner_fm")))["items"]) == 1


def test_reporter_cannot_work_their_own_issue(client, db, on):
    issue = ok(report(client))["issue"]
    assert act(client, issue, "start", "start-own-1", user="owner_fm").status_code == 403


# ------------------------------------------------------------ R003 work states

def test_work_states_follow_their_moves(client, db, on):
    issue = ok(report(client))["issue"]
    assert act(client, issue, "await_parts", "ap-early-1").status_code == 409
    issue = ok(act(client, issue, "assign", "assign-1", assignee_id="groom_fm"))["issue"]
    assert issue["status"] == "assigned" and issue["assignee"]["user_id"] == "groom_fm"
    issue = ok(act(client, issue, "start", "start-01"))["issue"]
    issue = ok(act(client, issue, "await_parts", "ap-0001", note="Bulb on order"))["issue"]
    assert issue["status"] == "awaiting_parts"
    issue = ok(act(client, issue, "resume", "resume-01"))["issue"]
    assert issue["status"] == "in_progress"
    issue = ok(act(client, issue, "resolve", "resolve-1", **resolve_body()))["issue"]
    assert issue["status"] == "resolved" and issue["resolution"]["performer"] == {"user_id": None, "name": "County Trailer Repair"}
    assert [e["action"] for e in issue["history"]] == ["reported", "assigned", "start", "await_parts", "resume", "resolved"]


def test_an_issue_may_be_resolved_straight_from_reported(client, db, on):
    issue = ok(report(client))["issue"]
    issue = ok(act(client, issue, "resolve", "resolve-direct", **resolve_body(performer_id="groom_fm", performer_name=None)))["issue"]
    assert issue["resolution"]["performer"]["user_id"] == "groom_fm"


@pytest.mark.parametrize("missing", ["work_performed", "resolution", "performed_at"])
def test_resolution_needs_work_performer_time_and_outcome(client, db, on, missing):
    issue = ok(report(client))["issue"]
    body = resolve_body()
    body.pop(missing)
    assert act(client, issue, "resolve", f"res-miss-{missing[:4]}", **body).status_code == 422
    body = resolve_body(performer_name=None)
    assert act(client, issue, "resolve", "res-no-perf", **body).status_code == 422
    assert act(client, issue, "resolve", "res-future", **resolve_body(performed_at="2099-01-01T00:00:00+00:00")).status_code == 422


def test_assignee_must_be_current_staff_in_the_barn(client, db, on):
    issue = ok(report(client))["issue"]
    assert act(client, issue, "assign", "as-owner", assignee_id="owner_fm").status_code == 422
    assert act(client, issue, "assign", "as-foreign", assignee_id="trainer_other").status_code == 422
    db.users.update_one({"id": "groom_fm"}, {"$set": {"account_status": "suspended"}})
    assert act(client, issue, "assign", "as-susp", assignee_id="groom_fm").status_code == 422


def test_rejection_and_duplicate_keep_the_report_and_need_a_reason(client, db, on):
    a = ok(report(client))["issue"]
    b = ok(report(client, rid="rep-0002", description="Trailer light broken"))["issue"]
    assert act(client, b, "close", "close-noreason", disposition="duplicate", duplicate_of=a["id"]).status_code == 422
    assert act(client, b, "close", "close-self", disposition="duplicate", duplicate_of=b["id"], reason="same").status_code == 422
    b = ok(act(client, b, "close", "close-dup", disposition="duplicate", duplicate_of=a["id"], reason="Same light"))["issue"]
    assert b["status"] == "closed" and b["disposition"]["duplicate_of"] == a["id"]
    assert b["description"] == "Trailer light broken"
    assert act(client, b, "start", "start-closed").status_code == 409


def test_need_more_information_keeps_the_issue_open(client, db, on):
    issue = ok(report(client))["issue"]
    issue = ok(act(client, issue, "request_information", "ask-0001", question="Which side, driver or passenger?"))["issue"]
    assert issue["status"] == "reported" and issue["open"] is True
    question = issue["information_requests"][0]
    mine = ok(client.get(f"{ROOT}/issues/{issue['id']}", headers=h("owner_fm")))
    assert mine["awaiting_your_answer"] is True
    assert act(client, mine, "answer_information", "ans-other", user="owner2_fm",
               question_id=question["id"], answer="x").status_code == 404
    answered = ok(act(client, mine, "answer_information", "ans-0001", user="owner_fm",
                      question_id=question["id"], answer="Driver side"))["issue"]
    assert answered["information_requests"][0]["answer"] == "Driver side" and answered["awaiting_your_answer"] is False


# ------------------------------------------------------------ R010 versions and request ids

def test_stale_version_is_refused_with_the_current_record(client, db, on):
    issue = ok(report(client))["issue"]
    ok(act(client, issue, "start", "start-a"))
    stale = act(client, issue, "assign", "assign-b", assignee_id="groom_fm")
    assert stale.status_code == 409
    detail = stale.json()["detail"]
    assert detail["code"] == "issue_changed" and detail["current"]["status"] == "in_progress"


def test_same_request_id_replays_instead_of_acting_twice(client, db, on):
    issue = ok(report(client))["issue"]
    first = ok(act(client, issue, "note", "note-once", text="Checked wiring", visibility="internal"))
    again = ok(act(client, issue, "note", "note-once", text="Checked wiring", visibility="internal"))
    assert again["replayed"] is True and len(again["issue"]["notes"]) == 1
    assert first["issue"]["version"] == again["issue"]["version"]


# ------------------------------------------------------------ R005 repair versus safe reuse

def test_resolving_does_not_return_a_restricted_target_to_service(client, db, on):
    issue = ok(report(client))["issue"]
    assert act(client, issue, "restrict", "restrict-tr", reason="Unsafe to tow").status_code == 403
    issue = ok(act(client, issue, "restrict", "restrict-1", user="manager_fm", reason="Unsafe to tow at night"))["issue"]
    assert issue["service"]["restricted"] is True
    assert act(client, issue, "verify_return_to_service", "verify-early", user="manager_fm",
               evidence="Looked fine").status_code == 409
    issue = ok(act(client, issue, "resolve", "resolve-r", **resolve_body()))["issue"]
    assert issue["service"]["restricted"] is True  # repair recorded, still out of service
    assert act(client, issue, "verify_return_to_service", "verify-tr", evidence="ok").status_code == 403
    issue = ok(act(client, issue, "verify_return_to_service", "verify-1", user="manager_fm",
                   evidence="Tested all lights with the truck connected."))["issue"]
    assert issue["service"]["restricted"] is False
    assert issue["service"]["verification"]["by"]["user_id"] == "manager_fm"
    assert issue["service"]["restriction"]["reason"] == "Unsafe to tow at night"


# ------------------------------------------------------------ R008 hazard, amendment, reopen

def test_hazard_flag_is_a_fact_and_incident_link_is_checked(client, db, on):
    issue = ok(report(client, potential_hazard=True))["issue"]
    assert issue["potential_hazard"] is True and "severity" not in issue
    assert ok(client.get(f"{ROOT}/issues", headers=h()))["hazards_without_incident"] == 1
    db.incidents.insert_one({"id": "inc_mine", "barn_id": BARN, "status": "open"})
    db.incidents.insert_one({"id": "inc_foreign", "barn_id": "barn_other", "status": "open"})
    assert act(client, issue, "link_incident", "link-ff", incident_id="inc_foreign").status_code == 422
    issue = ok(act(client, issue, "link_incident", "link-01", incident_id="inc_mine"))["issue"]
    assert issue["incident_id"] == "inc_mine"
    assert ok(client.get(f"{ROOT}/issues", headers=h()))["hazards_without_incident"] == 0
    assert "incident_id" not in ok(client.get(f"{ROOT}/issues/{issue['id']}", headers=h("owner_fm")))


def test_an_incident_about_a_horse_whose_owner_removed_the_worker_is_not_linked(client, db, on):
    # FD-27 (#1700): the worker reads no incident about that horse, so it can't be linked; another horse's can.
    db.horses.insert_one({"id": "h_fenced_fm", "barn_id": BARN, "name": "Fenced",
                          "removed_custodian_user_ids": ["trainer_fm"]})
    db.incidents.insert_one({"id": "inc_fenced", "barn_id": BARN, "horse_id": "h_fenced_fm", "status": "open"})
    db.incidents.insert_one({"id": "inc_mine", "barn_id": BARN, "status": "open"})
    issue = ok(report(client, potential_hazard=True))["issue"]
    refused = act(client, issue, "link_incident", "link-fd27", incident_id="inc_fenced")
    assert refused.status_code == 422 and "not in this barn" in refused.text, refused.text
    issue = ok(act(client, issue, "link_incident", "link-02", incident_id="inc_mine"))["issue"]
    assert issue["incident_id"] == "inc_mine"


def test_amending_a_resolution_keeps_the_original_and_reopen_keeps_history(client, db, on):
    issue = ok(report(client))["issue"]
    issue = ok(act(client, issue, "resolve", "resolve-am", **resolve_body()))["issue"]
    assert act(client, issue, "amend_resolution", "amend-noreason", resolution="Light works now").status_code == 422
    issue = ok(act(client, issue, "amend_resolution", "amend-1", reason="Wrong part recorded",
                   work_performed="Replaced the socket, not the bulb."))["issue"]
    assert issue["resolution"]["work_performed"] == "Replaced the socket, not the bulb."
    assert issue["resolution"]["performer"]["name"] == "County Trailer Repair"
    assert issue["resolution_amendments"][0]["previous"]["work_performed"].startswith("Replaced the bulb")
    assert act(client, issue, "reopen", "reopen-noreason").status_code == 422
    issue = ok(act(client, issue, "reopen", "reopen-1", reason="Light failed again"))["issue"]
    assert issue["status"] == "reported" and issue["open"] is True and issue["resolution"] is None
    reopened = issue["history"][-1]
    assert reopened["action"] == "reopened" and reopened["previous_resolution"]["work_performed"].startswith("Replaced the socket")


# ------------------------------------------------------------ R006 reporter notices

def test_outcomes_notify_the_reporter_once_each(client, db, on):
    issue = ok(report(client))["issue"]
    issue = ok(act(client, issue, "request_information", "ask-000n", question="Which side?"))["issue"]
    issue = ok(act(client, issue, "resolve", "resolve-n", **resolve_body()))["issue"]
    rows = list(db.notifications.find({"user_id": "owner_fm"}, {"_id": 0}))
    assert sorted(r["event_type"] for r in rows) == ["facility_maintenance.information_requested", "facility_maintenance.resolved"]
    assert all(r["link"] == f"/maintenance/issues/{issue['id']}" for r in rows)
    assert all("disputes" not in (r["summary"] or "") for r in rows)
    assert [n["state"] for n in issue["notices"]] == ["delivered", "delivered"]
    assert db.notifications.count_documents({"user_id": {"$ne": "owner_fm"}}) == 0


def test_notice_to_a_reporter_without_access_is_not_sent_and_retries_without_redoing_work(client, db, on):
    issue = ok(report(client))["issue"]
    db.users.update_one({"id": "owner_fm"}, {"$set": {"account_status": "suspended"}})
    issue = ok(act(client, issue, "resolve", "resolve-s", **resolve_body()))["issue"]
    notice = issue["notices"][0]
    assert notice["state"] == "not_sent" and db.notifications.count_documents({}) == 0
    db.users.update_one({"id": "owner_fm"}, {"$set": {"account_status": "active"}})
    version = issue["version"]
    retried = ok(client.post(f"{ROOT}/issues/{issue['id']}/notices/{notice['id']}/retry", headers=h()))["issue"]
    assert retried["notices"][0]["state"] == "delivered" and retried["notices"][0]["attempts"] == 2
    assert retried["version"] == version and len(retried["history"]) == len(issue["history"])
    assert db.notifications.count_documents({}) == 1
    again = ok(client.post(f"{ROOT}/issues/{issue['id']}/notices/{notice['id']}/retry", headers=h()))
    assert again["replayed"] is True and db.notifications.count_documents({}) == 1


# ------------------------------------------------------------ R004 visits

def test_a_visit_groups_open_issues_and_resolves_none_of_them(client, db, on):
    a = ok(report(client))["issue"]
    b = ok(report(client, rid="rep-v2", target={"kind": "place", "label": "Gate"}))["issue"]
    closed = ok(report(client, rid="rep-v3", target={"kind": "place", "label": "Fence"}))["issue"]
    ok(act(client, closed, "close", "close-v3", disposition="rejected", reason="Not ours"))
    body = {"request_id": "visit-0001", "title": "Saturday repair visit", "scheduled_for": "2026-10-31T09:00:00-05:00",
            "issue_ids": [a["id"], b["id"]], "materials": "Bulbs, hinge", "access_plan": "Gate code from office"}
    assert client.post(f"{ROOT}/visits", headers=h("owner_fm"), json=body).status_code == 403
    bad = dict(body, request_id="visit-0002", issue_ids=[a["id"], closed["id"]])
    assert client.post(f"{ROOT}/visits", headers=h(), json=bad).status_code == 422
    visit = ok(client.post(f"{ROOT}/visits", headers=h(), json=body))
    assert ok(client.post(f"{ROOT}/visits", headers=h(), json=body))["id"] == visit["id"]
    assert visit["id"] in ok(client.get(f"{ROOT}/issues/{a['id']}", headers=h()))["visit_ids"]
    ok(act(client, ok(client.get(f"{ROOT}/issues/{a['id']}", headers=h())), "resolve", "resolve-v1", **resolve_body()))
    done = ok(client.post(f"{ROOT}/visits/{visit['id']}/complete", headers=h(), json={"version": visit["version"], "note": "Gate hinge on back order"}))
    assert done["visit"]["status"] == "done" and done["still_open"] == [b["id"]]
    assert ok(client.get(f"{ROOT}/issues/{b['id']}", headers=h()))["status"] == "reported"
    assert set(done["visit"]) >= {"materials", "access_plan"} and "permissions" not in done["visit"]


# ------------------------------------------------------------ pickers

def test_pickers_are_for_workers_and_skip_archived_and_non_current(client, db, on):
    db.equipment_items.insert_one({"id": "eq_old", "barn_id": BARN, "archived_at": "2026-01-01", "data": {"name": "Old saddle"}})
    db.users.update_one({"id": "groom_fm"}, {"$set": {"account_status": "suspended"}})
    assert client.get(f"{ROOT}/targets", headers=h("owner_fm")).status_code == 403
    assert client.get(f"{ROOT}/people", headers=h("owner_fm")).status_code == 403
    targets = ok(client.get(f"{ROOT}/targets", headers=h()))
    assert [t["id"] for t in targets["equipment_item"]] == ["eq_trailer"]
    assert [t["label"] for t in targets["stall"]] == ["Stall 7"]
    people = {p["id"] for p in ok(client.get(f"{ROOT}/people", headers=h()))["items"]}
    assert people == {"manager_fm", "trainer_fm"}
    assert report(client, rid="rep-old", target={"kind": "equipment_item", "id": "eq_old"}).status_code == 404


# ------------------------------------------------------------ review fixes

def test_pending_accounts_are_not_current_staff(client, db, on):
    db.users.update_one({"id": "groom_fm"}, {"$set": {"role_status": "pending_review"}})
    issue = ok(report(client))["issue"]
    assert act(client, issue, "assign", "as-pending", assignee_id="groom_fm").status_code == 422
    assert "groom_fm" not in {p["id"] for p in ok(client.get(f"{ROOT}/people", headers=h()))["items"]}


def _second_barn_member(db, uid, role):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": "horse_owner",
                         "barn_id": "barn_other", "email_verified": True, "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": f"m_{uid}", "user_id": uid, "barn_id": BARN, "account_id": BARN,
                                       "account_type": "facility", "membership_status": "active", "role": role,
                                       "source": "invite"})


def test_second_barn_members_count_here_with_the_role_they_hold_here(client, db, on):
    _second_barn_member(db, "guest_groom", "groom")
    _second_barn_member(db, "guest_owner", "horse_owner")
    issue = ok(report(client))["issue"]
    assert "guest_groom" in {p["id"] for p in ok(client.get(f"{ROOT}/people", headers=h()))["items"]}
    assert act(client, issue, "assign", "as-guest-own", assignee_id="guest_owner").status_code == 422
    assert ok(act(client, issue, "assign", "as-guest", assignee_id="guest_groom"))["issue"]["assignee"]["user_id"] == "guest_groom"
    # A reporter working here through a second membership still gets notices.
    mine = ok(client.post(f"{ROOT}/issues", headers={**h("guest_owner", "barn_other"), "X-Active-Barn": BARN},
                          json={"request_id": "rep-guest1", "target": {"kind": "place", "label": "Gate"},
                                "description": "Gate sags", "observed_at": None}))["issue"]
    resolved = ok(act(client, mine, "resolve", "resolve-guest", **resolve_body()))["issue"]
    assert resolved["notices"][0]["state"] == "delivered"
    assert db.notifications.count_documents({"user_id": "guest_owner"}) == 1


def test_a_notice_left_pending_by_a_failure_is_delivered_on_replay(client, db, on, monkeypatch):
    from core import facility_maintenance as fm
    issue = ok(report(client))["issue"]
    real = fm._deliver

    async def broken(*args, **kwargs):
        raise RuntimeError("process died here")
    monkeypatch.setattr(fm, "_deliver", broken)
    body = resolve_body()
    resolved = ok(act(client, issue, "resolve", "resolve-crash", **body))["issue"]
    assert resolved["status"] == "resolved" and resolved["notices"][0]["state"] == "pending"
    assert db.notifications.count_documents({}) == 0
    monkeypatch.setattr(fm, "_deliver", real)
    again = ok(act(client, issue, "resolve", "resolve-crash", **body))
    assert again["replayed"] is True and again["issue"]["notices"][0]["state"] == "delivered"
    assert db.notifications.count_documents({}) == 1


def test_team_and_visit_ids_are_not_reused_for_a_different_body(client, db, on):
    first = _team(client, "Grounds", rid="team-same")
    again = ok(client.post(f"{ROOT}/teams", headers=h("manager_fm"), json={"request_id": "team-same", "name": "Grounds", "member_ids": ["groom_fm"]}))
    assert again["id"] == first["id"] and again["replayed"] is True
    other = client.post(f"{ROOT}/teams", headers=h("manager_fm"), json={"request_id": "team-same", "name": "Barn"})
    assert other.status_code == 409
    assert db.audit_log.count_documents({"action": "facility_maintenance.team_created"}) == 1


def test_routing_is_fenced_on_the_team_the_manager_saw(client, db, on):
    a, b = _team(client, "Grounds"), _team(client, "Vehicles", members=("trainer_fm",))
    ok(client.put(f"{ROOT}/responsibilities", headers=h("manager_fm"), json={"target_kind": "*", "team_id": a["id"], "expected_team_id": None}))
    stale = client.put(f"{ROOT}/responsibilities", headers=h("manager_fm"), json={"target_kind": "*", "team_id": b["id"], "expected_team_id": None})
    assert stale.status_code == 409 and stale.json()["detail"]["current"]["team_id"] == a["id"]
    ok(client.put(f"{ROOT}/responsibilities", headers=h("manager_fm"), json={"target_kind": "*", "team_id": b["id"], "expected_team_id": a["id"]}))
    assert client.put(f"{ROOT}/responsibilities", headers=h("manager_fm"), json={"target_kind": "*", "team_id": None}).status_code == 422


def test_reporter_view_names_no_staff(client, db, on):
    issue = ok(report(client))["issue"]
    issue = ok(act(client, issue, "request_information", "ask-staff", question="Which side?"))["issue"]
    issue = ok(act(client, issue, "resolve", "resolve-staff", **resolve_body(performer_id="groom_fm", performer_name=None)))["issue"]
    mine = ok(client.get(f"{ROOT}/issues/{issue['id']}", headers=h("owner_fm")))
    text = str(mine)
    assert "Groom_Fm" not in text and "groom_fm" not in text and "Trainer_Fm" not in text and "trainer_fm" not in text
    assert mine["resolution"]["performer"] == {"name": "Barn staff"} and mine["resolution"]["work_performed"]


def test_a_closed_issue_cannot_restrict_its_target(client, db, on):
    issue = ok(report(client))["issue"]
    issue = ok(act(client, issue, "close", "close-rx", disposition="rejected", reason="Not ours"))["issue"]
    assert act(client, issue, "restrict", "restrict-cl", user="manager_fm", reason="x").status_code == 409


def test_malformed_bodies_are_422_not_500(client, db, on):
    assert report(client, rid="rep-kind", target={"kind": {"a": 1}}).status_code == 422
    r = client.post(f"{ROOT}/teams", headers=h("manager_fm"), json={"request_id": "team-bad", "name": "T", "member_ids": [{"a": 1}]})
    assert r.status_code == 422


def test_the_same_request_losing_its_own_race_gets_the_recorded_result(client, db, on, monkeypatch):
    from core import facility_maintenance as fm
    issue = ok(report(client))["issue"]
    first = ok(act(client, issue, "note", "note-race", text="Checked", visibility="internal"))
    # Replay from a reader that saw the old version just before the original committed.
    stale = dict(db.maintenance_issues.find_one({"id": issue["id"]}, {"_id": 0}), version=issue["version"], request_log=[])
    calls = {"n": 0}
    real = fm._issue

    async def first_read_stale(db_, user, issue_id):
        calls["n"] += 1
        return stale if calls["n"] == 1 else await real(db_, user, issue_id)
    monkeypatch.setattr(fm, "_issue", first_read_stale)
    again = ok(act(client, issue, "note", "note-race", text="Checked", visibility="internal"))
    assert again["replayed"] is True and again["issue"]["version"] == first["issue"]["version"]
    assert len(again["issue"]["notes"]) == 1
