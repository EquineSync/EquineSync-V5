"""The way out of a draft that locks its form (the lead on #1700, 18 Dec 2026, 7825164368), on the real app and MongoDB.

An Add incident draft is one per person per barn. Once it named a horse whose owner removes the person, opening the
form answered 404, so Quick Add stayed off for every horse; since Add forms PR 2 that horse is asked only of a save that
newly names it, so the draft opens with its words. Private drafts offers Discard, which uses the existing
``DELETE /recovery-drafts/{id}`` at the catalogue's revision; the form then opens empty and works on another horse. A
draft that holds an action still being sent is refused, in the words the screen shows (a decision draft stands in: an
Add incident draft holds no action). Restoring the discarded draft brings it back, since restore no longer asks the
horse either."""
from __future__ import annotations

import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core import input_recovery as recovery
from core.auth import create_token

BARN = "barn_discard_exit"
ADAPTER = "quick_add_incident"
HELD = "Check the submitted action's outcome before discarding its recovery copy."


def h(user="mgr"):
    return {"Authorization": f"Bearer {create_token(user, 'barn_manager', BARN)}"}


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Discard Barn", "status": "active", "timezone": "UTC"})
    db.users.insert_one({"id": "mgr", "email": "mgr@example.test", "full_name": "Mgr", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "One", "status": "active", "owner_user_id": "o"},
                           {"id": "h2", "barn_id": BARN, "name": "Two", "status": "active", "owner_user_id": "o"}])


def open_form(client):
    return client.post("/api/recovery-drafts/open", headers=h(), json={"adapter": ADAPTER})


def save(client, opened, payload):
    nonce = secrets.token_bytes(12)
    aad = recovery.canonical({**opened["binding"], "revision": opened["revision"] + 1})
    cipher = AESGCM(recovery.unb64(opened["key_b64"])).encrypt(nonce, recovery.canonical(payload), aad)
    return client.put(f"/api/recovery-drafts/{opened['draft_id']}", headers=h(), json={
        "expected_revision": opened["revision"], "write_id": f"w-{secrets.token_hex(4)}",
        "nonce_b64": recovery.b64(nonce), "ciphertext_b64": recovery.b64(cipher)})


def locked_draft(client, db):
    opened = open_form(client).json()
    saved = save(client, opened, {"form": {"type": "injury", "horse_id": "h1", "title": "Cut on leg"}})
    assert saved.status_code == 200, saved.text
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["mgr"]}})
    assert open_form(client).status_code == 200   # no lock since Add forms PR 2 (it was a 404)
    listed = client.get("/api/recovery-drafts/catalogue", headers=h(), params={"state": "active"})
    assert listed.status_code == 200, listed.text
    return next(item for item in listed.json()["items"] if item["draft_id"] == opened["draft_id"])


def test_a_locked_add_incident_draft_is_discarded_and_the_form_opens_empty_and_works_on_another_horse(
        client, isolated_app_database):
    seed(isolated_app_database)
    row = locked_draft(client, isolated_app_database)
    discarded = client.delete(f"/api/recovery-drafts/{row['draft_id']}", headers=h(),
                              params={"expected_revision": row["revision"]})
    assert discarded.status_code == 200 and discarded.json()["discarded"] is True, discarded.text
    reopened = open_form(client)
    assert reopened.status_code == 200, reopened.text
    fresh = reopened.json()
    assert fresh["draft_id"] != row["draft_id"] and fresh.get("snapshot") is None   # empty
    saved = save(client, fresh, {"form": {"type": "injury", "horse_id": "h2", "title": "Lost a shoe"}})
    assert saved.status_code == 200, saved.text


def test_restoring_the_discarded_draft_brings_it_back(client, isolated_app_database):
    """Restore no longer asks the horse (Add forms PR 2): a draft naming a horse its person lost comes back as it
    was. It was refused before, which is why the screen's notice says only "Draft discarded."."""
    seed(isolated_app_database)
    row = locked_draft(client, isolated_app_database)
    assert client.delete(f"/api/recovery-drafts/{row['draft_id']}", headers=h(),
                         params={"expected_revision": row["revision"]}).status_code == 200
    listed = client.get("/api/recovery-drafts/catalogue", headers=h(), params={"state": "discarded"}).json()["items"]
    gone = next(item for item in listed if item["draft_id"] == row["draft_id"])
    restored = client.post(f"/api/recovery-drafts/{gone['draft_id']}/restore", headers=h(),
                           json={"expected_revision": gone["revision"]})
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
