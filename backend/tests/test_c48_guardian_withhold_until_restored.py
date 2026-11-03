"""Founder C48 ("Only if cleared", 2 Nov 2026): a protected report about a
guardian keeps them off the named student's messages and notices while open;
a close as unsubstantiated or withdrawn lets them back in, a close as
substantiated or referred externally keeps them withheld until a safeguarding
lead restores them. The restore is a lead-only action, audited with ids only.
In-process, on the HLF-115 seed."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_c48"


def _headers(user_id: str, role: str):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


ADMIN, MGR, GROOM, TRAINER = (_headers("c48_admin", "admin"), _headers("c48_mgr", "barn_manager"),
                              _headers("c48_groom", "groom"), _headers("c48_trainer", "trainer"))


def _seed(db, client):
    db.barns.insert_one({"id": BARN, "name": "C48 Barn", "status": "active"})
    for uid, role, name in (("c48_admin", "admin", "Ada Admin"), ("c48_mgr", "barn_manager", "Max Manager"),
                            ("c48_groom", "groom", "Gus Groom"), ("c48_trainer", "trainer", "Tess Trainer"),
                            ("c48_pat", "parent", "Pat Parent"), ("c48_perry", "parent", "Perry Parent"),
                            ("c48_teen", "rider", "Tina Teen")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    # Founder C47: the barn admin who messages the student runs a training program here.
    db.training_program_runners.insert_one({"_id": f"tpr:{BARN}:c48_admin", "barn_id": BARN, "user_id": "c48_admin", "on": True, "version": 1})
    db.student_profiles.insert_one({"id": "stu_c48", "barn_id": BARN, "full_name": "Tina Teen", "birthdate": "2011-05-01",
                                    "minor_status": "minor_13_17", "user_id": "c48_teen", "linked_user_id": "c48_teen"})
    for gid in ("c48_pat", "c48_perry"):
        r = client.post("/api/student-profiles/stu_c48/guardian-links", headers=ADMIN,
                        json={"guardian_user_id": gid, "relationship": "parent", "is_primary": gid == "c48_pat"})
        assert r.status_code in (200, 201), r.text
    opened = client.post("/api/safeguarding/reports", headers=GROOM, json={
        "details": "Pat Parent shouted at Tina after the lesson and grabbed her arm in the aisle.",
        "about_user_id": "c48_pat", "student_profile_id": "stu_c48"})
    assert opened.status_code == 201 and opened.json()["guardian_notice_exception"] is True, opened.text
    return opened.json()["id"]


def _close(client, report_id, outcome):
    r = client.post(f"/api/safeguarding/reports/{report_id}/close", headers=ADMIN, json={"outcome": outcome, "note": "Reviewed with the family."})
    assert r.status_code == 200, r.text
    return r.json()


def _guardians_copied(client, db, n):
    sent = client.post("/api/messages", headers=ADMIN, json={
        "subject": f"Lesson {n}", "body": "Moved to 4pm", "to_user_id": "c48_teen", "student_profile_id": "stu_c48",
        "guardian_user_ids": ["c48_pat", "c48_perry"], "visibility": "staff_only"})
    assert sent.status_code == 200, sent.text
    return set(db.messages.find_one({"id": sent.json()["id"]}).get("guardian_user_ids") or [])


@pytest.mark.parametrize("outcome,withheld", [("substantiated", True), ("referred_externally", True),
                                               ("unsubstantiated", False), ("withdrawn", False)])
def test_only_a_clearing_close_lets_the_guardian_back_in(client, isolated_app_database, outcome, withheld):
    db = isolated_app_database
    report_id = _seed(db, client)
    assert _guardians_copied(client, db, 1) == {"c48_perry"}                 # open: withheld
    closed = _close(client, report_id, outcome)
    assert closed["guardian_withheld"] is withheld
    assert _guardians_copied(client, db, 2) == ({"c48_perry"} if withheld else {"c48_pat", "c48_perry"})
    listed = client.get("/api/safeguarding/reports", headers=MGR).json()
    assert [r["id"] for r in listed["withholding"]] == ([report_id] if withheld else [])
    if withheld:      # the lead sees who and for whom, not only free text
        assert (listed["withholding"][0]["guardian_name"], listed["withholding"][0]["student_name"]) == ("Pat Parent", "Tina Teen")
    assert client.get("/api/safeguarding/reports", headers=TRAINER).json()["withholding"] == []


def test_a_lead_restores_the_guardian_after_a_substantiated_close_with_an_ids_only_audit_row(client, isolated_app_database):
    db = isolated_app_database
    report_id = _seed(db, client)
    _close(client, report_id, "substantiated")
    restored = client.post(f"/api/safeguarding/reports/{report_id}/restore-guardian", headers=MGR)
    assert restored.status_code == 200, restored.text
    assert restored.json()["guardian_withheld"] is False and restored.json()["guardian_restored_at"]
    assert _guardians_copied(client, db, 3) == {"c48_pat", "c48_perry"}
    assert client.get("/api/safeguarding/reports", headers=MGR).json()["withholding"] == []
    row = db.audit_log.find_one({"action": "safeguarding.guardian_restored"}, {"_id": 0})
    assert row and row["resource_id"] == report_id
    assert row["metadata"] == {}          # the report id is the resource; no guardian or student id (lead review)
    assert "shouted" not in str(row) and "Reviewed" not in str(row)
    again = client.post(f"/api/safeguarding/reports/{report_id}/restore-guardian", headers=ADMIN)
    assert again.status_code == 409, again.text


@pytest.mark.parametrize("case", ["not_a_lead", "the_subject", "still_open", "cleared_close", "another_barns_lead"])
def test_restore_is_refused_outside_its_one_case(client, isolated_app_database, case):
    db = isolated_app_database
    report_id = _seed(db, client)
    if case != "still_open":
        _close(client, report_id, "withdrawn" if case == "cleared_close" else "referred_externally")
    db.users.insert_one({"id": "c48_far", "email": "c48_far@example.test", "full_name": "Far Admin", "role": "admin", "barn_id": "barn_far",
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    who = {"not_a_lead": TRAINER, "the_subject": _headers("c48_pat", "parent"),
           "another_barns_lead": {"Authorization": f"Bearer {create_token('c48_far', 'admin', 'barn_far')}"}}.get(case, MGR)
    r = client.post(f"/api/safeguarding/reports/{report_id}/restore-guardian", headers=who)
    assert r.status_code == {"not_a_lead": 403, "the_subject": 403, "still_open": 409, "cleared_close": 409,
                             "another_barns_lead": 404}[case], r.text
    assert db.audit_log.count_documents({"action": "safeguarding.guardian_restored"}) == 0


def test_a_lead_who_is_the_reports_subject_or_reporter_cannot_restore(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    about_mgr = client.post("/api/safeguarding/reports", headers=GROOM, json={
        "details": "The manager raised their voice at a rider during the lesson today.", "about_user_id": "c48_mgr", "student_profile_id": "stu_c48"})
    _close(client, about_mgr.json()["id"], "substantiated")
    assert client.post(f"/api/safeguarding/reports/{about_mgr.json()['id']}/restore-guardian", headers=MGR).status_code == 404
    by_mgr = client.post("/api/safeguarding/reports", headers=MGR, json={
        "details": "Pat Parent was seen pulling Tina roughly by the arm at pickup.", "about_user_id": "c48_pat", "student_profile_id": "stu_c48"})
    _close(client, by_mgr.json()["id"], "substantiated")
    assert client.post(f"/api/safeguarding/reports/{by_mgr.json()['id']}/restore-guardian", headers=MGR).status_code == 409
    assert db.audit_log.count_documents({"action": "safeguarding.guardian_restored"}) == 0


def test_an_explicit_null_restore_field_still_withholds(client, isolated_app_database):
    db = isolated_app_database
    report_id = _seed(db, client)
    _close(client, report_id, "substantiated")
    db.safeguarding_reports.update_one({"id": report_id}, {"$set": {"guardian_restored_at": None}})
    assert _guardians_copied(client, db, 4) == {"c48_perry"}


def test_a_restore_that_lost_a_race_is_refused_without_a_second_audit_row(client, isolated_app_database, monkeypatch):
    """Two leads restore at once: the second update matches nothing, so the
    second lead gets 409 and no audit row names them as the restorer."""
    db = isolated_app_database
    report_id = _seed(db, client)
    _close(client, report_id, "substantiated")
    from core import safeguarding

    class Nothing:
        matched_count = 0

    async def lost(*args, **kwargs):
        return Nothing()
    monkeypatch.setattr(safeguarding, "access_update", lost)
    assert client.post(f"/api/safeguarding/reports/{report_id}/restore-guardian", headers=MGR).status_code == 409
    assert db.audit_log.count_documents({"action": "safeguarding.guardian_restored"}) == 0


def test_the_reporter_never_learns_whether_or_when_the_guardian_is_restored(client, isolated_app_database):
    """Lead review: the reporter may be the minor or the other parent; their own
    view carries neither guardian_withheld nor guardian_restored_at."""
    db = isolated_app_database
    report_id = _seed(db, client)

    def mine():
        rows = [r for r in client.get("/api/safeguarding/reports?include_closed=true", headers=GROOM).json()["mine"] if r["id"] == report_id]
        assert len(rows) == 1
        return rows[0]
    assert "guardian_withheld" not in mine() and "guardian_restored_at" not in mine()
    _close(client, report_id, "substantiated")
    closed = mine()
    assert "guardian_withheld" not in closed and "guardian_restored_at" not in closed
    assert client.post(f"/api/safeguarding/reports/{report_id}/restore-guardian", headers=MGR).status_code == 200
    assert mine() == closed                # nothing in the reporter's view changes on a restore
    opened = client.post("/api/safeguarding/reports", headers=GROOM, json={
        "details": "Pat Parent grabbed Tina's arm again at the gate after the lesson.", "about_user_id": "c48_pat", "student_profile_id": "stu_c48"})
    assert "guardian_withheld" not in opened.json() and "guardian_restored_at" not in opened.json()


def test_a_lead_does_not_see_their_own_report_in_the_withheld_list(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    by_mgr = client.post("/api/safeguarding/reports", headers=MGR, json={
        "details": "Pat Parent was seen pulling Tina roughly by the arm at pickup.", "about_user_id": "c48_pat", "student_profile_id": "stu_c48"})
    _close(client, by_mgr.json()["id"], "substantiated")
    assert by_mgr.json()["id"] not in [r["id"] for r in client.get("/api/safeguarding/reports", headers=MGR).json()["withholding"]]
    assert by_mgr.json()["id"] in [r["id"] for r in client.get("/api/safeguarding/reports", headers=ADMIN).json()["withholding"]]


def test_after_a_restore_another_open_report_about_the_guardian_still_withholds_them(client, isolated_app_database):
    db = isolated_app_database
    report_id = _seed(db, client)
    _close(client, report_id, "substantiated")
    assert client.post(f"/api/safeguarding/reports/{report_id}/restore-guardian", headers=MGR).status_code == 200
    assert _guardians_copied(client, db, 5) == {"c48_pat", "c48_perry"}
    again = client.post("/api/safeguarding/reports", headers=GROOM, json={
        "details": "Pat Parent grabbed Tina's arm again at the gate after the lesson.", "about_user_id": "c48_pat", "student_profile_id": "stu_c48"})
    assert again.status_code == 201, again.text
    assert _guardians_copied(client, db, 6) == {"c48_perry"}


def test_a_lead_who_filed_the_report_reads_it_as_its_reporter_and_cannot_open_its_editor(client, isolated_app_database):
    """Lead review: a lead's own report is serialized for its reporter everywhere,
    and the close/restore editor refuses its reporter as it refuses a non-lead."""
    db = isolated_app_database
    _seed(db, client)
    by_mgr = client.post("/api/safeguarding/reports", headers=MGR, json={
        "details": "Pat Parent was seen pulling Tina roughly by the arm at pickup.", "about_user_id": "c48_pat", "student_profile_id": "stu_c48"})
    rid = by_mgr.json()["id"]
    _close(client, rid, "substantiated")

    def own():
        body = client.get("/api/safeguarding/reports?include_closed=true", headers=MGR).json()
        rows = [r for r in body["reports"] + body["mine"] if r["id"] == rid]
        assert rows and all("guardian_withheld" not in r and "guardian_restored_at" not in r for r in rows)
        return rows
    before = own()
    assert client.post(f"/api/safeguarding/reports/{rid}/restore-guardian", headers=ADMIN).status_code == 200
    assert own() == before
    source = "/api/editor-sources/care_editor_access_report_close"
    assert client.get(source, headers=MGR, params={"subject_id": rid, "review": "true"}).status_code == 404
    assert client.get(source, headers=ADMIN, params={"subject_id": rid}).status_code == 200


def test_audit_rows_of_a_report_are_not_served_to_its_subject_or_its_reporter(client, isolated_app_database):
    """Lead review: GET /audit-logs (audit:read) left out nothing, so a manager who
    is the report's subject, or who filed it, could read its close and restore."""
    db = isolated_app_database
    _seed(db, client)
    about_mgr = client.post("/api/safeguarding/reports", headers=GROOM, json={
        "details": "The manager raised their voice at a rider during the lesson today.", "about_user_id": "c48_mgr", "student_profile_id": "stu_c48"})
    _close(client, about_mgr.json()["id"], "substantiated")
    by_mgr = client.post("/api/safeguarding/reports", headers=MGR, json={
        "details": "Pat Parent was seen pulling Tina roughly by the arm at pickup.", "about_user_id": "c48_pat", "student_profile_id": "stu_c48"})
    _close(client, by_mgr.json()["id"], "substantiated")
    assert client.post(f"/api/safeguarding/reports/{by_mgr.json()['id']}/restore-guardian", headers=ADMIN).status_code == 200
    uninvolved = client.post("/api/safeguarding/reports", headers=GROOM, json={
        "details": "Perry Parent left Tina waiting alone at the gate for an hour.", "about_user_id": "c48_perry", "student_profile_id": "stu_c48"})
    _close(client, uninvolved.json()["id"], "unsubstantiated")
    involved = {about_mgr.json()["id"], by_mgr.json()["id"], uninvolved.json()["id"]}

    def safeguarding_rows(headers):
        r = client.get("/api/audit-logs", headers=headers, params={"limit": 200})
        assert r.status_code == 200, r.text
        return [i for i in r.json()["items"] if str(i.get("action", "")).startswith("safeguarding.") and i.get("resource_id") in involved]
    # Only the manager's own two reports are hidden from them; a report they have no part in is not (lead review).
    assert {i["resource_id"] for i in safeguarding_rows(MGR)} == {uninvolved.json()["id"]}
    seen = safeguarding_rows(ADMIN)
    assert {i["action"] for i in seen} >= {"safeguarding.report_closed", "safeguarding.guardian_restored"}
    closes = [i for i in seen if i["action"] == "safeguarding.report_closed"]
    assert all(set(i.get("metadata") or {}) <= {"outcome"} for i in closes)     # outcome only, no subject or student


def test_the_restore_says_whether_another_report_still_withholds_the_guardian(client, isolated_app_database):
    db = isolated_app_database
    report_id = _seed(db, client)
    _close(client, report_id, "substantiated")
    client.post("/api/safeguarding/reports", headers=GROOM, json={
        "details": "Pat Parent grabbed Tina's arm again at the gate after the lesson.", "about_user_id": "c48_pat", "student_profile_id": "stu_c48"})
    restored = client.post(f"/api/safeguarding/reports/{report_id}/restore-guardian", headers=MGR)
    assert restored.status_code == 200 and restored.json()["guardian_withheld"] is True, restored.text


def test_many_withholding_reports_never_drop_a_guardian_from_the_withheld_set(client, isolated_app_database):
    """Lead review: the query was capped at 50, so with many never-restored closes a guardian fell out (fails open)."""
    db = isolated_app_database
    _seed(db, client)
    db.safeguarding_reports.insert_many([{"id": f"old-{i}", "barn_id": BARN, "student_profile_id": "stu_c48", "status": "closed",
                                          "outcome": "substantiated", "guardian_notice_exception": True, "about_user_id": f"former-{i}"}
                                         for i in range(60)])
    db.safeguarding_reports.insert_one({"id": "late", "barn_id": BARN, "student_profile_id": "stu_c48", "status": "closed",
                                        "outcome": "referred_externally", "guardian_notice_exception": True, "about_user_id": "c48_perry"})
    # Both Pat (open report) and Perry (the 62nd row) are withheld, so the teen has no guardian left and (founder
    # C47) is not reached alone: refused. Were Perry dropped by a cap, the message would send with Perry copied.
    sent = client.post("/api/messages", headers=ADMIN, json={
        "subject": "Lesson 7", "body": "Moved to 4pm", "to_user_id": "c48_teen", "student_profile_id": "stu_c48",
        "guardian_user_ids": ["c48_pat", "c48_perry"], "visibility": "staff_only"})
    assert sent.status_code == 422 and sent.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT", sent.text


@pytest.fixture(autouse=True)
def _c47_in_effect(monkeypatch):
    """Founder C47 is behind COMMS_FEATURES, off by default; these tests describe it in effect."""
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")



# ---- The same tests as on main, with C47 off (COMMS_FEATURES unset, the production default).

def test_many_withholding_reports_never_drop_a_guardian_from_the_withheld_set_with_c47_off(monkeypatch, client, isolated_app_database):
    """Lead review: the query was capped at 50, so with many never-restored closes a guardian fell out (fails open)."""
    monkeypatch.delenv("COMMS_FEATURES", raising=False)   # main's expectation: C47 off
    db = isolated_app_database
    _seed(db, client)
    db.safeguarding_reports.insert_many([{"id": f"old-{i}", "barn_id": BARN, "student_profile_id": "stu_c48", "status": "closed",
                                          "outcome": "substantiated", "guardian_notice_exception": True, "about_user_id": f"former-{i}"}
                                         for i in range(60)])
    db.safeguarding_reports.insert_one({"id": "late", "barn_id": BARN, "student_profile_id": "stu_c48", "status": "closed",
                                        "outcome": "referred_externally", "guardian_notice_exception": True, "about_user_id": "c48_perry"})
    assert _guardians_copied(client, db, 7) == set()        # both Pat (open report) and Perry (the 62nd row) withheld
