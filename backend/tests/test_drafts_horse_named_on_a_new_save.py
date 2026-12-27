"""Add forms, PR 2 of 4 (the lead on #1700, 18 Dec 2026, 7825164368, item 2), on the real app and MongoDB.

A barn-wide form keeps one draft per person per barn. Once that draft names a horse whose owner removes the person, or a
horse that moves to another barn, opening the form answered 404 and the form was locked for every horse. Now a horse a
barn-wide draft names is asked only of a save that newly names it (it differs from the replaced snapshot, or there is
none): never on opening, reading, export or restore. Each command still asks on submit, as today.

The adapters: Add incident, lesson, training and training plan, the invoice composer and the message composer.
What each draft holds, and whose it is:

* The four Add forms (``{form, submission}``): the person's typed words, the app's defaults (a date, a severity, a
  duration, the status "planned") and ids they picked; ``submission`` is a request id, a state and a time. The training
  plan screen adds ``horse_name`` and ``trainer_name`` only to the record it creates, never to the draft.
* The message composer (``{form, pendingCreate}``): the subject and body they typed (the owner's assistant fills them
  from the owner's own words, only when asked), recipient and attachment ids, a recipient version, and the held send.
* The invoice composer (``{form, lines, open, pendingCreate}``): their dates, notes and ids, and lines they typed.
  A line added from the barn's quick items (``catalog_item_id``) has a description and price filled from the barn's
  list, and the held create repeats them. After a lock, each of the two is withheld while it still reads as the barn's
  item (or the item is gone) when the draft is opened or exported; one the person retyped is theirs and stays.
"""
from __future__ import annotations

import json
import secrets

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core import input_recovery as recovery
from core.auth import create_token

BARN = "barn_horse_named"
ADAPTERS = ("quick_add_incident", "quick_add_lesson", "quick_add_training", "quick_add_training_plans",
            "invoice_composer", "message_composer")
UNAVAILABLE = {"code": "recovery_denied", "message": "This recovery context is unavailable."}


def h():
    return {"Authorization": f"Bearer {create_token('mgr', 'barn_manager', BARN)}"}


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Named Barn", "status": "active", "timezone": "UTC"})
    db.users.insert_many([
        {"id": "mgr", "email": "mgr@example.test", "full_name": "Mgr", "role": "barn_manager", "barn_id": BARN,
         "email_verified": True, "account_status": "active", "role_status": "active"},
        {"id": "o", "email": "o@example.test", "full_name": "Owner", "role": "horse_owner", "barn_id": BARN,
         "email_verified": True, "account_status": "active", "role_status": "active"}])
    db.horses.insert_many([
        {"id": "h1", "barn_id": BARN, "name": "One", "status": "active", "owner_user_id": "o"},
        {"id": "h2", "barn_id": BARN, "name": "Two", "status": "active", "owner_user_id": "o"},
        {"id": "h3", "barn_id": BARN, "name": "Three", "status": "active", "owner_user_id": "o",
         "removed_custodian_user_ids": ["mgr"]}])


def lose(db, how):
    """The person loses h1: its owner removes them (FD-27), or it moves to another barn."""
    change = {"removed_custodian_user_ids": ["mgr"]} if how == "removed" else {"barn_id": "barn_elsewhere"}
    db.horses.update_one({"id": "h1"}, {"$set": change})


def words(adapter, horse, text):
    own = {"quick_add_incident": {"type": "injury", "title": text},
           "quick_add_lesson": {"focus": text, "duration_min": 60},
           "quick_add_training": {"notes": text},
           "quick_add_training_plans": {"goal": text, "status": "planned"},
           "invoice_composer": {"notes": text},
           "message_composer": {"subject": "Hello", "body": text, "visibility": "staff_only"}}[adapter]
    return {"form": {**own, "horse_id": horse}}


def open_form(client, adapter):
    return client.post("/api/recovery-drafts/open", headers=h(), json={"adapter": adapter})


def save(client, opened, payload):
    nonce = secrets.token_bytes(12)
    aad = recovery.canonical({**opened["binding"], "revision": opened["revision"] + 1})
    cipher = AESGCM(recovery.unb64(opened["key_b64"])).encrypt(nonce, recovery.canonical(payload), aad)
    return client.put(f"/api/recovery-drafts/{opened['draft_id']}", headers=h(), json={
        "expected_revision": opened["revision"], "write_id": f"w-{secrets.token_hex(4)}",
        "nonce_b64": recovery.b64(nonce), "ciphertext_b64": recovery.b64(cipher)})


def snapshot(opened):
    snap = opened["snapshot"]
    aad = recovery.canonical({**opened["binding"], "revision": snap["revision"]})
    plain = AESGCM(recovery.unb64(opened["key_b64"])).decrypt(
        recovery.unb64(snap["nonce_b64"]), recovery.unb64(snap["ciphertext_b64"]), aad)
    return json.loads(plain)


def saved_on_h1(client, db, adapter, payload=None):
    opened = open_form(client, adapter)
    assert opened.status_code == 200, opened.text
    payload = payload or words(adapter, "h1", "Before the change")
    first = save(client, opened.json(), payload)
    assert first.status_code == 200, first.text
    return payload


def reopened(client, adapter):
    response = open_form(client, adapter)
    assert response.status_code == 200, response.text   # the lock was a 404 here
    return response.json()


@pytest.mark.parametrize("how", ["removed", "moved"])
@pytest.mark.parametrize("adapter", ADAPTERS)
def test_a_draft_naming_a_horse_its_person_lost_still_opens_with_their_own_words(
        client, isolated_app_database, adapter, how):
    seed(isolated_app_database)
    payload = saved_on_h1(client, isolated_app_database, adapter)
    lose(isolated_app_database, how)
    response = open_form(client, adapter)
    assert response.status_code == 200, response.text   # the lock was a 404 here
    assert snapshot(response.json()) == payload


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_the_draft_can_be_changed_while_it_keeps_naming_that_horse(client, isolated_app_database, adapter):
    seed(isolated_app_database)
    saved_on_h1(client, isolated_app_database, adapter)
    lose(isolated_app_database, "removed")
    changed = save(client, reopened(client, adapter), words(adapter, "h1", "Changed after the removal"))
    assert changed.status_code == 200, changed.text


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_a_save_that_newly_names_a_horse_its_person_lost_is_refused(client, isolated_app_database, adapter):
    seed(isolated_app_database)
    saved_on_h1(client, isolated_app_database, adapter)
    lose(isolated_app_database, "removed")
    refused = save(client, reopened(client, adapter), words(adapter, "h3", "Another lost horse"))
    assert (refused.status_code, refused.json().get("detail")) == (404, UNAVAILABLE)
    moved_on = save(client, reopened(client, adapter), words(adapter, "h2", "A horse they keep"))
    assert moved_on.status_code == 200, moved_on.text
    back = save(client, reopened(client, adapter), words(adapter, "h1", "Back to the lost one"))
    assert (back.status_code, back.json().get("detail")) == (404, UNAVAILABLE)


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_the_first_save_naming_a_horse_its_person_lost_is_refused(client, isolated_app_database, adapter):
    seed(isolated_app_database)
    first = save(client, reopened(client, adapter), words(adapter, "h3", "First save"))
    assert (first.status_code, first.json().get("detail")) == (404, UNAVAILABLE)


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_export_and_restore_do_not_ask_the_horse(client, isolated_app_database, adapter):
    seed(isolated_app_database)
    payload = saved_on_h1(client, isolated_app_database, adapter)
    lose(isolated_app_database, "removed")
    row = reopened(client, adapter)
    exported = client.get(f"/api/recovery-drafts/{row['draft_id']}/export", headers=h())
    assert exported.status_code == 200, exported.text
    assert exported.json()["input"] == payload
    assert client.delete(f"/api/recovery-drafts/{row['draft_id']}", headers=h(),
                         params={"expected_revision": row["revision"]}).status_code == 200
    gone = client.get("/api/recovery-drafts/catalogue", headers=h(), params={"state": "discarded"}).json()["items"]
    discarded = next(item for item in gone if item["draft_id"] == row["draft_id"])
    restored = client.post(f"/api/recovery-drafts/{row['draft_id']}/restore", headers=h(),
                           json={"expected_revision": discarded["revision"]})
    assert restored.status_code == 200, restored.text
    assert snapshot(reopened(client, adapter)) == payload


def test_a_send_naming_the_lost_horse_is_still_refused_by_the_send_itself(client, isolated_app_database):
    """The message composer's draft no longer refuses every Send: the draft saves, and the send asks the horse."""
    seed(isolated_app_database)
    saved_on_h1(client, isolated_app_database, "message_composer")
    lose(isolated_app_database, "removed")
    assert save(client, reopened(client, "message_composer"),
                words("message_composer", "h1", "Sending now")).status_code == 200
    sent = client.post("/api/messages", headers=h(), json={
        "subject": "Hello", "body": "Sending now", "horse_id": "h1", "selected_recipient_ids": ["o"],
        "recipient_context_version": "v1"})
    assert (sent.status_code, sent.json()["detail"]) == (404, "This communication context is unavailable.")


CATALOGUE = {"id": "line-q", "description": "Full board", "quantity": "1", "unit_amount": "900", "placeholder": False,
             "catalog_item_id": "qi-board", "service_from": "2026-12-01", "service_through": "2026-12-31"}
TYPED = {"id": "line-t", "description": "Hay delivery", "quantity": "2", "unit_amount": "15", "placeholder": False}
INVOICE = {
    "form": {"owner_id": "o", "horse_id": "h1", "notes": "December, with the hay", "issue_date": "2026-12-18"},
    "lines": [CATALOGUE, TYPED], "open": True,
    "pendingCreate": {"request_id": "invoice-req-1", "phase": "submitted", "body": {
        "owner_id": "o", "horse_id": "h1", "notes": "December, with the hay", "status": "draft",
        "items": [{"description": "Full board", "quantity": 1, "unit_amount": 900, "catalog_item_id": "qi-board"},
                  {"description": "Hay delivery", "quantity": 2, "unit_amount": 15}]}},
}
OWN_INVOICE = {
    **INVOICE,
    "lines": [{**CATALOGUE, "description": "", "unit_amount": ""}, TYPED],
    "pendingCreate": {**INVOICE["pendingCreate"], "body": {**INVOICE["pendingCreate"]["body"], "items": [
        {"quantity": 1, "catalog_item_id": "qi-board"}, INVOICE["pendingCreate"]["body"]["items"][1]]}},
}


def quick_item(db, **change):
    db.invoice_quick_items.insert_one({"id": "qi-board", "barn_id": BARN, "description": "Full board",
                                       "unit_amount": 900.0, "price_history": [{"unit_amount": 850.0},
                                                                               {"unit_amount": 900.0}], **change})


def test_after_a_lock_the_invoice_draft_shows_only_the_persons_own_fields(client, isolated_app_database):
    """The quick item's description and price came from the barn's list; the held create keeps its request id."""
    seed(isolated_app_database)
    quick_item(isolated_app_database)
    saved_on_h1(client, isolated_app_database, "invoice_composer", INVOICE)
    assert snapshot(reopened(client, "invoice_composer")) == INVOICE   # no lock: all of it
    lose(isolated_app_database, "removed")
    row = reopened(client, "invoice_composer")
    assert snapshot(row) == OWN_INVOICE
    exported = client.get(f"/api/recovery-drafts/{row['draft_id']}/export", headers=h())
    assert exported.status_code == 200 and exported.json()["input"] == OWN_INVOICE, exported.text
    stored = isolated_app_database[recovery.COLLECTION].find_one({"draft_id": row["draft_id"]})
    assert stored["snapshot"]["revision"] == row["snapshot"]["revision"] == 1   # withheld when read, not rewritten
    isolated_app_database.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": []}})
    assert snapshot(reopened(client, "invoice_composer")) == INVOICE   # access back: all of it again


def test_the_account_export_and_the_closure_export_show_only_the_persons_own_fields(client, isolated_app_database):
    """Both now carry a locked draft (it was withheld from them before), so both withhold what the barn supplied. The
    closure export decides at preparation, as it freezes everything else."""
    seed(isolated_app_database)
    quick_item(isolated_app_database)
    saved_on_h1(client, isolated_app_database, "invoice_composer", INVOICE)
    lose(isolated_app_database, "removed")
    page = client.get("/api/account/private-export", headers=h())
    assert page.status_code == 200, page.text
    assert next(d for d in page.json()["drafts"] if d["adapter"] == "invoice_composer")["input"] == OWN_INVOICE
    prepared = client.post("/api/account/private-closure-export", headers=h(), json={})
    assert prepared.status_code == 200, prepared.text
    isolated_app_database.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": []}})
    archive = client.post("/api/account/private-closure-export/download",
                          json={"recovery_code": prepared.json()["recovery_code"]})
    assert archive.status_code == 200, archive.text
    assert next(d for d in archive.json()["drafts"] if d["adapter"] == "invoice_composer")["input"] == OWN_INVOICE


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_a_draft_with_no_horse_chosen_is_not_asked_one(client, isolated_app_database, adapter):
    """The Add incident form offers "Facility-wide (no horse)" as the value ``__none__``: a first save of it is kept."""
    seed(isolated_app_database)
    payload = words(adapter, "__none__", "Gate latch broken")
    first = save(client, reopened(client, adapter), payload)
    assert first.status_code == 200, first.text
    assert snapshot(reopened(client, adapter)) == payload


def test_every_form_that_holds_barn_content_is_one_whose_reference_is_asked():
    """Withholding follows a lost reference, so a form listed for it must be one whose references are listed."""
    assert set(recovery.BARN_SUPPLIED) <= set(recovery.NEW_NAME_REFERENCES)


def edited(description, price):
    line = {**CATALOGUE, "description": description, "unit_amount": price}
    item = {"description": description, "quantity": 1, "unit_amount": float(price), "catalog_item_id": "qi-board"}
    body = {**INVOICE["pendingCreate"]["body"], "items": [item, INVOICE["pendingCreate"]["body"]["items"][1]]}
    return {**INVOICE, "lines": [line, TYPED], "pendingCreate": {**INVOICE["pendingCreate"], "body": body}}


def test_a_quick_item_line_the_person_retyped_keeps_their_words_after_a_lock(client, isolated_app_database):
    """Withheld only while a field still reads as the barn's item: retyped words and price are the person's own."""
    seed(isolated_app_database)
    quick_item(isolated_app_database)
    mine = edited("Full board, half of December", "450")
    saved_on_h1(client, isolated_app_database, "invoice_composer", mine)
    lose(isolated_app_database, "removed")
    assert snapshot(reopened(client, "invoice_composer")) == mine


def test_a_quick_item_price_from_before_a_price_change_is_still_the_barns(client, isolated_app_database):
    seed(isolated_app_database)
    quick_item(isolated_app_database)
    older = edited("Full board, half of December", "850")
    saved_on_h1(client, isolated_app_database, "invoice_composer", older)
    lose(isolated_app_database, "removed")
    released = snapshot(reopened(client, "invoice_composer"))
    assert released["lines"][0] == {**older["lines"][0], "unit_amount": ""}
    assert released["pendingCreate"]["body"]["items"][0] == {
        "description": "Full board, half of December", "quantity": 1, "catalog_item_id": "qi-board"}


def test_a_line_whose_quick_item_is_gone_is_withheld_whole(client, isolated_app_database):
    """With the barn's item gone, the person's words can't be told from the barn's, so both fields are withheld."""
    seed(isolated_app_database)
    mine = edited("Full board, half of December", "450")
    saved_on_h1(client, isolated_app_database, "invoice_composer", mine)
    lose(isolated_app_database, "removed")
    released = snapshot(reopened(client, "invoice_composer"))
    assert released["lines"][0] == {**mine["lines"][0], "description": "", "unit_amount": ""}


def test_a_line_naming_another_barns_quick_item_is_withheld_whole(client, isolated_app_database):
    """Only this barn's list is read: another barn's item is no item here, so the line is withheld as if gone."""
    seed(isolated_app_database)
    isolated_app_database.invoice_quick_items.insert_one(
        {"id": "qi-board", "barn_id": "barn_elsewhere", "description": "Something else", "unit_amount": 1.0})
    mine = edited("Full board, half of December", "450")
    saved_on_h1(client, isolated_app_database, "invoice_composer", mine)
    lose(isolated_app_database, "removed")
    released = snapshot(reopened(client, "invoice_composer"))
    assert released["lines"][0] == {**mine["lines"][0], "description": "", "unit_amount": ""}
