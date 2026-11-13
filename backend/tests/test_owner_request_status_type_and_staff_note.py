"""Two lows on deciding an owner's request (lead, 12 Nov 2026: one follow-up, test first), on an ordinary horse.

- A status that isn't a word (a list, an object) is refused as invalid, at the route and at the editor command, rather
  than failing with a 500 (it was tested for membership in a set, which a list can't be).
- The editor command carries the manager's note through to the route it is bound to, which accepts and checks it; it
  used to keep the status alone, so a note sent with it was answered as saved and lost. The owner reads that note as
  "Barn team note".

Real application, normal JWT, test DB; the request is raised and decided through its own routes."""
from __future__ import annotations

import pytest

from core.auth import create_token
from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
from core.recovery_care_editors import SOURCE_VERSION

BARN = "barn_lows"
ADMIN = ("lows_admin", "admin")
OWNER = ("lows_owner", "horse_owner")


def _headers(uid, role):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}", "X-Active-Barn": BARN}


def _world(client, db):
    db.barns.insert_one({"id": BARN, "name": "Owner Request Lows", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.com", "full_name": uid, "role": role, "barn_id": BARN,
                           "email_verified": True, "account_status": "active", "role_status": "active",
                           "minor_status": "adult"} for uid, role in (ADMIN, OWNER)])
    db.horses.insert_one({"id": "h_lows", "barn_id": BARN, "name": "Juniper", "status": "active", "owner_id": OWNER[0]})
    asked = client.post("/api/horse-ledger/h_lows/owner-service-requests", headers=_headers(*OWNER),
                        json={"request_type": "question", "message": "Is she eating well?"})
    assert asked.status_code == 200, asked.text
    return asked.json()["id"]


def _editor(client, data, request_id):
    source = client.get("/api/editor-sources/care_editor_owner_status", headers=_headers(*ADMIN),
                        params={"subject_id": "h_lows"})
    assert source.status_code == 200, source.text
    return client.post("/api/editor-commands/care_editor_owner_status/update", headers=_headers(*ADMIN), json={
        "request_id": request_id, "base_version": source.json()["source_version"],
        "context": {"subject_id": "h_lows", "record_id": None, "source_version": SOURCE_VERSION}, "data": data})


def _row(db, rid):
    return db.service_requests.find_one({"id": rid}, {"_id": 0})


@pytest.mark.parametrize("status", [["resolved"], {"resolved": True}], ids=["list", "object"])
def test_a_status_that_is_not_a_word_is_refused_as_invalid_not_a_500(client, isolated_app_database, status):
    db = isolated_app_database
    rid = _world(client, db)
    before = _row(db, rid)
    routed = client.patch(f"/api/horse-ledger/h_lows/owner-service-requests/{rid}", headers=_headers(*ADMIN),
                          json={"status": status})
    assert routed.status_code == 422 and routed.json()["detail"] == "status invalid.", routed.text
    edited = _editor(client, {"request_id": rid, "status": status}, "lows-editor-type-0001")
    assert edited.status_code == 422, edited.text
    assert "Choose a request status." in edited.text
    assert _row(db, rid) == before
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0   # refused before the claim, so a retry is answered afresh


def test_the_editor_command_keeps_the_managers_note(client, isolated_app_database):
    db = isolated_app_database
    rid = _world(client, db)
    got = _editor(client, {"request_id": rid, "status": "in_progress", "staff_note": "The farrier comes Friday."},
                  "lows-editor-note-0001")
    assert got.status_code == 200, got.text
    row = _row(db, rid)
    assert (row["status"], row["staff_note"]) == ("in_progress", "The farrier comes Friday.")
    shown = client.get("/api/horse-ledger/h_lows/owner-service-requests", headers=_headers(*OWNER))
    assert shown.status_code == 200, shown.text
    assert "The farrier comes Friday." in shown.text            # the owner reads it as the barn team's note


@pytest.mark.parametrize("note, words", [(["not", "a", "note"], "staff_note must be string."),
                                         (7, "staff_note must be string."), (True, "staff_note must be string."),
                                         ("x" * 501, "staff_note too long (max 500).")],
                         ids=["list", "int", "bool", "too_long"])
def test_the_editor_command_refuses_a_note_the_route_would_refuse(client, isolated_app_database, note, words):
    db = isolated_app_database
    rid = _world(client, db)
    before = _row(db, rid)
    got = _editor(client, {"request_id": rid, "status": "in_progress", "staff_note": note}, "lows-editor-note-0002")
    assert got.status_code == 422 and words in got.text, got.text
    assert _row(db, rid) == before
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0   # refused before the claim: no receipt left pending


@pytest.mark.parametrize("note", ["x" * 500, "", None], ids=["at_the_limit", "empty", "null_clears"])
def test_the_editor_command_takes_every_note_the_route_takes(client, isolated_app_database, note):
    db = isolated_app_database
    rid = _world(client, db)
    db.service_requests.update_one({"id": rid}, {"$set": {"staff_note": "An earlier note."}})
    got = _editor(client, {"request_id": rid, "status": "in_progress", "staff_note": note}, "lows-editor-note-0003")
    assert got.status_code == 200, got.text
    assert _row(db, rid)["staff_note"] == note


def test_a_change_the_route_would_refuse_is_refused_before_the_claim(client, isolated_app_database):
    """An impossible transition (the screen offers every status on every row) or nothing to change: the route refuses
    both, and the editor now does so before claiming its receipt, so the row isn't left pending."""
    db = isolated_app_database
    rid = _world(client, db)
    same = _editor(client, {"request_id": rid, "status": "new"}, "lows-editor-same-0001")
    assert same.status_code == 422 and "No editable changes." in same.text, same.text
    resolved = client.patch(f"/api/horse-ledger/h_lows/owner-service-requests/{rid}", headers=_headers(*ADMIN),
                            json={"status": "resolved"})
    assert resolved.status_code == 200, resolved.text
    before = _row(db, rid)
    back = _editor(client, {"request_id": rid, "status": "new"}, "lows-editor-back-0001")
    assert back.status_code == 422 and "Invalid transition 'resolved' → 'new'." in back.text, back.text
    assert _row(db, rid) == before
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0
    reopened = _editor(client, {"request_id": rid, "status": "in_progress"}, "lows-editor-reopen-0001")
    assert reopened.status_code == 200, reopened.text                     # a real transition still goes through


@pytest.mark.parametrize("note", ["Seen by the vet.", None], ids=["note", "null_clears"])
def test_a_note_at_the_current_status_is_a_change(client, isolated_app_database, note):
    """Saving a note without moving the status is a change (the route takes it), not "No editable changes"."""
    db = isolated_app_database
    rid = _world(client, db)
    db.service_requests.update_one({"id": rid}, {"$set": {"staff_note": "An earlier note."}})
    got = _editor(client, {"request_id": rid, "status": "new", "staff_note": note}, "lows-editor-same-note-0001")
    assert got.status_code == 200, got.text
    assert (_row(db, rid)["status"], _row(db, rid)["staff_note"]) == ("new", note)
