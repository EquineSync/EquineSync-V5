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
    assert row["metadata"] == {"student_profile_id": "stu_c48", "guardian_user_id": "c48_pat"}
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
    assert "guardian_withheld" not in mine() and "guardian_restored_at" not in mine()
    assert client.post(f"/api/safeguarding/reports/{report_id}/restore-guardian", headers=MGR).status_code == 200
    seen = mine()
    assert "guardian_withheld" not in seen and "guardian_restored_at" not in seen and "restored" not in str(seen)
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
