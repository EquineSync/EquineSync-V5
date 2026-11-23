"""FF-01-R003 (R003-3): GET /messages/unread-summary, the operating center's scoped communication.

The lead (23 Nov 2026), SQ3: this person's messages in the active barn not yet acknowledged, with the latest 3 subjects
and an as-of. "The only read state the app has is acknowledgment", so the count is of messages *to you not yet
acknowledged*. One fence: GET /messages' own visibility for this viewer (barn_scope.message_visibility_clause, after
minor_communication.with_minor_reader) AND naming this person (to_user_id, a participant, or the guardian of a named
minor), not sent by them, not acknowledged by them in its current wording (provider_messaging.acknowledged_current). It
never counts or shows a subject GET /messages would not show this viewer; management gets its own count, never the
barn's.
"""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN, OTHER = "ff01r003m_barn", "ff01r003m_other"


def _person(db, uid, role, barn=BARN):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": barn,
                         "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}


def _msg(mid, created, subject=None, **fields):
    return {"id": mid, "barn_id": BARN, "subject": subject or f"Subject {mid}", "body": "Body", "from_user_id": "sender",
            "created_at": created, "read_by": [], **fields}


def _summary(client, headers):
    response = client.get("/api/messages/unread-summary", headers=headers)
    assert response.status_code == 200, response.text[:300]
    return response.json()


@pytest.fixture
def db(isolated_app_database):
    isolated_app_database.barns.insert_many([{"id": BARN, "name": "Ff Msg", "status": "active"},
                                             {"id": OTHER, "name": "Ff Other", "status": "active"}])
    return isolated_app_database


def test_only_messages_naming_me_and_not_yet_acknowledged_by_me_are_counted(client, db):
    me = _person(db, "mgr", "barn_manager")
    db.messages.insert_many([
        _msg("to_me", "2026-11-23T10:00:00+00:00", to_user_id="mgr"),
        _msg("thread", "2026-11-23T11:00:00+00:00", participant_user_ids=["mgr", "sender"]),
        _msg("acked", "2026-11-23T12:00:00+00:00", to_user_id="mgr", read_by=[{"user_id": "mgr", "version": 1}]),
        _msg("mine", "2026-11-23T13:00:00+00:00", from_user_id="mgr", to_user_id="mgr"),
        _msg("to_someone", "2026-11-23T14:00:00+00:00", to_user_id="groom1"),
        _msg("barn_notice", "2026-11-23T15:00:00+00:00"),
        _msg("role_notice", "2026-11-23T16:00:00+00:00", to_role="barn_manager"),
        {**_msg("elsewhere", "2026-11-23T17:00:00+00:00", to_user_id="mgr"), "barn_id": OTHER},
    ])
    body = _summary(client, me)
    assert body["count"] == 2
    assert [row["id"] for row in body["latest"]] == ["thread", "to_me"]       # newest first
    assert body["as_of"]


def test_a_managers_count_is_only_their_own_never_the_barns(client, db):
    """Management reads the barn's whole inbox on GET /messages; the summary still counts only what names them."""
    me = _person(db, "owner1", "barn_owner")
    db.messages.insert_many([_msg(f"other{n}", f"2026-11-23T1{n}:00:00+00:00", to_user_id="trainer1") for n in range(4)])
    db.messages.insert_one(_msg("mine", "2026-11-23T09:00:00+00:00", to_user_id="owner1"))
    assert _summary(client, me)["count"] == 1


def test_an_acknowledgment_of_an_earlier_wording_does_not_count_for_a_corrected_message(client, db):
    me = _person(db, "mgr", "barn_manager")
    db.messages.insert_one(_msg("corrected", "2026-11-23T10:00:00+00:00", to_user_id="mgr", correction_version=2,
                                read_by=[{"user_id": "mgr", "version": 1}]))
    assert _summary(client, me)["count"] == 1


def test_a_guardian_sees_a_message_to_their_minor(client, db):
    me = _person(db, "guardian1", "parent")
    db.messages.insert_one(_msg("to_minor", "2026-11-23T10:00:00+00:00", to_user_id="minor1",
                                guardian_user_ids=["guardian1"]))
    body = _summary(client, me)
    assert body["count"] == 1 and body["latest"][0]["id"] == "to_minor"


def test_only_the_latest_three_subjects_are_given_and_no_body(client, db):
    me = _person(db, "mgr", "barn_manager")
    db.messages.insert_many([_msg(f"m{n}", f"2026-11-23T1{n}:00:00+00:00", to_user_id="mgr") for n in range(5)])
    body = _summary(client, me)
    assert body["count"] == 5
    assert [row["id"] for row in body["latest"]] == ["m4", "m3", "m2"]
    assert all(set(row) == {"id", "subject", "created_at"} for row in body["latest"])
    assert "Body" not in str(body)


def test_nothing_to_me_is_a_zero_with_its_as_of(client, db):
    body = _summary(client, _person(db, "mgr", "barn_manager"))
    assert (body["count"], body["latest"]) == (0, [])
    assert body["as_of"]
