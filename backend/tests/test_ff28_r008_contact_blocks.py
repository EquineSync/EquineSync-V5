"""FF-28-R008 PR 1: contact blocks (``COMMS_FEATURES=contact_blocks``), test-first.

Founder CM-02r and the lead's rulings (#1701, 24 Nov): a block stops conversational messages from the blocked person
to the blocker in that barn; a barn owner, a barn manager, and a trainer with an active agreement with the blocker or
assigned to the blocker's horse's care or training can never be blocked; the check runs at send time; the blocked
person sees only the existing NO_ELIGIBLE_RECIPIENT refusal and no reason is stored. Synthetic people only."""
from __future__ import annotations

import asyncio
import os

import motor.motor_asyncio
import pytest

from training_fixtures import with_request_id

from core import contact_blocks
from core.auth import create_token
from test_broadcast_audiences import on_mongo  # noqa: F401  (the broadcast world, real Mongo)

BARN = "barn_r8"
OTHER_BARN = "barn_r8_other"
PEOPLE = [("owner_o", "horse_owner"), ("groom_g", "groom"), ("admin_a", "admin"), ("bowner_b", "barn_owner"),
          ("manager_m", "barn_manager"), ("trainer_t", "trainer"), ("trainer_x", "trainer")]


@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", contact_blocks.GATE)


@pytest.fixture
def switched_off(monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)


def _seed(db):
    db.barns.insert_many([{"id": BARN, "name": "R8 Barn", "status": "active"},
                          {"id": OTHER_BARN, "name": "R8 Other", "status": "active"}])
    db.barn.insert_one({"id": BARN, "name": "R8 Barn", "timezone": "UTC"})
    for uid, role in PEOPLE:
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.insert_one({"id": "h1", "barn_id": BARN, "name": "Comet", "owner_id": "owner_o"})
    return db


def _motor(db, call):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await call(client[db.name])
        finally:
            client.close()
    return asyncio.run(run())


def _block(db, blocker, blocked, barn=BARN):
    return _motor(db, lambda m: contact_blocks.record_block(m, barn_id=barn, blocker_user_id=blocker,
                                                            blocked_user_id=blocked))


def _allowed(db, sender, recipient, barn=BARN):
    return _motor(db, lambda m: contact_blocks.contact_allowed(m, barn_id=barn, sender_id=sender,
                                                               recipient_id=recipient))


# ---------------- The record ----------------

def test_a_block_stores_who_and_where_and_never_a_reason(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    rows = list(db.contact_blocks.find({}, {"_id": 0}))
    assert len(rows) == 1
    assert set(rows[0]) <= {"id", "barn_id", "blocker_user_id", "blocked_user_id", "created_at"}
    assert (rows[0]["barn_id"], rows[0]["blocker_user_id"], rows[0]["blocked_user_id"]) == (BARN, "owner_o", "groom_g")


# ---------------- Who can be blocked (settled by CM-02r) ----------------

def test_with_the_switch_off_a_block_changes_nothing(isolated_app_database, switched_on, monkeypatch):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    assert _allowed(db, "groom_g", "owner_o") is True


def test_without_a_block_contact_is_allowed(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    assert _allowed(db, "groom_g", "owner_o") is True


def test_a_blocked_staff_member_cannot_start_contact(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    assert _allowed(db, "groom_g", "owner_o") is False


def test_a_block_runs_one_way_and_in_one_barn(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    assert _allowed(db, "owner_o", "groom_g") is True                      # the blocker may still write
    assert _allowed(db, "groom_g", "owner_o", barn=OTHER_BARN) is True     # another barn's contact is its own


@pytest.mark.parametrize("sender", ["admin_a", "bowner_b", "manager_m"])
def test_barn_owners_and_managers_can_never_be_blocked(isolated_app_database, switched_on, sender):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", sender)
    assert _allowed(db, sender, "owner_o") is True


def test_a_manager_whose_role_ends_becomes_blockable_at_the_next_send(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "manager_m")
    assert _allowed(db, "manager_m", "owner_o") is True
    db.users.update_one({"id": "manager_m"}, {"$set": {"role": "groom"}})
    assert _allowed(db, "manager_m", "owner_o") is False


def test_a_trainer_with_no_relationship_can_be_blocked(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


# ---------------- Assigned to the blocker's horse (facts pending the lead: #1701 7455079001) ----------------

def test_the_horses_trainer_cannot_be_blocked_and_stops_being_protected_when_unassigned(isolated_app_database,
                                                                                        switched_on):
    """Proposed fact: the horse record's trainer (community_help.assigned_trainer_id) on a horse the blocker owns."""
    db = _seed(isolated_app_database)
    db.horses.update_one({"id": "h1"}, {"$set": {"trainer_id": "trainer_t"}})
    _block(db, "owner_o", "trainer_t")
    assert _allowed(db, "trainer_t", "owner_o") is True
    db.horses.update_one({"id": "h1"}, {"$unset": {"trainer_id": ""}})
    assert _allowed(db, "trainer_t", "owner_o") is False                 # send time: unassigned, now blockable
    db.horses.update_one({"id": "h1"}, {"$set": {"trainer_id": "trainer_t"}})
    assert _allowed(db, "trainer_t", "owner_o") is True                  # assigned again, the block stops applying


def test_staff_assigned_to_the_horse_can_still_be_blocked(isolated_app_database, switched_on):
    """CM-02r: "Anyone else can be blocked, including grooms and other staff, even staff assigned to their horse.\""""
    db = _seed(isolated_app_database)
    db.tasks.insert_one({"id": "t1", "barn_id": BARN, "assignee_user_id": "groom_g", "linked_horse_ids": ["h1"],
                         "status": "scheduled"})
    _block(db, "owner_o", "groom_g")
    assert _allowed(db, "groom_g", "owner_o") is False


# ---------------- The refusal a blocked sender sees ----------------

def _headers(uid, role):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def test_a_blocked_sender_gets_only_the_existing_neutral_refusal(client, isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    sent = client.post("/api/messages", headers=_headers("groom_g", "groom"),
                       json={"to_user_id": "owner_o", "subject": "Farrier", "body": "Friday at 9"})
    assert sent.status_code == 422, sent.text
    assert sent.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"
    assert "block" not in sent.text.lower()
    assert db.messages.count_documents({}) == 0


def test_the_blocker_copied_on_a_message_refuses_it_too(client, isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    sent = client.post("/api/messages", headers=_headers("groom_g", "groom"),
                       json={"to_user_id": "trainer_x", "participant_user_ids": ["owner_o"], "subject": "Hay",
                             "body": "Delivery moved"})
    assert sent.status_code == 422, sent.text
    assert sent.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"
    assert db.messages.count_documents({}) == 0


def test_the_refusal_stores_no_reason_and_writes_no_audit_or_notice(client, isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    before = db.audit_log.count_documents({})
    sent = client.post("/api/messages", headers=_headers("groom_g", "groom"),
                       json={"to_user_id": "owner_o", "subject": "Farrier", "body": "Friday at 9"})
    assert sent.status_code == 422
    assert db.audit_log.count_documents({}) == before
    assert db.notifications.count_documents({}) == 0
    rows = list(db.contact_blocks.find({}, {"_id": 0}))
    assert len(rows) == 1 and set(rows[0]) == {"id", "barn_id", "blocker_user_id", "blocked_user_id", "created_at"}


def test_an_unblockable_sender_still_reaches_the_blocker(client, isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "manager_m")
    sent = client.post("/api/messages", headers=_headers("manager_m", "barn_manager"),
                       json={"to_user_id": "owner_o", "subject": "Board", "body": "Invoice is out"})
    assert sent.status_code == 200, sent.text
    assert db.messages.count_documents({"to_user_id": "owner_o", "from_user_id": "manager_m"}) == 1


def test_with_the_switch_off_the_send_goes_through(client, isolated_app_database, switched_on, monkeypatch):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    sent = client.post("/api/messages", headers=_headers("groom_g", "groom"),
                       json={"to_user_id": "owner_o", "subject": "Farrier", "body": "Friday at 9"})
    assert sent.status_code == 200, sent.text


def test_a_block_is_recorded_once_per_barn_blocker_and_blocked(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    first = _block(db, "owner_o", "groom_g")
    assert _block(db, "owner_o", "groom_g") == first
    assert db.contact_blocks.count_documents({}) == 1


@pytest.mark.parametrize("blocker,blocked", [("owner_o", "owner_o"), ("", "groom_g"), ("owner_o", None)])
def test_a_block_needs_two_different_people(isolated_app_database, switched_on, blocker, blocked):
    db = _seed(isolated_app_database)
    with pytest.raises(Exception) as raised:
        _block(db, blocker, blocked)
    assert getattr(raised.value, "status_code", None) == 422
    assert db.contact_blocks.count_documents({}) == 0


# ---------------- Active agreement (facts pending the lead: #1701 7455079001, item 2) ----------------

def _agreement(db, *, payer="owner_o", trainer="trainer_x", beneficiary=None, status="active"):
    db.users.update_one({"id": payer}, {"$set": {"minor_status": "adult"}})
    db.trainer_billing_programs.insert_one({"id": "prog-r8", "barn_id": BARN, "trainer_user_id": trainer,
                                            "status": "active", "name": "Weekly lessons"})
    db.trainer_billing_agreements.insert_one({
        "id": "tba-r8", "barn_id": BARN, "program_id": "prog-r8", "trainer_user_id": trainer, "status": status,
        "versions": [{"version": 1, "status": "accepted", "effective_from": "2026-01-01", "effective_through": None,
                      "beneficiary": beneficiary or {"kind": "horse", "id": "h1"}, "payer_user_id": payer,
                      "accepted_by": payer, "source_hash": "terms-1", "accepted_source_hash": "terms-1"}]})


def test_a_trainer_the_blocker_pays_under_an_agreement_in_force_cannot_be_blocked(isolated_app_database, switched_on):
    """Proposed fact 2(a): an active billing agreement with a version in force today, the blocker its payer."""
    db = _seed(isolated_app_database)
    db.horses.insert_one({"id": "h9", "barn_id": BARN, "name": "Nova", "owner_id": "groom_g"})
    _agreement(db, beneficiary={"kind": "horse", "id": "h9"})              # not the blocker's horse: the payer rule alone
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True
    db.trainer_billing_agreements.update_one({"id": "tba-r8"}, {"$set": {"status": "revoked"}})
    assert _allowed(db, "trainer_x", "owner_o") is False                 # ended: blockable at the next send
    db.trainer_billing_agreements.update_one({"id": "tba-r8"}, {"$set": {"status": "active"}})
    assert _allowed(db, "trainer_x", "owner_o") is True                  # in force again: the block stops applying


@pytest.mark.parametrize("case", ["not-accepted-by-its-payer", "other-terms-accepted", "not-started", "term-over",
                                  "program-closed", "another-trainers", "another-barns", "names-someone-else"])
def test_an_agreement_that_is_not_in_force_for_the_blocker_gives_no_ground(isolated_app_database, switched_on, case):
    db = _seed(isolated_app_database)
    _agreement(db)
    change = {
        "not-accepted-by-its-payer": {"versions.0.accepted_by": "groom_g"},
        "other-terms-accepted": {"versions.0.accepted_source_hash": "terms-0"},
        "not-started": {"versions.0.effective_from": "2099-01-01"},
        "term-over": {"versions.0.effective_through": "2026-01-31"},
        "another-trainers": {"trainer_user_id": "trainer_t"},
        "another-barns": {"barn_id": OTHER_BARN},
        "names-someone-else": {"versions.0.payer_user_id": "groom_g", "versions.0.accepted_by": "groom_g",
                               "versions.0.beneficiary": {"kind": "horse", "id": "h9"}},
    }.get(case)
    if change:
        db.trainer_billing_agreements.update_one({"id": "tba-r8"}, {"$set": change})
    if case == "program-closed":
        db.trainer_billing_programs.update_one({"id": "prog-r8"}, {"$set": {"status": "archived"}})
    if case == "names-someone-else":
        db.users.update_one({"id": "groom_g"}, {"$set": {"minor_status": "adult"}})
        db.horses.insert_one({"id": "h9", "barn_id": BARN, "name": "Nova", "owner_id": "groom_g"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False, case


def test_a_trainer_whose_agreement_names_the_blocker_as_its_student_cannot_be_blocked(isolated_app_database,
                                                                                    switched_on):
    """Proposed fact 2(a): the blocker is the person behind the agreement's student beneficiary."""
    db = _seed(isolated_app_database)
    db.student_profiles.insert_one({"id": "sp-o", "barn_id": BARN, "linked_user_id": "owner_o", "minor_status": "adult",
                                    "status": "active"})
    db.users.update_one({"id": "groom_g"}, {"$set": {"minor_status": "adult"}})
    _agreement(db, payer="groom_g", beneficiary={"kind": "student", "id": "sp-o"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True
    db.student_profiles.update_one({"id": "sp-o"}, {"$set": {"linked_user_id": "groom_g"}})
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_a_trainer_with_an_active_client_link_cannot_be_blocked(isolated_app_database, switched_on):
    """Proposed fact 2(b): a live, active trainer-client link between the two."""
    db = _seed(isolated_app_database)
    db.trainer_client_links.insert_one({"id": "tcl-r8", "barn_id": BARN, "trainer_user_id": "trainer_x",
                                        "client_user_id": "owner_o", "state": "active", "live": True})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True
    db.trainer_client_links.update_one({"id": "tcl-r8"}, {"$set": {"state": "ended", "live": False}})
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_an_agreement_protects_only_a_trainer_who_is_still_current_here(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.trainer_client_links.insert_one({"id": "tcl-r8", "barn_id": BARN, "trainer_user_id": "trainer_x",
                                        "client_user_id": "owner_o", "state": "active", "live": True})
    _block(db, "owner_o", "trainer_x")
    db.users.update_one({"id": "trainer_x"}, {"$set": {"role": "groom"}})
    assert _allowed(db, "trainer_x", "owner_o") is False


# ---------------- Assigned to the blocker's horse (facts pending the lead: #1701 7455079001, item 3) ----------------

def test_the_horses_trainer_protects_on_a_horse_the_blocker_is_on_the_owner_record_of(isolated_app_database,
                                                                                     switched_on):
    db = _seed(isolated_app_database)
    db.owners.insert_one({"id": "own-rec", "barn_id": BARN, "user_id": "owner_o"})
    db.horses.insert_one({"id": "h2", "barn_id": BARN, "name": "Blaze", "owner_id": "own-rec", "trainer_id": "trainer_x"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True


def test_the_horses_trainer_protects_on_a_horse_the_blocker_leases(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.horses.insert_one({"id": "h2", "barn_id": BARN, "name": "Blaze", "owner_id": "groom_g", "trainer_id": "trainer_x",
                          "lessee_user_ids": ["owner_o"]})
    db.horse_access_grants.insert_one({"id": "lease-r8", "barn_id": BARN, "horse_id": "h2", "grant_type": "lessee",
                                       "grantee_user_id": "owner_o", "status": "active"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True
    db.horse_access_grants.update_one({"id": "lease-r8"}, {"$set": {"status": "revoked"}})
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_the_trainer_of_someone_elses_horse_or_an_archived_one_can_be_blocked(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.horses.insert_many([
        {"id": "h2", "barn_id": BARN, "name": "Blaze", "owner_id": "groom_g", "trainer_id": "trainer_x"},
        {"id": "h3", "barn_id": BARN, "name": "Ash", "owner_id": "owner_o", "trainer_id": "trainer_x",
         "archived_at": "2026-11-01T00:00:00Z"},
        {"id": "h4", "barn_id": OTHER_BARN, "name": "Elm", "owner_id": "owner_o", "trainer_id": "trainer_x"}])
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_a_legacy_trainer_field_counts_only_when_no_trainer_id_is_recorded(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.horses.update_one({"id": "h1"}, {"$set": {"trainer_user_id": "trainer_x"}})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True
    db.horses.update_one({"id": "h1"}, {"$set": {"trainer_id": "trainer_t"}})
    assert _allowed(db, "trainer_x", "owner_o") is False


def _today():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).date().isoformat()


def test_a_trainer_with_an_accepted_enrollment_covering_today_cannot_be_blocked(isolated_app_database, switched_on):
    """Proposed fact 3(b): trainer_authority.is_enrolled."""
    db = _seed(isolated_app_database)
    db.training_enrollments.insert_one(with_request_id({"id": "ten-r8", "barn_id": BARN, "horse_id": "h1", "program_id": "prog-t",
                                        "trainer_user_id": "trainer_x", "state": "accepted", "live_key": "live",
                                        "effective_from": "2026-01-01", "effective_to": None, "version": 1}))
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True
    db.training_enrollments.update_one({"id": "ten-r8"}, {"$set": {"effective_to": "2026-01-31"}})
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_a_trainer_with_a_live_care_grant_from_the_owner_cannot_be_blocked(isolated_app_database, switched_on):
    """Proposed fact 3(c): an active care grant from the horse's owner side (trainer_authority._granted)."""
    db = _seed(isolated_app_database)
    db.trainer_horse_grants.insert_one({"id": "thg-r8", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x",
                                        "kind": "care_changes", "active": True, "granted_by_user_id": "owner_o"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True
    db.trainer_horse_grants.update_one({"id": "thg-r8"}, {"$set": {"active": False}})
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_a_health_review_grant_alone_gives_no_ground(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.trainer_horse_grants.insert_one({"id": "thg-r8", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x",
                                        "kind": "health_review", "active": True, "granted_by_user_id": "owner_o"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_a_trainer_with_an_in_force_secondary_grant_cannot_be_blocked(isolated_app_database, switched_on):
    """Proposed fact 3(c): an in-force secondary training grant (training_secondary_grants._in_force)."""
    db = _seed(isolated_app_database)
    db.training_secondary_grants.insert_one(with_request_id({
        "id": "tsg-r8", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x", "kind": "specialty",
        "label": "Driving", "session_limit": 2, "sessions_used": 0, "recurring": None, "period_used": {},
        "date_from": "2026-01-01", "date_to": None, "granted_as": "owner", "granted_by_user_id": "owner_o",
        "state": "active"}))
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True
    db.training_secondary_grants.update_one({"id": "tsg-r8"}, {"$set": {"sessions_used": 2}})
    assert _allowed(db, "trainer_x", "owner_o") is False                 # sessions used: no longer in force


# ---------------- Where the block applies ----------------

def test_a_blocked_member_cannot_reply_in_a_conversation_with_the_blocker(client, isolated_app_database, switched_on):
    from test_participant_inbox_reads import seed, headers
    db = seed(isolated_app_database)
    _block(db, "trainer", "owner", barn="participant_inbox_audit")
    view = client.get("/api/messages/conversations/incoming-owner", headers=headers("owner", "horse_owner"))
    assert view.status_code == 200, view.text
    sent = client.post("/api/messages/conversations/incoming-owner/replies", headers=headers("owner", "horse_owner"),
                       json={"request_id": "reply-r8-000001", "parent_message_id": "incoming-owner",
                             "expected_context_version": view.json()["context_version"], "body": "Synthetic reply",
                             "attachment_ids": []})
    assert sent.status_code == 422, sent.text
    assert sent.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"
    assert db.messages.count_documents({"from_user_id": "owner"}) == 0
    assert db.message_send_commands.count_documents({}) == 0


def test_a_trainers_program_broadcast_leaves_out_a_guardian_who_blocked_them_and_their_teen(on_mongo, monkeypatch):
    """The blocker leaves a one-to-many audience; a minor whose only guardian copy left goes too. owner-1's horse is
    trained by trainer-1, so owner-1's block does not apply and owner-1 stays."""
    from test_broadcast_audiences import ids, review
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")

    async def scenario(db, as_):
        for blocker in ("aunt-1", "owner-1"):
            await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id=blocker, blocked_user_id="trainer-1")
        body = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        assert ids(body) == ["owner-1"]
    on_mongo(scenario)


# An adult who rides with trainer-1 (a lesson to come): a program client, and no ground protects trainer-1 from them.
LESSON_RIDER = {"users": [{"id": "rider-2", "role": "rider", "barn_id": "barn-a", "full_name": "Rider-2"}],
                "account_memberships": [{"id": "m-rider-2-barn-a", "user_id": "rider-2", "account_type": "facility",
                                         "barn_id": "barn-a", "account_id": "barn-a", "role": "rider",
                                         "role_status": "active", "membership_status": "active"}],
                "riders": [{"id": "r-2", "barn_id": "barn-a", "user_id": "rider-2"}],
                "student_profiles": [{"id": "sp-r2", "barn_id": "barn-a", "user_id": "rider-2", "minor_status": "adult"}],
                "lessons": [{"id": "l-3", "barn_id": "barn-a", "rider_id": "r-2", "trainer_id": "trainer-1"}]}


def test_a_program_broadcast_leaves_out_an_adult_client_who_blocked_the_trainer(on_mongo, monkeypatch):
    from test_broadcast_audiences import ids, review
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")

    async def scenario(db, as_):
        assert "rider-2" in ids((await review(as_("trainer-1"), {"kind": "program_clients"})).json())
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="rider-2", blocked_user_id="trainer-1")
        assert "rider-2" not in ids((await review(as_("trainer-1"), {"kind": "program_clients"})).json())
    on_mongo(scenario, extra=LESSON_RIDER)


def test_a_named_broadcast_reports_the_blocker_as_not_eligible(on_mongo, monkeypatch):
    from test_broadcast_audiences import ids, review
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")

    async def scenario(db, as_):
        named = {"kind": "named", "user_ids": ["rider-2", "owner-1"]}
        before = (await review(as_("trainer-1"), named)).json()
        assert ids(before) == ["owner-1", "rider-2"] and before["not_eligible_user_ids"] == []
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="rider-2", blocked_user_id="trainer-1")
        body = (await review(as_("trainer-1"), named)).json()
        assert ids(body) == ["owner-1"] and body["not_eligible_user_ids"] == ["rider-2"]
        assert body["review_token"] != before["review_token"]
    on_mongo(scenario, extra=LESSON_RIDER)


def test_an_interrupted_broadcast_is_not_finished_to_someone_who_blocked_the_sender_since(on_mongo, monkeypatch):
    from test_broadcast_audiences import review
    from test_broadcasts import expire_lease, send
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")

    async def scenario(db, as_):
        api = as_("trainer-1")
        first = (await review(api, {"kind": "program_clients"})).json()
        from core import broadcasts
        real = broadcasts._deliver
        calls = {"n": 0}

        async def dies_first_time(db_, row, recipient_ids, token):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("delivery died")
            return await real(db_, row, recipient_ids, token)
        monkeypatch.setattr(broadcasts, "_deliver", dies_first_time)
        try:
            await send(api, first["criteria"], first["review_token"])
        except RuntimeError:
            pass
        await expire_lease(db)
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="aunt-1", blocked_user_id="trainer-1")
        await send(as_("trainer-1"), first["criteria"], first["review_token"])
        got = sorted(r["user_id"] for r in await db.broadcast_receipts.find({}).to_list(20))
        assert "aunt-1" not in got and "teen-1" not in got and "owner-1" in got
    on_mongo(scenario)


def test_broadcast_thread_replies_honour_a_block_both_ways(on_mongo, monkeypatch):
    from test_broadcasts import reply, sent_everyone
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")

    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        added = await as_("mgr").post(f"/api/broadcasts/{sent['id']}/handlers",
                                      json={"user_id": "groom-1", "action": "add", "reason": "Covering"})
        assert added.status_code == 200, added.text
        first = await reply(as_("owner-1"), sent["id"])
        assert first.status_code == 200, first.text
        thread = first.json()
        # A handler the client blocked cannot write to them; barn management still can.
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="owner-1", blocked_user_id="groom-1")
        path = f"/api/broadcast-threads/{thread['id']}/messages"
        refused = await as_("groom-1").post(path, json={"body": "Hello", "request_id": "gr-0000001"})
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"
        assert (await as_("mgr").post(path, json={"body": "Noted", "request_id": "mg-0000001"})).status_code == 200
        # A client a handler blocked cannot write into a thread that handler reads.
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="groom-1", blocked_user_id="owner-1")
        again = await reply(as_("owner-1"), sent["id"], body="One more thing", request_id="rep-000002")
        assert again.status_code == 422 and again.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"
        assert (await reply(as_("owner-1"), sent["id"])).status_code == 200       # the reply sent before: it replays
        bodies = [m["body"] for m in await db.broadcast_thread_messages.find({}).to_list(20)]
        assert "Hello" not in bodies and "One more thing" not in bodies
    on_mongo(scenario)


def test_a_blocked_author_cannot_correct_a_message_into_the_blockers_inbox(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "message_corrections,contact_blocks")
    db = _seed(isolated_app_database)
    sent = client.post("/api/messages", headers=_headers("groom_g", "groom"),
                       json={"to_user_id": "owner_o", "subject": "Farrier", "body": "Friday at 9"})
    assert sent.status_code == 200, sent.text
    mid = sent.json()["id"]
    path = f"/api/messages/{mid}/corrections"
    first = client.post(path, headers=_headers("groom_g", "groom"),
                        json={"body": "Friday at 10", "expected_version": 1, "request_id": "cor-r8-000001"})
    assert first.status_code == 200, first.text
    _block(db, "owner_o", "groom_g")
    again = client.post(path, headers=_headers("groom_g", "groom"),
                        json={"body": "Friday at 11", "expected_version": 2, "request_id": "cor-r8-000002"})
    assert again.status_code == 422, again.text
    assert again.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"
    assert db.messages.find_one({"id": mid})["body"] == "Friday at 10"
    replay = client.post(path, headers=_headers("groom_g", "groom"),     # the correction made before the block replays
                         json={"body": "Friday at 10", "expected_version": 1, "request_id": "cor-r8-000001"})
    assert replay.status_code == 200, replay.text


def test_a_trainer_blocked_by_a_rider_cannot_add_to_their_practice_list(client, isolated_app_database, switched_on,
                                                                      monkeypatch):
    db = _seed(isolated_app_database)
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    db.student_profiles.insert_one({"id": "sp-ow", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "owner_o"})
    db.riders.insert_one({"id": "r-ow", "barn_id": BARN, "full_name": "Ow", "student_profile_id": "sp-ow",
                          "minor_status": "adult", "trainer_id": "trainer_x"})
    _block(db, "owner_o", "trainer_x")
    r = client.post("/api/riders/r-ow/practice-items", headers=_headers("trainer_x", "trainer"),
                    json={"request_id": "pa-r8-1", "text": "Two-point, 3 x 1 minute"})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"
    assert db.practice_items.count_documents({}) == 0


# ---------------- Review 1: the practice list's readers, as the family reads it ----------------

def _practice(db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    db.users.insert_one({"id": "guardian_q", "email": "guardian_q@example.test", "full_name": "guardian_q",
                         "role": "parent", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    db.student_profiles.insert_many([
        {"id": "sp-kid", "barn_id": BARN, "minor_status": "minor_13_to_17"},                 # no login of their own
        {"id": "sp-own", "barn_id": BARN, "minor_status": "adult"}])                         # linked from the user row
    db.users.update_one({"id": "owner_o"}, {"$set": {"student_profile_id": "sp-own", "minor_status": "adult"}})
    db.guardian_links.insert_one({"id": "gl-q", "barn_id": BARN, "guardian_user_id": "guardian_q",
                                  "student_profile_id": "sp-kid", "status": "active", "consent_status": "granted",
                                  "authority_scopes": ["LESSON_PARTICIPATION"]})
    db.riders.insert_many([
        {"id": "r-kid", "barn_id": BARN, "full_name": "Kid", "student_profile_id": "sp-kid",
         "minor_status": "minor_13_to_17"},
        {"id": "r-own", "barn_id": BARN, "full_name": "Own", "student_profile_id": "sp-own", "minor_status": "adult"},
        {"id": "r-acct", "barn_id": BARN, "full_name": "Acct", "account_user_id": "owner_o", "minor_status": "adult"}])
    db.lessons.insert_many([{"id": f"l-{r}", "barn_id": BARN, "rider_id": r, "trainer_id": "trainer_x",
                             "start_time": "2026-10-20T10:00:00Z", "duration_min": 45, "completed": True}
                            for r in ("r-kid", "r-own", "r-acct")])


def _add_item(client, rider, rid):
    return client.post(f"/api/riders/{rider}/practice-items", headers=_headers("trainer_x", "trainer"),
                       json={"request_id": rid, "text": "Two-point, 3 x 1 minute"})


@pytest.mark.parametrize("rider,blocker", [("r-kid", "guardian_q"), ("r-own", "owner_o"), ("r-acct", "owner_o")])
def test_practice_text_checks_everyone_who_reads_the_list(client, isolated_app_database, switched_on, monkeypatch,
                                                         rider, blocker):
    """A minor's guardian (the minor has no login), a rider linked from their own user row, and the account that
    holds the rider record."""
    db = _seed(isolated_app_database)
    _practice(db, monkeypatch)
    assert _add_item(client, rider, "pa-r8-before").status_code == 200
    _block(db, blocker, "trainer_x")
    refused = _add_item(client, rider, "pa-r8-after")
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"
    assert _add_item(client, rider, "pa-r8-before").status_code == 200   # stored before the block: it replays
    assert db.practice_items.count_documents({"rider_id": rider}) == 1


def test_a_shared_practice_response_checks_the_block_but_an_exact_retry_replays(client, isolated_app_database,
                                                                                switched_on, monkeypatch):
    db = _seed(isolated_app_database)
    _practice(db, monkeypatch)
    item = _add_item(client, "r-own", "pa-r8-item").json()
    from datetime import datetime, timezone
    reported = client.post(f"/api/practice-items/{item['id']}/reports", headers=_headers("owner_o", "horse_owner"),
                           json={"request_id": "pa-r8-rep", "item_version": item["text_version"],
                                 "practiced_on": datetime.now(timezone.utc).date().isoformat(), "text": "Did it"})
    assert reported.status_code == 200, reported.text
    path = f"/api/practice-reports/{reported.json()['id']}/response"
    first = client.put(path, headers=_headers("trainer_x", "trainer"), json={"text": "Nice", "shared": True})
    assert first.status_code == 200, first.text
    responded_at = db.practice_reports.find_one({"id": reported.json()["id"]})["response"]["responded_at"]
    _block(db, "owner_o", "trainer_x")
    assert client.put(path, headers=_headers("trainer_x", "trainer"),
                      json={"text": "Nice", "shared": True}).status_code == 200          # an exact retry
    changed = client.put(path, headers=_headers("trainer_x", "trainer"),
                         json={"text": "Even better", "shared": True, "replaces_responded_at": responded_at})
    assert changed.status_code == 422, changed.text
    private = client.put(path, headers=_headers("trainer_x", "trainer"),             # not shared: the family never sees it
                         json={"text": "Note to self", "shared": False, "replaces_responded_at": responded_at})
    assert private.status_code == 200, private.text


# ---------------- Review 1: replays, and nothing read while the switch is off ----------------

def test_a_participant_reply_stored_before_the_block_still_replays(client, isolated_app_database, switched_on):
    from test_participant_inbox_reads import seed, headers
    db = seed(isolated_app_database)
    view = client.get("/api/messages/conversations/incoming-owner", headers=headers("owner", "horse_owner"))
    body = {"request_id": "reply-r8-000002", "parent_message_id": "incoming-owner",
            "expected_context_version": view.json()["context_version"], "body": "Synthetic reply", "attachment_ids": []}
    path = "/api/messages/conversations/incoming-owner/replies"
    assert client.post(path, headers=headers("owner", "horse_owner"), json=body).status_code == 201
    _block(db, "trainer", "owner", barn="participant_inbox_audit")
    again = client.post(path, headers=headers("owner", "horse_owner"), json=body)
    assert again.status_code == 201, again.text
    assert again.json()["replayed"] is True


class _NoReads:
    def __getattr__(self, name):
        raise AssertionError(f"read {name} with the switch off")

    def __getitem__(self, name):
        raise AssertionError(f"read {name} with the switch off")


def test_with_the_switch_off_nothing_is_read(switched_off):
    from core import broadcasts
    no = _NoReads()
    run = asyncio.run
    assert run(contact_blocks.blocked_among(no, barn_id=BARN, sender_id="a", recipient_ids=["b"])) == []
    assert run(contact_blocks.contact_allowed(no, barn_id=BARN, sender_id="a", recipient_id="b")) is True
    assert run(contact_blocks.contact_allowed(no, barn_id=BARN, sender_id="a", recipient_id=" b")) is True
    run(contact_blocks.refuse_if_blocked(no, barn_id=BARN, sender_id="a", recipient_ids=["b"]))
    run(broadcasts._refuse_if_blocked(no, {"barn_id": BARN}, "t1", "a", "req-1", readers=["b"]))
    from core import practice_assignments
    run(practice_assignments._guard_contact_block(no, {"id": "a"}, {"id": "r", "barn_id": BARN,
                                                                   "student_profile_id": "sp"}))


# ---------------- Review 1: the facts, at their edges ----------------

def test_a_management_role_counts_however_it_is_written(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.users.update_one({"id": "manager_m"}, {"$set": {"role": " Barn_Manager "}})
    _block(db, "owner_o", "manager_m")
    assert _allowed(db, "manager_m", "owner_o") is True


def test_a_lease_counts_for_a_member_whose_home_barn_is_elsewhere(isolated_app_database, switched_on):
    """The blocker is a groom at home, and a horse owner here by membership, leasing a horse the trainer trains."""
    db = _seed(isolated_app_database)
    db.users.insert_one({"id": "far_f", "email": "far_f@example.test", "full_name": "far_f", "role": "groom",
                         "barn_id": OTHER_BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    db.account_memberships.insert_one({"id": "m-far", "user_id": "far_f", "barn_id": BARN, "account_id": BARN,
                                       "account_type": "facility", "role": "horse_owner", "role_status": "active",
                                       "membership_status": "active"})
    db.horses.insert_one({"id": "h5", "barn_id": BARN, "name": "Rook", "owner_id": "groom_g", "trainer_id": "trainer_x",
                          "lessee_user_ids": ["far_f"]})
    db.horse_access_grants.insert_one({"id": "lease-far", "barn_id": BARN, "horse_id": "h5", "grant_type": "lessee",
                                       "grantee_user_id": "far_f", "status": "active"})
    _block(db, "far_f", "trainer_x")
    assert _allowed(db, "trainer_x", "far_f") is True


def test_a_horse_counts_as_the_other_messaging_reads_count_it(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.horses.update_one({"id": "h1"}, {"$set": {"trainer_id": "trainer_x", "archived_at": None}})   # null: live
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True
    db.horses.update_one({"id": "h1"}, {"$set": {"deleted_at": "2026-11-01T00:00:00Z"}})             # deleted: gone
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_an_agreement_for_the_blockers_horse_counts_whoever_pays(isolated_app_database, switched_on):
    """Training the blocker's horse under an agreement is being assigned to that horse's training."""
    db = _seed(isolated_app_database)
    db.users.update_one({"id": "groom_g"}, {"$set": {"minor_status": "adult"}})
    _agreement(db, payer="groom_g", beneficiary={"kind": "horse", "id": "h1"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True


def test_an_agreement_whose_version_in_force_names_someone_else_gives_no_ground(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _agreement(db)                                                           # version 1: owner_o pays, from Jan 1
    db.users.update_one({"id": "groom_g"}, {"$set": {"minor_status": "adult"}})
    db.horses.insert_one({"id": "h9", "barn_id": BARN, "name": "Nova", "owner_id": "groom_g"})
    db.trainer_billing_agreements.update_one({"id": "tba-r8"}, {"$push": {"versions": {
        "version": 2, "status": "accepted", "effective_from": "2026-06-01", "effective_through": None,
        "beneficiary": {"kind": "horse", "id": "h9"}, "payer_user_id": "groom_g", "accepted_by": "groom_g",
        "source_hash": "terms-2", "accepted_source_hash": "terms-2"}}})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_an_agreement_whose_beneficiary_no_longer_stands_gives_no_ground(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.horses.insert_one({"id": "h7", "barn_id": BARN, "name": "Sold", "owner_id": "groom_g", "status": "inactive"})
    _agreement(db, beneficiary={"kind": "horse", "id": "h7"})                # owner_o pays for a horse gone inactive
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


@pytest.mark.parametrize("tie", ["profile-rider", "rider-own-login", "user-row-profile"])
def test_an_agreement_naming_the_blocker_as_its_rider_counts(isolated_app_database, switched_on, tie):
    db = _seed(isolated_app_database)
    db.users.update_one({"id": "groom_g"}, {"$set": {"minor_status": "adult"}})
    if tie == "profile-rider":
        db.student_profiles.insert_one({"id": "sp-o", "barn_id": BARN, "linked_user_id": "owner_o",
                                        "minor_status": "adult", "status": "active"})
        db.riders.insert_one({"id": "r-o", "barn_id": BARN, "student_profile_id": "sp-o", "minor_status": "adult"})
        beneficiary = {"kind": "rider", "id": "r-o"}
    elif tie == "rider-own-login":
        db.riders.insert_one({"id": "r-o", "barn_id": BARN, "user_id": "owner_o", "minor_status": "adult"})
        beneficiary = {"kind": "rider", "id": "r-o"}
    else:
        db.student_profiles.insert_one({"id": "sp-o", "barn_id": BARN, "minor_status": "adult", "status": "active"})
        db.users.update_one({"id": "owner_o"}, {"$set": {"student_profile_id": "sp-o", "minor_status": "adult"}})
        beneficiary = {"kind": "student", "id": "sp-o"}
    _agreement(db, payer="groom_g", beneficiary=beneficiary)
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True, tie


# ---------------- Review 1: broadcasts read a block like a guardian who no longer stands ----------------

def test_a_guardians_block_reads_in_the_review_like_a_guardian_who_no_longer_stands(on_mongo, monkeypatch):
    from test_broadcast_audiences import ids, review
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")

    async def scenario(db, as_):
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="aunt-1", blocked_user_id="trainer-1")
        blocked = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        await db.contact_blocks.delete_many({})
        await db.guardian_links.update_one({"id": "gl-1"}, {"$set": {"status": "revoked"}})
        ended = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        assert ids(blocked) == ids(ended) == ["owner-1"]
        assert blocked["minor_rule"] == ended["minor_rule"]
        assert blocked["review_token"] == ended["review_token"]
    on_mongo(scenario)


def test_a_minor_with_another_guardian_is_still_reached_through_them(on_mongo, monkeypatch):
    from test_broadcast_audiences import ids, review
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")
    second = {"guardian_links": [{"id": "gl-3", "barn_id": "barn-a", "student_profile_id": "sp-teen",
                                  "guardian_user_id": "mom-1", "status": "active",
                                  "authority_scopes": ["COMMUNICATION"], "version": 1}]}

    async def scenario(db, as_):
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="aunt-1", blocked_user_id="trainer-1")
        body = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        assert ids(body) == ["mom-1", "owner-1", "teen-1"]
    on_mongo(scenario, extra=second)


# ---------------- Review 2 ----------------

def test_the_broadcast_people_list_leaves_out_a_blocker_as_it_leaves_out_a_non_client(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")

    async def scenario(db, as_):
        people = lambda body: sorted(c["user_id"] for c in body["clients"])          # noqa: E731
        before = (await as_("trainer-1").get("/api/broadcasts/people")).json()
        assert "rider-2" in people(before)
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="rider-2", blocked_user_id="trainer-1")
        blocked = people((await as_("trainer-1").get("/api/broadcasts/people")).json())
        await db.contact_blocks.delete_many({})
        await db.lessons.delete_one({"id": "l-3"})                                    # rider-2 no longer a client
        not_a_client = people((await as_("trainer-1").get("/api/broadcasts/people")).json())
        assert blocked == not_a_client and "rider-2" not in blocked
    on_mongo(scenario, extra=LESSON_RIDER)


def test_a_profile_named_on_the_blockers_user_row_but_linked_to_someone_else_gives_no_ground(isolated_app_database,
                                                                                             switched_on):
    db = _seed(isolated_app_database)
    db.users.update_one({"id": "groom_g"}, {"$set": {"minor_status": "adult"}})
    db.student_profiles.insert_one({"id": "sp-g", "barn_id": BARN, "linked_user_id": "groom_g", "minor_status": "adult",
                                    "status": "active"})
    db.users.update_one({"id": "owner_o"}, {"$set": {"student_profile_id": "sp-g"}})
    _agreement(db, payer="groom_g", beneficiary={"kind": "student", "id": "sp-g"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_editing_or_restoring_a_practice_item_checks_the_block(client, isolated_app_database, switched_on,
                                                               monkeypatch):
    db = _seed(isolated_app_database)
    _practice(db, monkeypatch)
    item = _add_item(client, "r-own", "pa-r8-edit").json()
    path = f"/api/practice-items/{item['id']}"
    archived = client.patch(path, headers=_headers("trainer_x", "trainer"),
                            json={"request_id": "pa-r8-arch", "version": item["version"], "status": "archived"})
    assert archived.status_code == 200, archived.text
    _block(db, "owner_o", "trainer_x")
    restored = client.patch(path, headers=_headers("trainer_x", "trainer"),
                            json={"request_id": "pa-r8-rest", "version": archived.json()["version"], "status": "active"})
    assert restored.status_code == 422, restored.text
    edited = client.patch(path, headers=_headers("trainer_x", "trainer"),     # archived: the family never sees it
                          json={"request_id": "pa-r8-text", "version": archived.json()["version"], "text": "New text"})
    assert edited.status_code == 200, edited.text
    both = client.patch(path, headers=_headers("trainer_x", "trainer"),
                        json={"request_id": "pa-r8-both", "version": edited.json()["version"], "status": "active",
                              "text": "Back with new text"})
    assert both.status_code == 422, both.text
    assert db.practice_items.find_one({"id": item["id"]})["status"] == "archived"
    active = _add_item(client, "r-own", "pa-r8-act")                         # an active item's new words are checked
    assert active.status_code == 422


def test_reordering_an_active_practice_item_is_not_a_restore(client, isolated_app_database, switched_on, monkeypatch):
    db = _seed(isolated_app_database)
    _practice(db, monkeypatch)
    item = _add_item(client, "r-own", "pa-r8-ord").json()
    _block(db, "owner_o", "trainer_x")
    moved = client.patch(f"/api/practice-items/{item['id']}", headers=_headers("trainer_x", "trainer"),
                         json={"request_id": "pa-r8-ord2", "version": item["version"], "status": "active", "order": 5})
    assert moved.status_code == 200, moved.text


def test_a_guardian_whose_link_ended_is_not_a_reader_of_the_practice_list(client, isolated_app_database, switched_on,
                                                                         monkeypatch):
    db = _seed(isolated_app_database)
    _practice(db, monkeypatch)
    db.guardian_links.update_one({"id": "gl-q"}, {"$set": {"status": "revoked"}})
    _block(db, "guardian_q", "trainer_x")
    assert _add_item(client, "r-kid", "pa-r8-ended").status_code == 200


def test_a_correction_checks_a_blocker_copied_on_the_message(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "message_corrections,contact_blocks")
    db = _seed(isolated_app_database)
    sent = client.post("/api/messages", headers=_headers("groom_g", "groom"),
                       json={"to_user_id": "trainer_x", "participant_user_ids": ["owner_o"], "subject": "Hay",
                             "body": "Tuesday"})
    assert sent.status_code == 200, sent.text
    _block(db, "owner_o", "groom_g")
    fixed = client.post(f"/api/messages/{sent.json()['id']}/corrections", headers=_headers("groom_g", "groom"),
                        json={"body": "Wednesday", "expected_version": 1, "request_id": "cor-r8-000003"})
    assert fixed.status_code == 422, fixed.text


# ---------------- Review 4 ----------------

def test_a_block_from_a_handler_who_left_the_barn_no_longer_refuses_the_clients_replies(on_mongo, monkeypatch):
    from test_broadcasts import reply, sent_everyone
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")

    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        added = await as_("mgr").post(f"/api/broadcasts/{sent['id']}/handlers",
                                      json={"user_id": "groom-1", "action": "add", "reason": "Covering"})
        assert added.status_code == 200, added.text
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="groom-1", blocked_user_id="owner-1")
        assert (await reply(as_("owner-1"), sent["id"])).status_code == 422
        await db.account_memberships.update_one({"user_id": "groom-1"}, {"$set": {"membership_status": "ended"}})
        later = await reply(as_("owner-1"), sent["id"], body="Still there?", request_id="rep-000003")
        assert later.status_code == 200, later.text                    # the groom no longer reads the thread
    on_mongo(scenario)


def test_a_user_row_naming_a_profile_linked_to_someone_else_is_not_a_practice_reader(client, isolated_app_database,
                                                                                    switched_on, monkeypatch):
    db = _seed(isolated_app_database)
    _practice(db, monkeypatch)
    db.student_profiles.update_one({"id": "sp-own"}, {"$set": {"linked_user_id": "groom_g"}})
    _block(db, "owner_o", "trainer_x")
    assert _add_item(client, "r-own", "pa-r8-other").status_code == 200


def test_a_profile_on_the_user_row_with_an_empty_link_is_not_theirs(isolated_app_database, switched_on):
    """own_lessons.visible_riders accepts the user-row profile only when its link is None or the user: not ""."""
    db = _seed(isolated_app_database)
    db.users.update_one({"id": "groom_g"}, {"$set": {"minor_status": "adult"}})
    db.student_profiles.insert_one({"id": "sp-e", "barn_id": BARN, "linked_user_id": "", "minor_status": "adult",
                                    "status": "active"})
    db.users.update_one({"id": "owner_o"}, {"$set": {"student_profile_id": "sp-e"}})
    _agreement(db, payer="groom_g", beneficiary={"kind": "student", "id": "sp-e"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_a_sender_who_is_not_a_member_here_has_no_protection(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.users.insert_one({"id": "vet_v", "email": "vet_v@example.test", "full_name": "vet_v", "role": "barn_manager",
                         "barn_id": OTHER_BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active"})                         # management elsewhere, nothing here
    _block(db, "owner_o", "vet_v")
    assert _allowed(db, "vet_v", "owner_o") is False


def test_a_message_pinned_to_another_barn_checks_that_barns_blocks(isolated_app_database, switched_on):
    """A provider writes about a horse in the horse's barn (compose_message's barn_id): the block there applies, not
    one in the sender's own barn."""
    from core import provider_messaging as pm
    db = _seed(isolated_app_database)
    db.users.insert_one({"id": "far_v", "email": "far_v@example.test", "full_name": "far_v", "role": "groom",
                         "barn_id": OTHER_BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    _block(db, "owner_o", "far_v")                                           # in the horse's barn (BARN)
    sender = {"id": "far_v", "role": "groom", "barn_id": OTHER_BARN, "full_name": "far_v"}
    doc = {"to_user_id": "owner_o", "subject": "Shoes", "body": "Friday", "visibility": "staff_only"}
    with pytest.raises(Exception) as raised:
        _motor(db, lambda m: pm.compose_message(m, sender, dict(doc), None, new_id=lambda: "m-pinned", barn_id=BARN))
    assert getattr(raised.value, "status_code", None) == 422
    assert db.messages.count_documents({}) == 0


# ---------------- Review 5 ----------------

def test_a_handler_who_still_reads_the_thread_keeps_their_block_whatever_row_is_oldest(on_mongo, monkeypatch):
    """A member from another barn, re-hired here as a groom while an older owner row remains: they read the thread
    (thread_detail's own check), so their block still applies to the client's replies."""
    from test_broadcast_audiences import membership, user
    from test_broadcasts import reply, sent_everyone
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")
    g2 = {"users": [user("g2", "groom", barn="barn-b")],
          "account_memberships": [membership("g2", "groom", id="m-g2-groom-old"),        # oldest: groom
                                  membership("g2", "horse_owner", id="m-g2-owner")]}

    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        added = await as_("mgr").post(f"/api/broadcasts/{sent['id']}/handlers",
                                      json={"user_id": "g2", "action": "add", "reason": "Covering"})
        assert added.status_code == 200, added.text
        first = (await reply(as_("owner-1"), sent["id"])).json()
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="g2", blocked_user_id="owner-1")
        await db.account_memberships.update_one({"id": "m-g2-groom-old"}, {"$set": {"membership_status": "ended"}})
        await db.account_memberships.insert_one(membership("g2", "groom", id="m-g2-groom-new"))   # re-hired
        reads = await as_("g2").get(f"/api/broadcast-threads/{first['id']}")
        later = await reply(as_("owner-1"), sent["id"], body="Re-hired?", request_id="rep-000004")
        assert reads.status_code == 200, reads.text                      # g2 still reads the thread
        assert later.status_code == 422, later.text                        # so their block still applies
    on_mongo(scenario, extra=g2)


def test_new_words_on_an_active_practice_item_check_the_block(client, isolated_app_database, switched_on,
                                                              monkeypatch):
    db = _seed(isolated_app_database)
    _practice(db, monkeypatch)
    item = _add_item(client, "r-own", "pa-r8-act2").json()
    _block(db, "owner_o", "trainer_x")
    edited = client.patch(f"/api/practice-items/{item['id']}", headers=_headers("trainer_x", "trainer"),
                          json={"request_id": "pa-r8-act3", "version": item["version"], "text": "New words"})
    assert edited.status_code == 422, edited.text


def test_a_user_row_naming_a_profile_with_an_empty_link_is_not_a_practice_reader(client, isolated_app_database,
                                                                                switched_on, monkeypatch):
    db = _seed(isolated_app_database)
    _practice(db, monkeypatch)
    db.student_profiles.update_one({"id": "sp-own"}, {"$set": {"linked_user_id": ""}})
    _block(db, "owner_o", "trainer_x")
    assert _add_item(client, "r-own", "pa-r8-empty").status_code == 200


def test_a_user_row_naming_a_profile_that_isnt_in_the_barn_is_not_a_practice_reader(client, isolated_app_database,
                                                                                   switched_on, monkeypatch):
    db = _seed(isolated_app_database)
    _practice(db, monkeypatch)
    db.student_profiles.update_one({"id": "sp-own"}, {"$set": {"barn_id": OTHER_BARN}})
    _block(db, "owner_o", "trainer_x")
    assert _add_item(client, "r-own", "pa-r8-away").status_code == 200


def test_a_participant_reply_checks_every_participant(client, isolated_app_database, switched_on):
    from test_participant_inbox_reads import seed, headers
    db = seed(isolated_app_database)
    db.messages.update_one({"id": "incoming-owner"}, {"$set": {"participant_user_ids": ["trainer", "owner", "peer"]}})
    _block(db, "trainer", "owner", barn="participant_inbox_audit")          # trainer is copied; peer is addressed
    view = client.get("/api/messages/conversations/incoming-owner", headers=headers("owner", "horse_owner"))
    assert view.status_code == 200, view.text
    sent = client.post("/api/messages/conversations/incoming-owner/replies", headers=headers("owner", "horse_owner"),
                       json={"request_id": "reply-r8-000009", "parent_message_id": "incoming-owner",
                             "expected_context_version": view.json()["context_version"], "body": "To all",
                             "attachment_ids": []})
    assert sent.status_code == 422, sent.text


# ---------------- Review 6 ----------------

def _handled_by_groom(as_, sent):
    return as_("mgr").post(f"/api/broadcasts/{sent['id']}/handlers",
                           json={"user_id": "groom-1", "action": "add", "reason": "Covering"})


@pytest.mark.parametrize("change", ["account suspended", "account deleted", "account disabled", "legacy status suspended",
                                    "account pending review", "staff row suspended", "staff row only a client role"])
def test_a_handler_who_cannot_read_the_thread_has_a_block_that_reaches_nothing(on_mongo, monkeypatch, change):
    from test_broadcasts import reply, sent_everyone
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")

    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        assert (await _handled_by_groom(as_, sent)).status_code == 200
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="groom-1", blocked_user_id="owner-1")
        assert (await reply(as_("owner-1"), sent["id"])).status_code == 422
        account = {"account suspended": {"account_status": "suspended"}, "account deleted": {"account_status": "deleted"},
                   "account disabled": {"disabled": True}, "legacy status suspended": {"status": "suspended"},
                   "account pending review": {"role_status": "pending_review"}}.get(change)
        if account:
            await db.users.update_one({"id": "groom-1"}, {"$set": account})
        elif change == "staff row suspended":
            await db.account_memberships.update_one({"user_id": "groom-1"}, {"$set": {"role_status": "suspended"}})
        else:
            await db.account_memberships.update_one({"user_id": "groom-1"}, {"$set": {"role": "horse_owner"}})
        later = await reply(as_("owner-1"), sent["id"], body="Anyone?", request_id="rep-000005")
        assert later.status_code == 200, (change, later.text)
    on_mongo(scenario)


def test_a_clients_guardian_reads_their_reply(on_mongo, monkeypatch):
    from test_broadcast_audiences import review
    from test_broadcasts import reply, send
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")

    async def scenario(db, as_):
        first = (await review(as_("mgr"), {"kind": "facility_clients"})).json()
        sent = (await send(as_("mgr"), first["criteria"], first["review_token"])).json()
        assert (await reply(as_("teen-1"), sent["id"], request_id="rep-000006")).status_code == 200   # no block yet
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="aunt-1", blocked_user_id="teen-1")
        refused = await reply(as_("teen-1"), sent["id"], body="Again", request_id="rep-000007")
        assert refused.status_code == 422, refused.text                   # aunt-1 reads teen-1's thread
        assert refused.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"
    on_mongo(scenario)


def test_a_participant_reply_checks_a_participant_who_is_neither_addressee_nor_author(client, isolated_app_database,
                                                                                      switched_on):
    from test_participant_inbox_reads import seed, headers
    db = seed(isolated_app_database)
    db.messages.update_one({"id": "incoming-owner"},
                           {"$set": {"participant_user_ids": ["trainer", "owner", "peer", "rider"]}})

    def send(rid):
        view = client.get("/api/messages/conversations/incoming-owner", headers=headers("owner", "horse_owner"))
        assert view.status_code == 200, view.text
        return client.post("/api/messages/conversations/incoming-owner/replies",
                           headers=headers("owner", "horse_owner"),
                           json={"request_id": rid, "parent_message_id": "incoming-owner",
                                 "expected_context_version": view.json()["context_version"], "body": "To all four",
                                 "attachment_ids": []})
    assert send("reply-r8-000011").status_code == 201                    # no block yet
    _block(db, "rider", "owner", barn="participant_inbox_audit")
    sent = send("reply-r8-000010")
    assert sent.status_code == 422, sent.text
    assert sent.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"


def test_a_guardian_of_a_profile_not_in_the_riders_barn_is_not_a_practice_reader(client, isolated_app_database,
                                                                               switched_on, monkeypatch):
    db = _seed(isolated_app_database)
    _practice(db, monkeypatch)
    db.student_profiles.update_one({"id": "sp-kid"}, {"$set": {"barn_id": OTHER_BARN}})
    _block(db, "guardian_q", "trainer_x")
    assert _add_item(client, "r-kid", "pa-r8-gaway").status_code == 200


# ---------------- Review 7 ----------------

def test_a_guardian_copy_on_a_composer_message_is_checked(client, isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    body = {"to_user_id": "trainer_x", "guardian_user_ids": ["owner_o"], "subject": "Hay", "body": "Tuesday"}
    assert client.post("/api/messages", headers=_headers("groom_g", "groom"), json=body).status_code == 200
    _block(db, "owner_o", "groom_g")
    sent = client.post("/api/messages", headers=_headers("groom_g", "groom"), json={**body, "body": "Wednesday"})
    assert sent.status_code == 422, sent.text
    assert sent.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"
    assert db.messages.count_documents({"body": "Wednesday"}) == 0


# ---------------- CodeRabbit review of 21e8fa52 ----------------

# mom-1 is kid-1's guardian and teen-1's, and is under an open protected report about teen-1 (HLF-115). kid-1 (under
# 13) rides with trainer-1, so both minors are trainer-1's program clients.
WITHHELD_MOM = {
    "guardian_links": [{"id": "gl-3", "barn_id": "barn-a", "student_profile_id": "sp-teen", "guardian_user_id": "mom-1",
                        "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1}],
    "lessons": [{"id": "l-4", "barn_id": "barn-a", "rider_id": "r-kid", "trainer_id": "trainer-1"}],
    "safeguarding_reports": [{"id": "sr-r8", "barn_id": "barn-a", "student_profile_id": "sp-teen",
                              "guardian_notice_exception": True, "about_user_id": "mom-1", "status": "open"}],
}


def test_a_blocking_minor_reads_like_a_minor_who_is_not_a_client(on_mongo, monkeypatch):
    """HLF-115 withholds mom-1 for a list teen-1 is on. teen-1 blocking takes her off it exactly as her no longer
    being a client would: mom-1 is reached as kid-1's guardian, with the same counts and review token."""
    from test_broadcast_audiences import ids, review
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")

    async def scenario(db, as_):
        on_list = ids((await review(as_("trainer-1"), {"kind": "program_clients"})).json())
        assert "teen-1" in on_list and "mom-1" not in on_list
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="teen-1", blocked_user_id="trainer-1")
        blocked = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        await db.contact_blocks.delete_many({})
        await db.lessons.delete_one({"id": "l-1"})                        # teen-1 no longer trainer-1's client
        left = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        assert "mom-1" in ids(left)
        assert (ids(blocked), blocked["minor_rule"], blocked["review_token"]) == (
            ids(left), left["minor_rule"], left["review_token"])
    on_mongo(scenario, extra=WITHHELD_MOM)


def test_a_named_blocker_changes_no_one_else_in_the_audience(on_mongo, monkeypatch):
    """Named, a blocker is reported not eligible like any other name that isn't a client, and like it changes nothing
    for the rest of the audience."""
    from test_broadcast_audiences import ids, review
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")

    async def scenario(db, as_):
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="teen-1", blocked_user_id="trainer-1")
        with_blocker = (await review(as_("trainer-1"), {"kind": "named", "user_ids": ["kid-1", "teen-1"]})).json()
        with_stranger = (await review(as_("trainer-1"), {"kind": "named", "user_ids": ["ghost-9", "kid-1"]})).json()
        assert (with_blocker["not_eligible_user_ids"], with_stranger["not_eligible_user_ids"]) == (["teen-1"], ["ghost-9"])
        assert "mom-1" in ids(with_stranger)
        assert (ids(with_blocker), with_blocker["minor_rule"]) == (ids(with_stranger), with_stranger["minor_rule"])
    on_mongo(scenario, extra=WITHHELD_MOM)


def test_a_restricted_minor_blocking_changes_no_one_else_in_the_audience(on_mongo, monkeypatch):
    """teen-1 is already held by a guardian's stop-contact request against trainer-1, which drops her entry, so mom-1
    is reached as kid-1's guardian. teen-1 then blocking trainer-1 changes nothing for kid-1 or mom-1."""
    from test_broadcast_audiences import ids, review
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")
    restriction = {"id": "rx-p", "student_profile_id": "sp-teen", "guardian_user_id": "aunt-1", "scope": "adult",
                   "adult_user_id": "trainer-1", "barn_id": "barn-a", "status": "active"}

    async def scenario(db, as_):
        before = ids((await review(as_("trainer-1"), {"kind": "program_clients"})).json())
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="teen-1", blocked_user_id="trainer-1")
        after = ids((await review(as_("trainer-1"), {"kind": "program_clients"})).json())
        assert "mom-1" in before and after == before
    on_mongo(scenario, extra={**WITHHELD_MOM, "minor_contact_restrictions": [restriction]})


def test_a_send_to_a_padded_spelling_of_a_blocker_is_refused(isolated_app_database, switched_on):
    """The send paths match a recipient by its trimmed form, so a caller that trims afterwards can't get past a block;
    callers get back the spelling they gave."""
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    for given in (" owner_o", "owner_o\t"):
        assert _motor(db, lambda m: contact_blocks.blocked_among(
            m, barn_id=BARN, sender_id="groom_g", recipient_ids=[given, "manager_m"])) == [given]
        with pytest.raises(Exception) as raised:
            _motor(db, lambda m: contact_blocks.refuse_if_blocked(m, barn_id=BARN, sender_id="groom_g",
                                                                 recipient_ids=[given]))
        assert getattr(raised.value, "status_code", None) == 422


def test_a_care_grant_from_an_account_that_ended_gives_no_ground(isolated_app_database, switched_on):
    """co_c co-owns h1, so speaks for it; their grant counts only while their account hasn't ended."""
    db = _seed(isolated_app_database)
    db.users.insert_one({"id": "co_c", "email": "co_c@example.test", "full_name": "co_c", "role": "horse_owner",
                         "barn_id": BARN, "account_status": "deleted"})
    db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["co_c"]}})
    db.trainer_horse_grants.insert_one({"id": "thg-e", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x",
                                        "kind": "care_changes", "active": True, "granted_by_user_id": "co_c"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False
    db.users.update_one({"id": "co_c"}, {"$set": {"account_status": "active"}})
    assert _allowed(db, "trainer_x", "owner_o") is True


@pytest.mark.parametrize("change", [{"expires_at": "2026-01-01T00:00:00+00:00"}, {"suspended_at": "2026-11-01T00:00:00+00:00"},
                                    {"disputed": True}, {"restricted_workflows": ["payment"]}],
                         ids=["expired", "suspended", "disputed", "payment-restricted"])
def test_an_agreement_a_guardian_pays_counts_only_while_their_link_is_current(isolated_app_database, switched_on,
                                                                            change):
    """guardian_q pays for sp-kid. Once their guardian link has expired, been suspended or disputed, or been restricted
    from payment (though its stored status still reads active), the agreement protects nobody."""
    db = _seed(isolated_app_database)
    db.users.insert_one({"id": "guardian_q", "email": "guardian_q@example.test", "full_name": "guardian_q",
                         "role": "parent", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    db.student_profiles.insert_one({"id": "sp-kid", "barn_id": BARN, "minor_status": "minor_13_to_17"})
    db.guardian_links.insert_one({"id": "gl-q", "barn_id": BARN, "guardian_user_id": "guardian_q",
                                  "student_profile_id": "sp-kid", "status": "active", "consent_status": "granted",
                                  "authority_scopes": ["LESSON_PARTICIPATION", "BILLING_PAYMENT"]})
    _agreement(db, payer="guardian_q", beneficiary={"kind": "student", "id": "sp-kid"})
    _block(db, "guardian_q", "trainer_x")
    assert _allowed(db, "trainer_x", "guardian_q") is True
    db.guardian_links.update_one({"id": "gl-q"}, {"$set": change})
    assert _allowed(db, "trainer_x", "guardian_q") is False


def test_an_agreement_for_any_rider_record_of_the_blockers_profile_counts(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.student_profiles.insert_one({"id": "sp-o", "barn_id": BARN, "linked_user_id": "owner_o", "minor_status": "adult",
                                    "status": "active"})
    db.riders.insert_many([{"id": f"r-d{i:02d}", "barn_id": BARN, "student_profile_id": "sp-o", "minor_status": "adult"}
                           for i in range(50)])
    db.riders.insert_one({"id": "r-last", "barn_id": BARN, "student_profile_id": "sp-o", "minor_status": "adult"})
    db.users.update_one({"id": "groom_g"}, {"$set": {"minor_status": "adult"}})
    _agreement(db, payer="groom_g", beneficiary={"kind": "rider", "id": "r-last"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True


def test_a_trainer_assigned_to_any_of_the_blockers_horses_cannot_be_blocked(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.horses.insert_many([{"id": f"h-d{i:03d}", "barn_id": BARN, "name": f"D{i}", "owner_id": "owner_o"}
                           for i in range(500)])
    db.horses.insert_one({"id": "h-last", "barn_id": BARN, "name": "Last", "owner_id": "owner_o", "trainer_id": "trainer_x"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True


@pytest.mark.parametrize("change", [{"archived_at": "2026-12-01T00:00:00+00:00"}, {"deleted_at": "2026-12-01T00:00:00+00:00"},
                                    {"owner_id": "groom_g"}], ids=["archived", "deleted", "sold"])
@pytest.mark.parametrize("ground", ["care", "secondary"])
def test_a_grant_is_judged_against_the_horse_as_it_is_after_the_grant_is_read(isolated_app_database, switched_on,
                                                                             ground, change):
    """The blocker's horses are read first; a grant is then judged against the horse as it is when the grant is
    read, so a horse archived or sold in between gives no ground."""
    db = _seed(isolated_app_database)
    if ground == "care":
        db.trainer_horse_grants.insert_one({"id": "thg-r8", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x",
                                            "kind": "care_changes", "active": True, "granted_by_user_id": "owner_o"})
    else:
        db.training_secondary_grants.insert_one(with_request_id({
            "id": "tsg-r8", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x", "kind": "specialty",
            "label": "Driving", "session_limit": 2, "sessions_used": 0, "recurring": None, "period_used": {},
            "date_from": "2026-01-01", "date_to": None, "granted_as": "owner", "granted_by_user_id": "owner_o",
            "state": "active"}))
    read_first = db.horses.find_one({"id": "h1"}, {"_id": 0})
    assert _motor(db, lambda m: contact_blocks._assigned(m, BARN, "trainer_x", "owner_o", [read_first])) is True
    db.horses.update_one({"id": "h1"}, {"$set": change})
    assert _motor(db, lambda m: contact_blocks._assigned(m, BARN, "trainer_x", "owner_o", [read_first])) is False


@pytest.mark.parametrize("ground", ["care", "secondary"])
def test_a_horse_sold_to_the_granter_since_it_was_read_gives_no_ground(isolated_app_database, switched_on, ground):
    """groom_g buys h1 after the blocker's horses were read, and their grant speaks for h1 now; but h1 is no longer
    the blocker's horse, so the trainer is not assigned to it."""
    db = _seed(isolated_app_database)
    if ground == "care":
        db.trainer_horse_grants.insert_one({"id": "thg-r8", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x",
                                            "kind": "care_changes", "active": True, "granted_by_user_id": "groom_g"})
    else:
        db.training_secondary_grants.insert_one(with_request_id({
            "id": "tsg-r8", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x", "kind": "specialty",
            "label": "Driving", "session_limit": 2, "sessions_used": 0, "recurring": None, "period_used": {},
            "date_from": "2026-01-01", "date_to": None, "granted_as": "owner", "granted_by_user_id": "groom_g",
            "state": "active"}))
    read_first = db.horses.find_one({"id": "h1"}, {"_id": 0})                   # owner_o's when read
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "groom_g"}})      # then sold to the granter
    assert _motor(db, lambda m: contact_blocks._assigned(m, BARN, "trainer_x", "owner_o", [read_first])) is False


@pytest.mark.parametrize("payer", ["owner_o", "groom_g"])
def test_an_adults_rider_record_without_an_age_of_its_own_still_counts(isolated_app_database, switched_on, payer):
    """owner_o's profile says adult; their rider record is a legacy row with no age of its own. Billing still holds an
    agreement for it in force, and so does the check: only a guardian payer's link is read as of now."""
    db = _seed(isolated_app_database)
    db.users.update_one({"id": "groom_g"}, {"$set": {"minor_status": "adult"}})
    db.student_profiles.insert_one({"id": "sp-o", "barn_id": BARN, "linked_user_id": "owner_o", "minor_status": "adult",
                                    "status": "active"})
    db.riders.insert_one({"id": "r-o", "barn_id": BARN, "student_profile_id": "sp-o"})   # no minor_status, no age
    _agreement(db, payer=payer, beneficiary={"kind": "rider", "id": "r-o"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True


def test_a_guardian_link_the_check_cannot_read_gives_no_ground(isolated_app_database, switched_on):
    """A malformed restriction on the guardian payer's link is a link that doesn't stand: the trainer is blockable,
    and the check answers rather than failing."""
    db = _seed(isolated_app_database)
    db.users.insert_one({"id": "guardian_q", "email": "guardian_q@example.test", "full_name": "guardian_q",
                         "role": "parent", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    db.student_profiles.insert_one({"id": "sp-kid", "barn_id": BARN, "minor_status": "minor_13_to_17"})
    db.guardian_links.insert_one({"id": "gl-q", "barn_id": BARN, "guardian_user_id": "guardian_q",
                                  "student_profile_id": "sp-kid", "status": "active", "consent_status": "granted",
                                  "authority_scopes": ["BILLING_PAYMENT"], "restricted_workflows": 1})
    _agreement(db, payer="guardian_q", beneficiary={"kind": "student", "id": "sp-kid"})
    _block(db, "guardian_q", "trainer_x")
    assert _allowed(db, "trainer_x", "guardian_q") is False


def test_an_agreement_for_any_profile_linked_to_the_blocker_counts(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.student_profiles.insert_many([{"id": f"sp-d{i:02d}", "barn_id": BARN, "linked_user_id": "owner_o",
                                      "minor_status": "adult", "status": "active"} for i in range(50)])
    db.student_profiles.insert_one({"id": "sp-last", "barn_id": BARN, "linked_user_id": "owner_o", "minor_status": "adult",
                                    "status": "active"})
    db.users.update_one({"id": "groom_g"}, {"$set": {"minor_status": "adult"}})
    _agreement(db, payer="groom_g", beneficiary={"kind": "student", "id": "sp-last"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True


def _reads(db, call):
    """The find and aggregate commands a call sends."""
    from pymongo import monitoring
    seen: list = []

    class Listener(monitoring.CommandListener):
        def started(self, event):
            if event.command_name in ("find", "aggregate", "count", "distinct"):
                seen.append(event.command_name)

        def succeeded(self, event):
            pass

        def failed(self, event):
            pass

    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"], event_listeners=[Listener()])
        try:
            return await call(client[db.name])
        finally:
            client.close()
    asyncio.run(run())
    return len(seen)


def test_the_check_reads_as_often_however_many_horses_the_blocker_has(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "trainer_x")
    check = lambda m: contact_blocks.contact_allowed(m, barn_id=BARN, sender_id="trainer_x", recipient_id="owner_o")  # noqa: E731
    few = _reads(db, check)
    db.horses.insert_many([{"id": f"h-m{i:03d}", "barn_id": BARN, "name": f"M{i}", "owner_id": "owner_o",
                            "trainer_id": "trainer_t"} for i in range(200)])   # another trainer's horses
    assert _reads(db, check) == few


def test_an_agreement_with_a_misshapen_beneficiary_gives_no_ground(isolated_app_database, switched_on):
    """The check answers rather than raising: a version whose beneficiary kind isn't a name is not in force."""
    db = _seed(isolated_app_database)
    _agreement(db, beneficiary={"kind": ["horse"], "id": "h1"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


@pytest.mark.parametrize("ground", ["care", "secondary"])
def test_a_grant_with_a_misshapen_horse_id_gives_no_ground(isolated_app_database, switched_on, ground):
    db = _seed(isolated_app_database)
    if ground == "care":
        db.trainer_horse_grants.insert_one({"id": "thg-r8", "barn_id": BARN, "horse_id": ["h1"], "trainer_user_id": "trainer_x",
                                            "kind": "care_changes", "active": True, "granted_by_user_id": "owner_o"})
    else:
        db.training_secondary_grants.insert_one(with_request_id({
            "id": "tsg-r8", "barn_id": BARN, "horse_id": ["h1"], "trainer_user_id": "trainer_x", "kind": "specialty",
            "label": "Driving", "session_limit": 2, "sessions_used": 0, "recurring": None, "period_used": {},
            "date_from": "2026-01-01", "date_to": None, "granted_as": "owner", "granted_by_user_id": "owner_o",
            "state": "active"}))
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_a_check_never_allows_contact_with_an_id_it_cannot_read(isolated_app_database, switched_on):
    """An id with surrounding spaces is no id: Cedar's check answers no, so a caller that trims the id afterwards
    can never reach a blocker through it."""
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    assert _allowed(db, "groom_g", "owner_o") is False
    assert _allowed(db, "groom_g", " owner_o") is False
    assert _allowed(db, "groom_g ", "owner_o") is False
    assert _allowed(db, "groom_g", "manager_m") is True
    assert _allowed(db, "groom_g", "manager_m ") is False
    assert _allowed(db, "groom_g", "owner_o", barn=BARN + " ") is False


def test_a_blocking_minor_under_a_restriction_reads_as_out_of_the_audience(on_mongo, monkeypatch):
    """teen-1's guardian asked that trainer-1 stop contacting her, and teen-1 has also blocked trainer-1. The review
    reads her as someone outside the audience: no recipient, and not counted as held by the guardian's request."""
    from test_broadcast_audiences import ids, review
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,contact_blocks")
    restriction = {"id": "rx-r8", "student_profile_id": "sp-teen", "guardian_user_id": "aunt-1", "scope": "adult",
                   "adult_user_id": "trainer-1", "barn_id": "barn-a", "status": "active"}

    async def scenario(db, as_):
        held = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        assert "teen-1" not in ids(held) and held["held_by_guardian_restriction"] == 1
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="teen-1", blocked_user_id="trainer-1")
        body = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        assert "teen-1" not in ids(body) and body["held_by_guardian_restriction"] == 0
    on_mongo(scenario, extra={"minor_contact_restrictions": [restriction]})


def test_a_care_grant_counts_only_from_someone_who_speaks_for_a_live_horse(isolated_app_database, switched_on):
    """A care grant gives ground only while its granter speaks for the horse, and only on a horse whose archived_at
    is absent (trainer_authority's own rule; null is not absent there)."""
    db = _seed(isolated_app_database)
    db.trainer_horse_grants.insert_one({"id": "thg-r8", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x",
                                        "kind": "care_changes", "active": True, "granted_by_user_id": "groom_g"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False                 # the groom doesn't speak for h1
    db.trainer_horse_grants.update_one({"id": "thg-r8"}, {"$set": {"granted_by_user_id": "owner_o"}})
    assert _allowed(db, "trainer_x", "owner_o") is True
    db.horses.update_one({"id": "h1"}, {"$set": {"archived_at": None}})
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_a_secondary_grant_counts_only_from_someone_who_stands_for_the_horse(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.training_secondary_grants.insert_one(with_request_id({
        "id": "tsg-r8", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x", "kind": "specialty",
        "label": "Driving", "session_limit": 2, "sessions_used": 0, "recurring": None, "period_used": {},
        "date_from": "2026-01-01", "date_to": None, "granted_as": "owner", "granted_by_user_id": "groom_g",
        "state": "active"}))
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False                 # the groom isn't on h1's owner side
    db.training_secondary_grants.update_one({"id": "tsg-r8"}, {"$set": {"granted_by_user_id": "owner_o"}})
    assert _allowed(db, "trainer_x", "owner_o") is True


@pytest.mark.parametrize("blocker,blocked", [(" owner_o", "groom_g"), ("owner_o", "groom_g ")])
def test_an_id_with_surrounding_spaces_is_refused_when_recording(isolated_app_database, switched_on, blocker, blocked):
    db = _seed(isolated_app_database)
    with pytest.raises(Exception) as raised:
        _block(db, blocker, blocked)
    assert getattr(raised.value, "status_code", None) == 422
    assert db.contact_blocks.count_documents({}) == 0


def test_the_check_never_writes_a_grant(isolated_app_database, switched_on):
    """A spent secondary grant and a care grant whose granter's account ended give no ground, and reading them for a
    block leaves both rows exactly as they were."""
    db = _seed(isolated_app_database)
    db.training_secondary_grants.insert_one(with_request_id({
        "id": "tsg-r8", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x", "kind": "specialty",
        "label": "Driving", "session_limit": 2, "sessions_used": 2, "recurring": None, "period_used": {},
        "date_from": "2026-01-01", "date_to": None, "granted_as": "owner", "granted_by_user_id": "owner_o",
        "state": "active"}))
    db.users.insert_one({"id": "gone_u", "email": "gone_u@example.test", "full_name": "gone_u", "role": "horse_owner",
                         "barn_id": BARN, "account_status": "deleted"})
    db.trainer_horse_grants.insert_one({"id": "thg-r8", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x",
                                        "kind": "care_changes", "active": True, "granted_by_user_id": "gone_u"})
    before = (db.training_secondary_grants.find_one({"id": "tsg-r8"}, {"_id": 0}),
              db.trainer_horse_grants.find_one({"id": "thg-r8"}, {"_id": 0}))
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False
    after = (db.training_secondary_grants.find_one({"id": "tsg-r8"}, {"_id": 0}),
             db.trainer_horse_grants.find_one({"id": "thg-r8"}, {"_id": 0}))
    assert after == before


def test_many_superseded_agreements_never_hide_the_one_in_force(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.users.update_one({"id": "groom_g"}, {"$set": {"minor_status": "adult"}})
    db.horses.insert_one({"id": "h9", "barn_id": BARN, "name": "Nova", "owner_id": "groom_g"})
    _agreement(db, beneficiary={"kind": "horse", "id": "h9"})              # the template row, owner_o paying
    template = db.trainer_billing_agreements.find_one({"id": "tba-r8"}, {"_id": 0})
    db.trainer_billing_agreements.delete_many({})
    later = {"version": 2, "status": "accepted", "effective_from": "2026-06-01", "effective_through": None,
             "beneficiary": {"kind": "horse", "id": "h9"}, "payer_user_id": "groom_g", "accepted_by": "groom_g",
             "source_hash": "terms-2", "accepted_source_hash": "terms-2"}
    db.trainer_billing_agreements.insert_many([{**template, "id": f"tba-old-{i}", "versions": [*template["versions"], later]}
                                               for i in range(100)])          # owner_o paid once; no longer
    db.trainer_billing_agreements.insert_one({**template, "id": "tba-now"})    # owner_o pays now
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True


def test_an_interrupted_broadcast_keeps_what_it_delivered_and_skips_a_new_blocker(on_mongo, monkeypatch):
    from test_broadcast_audiences import review
    from test_broadcasts import expire_lease, send
    from core import broadcasts
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy,contact_blocks")

    async def scenario(db, as_):
        first = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        assert "rider-2" in {r["user_id"] for r in first["recipients"]}
        real, calls = broadcasts._notify, {"n": 0}

        async def dies_on_the_second(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                calls["died"] = args[1]
                raise RuntimeError("delivery died")
            return await real(*args, **kwargs)
        monkeypatch.setattr(broadcasts, "_notify", dies_on_the_second)
        with pytest.raises(RuntimeError):
            await send(as_("trainer-1"), first["criteria"], first["review_token"])
        monkeypatch.setattr(broadcasts, "_notify", real)
        delivered = sorted(r["user_id"] for r in await db.broadcast_receipts.find({}).to_list(20))
        assert delivered[:1] == ["aunt-1"] and "rider-2" not in delivered
        row = await db.broadcasts.find_one({}, {"_id": 0, "id": 1, "recipient_ids": 1})
        assert "rider-2" in row["recipient_ids"] and calls["died"] != "rider-2"
        notice = lambda uid: db.notifications.find_one({"_id": broadcasts._key("ntf", row["id"], uid)})  # noqa: E731
        assert await notice(calls["died"]) is None                           # its receipt landed, its notice didn't
        await expire_lease(db)
        await contact_blocks.record_block(db, barn_id="barn-a", blocker_user_id="rider-2", blocked_user_id="trainer-1")
        retried = await send(as_("trainer-1"), first["criteria"], first["review_token"])
        assert retried.status_code == 200, retried.text
        assert (await db.broadcasts.find_one({}, {"_id": 0, "delivery_state": 1}))["delivery_state"] == "delivered"
        got = sorted(r["user_id"] for r in await db.broadcast_receipts.find({}).to_list(20))
        assert set(delivered) <= set(got)                                      # what was delivered stays
        assert "rider-2" not in got and "teen-1" in got
        assert await notice(calls["died"]) is not None and await notice("rider-2") is None
    on_mongo(scenario, extra=LESSON_RIDER)


def test_an_agreement_whose_program_id_is_not_an_id_gives_no_ground(isolated_app_database, switched_on):
    """A program id stored as a query (here one that would match any active program of the trainer's) is no id."""
    db = _seed(isolated_app_database)
    db.horses.insert_one({"id": "h9", "barn_id": BARN, "name": "Nova", "owner_id": "groom_g"})
    _agreement(db, beneficiary={"kind": "horse", "id": "h9"})
    db.trainer_billing_agreements.update_one({"id": "tba-r8"}, {"$set": {"program_id": {"$ne": ""}}})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


@pytest.mark.parametrize("change", [{"session_limit": "2"}, {"date_to": 20991231},
                                    {"granted_as": "lead_trainer", "granted_by_user_id": ["owner_o"]}],
                         ids=["session-limit-text", "date-to-number", "granter-list"])
def test_a_secondary_grant_misshapen_elsewhere_gives_no_ground(isolated_app_database, switched_on, change):
    db = _seed(isolated_app_database)
    db.training_secondary_grants.insert_one(with_request_id({
        "id": "tsg-r8", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x", "kind": "specialty",
        "label": "Driving", "session_limit": 2, "sessions_used": 0, "recurring": None, "period_used": {},
        "date_from": "2026-01-01", "date_to": None, "granted_as": "owner", "granted_by_user_id": "owner_o",
        "state": "active", **change}))
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_a_misshapen_enrollment_of_the_trainers_gives_no_ground_and_no_error(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.training_enrollments.insert_one(with_request_id({"id": "te-bad", "barn_id": BARN, "trainer_user_id": "trainer_x",
                                        "horse_id": ["h9"], "state": "accepted", "effective_from": "2026-01-01",
                                        "effective_to": None}))
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_what_the_check_could_not_read_leaves_no_log_line(isolated_app_database, switched_on, caplog):
    """The check only runs where someone has blocked the sender, so a log line from it would record that a block
    exists (the request's sender and path ride on every record). It writes none."""
    db = _seed(isolated_app_database)
    _agreement(db, beneficiary={"kind": ["horse"], "id": "h1"})
    db.training_enrollments.insert_one(with_request_id({"id": "te-bad", "barn_id": BARN, "trainer_user_id": "trainer_x",
                                        "horse_id": ["h1"], "state": "accepted", "effective_from": "2026-01-01",
                                        "effective_to": None}))
    _block(db, "owner_o", "trainer_x")
    with caplog.at_level("DEBUG"):
        assert _allowed(db, "trainer_x", "owner_o") is False
    assert [r for r in caplog.records if not (r.name == "asyncio" and r.levelno == 10)] == []  # no module on the path logs


def test_a_misshapen_enrollment_never_hides_a_well_formed_one(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.training_enrollments.insert_many([with_request_id(r) for r in [
        {"id": "te-ok", "barn_id": BARN, "trainer_user_id": "trainer_x", "horse_id": "h1", "state": "accepted",
         "effective_from": "2026-01-01", "effective_to": None},
        {"id": "te-bad", "barn_id": BARN, "trainer_user_id": "trainer_x", "horse_id": ["h-someone-else"],
         "state": "accepted", "effective_from": "2026-01-01", "effective_to": None}]])
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True


def test_a_rider_whose_profile_pointer_is_not_an_id_gives_no_ground(isolated_app_database, switched_on):
    """A rider record pointing at its profile with a query, not an id, can't say who the beneficiary is."""
    db = _seed(isolated_app_database)
    db.users.update_one({"id": "groom_g"}, {"$set": {"minor_status": "adult"}})
    db.student_profiles.insert_one({"id": "sp-o", "barn_id": BARN, "linked_user_id": "owner_o", "minor_status": "adult",
                                    "status": "active"})
    db.riders.insert_one({"id": "r-q", "barn_id": BARN, "user_id": "owner_o", "minor_status": "adult",
                          "student_profile_id": {"$exists": True}})
    _agreement(db, payer="groom_g", beneficiary={"kind": "rider", "id": "r-q"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


@pytest.mark.parametrize("pointer", [None, "", 0, False, [], {}], ids=["none", "empty", "zero", "false", "list", "dict"])
@pytest.mark.parametrize("rider_of,payer", [("owner_o", "groom_g"), ("groom_g", "owner_o")],
                         ids=["blockers-rider", "blocker-pays"])
def test_an_adult_rider_with_an_empty_profile_pointer_still_counts(isolated_app_database, switched_on, rider_of, payer,
                                                                  pointer):
    """An empty student_profile_id means no profile, as billing reads it: the agreement is in force."""
    db = _seed(isolated_app_database)
    db.users.update_one({"id": "groom_g"}, {"$set": {"minor_status": "adult"}})
    db.riders.insert_one({"id": "r-e", "barn_id": BARN, "user_id": rider_of, "minor_status": "adult",
                          "student_profile_id": pointer})
    _agreement(db, payer=payer, beneficiary={"kind": "rider", "id": "r-e"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True


def test_the_enrollment_rule_is_trainer_authoritys_for_the_blockers_horses(isolated_app_database, switched_on,
                                                                          monkeypatch):
    """_enrolled_horses answers as trainer_authority._enrolled does for each kind of enrollment, alone and among the
    blocker's other horses, on one fixed UTC day."""
    from datetime import datetime as real_datetime, timezone
    from core import trainer_authority

    class _Frozen(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(trainer_authority, "datetime", _Frozen)
    monkeypatch.setattr(contact_blocks, "datetime", _Frozen)
    db = _seed(isolated_app_database)
    today = "2026-12-07"
    cases = {"h-acc": {"state": "accepted", "effective_from": "2026-01-01", "effective_to": None},
             "h-end": {"state": "ended", "ended_from_state": "accepted", "effective_from": "2026-01-01",
                       "effective_to": "2099-01-01"},
             "h-gone": {"state": "ended", "ended_from_state": "accepted", "effective_from": "2026-01-01",
                        "effective_to": "2026-01-02"},
             "h-proposed": {"state": "proposed", "effective_from": "2026-01-01", "effective_to": None},
             "h-declined": {"state": "declined", "effective_from": "2026-01-01", "effective_to": None},
             "h-stale": {"state": "ended", "ended_from_state": "proposed", "effective_from": "2026-01-01",
                         "effective_to": None},                     # a stale hand-over proposal, ended
             "h-elsewhere": {"state": "accepted", "effective_from": "2026-01-01", "effective_to": None,
                             "barn_id": "barn_other"},
             "h-other": {"state": "accepted", "effective_from": "2026-01-01", "effective_to": None,
                         "trainer_user_id": "trainer_t"},                # another trainer's
             "h-later": {"state": "accepted", "effective_from": "2099-01-01", "effective_to": None},
             "h-today": {"state": "accepted", "effective_from": today, "effective_to": today}}
    db.training_enrollments.insert_many([with_request_id(r) for r in [{"id": f"te-{h}", "barn_id": BARN, "trainer_user_id": "trainer_x",
                                          "horse_id": h, **row} for h, row in cases.items()]])
    enrolled = _motor(db, lambda m: trainer_authority._enrolled(m, BARN, "trainer_x"))
    assert enrolled == {"h-acc", "h-end", "h-today"}                  # each kind lands where trainer_authority says
    for horse in cases:
        assert _motor(db, lambda m: contact_blocks._enrolled_horses(m, BARN, "trainer_x", [horse])) == (
            [horse] if horse in enrolled else []), horse
    rest = sorted(set(cases) - enrolled)
    assert _motor(db, lambda m: contact_blocks._enrolled_horses(m, BARN, "trainer_x", rest)) == []
    for horse in sorted(enrolled):                                  # first, middle and last among the others
        assert _motor(db, lambda m: contact_blocks._enrolled_horses(m, BARN, "trainer_x", sorted([*rest, horse]))) == [
            horse], horse


def test_an_enrollment_with_a_listed_state_gives_no_ground(isolated_app_database, switched_on):
    """A state stored as a list would match the query's equality; it is not an accepted enrollment."""
    db = _seed(isolated_app_database)
    db.training_enrollments.insert_one(with_request_id({
        "id": "te-list", "barn_id": BARN, "trainer_user_id": "trainer_x", "horse_id": "h1", "state": ["accepted"],
        "effective_from": "2026-01-01", "effective_to": None}))
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_an_enrollment_on_a_horse_sold_since_it_was_read_gives_no_ground(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.training_enrollments.insert_one(with_request_id({
        "id": "te-h1", "barn_id": BARN, "trainer_user_id": "trainer_x", "horse_id": "h1", "state": "accepted",
        "effective_from": "2026-01-01", "effective_to": None}))
    read_first = db.horses.find_one({"id": "h1"}, {"_id": 0})
    assert _motor(db, lambda m: contact_blocks._assigned(m, BARN, "trainer_x", "owner_o", [read_first])) is True
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "groom_g"}})
    assert _motor(db, lambda m: contact_blocks._assigned(m, BARN, "trainer_x", "owner_o", [read_first])) is False


def test_a_horse_row_with_a_listed_id_never_stops_a_grant_being_judged(isolated_app_database, switched_on):
    """A horse row whose id is a list matches the re-read's $in; it is skipped, and the real h1 is judged."""
    db = _seed(isolated_app_database)
    db.horses.insert_one({"id": ["h1"], "barn_id": BARN, "name": "Shadow", "owner_id": "owner_o"})
    db.trainer_horse_grants.insert_one({"id": "thg-r8", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x",
                                        "kind": "care_changes", "active": True, "granted_by_user_id": "owner_o"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True


@pytest.mark.parametrize("over", [{"trainer_user_id": ["trainer_x", "trainer_t"]}, {"barn_id": [BARN, "barn_other"]},
                                  {"effective_from": ["2026-01-01"]}, {"effective_to": [None]},
                                  {"effective_to": ["2099-01-01"]}, {"state": "ended", "ended_from_state": ["accepted"]}],
                         ids=["trainer-list", "barn-list", "from-list", "to-none-list", "to-list", "ended-from-list"])
def test_an_enrollment_with_a_listed_field_gives_no_ground(isolated_app_database, switched_on, over):
    """Each of these would match the query's equality or range; as stored, none is an enrollment covering today."""
    db = _seed(isolated_app_database)
    db.training_enrollments.insert_one(with_request_id({
        "id": "te-l", "barn_id": BARN, "trainer_user_id": "trainer_x", "horse_id": "h1", "state": "accepted",
        "effective_from": "2026-01-01", "effective_to": None, **over}))
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_a_lessee_blocker_with_a_listed_horse_row_still_gets_an_answer(isolated_app_database, switched_on):
    """leasee_grants raises on a horse row whose id is a list. The check answers instead (the leases give no ground),
    since an error would tell the sender a block exists."""
    db = _seed(isolated_app_database)
    db.horses.insert_one({"id": "h2", "barn_id": BARN, "name": "Blaze", "owner_id": "groom_g", "lessee_user_ids": ["owner_o"]})
    db.horses.insert_one({"id": ["h2"], "barn_id": BARN, "name": "Shadow", "owner_id": "groom_g",
                          "lessee_user_ids": ["owner_o"]})
    db.horse_access_grants.insert_one({"id": "lease-r8", "barn_id": BARN, "horse_id": "h2", "grant_type": "lessee",
                                       "grantee_user_id": "owner_o", "status": "active"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False


def test_the_horse_records_trainer_is_judged_on_the_horse_as_it_is_now(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    db.horses.update_one({"id": "h1"}, {"$set": {"trainer_id": "trainer_x"}})
    read_first = db.horses.find_one({"id": "h1"}, {"_id": 0})
    assert _motor(db, lambda m: contact_blocks._assigned(m, BARN, "trainer_x", "owner_o", [read_first])) is True
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "groom_g"}})
    assert _motor(db, lambda m: contact_blocks._assigned(m, BARN, "trainer_x", "owner_o", [read_first])) is False


def test_horses_retrained_since_they_were_read_cost_no_extra_reads(isolated_app_database, switched_on):
    """Horses that named this trainer when read, and name another now, give no ground and add no per-horse reads."""
    db = _seed(isolated_app_database)

    def counted(n):
        db.horses.delete_many({"id": {"$regex": "^h-r"}})
        db.horses.insert_many([{"id": f"h-r{i:03d}", "barn_id": BARN, "name": f"R{i}", "owner_id": "owner_o",
                                "trainer_id": "trainer_x"} for i in range(n)])
        read_first = list(db.horses.find({"id": {"$regex": "^h-r"}}, {"_id": 0}))
        db.horses.update_many({"id": {"$regex": "^h-r"}}, {"$set": {"trainer_id": "trainer_t"}})
        reads = _reads(db, lambda m: contact_blocks._assigned(m, BARN, "trainer_x", "owner_o", read_first))
        assert _motor(db, lambda m: contact_blocks._assigned(m, BARN, "trainer_x", "owner_o", read_first)) is False
        return reads
    assert counted(2) == counted(50)


def test_a_lease_the_check_cannot_read_gives_no_ground_for_any_of_the_blockers_leases(isolated_app_database, switched_on):
    """leasee_grants.leased_horse_ids raises on any malformed horse or lease row of the person's, in any barn. The check
    answers instead, and none of their leases gives ground (fail closed), even a well-formed one: recorded for the
    lead, since a per-row rule would mean changing or copying that shared helper."""
    db = _seed(isolated_app_database)
    db.horses.insert_one({"id": "h2", "barn_id": BARN, "name": "Blaze", "owner_id": "groom_g", "lessee_user_ids": ["owner_o"],
                          "trainer_id": "trainer_x"})
    db.horse_access_grants.insert_one({"id": "lease-r8", "barn_id": BARN, "horse_id": "h2", "grant_type": "lessee",
                                       "grantee_user_id": "owner_o", "status": "active"})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is True                    # the lease protects h2's trainer
    db.horses.insert_one({"id": ["hx"], "barn_id": "barn_other", "name": "Junk", "lessee_user_ids": ["owner_o"]})
    assert _allowed(db, "trainer_x", "owner_o") is False                   # one unreadable row: no lease ground, no error


@pytest.mark.parametrize("horse", [
    {"id": "h3", "barn_id": BARN, "name": "Ash", "owner_id": "owner_o", "archived_at": "2026-11-01T00:00:00Z"},
    {"id": "h4", "barn_id": OTHER_BARN, "name": "Elm", "owner_id": "owner_o"}], ids=["archived", "other-barn"])
def test_an_agreement_for_an_archived_or_other_barns_horse_gives_no_ground(isolated_app_database, switched_on, horse):
    """An agreement whose beneficiary is the blocker's horse counts only for a live horse in this barn; billing's own
    beneficiary check doesn't look at archived_at. (The other-barn case is stopped twice, by the blocker's horses
    being read in this barn and by billing's barn-scoped beneficiary read, so it fails only if both go.)"""
    db = _seed(isolated_app_database)
    db.horses.insert_one(dict(horse))
    _agreement(db, payer="groom_g", beneficiary={"kind": "horse", "id": horse["id"]})
    _block(db, "owner_o", "trainer_x")
    assert _allowed(db, "trainer_x", "owner_o") is False
    db.horses.update_one({"id": horse["id"]}, {"$set": {"barn_id": BARN}, "$unset": {"archived_at": ""}})
    assert _allowed(db, "trainer_x", "owner_o") is True                    # the same agreement, on a live horse here

