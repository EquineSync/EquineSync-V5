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
NOT_ELIGIBLE = {"code": "NO_ELIGIBLE_RECIPIENT", "message": "No one you chose can receive this message. Choose another recipient."}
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
    assert sent.status_code == 422 and sent.json()["detail"] == NOT_ELIGIBLE, sent.text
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


def test_the_post_rules_check_judges_management_in_the_active_barn(client, isolated_app_database, monkeypatch):
    """Lead review: reach compose_message's manages_barn through the route. A
    home-barn manager who is a groom in the active barn, whose message the
    rules leave unaddressed, is refused there."""
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "bn_dual", "email": "bn_dual@example.test", "full_name": "Dana Dual", "role": "barn_manager",
                         "barn_id": "barn_home", "email_verified": True, "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "m-dual", "user_id": "bn_dual", "account_type": "facility", "barn_id": BARN,
                                       "account_id": BARN, "role": "groom", "membership_status": "active", "role_status": "active"})
    from core import provider_messaging

    async def blank(*, db, actor_user, message, request=None):
        return {**message, "to_user_id": None}, {}
    monkeypatch.setattr(provider_messaging, "apply_message_minor_recipient_rules", blank)
    headers = {"Authorization": f"Bearer {create_token('bn_dual', 'barn_manager', 'barn_home')}", "X-Active-Barn": BARN}
    sent = client.post("/api/messages", headers=headers, json={"subject": "Shoe loose", "body": "Front left", "to_user_id": "bn_mgr", "visibility": "owner_visible"})
    assert sent.status_code == 403 and sent.json()["detail"] == REFUSAL, sent.text
    assert db.messages.count_documents({}) == 0


@pytest.mark.parametrize("named", [
    {"to_user_id": "bn_groom", "participant_user_ids": ["bn_far_farrier", "made-up-id"]},
    {"to_user_id": "bn_groom"},
    {"to_user_id": "bn_mgr", "participant_user_ids": ["made-up-id"]},
    {"to_user_id": "bn_mgr", "guardian_user_ids": ["made-up-id"]},
], ids=["self_plus_outsiders", "only_self", "outside_participant", "outside_guardian"])
def test_every_person_named_must_be_a_member_and_naming_only_yourself_names_nobody(client, isolated_app_database, named):
    """Lead review: participants and guardians were stored unchecked, and a
    sender could name themselves, so outside Premium providers could read and
    be told of a barn member's message."""
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "bn_far_farrier", "email": "f@example.test", "full_name": "Far Farrier", "role": "farrier",
                         "barn_id": None, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_far", "barn_id": "barn_far", "name": "Far Horse", "status": "active"})
    db.horse_provider_assignments.insert_one({"id": "hpa-far", "status": "active", "provider_user_id": "bn_far_farrier",
                                              "horse_id": "h_far", "barn_id": "barn_far", "category": "farrier"})
    sent = client.post("/api/messages", headers=_headers("bn_groom"),
                       json={"subject": "Arena closed", "body": "Footing work all day", "visibility": "staff_only", **named})
    # Naming only yourself is structural (403); a named outsider answers as HLF-115 does (422, lead ruling).
    if named == {"to_user_id": "bn_groom"}:
        assert sent.status_code == 403 and sent.json()["detail"] == REFUSAL, sent.text
    else:
        assert sent.status_code == 422 and sent.json()["detail"] == NOT_ELIGIBLE, sent.text
    assert db.messages.count_documents({}) == 0


@pytest.mark.parametrize("case,expected", [("grant_here", 200), ("grant_elsewhere", 422), ("revoked_here", 422)])
def test_a_provider_is_addressable_only_with_an_active_grant_in_this_barn(client, isolated_app_database, case, expected):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "bn_vet", "email": "v@example.test", "full_name": "Val Vet", "role": "farrier",
                         "barn_id": None, "account_status": "active", "role_status": "active"})
    barn = "barn_far" if case == "grant_elsewhere" else BARN
    db.horses.insert_one({"id": "h_g", "barn_id": barn, "name": "Granted", "status": "active"})
    db.horse_provider_assignments.insert_one({"id": "hpa-1", "status": "revoked" if case == "revoked_here" else "active",
                                              "provider_user_id": "bn_vet", "horse_id": "h_g", "barn_id": barn, "category": "farrier"})
    db.messages.insert_one({"id": "m-trim", "barn_id": BARN, "from_user_id": "bn_vet", "to_user_id": "bn_horse_owner", "subject": "Trim", "body": "Done"})
    sent = client.post("/api/messages", headers=_headers("bn_horse_owner"),
                       json={"subject": "Re: Trim", "body": "Thank you", "to_user_id": "bn_vet", "visibility": "owner_visible"})
    assert sent.status_code == expected, sent.text


@pytest.mark.parametrize("case", ["stale_account_id", "mirror_row_only", "role_rejected"])
def test_membership_is_read_as_the_active_barn_reads_it(client, isolated_app_database, case):
    """Lead review (F-30-10): a row with a corrected barn_id but a stale
    account_id, a users-mirror row, or a rejected role is not membership here."""
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "bn_moved", "email": "m@example.test", "full_name": "Mo Moved", "role": "horse_owner",
                         "barn_id": "barn_new", "account_status": "active",
                         "role_status": "rejected" if case == "role_rejected" else "active"})
    row = {"id": "m-moved", "user_id": "bn_moved", "account_type": "facility", "role": "horse_owner",
           "membership_status": "active", "role_status": "active"}
    if case == "stale_account_id":
        row.update({"barn_id": "barn_new", "account_id": BARN, "source": "invite"})
    elif case == "mirror_row_only":
        row.update({"barn_id": BARN, "account_id": BARN, "source": "users_mirror"})
    else:
        row.update({"barn_id": BARN, "account_id": BARN, "source": "invite"})
    db.account_memberships.insert_one(row)
    sent = client.post("/api/messages", headers=_headers("bn_groom"),
                       json={"subject": "Lesson", "body": "Arena 2 at 4", "to_user_id": "bn_moved", "visibility": "staff_only"})
    assert sent.status_code == 422 and sent.json()["detail"] == NOT_ELIGIBLE, sent.text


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
            # Pinned to their home barn while working in another: their home role decides.
            away = {"id": "bn_dual", "role": "groom", "barn_id": "barn_b", "home_barn_id": "barn_a", "home_role": "barn_manager",
                    "full_name": "Dana Dual", "account_status": "active"}
            assert (await compose_message(db, away, dict(notice), None, new_id=lambda: "m-3", barn_id="barn_a"))["id"] == "m-3"
            with pytest.raises(HTTPException) as refused_home:
                await compose_message(db, {**away, "home_role": "groom"}, dict(notice), None, new_id=lambda: "m-4", barn_id="barn_a")
            assert refused_home.value.status_code == 403
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(go())


@pytest.mark.parametrize("sender", ["bn_groom", "bn_mgr"])
def test_more_than_fifty_named_is_refused_the_same_way_for_everyone(client, isolated_app_database, sender):
    """Lead review: no cap meant 3000 ids took seconds to refuse or to store."""
    db = isolated_app_database
    _seed(db)
    sent = client.post("/api/messages", headers=_headers(sender), json={
        "subject": "Arena closed", "body": "Footing work all day", "to_user_id": "bn_horse_owner",
        "participant_user_ids": [f"p-{i}" for i in range(51)], "visibility": "staff_only"})
    assert sent.status_code == 422, sent.text
    assert db.messages.count_documents({}) == 0


def test_management_is_not_exempt_from_naming_only_members(client, isolated_app_database):
    """Lead ruling: anyone can create a barn and manage it, so a manager's named
    people pass the same check; an unaddressed notice is still theirs to post."""
    db = isolated_app_database
    _seed(db)
    outsider = client.post("/api/messages", headers=_headers("bn_mgr"), json={
        "subject": "Arena closed", "body": "Footing work", "to_user_id": "bn_horse_owner",
        "participant_user_ids": ["made-up-id"], "visibility": "owner_visible"})
    assert outsider.status_code == 422 and outsider.json()["detail"] == NOT_ELIGIBLE, outsider.text
    notice = client.post("/api/messages", headers=_headers("bn_mgr"), json={"subject": "Arena closed", "body": "Footing work", "visibility": "owner_visible"})
    assert notice.status_code == 200, notice.text


def test_a_membership_whose_role_is_pending_review_is_not_membership(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "bn_pending", "email": "p@example.test", "full_name": "Pat Pending", "role": "horse_owner",
                         "barn_id": "barn_new", "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "m-pending", "user_id": "bn_pending", "account_type": "facility", "barn_id": BARN,
                                       "account_id": BARN, "role": "horse_owner", "membership_status": "active",
                                       "role_status": "pending_review", "source": "invite"})
    sent = client.post("/api/messages", headers=_headers("bn_groom"),
                       json={"subject": "Lesson", "body": "Arena 2 at 4", "to_user_id": "bn_pending", "visibility": "staff_only"})
    assert sent.status_code == 422 and sent.json()["detail"] == NOT_ELIGIBLE, sent.text


@pytest.mark.parametrize("ends_at,expected", [("2020-01-01T00:00:00+00:00", 422), ("2099-01-01T00:00:00+00:00", 200)],
                         ids=["expired", "current"])
def test_a_providers_ledger_grant_counts_only_until_it_ends(client, isolated_app_database, ends_at, expected):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "bn_ledger_farrier", "email": "lf@example.test", "full_name": "Lee Farrier", "role": "farrier",
                         "barn_id": None, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_l", "barn_id": BARN, "name": "Ledger", "status": "active"})
    db.horse_access_grants.insert_one({"id": "g-l", "grant_type": "ledger_view", "category": "provider", "grantee_user_id": "bn_ledger_farrier",
                                       "horse_id": "h_l", "barn_id": BARN, "status": "active", "ends_at": ends_at})
    db.messages.insert_one({"id": "m-trim", "barn_id": BARN, "from_user_id": "bn_ledger_farrier", "to_user_id": "bn_horse_owner", "subject": "Trim", "body": "Done"})
    sent = client.post("/api/messages", headers=_headers("bn_horse_owner"),
                       json={"subject": "Re: Trim", "body": "Thank you", "to_user_id": "bn_ledger_farrier", "visibility": "owner_visible"})
    assert sent.status_code == expected, sent.text


def test_a_pending_manager_membership_does_not_open_the_barn(client, isolated_app_database):
    """Lead ruling (pre-existing): active_barn took the role from a membership
    whatever its role_status, so a pending barn_manager row counted as management."""
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "bn_hopeful", "email": "h@example.test", "full_name": "Hope Ful", "role": "horse_owner",
                         "barn_id": "barn_home", "email_verified": True, "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "m-hope", "user_id": "bn_hopeful", "account_type": "facility", "barn_id": BARN,
                                       "account_id": BARN, "role": "barn_manager", "membership_status": "active",
                                       "role_status": "pending_review", "source": "invite"})
    headers = {"Authorization": f"Bearer {create_token('bn_hopeful', 'horse_owner', 'barn_home')}", "X-Active-Barn": BARN}
    r = client.get("/api/messages", headers=headers)
    assert r.status_code == 403 and r.json()["detail"] == "You are not a member of that barn", r.text


@pytest.mark.parametrize("field", ["participant_user_ids", "guardian_user_ids", "student_profile_ids", "selected_recipient_ids"])
def test_every_capped_list_refuses_fifty_one_and_takes_fifty(client, isolated_app_database, field):
    """Review: every capped list is held to 50; at 50 the request is not refused by the cap (the named-person
    check then refuses made-up people with the HLF-115 422, and a horse-care field without a horse its own 422)."""
    db = isolated_app_database
    _seed(db)
    body = {"subject": "Arena closed", "body": "Footing work", "to_user_id": "bn_horse_owner", "visibility": "staff_only"}
    over = client.post("/api/messages", headers=_headers("bn_groom"), json={**body, field: [f"x-{i}" for i in range(51)]})
    assert over.status_code == 422 and "50" in over.text, over.text
    at = client.post("/api/messages", headers=_headers("bn_groom"), json={**body, field: [f"x-{i}" for i in range(50)]})
    assert at.status_code != 422 or "50" not in at.text, at.text


def test_what_is_stored_is_what_was_checked(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    sent = client.post("/api/messages", headers=_headers("bn_groom"), json={
        "subject": "Lesson", "body": "Arena 2 at 4", "to_user_id": "bn_mgr",
        "participant_user_ids": [" bn_horse_owner ", "bn_horse_owner", ""], "visibility": "staff_only"})
    assert sent.status_code == 200, sent.text
    assert db.messages.find_one({"id": sent.json()["id"]})["participant_user_ids"] == ["bn_horse_owner"]
