"""Founder C47 (2 Nov 2026; design approved as C49): only a trainer, or a barn
owner, manager or admin who runs a training program, messages a minor, and
every communication with a minor carries a guardian. In-process, real app."""
from __future__ import annotations

import pytest

from core import minor_communication as mc
from core.auth import create_token
from core.tenancy import PRIMARY_BARN_ID

BARN = "barn_c47"
PEOPLE = (("c47_owner", "barn_owner"), ("c47_mgr", "barn_manager"), ("c47_admin", "admin"), ("c47_trainer", "trainer"),
          ("c47_groom", "groom"), ("c47_student", "working_student"), ("c47_parent", "parent"), ("c47_adult", "horse_owner"),
          ("c47_teen", "rider"), ("c47_kid", "rider"))
REFUSAL_MESSAGE = ("Only trainers, and barn owners or managers who run a training program, can message a rider "
                   "under 18. You can message their guardian instead.")


def _h(uid: str):
    return {"Authorization": f"Bearer {create_token(uid, dict(PEOPLE)[uid], BARN)}"}


def _seed(db, client):
    db.barns.insert_one({"id": BARN, "name": "C47 Barn", "status": "active", "owner_user_id": "c47_owner"})
    for uid, role in PEOPLE:
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("c47_", "").title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                             **({"birthdate": "1985-01-01", "minor_status": "adult"} if uid not in ("c47_teen", "c47_kid") else {})})
    for sid, uid, birth, status in (("stu_teen", "c47_teen", "2011-05-01", "minor_13_17"), ("stu_kid", "c47_kid", "2018-05-01", "under_13")):
        db.student_profiles.insert_one({"id": sid, "barn_id": BARN, "full_name": uid, "birthdate": birth, "minor_status": status,
                                        "user_id": uid, "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
        r = client.post(f"/api/student-profiles/{sid}/guardian-links", headers=_h("c47_admin"),
                        json={"guardian_user_id": "c47_parent", "relationship": "parent", "is_primary": True})
        assert r.status_code in (200, 201), r.text


def _to_teen(client, sender, **extra):
    return client.post("/api/messages", headers=_h(sender), json={
        "subject": "Lesson", "body": "Moved to 4pm", "to_user_id": "c47_teen", "student_profile_id": "stu_teen",
        "participant_user_ids": ["c47_teen", "c47_parent"], "guardian_user_ids": ["c47_parent"], "visibility": "staff_only", **extra})


def _set_flag(client, setter, person, on=True, version=0):
    return client.put(f"/api/staff/training-program-runners/{person}", headers=_h(setter), json={"on": on, "version": version})


@pytest.mark.parametrize("sender,hint", [("c47_groom", None), ("c47_student", None), ("c47_owner", "turn on"),
                                         ("c47_mgr", "ask the barn owner"), ("c47_admin", "ask the barn owner")])
def test_anyone_but_a_trainer_or_a_program_runner_is_refused_and_nothing_is_stored(client, isolated_app_database, sender, hint):
    db = isolated_app_database
    _seed(db, client)
    sent = _to_teen(client, sender)
    assert sent.status_code == 403, sent.text
    detail = sent.json()["detail"]
    assert detail["code"] == "MINOR_MESSAGING_NOT_PERMITTED" and detail["message"] == REFUSAL_MESSAGE
    assert (hint in detail["hint"]) if hint else "hint" not in detail
    assert db.messages.count_documents({}) == 0
    row = db.audit_log.find_one({"action": "minor_communication.sender_not_permitted"}, {"_id": 0})
    assert row and row["metadata"] == {"sender_role": dict(PEOPLE)[sender], "student_profile_ids": ["stu_teen"]}
    assert "Moved" not in str(row)


def test_a_trainer_messages_a_teen_with_the_guardian_attached_and_an_under_13_through_the_guardian(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    sent = _to_teen(client, "c47_trainer")
    assert sent.status_code == 200, sent.text
    row = db.messages.find_one({"id": sent.json()["id"]})
    assert row["to_user_id"] == "c47_teen" and "c47_parent" in row["guardian_user_ids"]
    kid = client.post("/api/messages", headers=_h("c47_trainer"), json={
        "subject": "Lesson", "body": "Moved to 4pm", "to_user_id": "c47_kid", "student_profile_id": "stu_kid",
        "participant_user_ids": ["c47_kid", "c47_parent"], "guardian_user_ids": ["c47_parent"], "visibility": "staff_only"})
    assert kid.status_code == 200, kid.text
    assert db.messages.find_one({"id": kid.json()["id"]})["to_user_id"] == "c47_parent"


def test_an_owner_or_manager_who_runs_a_training_program_may(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _set_flag(client, "c47_owner", "c47_owner").status_code == 200          # C49 Q1: the owner self-attests
    assert _to_teen(client, "c47_owner").status_code == 200
    assert _set_flag(client, "c47_owner", "c47_mgr").status_code == 200
    assert _to_teen(client, "c47_mgr").status_code == 200
    assert _set_flag(client, "c47_owner", "c47_mgr", on=False, version=1).status_code == 200
    assert _to_teen(client, "c47_mgr").status_code == 403
    db.training_programs.insert_one({"id": "prog-1", "barn_id": BARN, "trainer_user_id": "c47_mgr", "status": "active"})
    assert _to_teen(client, "c47_mgr").status_code == 200                           # an active program counts too


def test_a_groom_still_messages_the_guardian_about_the_child(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    sent = client.post("/api/messages", headers=_h("c47_groom"), json={
        "subject": "Pickup", "body": "Tina's boots are in the tack room", "to_user_id": "c47_parent",
        "student_profile_id": "stu_teen", "visibility": "staff_only"})
    assert sent.status_code == 200, sent.text


def test_who_sets_runs_a_training_program(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _set_flag(client, "c47_mgr", "c47_mgr").status_code == 403               # a manager never sets their own
    assert _set_flag(client, "c47_groom", "c47_mgr").status_code == 403
    assert _set_flag(client, "c47_admin", "c47_owner").status_code == 403           # an admin sets managers only
    assert _set_flag(client, "c47_owner", "c47_groom").status_code == 422           # only management holds it
    assert _set_flag(client, "c47_admin", "c47_mgr").status_code == 200
    assert _set_flag(client, "c47_owner", "c47_mgr", version=0).status_code == 409  # stale version
    audit = db.audit_log.find_one({"action": "staff.training_program_runner_set"}, {"_id": 0})
    assert audit and audit["resource_id"] == "c47_mgr" and audit["metadata"] == {"on": True, "previous": False, "set_by_role": "admin"}
    listed = client.get("/api/staff/training-program-runners", headers=_h("c47_owner")).json()["people"]
    by_id = {p["user_id"]: p for p in listed}
    assert set(by_id) == {"c47_owner", "c47_mgr", "c47_admin"}
    assert by_id["c47_mgr"]["on"] is True and by_id["c47_mgr"]["can_change"] is True and by_id["c47_owner"]["can_change"] is True
    mgr_view = {p["user_id"]: p for p in client.get("/api/staff/training-program-runners", headers=_h("c47_mgr")).json()["people"]}
    assert mgr_view["c47_mgr"]["can_change"] is False
    assert client.get("/api/staff/training-program-runners", headers=_h("c47_groom")).status_code == 403


def test_the_card_lists_who_manages_this_barn_by_the_read_path_rule(client, isolated_app_database):
    """A manager with no barn on their account belongs to the primary barn; someone here by membership counts,
    and an ended membership doesn't."""
    db = isolated_app_database
    def person(uid, role, **extra):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "email_verified": True,
                             "account_status": "active", "role_status": "active", **extra})
    def row(uid, status="active", **place):
        db.account_memberships.insert_one({"id": f"am_{uid}", "user_id": uid, "account_type": "facility", "role": "barn_manager", "membership_status": status, **place})
    person("home_owner", "barn_owner", barn_id=PRIMARY_BARN_ID)
    person("legacy_mgr", "barn_manager")
    person("guest_mgr", "trainer", barn_id="elsewhere")
    row("guest_mgr", barn_id=PRIMARY_BARN_ID)
    person("ended_mgr", "trainer", barn_id="elsewhere")
    row("ended_mgr", status="ended", barn_id=PRIMARY_BARN_ID)
    person("other_mgr", "barn_manager", barn_id="elsewhere")
    token = create_token("home_owner", "barn_owner", PRIMARY_BARN_ID)
    listed = client.get("/api/staff/training-program-runners", headers={"Authorization": f"Bearer {token}"})
    assert listed.status_code == 200, listed.text
    assert {p["user_id"] for p in listed.json()["people"]} == {"home_owner", "legacy_mgr", "guest_mgr"}


def test_the_refusal_hints_name_the_page_the_card_is_on():
    from core import minor_sender_policy as policy
    assert policy.HINT_OWNER.endswith("in Settings.") and policy.HINT_STAFF_MANAGEMENT.endswith("in Settings.")


def test_a_minor_reads_only_what_names_them(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    notice = client.post("/api/messages", headers=_h("c47_mgr"), json={"subject": "Arena closed", "body": "Footing work", "visibility": "owner_visible"})
    assert notice.status_code == 200, notice.text
    role = client.post("/api/messages", headers=_h("c47_mgr"), json={"subject": "Riders", "body": "Helmets", "to_role": "rider", "visibility": "owner_visible"})
    assert role.status_code == 200, role.text
    teen_sees = {m["subject"] for m in client.get("/api/messages", headers=_h("c47_teen")).json()}
    assert "Arena closed" not in teen_sees and "Riders" not in teen_sees
    assert "Arena closed" in {m["subject"] for m in client.get("/api/messages", headers=_h("c47_adult")).json()}


def test_only_the_sender_sees_the_addressee_they_chose(client, isolated_app_database):
    """HLF-115 echo, scoped (C47 PR 1): management and the recipient see where it really went."""
    db = isolated_app_database
    _seed(db, client)
    client.post("/api/student-profiles/stu_teen/guardian-links", headers=_h("c47_admin"),
                json={"guardian_user_id": "c47_adult", "relationship": "parent", "is_primary": False})
    opened = client.post("/api/safeguarding/reports", headers=_h("c47_groom"), json={
        "details": "The parent shouted at Tina after the lesson and grabbed her arm.", "about_user_id": "c47_parent", "student_profile_id": "stu_teen"})
    assert opened.status_code == 201, opened.text
    sent = client.post("/api/messages", headers=_h("c47_trainer"), json={
        "subject": "Pickup", "body": "Collect at 5", "to_user_id": "c47_parent", "student_profile_id": "stu_teen",
        "participant_user_ids": ["c47_parent", "c47_teen", "c47_adult"], "guardian_user_ids": ["c47_parent", "c47_adult"], "visibility": "staff_only"})
    assert sent.status_code == 200 and sent.json()["to_user_id"] == "c47_parent", sent.text
    mid = sent.json()["id"]
    assert db.messages.find_one({"id": mid})["to_user_id"] == "c47_teen"
    seen = lambda uid: next(m for m in client.get("/api/messages", headers=_h(uid)).json() if m["id"] == mid)["to_user_id"]
    assert seen("c47_trainer") == "c47_parent"
    assert seen("c47_mgr") == "c47_teen" and seen("c47_adult") == "c47_teen"


def test_a_minor_left_with_no_guardian_is_held_never_reached_alone():
    teen = {"user_id": "teen", "student_profile_id": "sp-teen", "minor_status": "minor_13_to_17",
            "rule": mc.RULE_GUARDIAN_COPY, "guardian_user_ids": []}
    doc, _ = mc.apply_minor_recipient_rules({"to_user_id": "teen", "participant_user_ids": ["teen", "adult"]}, [teen], sender_user_id="trainer")
    assert doc["to_user_id"] is None and "teen" not in doc["participant_user_ids"]
    assert doc["minor_recipient_policy"]["held_from_user_ids"] == ["teen"]
    ids, policy = mc.apply_recipient_list_rules(["teen", "adult"], [teen])
    assert ids == ["adult"] and policy["held_from_user_ids"] == ["teen"]


@pytest.fixture(autouse=True)
def _c47_in_effect(monkeypatch):
    """Founder C47 is behind COMMS_FEATURES, off by default; these tests describe it in effect."""
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
