"""FF-04-R008: a coach conversation with a rider includes the guardian.

The recipient classifier treated a user row with no minor status or birthdate,
and no profile or rider row naming it, as an adult. Invited riders are exactly
that (invite acceptance recorded no age), so a trainer could message a rider
of unknown age directly. A rider account with no age anywhere is now unknown
age (guardian-only, held with no guardian), the profile ``issue_login`` links
through ``linked_user_id`` is read, and a rider invitation is accepted only
with a date of birth that passes the same gate as rider sign-up.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_minor_messaging_rules import _db, _messages_client, _quiet_audit, TRAINER, mc  # noqa: E402,F401


def _resolve(db, *ids):
    return {r["user_id"]: r for r in asyncio.run(mc.resolve_minor_recipients(db, barn_id="barn-1", user_ids=list(ids)))}


def test_an_invited_rider_with_no_age_anywhere_is_guardian_only_not_an_adult():
    db = _db()
    db.users.rows.append({"id": "invited-rider", "role": "rider", "barn_id": "barn-1", "email": "r@x.test"})
    found = _resolve(db, "invited-rider")["invited-rider"]
    assert (found["minor_status"], found["rule"], found["guardian_user_ids"]) == ("unknown", "guardian_only", [])


def test_a_staff_or_owner_account_with_a_rider_membership_elsewhere_is_not_held():
    # The account keeps its role when invited as a rider into a second barn, is
    # never asked for an age there, and so is not made unknown age by it.
    db = _db()
    db.users.rows += [{"id": "trainer-x", "role": "trainer", "barn_id": "barn-1"},
                      {"id": "owner-y", "role": "horse_owner", "barn_id": "barn-1"}]
    db.account_memberships.rows += [
        {"id": "m1", "user_id": "trainer-x", "barn_id": "barn-2", "role": "rider", "membership_status": "active"},
        {"id": "m3", "user_id": "owner-y", "barn_id": "barn-2", "role": "rider", "membership_status": "active"}]
    assert _resolve(db, "trainer-x", "owner-y") == {}


def test_an_ended_rider_membership_does_not_make_an_account_a_rider():
    db = _db()
    db.users.rows.append({"id": "ex-rider", "role": "horse_owner", "barn_id": "barn-1"})
    db.account_memberships.rows.append({"id": "m2", "user_id": "ex-rider", "barn_id": "barn-1",
                                        "role": "rider", "membership_status": "ended"})
    assert _resolve(db, "ex-rider") == {}


def test_staff_and_owners_with_no_age_are_still_adults_by_the_account_rule():
    db = _db()
    db.users.rows += [{"id": "owner-x", "role": "horse_owner", "barn_id": "barn-1"},
                      {"id": "groom-x", "role": "groom", "barn_id": "barn-1"}]
    assert _resolve(db, "owner-x", "groom-x", "trainer-1") == {}


def test_a_rider_with_their_own_recorded_age_is_classified_by_it():
    db = _db()
    db.users.rows += [{"id": "adult-rider", "role": "rider", "barn_id": "barn-1", "minor_status": "adult"},
                      {"id": "dated-rider", "role": "rider", "barn_id": "barn-1", "birthdate": "1985-02-03"}]
    assert _resolve(db, "adult-rider", "dated-rider") == {}


def test_the_profile_issue_login_links_is_read_for_a_rider_with_no_age_of_their_own():
    db = _db()
    db.users.rows.append({"id": "linked-rider", "role": "rider", "barn_id": "barn-1"})
    db.student_profiles.rows.append({"id": "sp-linked", "barn_id": "barn-1", "linked_user_id": "linked-rider",
                                     "minor_status": "adult"})
    assert _resolve(db, "linked-rider") == {}
    db.student_profiles.rows[-1]["minor_status"] = "minor_13_to_17"
    db.guardian_links.rows.append({"id": "gl-l", "barn_id": "barn-1", "student_profile_id": "sp-linked",
                                   "guardian_user_id": "gran-1", "status": "active",
                                   "authority_scopes": ["COMMUNICATION"], "version": 1})
    found = _resolve(db, "linked-rider")["linked-rider"]
    assert (found["rule"], found["guardian_user_ids"]) == ("guardian_copy", ["gran-1"])


def test_the_users_own_student_profile_id_is_read_when_the_account_has_no_age():
    db = _db()
    db.users.rows.append({"id": "pointed-rider", "role": "rider", "barn_id": "barn-1", "student_profile_id": "sp-kid"})
    found = _resolve(db, "pointed-rider")["pointed-rider"]
    assert (found["rule"], found["student_profile_id"]) == ("guardian_only", "sp-kid")


def test_a_self_recorded_adult_age_never_hides_a_minor_the_barn_recorded():
    db = _db()
    db.users.rows.append({"id": "launder-1", "role": "rider", "barn_id": "barn-1", "birthdate": "1990-01-01",
                          "minor_status": "adult"})
    db.student_profiles.rows.append({"id": "sp-launder", "barn_id": "barn-1", "linked_user_id": "launder-1",
                                     "minor_status": "minor_13_to_17"})
    found = _resolve(db, "launder-1")["launder-1"]
    assert (found["minor_status"], found["rule"], found["student_profile_id"]) == ("minor_13_to_17", "guardian_copy", "sp-launder")
    db.student_profiles.rows.pop()
    db.riders.rows.append({"id": "rr-1", "barn_id": "barn-1", "user_id": "launder-1", "minor_status": "under_13"})
    assert _resolve(db, "launder-1")["launder-1"]["rule"] == "guardian_only"


def test_an_adult_record_beside_an_adult_account_stays_direct():
    db = _db()
    db.users.rows.append({"id": "both-adult", "role": "rider", "barn_id": "barn-1", "minor_status": "adult"})
    db.riders.rows.append({"id": "rr-2", "barn_id": "barn-1", "user_id": "both-adult", "minor_status": "adult"})
    assert _resolve(db, "both-adult") == {}


def test_a_trainer_cannot_message_an_invited_rider_of_unknown_age_directly(_quiet_audit):
    db = _db()
    db.users.rows.append({"id": "invited-rider", "role": "rider", "barn_id": "barn-1", "full_name": "Rae"})
    r = _messages_client(db, TRAINER).post("/api/messages", json={
        "to_user_id": "invited-rider", "subject": "Lesson", "body": "See you Saturday",
        "participant_user_ids": ["invited-rider"],
    })
    if r.status_code == 200:  # delivered only with the rider held off it
        row = db.messages.rows[0]
        assert row["recipient_rule"] == "guardian_only"
        assert "invited-rider" not in row["participant_user_ids"] and row["to_user_id"] != "invited-rider"
        assert row["minor_recipient_policy"]["held_from_user_ids"] == ["invited-rider"]
    else:
        assert r.status_code in (403, 409, 422) and db.messages.rows == []


def test_the_same_trainer_message_reaches_the_rider_once_an_adult_age_is_recorded(_quiet_audit):
    db = _db()
    db.users.rows.append({"id": "invited-rider", "role": "rider", "barn_id": "barn-1", "birthdate": "1990-01-02"})
    r = _messages_client(db, TRAINER).post("/api/messages", json={
        "to_user_id": "invited-rider", "subject": "Lesson", "body": "See you Saturday",
        "participant_user_ids": ["invited-rider"],
    })
    assert r.status_code == 200, r.text
    assert db.messages.rows[0]["to_user_id"] == "invited-rider" and "recipient_rule" not in db.messages.rows[0]


# ---------------------------------------------------------------------------
# The rider records their own date of birth once (founder, 31 Oct 2026)
# ---------------------------------------------------------------------------

def _rider(db, **extra):
    import uuid
    from core.auth import create_token, hash_pwd
    uid = f"u_{uuid.uuid4().hex[:10]}"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": "Rae", "role": "rider",
                         "barn_id": "barn-r008", "password_hash": hash_pwd("securepass1"), "email_verified": True, **extra})
    return uid, {"Authorization": f"Bearer {create_token(uid, extra.get('role', 'rider'), 'barn-r008')}"}


def test_me_flags_a_rider_with_no_age_and_not_one_with_an_age(client, isolated_app_database):
    db = isolated_app_database
    _, no_age = _rider(db)
    _, dated = _rider(db, birthdate="1990-01-02", minor_status="adult")
    assert client.get("/api/auth/me", headers=no_age).json().get("needs_birthdate") is True
    assert "needs_birthdate" not in client.get("/api/auth/me", headers=dated).json()


def test_an_adult_rider_records_a_birthdate_once_and_is_then_reached_directly(client, isolated_app_database):
    db = isolated_app_database
    uid, headers = _rider(db)
    saved = client.post("/api/me/birthdate", headers=headers, json={"birthdate": "1991-04-05"})
    assert saved.status_code == 200 and saved.json()["minor_status"] == "adult", saved.text
    assert {k: db.users.find_one({"id": uid})[k] for k in ("birthdate", "minor_status")} == {
        "birthdate": "1991-04-05", "minor_status": "adult"}
    again = client.post("/api/me/birthdate", headers=headers, json={"birthdate": "2015-01-01"})
    assert again.status_code == 409
    assert db.users.find_one({"id": uid})["birthdate"] == "1991-04-05"
    assert "needs_birthdate" not in client.get("/api/auth/me", headers=headers).json()
    assert asyncio.run(mc.resolve_minor_recipients(db_async(db), barn_id="barn-r008", user_ids=[uid])) == []


def test_a_minor_birthdate_is_recorded_and_keeps_the_rider_guardian_only(client, isolated_app_database):
    from datetime import date
    db = isolated_app_database
    uid, headers = _rider(db)
    teen = date.today().replace(year=date.today().year - 15, day=1).isoformat()
    saved = client.post("/api/me/birthdate", headers=headers, json={"birthdate": teen})
    assert saved.status_code == 200 and saved.json()["minor_status"] == "minor_13_to_17"
    found = asyncio.run(mc.resolve_minor_recipients(db_async(db), barn_id="barn-r008", user_ids=[uid]))
    assert [f["rule"] for f in found] == ["guardian_copy"]


def test_only_a_rider_with_no_age_may_use_it_and_a_bad_date_is_refused(client, isolated_app_database):
    db = isolated_app_database
    _, owner = _rider(db, role="horse_owner")
    assert client.post("/api/me/birthdate", headers=owner, json={"birthdate": "1990-01-01"}).status_code == 409
    uid, headers = _rider(db)
    assert client.post("/api/me/birthdate", headers=headers, json={"birthdate": "soon"}).status_code == 422
    assert "birthdate" not in db.users.find_one({"id": uid})


def db_async(sync_db):
    """The resolver is async; read the same test database through Motor."""
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    return AsyncIOMotorClient(os.environ["MONGO_URL"])[sync_db.name]


def test_a_rider_the_barn_already_records_cannot_set_their_own_age(client, isolated_app_database):
    db = isolated_app_database
    uid, headers = _rider(db)
    db.student_profiles.insert_one({"id": f"sp-{uid}", "barn_id": "barn-r008", "linked_user_id": uid,
                                    "minor_status": "minor_13_to_17"})
    refused = client.post("/api/me/birthdate", headers=headers, json={"birthdate": "1990-01-01"})
    assert refused.status_code == 409
    assert "birthdate" not in db.users.find_one({"id": uid})


def test_an_under_13_date_is_recorded_and_leaves_the_account_guardian_only(client, isolated_app_database):
    from datetime import date
    db = isolated_app_database
    uid, headers = _rider(db)
    child = date.today().replace(year=date.today().year - 10, day=1).isoformat()
    saved = client.post("/api/me/birthdate", headers=headers, json={"birthdate": child})
    assert saved.status_code == 200 and saved.json()["minor_status"] == "under_13"
    found = asyncio.run(mc.resolve_minor_recipients(db_async(db), barn_id="barn-r008", user_ids=[uid]))
    assert [(f["rule"], f["guardian_user_ids"]) for f in found] == [("guardian_only", [])]
