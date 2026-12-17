"""FD-27 for the service-request decision editors' private drafts (the lead on #1700, 17 Dec 2026, 7809720224).

A decision draft (``service_decision_portal`` and ``service_decision_notice``) is one per person per barn, and its form
holds the request it decides (``target_id``) and the person's own note. Saving a new snapshot that names a request the
person can't decide (``service_request_fence.decision_clause``) is refused as an id that does not exist, unless the
snapshot it replaces already named that same request. Opening, export and restore are unchanged: a draft from before a
removal opens with the person's own words, which FD-27 lets them keep, and can be changed, settled and cleared. Sending
a decision stays refused where it was, in the routes and the editor's adapters. Live, no switch.

Real app and MongoDB, with synthetic people, horses and requests."""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core import input_recovery as recovery
from core.auth import create_token

BARN = "barn_draft_fence"
USERS = {"mgr_removed": "barn_manager", "mgr_late": "barn_manager", "owner_f": "horse_owner", "rider_r": "rider"}
ADAPTERS = ("service_decision_portal", "service_decision_notice")
UNAVAILABLE = {"code": "recovery_denied", "message": "This service request is unavailable."}
CONTEXT = {"subject_id": BARN, "source_version": "everyday-editor:v1"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Draft Fence Barn", "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_fenced", "barn_id": BARN, "name": "Fenced", "status": "active", "owner_user_id": "owner_f",
         "removed_custodian_user_ids": ["mgr_removed"]},
        {"id": "h_open", "barn_id": BARN, "name": "Open", "status": "active", "owner_user_id": "owner_f"},
        {"id": "h_moved", "barn_id": "barn_elsewhere", "name": "Moved", "status": "active", "owner_user_id": "owner_f",
         "removed_custodian_user_ids": ["mgr_removed"]},
        {"id": "h_theirs", "barn_id": BARN, "name": "Theirs", "status": "active", "owner_user_id": "mgr_removed",
         "removed_custodian_user_ids": ["mgr_removed"]}])
    now = datetime.now(timezone.utc).isoformat()

    def request(rid, horse, by="rider_r"):
        row = {"id": rid, "barn_id": BARN, "type": "farrier", "details": "Shoes", "requested_by": by,
               "requester_name": by.title(), "status": "pending", "created_at": now}
        return {**row, "horse_id": horse, "horse_name": horse} if horse else row
    db.service_requests.insert_many([
        request("sr_fenced", "h_fenced"), request("sr_fenced2", "h_fenced"), request("sr_open", "h_open"),
        request("sr_open2", "h_open"), request("sr_open3", "h_open"), request("sr_open4", "h_open"),
        request("sr_moved", "h_moved"), request("sr_theirs", "h_theirs"), request("sr_no_horse", None),
        request("sr_mine", "h_fenced", by="mgr_removed")])
    return db


def remove(db, user, horse="h_fenced"):
    db.horses.update_one({"id": horse}, {"$addToSet": {"removed_custodian_user_ids": user}})


def open_draft(client, user, adapter="service_decision_portal"):
    return client.post("/api/recovery-drafts/open", headers=h(user), json={"adapter": adapter, **CONTEXT})


def opened_draft(client, user, adapter="service_decision_portal"):
    response = open_draft(client, user, adapter)
    assert response.status_code == 200, response.text
    return response.json()


class Draft:
    """The client's side of one private draft: each save carries the next revision and a fresh write id."""

    def __init__(self, client, user, opened):
        self.client, self.user, self.opened, self.revision, self.writes = client, user, opened, opened["revision"], 0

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

    def discard(self):
        return self.client.delete(f"/api/recovery-drafts/{self.opened['draft_id']}", headers=h(self.user),
                                  params={"expected_revision": self.revision})


def form(target, reason="Booked elsewhere", **extra):
    return {"form": {"target_id": target, "reason": reason}, **extra}


def answer(response):
    return response.status_code, response.json().get("detail")


def decide(client, user, adapter, action, target, request_id):
    source = client.get(f"/api/editor-sources/{adapter}", headers=h(user), params={"subject_id": BARN})
    assert source.status_code == 200, source.text
    return client.post(f"/api/editor-commands/{adapter}/{action}", headers=h(user), json={
        "request_id": request_id, "base_version": source.json()["source_version"], "context": CONTEXT,
        "data": {"target_id": target, "reason": ""}})


# ---------------- 1. a new name is refused: a first snapshot, and a change of target ----------------

@pytest.mark.parametrize("adapter", ADAPTERS)
def test_a_first_snapshot_naming_a_fenced_request_is_refused_as_an_unknown_id(client, db, adapter):
    draft = Draft(client, "mgr_removed", opened_draft(client, "mgr_removed", adapter))
    assert answer(draft.save(form("sr_fenced"))) == (404, UNAVAILABLE)
    assert answer(draft.save(form("sr_no_such_request"))) == (404, UNAVAILABLE)   # the same words
    assert answer(draft.save(form(" sr_open"))) == (404, UNAVAILABLE)   # looked up exactly as given
    assert draft.save(form("sr_open")).status_code == 200


def test_a_change_from_one_target_to_a_fenced_one_is_refused(client, db):
    draft = Draft(client, "mgr_removed", opened_draft(client, "mgr_removed"))
    assert draft.save(form("sr_open")).status_code == 200
    assert answer(draft.save(form("sr_fenced"))) == (404, UNAVAILABLE)
    assert draft.save(form("sr_open2")).status_code == 200   # another request they may decide


@pytest.mark.parametrize("target,allowed", [
    ("sr_no_horse", True),    # a request that names no horse is fenced from nobody
    ("sr_theirs", True),      # a horse they own is never fenced from them (FD-28)
    ("sr_moved", False),      # the fence follows the horse to another barn
    ("sr_mine", False),       # their own request on that horse: a decision is the barn's act, not what they sent
])
def test_what_a_removed_person_may_newly_name_follows_the_decision_fence(client, db, target, allowed):
    saved = Draft(client, "mgr_removed", opened_draft(client, "mgr_removed")).save(form(target))
    assert (saved.status_code == 200) if allowed else (answer(saved) == (404, UNAVAILABLE)), saved.text


# ---------------- 2. a draft from before the removal opens, and its words can be changed ----------------

@pytest.mark.parametrize("adapter", ADAPTERS)
def test_a_draft_from_before_the_removal_opens_and_its_words_can_be_changed_and_saved(client, db, adapter):
    draft = Draft(client, "mgr_late", opened_draft(client, "mgr_late", adapter))
    assert draft.save(form("sr_fenced", reason="First words")).status_code == 200
    remove(db, "mgr_late")
    reopened = open_draft(client, "mgr_late", adapter)
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["draft_id"] == draft.opened["draft_id"]
    assert client.get(f"/api/recovery-drafts/{draft.opened['draft_id']}", headers=h("mgr_late")).status_code == 200
    assert draft.save(form("sr_fenced", reason="Second words")).status_code == 200   # the same request, kept
    exported = client.get(f"/api/recovery-drafts/{draft.opened['draft_id']}/export", headers=h("mgr_late"))
    assert exported.status_code == 200, exported.text                                 # export stays as it was


# ---------------- 3. once the target is cleared and saved, naming it again is a new name ----------------

def test_once_cleared_naming_the_fenced_request_again_is_a_new_name(client, db):
    draft = Draft(client, "mgr_late", opened_draft(client, "mgr_late"))
    assert draft.save(form("sr_fenced")).status_code == 200
    remove(db, "mgr_late")
    assert draft.save(form("")).status_code == 200
    assert answer(draft.save(form("sr_fenced"))) == (404, UNAVAILABLE)


# ---------------- 4. a decision still being sent when the owner removed them ----------------

@pytest.mark.parametrize("adapter", ADAPTERS)
@pytest.mark.parametrize("arrived", [True, False], ids=["it went through", "it never arrived"])
def test_a_decision_being_sent_at_the_removal_settles_and_the_draft_then_clears(client, db, arrived, adapter):
    operation = "draft-approve-0001"
    draft = Draft(client, "mgr_late", opened_draft(client, "mgr_late", adapter))
    held = {"request_id": operation, "action": "approve", "state": "pending"}
    assert draft.save(form("sr_fenced", pendingCreate=held)).status_code == 200
    if arrived:
        assert decide(client, "mgr_late", adapter, "approve", "sr_fenced", operation).status_code == 200
    remove(db, "mgr_late")
    assert open_draft(client, "mgr_late", adapter).status_code == 200   # the screen still opens
    receipt = f"/api/editor-commands/{adapter}/approve/{operation}"
    checked = client.get(receipt, headers=h("mgr_late"))           # the person checks it
    if arrived:
        assert checked.status_code == 200 and checked.json()["state"] == "completed", checked.text
    else:
        assert answer(checked)[0] == 404 and checked.json()["detail"]["code"] == "editor_receipt_unknown"
        withdrawn = client.post(receipt.rsplit("/", 1)[0] + "/withdraw", headers=h("mgr_late"), json={
            "request_id": operation, "barn_id": BARN, "context": CONTEXT})
        assert withdrawn.status_code == 200, withdrawn.text
        assert db.service_requests.find_one({"id": "sr_fenced"})["status"] == "pending"   # never decided
    assert draft.save(form("sr_fenced")).status_code == 200        # it settles: the held action taken out, the
    #                                                                   request kept, as the client saves it
    cleared = draft.discard()
    assert cleared.status_code == 200 and cleared.json()["discarded"] is True, cleared.text


# ---------------- 5. after the removal, both screens decide on another horse ----------------

@pytest.mark.parametrize("adapter", ADAPTERS)
def test_after_the_removal_both_screens_still_decide_a_request_on_another_horse(client, db, adapter):
    draft = Draft(client, "mgr_late", opened_draft(client, "mgr_late", adapter))
    assert draft.save(form("sr_fenced", reason="Before")).status_code == 200
    remove(db, "mgr_late")
    assert open_draft(client, "mgr_late", adapter).status_code == 200
    approve, decline = (("sr_open", "sr_open2") if adapter == ADAPTERS[0] else ("sr_open3", "sr_open4"))
    assert decide(client, "mgr_late", adapter, "approve", approve, f"{adapter[-6:]}-approve-1").status_code == 200
    assert decide(client, "mgr_late", adapter, "decline", decline, f"{adapter[-6:]}-decline-1").status_code == 200
    statuses = {r["id"]: r["status"] for r in db.service_requests.find({"id": {"$in": [approve, decline]}})}
    assert statuses == {approve: "approved", decline: "declined"}
    fenced = decide(client, "mgr_late", adapter, "approve", "sr_fenced", f"{adapter[-6:]}-approve-2")
    assert fenced.status_code == 409   # the fenced request itself is still refused where it was
