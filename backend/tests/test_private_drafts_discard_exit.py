"""The way out of a draft that locks its form (the lead on #1700, 18 Dec 2026, 7825164368), on the real app and MongoDB.

Since Add forms PR 4 no barn-wide draft locks its form when a record it names is lost (the lead on #2111, 7830347890:
that is the goal). A decision draft naming a request that left the barn answered 404 on opening until then; now it
opens. Private drafts offers Discard, which uses the existing ``DELETE /recovery-drafts/{id}`` at the catalogue's
revision: the draft leaves the active list, the form opens empty and works on another request, and restoring it brings
it back. (A per-record draft locked by its access, a daily check on a horse whose owner removed the person, say, is not
listed in Private drafts at all: the catalogue lists only drafts the person's current access permits, and losing that
record locks no other form.)

An Add incident draft is one per person per barn. It locked the same way until Add forms PR 2 (#2111, the lead's word
7830057858): its horse is now asked only of a save that newly names it, so the draft opens with its words, Discard
still empties the form for another horse, and restoring the discarded draft brings it back.

A draft that holds an action still being sent is refused, in the words the screen shows: a decision draft whose
decline is still being sent (an Add incident draft holds no action)."""
from __future__ import annotations

import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core import input_recovery as recovery
from core.auth import create_token

BARN = "barn_discard_exit"
ADAPTER = "quick_add_incident"
DECISION = {"adapter": "service_decision_portal", "subject_id": BARN, "source_version": "everyday-editor:v1"}
HELD = "Check the submitted action's outcome before discarding its recovery copy."


def h(user="mgr"):
    return {"Authorization": f"Bearer {create_token(user, 'barn_manager', BARN)}"}


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Discard Barn", "status": "active", "timezone": "UTC"})
    db.users.insert_one({"id": "mgr", "email": "mgr@example.test", "full_name": "Mgr", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "One", "status": "active", "owner_user_id": "o"},
                           {"id": "h2", "barn_id": BARN, "name": "Two", "status": "active", "owner_user_id": "o"}])
    db.service_requests.insert_many([
        {"id": f"sr{n}", "barn_id": BARN, "horse_id": "h2", "type": "farrier", "status": "pending"} for n in (1, 2)])


def open_form(client, context=None):
    return client.post("/api/recovery-drafts/open", headers=h(), json=context or {"adapter": ADAPTER})


def save(client, opened, payload):
    nonce = secrets.token_bytes(12)
    aad = recovery.canonical({**opened["binding"], "revision": opened["revision"] + 1})
    cipher = AESGCM(recovery.unb64(opened["key_b64"])).encrypt(nonce, recovery.canonical(payload), aad)
    return client.put(f"/api/recovery-drafts/{opened['draft_id']}", headers=h(), json={
        "expected_revision": opened["revision"], "write_id": f"w-{secrets.token_hex(4)}",
        "nonce_b64": recovery.b64(nonce), "ciphertext_b64": recovery.b64(cipher)})


def listed(client, state, draft_id):
    rows = client.get("/api/recovery-drafts/catalogue", headers=h(), params={"state": state})
    assert rows.status_code == 200, rows.text
    return next((item for item in rows.json()["items"] if item["draft_id"] == draft_id), None)


def discard(client, row):
    return client.delete(f"/api/recovery-drafts/{row['draft_id']}", headers=h(),
                         params={"expected_revision": row["revision"]})


def restore(client, draft_id):
    gone = listed(client, "discarded", draft_id)
    return client.post(f"/api/recovery-drafts/{draft_id}/restore", headers=h(),
                       json={"expected_revision": gone["revision"]})


def decision_naming_a_request_that_left(client, db):
    opened = open_form(client, DECISION)
    assert opened.status_code == 200, opened.text
    saved = save(client, opened.json(), {"form": {"target_id": "sr1", "reason": "Booked elsewhere"}})
    assert saved.status_code == 200, saved.text
    db.service_requests.update_one({"id": "sr1"}, {"$set": {"barn_id": "barn_elsewhere"}})
    assert open_form(client, DECISION).status_code == 200   # no lock since Add forms PR 4 (it was a 404)
    return listed(client, "active", opened.json()["draft_id"])


def add_incident_naming_a_lost_horse(client, db):
    opened = open_form(client).json()
    saved = save(client, opened, {"form": {"type": "injury", "horse_id": "h1", "title": "Cut on leg"}})
    assert saved.status_code == 200, saved.text
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["mgr"]}})
    return listed(client, "active", opened["draft_id"])


def test_a_decision_draft_naming_a_request_that_left_is_discarded_and_the_form_opens_empty_for_another_request(
        client, isolated_app_database):
    seed(isolated_app_database)
    row = decision_naming_a_request_that_left(client, isolated_app_database)
    discarded = discard(client, row)
    assert discarded.status_code == 200 and discarded.json()["discarded"] is True, discarded.text
    assert listed(client, "active", row["draft_id"]) is None
    assert listed(client, "discarded", row["draft_id"]) is not None
    reopened = open_form(client, DECISION)
    assert reopened.status_code == 200, reopened.text
    fresh = reopened.json()
    assert fresh["draft_id"] != row["draft_id"] and fresh.get("snapshot") is None   # empty
    saved = save(client, fresh, {"form": {"target_id": "sr2", "reason": "Not this week"}})
    assert saved.status_code == 200, saved.text


def test_restoring_a_discarded_decision_draft_naming_a_request_that_left_brings_it_back(client, isolated_app_database):
    """Restore no longer asks the request (Add forms PR 4): it was refused before, which is why the screen's notice
    says only "Draft discarded."."""
    seed(isolated_app_database)
    row = decision_naming_a_request_that_left(client, isolated_app_database)
    assert discard(client, row).status_code == 200
    restored = restore(client, row["draft_id"])
    assert restored.status_code == 200, restored.text
    assert open_form(client, DECISION).json()["draft_id"] == row["draft_id"]


def test_an_add_incident_draft_naming_a_lost_horse_opens_and_discard_empties_it_for_another_horse(
        client, isolated_app_database):
    seed(isolated_app_database)
    row = add_incident_naming_a_lost_horse(client, isolated_app_database)
    assert open_form(client).status_code == 200   # no lock since Add forms PR 2 (it was a 404)
    assert discard(client, row).status_code == 200
    reopened = open_form(client)
    assert reopened.status_code == 200, reopened.text
    fresh = reopened.json()
    assert fresh["draft_id"] != row["draft_id"] and fresh.get("snapshot") is None   # empty
    saved = save(client, fresh, {"form": {"type": "injury", "horse_id": "h2", "title": "Lost a shoe"}})
    assert saved.status_code == 200, saved.text


def test_restoring_a_discarded_add_incident_draft_naming_a_lost_horse_brings_it_back(client, isolated_app_database):
    """Restore no longer asks the horse (Add forms PR 2): it was refused before."""
    seed(isolated_app_database)
    row = add_incident_naming_a_lost_horse(client, isolated_app_database)
    assert discard(client, row).status_code == 200
    restored = restore(client, row["draft_id"])
    assert restored.status_code == 200, restored.text
    assert open_form(client).json()["draft_id"] == row["draft_id"]


def test_a_draft_with_an_action_still_being_sent_is_not_discarded_and_says_why(client, isolated_app_database):
    """An Add incident draft holds no action (its schema is the form alone), so a decision draft stands in: one whose
    decline is still being sent."""
    seed(isolated_app_database)
    context = {"adapter": "service_decision_portal", "subject_id": BARN, "source_version": "everyday-editor:v1"}
    opened = client.post("/api/recovery-drafts/open", headers=h(), json=context).json()
    held = {"request_id": "decline-0001", "action": "decline", "state": "pending"}
    assert save(client, opened, {"form": {"target_id": "", "reason": "Booked elsewhere"},
                                 "pendingCreate": held}).status_code == 200
    listed = client.get("/api/recovery-drafts/catalogue", headers=h(), params={"state": "active"}).json()["items"]
    row = next(item for item in listed if item["draft_id"] == opened["draft_id"])
    refused = client.delete(f"/api/recovery-drafts/{row['draft_id']}", headers=h(),
                            params={"expected_revision": row["revision"]})
    assert (refused.status_code, refused.json()["detail"]) == (
        409, {"code": "recovery_submission_unresolved", "message": HELD})
