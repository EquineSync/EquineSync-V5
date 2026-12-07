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
    assert list(db.contact_blocks.find({}, {"_id": 0, "reason": 1})) == [{}]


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
    _agreement(db)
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
        "names-someone-else": {"versions.0.payer_user_id": "groom_g", "versions.0.accepted_by": "groom_g"},
    }.get(case)
    if change:
        db.trainer_billing_agreements.update_one({"id": "tba-r8"}, {"$set": change})
    if case == "program-closed":
        db.trainer_billing_programs.update_one({"id": "prog-r8"}, {"$set": {"status": "archived"}})
    if case == "names-someone-else":
        db.users.update_one({"id": "groom_g"}, {"$set": {"minor_status": "adult"}})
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
    db.training_enrollments.insert_one({"id": "ten-r8", "barn_id": BARN, "horse_id": "h1", "program_id": "prog-t",
                                        "trainer_user_id": "trainer_x", "state": "accepted", "live_key": "live",
                                        "effective_from": "2026-01-01", "effective_to": None, "version": 1})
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
    db.training_secondary_grants.insert_one({
        "id": "tsg-r8", "barn_id": BARN, "horse_id": "h1", "trainer_user_id": "trainer_x", "kind": "specialty",
        "label": "Driving", "session_limit": 2, "sessions_used": 0, "recurring": None, "period_used": {},
        "date_from": "2026-01-01", "date_to": None, "granted_as": "owner", "granted_by_user_id": "owner_o",
        "state": "active"})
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
        bodies = [m["body"] for m in await db.broadcast_thread_messages.find({}).to_list(20)]
        assert "Hello" not in bodies and "One more thing" not in bodies
    on_mongo(scenario)


def test_a_group_messages_custom_audience_leaves_out_the_blocker(client, isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "trainer_x")
    r = client.post("/api/feature-modules/group-messaging/records", headers=_headers("trainer_x", "trainer"), json={
        "data": {"subject": "Show day", "body": "Trailer at 6", "audience": "custom",
                 "recipient_user_ids": ["owner_o", "groom_g"], "status": "draft"}})
    assert r.status_code in (200, 201), r.text
    row = db.group_messages.find_one({}, {"_id": 0})
    assert row["data"]["recipient_user_ids"] == ["groom_g"]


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
