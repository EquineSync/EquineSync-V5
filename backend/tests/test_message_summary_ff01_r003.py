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
    """A barn manager who is also a minor rider's guardian: a message to the minor names them as guardian."""
    me = _person(db, "guardian1", "barn_manager")
    db.messages.insert_one(_msg("to_minor", "2026-11-23T10:00:00+00:00", to_user_id="minor1",
                                guardian_user_ids=["guardian1"]))
    body = _summary(client, me)
    assert body["count"] == 1 and body["latest"][0]["id"] == "to_minor"


def test_it_is_never_wider_than_get_messages_its_newest_500(client, db):
    """GET /messages lists the newest 500 this viewer may see (core.helpers.list_collection); a message older than those
    cannot be acknowledged from Messages, so it is never counted or shown."""
    me = _person(db, "mgr", "barn_manager")
    db.messages.insert_one(_msg("old_to_me", "2026-01-01T00:00:00+00:00", to_user_id="mgr"))
    db.messages.insert_many([_msg(f"n{n:03d}", f"2026-11-23T10:{n // 60:02d}:{n % 60:02d}+00:00", to_user_id="trainer1")
                             for n in range(500)])
    listed = client.get("/api/messages", headers=me).json()
    assert "old_to_me" not in {row["id"] for row in listed}           # the inbox's own bound
    assert _summary(client, me)["count"] == 0


def test_the_500_are_exactly_get_messages_own_the_500th_counts_and_the_501st_does_not(client, db):
    me = _person(db, "mgr", "barn_manager")
    db.messages.insert_many([_msg(f"n{n:03d}", f"2026-11-23T10:{n // 60:02d}:{n % 60:02d}+00:00", to_user_id="trainer1")
                             for n in range(499)])
    db.messages.insert_many([_msg("at_500", "2026-11-22T00:00:00+00:00", to_user_id="mgr"),
                             _msg("at_501", "2026-11-21T00:00:00+00:00", to_user_id="mgr")])
    listed = {row["id"] for row in client.get("/api/messages", headers=me).json()}
    assert "at_500" in listed and "at_501" not in listed
    body = _summary(client, me)
    assert body["count"] == 1 and [row["id"] for row in body["latest"]] == ["at_500"]


def test_a_staff_reader_who_is_not_management_reads_within_their_own_visibility(client, db):
    """A trainer sees only what names them, their role, or the barn's notices; messages to a groom fill the barn's newest
    500 but not the trainer's, so an older message to the trainer is still within their inbox and counted."""
    me = _person(db, "trainer1", "trainer")
    db.messages.insert_one(_msg("old_to_trainer", "2026-01-01T00:00:00+00:00", to_user_id="trainer1"))
    db.messages.insert_many([_msg(f"g{n:03d}", f"2026-11-23T10:{n // 60:02d}:{n % 60:02d}+00:00", to_user_id="groom1")
                             for n in range(500)])
    assert _summary(client, me)["count"] == 1


def test_a_minor_staff_reader_reads_only_what_names_them(client, db, monkeypatch):
    """with_minor_reader first (founder C47, while COMMS_FEATURES=minor_sender_policy is on, as on GET /messages): a minor
    reads no barn-wide notice, so 500 newer notices never push an older message to them out of their inbox."""
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    db.users.insert_one({"id": "minor_ws", "email": "minor_ws@example.test", "full_name": "Minor", "role": "working_student",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "minor", "birthdate": "2012-05-01"})
    me = {"Authorization": f"Bearer {create_token('minor_ws', 'working_student', BARN)}"}
    db.messages.insert_one(_msg("old_to_minor", "2026-01-01T00:00:00+00:00", to_user_id="minor_ws"))
    db.messages.insert_many([_msg(f"notice{n:03d}", f"2026-11-23T10:{n // 60:02d}:{n % 60:02d}+00:00") for n in range(500)])
    assert _summary(client, me)["count"] == 1


def test_a_message_with_no_subject_says_message_and_the_answer_is_never_cached(client, db):
    me = _person(db, "mgr", "barn_manager")
    db.messages.insert_one({**_msg("bare", "2026-11-23T10:00:00+00:00", to_user_id="mgr"), "subject": ""})
    response = client.get("/api/messages/unread-summary", headers=me)
    assert response.json()["latest"][0]["subject"] == "Message"
    assert response.headers["cache-control"] == "no-store"
    assert "X-Active-Barn" in response.headers["vary"]


@pytest.mark.parametrize("role", ["horse_owner", "parent", "rider", "veterinarian", "service_provider"])
def test_only_barn_staff_read_it(client, db, role):
    """Families read Messages through /messages/inbox and its own acknowledgment rules, so this count is for barn staff
    (the operating center's readers), and a 403 hides the card."""
    response = client.get("/api/messages/unread-summary", headers=_person(db, f"x_{role}", role))
    assert response.status_code == 403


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
