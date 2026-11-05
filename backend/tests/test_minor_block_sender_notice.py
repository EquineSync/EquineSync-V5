"""FD-2026-09-20-27: a message refused on minor-safety grounds tells the
sender why and what resolves it, on the 403 and in their inbox. The refusal
itself is unchanged (F-19-5 kept: one unknown-age guardian link blocks every
message that includes that guardian).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")
BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_minor_messaging_rules import TRAINER, _db, _messages_client  # noqa: E402
from core import minor_block_notice as bn  # noqa: E402

AUNT = {"id": "aunt-1", "role": "parent", "barn_id": "barn-1", "full_name": "Aunt"}
TEEN_MESSAGE = {
    "to_user_id": "teen-1", "subject": "Show entry secret", "body": "Entries close Friday, private",
    "participant_user_ids": ["teen-1", "aunt-1"], "guardian_user_ids": ["aunt-1"], "student_profile_id": "sp-teen",
}


def _aunt_also_guards_an_unknown_age_student(db):
    db.student_profiles.rows = [
        {**r, "display_name": "Pilot Minor unknown age"} if r["id"] == "sp-mystery" else r for r in db.student_profiles.rows]
    db.guardian_links.rows.append({"id": "gl-6", "barn_id": "barn-1", "student_profile_id": "sp-mystery",
                                   "guardian_user_id": "aunt-1", "status": "active",
                                   "authority_scopes": ["COMMUNICATION"], "version": 1})
    return db


def _keys(value):
    if isinstance(value, dict):
        for key, inner in value.items():
            yield str(key)
            yield from _keys(inner)
    elif isinstance(value, (list, tuple)):
        for inner in value:
            yield from _keys(inner)


def _leaves(value, key=""):
    if isinstance(value, dict):
        return [leaf for k, inner in value.items() for leaf in _leaves(inner, str(k))]
    if isinstance(value, (list, tuple)):
        return [leaf for inner in value for leaf in _leaves(inner, key)]
    return [(key, value)]


def _rendered_text(value, key=""):
    """Every string a person reads. Identifiers and timestamps are not text,
    and their random digits (a uuid, microseconds) may contain any short run."""
    if isinstance(value, dict):
        for k, inner in value.items():
            yield from _rendered_text(inner, str(k))
    elif isinstance(value, (list, tuple)):
        for inner in value:
            yield from _rendered_text(inner, key)
    elif isinstance(value, str) and key != "id" and not key.endswith(("_id", "_at")):
        yield value


def test_staff_sender_is_told_which_student_has_no_birthdate_and_how_to_fix_it(monkeypatch):
    from types import SimpleNamespace
    ids = iter(f"00000000-0000-4000-8000-{n:012d}" for n in range(1, 100))
    monkeypatch.setattr(bn, "uuid", SimpleNamespace(uuid4=lambda: next(ids)))  # fixed ids: no flake on an id
    db = _aunt_also_guards_an_unknown_age_student(_db())
    r = _messages_client(db, TRAINER).post("/api/messages", json=TEEN_MESSAGE)
    assert r.status_code == 403, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "COMMUNICATION_BLOCKED"  # the public code is unchanged
    notice = detail["notice"]
    assert notice["reason"] == "unknown_age" and notice["resolve_role"] == "barn_admin"
    assert "birthdate" in notice["how_to_resolve"] and "send the message again" in notice["how_to_resolve"]
    assert notice["students"] == [{"id": "sp-mystery", "display_name": "Pilot Minor unknown age"}]  # not the teen
    assert db.messages.rows == []
    # the same notice sits in the sender's inbox, without the message content
    inbox = [n for n in db.notifications.rows if n["user_id"] == "trainer-1"]
    assert len(inbox) == 1 and inbox[0]["event_type"] == "message.blocked" and inbox[0]["id"] == notice["notice_id"]
    assert "birthdate" in inbox[0]["summary"] and "Pilot Minor unknown age" in inbox[0]["summary"]
    # No birth data travels in the notice or the inbox row, at any depth...
    for payload in (notice, inbox[0]):
        assert not [k for k in _keys(payload) if "birth" in k.lower() or k.lower() in {"dob", "date_of_birth"}]
    # ...and no message content, internal status or date of birth is in anything a person reads.
    text = " ".join(_rendered_text(notice)) + " " + " ".join(_rendered_text(inbox[0]))
    for private in ("secret", "private", "MINOR_STATUS_UNKNOWN", "2011-", "/2011", "2011"):
        assert private not in text, private
    numbers = [v for _k, v in _leaves(notice) + _leaves(inbox[0]) if isinstance(v, int) and not isinstance(v, bool)]
    assert 2011 not in numbers


def test_a_non_staff_sender_gets_the_direction_but_no_student_names():
    db = _aunt_also_guards_an_unknown_age_student(_db())
    db.messages.rows.append({"id": "m-prior", "barn_id": "barn-1", "from_user_id": "teen-1", "to_user_id": "aunt-1", "subject": "s", "body": "b"})
    r = _messages_client(db, AUNT).post("/api/messages", json=TEEN_MESSAGE)
    assert r.status_code == 403, r.text
    notice = r.json()["detail"]["notice"]
    assert notice["reason"] == "unknown_age" and "Barn Admin" in notice["how_to_resolve"]
    assert "students" not in notice and "Pilot Minor" not in r.text
    assert [n["user_id"] for n in db.notifications.rows] == ["aunt-1"]


def test_with_c47_in_effect_a_non_staff_sender_may_not_message_a_minor_and_no_student_is_named(monkeypatch):
    """Founder C47 (COMMS_FEATURES=minor_sender_policy): refused before the guardian gates."""
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    db = _aunt_also_guards_an_unknown_age_student(_db())
    db.messages.rows.append({"id": "m-prior", "barn_id": "barn-1", "from_user_id": "teen-1", "to_user_id": "aunt-1", "subject": "s", "body": "b"})
    r = _messages_client(db, AUNT).post("/api/messages", json=TEEN_MESSAGE)
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "MINOR_MESSAGING_NOT_PERMITTED" and "hint" not in r.json()["detail"]
    assert "students" not in r.json()["detail"] and "Pilot Minor" not in r.text


def test_the_guardian_not_included_refusal_tells_the_sender_to_add_them():
    db = _db()
    r = _messages_client(db, TRAINER).post("/api/messages", json={**TEEN_MESSAGE, "participant_user_ids": ["teen-1"], "guardian_user_ids": []})
    assert r.status_code == 403, r.text
    detail = r.json()["detail"]
    assert detail["message"] == "Guardian must be included"
    assert detail["notice"]["reason"] == "guardian_not_included" and detail["notice"]["resolve_role"] == "sender"
    assert "participant" in detail["notice"]["how_to_resolve"]
    assert db.notifications.rows[0]["block_reason"] == "guardian_not_included"


def test_every_gate_reason_maps_to_plain_language_without_relationship_state_words():
    for internal in ("GUARDIAN_LINK_DISPUTED", "GUARDIAN_LINK_REVOKED", "GUARDIAN_CROSS_BARN", "GUARDIAN_REQUIRED",
                     "MINOR_STATUS_UNKNOWN", "student_profile_not_found", "something_new"):
        text = bn._TEXT[bn.public_reason(internal)]
        blob = (text["title"] + text["why"] + text["staff"] + text["other"]).lower()
        for word in ("disputed", "revoked", "custody", "cross-barn", "cross_barn"):
            assert word not in blob, (internal, word)
        assert "send the message again" in blob or "send it again" in blob


def test_docs_record_the_decision():
    docs = BACKEND.parent / "docs"
    assert "FD-2026-09-20-27" in (docs / "MINOR_MESSAGING_RULES.md").read_text(encoding="utf-8")
    assert "FD-2026-09-20-27" in (docs / "FOUNDER_DECISIONS_2026-09-09.md").read_text(encoding="utf-8")
