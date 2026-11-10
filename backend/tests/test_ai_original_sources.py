"""Original-input custody with actual routes/crypto and fake storage, no Mongo/provider."""
import base64
from copy import deepcopy
import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from test_ai_draft_pipeline import FakeDb, FakeExtractor, app_for


TEXT = "  Private original: café 🐴\nKeep exact spacing.\n"
ACCEPTED_TEXT = TEXT.strip()  # Existing request validator/fingerprint/provider contract.
KEY = base64.b64encode(bytes(range(32))).decode()


class DB(FakeDb):
    def __getattr__(self, name):
        return self[name]


@pytest.fixture(autouse=True)
def crypto_config(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
    monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", "test-only-not-production-authority")
    monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "k1")
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"k1": KEY}))


def setup():
    db = DB()
    user = {"id": "author", "role": "barn_manager", "barn_id": "barn", "email_verified": True}
    db.users.rows = [deepcopy(user)]
    db.barns.rows = [{"id": "barn", "status": "active"}]
    audit = []
    extractor = FakeExtractor()
    client = TestClient(app_for(db, user, extractor=extractor, audit_sink=audit))
    return db, user, client, audit, extractor


def create(client, text=TEXT):
    response = client.post("/api/ai/draft-jobs", json={"source_type": "voice_transcript", "source_text": text,
        "requested_output": "draft_records", "idempotency_key": "original-source-request"})
    assert response.status_code == 201, response.text
    return response.json()["job"]


def url(job):
    return "/api/ai/draft-jobs/" + job["id"] + "/original-source"


def test_exact_original_reopens_without_plaintext_metadata_or_extra_effects():
    db, user, client, audit, extractor = setup()
    job = create(client)
    persisted = deepcopy(dict((name, c.rows) for name, c in db.items()))
    def contains_original(value):
        if isinstance(value, str): return ACCEPTED_TEXT in value
        if isinstance(value, dict): return any(contains_original(v) for v in value.values())
        if isinstance(value, list): return any(contains_original(v) for v in value)
        return False
    assert not contains_original(persisted)
    assert not contains_original([row["metadata"] for row in audit])
    original = client.get(url(job))
    assert original.status_code == 200, original.text
    assert original.json()["source"] == {"id": job["source_id"], "source_type": "voice_transcript", "mime_type": "text/plain",
        "sha256": hashlib.sha256(ACCEPTED_TEXT.encode()).hexdigest(), "byte_size": len(ACCEPTED_TEXT.encode()), "text": ACCEPTED_TEXT,
        "read_only": True, "original": True}
    for response in [original, client.get(url(job))]:
        assert "no-store" in response.headers["cache-control"]
        assert "authorization" in response.headers["vary"].lower()
    assert persisted == dict((name, c.rows) for name, c in db.items())
    for response in [client.get("/api/ai/draft-jobs/"+job["id"]), client.get("/api/ai/draft-jobs")]:
        assert TEXT not in response.text
        assert "ciphertext" not in response.text and "wrapped_key" not in response.text


@pytest.mark.parametrize("mutation,status", [
    ("other_owner", 404), ("other_barn", 403), ("disabled", 403), ("revoked_session", 401),
    ("revoked_role", 403), ("disabled_facility", 403), ("deleted_source", 404), ("deleted_job", 404),
    ("billing_context", 404),
])
def test_current_authority_or_removed_source_never_returns_original(mutation, status):
    db, user, client, _, _ = setup(); job = create(client)
    if mutation == "other_owner":
        user["id"] = "other"; db.users.rows.append(deepcopy(user))
    elif mutation == "other_barn": user["barn_id"] = "foreign"
    elif mutation == "disabled": db.users.rows[0]["disabled"] = True
    elif mutation == "revoked_session": db.users.rows[0]["session_version"] = 1
    elif mutation == "revoked_role": db.users.rows[0]["role"] = "rider"
    elif mutation == "disabled_facility": db.barns.rows[0]["status"] = "disabled"
    elif mutation == "deleted_source": db.ai_draft_sources.rows[0]["deleted_at"] = "2026-10-17"
    elif mutation == "deleted_job": db.ai_draft_jobs.rows[0]["deleted_at"] = "2026-10-17"
    elif mutation == "billing_context": db.ai_draft_jobs.rows[0]["source_type"] = "billing_context"
    response = client.get(url(job))
    assert response.status_code == status, response.text
    assert TEXT not in response.text
    assert "no-store" in response.headers["cache-control"]


def test_cross_barn_membership_must_still_be_active():
    db, user, client, _, _ = setup()
    db.users.rows[0]["barn_id"] = "home"
    membership = {"id": "membership", "user_id": "author", "barn_id": "barn", "role": "barn_manager",
        "account_type": "facility", "membership_status": "active"}
    db.account_memberships.rows.append(membership)
    job = create(client)
    assert client.get(url(job)).status_code == 200
    membership["membership_status"] = "revoked"
    assert client.get(url(job)).status_code == 403


@pytest.mark.parametrize("kind", ["legacy", "upload"])
def test_unretained_original_is_honestly_unavailable(kind):
    db, _, client, _, _ = setup(); job = create(client)
    source = db.ai_draft_sources.rows[0]
    source.pop("inline_original", None)
    if kind == "upload": source.update(status="uploaded", mime_type="application/pdf")
    response = client.get(url(job))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "ai_original_source_unavailable"


@pytest.mark.parametrize("variable,value", [("INPUT_RECOVERY_ENABLED", "false"),
    ("INPUT_RECOVERY_KEYRING_JSON", "{}"), ("INPUT_RECOVERY_ACTIVE_KEY_ID", "missing")])
def test_missing_encryption_refuses_before_claim_allowance_or_extraction(monkeypatch, variable, value):
    db, _, client, audit, extractor = setup()
    async def forbidden(**kwargs): raise AssertionError("Extraction must not be reached")
    extractor.extract = forbidden
    monkeypatch.setenv(variable, value)
    response = client.post("/api/ai/draft-jobs", json={"source_type": "voice_transcript", "source_text": TEXT,
        "requested_output": "draft_records", "idempotency_key": "original-source-request"})
    assert response.status_code == 503
    assert not db.ai_draft_jobs.rows and not db.ai_draft_sources.rows and not db.ai_usage_daily.rows
    assert not audit


def test_key_rotation_retains_old_read_and_missing_old_key_holds(monkeypatch):
    db, _, client, _, _ = setup(); job = create(client)
    newkey = base64.b64encode(bytes(reversed(range(32)))).decode()
    monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "k2")
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"k1": KEY, "k2": newkey}))
    assert client.get(url(job)).json()["source"]["text"] == ACCEPTED_TEXT
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"k2": newkey}))
    response = client.get(url(job)); assert response.status_code == 503
    assert TEXT not in response.text


@pytest.mark.parametrize("target", ["ciphertext", "wrapped_key", "sha256", "job_link", "policy", "source_owner_binding"])
def test_tampered_envelope_or_bindings_never_release_plaintext(target):
    db, user, client, _, _ = setup(); job = create(client)
    source = db.ai_draft_sources.rows[0]
    envelope = source["inline_original"]
    if target in {"ciphertext", "wrapped_key"}: envelope[target] = "AAAA"
    elif target == "sha256":
        source["sha256"] = "0"*64; db.ai_draft_jobs.rows[0]["source_sha256"] = "0"*64
    elif target == "job_link": envelope["job_id"] = "other-job"
    elif target == "policy": envelope["retention_policy_id"] = "changed"
    else:
        source["user_id"] = "other"; db.ai_draft_jobs.rows[0]["user_id"] = "other"
        db.users.rows.append({**db.users.rows[0], "id": "other"})
        user["id"] = "other"  # A copied row does not rebind the authenticated ciphertext.
    response = client.get(url(job))
    assert response.status_code in {404, 409, 503}
    assert TEXT not in response.text


def test_revocation_during_read_is_rechecked_before_plaintext_response():
    db, _, client, _, _ = setup(); job = create(client)
    original = db.ai_draft_sources.find_one
    async def read_and_revoke(*args, **kwargs):
        value = await original(*args, **kwargs)
        db.users.rows[0]["disabled"] = True
        return value
    db.ai_draft_sources.find_one = read_and_revoke
    response = client.get(url(job))
    assert response.status_code == 403 and TEXT not in response.text


def test_same_key_replay_does_not_require_reencrypt_or_new_extraction(monkeypatch):
    db, _, client, _, _ = setup(); job = create(client)
    stored = deepcopy(db.ai_draft_sources.rows)
    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "false")
    replay = create(client)
    assert replay["id"] == job["id"] and db.ai_draft_sources.rows == stored
    assert len(db.ai_draft_jobs.rows) == 1


def test_source_link_changed_during_read_is_held():
    db, _, client, _, _ = setup(); job = create(client)
    original = db.ai_draft_sources.find_one
    async def read_and_change(*args, **kwargs):
        value = await original(*args, **kwargs)
        db.ai_draft_jobs.rows[0]["source_id"] = "changed"
        return value
    db.ai_draft_sources.find_one = read_and_change
    response = client.get(url(job))
    assert response.status_code == 409 and ACCEPTED_TEXT not in response.text


def test_storage_failure_stops_extraction_and_retains_claim_without_charging():
    db, _, client, _, extractor = setup()
    async def unavailable(*args, **kwargs): raise RuntimeError("Synthetic storage unavailable")
    async def forbidden(**kwargs): raise AssertionError("Provider must not be reached")
    db.ai_draft_sources.insert_one = unavailable; extractor.extract = forbidden
    response = client.post("/api/ai/draft-jobs", json={"source_type": "voice_transcript", "source_text": TEXT,
        "requested_output": "draft_records", "idempotency_key": "original-source-request"})
    assert response.status_code == 502
    assert len(db.ai_draft_jobs.rows) == 1 and db.ai_draft_jobs.rows[0]["status"] == "extraction_failed"
    assert not db.ai_usage_daily.rows and not db.ai_draft_sources.rows
    # The failed attempt has no draft to expose, so it stays in the history (FF-38-R014's
    # missing-source rule only withholds a draft).
    job_id = db.ai_draft_jobs.rows[0]["id"]
    assert client.get(f"/api/ai/draft-jobs/{job_id}").status_code == 200
    assert [j["id"] for j in client.get("/api/ai/draft-jobs").json()["jobs"]] == [job_id]


@pytest.mark.parametrize("state", ["saved", "failed", "extraction_outcome_unknown", "cancelled"])
def test_retained_input_does_not_depend_on_generated_output_or_completion(state):
    db, _, client, _, _ = setup(); job = create(client)
    db.ai_draft_jobs.rows[0].update(status=state, draft_result={"untrusted": "changed generated output"})
    assert client.get(url(job)).json()["source"]["text"] == ACCEPTED_TEXT


def test_existing_maximum_unicode_input_is_recoverable():
    _, _, client, _, _ = setup(); text = "🐴" * 16000; job = create(client, text)
    result = client.get(url(job))
    assert result.status_code == 200 and result.json()["source"]["text"] == text
    assert result.json()["source"]["byte_size"] == 64000

