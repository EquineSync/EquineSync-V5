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
