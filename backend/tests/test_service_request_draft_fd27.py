"""The service-request editor's private draft and its horse (the lead on #1700, 17 Dec 2026, 7809720224).

The editor keeps one draft per person per barn, and its form names a horse (``horse_id``). On ``main`` a saved draft
naming a horse the person can no longer ask about (its owner removed them, FD-27, or their lease ended) is refused on
every open, so they can ask for nothing on any horse. Now, as for the decision drafts, the horse is asked only of a new
name: a new snapshot whose horse differs from the one it replaces is refused as before (the horse in the barn and not
fenced from them, then ``authorize_horse``), and opening, export and restore are not refused over it. The request
itself is still refused by ``create_preflight``. Live, no switch.

Real app and MongoDB, with synthetic people and horses."""
from __future__ import annotations

import secrets

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core import input_recovery as recovery
from core import leasee_grants as fd08
from core.auth import create_token

BARN = "barn_sr_draft"
USERS = {"tr_late": "trainer", "rider_lease": "rider", "owner_f": "horse_owner"}
CONTEXT = {"subject_id": BARN, "source_version": "everyday-editor:v1"}
UNAVAILABLE = {"code": "recovery_denied", "message": "This recovery context is unavailable."}
ADAPTER = "service_request_editor"


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Request Draft Barn", "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_fenced", "barn_id": BARN, "name": "Fenced", "status": "active", "owner_user_id": "owner_f"},
        {"id": "h_open", "barn_id": BARN, "name": "Open", "status": "active", "owner_user_id": "owner_f"},
        {"id": "h_leased", "barn_id": BARN, "name": "Leased", "status": "active", "owner_user_id": "owner_f",
         fd08.HORSE_FIELD: ["rider_lease"]},
        {"id": "h_away", "barn_id": "barn_elsewhere", "name": "Away", "status": "active", "owner_user_id": "owner_f"}])
    db[fd08.COLLECTION].insert_one({"id": "lease_1", "horse_id": "h_leased", "barn_id": BARN,
                                    "grant_type": fd08.GRANT_TYPE, "grantee_user_id": "rider_lease",
                                    "status": fd08.STATUS_ACTIVE})
    return db


def remove(db, user, horse="h_fenced"):
    db.horses.update_one({"id": horse}, {"$addToSet": {"removed_custodian_user_ids": user}})


def open_draft(client, user):
    return client.post("/api/recovery-drafts/open", headers=h(user), json={"adapter": ADAPTER, **CONTEXT})


class Draft:
    def __init__(self, client, user):
        opened = open_draft(client, user)
        assert opened.status_code == 200, opened.text
        self.client, self.user, self.opened = client, user, opened.json()
        self.revision, self.writes = self.opened["revision"], 0

    def save(self, payload):
        self.writes += 1
        nonce = secrets.token_bytes(12)
        aad = recovery.canonical({**self.opened["binding"], "revision": self.revision + 1})
        cipher = AESGCM(recovery.unb64(self.opened["key_b64"])).encrypt(nonce, recovery.canonical(payload), aad)
        response = self.client.put(f"/api/recovery-drafts/{self.opened['draft_id']}", headers=h(self.user), json={
            "expected_revision": self.revision, "write_id": f"write-{self.writes:04d}", "nonce_b64": recovery.b64(nonce),
            "ciphertext_b64": recovery.b64(cipher)})
        if response.status_code == 200:
            self.revision = response.json()["revision"]
        return response


def form(horse, details="Clip before the show"):
    return {"form": {"horse_id": horse, "type": "grooming", "details": details}}


def answer(response):
    return response.status_code, response.json().get("detail")


def create(client, user, horse, request_id):
    source = client.get(f"/api/editor-sources/{ADAPTER}", headers=h(user), params={"subject_id": BARN})
    assert source.status_code == 200, source.text
    return client.post(f"/api/editor-commands/{ADAPTER}/create", headers=h(user), json={
        "request_id": request_id, "base_version": source.json()["source_version"], "context": CONTEXT,
        "data": {"horse_id": horse, "type": "grooming", "details": "Clip before the show"}})


def test_a_new_name_of_a_horse_they_were_removed_from_or_from_another_barn_is_refused(client, db):
    remove(db, "tr_late")
    draft = Draft(client, "tr_late")
    assert answer(draft.save(form("h_fenced"))) == (404, UNAVAILABLE)
    assert answer(draft.save(form("h_away"))) == (404, UNAVAILABLE)
    assert draft.save(form("h_open")).status_code == 200
    assert answer(draft.save(form("h_fenced"))) == (404, UNAVAILABLE)   # a change of horse is a new name


def test_a_draft_from_before_the_removal_opens_keeps_its_words_and_the_request_itself_is_still_refused(client, db):
    draft = Draft(client, "tr_late")
    assert draft.save(form("h_fenced", details="First words")).status_code == 200
    remove(db, "tr_late")
    reopened = open_draft(client, "tr_late")
    assert reopened.status_code == 200, reopened.text
    assert draft.save(form("h_fenced", details="Second words")).status_code == 200   # the same horse, kept
    sent = create(client, "tr_late", "h_fenced", "srdraft-create-0001")
    assert sent.status_code == 404, sent.text            # create_preflight still refuses the request itself
    assert db.service_requests.count_documents({}) == 0
    assert create(client, "tr_late", "h_open", "srdraft-create-0002").status_code == 200   # any other horse
    assert draft.save(form("")).status_code == 200
    assert answer(draft.save(form("h_fenced"))) == (404, UNAVAILABLE)   # cleared, then named again: a new name


def test_a_lease_that_ended_does_not_lock_the_form_and_its_horse_is_not_named_anew(client, db):
    draft = Draft(client, "rider_lease")
    assert draft.save(form("h_leased")).status_code == 200
    db[fd08.COLLECTION].update_one({"id": "lease_1"}, {"$set": {"status": fd08.STATUS_REVOKED}})
    assert open_draft(client, "rider_lease").status_code == 200
    assert draft.save(form("h_leased", details="Kept")).status_code == 200
    assert draft.save(form("")).status_code == 200
    assert answer(draft.save(form("h_leased"))) == (404, "Horse not found")   # authorize_horse, as before
