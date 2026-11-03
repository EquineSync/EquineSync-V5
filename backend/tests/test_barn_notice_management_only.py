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
        return {**message, "to_user_id": None}, {}      # no minor involved: the minor 422 (HLF-115) does not apply
    monkeypatch.setattr(provider_messaging, "apply_message_minor_recipient_rules", blank)
    sent = client.post("/api/messages", headers=_headers("bn_groom"),
                       json={"subject": "Shoe loose", "body": "Front left", "to_user_id": "bn_mgr", "visibility": "owner_visible"})
    assert sent.status_code == 403 and sent.json()["detail"] == REFUSAL, sent.text
    assert db.messages.count_documents({}) == 0
    assert client.post("/api/messages", headers=_headers("bn_mgr"),
                       json={"subject": "Shoe loose", "body": "Front left", "to_user_id": "bn_groom", "visibility": "owner_visible"}).status_code == 200


@pytest.mark.parametrize("to", ["nobody", "bn_far", "bn_gone"], ids=["made_up", "another_barn", "ended_account"])
def test_a_person_who_is_not_an_active_member_here_does_not_address_a_message(client, isolated_app_database, to):
    """Lead review: a made-up to_user_id with participants carried a
    participants-only notice past the refusal."""
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "bn_far", "email": "bn_far@example.test", "full_name": "Far Owner", "role": "horse_owner",
                         "barn_id": "barn_far", "account_status": "active", "role_status": "active"})
    db.users.update_one({"id": "bn_rider"}, {"$set": {"account_status": "deleted"}})
    to = "bn_rider" if to == "bn_gone" else to
    sent = client.post("/api/messages", headers=_headers("bn_groom"), json={
        "subject": "Arena closed", "body": "Footing work all day", "to_user_id": to,
        "participant_user_ids": ["bn_mgr", "bn_horse_owner"], "visibility": "owner_visible"})
    assert sent.status_code == 403 and sent.json()["detail"] == REFUSAL, sent.text
    assert db.messages.count_documents({}) == 0


def test_a_member_through_a_barn_membership_is_addressable(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "bn_visitor", "email": "bn_visitor@example.test", "full_name": "Vic Visitor", "role": "trainer",
                         "barn_id": "barn_home", "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "m-visitor", "user_id": "bn_visitor", "account_type": "facility", "barn_id": BARN,
                                       "account_id": BARN, "role": "trainer", "membership_status": "active", "role_status": "active"})
    sent = client.post("/api/messages", headers=_headers("bn_groom"), json={
        "subject": "Lesson", "body": "Arena 2 at 4", "to_user_id": "bn_visitor", "visibility": "staff_only"})
    assert sent.status_code == 200, sent.text


def test_management_of_another_barn_does_not_count_in_the_barn_you_are_working_in(client, isolated_app_database):
    """Lead review: someone who manages their home barn but is a groom in the
    active barn is refused a barn-wide notice there."""
    db = isolated_app_database
    _seed(db)
    db.barns.insert_one({"id": "barn_home", "name": "Home Barn", "status": "active"})
    db.users.insert_one({"id": "bn_dual", "email": "bn_dual@example.test", "full_name": "Dana Dual", "role": "barn_manager",
                         "barn_id": "barn_home", "email_verified": True, "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "m-dual", "user_id": "bn_dual", "account_type": "facility", "barn_id": BARN,
                                       "account_id": BARN, "role": "groom", "membership_status": "active", "role_status": "active"})
    headers = {"Authorization": f"Bearer {create_token('bn_dual', 'barn_manager', 'barn_home')}"}
    here = client.post("/api/messages", headers={**headers, "X-Active-Barn": BARN},
                       json={"subject": "Arena closed", "body": "Footing work all day", "visibility": "owner_visible"})
    assert here.status_code == 403 and here.json()["detail"] == REFUSAL, here.text
    home = client.post("/api/messages", headers=headers, json={"subject": "Arena closed", "body": "Footing work all day", "visibility": "owner_visible"})
    assert home.status_code == 200, home.text
    assert db.messages.find_one({"id": home.json()["id"]})["barn_id"] == "barn_home"


def test_a_message_pinned_to_another_barn_judges_management_there(mongo_url, _require_mongo):
    """compose_message's barn_id (a message written into another barn): the
    sender's role in that barn decides, not their role in their own."""
    import asyncio
    import uuid
    from fastapi import HTTPException
    from motor.motor_asyncio import AsyncIOMotorClient
    from core.mongo import mongo_client_kwargs
    from core.provider_messaging import compose_message

    async def go():
        client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
        db = client["es_bn_pinned_" + uuid.uuid4().hex]
        try:
            await db.account_memberships.insert_one({"id": "m-dual", "user_id": "bn_dual", "account_type": "facility",
                                                     "barn_id": "barn_b", "account_id": "barn_b", "role": "groom",
                                                     "membership_status": "active", "role_status": "active"})
            user = {"id": "bn_dual", "role": "barn_manager", "barn_id": "barn_a", "full_name": "Dana Dual", "account_status": "active"}
            notice = {"subject": "Arena closed", "body": "Footing work all day", "visibility": "owner_visible"}
            with pytest.raises(HTTPException) as refused:
                await compose_message(db, user, dict(notice), None, new_id=lambda: "m-1", barn_id="barn_b")
            assert refused.value.status_code == 403 and refused.value.detail == REFUSAL
            assert await db.messages.count_documents({}) == 0
            await db.account_memberships.update_one({"id": "m-dual"}, {"$set": {"role": "barn_manager"}})
            stored = await compose_message(db, user, dict(notice), None, new_id=lambda: "m-2", barn_id="barn_b")
            assert stored["id"] == "m-2"
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(go())
