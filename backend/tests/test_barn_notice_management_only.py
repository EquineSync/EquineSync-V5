"""POST /messages with no person addressed, or addressed to a role, reaches
every member who may read it. Only barn management posts one; anyone else is
refused before anything is stored, also when the recipient rules leave no
addressee, and a message addressed to a person is unaffected (lead, 2 Nov
2026). In-process."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_notice"
PEOPLE = (("bn_admin", "admin"), ("bn_owner_mgmt", "barn_owner"), ("bn_mgr", "barn_manager"), ("bn_trainer", "trainer"),
          ("bn_groom", "groom"), ("bn_student", "working_student"), ("bn_horse_owner", "horse_owner"),
          ("bn_rider", "rider"), ("bn_guardian", "parent"))
REFUSED = ("bn_groom", "bn_student", "bn_trainer", "bn_horse_owner", "bn_rider", "bn_guardian")
MANAGEMENT = ("bn_admin", "bn_owner_mgmt", "bn_mgr")
REFUSAL = {"code": "BARN_NOTICE_MANAGEMENT_ONLY",
           "message": "Only barn management can post a message that is not addressed to a person. Choose a horse and the people you want to reach."}


def _headers(user_id: str):
    return {"Authorization": f"Bearer {create_token(user_id, dict(PEOPLE)[user_id], BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "Notice Barn", "status": "active"})
    for uid, role in PEOPLE:
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                             "birthdate": "1990-01-01", "minor_status": "adult"})


@pytest.mark.parametrize("sender", REFUSED)
@pytest.mark.parametrize("addressing", [{}, {"to_role": "horse_owner"}, {"participant_user_ids": ["bn_mgr"]},
                                        {"to_role": "horse_owner", "to_user_id": "bn_mgr"}, {"to_user_id": "   "}],
                         ids=["unaddressed", "to_role", "participants_only", "to_role_with_a_person", "blank_person"])
def test_anyone_but_management_is_refused_a_barn_wide_notice_and_nothing_is_stored(client, isolated_app_database, sender, addressing):
    db = isolated_app_database
    _seed(db)
    before = db.messages.count_documents({})
    sent = client.post("/api/messages", headers=_headers(sender),
                       json={"subject": "Arena closed", "body": "Footing work all day", "visibility": "owner_visible",
                             "request_id": f"notice-{sender}-0001", **addressing})
    assert sent.status_code == 403, sent.text
    assert sent.json()["detail"] == REFUSAL
    assert db.messages.count_documents({}) == before
    assert db.message_send_commands.count_documents({}) == 0
    assert not any(m.get("subject") == "Arena closed" for m in client.get("/api/messages", headers=_headers("bn_horse_owner")).json())


@pytest.mark.parametrize("sender", MANAGEMENT)
def test_barn_management_still_posts_a_barn_wide_notice(client, isolated_app_database, sender):
    db = isolated_app_database
    _seed(db)
    sent = client.post("/api/messages", headers=_headers(sender),
                       json={"subject": "Arena closed", "body": "Footing work all day", "visibility": "owner_visible"})
    assert sent.status_code == 200, sent.text
    assert any(m.get("subject") == "Arena closed" for m in client.get("/api/messages", headers=_headers("bn_horse_owner")).json())


def test_a_message_addressed_to_a_person_is_unaffected(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    sent = client.post("/api/messages", headers=_headers("bn_groom"),
                       json={"subject": "Shoe loose", "body": "Front left", "to_user_id": "bn_mgr", "visibility": "staff_only"})
    assert sent.status_code == 200, sent.text
    assert db.messages.find_one({"id": sent.json()["id"]})["to_user_id"] == "bn_mgr"


def test_a_message_the_rules_leave_unaddressed_is_refused_for_anyone_but_management(client, isolated_app_database, monkeypatch):
    """compose_message checks again after the recipient rules: a sender who is
    not management never stores a message the rules left with nobody addressed."""
    db = isolated_app_database
    _seed(db)
    from core import provider_messaging

    async def blank(*, db, actor_user, message, request=None):
        return {**message, "to_user_id": None}, {"policy_version": "test"}
    monkeypatch.setattr(provider_messaging, "apply_message_minor_recipient_rules", blank)
    sent = client.post("/api/messages", headers=_headers("bn_groom"),
                       json={"subject": "Shoe loose", "body": "Front left", "to_user_id": "bn_mgr", "visibility": "owner_visible"})
    assert sent.status_code == 403 and sent.json()["detail"] == REFUSAL, sent.text
    assert db.messages.count_documents({}) == 0
    assert client.post("/api/messages", headers=_headers("bn_mgr"),
                       json={"subject": "Shoe loose", "body": "Front left", "to_user_id": "bn_groom", "visibility": "owner_visible"}).status_code == 200
