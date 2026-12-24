"""Private-recovery boundaries, with no provider calls or domain writes."""
import asyncio
import base64
from copy import deepcopy
import json
import secrets
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError, OperationFailure

from core import input_recovery as recovery
from routes.input_recovery import build_router

MANAGER = {"id": "manager", "barn_id": "barn", "role": "barn_manager"}


class Collection:
    def __init__(self):
        self.rows = []

    @staticmethod
    def matches(row, query):
        return all(any(Collection.matches(row, item) for item in value) if key == '$or'
                   else row.get(key) == value for key, value in query.items())

    def find(self, query, *args, **kwargs):
        rows = deepcopy([row for row in self.rows if self.matches(row, query)])
        async def to_list(length=None):
            return rows if length is None else rows[:length]
        return SimpleNamespace(to_list=to_list)

    async def create_index(self, *args, **kwargs):
        pass

    async def find_one(self, query, *args, **kwargs):
        return deepcopy(next((r for r in self.rows if self.matches(r, query)), None))

    async def insert_one(self, row):
        if any(r.get("scope_key") == row.get("scope_key") and r.get("state") == row.get("state") == "active" for r in self.rows):
            raise DuplicateKeyError("active scope collision")
        self.rows.append(deepcopy(row))

    async def update_one(self, query, update):
        row = next((r for r in self.rows if self.matches(r, query)), None)
        if row is None:
            return SimpleNamespace(matched_count=0)
        row.update(deepcopy(update.get("$set", {})))
        for key, value in update.get("$inc", {}).items():
            row[key] = row.get(key, 0) + value
        return SimpleNamespace(matched_count=1)

    async def find_one_and_update(self, query, update, **kwargs):
        old = await self.find_one(query)
        if old is None:
            return None
        await self.update_one(query, update)
        return await self.find_one({"_id": old["_id"]})


class Db(dict):
    def __getitem__(self, key):
        if key not in self:
            self[key] = Collection()
        return super().__getitem__(key)

    def __getattr__(self, key):
        return self[key]


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
    monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "test-v1")
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"test-v1": recovery.b64(bytes(range(32)))}))
    monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", "test-only-not-production-authority")


def client(db=None, user=None):
    db = db if db is not None else Db()
    actor = deepcopy(user or MANAGER)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=lambda: actor), prefix="/api")
    return TestClient(app), db, actor


def open_draft(c, adapter="invoice_composer", **context):
    response = c.post("/api/recovery-drafts/open", json={"adapter": adapter, **context})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store, private"
    return response.json()


def encrypted(opened, payload, *, revision=None, write_id="write-test-1", binding=None):
    revision = opened["revision"] if revision is None else revision
    nonce = secrets.token_bytes(12)
    aad = recovery.canonical({**(binding or opened["binding"]), "revision": revision + 1})
    cipher = AESGCM(recovery.unb64(opened["key_b64"])).encrypt(nonce, recovery.canonical(payload), aad)
    return {"expected_revision": revision, "write_id": write_id, "nonce_b64": recovery.b64(nonce), "ciphertext_b64": recovery.b64(cipher)}


def put(c, opened, body):
    return c.put(f'/api/recovery-drafts/{opened["draft_id"]}', json=body)


def test_incomplete_private_input_roundtrips_without_plaintext_storage_or_domain_effect():
    c, db, _ = client()
    opened = open_draft(c)
    payload = {"form": {"owner_id": "", "notes": "private unfinished account note"},
               "lines": [{"id": "line1", "description": "not complete", "quantity": "0", "unit_amount": "", "placeholder": False}], "open": True}
    saved = put(c, opened, encrypted(opened, payload))
    assert saved.status_code == 200 and saved.json()["revision"] == 1
    reopened = open_draft(c)
    assert reopened["draft_id"] == opened["draft_id"] and reopened["key_b64"] == opened["key_b64"]
    snap = reopened["snapshot"]
    decrypted = AESGCM(recovery.unb64(reopened["key_b64"])).decrypt(recovery.unb64(snap["nonce_b64"]), recovery.unb64(snap["ciphertext_b64"]), recovery.canonical({**reopened["binding"], "revision": 1}))
    assert json.loads(decrypted) == payload
    stored = json.dumps(db[recovery.COLLECTION].rows)
    assert "private unfinished account note" not in stored
    assert opened["key_b64"] not in stored
    assert set(db) == {recovery.COLLECTION}


@pytest.mark.parametrize("setting,value", [
    ("INPUT_RECOVERY_ENABLED", "false"), ("INPUT_RECOVERY_RETENTION_POLICY_ID", ""),
    ("INPUT_RECOVERY_KEYRING_JSON", "{}"), ("INPUT_RECOVERY_KEYRING_JSON", '{"test-v1":"broken"}'),
    ("INPUT_RECOVERY_ACTIVE_KEY_ID", "missing"),
])
def test_unconfigured_recovery_fails_closed_without_draft_write(monkeypatch, setting, value):
    monkeypatch.setenv(setting, value)
    c, db, _ = client()
    response = c.post("/api/recovery-drafts/open", json={"adapter": "invoice_composer"})
    assert response.status_code == 503
    assert db[recovery.COLLECTION].rows == []


@pytest.mark.parametrize("change", [{"id": "other"}, {"barn_id": "other-barn"}, {"role": "horse_owner"}, {"minor_status": "under_13"}, {"account_status": "deleted"}, {"account_status": "disabled"}, {"disabled": True}, {"status": "suspended"}])
def test_current_identity_and_authority_rechecked_before_key_release(change):
    c, db, user = client()
    opened = open_draft(c)
    user.update(change)
    denied = c.get(f'/api/recovery-drafts/{opened["draft_id"]}')
    assert denied.status_code in {403, 404}
    assert "key_b64" not in denied.text and "snapshot" not in denied.text


def test_exact_retry_is_receipt_replay_changed_body_and_stale_revision_are_conflicts():
    c, db, _ = client()
    opened = open_draft(c)
    body = encrypted(opened, {"form": {"notes": "first"}})
    assert put(c, opened, body).status_code == 200
    assert put(c, opened, body).json()["replayed"] is True
    assert put(c, opened, encrypted(opened, {"form": {"notes": "changed"}})).status_code == 409
    stale = put(c, opened, encrypted(opened, {"form": {"notes": "another tab"}}, write_id="other-tab"))
    assert stale.status_code == 409 and stale.json()["detail"]["current_revision"] == 1
    assert db[recovery.COLLECTION].rows[0]["revision"] == 1


@pytest.mark.parametrize("payload", [
    {"form": {"password": "must not persist"}}, {"form": {"unknown_field": 1}},
    {"lines": [{"description": "x", "access_token": "private"}]}, {"officialSaveChecked": True},
])
def test_registered_schema_refuses_credentials_and_unregistered_fields(payload):
    c, db, _ = client()
    opened = open_draft(c)
    assert put(c, opened, encrypted(opened, payload)).status_code == 422
    assert db[recovery.COLLECTION].rows[0]["snapshot"] is None


def test_ciphertext_binding_and_integrity_are_checked():
    c, db, _ = client()
    opened = open_draft(c)
    wrong = encrypted(opened, {"form": {}}, binding={**opened["binding"], "barn_id": "wrong"})
    assert put(c, opened, wrong).status_code == 422
    body = encrypted(opened, {"form": {}})
    body["ciphertext_b64"] = recovery.b64(bytes(len(recovery.unb64(body["ciphertext_b64"]))))
    assert put(c, opened, body).status_code == 422
    assert db[recovery.COLLECTION].rows[0]["revision"] == 0


def test_discard_tombstones_only_and_does_not_destroy_key_or_invent_expiry():
    c, db, _ = client()
    opened = open_draft(c)
    route = f'/api/recovery-drafts/{opened["draft_id"]}'
    assert c.delete(route, params={"expected_revision": 1}).status_code == 409
    assert c.delete(route, params={"expected_revision": 0}).json()["discarded"]
    assert c.delete(route, params={"expected_revision": 0}).json()["discarded"]
    assert c.get(route).status_code == 404
    assert open_draft(c)["draft_id"] != opened["draft_id"]
    tombstone = db[recovery.COLLECTION].rows[0]
    assert tombstone["wrapped_key"] and tombstone["state"] == "discarded"
    assert "expires_at" not in tombstone


def test_uncertain_submission_cannot_be_discarded_until_reconciled_marker_cleared():
    c, db, _ = client()
    opened = open_draft(c)
    body = encrypted(opened, {"pendingCreate": {"phase": "uncertain", "request_id": "command-one", "body": {}}})
    assert put(c, opened, body).status_code == 200
    route = f'/api/recovery-drafts/{opened["draft_id"]}'
    assert c.delete(route, params={"expected_revision": 1}).json()["detail"]["code"] == "recovery_submission_unresolved"
    assert put(c, opened, encrypted(opened, {"pendingCreate": None}, revision=1, write_id="clear-marker")).status_code == 200
    assert c.delete(route, params={"expected_revision": 2}).status_code == 200


def test_old_wrapping_key_must_remain_available_after_rotation(monkeypatch):
    c, db, _ = client()
    opened = open_draft(c)
    ring = {"test-v1": recovery.b64(bytes(range(32))), "test-v2": recovery.b64(secrets.token_bytes(32))}
    monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "test-v2")
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps(ring))
    assert open_draft(c)["key_b64"] == opened["key_b64"]
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"test-v2": ring["test-v2"]}))
    assert c.get(f'/api/recovery-drafts/{opened["draft_id"]}').status_code == 503


def test_owner_relationship_revocation_withholds_recovery_key():
    c, db, _ = client(user={"id": "owner", "barn_id": "barn", "role": "horse_owner"})
    db.horses.rows.append({"id": "horse", "barn_id": "barn", "owner_id": "owner"})
    opened = open_draft(c, "owner_request", subject_id="horse")
    assert put(c, opened, encrypted(opened, {"request_type": "question", "preferred_contact": "app", "message": "Private request"})).status_code == 200
    db.horses.rows[0]["owner_id"] = "new-owner"
    assert c.get(f'/api/recovery-drafts/{opened["draft_id"]}').status_code == 404


def test_an_owner_request_saying_what_the_appointment_is_saves_as_a_draft():
    c, db, _ = client(user={"id": "owner", "barn_id": "barn", "role": "horse_owner"})
    db.horses.rows.append({"id": "horse", "barn_id": "barn", "owner_id": "owner"})
    opened = open_draft(c, "owner_request", subject_id="horse")
    fields = {"request_type": "appointment_request", "preferred_contact": "app", "message": "Please check water"}
    snapshot = {**fields, "submission": {"state": "unknown", "request_id": "owner-request-stable-id", "body": {**fields, "service_type": "care"}}}
    assert put(c, opened, encrypted(opened, snapshot)).status_code == 200


def test_owner_request_frozen_command_survives_until_receipt_is_reconciled():
    c, db, _ = client(user={"id": "owner", "barn_id": "barn", "role": "horse_owner"})
    db.horses.rows.append({"id": "horse", "barn_id": "barn", "owner_id": "owner"})
    opened = open_draft(c, "owner_request", subject_id="horse")
    fields = {"request_type": "question", "preferred_contact": "app", "message": "Please check water"}
    snapshot = {**fields, "submission": {"state": "unknown", "request_id": "owner-request-stable-id", "body": fields}}
    assert put(c, opened, encrypted(opened, snapshot)).status_code == 200
    route = f'/api/recovery-drafts/{opened["draft_id"]}'
    assert c.delete(route, params={"expected_revision": 1}).status_code == 409
    assert c.get(route).status_code == 200
    assert put(c, opened, encrypted(opened, {**fields, "submission": None}, revision=1, write_id="known-receipt-cleanup")).status_code == 200
    assert c.delete(route, params={"expected_revision": 2}).status_code == 200
    assert "service_requests" not in db


def test_private_completion_marker_keeps_key_and_allows_fresh_input_without_domain_effect():
    c, db, _ = client()
    opened = open_draft(c)
    pending = {"form": {"notes": "submitted private input"}, "pendingCreate": {"request_id": "known-domain-command"}}
    assert put(c, opened, encrypted(opened, pending)).status_code == 200
    marker = {"_recovery_completed": True}
    assert put(c, opened, encrypted(opened, marker, revision=1, write_id="private-complete")).status_code == 200
    reopened = open_draft(c)
    assert reopened["draft_id"] == opened["draft_id"] and reopened["key_b64"] == opened["key_b64"]
    assert reopened["revision"] == 2
    assert db[recovery.COLLECTION].rows[0]["state"] == "active"
    assert "_recovery_completed" not in json.dumps(db[recovery.COLLECTION].rows)
    assert set(db) == {recovery.COLLECTION}
    late_old_writer = encrypted(opened, {"form": {"notes": "late offline branch"}}, revision=1, write_id="late-branch")
    assert put(c, opened, late_old_writer).status_code == 409
    assert put(c, opened, encrypted(opened, {"form": {"notes": "next input"}}, revision=2, write_id="next-draft")).status_code == 200


def test_private_completion_marker_cannot_overwrite_newer_branch_or_bypass_subject_authority():
    c, db, _ = client(user={"id": "owner", "barn_id": "barn", "role": "horse_owner"})
    db.horses.rows.append({"id": "horse", "barn_id": "barn", "owner_id": "owner"})
    opened = open_draft(c, "owner_request", subject_id="horse")
    assert put(c, opened, encrypted(opened, {"message": "other tab's new input"})).status_code == 200
    assert put(c, opened, encrypted(opened, {"_recovery_completed": True}, write_id="stale-marker")).status_code == 409
    db.horses.rows[0]["owner_id"] = "new-owner"
    assert put(c, opened, encrypted(opened, {"_recovery_completed": True}, revision=1, write_id="revoked-marker")).status_code == 404
    assert c.get(f'/api/recovery-drafts/{opened["draft_id"]}').status_code == 404


def test_private_completion_marker_has_one_strict_shape_for_registered_adapters_only():
    from fastapi import HTTPException
    for adapter in recovery.FIELDS:
        recovery.validate_payload(adapter, {"_recovery_completed": True})
    for payload in ({"_recovery_completed": False}, {"_recovery_completed": 1}, {"_recovery_completed": "true"},
                    {"_recovery_completed": True, "form": {}}, {"_recovery_completed": True, "pendingCreate": None}):
        with pytest.raises(HTTPException) as rejected:
            recovery.validate_payload("invoice_composer", payload)
        assert rejected.value.status_code == 422
    with pytest.raises(HTTPException) as unknown:
        recovery.validate_payload("unregistered_adapter", {"_recovery_completed": True})
    assert unknown.value.status_code == 422


def test_daily_check_types_are_distinct_and_experience_revocation_is_rechecked():
    c, db, user = client(user={"id": "groom", "barn_id": "barn", "role": "groom", "experience_level": "advanced"})
    db.horses.rows.append({"id": "horse", "barn_id": "barn"})
    db.horse_care_profiles.rows.append({"horse_id": "horse", "handling_behavior": {"required_staff_experience_level": "advanced"}})
    feed = open_draft(c, "care_daily_check", subject_id="horse", source_version="check_type:feed")
    general = open_draft(c, "care_daily_check", subject_id="horse", source_version="check_type:general")
    assert feed["draft_id"] != general["draft_id"]
    assert put(c, feed, encrypted(feed, {"check_type": "general"})).status_code == 422
    user["experience_level"] = "novice"
    assert c.get(f'/api/recovery-drafts/{feed["draft_id"]}').status_code == 403
    assert c.get(f'/api/recovery-drafts/{general["draft_id"]}').status_code == 200


def test_amendment_recovery_rejects_newer_official_version():
    c, db, _ = client()
    db.horses.rows.append({"id": "horse", "barn_id": "barn"})
    db.horse_daily_check_logs.rows.append({"id": "check", "horse_id": "horse", "barn_id": "barn", "check_type": "general"})
    opened = open_draft(c, "care_daily_check", subject_id="horse", record_id="check", source_version="original")
    db.horse_daily_check_logs.rows[0]["amended_at"] = "newer"
    response = c.get(f'/api/recovery-drafts/{opened["draft_id"]}')
    assert response.status_code == 409 and "key_b64" not in response.text


def test_storage_failure_does_not_claim_preservation():
    c, db, _ = client()
    opened = open_draft(c)
    async def broken(*args, **kwargs):
        raise OperationFailure("synthetic unavailable store")
    db[recovery.COLLECTION].update_one = broken
    result = put(c, opened, encrypted(opened, {"form": {"notes": "still unsaved"}}))
    assert result.status_code == 503 and result.json()["detail"]["code"] == "recovery_storage_unavailable"
    assert db[recovery.COLLECTION].rows[0]["snapshot"] is None


@pytest.mark.parametrize("adapter,role", [("quick_add_owner", "trainer"), ("quick_add_rider", "horse_owner"), ("ai_intake", "groom"), ("care_daily_check", "horse_owner"), ("owner_request", "trainer")])
def test_unavailable_adapters_do_not_expand_current_role_grants(adapter, role):
    c, db, _ = client(user={"id": "actor", "barn_id": "barn", "role": role})
    db.horses.rows.append({"id": "horse", "barn_id": "barn"})
    result = c.post("/api/recovery-drafts/open", json={"adapter": adapter, "subject_id": "horse", "source_version": "check_type:general"})
    assert result.status_code in {403, 404}
    assert not db[recovery.COLLECTION].rows


def test_ai_unconfirmed_output_context_requires_current_job_version():
    from routes.ai_assistant import _output_version
    c, db, _ = client()
    job = {"id": "job", "user_id": "manager", "barn_id": "barn", "draft_result": {"draft_tasks": [{"title": "Check fence"}]}}
    db.ai_draft_jobs.rows.append(job)
    opened = open_draft(c, "ai_review", record_id="job", source_version=_output_version(job))
    assert put(c, opened, encrypted(opened, {"reviewNote": "unconfirmed correction", "candidateEdits": {"0": {"quantity": 0}}, "candidateDisposition": {"0": "corrected"}})).status_code == 200
    assert not db.get("ai_draft_reviews") and not db.get("inventory")
    job["draft_result"] = {"draft_tasks": [{"title": "Changed"}]}
    assert c.get(f'/api/recovery-drafts/{opened["draft_id"]}').status_code == 409

    history = c.get(f'/api/recovery-drafts/{opened["draft_id"]}/ai-history')
    assert history.status_code == 200, history.text
    data = history.json()
    assert data["historical"] and data["read_only"] and data["unconfirmed"]
    assert data["official_action"] is False
    assert data["original_output"]["draft_result"]["draft_tasks"][0]["title"] == "Check fence"
    assert data["private_input"] == {"reviewNote": "unconfirmed correction", "candidateEdits": {"0": {"quantity": 0}}}
    assert "candidateDisposition" not in data["private_input"] and "key_b64" not in data
    assert history.headers["cache-control"] == "no-store, private"
    job["deleted_at"] = "2026-10-31T00:00:00+00:00"  # FF-38-R014: no historical draft of a removed output
    assert c.get(f'/api/recovery-drafts/{opened["draft_id"]}/ai-history').status_code == 404
    job.pop("deleted_at")
    assert put(c, opened, encrypted(opened, {"reviewNote": "stale write"}, revision=1)).status_code == 409
    stored = json.dumps(db[recovery.COLLECTION].rows)
    assert "Check fence" not in stored and "unconfirmed correction" not in stored
    assert not db.get("ai_draft_reviews") and not db.get("inventory")

    # Older retained rows may lack original suggestions; report that limit.
    saved = db[recovery.COLLECTION].rows[0]
    envelope = saved.pop("ai_original_output")
    legacy = c.get(f'/api/recovery-drafts/{opened["draft_id"]}/ai-history').json()
    assert legacy["original_output_available"] is False and legacy["private_input"] == data["private_input"]
    saved["ai_original_output"] = {**envelope, "ciphertext_b64": recovery.b64(b"invalid")}
    assert c.get(f'/api/recovery-drafts/{opened["draft_id"]}/ai-history').status_code == 422
    saved["ai_original_output"] = envelope
    _, _, actor = client(db=db, user={**MANAGER, "id": "other"})
    denied, _, _ = client(db=db, user=actor)
    assert denied.get(f'/api/recovery-drafts/{opened["draft_id"]}/ai-history').status_code == 404
    revoked, _, _ = client(db=db, user={**MANAGER, "role": "groom"})
    assert revoked.get(f'/api/recovery-drafts/{opened["draft_id"]}/ai-history').status_code == 403


@pytest.mark.parametrize("adapter,field,value", [
    ("quick_add_owner", "full_name", "Incomplete"),
    ("quick_add_rider", "age", ""),
    ("quick_add_inventory", "quantity", "0"),
    ("quick_add_equipment", "location", "Rack 3"),
    ("quick_add_medication_logs", "dosage", "Unconfirmed note"),
    ("quick_add_document_template", "provider_template_id", "draft-template-reference"),
    ("quick_add_document_scans", "file_url", ""),
])
def test_registered_quick_add_preserves_raw_incomplete_input_without_command(adapter, field, value):
    c, db, _ = client()
    opened = open_draft(c, adapter)
    assert put(c, opened, encrypted(opened, {"form": {field: value}, "submission": {"state": "unknown", "started_at": "test"}})).status_code == 200
    assert c.delete(f'/api/recovery-drafts/{opened["draft_id"]}', params={"expected_revision": 1}).status_code == 409
    assert set(db) == {recovery.COLLECTION}


def test_invoice_pending_send_receipts_block_discard_and_ask_only_a_new_invoice():
    """Add forms PR 4: an invoice that left the barn no longer locks the draft; one newly added is asked."""
    c, db, _ = client()
    db.invoices.rows.extend([{"id": "one", "barn_id": "barn"}, {"id": "two", "barn_id": "barn"}])
    opened = open_draft(c, "invoice_send_attempts")
    payload = {"attempts": {"one": {"request_id": "same-command"}, "two": {"request_id": "other-command", "due_date": "2026-12-01"}}}
    body = encrypted(opened, payload)
    assert put(c, opened, body).status_code == 200
    assert c.delete(f'/api/recovery-drafts/{opened["draft_id"]}', params={"expected_revision": 1}).status_code == 409
    db.invoices.rows[1]["barn_id"] = "other"
    assert c.get(f'/api/recovery-drafts/{opened["draft_id"]}').status_code == 200
    assert put(c, opened, body).json()["replayed"] is True
    added = {"attempts": {**payload["attempts"], "three": {"request_id": "third-command"}}}
    assert put(c, opened, encrypted(opened, added, revision=1, write_id="write-test-2")).status_code == 404


def test_handoff_staff_ids_are_asked_only_of_a_new_name():
    """Add forms PR 3: a staff member who stops holding a staff role no longer locks the draft; naming a non-staff
    member anew is refused."""
    c, db, _ = client()
    db.users.rows.extend([{"id": "out", "barn_id": "barn", "role": "groom"},
                          {"id": "in", "barn_id": "barn", "role": "trainer"},
                          {"id": "owner", "barn_id": "barn", "role": "horse_owner"}])
    opened = open_draft(c, "quick_add_handoff_reports")
    payload = {"form": {"outgoing_staff_user_id": "out", "incoming_staff_user_id": "in", "priority": "high", "status": "draft"}}
    assert put(c, opened, encrypted(opened, payload)).status_code == 200
    db.users.rows[1]["role"] = "horse_owner"
    reopened = c.get(f'/api/recovery-drafts/{opened["draft_id"]}')
    assert reopened.status_code == 200
    kept = {"form": {**payload["form"], "priority": "normal"}}
    assert put(c, opened, encrypted(opened, kept, revision=1, write_id="write-test-2")).status_code == 200
    anew = {"form": {**payload["form"], "incoming_staff_user_id": "owner"}}
    assert put(c, opened, encrypted(opened, anew, revision=2, write_id="write-test-3")).status_code == 404


def test_training_plan_trainer_cannot_restore_another_trainer_assignment():
    c, db, _ = client(user={"id": "trainer", "barn_id": "barn", "role": "trainer"})
    opened = open_draft(c, "quick_add_training_plans")
    assert put(c, opened, encrypted(opened, {"form": {"trainer_user_id": "someone-else"}})).status_code == 403


@pytest.mark.parametrize("adapter,role", [
    ("quick_add_inventory", "trainer"), ("quick_add_lesson", "groom"),
    ("quick_add_document_template", "trainer"), ("quick_add_document_request", "horse_owner"),
    ("quick_add_expenses", "trainer"), ("quick_add_integrations", "groom"),
])
def test_new_recovery_adapters_reuse_existing_command_permissions(adapter, role):
    c, db, _ = client(user={"id": "actor", "barn_id": "barn", "role": role})
    assert c.post("/api/recovery-drafts/open", json={"adapter": adapter}).status_code == 403
    assert db[recovery.COLLECTION].rows == []


def test_pinned_module_fields_and_write_permissions_match_current_command_source():
    import ast
    from pathlib import Path
    tree = ast.parse((Path(__file__).parents[1] / "routes/backlog.py").read_text())
    table = next(n.value for n in tree.body if isinstance(n, ast.AnnAssign) and getattr(n.target, "id", None) == "MODULES")
    source = {ast.literal_eval(key): call for key, call in zip(table.keys, table.values)}
    for name, registered in recovery._MODULES.items():
        call = source[name]
        assert registered["write_permission"] == ast.literal_eval(call.args[5])
        fields = [next(ast.literal_eval(v) for k, v in zip(field.keys, field.values) if ast.literal_eval(k) == "key") for field in call.args[6].elts]
        assert registered["fields"] == fields
    assert "quick_add_group_messaging" not in recovery.FIELDS
    assert "quick_add_staff_tasks" not in recovery.FIELDS
    assert "quick_add_owner_updates" not in recovery.FIELDS
    assert "quick_add_supply_inventory" not in recovery.FIELDS


def _require_local_test_mongo(uri):
    from urllib.parse import urlsplit
    try:
        target = urlsplit(uri)
        valid = (target.scheme == "mongodb" and target.hostname in {"127.0.0.1", "localhost", "::1"}
                 and not target.username and not target.password and "," not in target.netloc
                 and (target.port is None or 0 < target.port <= 65535))
    except ValueError:
        valid = False
    assert valid, "Only an explicit credential-free single loopback Mongo test server is allowed"


@pytest.mark.parametrize("uri", [
    "mongodb://localhost:27017", "mongodb://127.0.0.1:28073/",
    "mongodb://127.0.0.1:28072/?replicaSet=esIntegrityLocal", "mongodb://[::1]:27017/",
])
def test_local_mongo_guard_accepts_explicit_loopback_ci_and_developer_servers(uri):
    _require_local_test_mongo(uri)


@pytest.mark.parametrize("uri", [
    "mongodb://remote.example:27017", "mongodb+srv://localhost/", "https://localhost:27017",
    "mongodb://user:password@localhost:27017", "mongodb://localhost:27017,remote.example:27017/",
    "mongodb://localhost:invalid/", "mongodb://127.0.0.1:99999/", "mongodb://127.0.0.1:0/",
])
def test_local_mongo_guard_rejects_remote_credentials_multiple_hosts_and_invalid_ports(uri):
    with pytest.raises(AssertionError):
        _require_local_test_mongo(uri)


def test_real_mongo_concurrency_and_authorized_discovery(monkeypatch):
    """Opt-in isolated local database; never contacts configured production DB."""
    import os
    import uuid
    uri = os.environ.get("INPUT_RECOVERY_TEST_MONGO_URL")
    if not uri:
        pytest.skip("Set INPUT_RECOVERY_TEST_MONGO_URL to an isolated local Mongo instance")
    _require_local_test_mongo(uri)
    from motor.motor_asyncio import AsyncIOMotorClient
    from fastapi import HTTPException
    from routes.ai_assistant import _output_version

    async def run():
        # Direct connection prevents a local seed from discovering remote
        # replica members. Both CI's standalone and local primary are valid.
        connection = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=2000, directConnection=True)
        database_name = "es_input_recovery_test_" + uuid.uuid4().hex
        db = connection[database_name]
        store = recovery.RecoveryStore(db)
        try:
            await connection.admin.command("ping")
            opened = await asyncio.gather(*(store.open(MANAGER, {"adapter": "invoice_composer"}) for _ in range(8)))
            assert len({row["draft_id"] for row in opened}) == 1
            assert len({row["key_b64"] for row in opened}) == 1
            assert await db[recovery.COLLECTION].count_documents({"state": "active"}) == 1
            draft = opened[0]
            body = encrypted(draft, {"form": {"notes": "one acknowledged snapshot"}})
            results = await asyncio.gather(*(store.save(draft["draft_id"], MANAGER, body) for _ in range(8)))
            assert {r["revision"] for r in results} == {1}
            assert sum(not r["replayed"] for r in results) == 1
            current = await store.get(draft["draft_id"], MANAGER)
            left = encrypted(current, {"form": {"notes": "left"}}, write_id="left-version")
            right = encrypted(current, {"form": {"notes": "right"}}, write_id="right-version")
            results = await asyncio.gather(store.save(draft["draft_id"], MANAGER, left), store.save(draft["draft_id"], MANAGER, right), return_exceptions=True)
            assert sum(isinstance(r, dict) for r in results) == 1
            assert sum(isinstance(r, HTTPException) and r.status_code == 409 for r in results) == 1
            current = await store.get(draft["draft_id"], MANAGER)
            results = await asyncio.gather(store.save(draft["draft_id"], MANAGER, encrypted(current, {"form": {"notes": "last"}}, write_id="save-vs-discard")), store.discard(draft["draft_id"], MANAGER, current["revision"]), return_exceptions=True)
            assert sum(isinstance(r, dict) for r in results) == 1
            assert sum(isinstance(r, HTTPException) and r.status_code in {404, 409} for r in results) == 1
            # Job discovery is not limited to the latest 25 job list entries.
            for index in range(30):
                job = {"id": f"job-{index}", "user_id": MANAGER["id"], "barn_id": "barn", "draft_result": {"draft_tasks": [{"title": f"Task {index}"}]}}
                await db.ai_draft_jobs.insert_one(job)
                await store.open(MANAGER, {"adapter": "ai_review", "record_id": job["id"], "source_version": _output_version(job)})
            discovered = await store.discover(MANAGER, "ai_review")
            assert len(discovered["drafts"]) == 30
            assert all(set(row) == {"draft_id", "record_id", "subject_id", "source_version", "historical", "read_only", "unconfirmed", "current_source_version"} for row in discovered["drafts"])
            assert all(row["historical"] is False and row["read_only"] is False and row["unconfirmed"] is True for row in discovered["drafts"])
            assert not (await store.discover({**MANAGER, "id": "other"}, "ai_review"))["drafts"]
            assert not (await store.discover({**MANAGER, "barn_id": "other"}, "ai_review"))["drafts"]
            await db.ai_draft_jobs.update_one({"id": "job-0"}, {"$set": {"draft_result": {"draft_tasks": []}}})
            historical = (await store.discover(MANAGER, "ai_review"))["drafts"]
            assert len(historical) == 30
            assert [row["record_id"] for row in historical if row["historical"] and row["read_only"]] == ["job-0"]
            assert set(await db.list_collection_names()) == {recovery.COLLECTION, "ai_draft_jobs"}
        finally:
            await connection.drop_database(database_name)
            connection.close()
    asyncio.run(run())


def test_billing_responsibility_recovery_never_restores_new_consent_and_asks_a_new_payer_for_adulthood():
    """Add forms PR 4: a payer who is no longer an adult billing payer no longer locks the draft; a new one is asked."""
    c, db, _ = client()
    db.users.rows.append({"id": "payer", "barn_id": "barn", "role": "rider", "minor_status": "adult"})
    db.riders.rows.append({"id": "rider", "barn_id": "barn"})
    opened = open_draft(c, "billing_responsibility")
    form = {"request_id": "known-command-1", "payer_user_id": "payer", "subject": "rider:rider", "source_reference": "Contract 1", "source_version": "1", "reviewed_terms": "Unfinished reviewed terms", "effective_from": "2026-10-13", "effective_through": ""}
    assert put(c, opened, encrypted(opened, {"form": {**form, "issuer_review_confirmed": True}})).status_code == 422
    assert put(c, opened, encrypted(opened, {"form": form})).status_code == 200
    db.users.rows[0]["minor_status"] = "age_13_17"
    assert c.get(f'/api/recovery-drafts/{opened["draft_id"]}').status_code == 200
    db.users.rows.append({"id": "young", "barn_id": "barn", "role": "rider", "minor_status": "age_13_17"})
    anew = {"form": {**form, "payer_user_id": "young"}}
    assert put(c, opened, encrypted(opened, anew, revision=1, write_id="write-test-2")).status_code == 409


def test_exact_queued_care_command_is_bound_and_retained_for_handoff_recovery():
    c, db, _ = client()
    db.horses.rows.append({"id": "horse", "barn_id": "barn"})
    opened = open_draft(c, "care_daily_check", subject_id="horse", source_version="check_type:general")
    command = {"id": "command-one", "kind": "daily_check", "path": "/horse-ledger/horse/daily-checks", "body": {"status": "ok", "client_write_id": "command-one", "check_type": "general", "checked_at": "2026-10-13T15:00:00Z", "notes": "kept"}}
    assert put(c, opened, encrypted(opened, {"check_type": "general", "submission": {**command, "path": "/horse-ledger/other/daily-checks"}})).status_code == 422
    assert put(c, opened, encrypted(opened, {"check_type": "general", "submission": command})).status_code == 200
    assert c.delete(f'/api/recovery-drafts/{opened["draft_id"]}', params={"expected_revision": 1}).status_code == 409


def test_invoice_aging_review_token_roundtrips_privately_with_exact_pending_body():
    c, db, _ = client()
    db.invoices.rows.append({"id": "one", "barn_id": "barn"})
    opened = open_draft(c, "invoice_send_attempts")
    payload = {"attempts": {"one": {"request_id": "exact-send", "issue_date": "2026-10-16", "due_date": "2026-11-01", "aging_basis_version": "a" * 64}}}
    assert put(c, opened, encrypted(opened, payload)).status_code == 200
    restored = open_draft(c, "invoice_send_attempts")
    snap = restored["snapshot"]
    plain = AESGCM(recovery.unb64(restored["key_b64"])).decrypt(recovery.unb64(snap["nonce_b64"]), recovery.unb64(snap["ciphertext_b64"]), recovery.canonical({**restored["binding"], "revision": 1}))
    assert json.loads(plain) == payload
    assert "a" * 64 not in json.dumps(db[recovery.COLLECTION].rows)
    assert c.delete(f'/api/recovery-drafts/{opened["draft_id"]}', params={"expected_revision": 1}).status_code == 409
    assert db.invoices.rows == [{"id": "one", "barn_id": "barn"}]


@pytest.mark.parametrize("token", [None, 123, "a" * 63, "a" * 65, "A" * 64, "g" * 64])
def test_invoice_aging_recovery_rejects_malformed_review_token(token):
    c, db, _ = client()
    db.invoices.rows.append({"id": "one", "barn_id": "barn"})
    opened = open_draft(c, "invoice_send_attempts")
    payload = {"attempts": {"one": {"request_id": "exact-send", "aging_basis_version": token}}}
    assert put(c, opened, encrypted(opened, payload)).status_code == 422
    assert db[recovery.COLLECTION].rows[0]["snapshot"] is None


def test_an_owner_can_discard_their_private_copy_after_the_output_was_removed():
    """FF-38-R014 removal refuses the draft's reads, but never strands the person's own
    private copy: discarding still works (account, role and session refusals still apply)."""
    from routes.ai_assistant import _output_version
    c, db, _ = client()
    job = {"id": "job-removed", "user_id": "manager", "barn_id": "barn", "draft_result": {"draft_tasks": [{"title": "Check fence"}]}}
    db.ai_draft_jobs.rows.append(job)
    opened = open_draft(c, "ai_review", record_id="job-removed", source_version=_output_version(job))
    route = f'/api/recovery-drafts/{opened["draft_id"]}'
    job["deleted_at"] = "2026-10-31T00:00:00+00:00"
    assert c.get(route).status_code == 404
    discarded = c.delete(route, params={"expected_revision": 0})
    assert discarded.status_code == 200 and discarded.json()["discarded"], discarded.text


@pytest.mark.parametrize("field,value", [("primary_owner_id", "owner"), ("owner_user_id", "owner"),
                                         ("secondary_owner_ids", ["owner"]), ("owner_user_ids", ["owner"])])
def test_a_co_owner_recovers_their_owner_request_draft(field, value):
    c, db, _ = client(user={"id": "owner", "barn_id": "barn", "role": "horse_owner"})
    db.horses.rows.append({"id": "horse", "barn_id": "barn", "owner_id": "someone-else", field: value})
    opened = open_draft(c, "owner_request", subject_id="horse")
    assert put(c, opened, encrypted(opened, {"request_type": "question", "preferred_contact": "app", "message": "Private"})).status_code == 200
    assert c.get(f'/api/recovery-drafts/{opened["draft_id"]}').status_code == 200
    db.horses.rows[0].pop(field)
    assert c.get(f'/api/recovery-drafts/{opened["draft_id"]}').status_code == 404


@pytest.mark.parametrize("field,value", [("lesson_id", "lesson_1"), ("start_fold", "earlier"), ("end_fold", "later")])
def test_the_arena_form_saves_its_raw_fields_to_recovery(field, value):
    """FF-19-R005, R007: these are on the form but not the display registry, so a draft holding one failed to sync."""
    recovery.validate_payload("quick_add_arena_schedule", {"form": {"arena_name": "Indoor", field: value}, "submission": None})



def test_boarding_draft_recovers_signer_context_separately_from_offer_dates():
    c, db, _ = client()
    db.document_templates.rows.append({"id": "fictional-boarding-template", "barn_id": "barn",
                                       "document_type": "boarding_facility_services_agreement", "status": "active"})
    db.users.rows.append({"id": "fictional-adult-owner", "barn_id": "barn", "role": "horse_owner"})
    opened = open_draft(c, "quick_add_document_request")
    payload = {"form": {
        "template_id": "fictional-boarding-template", "subject_user_id": "fictional-adult-owner",
        "purpose": "Please review the fictional boarding agreement.", "due_at": "2025-09-25",
        "boarding_effective_from": "2025-10-01", "boarding_effective_through": "2026-12-31",
    }, "submission": None}
    write = encrypted(opened, payload)
    saved = put(c, opened, write)
    assert saved.status_code == 200, saved.text
    assert put(c, opened, write).json()["replayed"] is True

    reopened = open_draft(c, "quick_add_document_request")
    assert reopened["draft_id"] == opened["draft_id"] and reopened["revision"] == 1
    snap = reopened["snapshot"]
    decrypted = AESGCM(recovery.unb64(reopened["key_b64"])).decrypt(
        recovery.unb64(snap["nonce_b64"]), recovery.unb64(snap["ciphertext_b64"]),
        recovery.canonical({**reopened["binding"], "revision": 1}))
    assert json.loads(decrypted) == payload
