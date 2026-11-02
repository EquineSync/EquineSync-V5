"""POST /messages with no person addressed is a notice to the whole barn (or to
everyone in a role) and reaches every member who may read it. Only barn
management posts one; anyone else is refused before anything is stored, and
an addressed message is unaffected (lead, 2 Nov 2026). In-process."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_notice"
PEOPLE = (("bn_admin", "admin"), ("bn_owner_mgmt", "barn_owner"), ("bn_mgr", "barn_manager"), ("bn_trainer", "trainer"),
          ("bn_groom", "groom"), ("bn_student", "working_student"), ("bn_horse_owner", "horse_owner"),
          ("bn_rider", "rider"), ("bn_guardian", "parent"))
REFUSED = ("bn_groom", "bn_student", "bn_trainer", "bn_horse_owner", "bn_rider", "bn_guardian")
MANAGEMENT = ("bn_admin", "bn_owner_mgmt", "bn_mgr")


def _headers(user_id: str):
    return {"Authorization": f"Bearer {create_token(user_id, dict(PEOPLE)[user_id], BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "Notice Barn", "status": "active"})
    for uid, role in PEOPLE:
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                             "birthdate": "1990-01-01", "minor_status": "adult"})


@pytest.mark.parametrize("sender", REFUSED)
@pytest.mark.parametrize("addressing", [{}, {"to_role": "horse_owner"}, {"participant_user_ids": ["bn_mgr"]}],
                         ids=["unaddressed", "to_role", "participants_only"])
def test_anyone_but_management_is_refused_a_barn_wide_notice_and_nothing_is_stored(client, isolated_app_database, sender, addressing):
    db = isolated_app_database
    _seed(db)
    before = db.messages.count_documents({})
    sent = client.post("/api/messages", headers=_headers(sender),
                       json={"subject": "Arena closed", "body": "Footing work all day", "visibility": "owner_visible", **addressing})
    assert sent.status_code == 403, sent.text
    assert sent.json()["detail"] == {"code": "BARN_NOTICE_MANAGEMENT_ONLY",
                                     "message": "Only barn management can post a message to the whole barn. Choose a horse and the people you want to reach."}
    assert db.messages.count_documents({}) == before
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
