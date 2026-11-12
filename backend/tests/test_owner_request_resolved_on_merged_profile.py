"""FF-06-R005 (the lead, 12 Nov 2026): with ``merge_moves_records`` off a merge marks the duplicate merged and moves
nothing, so an owner's open request stays on the merged profile, and the kept horse doesn't hold it. A merged profile
therefore takes one decision on it: new or in progress to resolved, with a staff note allowed in the same call. Reopening,
back to new, a note on its own and anything else stay refused as merged, at the route and at the editor command alike.

Real application, normal JWT, test DB; the requests are raised, worked and merged away through their own routes."""
from __future__ import annotations

import pytest

from core import hlc_features
from core.auth import create_token
from core.recovery_care_editors import SOURCE_VERSION

BARN = "barn_orres"
ADMIN = ("orres_admin", "admin")
OWNER = ("orres_owner", "horse_owner")
MERGED = "This profile was merged into Comet; make the change there."


def _headers(uid, role):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}", "X-Active-Barn": BARN}


@pytest.fixture(autouse=True)
def moves_off(monkeypatch):
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)


def _world(client, db):
    """Two open requests on the duplicate (one new, one in progress) and one already resolved, then the merge."""
    db.barns.insert_one({"id": BARN, "name": "Owner Request Resolve", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                           "email_verified": True, "account_status": "active", "role_status": "active",
                           "minor_status": "adult"} for uid, role in (ADMIN, OWNER)])
    db.horses.insert_many([{"id": "h_kept", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": OWNER[0]},
                           {"id": "h_dup", "barn_id": BARN, "name": "comet", "status": "active", "owner_id": OWNER[0]}])
    ids = {}
    for name, message in (("new", "Is she eating well?"), ("working", "Can the farrier come Friday?"),
                          ("done", "Was her blanket changed?")):
        asked = client.post("/api/horse-ledger/h_dup/owner-service-requests", headers=_headers(*OWNER),
                            json={"request_type": "question", "message": message})
        assert asked.status_code == 200, asked.text
        ids[name] = asked.json()["id"]
    for name, status in (("working", "in_progress"), ("done", "resolved")):
        moved = client.patch(f"/api/horse-ledger/h_dup/owner-service-requests/{ids[name]}", headers=_headers(*ADMIN),
                             json={"status": status})
        assert moved.status_code == 200, moved.text
    merged = client.post("/api/horses/h_kept/merge", headers=_headers(*ADMIN),
                         json={"source_horse_id": "h_dup", "reason": "Entered twice"})
    assert merged.status_code == 200 and not merged.json().get("run"), merged.text   # the switch is off: nothing moves
    assert db.service_requests.count_documents({"horse_id": "h_dup", "source": "owner_care_ledger"}) == 3
    return ids


def _decide(client, rid, body, horse="h_dup", who=ADMIN):
    return client.patch(f"/api/horse-ledger/{horse}/owner-service-requests/{rid}", headers=_headers(*who), json=body)


def _row(db, rid):
    return db.service_requests.find_one({"id": rid}, {"_id": 0})


def test_an_open_request_left_on_a_merged_profile_is_resolved_there(client, isolated_app_database):
    db = isolated_app_database
    ids = _world(client, db)
    assert _decide(client, ids["new"], {"status": "resolved"}, horse="h_kept").status_code == 404   # not held there
    for name in ("new", "working"):
        got = _decide(client, ids[name], {"status": "resolved", "staff_note": "Answered by phone."})
        assert got.status_code == 200, got.text
        row = _row(db, ids[name])
        assert (row["status"], row["staff_note"], row["resolved_by_user_id"], row["horse_id"]) == (
            "resolved", "Answered by phone.", ADMIN[0], "h_dup")
    assert _decide(client, ids["new"], {"status": "resolved"}).json()["detail"] == {"code": "horse_merged", "message": MERGED}


@pytest.mark.parametrize("name,body", [
    ("done", {"status": "in_progress"}),                                # reopening
    ("working", {"status": "new"}),                                     # back to new
    ("working", {"staff_note": "Called the owner."}),                   # a note on its own
    ("done", {"status": "resolved", "staff_note": "Later note."}),      # resolved again: a note on its own
    ("new", {"status": "in_progress"}),                                 # starting work
    ("new", {"status": "resolved", "request_type": "other"}),           # resolving plus another field
    ("new", {"status": "resolved", "request_id": "x"}),                 # the editor's key, never the route's
    ("new", {"status": ["resolved"]}),                                  # not the word itself
    ("missing", {"status": "resolved"}),                                # a request it doesn't hold
], ids=["reopen", "back_to_new", "note_only", "resolved_again", "start_work", "extra_field", "request_id_field",
        "status_not_a_string", "not_held"])
def test_every_other_decision_on_a_merged_profile_is_refused_and_changes_nothing(client, isolated_app_database, name, body):
    db = isolated_app_database
    ids = {**_world(client, db), "missing": "sr-not-here"}
    before = list(db.service_requests.find({}, {"_id": 0}).sort("id", 1))
    got = _decide(client, ids[name], body)
    assert got.status_code == 409, got.text
    assert got.json()["detail"] == {"code": "horse_merged", "message": MERGED}
    assert list(db.service_requests.find({}, {"_id": 0}).sort("id", 1)) == before


def test_a_permission_refusal_still_comes_first(client, isolated_app_database):
    db = isolated_app_database
    ids = _world(client, db)
    got = _decide(client, ids["new"], {"status": "resolved"}, who=OWNER)   # only management decides
    assert got.status_code == 403 and "merged" not in got.text, got.text


def _editor(client, rid, status, request_id):
    source = client.get("/api/editor-sources/care_editor_owner_status", headers=_headers(*ADMIN),
                        params={"subject_id": "h_dup"})
    assert source.status_code == 200, source.text
    return client.post("/api/editor-commands/care_editor_owner_status/update", headers=_headers(*ADMIN), json={
        "request_id": request_id, "base_version": source.json()["source_version"],
        "context": {"subject_id": "h_dup", "record_id": None, "source_version": SOURCE_VERSION},
        "data": {"request_id": rid, "status": status}})


def test_the_editor_command_resolves_an_open_request_and_refuses_the_rest_before_the_claim(client, isolated_app_database):
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    db = isolated_app_database
    ids = _world(client, db)
    reopened = _editor(client, ids["done"], "in_progress", "orres-editor-0001")
    assert reopened.status_code == 409, reopened.text
    assert reopened.json()["detail"] == {"code": "editor_command_rejected", "message": MERGED}
    back = _editor(client, ids["working"], "new", "orres-editor-0002")
    assert back.status_code == 409 and back.json()["detail"]["message"] == MERGED, back.text
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0   # refused before the claim
    assert (_row(db, ids["done"])["status"], _row(db, ids["working"])["status"]) == ("resolved", "in_progress")

    resolved = _editor(client, ids["working"], "resolved", "orres-editor-0003")
    assert resolved.status_code == 200, resolved.text
    assert (_row(db, ids["working"])["status"], _row(db, ids["working"])["resolved_by_user_id"]) == ("resolved", ADMIN[0])


def test_two_decisions_at_once_resolve_once(client, isolated_app_database, monkeypatch):
    """The status read and the write race: the write requires the status it read, so the slower of two resolves can't
    rewrite a request the other already resolved (it would be a note on a resolved request)."""
    from core import care_editor_commands
    db = isolated_app_database
    ids = _world(client, db)
    real = care_editor_commands.update_one

    async def the_other_manager_first(mdb, collection, query, update, *a, **kw):
        if collection == "service_requests" and query.get("id") == ids["new"]:
            await mdb.service_requests.update_one({"id": ids["new"]}, {"$set": {"status": "resolved", "staff_note": "First."}})
        return await real(mdb, collection, query, update, *a, **kw)
    monkeypatch.setattr(care_editor_commands, "update_one", the_other_manager_first)
    got = _decide(client, ids["new"], {"status": "resolved", "staff_note": "Second."})
    assert got.status_code == 409, got.text
    assert _row(db, ids["new"])["staff_note"] == "First."
