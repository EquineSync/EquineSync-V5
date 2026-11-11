"""G1 WS-E safeguarding (HLF-114 restricted or disputed guardian authority,
HLF-115 protected reporting and the guardian-notice exception, HLF-116
emergency veterinary authorization limits). HLF-118 is in
test_community_help_hlf118.py on that router's harness. In-process."""
from __future__ import annotations

import pytest

from core.auth import create_token
from core.minor_safety import WORKFLOW_LESSON_READY, guardian_minor_workflow_gate

BARN = "barn_e5"


def _headers(user_id: str, role: str, barn: str = BARN):
    return {"Authorization": f"Bearer {create_token(user_id, role, barn)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "E5 Barn", "status": "active"})
    for uid, role, name, barn in (("e5_admin", "admin", "Ada Admin", BARN), ("e5_mgr", "barn_manager", "Max Manager", BARN),
                                  ("e5_trainer", "trainer", "Tess Trainer", BARN), ("e5_groom", "groom", "Gus Groom", BARN),
                                  ("e5_parent", "parent", "Pat Parent", BARN), ("e5_parent2", "parent", "Perry Parent", BARN),
                                  ("e5_owner", "horse_owner", "Olive Owner", BARN), ("e5_other", "horse_owner", "Oscar Other", BARN),
                                  ("e5_teen", "rider", "Tina Teen", BARN)):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role, "barn_id": barn,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": "e5_owner"})
    # Founder C47: the barn admin who sends these messages to minors runs a training program here.
    db.training_program_runners.insert_one({"_id": f"tpr:{BARN}:e5_admin", "barn_id": BARN, "user_id": "e5_admin", "on": True, "version": 1})


def _student(db, sid="stu_teen", user_id="e5_teen", birth="2011-05-01"):
    db.student_profiles.insert_one({"id": sid, "barn_id": BARN, "full_name": "Tina Teen", "birthdate": birth, "minor_status": "minor_13_17",
                                    "user_id": user_id, "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    db.riders.insert_one({"id": "rider_teen", "barn_id": BARN, "full_name": "Tina Teen", "student_profile_id": sid, "minor_status": "minor_13_17"})


def test_guardian_authority_can_be_restricted_and_the_gate_honours_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db); _student(db)
    admin, groom = _headers("e5_admin", "admin"), _headers("e5_groom", "groom")
    link = client.post("/api/student-profiles/stu_teen/guardian-links", headers=admin, json={"guardian_user_id": "e5_parent", "relationship": "parent", "is_primary": True})
    assert link.status_code in (200, 201), link.text
    link_id = link.json().get("id") or link.json().get("link", {}).get("id")
    assert link_id
    listed = client.get("/api/student-profiles/stu_teen/guardian-links", headers=admin)
    assert listed.status_code == 200 and listed.json()["links"][0]["guardian_name"] == "Pat Parent" and "LESSON_PARTICIPATION" in listed.json()["authority_scopes"]

    assert client.post(f"/api/student-profiles/stu_teen/guardian-links/{link_id}/restrict", headers=groom, json={"restricted_scopes": ["LESSON_PARTICIPATION"], "reason": "x"}).status_code == 403
    assert client.post(f"/api/student-profiles/stu_teen/guardian-links/{link_id}/restrict", headers=admin, json={"reason": "no scope"}).status_code == 422
    assert client.post(f"/api/student-profiles/stu_teen/guardian-links/{link_id}/restrict", headers=admin, json={"restricted_scopes": ["NOT_A_SCOPE"], "reason": "x"}).status_code == 422
    restricted = client.post(f"/api/student-profiles/stu_teen/guardian-links/{link_id}/restrict", headers=admin,
                             json={"restricted_scopes": ["LESSON_PARTICIPATION"], "reason": "Family court order of 12 Sep limits lesson decisions to the other parent", "evidence_reference": "FC-2026-0912"})
    assert restricted.status_code == 200, restricted.text
    assert restricted.json()["link"]["restricted_scopes"] == ["LESSON_PARTICIPATION"] and restricted.json()["link"]["restriction"]["evidence_reference"] == "FC-2026-0912"
    assert restricted.json()["lesson_ready_decision"] != "allow"
    # the only guardian is restricted for lessons: the authority gate refuses the student for lessons, for that reason
    def authority():
        student = db.student_profiles.find_one({"id": "stu_teen"}, {"_id": 0})
        links = list(db.guardian_links.find({"student_profile_id": "stu_teen", "status": "active"}, {"_id": 0}))
        return guardian_minor_workflow_gate(workflow=WORKFLOW_LESSON_READY, students=[student], guardian_links=links, barn_id=BARN, consent_required=False)
    gate = authority()
    assert gate["decision"] != "allow" and gate["internal_reason_code"] == "GUARDIAN_AUTHORITY_RESTRICTED"
    assert db.audit_log.count_documents({"action": "student_guardian.link_restricted", "resource_id": link_id}) == 1

    # a dispute alone blocks too; lifting needs a reason and restores the authority
    disputed = client.post(f"/api/student-profiles/stu_teen/guardian-links/{link_id}/restrict", headers=admin, json={"disputed": True, "reason": "Conflicting instructions from the two parents"})
    assert disputed.status_code == 200 and disputed.json()["link"]["disputed"] is True
    assert client.post(f"/api/student-profiles/stu_teen/guardian-links/{link_id}/restrict/lift", headers=admin, json={"reason": ""}).status_code == 422
    lifted = client.post(f"/api/student-profiles/stu_teen/guardian-links/{link_id}/restrict/lift", headers=admin, json={"reason": "Order lifted 20 Sep"})
    assert lifted.status_code == 200 and lifted.json()["link"]["disputed"] is False and lifted.json()["link"]["restricted_scopes"] == []
    assert len(lifted.json()["link"]["restriction_history"]) == 3
    assert authority()["decision"] == "allow"
    disputed_again = client.post(f"/api/student-profiles/stu_teen/guardian-links/{link_id}/restrict", headers=admin, json={"disputed": True, "reason": "Court date pending"})
    assert disputed_again.status_code == 200 and authority()["internal_reason_code"] == "GUARDIAN_LINK_DISPUTED"


def test_protected_report_is_read_by_leads_only_never_its_subject_and_withholds_the_guardian_copy(client, isolated_app_database):
    db = isolated_app_database
    _seed(db); _student(db)
    admin, mgr, groom, parent = _headers("e5_admin", "admin"), _headers("e5_mgr", "barn_manager"), _headers("e5_groom", "groom"), _headers("e5_parent", "parent")
    for gid in ("e5_parent", "e5_parent2"):
        r = client.post("/api/student-profiles/stu_teen/guardian-links", headers=admin, json={"guardian_user_id": gid, "relationship": "parent", "is_primary": gid == "e5_parent"})
        assert r.status_code in (200, 201), r.text

    # before any report, a staff message to the teen copies both guardians
    before = client.post("/api/messages", headers=admin, json={"subject": "Lesson time", "body": "Moved to 4pm", "to_user_id": "e5_teen", "student_profile_id": "stu_teen", "guardian_user_ids": ["e5_parent", "e5_parent2"], "visibility": "staff_only"})
    assert before.status_code == 200, before.text
    row = db.messages.find_one({"id": before.json()["id"]})
    assert set(row.get("guardian_user_ids") or []) == {"e5_parent", "e5_parent2"}

    # a groom opens a protected report about the manager, naming the student
    assert client.post("/api/safeguarding/reports", headers=groom, json={"details": "short"}).status_code == 422
    assert client.post("/api/safeguarding/reports", headers=groom, json={"details": "I have a concern about myself, oddly.", "about_user_id": "e5_groom"}).status_code == 422
    opened = client.post("/api/safeguarding/reports", headers=groom, json={"details": "Pat Parent shouted at Tina after the lesson and grabbed her arm in the aisle.", "about_user_id": "e5_parent", "student_profile_id": "stu_teen"})
    assert opened.status_code == 201, opened.text
    rid = opened.json()["id"]
    assert opened.json()["guardian_notice_exception"] is True and opened.json()["status"] == "open"
    # leads are told, never the subject or the reporter
    told = sorted(n["user_id"] for n in db.notifications.find({"event_type": "safeguarding.report_opened"}))
    assert told == ["e5_admin", "e5_mgr"]
    audit = db.audit_log.find_one({"action": "safeguarding.report_opened", "resource_id": rid})
    assert audit and "shouted" not in str(audit) and "e5_parent" not in str(audit.get("metadata"))

    # the reporter sees their own; a lead sees it; the subject (a parent, not a lead) sees nothing; a lead who is the subject would not
    mine = client.get("/api/safeguarding/reports", headers=groom).json()
    assert mine["is_lead"] is False and [r["id"] for r in mine["mine"]] == [rid] and mine["reports"] == []
    leads = client.get("/api/safeguarding/reports", headers=mgr).json()
    assert leads["is_lead"] is True and [r["id"] for r in leads["reports"]] == [rid] and leads["reports"][0]["reported_by_name"] == "Gus Groom"
    assert client.get("/api/safeguarding/reports", headers=parent).json()["reports"] == []

    # while it is open, Pat is not copied on messages to Tina; Perry still is
    during = client.post("/api/messages", headers=admin, json={"subject": "Reminder", "body": "Helmet check", "to_user_id": "e5_teen", "student_profile_id": "stu_teen", "guardian_user_ids": ["e5_parent", "e5_parent2"], "visibility": "staff_only"})
    assert during.status_code == 200, during.text
    row = db.messages.find_one({"id": during.json()["id"]})
    assert row["minor_recipient_policy"]["guardian_notice_exceptions"] == ["e5_parent"] and "e5_parent" not in (row.get("participant_user_ids") or [])
    assert set(row.get("guardian_user_ids") or []) == {"e5_parent2"}

    # closing needs a lead who is not the reporter, an outcome and a note
    assert client.post(f"/api/safeguarding/reports/{rid}/close", headers=groom, json={"outcome": "referred_externally", "note": "x"}).status_code == 403
    assert client.post(f"/api/safeguarding/reports/{rid}/close", headers=mgr, json={"outcome": "made_up", "note": "x"}).status_code == 422
    closed = client.post(f"/api/safeguarding/reports/{rid}/close", headers=mgr, json={"outcome": "referred_externally", "note": "Referred to the safeguarding officer; contact restriction recorded."})
    assert closed.status_code == 200 and closed.json()["status"] == "closed" and closed.json()["closed_by_name"] == "Max Manager"
    assert client.post(f"/api/safeguarding/reports/{rid}/close", headers=mgr, json={"outcome": "withdrawn", "note": "again"}).status_code == 409
    # Founder C48: a referred close keeps Pat withheld until a lead restores them.
    after = client.post("/api/messages", headers=admin, json={"subject": "Later", "body": "All clear", "to_user_id": "e5_teen", "student_profile_id": "stu_teen", "guardian_user_ids": ["e5_parent", "e5_parent2"], "visibility": "staff_only"})
    assert set(db.messages.find_one({"id": after.json()["id"]}).get("guardian_user_ids") or []) == {"e5_parent2"}
    assert client.post(f"/api/safeguarding/reports/{rid}/restore-guardian", headers=admin).status_code == 200
    restored = client.post("/api/messages", headers=admin, json={"subject": "Restored", "body": "All clear", "to_user_id": "e5_teen", "student_profile_id": "stu_teen", "guardian_user_ids": ["e5_parent", "e5_parent2"], "visibility": "staff_only"})
    assert set(db.messages.find_one({"id": restored.json()["id"]}).get("guardian_user_ids") or []) == {"e5_parent", "e5_parent2"}


def test_a_withheld_guardian_is_never_the_addressee_and_gets_no_notice(client, isolated_app_database):
    """HLF-115: a guardian under an open protected report about the student was
    dropped from participants and guardians but kept as to_user_id, so a
    message addressed to them still reached them. Now it goes to the next
    person it names, and they get no notice."""
    db = isolated_app_database
    _seed(db); _student(db)
    admin, groom = _headers("e5_admin", "admin"), _headers("e5_groom", "groom")
    for gid in ("e5_parent", "e5_parent2"):
        r = client.post("/api/student-profiles/stu_teen/guardian-links", headers=admin, json={"guardian_user_id": gid, "relationship": "parent", "is_primary": gid == "e5_parent"})
        assert r.status_code in (200, 201), r.text
    opened = client.post("/api/safeguarding/reports", headers=groom, json={"details": "Pat Parent shouted at Tina after the lesson and grabbed her arm in the aisle.", "about_user_id": "e5_parent", "student_profile_id": "stu_teen"})
    assert opened.status_code == 201, opened.text
    sent = client.post("/api/messages", headers=admin, json={"subject": "Pickup", "body": "Collect at 5", "to_user_id": "e5_parent", "student_profile_id": "stu_teen",
                                                             "participant_user_ids": ["e5_parent", "e5_teen", "e5_parent2"], "guardian_user_ids": ["e5_parent", "e5_parent2"], "visibility": "staff_only"})
    assert sent.status_code == 200, sent.text
    row = db.messages.find_one({"id": sent.json()["id"]})
    assert row["to_user_id"] == "e5_teen" and row["minor_recipient_policy"]["addressee_withheld"] is True
    assert "e5_parent" not in (row.get("participant_user_ids") or []) + (row.get("guardian_user_ids") or []) + [row["to_user_id"]]
    assert sent.json()["to_user_id"] == "e5_parent"            # the sender sees who they chose; delivery is internal
    assert db.notifications.count_documents({"user_id": "e5_parent", "event_type": "message.received"}) == 0
    assert db.notifications.count_documents({"user_id": "e5_teen", "event_type": "message.received"}) == 0   # a minor never has an inbox notice
    assert db.notifications.count_documents({"user_id": "e5_parent2", "event_type": "message.received"}) == 1
    # FF-28-R009: no outcome row for the withheld guardian either.
    assert db.message_recipient_outcomes.count_documents({"message_id": row["id"], "recipient_user_id": "e5_parent"}) == 0
    assert db.message_recipient_outcomes.count_documents({"message_id": row["id"], "recipient_user_id": "e5_parent2"}) == 1


def _kid_with_one_guardian(db, client):
    db.users.insert_one({"id": "e5_kid", "email": "e5_kid@example.test", "full_name": "Kit Kid", "role": "rider", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "under_13"})
    _student(db, sid="stu_kid", user_id="e5_kid", birth="2018-05-01")
    db.student_profiles.update_one({"id": "stu_kid"}, {"$set": {"minor_status": "under_13", "full_name": "Kit Kid"}})
    r = client.post("/api/student-profiles/stu_kid/guardian-links", headers=_headers("e5_admin", "admin"),
                    json={"guardian_user_id": "e5_parent", "relationship": "parent", "is_primary": True})
    assert r.status_code in (200, 201), r.text


def _open_report_about_pat(client, sid):
    opened = client.post("/api/safeguarding/reports", headers=_headers("e5_groom", "groom"),
                         json={"details": "Pat Parent shouted at the child after the lesson and grabbed an arm in the aisle.", "about_user_id": "e5_parent", "student_profile_id": sid})
    assert opened.status_code == 201, opened.text


@pytest.mark.parametrize("cause", ["only_guardian_withheld", "only_guardian_ended", "withheld_guardian_addressed"])
def test_every_cause_of_nobody_eligible_gets_the_same_answer_and_a_lead_visible_audit_row(client, isolated_app_database, cause):
    """HLF-115: a sender must not be able to tell a protected report from any
    other reason nobody they chose can receive a message."""
    db = isolated_app_database
    _seed(db); _kid_with_one_guardian(db, client)
    if cause == "only_guardian_ended":
        db.users.update_one({"id": "e5_parent"}, {"$set": {"account_status": "deleted"}})
    else:
        _open_report_about_pat(client, "stu_kid")
    to = "e5_parent" if cause == "withheld_guardian_addressed" else "e5_kid"
    before = db.messages.count_documents({})
    sent = client.post("/api/messages", headers=_headers("e5_admin", "admin"), json={
        "subject": "Pickup", "body": "Collect at 5", "to_user_id": to, "student_profile_id": "stu_kid",
        "participant_user_ids": ["e5_kid", "e5_parent"], "guardian_user_ids": ["e5_parent"], "visibility": "owner_visible"})
    assert sent.status_code == 422, sent.text
    assert sent.json() == {"detail": {"code": "NO_ELIGIBLE_RECIPIENT",
                                      "message": "No one you chose can receive this message. Choose another recipient."}}
    assert db.messages.count_documents({}) == before
    row = db.audit_log.find_one({"action": "minor_communication.no_eligible_recipient"}, {"_id": 0})
    assert row and row["metadata"] == {"submitted_to_user_id": to, "student_profile_ids": ["stu_kid"]}
    assert "Collect" not in str(row) and "shouted" not in str(row)


@pytest.mark.parametrize("report_open", [True, False])
def test_a_message_naming_a_minor_with_no_addressee_is_refused_never_stored_as_a_barn_notice(client, isolated_app_database, report_open):
    """HLF-115 (lead review): with no to_user_id the message was stored
    unaddressed, a barn-wide notice the withheld guardian could read in GET
    /messages. A message naming a minor must have an addressee."""
    db = isolated_app_database
    _seed(db); _student(db)
    admin = _headers("e5_admin", "admin")
    for gid in ("e5_parent", "e5_parent2"):
        r = client.post("/api/student-profiles/stu_teen/guardian-links", headers=admin, json={"guardian_user_id": gid, "relationship": "parent", "is_primary": gid == "e5_parent"})
        assert r.status_code in (200, 201), r.text
    if report_open:
        _open_report_about_pat(client, "stu_teen")
    before = db.messages.count_documents({})
    sent = client.post("/api/messages", headers=admin, json={"subject": "Show day", "body": "Braiding at 6", "student_profile_id": "stu_teen",
                                                             "participant_user_ids": ["e5_teen", "e5_parent", "e5_parent2"], "guardian_user_ids": ["e5_parent", "e5_parent2"],
                                                             "visibility": "parent_visible"})
    assert sent.status_code == 422, sent.text
    assert sent.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"
    assert db.messages.count_documents({}) == before
    assert not [m for m in client.get("/api/messages", headers=_headers("e5_parent", "parent")).json() if m.get("subject") == "Show day"]
    row = db.audit_log.find_one({"action": "minor_communication.no_eligible_recipient"}, {"_id": 0})
    assert row and row["metadata"] == {"submitted_to_user_id": None, "student_profile_ids": ["stu_teen"]}


def test_a_student_named_only_by_profile_still_withholds_their_guardian_and_needs_an_addressee(client, isolated_app_database):
    """HLF-115 (review): with the teen's own account not among the recipients,
    no minor was resolved, so a message about stu_teen still reached Pat, or
    was stored unaddressed as a barn notice naming the student."""
    db = isolated_app_database
    _seed(db); _student(db)
    admin = _headers("e5_admin", "admin")
    for gid in ("e5_parent", "e5_parent2"):
        r = client.post("/api/student-profiles/stu_teen/guardian-links", headers=admin, json={"guardian_user_id": gid, "relationship": "parent", "is_primary": gid == "e5_parent"})
        assert r.status_code in (200, 201), r.text
    _open_report_about_pat(client, "stu_teen")
    sent = client.post("/api/messages", headers=admin, json={"subject": "Pickup", "body": "Collect at 5", "to_user_id": "e5_parent", "student_profile_id": "stu_teen",
                                                             "participant_user_ids": ["e5_parent", "e5_parent2"], "visibility": "staff_only"})
    assert sent.status_code == 200, sent.text
    row = db.messages.find_one({"id": sent.json()["id"]})
    assert row["to_user_id"] == "e5_parent2"
    assert "e5_parent" not in (row.get("participant_user_ids") or []) + (row.get("guardian_user_ids") or [])
    assert db.notifications.count_documents({"user_id": "e5_parent", "event_type": "message.received"}) == 0
    before = db.messages.count_documents({})
    unaddressed = client.post("/api/messages", headers=admin, json={"subject": "Show day", "body": "Braiding at 6", "student_profile_id": "stu_teen",
                                                                    "guardian_user_ids": ["e5_parent2"], "visibility": "parent_visible"})
    assert unaddressed.status_code == 422 and unaddressed.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT", unaddressed.text
    assert db.messages.count_documents({}) == before


def test_the_sender_sees_the_addressee_they_chose_when_delivery_went_to_someone_else(client, isolated_app_database):
    db = isolated_app_database
    _seed(db); _student(db)
    admin = _headers("e5_admin", "admin")
    for gid in ("e5_parent", "e5_parent2"):
        r = client.post("/api/student-profiles/stu_teen/guardian-links", headers=admin, json={"guardian_user_id": gid, "relationship": "parent", "is_primary": gid == "e5_parent"})
        assert r.status_code in (200, 201), r.text
    _open_report_about_pat(client, "stu_teen")
    sent = client.post("/api/messages", headers=admin, json={"subject": "Pickup", "body": "Collect at 5", "to_user_id": "e5_parent", "student_profile_id": "stu_teen",
                                                             "participant_user_ids": ["e5_parent", "e5_teen", "e5_parent2"], "guardian_user_ids": ["e5_parent", "e5_parent2"],
                                                             "visibility": "staff_only", "request_id": "send-echo-0001"})
    assert sent.status_code == 200 and sent.json()["to_user_id"] == "e5_parent", sent.text      # as chosen
    assert db.messages.find_one({"id": sent.json()["id"]})["to_user_id"] == "e5_teen"           # delivered to the teen
    replay = client.post("/api/messages", headers=admin, json={"subject": "Pickup", "body": "Collect at 5", "to_user_id": "e5_parent", "student_profile_id": "stu_teen",
                                                               "participant_user_ids": ["e5_parent", "e5_teen", "e5_parent2"], "guardian_user_ids": ["e5_parent", "e5_parent2"],
                                                               "visibility": "staff_only", "request_id": "send-echo-0001"})
    assert replay.status_code == 200 and replay.json()["to_user_id"] == "e5_parent"
    listed = next(m for m in client.get("/api/messages", headers=admin).json() if m["id"] == sent.json()["id"])
    assert listed["to_user_id"] == "e5_parent" and "submitted_to_user_id" not in str(listed)


def test_a_correction_to_an_older_message_never_reaches_a_now_withheld_guardian(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "message_corrections,minor_sender_policy")
    db = isolated_app_database
    _seed(db); _student(db)
    admin, groom = _headers("e5_admin", "admin"), _headers("e5_groom", "groom")
    for gid in ("e5_parent", "e5_parent2"):
        r = client.post("/api/student-profiles/stu_teen/guardian-links", headers=admin, json={"guardian_user_id": gid, "relationship": "parent", "is_primary": gid == "e5_parent"})
        assert r.status_code in (200, 201), r.text
    sent = client.post("/api/messages", headers=admin, json={"subject": "Pickup", "body": "Collect at 5", "to_user_id": "e5_parent", "student_profile_id": "stu_teen",
                                                             "participant_user_ids": ["e5_parent", "e5_teen", "e5_parent2"], "guardian_user_ids": ["e5_parent", "e5_parent2"], "visibility": "staff_only"})
    assert sent.status_code == 200, sent.text
    mid = sent.json()["id"]
    assert db.messages.find_one({"id": mid})["to_user_id"] == "e5_parent"   # sent before any report
    opened = client.post("/api/safeguarding/reports", headers=groom, json={"details": "Pat Parent shouted at Tina after the lesson and grabbed her arm in the aisle.", "about_user_id": "e5_parent", "student_profile_id": "stu_teen"})
    assert opened.status_code == 201, opened.text
    corrected = client.post(f"/api/messages/{mid}/corrections", headers=admin,
                            json={"body": "Collect at 6", "expected_version": 1, "request_id": "corr-0001"})
    assert corrected.status_code == 409 and corrected.json()["detail"]["code"] == "RECIPIENTS_CHANGED", corrected.text
    assert "Collect at 6" not in str(db.messages.find_one({"id": mid}))


def test_emergency_vet_authorization_is_the_owners_and_staff_read_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    owner, other, mgr = _headers("e5_owner", "horse_owner"), _headers("e5_other", "horse_owner"), _headers("e5_mgr", "barn_manager")
    assert client.get("/api/horses/h_comet/emergency-authorization", headers=mgr).json() == {"horse_id": "h_comet", "horse_name": "Comet", "viewer": "facility", "can_edit": False, "set": False,
        "authorized": None, "max_amount": None, "currency": None, "call_owner_first": None, "conditions": None, "preferred_vet": None, "preferred_vet_phone": None, "notes": None, "updated_at": None, "updated_by_name": None}
    assert client.put("/api/horses/h_comet/emergency-authorization", headers=mgr, json={"authorized": True, "max_amount": 500}).status_code == 403
    assert client.put("/api/horses/h_comet/emergency-authorization", headers=other, json={"authorized": True, "max_amount": 500}).status_code == 404
    assert client.put("/api/horses/h_comet/emergency-authorization", headers=owner, json={"authorized": True}).status_code == 422
    assert client.put("/api/horses/h_comet/emergency-authorization", headers=owner, json={"authorized": True, "max_amount": "lots"}).status_code == 422
    saved = client.put("/api/horses/h_comet/emergency-authorization", headers=owner, json={"authorized": True, "max_amount": 2500, "call_owner_first": True, "conditions": "Colic or laceration; no surgery without me", "preferred_vet": "Dr Vet", "preferred_vet_phone": "555-0200"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["set"] is True and saved.json()["max_amount"] == 2500.0 and saved.json()["currency"] == "USD" and saved.json()["updated_by_name"] == "Olive Owner"
    seen = client.get("/api/horses/h_comet/emergency-authorization", headers=mgr).json()
    assert seen["authorized"] is True and seen["conditions"].startswith("Colic") and seen["can_edit"] is False
    assert db.audit_log.count_documents({"action": "horse.emergency_authorization_set", "resource_id": "h_comet"}) == 1


def test_a_made_up_ended_other_barn_or_withheld_name_gets_the_byte_identical_answer(client, isolated_app_database):
    """Lead ruling (#971): a named person who may not receive a message answers exactly as a guardian a
    protected report withholds does, so the body never tells a made-up, ended or outside id from a report."""
    db = isolated_app_database
    _seed(db); _kid_with_one_guardian(db, client)
    db.users.insert_one({"id": "e5_far", "email": "e5_far@example.test", "full_name": "Far Away", "role": "parent", "barn_id": "barn_far",
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    admin = _headers("e5_admin", "admin")

    def send(extra_participant=None):
        participants = ["e5_kid", "e5_parent"] + ([extra_participant] if extra_participant else [])
        return client.post("/api/messages", headers=admin, json={
            "subject": "Pickup", "body": "Collect at 5", "to_user_id": "e5_kid", "student_profile_id": "stu_kid",
            "participant_user_ids": participants, "guardian_user_ids": ["e5_parent"], "visibility": "owner_visible"})
    made_up, other_barn = send("made-up-id"), send("e5_far")
    _open_report_about_pat(client, "stu_kid")
    withheld = send()
    db.users.update_one({"id": "e5_parent"}, {"$set": {"account_status": "deleted"}})
    ended = send()
    answers = {r.status_code for r in (made_up, other_barn, withheld, ended)}
    assert answers == {422}, [r.text for r in (made_up, other_barn, withheld, ended)]
    assert made_up.content == other_barn.content == withheld.content == ended.content
    assert db.messages.count_documents({}) == 0


def test_a_made_up_name_and_a_withheld_guardian_leave_the_same_claim_receipt_retry_and_audit_row(client, isolated_app_database):
    """Lead review (#971): both causes are refused inside the send command, so a request_id leaves the same
    rejected claim, the same receipt, the same retry answer and one identical audit row."""
    db = isolated_app_database
    _seed(db); _kid_with_one_guardian(db, client)
    admin = _headers("e5_admin", "admin")

    def attempt(request_id, extra=None):
        body = {"subject": "Pickup", "body": "Collect at 5", "to_user_id": "e5_kid", "student_profile_id": "stu_kid",
                "participant_user_ids": ["e5_kid", "e5_parent"] + ([extra] if extra else []), "guardian_user_ids": ["e5_parent"],
                "visibility": "owner_visible", "request_id": request_id}
        first = client.post("/api/messages", headers=admin, json=body)
        retry = client.post("/api/messages", headers=admin, json=body)
        receipt = client.get(f"/api/messages/send-receipts/{request_id}", headers=admin)
        return (first.status_code, first.content, retry.status_code, retry.content, receipt.status_code, receipt.content)
    made_up = attempt("send-made-up-0001", "made-up-id")
    _open_report_about_pat(client, "stu_kid")
    withheld = attempt("send-withheld-0001")
    assert made_up[0] == 422
    assert made_up == withheld, (made_up, withheld)
    # Every refusal row, read once after both sends (a count taken between sends can miss a late audit write):
    # exactly one per cause, identical, and no second one from either retry.
    rows = [r["metadata"] for r in db.audit_log.find({"action": "minor_communication.no_eligible_recipient"}, {"_id": 0, "metadata": 1})]
    assert rows == [{"submitted_to_user_id": "e5_kid", "student_profile_ids": ["stu_kid"]}] * 2, rows


def test_a_kid_named_only_as_a_recipient_gives_identical_refusal_rows_for_a_made_up_and_a_withheld_name(client, isolated_app_database):
    """Lead review (#971 follow-up): with no student_profile_id in the message, the refusal row must not gain the
    minor the rules resolved (stu_kid) for one cause and not the other; a made-up id and a withheld guardian write the
    same row and give the same answer."""
    db = isolated_app_database
    _seed(db); _kid_with_one_guardian(db, client)
    admin = _headers("e5_admin", "admin")

    def refused(extra=None):
        return client.post("/api/messages", headers=admin, json={
            "subject": "Pickup", "body": "Collect at 5", "to_user_id": "e5_kid",
            "participant_user_ids": ["e5_kid", "e5_parent"] + ([extra] if extra else []), "guardian_user_ids": ["e5_parent"],
            "visibility": "owner_visible"})
    made_up = refused("made-up-id")
    _open_report_about_pat(client, "stu_kid")
    withheld = refused()
    assert made_up.status_code == withheld.status_code == 422 and made_up.content == withheld.content
    rows = [{k: v for k, v in row.items() if k in ("resource_type", "resource_id", "outcome", "status_code", "metadata")}
            for row in db.audit_log.find({"action": "minor_communication.no_eligible_recipient"}, {"_id": 0})]
    expected = {"resource_type": "student_profile", "resource_id": None, "outcome": "denied", "status_code": 422,
                "metadata": {"submitted_to_user_id": "e5_kid", "student_profile_ids": []}}
    assert rows == [expected, expected], rows      # one row per refusal, identical whatever the cause


@pytest.fixture(autouse=True)
def _c47_in_effect(monkeypatch):
    """Founder C47 is behind COMMS_FEATURES, off by default; these tests describe it in effect."""
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")



# ---- The same tests as on main, with C47 off (COMMS_FEATURES unset, the production default).

def test_a_correction_to_an_older_message_never_reaches_a_now_withheld_guardian_with_c47_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)   # main's expectation: C47 off
    monkeypatch.setenv("COMMS_FEATURES", "message_corrections")
    db = isolated_app_database
    _seed(db); _student(db)
    admin, groom = _headers("e5_admin", "admin"), _headers("e5_groom", "groom")
    for gid in ("e5_parent", "e5_parent2"):
        r = client.post("/api/student-profiles/stu_teen/guardian-links", headers=admin, json={"guardian_user_id": gid, "relationship": "parent", "is_primary": gid == "e5_parent"})
        assert r.status_code in (200, 201), r.text
    sent = client.post("/api/messages", headers=admin, json={"subject": "Pickup", "body": "Collect at 5", "to_user_id": "e5_parent", "student_profile_id": "stu_teen",
                                                             "participant_user_ids": ["e5_parent", "e5_teen", "e5_parent2"], "guardian_user_ids": ["e5_parent", "e5_parent2"], "visibility": "staff_only"})
    assert sent.status_code == 200, sent.text
    mid = sent.json()["id"]
    assert db.messages.find_one({"id": mid})["to_user_id"] == "e5_parent"   # sent before any report
    opened = client.post("/api/safeguarding/reports", headers=groom, json={"details": "Pat Parent shouted at Tina after the lesson and grabbed her arm in the aisle.", "about_user_id": "e5_parent", "student_profile_id": "stu_teen"})
    assert opened.status_code == 201, opened.text
    corrected = client.post(f"/api/messages/{mid}/corrections", headers=admin,
                            json={"body": "Collect at 6", "expected_version": 1, "request_id": "corr-0001"})
    assert corrected.status_code == 409 and corrected.json()["detail"]["code"] == "RECIPIENTS_CHANGED", corrected.text
    assert "Collect at 6" not in str(db.messages.find_one({"id": mid}))
