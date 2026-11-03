"""A minor listed in a message's guardian_user_ids (lead, 3 Nov 2026).

That list comes from the sender's client. On main the recipient rules read only
participant_user_ids and to_user_id, so a minor placed there was stored as a
guardian copy and read the message: an under-13 reached directly, a 13 to 17
with no guardian copied. compose_message now moves such a minor to the
participants before every gate, so the same gates, refusals and rule apply as to
a minor named directly. Fake DB (the KYC harness), no Mongo, no network.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")
BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_minor_messaging_rules import TRAINER, _db, _messages_client  # noqa: E402

from core import minor_communication as mc  # noqa: E402


def _send(db, **body):
    return _messages_client(db, TRAINER).post("/api/messages", json={"subject": "Pickup", "body": "Collect at 5",
                                                                     "visibility": "staff_only", **body})


def test_an_under_13_listed_as_a_guardian_is_held_like_one_named_directly():
    db = _db()
    r = _send(db, to_user_id="mom-1", participant_user_ids=["mom-1", "dad-1"], guardian_user_ids=["kid-1"],
              student_profile_id="sp-kid")
    assert r.status_code == 200, r.text
    row = db.messages.rows[-1]
    assert "kid-1" not in (row.get("guardian_user_ids") or []) and "kid-1" not in row["participant_user_ids"]
    assert row["to_user_id"] == "mom-1"
    assert "kid-1" in row["minor_recipient_policy"]["held_from_user_ids"]


def test_a_teen_listed_as_a_guardian_is_a_recipient_with_their_guardian_copied():
    db = _db()
    r = _send(db, to_user_id="aunt-1", participant_user_ids=["aunt-1"], guardian_user_ids=["teen-1"],
              student_profile_id="sp-teen")
    assert r.status_code == 200, r.text
    row = db.messages.rows[-1]
    assert "teen-1" in row["participant_user_ids"] and "teen-1" not in (row.get("guardian_user_ids") or [])
    assert "aunt-1" in row["guardian_user_ids"] or "aunt-1" in row["participant_user_ids"]


def test_a_minor_listed_as_a_guardian_without_their_own_guardian_is_refused_like_one_named_directly():
    named = _send(_db(), to_user_id="teen-1", participant_user_ids=["teen-1"], student_profile_id="sp-teen")
    db = _db()
    listed = _send(db, to_user_id="trainer-1", participant_user_ids=[], guardian_user_ids=["teen-1"],
                   student_profile_id="sp-teen")
    assert named.status_code == listed.status_code == 403, (named.text, listed.text)
    assert named.json()["detail"]["code"] == listed.json()["detail"]["code"]
    assert db.messages.rows == []


def test_an_adult_guardian_list_is_left_as_it_is():
    db = _db()
    r = _send(db, to_user_id="kid-1", participant_user_ids=["kid-1", "mom-1"], guardian_user_ids=["mom-1", "dad-1"],
              student_profile_id="sp-kid")
    assert r.status_code == 200, r.text
    row = db.messages.rows[-1]
    assert set(row["guardian_user_ids"]) >= {"mom-1", "dad-1"} and "kid-1" not in row["participant_user_ids"]


@pytest.mark.parametrize("listed,expected_guardians,expected_participants", [
    (["mom-1", "kid-1"], ["mom-1"], ["mom-1", "kid-1"]),
    (["teen-1"], [], ["mom-1", "teen-1"]),
    (["grown-1"], ["grown-1"], ["mom-1"]),                       # an adult student's account stays where it was
    (["trainer-1", "kid-1"], ["trainer-1"], ["mom-1", "kid-1"]),
])
def test_the_move_itself(listed, expected_guardians, expected_participants):
    import asyncio
    out = asyncio.run(mc.route_minors_named_as_guardians(
        _db(), actor_user=TRAINER, message={"participant_user_ids": ["mom-1"], "guardian_user_ids": listed}))
    assert out["guardian_user_ids"] == expected_guardians and out["participant_user_ids"] == expected_participants


def test_a_minor_sender_listing_themselves_is_only_dropped():
    import asyncio
    teen = {"id": "teen-1", "role": "rider", "barn_id": "barn-1"}
    out = asyncio.run(mc.route_minors_named_as_guardians(
        _db(), actor_user=teen, message={"participant_user_ids": ["trainer-1"], "guardian_user_ids": ["teen-1", "aunt-1"]}))
    assert out["guardian_user_ids"] == ["aunt-1"] and out["participant_user_ids"] == ["trainer-1"]




def test_the_move_also_covers_a_minor_mains_guardian_gates_cannot_see():
    """Review: a rider account with no age anywhere (no profile, no rider row) is unknown age, so guardian-only
    (FF-04-R008), but no guardian gate sees it. On main it was stored as a guardian copy and read the message;
    moved to the participants, the rule holds it and the message reaches only the person addressed."""
    db = _db()
    db.users.rows.append({"id": "norec-1", "role": "rider", "barn_id": "barn-1", "full_name": "No record", "account_status": "active"})
    r = _send(db, to_user_id="admin-1", participant_user_ids=["admin-1"], guardian_user_ids=["norec-1"])
    assert r.status_code == 200, r.text
    row = db.messages.rows[-1]
    assert "norec-1" not in (row.get("guardian_user_ids") or []) and "norec-1" not in row["participant_user_ids"]
    assert row["to_user_id"] == "admin-1" and "norec-1" in row["minor_recipient_policy"]["held_from_user_ids"]
