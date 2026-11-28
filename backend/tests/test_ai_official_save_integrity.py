"""No provider calls: reviewed saves are atomic, version-bound, and replayable.

The small test store rolls transactions back on failure. Real replica-set
concurrency is verified separately; these regressions inject failures at the
record, review, receipt, and auxiliary audit boundaries.
"""
from copy import deepcopy
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from pymongo.errors import OperationFailure

from routes.ai_assistant import build_router
from test_ai_draft_pipeline import FakeDb, FakeCollection, FakeExtractor, FakeStorage, app_for

MANAGER = {"id": "reviewer-1", "barn_id": "barn-1", "role": "barn_manager"}
SOURCE_TEXT = "Synthetic storage inventory: two feed bags and one broom."


def create(client):
    response = client.post("/api/ai/draft-jobs", json={
        "source_type": "photo_inventory", "source_text": SOURCE_TEXT,
    })
    assert response.status_code == 201, response.text
    return response.json()["job"]


def payload(job):
    return {
        "expected_output_version": job["output_version"],
        "idempotency_key": "confirmed-intent-1", "lane": "inventory_supply",
        "items": [
            {"name": "Feed", "category": "feed", "quantity": 2, "source_confidence": 0.9, "review_status": "reviewed",
             "current_quantity_verified": True},   # FF-05-R007: the reviewer counted it
            {"name": "Broom", "category": "tools", "quantity": None, "source_confidence": None, "review_status": "corrected"},
        ],
    }


def save(client, job, body):
    return client.post(f"/api/ai/draft-jobs/{job['id']}/official-save", json=body)


def assert_no_effect(db):
    assert not db.get("inventory", FakeCollection()).rows
    assert not db.get("ai_draft_reviews", FakeCollection()).rows
    assert db["ai_draft_jobs"].rows[0]["review_status"] == "pending_review"
    assert not db["ai_draft_jobs"].rows[0].get("official_records_written")
    assert not db["ai_draft_jobs"].rows[0].get("save_receipt")


def test_later_invalid_candidate_prevents_every_official_write():
    db = FakeDb()
    with TestClient(app_for(db, MANAGER)) as client:
        job = create(client)
        body = payload(job)
        body["items"][1]["review_status"] = "needs_review"
        assert save(client, job, body).status_code == 422
    assert_no_effect(db)


@pytest.mark.parametrize("boundary", ["second_record", "review", "receipt"])
def test_transaction_rolls_back_all_effects_and_retry_saves_once(boundary):
    db = FakeDb()
    with TestClient(app_for(db, MANAGER)) as client:
        job = create(client)
        body = payload(job)
        collection = db["inventory" if boundary == "second_record" else "ai_draft_reviews" if boundary == "review" else "ai_draft_jobs"]
        method = "update_one" if boundary == "receipt" else "insert_one"
        original = getattr(collection, method)
        calls = 0

        async def fail(*args, **kwargs):
            nonlocal calls
            calls += 1
            if boundary != "second_record" or calls == 2:
                raise OperationFailure("synthetic persistence failure")
            return await original(*args, **kwargs)

        setattr(collection, method, fail)
        failed = save(client, job, body)
        assert failed.status_code == 503, failed.text
        assert "official_records_written" not in failed.json()["detail"]  # commit uncertainty is never reported as no-write
        assert_no_effect(db)
        setattr(collection, method, original)
        retried = save(client, job, body)
        assert retried.status_code == 200, retried.text
        assert len(db["inventory"].rows) == 2
        assert len(db["ai_draft_reviews"].rows) == 1


def test_replay_returns_original_receipt_and_changed_payload_cannot_write():
    db = FakeDb()
    audit_events = []
    with TestClient(app_for(db, MANAGER, audit_sink=audit_events)) as client:
        job = create(client)
        body = payload(job)
        first = save(client, job, body)
        assert first.status_code == 200, first.text
        again = save(client, job, body)
        assert again.json() == first.json()
        new_key = {**body, "idempotency_key": "replacement-client-key"}
        assert save(client, job, new_key).json() == first.json()
        changed = deepcopy(body)
        changed["items"][0]["quantity"] = 99
        conflict = save(client, job, changed)
        assert conflict.status_code == 409
        assert conflict.json()["detail"]["save_receipt"] == first.json()["save_receipt"]
        refreshed = client.get(f"/api/ai/draft-jobs/{job['id']}").json()["job"]
        assert refreshed["save_receipt"] == first.json()["save_receipt"]
    assert len(db["inventory"].rows) == 2
    assert len(db["ai_draft_reviews"].rows) == 1
    assert db["inventory"].rows[1]["quantity"] is None
    assert all(row["source_hash"] == sha256(SOURCE_TEXT.encode()).hexdigest() for row in db["inventory"].rows)
    assert all(row["reviewed_output_version"] == job["output_version"] for row in db["inventory"].rows)
    assert len([event for event in audit_events if event["action"].startswith("ai.official_save.")]) == 1


def test_changed_draft_rejects_stale_confirmation_and_reject_cannot_overwrite_save():
    db = FakeDb()
    with TestClient(app_for(db, MANAGER)) as client:
        job = create(client)
        old_body = payload(job)
        db["ai_draft_jobs"].rows[0]["draft_result"] = {"draft_records": [{"name": "Changed"}]}
        stale = save(client, job, old_body)
        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "output_version_conflict"
        assert_no_effect(db)
        current = client.get(f"/api/ai/draft-jobs/{job['id']}").json()["job"]
        assert current["output_version"] != job["output_version"]
        assert save(client, current, payload(current)).status_code == 200
        rejected = client.post(f"/api/ai/draft-jobs/{job['id']}/review", json={
            "expected_output_version": current["output_version"], "action": "rejected",
        })
        assert rejected.status_code == 409
        assert db["ai_draft_jobs"].rows[0]["review_status"] == "official_saved"


def test_terminal_reject_is_version_bound_and_blocks_official_save():
    db = FakeDb()
    with TestClient(app_for(db, MANAGER)) as client:
        job = create(client)
        review = {"expected_output_version": job["output_version"], "action": "rejected", "note": "Not correct"}
        stale = client.post(f"/api/ai/draft-jobs/{job['id']}/review", json={**review, "expected_output_version": "0" * 64})
        assert stale.status_code == 409
        first = client.post(f"/api/ai/draft-jobs/{job['id']}/review", json=review)
        assert first.status_code == 200
        assert client.post(f"/api/ai/draft-jobs/{job['id']}/review", json=review).json() == first.json()
        assert save(client, job, payload(job)).status_code == 409
    assert len(db["ai_draft_reviews"].rows) == 1
    assert not db.get("inventory", FakeCollection()).rows


@pytest.mark.parametrize("actor", [
    {**MANAGER, "barn_id": "other-barn"}, {**MANAGER, "id": "other-reviewer"},
    {**MANAGER, "role": "horse_owner"},
])
def test_receipt_replay_does_not_bypass_scope_or_official_save_permission(actor):
    db = FakeDb()
    with TestClient(app_for(db, MANAGER)) as client:
        job = create(client)
        body = payload(job)
        assert save(client, job, body).status_code == 200
    with TestClient(app_for(db, actor)) as other:
        denied = save(other, job, body)
        assert denied.status_code in {403, 404}
        assert "save_receipt" not in denied.text
    assert len(db["inventory"].rows) == 2


@pytest.mark.parametrize("legacy_source", ["inline_ready", "uploaded"])
def test_legacy_job_token_and_trustworthy_provenance(legacy_source):
    db = FakeDb()
    with TestClient(app_for(db, MANAGER)) as client:
        job = create(client)
        db["ai_draft_jobs"].rows[0].pop("source_sha256")
        db["ai_draft_sources"].rows[0]["status"] = legacy_source
        job = client.get(f"/api/ai/draft-jobs/{job['id']}").json()["job"]
        assert len(job["output_version"]) == 64
        response = save(client, job, payload(job))
        if legacy_source == "inline_ready":
            assert response.status_code == 200
            assert db["inventory"].rows[0]["source_hash"] == sha256(SOURCE_TEXT.encode()).hexdigest()
        else:
            assert response.status_code == 409
            assert_no_effect(db)


def test_inline_source_cannot_be_reconfirmed_with_another_checksum():
    db = FakeDb()
    with TestClient(app_for(db, MANAGER)) as client:
        job = create(client)
        response = client.post(f"/api/ai/draft-jobs/upload-intents/{job['source_id']}/confirm", json={
            "source_id": job["source_id"], "sha256": "b" * 64,
        })
        assert response.status_code == 409
        assert db["ai_draft_sources"].rows[0]["sha256"] == sha256(SOURCE_TEXT.encode()).hexdigest()


def test_no_transaction_support_fails_closed_before_official_writes():
    db = FakeDb()
    with TestClient(app_for(db, MANAGER)) as client:
        job = create(client)
        async def unavailable():
            raise OperationFailure("Transaction numbers require a replica set", code=20)
        db.start_session = unavailable
        response = save(client, job, payload(job))
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "atomic_review_unavailable"
    assert_no_effect(db)


def test_auxiliary_audit_failure_does_not_hide_committed_save_receipt():
    from fastapi import FastAPI
    db = FakeDb()
    async def current_user():
        return MANAGER
    async def audit_record(**kwargs):
        if kwargs["action"].startswith("ai.official_save"):
            raise RuntimeError("synthetic audit outage")
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current_user, extractor=FakeExtractor(),
                                   storage_client=FakeStorage(), audit_record=audit_record), prefix="/api")
    with TestClient(app) as client:
        job = create(client)
        first = save(client, job, payload(job))
        assert first.status_code == 200
        assert first.json()["save_receipt"]["official_records_written"] is True
        assert save(client, job, payload(job)).json() == first.json()
    assert len(db["ai_draft_reviews"].rows) == 1
    assert len(db["inventory"].rows) == 2


def test_legacy_partial_save_is_truthfully_visible_and_cannot_be_overwritten():
    db = FakeDb()
    with TestClient(app_for(db, MANAGER)) as client:
        job = create(client)
        db["inventory"].rows.append({
            "id": "historical-partial-effect", "barn_id": MANAGER["barn_id"],
            "ai_assisted": True, "source_draft_job_id": job["id"],
            "name": "Historical feed", "source_hash": None,
        })
        before = deepcopy(db["inventory"].rows)
        loaded = client.get(f"/api/ai/draft-jobs/{job['id']}").json()["job"]
        assert loaded["official_records_written"] is True
        assert loaded["save_reconciliation"]["code"] == "legacy_save_reconciliation_required"
        assert loaded["save_reconciliation"]["existing_records"][0]["id"] == "historical-partial-effect"
        result = save(client, job, payload(job))
        assert result.status_code == 409
        assert result.json()["detail"]["official_records_written"] is True
        refused = client.post(f"/api/ai/draft-jobs/{job['id']}/review", json={
            "expected_output_version": job["output_version"], "action": "rejected",
        })
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == "legacy_save_reconciliation_required"
    assert db["inventory"].rows == before  # no repair, checksum backfill, or deletion
    assert not db.get("ai_draft_reviews", FakeCollection()).rows
    assert not db["ai_draft_jobs"].rows[0].get("save_receipt")


def test_lost_commit_reply_is_recoverable_from_durable_receipt():
    from pymongo.errors import AutoReconnect
    from test_ai_draft_pipeline import FakeSession
    db = FakeDb()
    lost_reply = False

    class LostCommitReplySession(FakeSession):
        async def with_transaction(self, callback, **kwargs):
            nonlocal lost_reply
            result = await super().with_transaction(callback, **kwargs)
            if not lost_reply:
                lost_reply = True
                raise AutoReconnect("synthetic lost reply after commit")
            return result

    async def start_session():
        return LostCommitReplySession(db)
    db.start_session = start_session
    with TestClient(app_for(db, MANAGER)) as client:
        job = create(client)
        body = payload(job)
        uncertain = save(client, job, body)
        assert uncertain.status_code == 503
        assert "official_records_written" not in uncertain.json()["detail"]
        restored = client.get(f"/api/ai/draft-jobs/{job['id']}").json()["job"]
        assert restored["official_records_written"] is True
        receipt = restored["save_receipt"]
        retried = save(client, job, body)
        assert retried.status_code == 200
        assert retried.json()["save_receipt"] == receipt
    assert len(db["inventory"].rows) == 2
    assert len(db["ai_draft_reviews"].rows) == 1


def test_receipt_accounts_for_saved_and_duplicate_selected_items():
    db = FakeDb()
    with TestClient(app_for(db, MANAGER)) as client:
        first = create(client)
        first_saved = save(client, first, payload(first)).json()
        second = create(client)
        body = payload(second)
        body["items"][1]["name"] = "Shovel"
        result = save(client, second, body)
        assert result.status_code == 200
        receipt = result.json()["save_receipt"]
        assert receipt["review"]["saved_record_count"] == 1
        assert receipt["review"]["duplicate_record_count"] == 1
        assert receipt["saved_records"][0]["index"] == 1
        assert receipt["duplicates_detected"][0]["index"] == 0
        assert receipt["duplicates_detected"][0]["existing_record_id"] == first_saved["saved_records"][0]["id"]
        assert save(client, second, body).json() == result.json()
    assert len(db["inventory"].rows) == 3


def test_binary_provenance_hashes_extracted_bytes_not_uploader_claim():
    db, storage = FakeDb(), FakeStorage()
    content = b"stored private source"
    with TestClient(app_for(db, MANAGER, storage=storage)) as client:
        intent = client.post("/api/ai/draft-jobs/upload-intents", json={
            "source_type": "photo_inventory", "filename": "synthetic.png", "mime_type": "image/png", "byte_size": len(content),
        }).json()
        source_id = intent["source"]["id"]
        storage.objects[db["ai_draft_sources"].rows[0]["storage_key"]] = content
        assert client.post(f"/api/ai/draft-jobs/upload-intents/{source_id}/confirm", json={
            "source_id": source_id, "sha256": "a" * 64,
        }).status_code == 200
        response = client.post("/api/ai/draft-jobs", json={"source_type": "photo_inventory", "source_id": source_id})
        assert response.status_code == 201
        job = response.json()["job"]
        assert save(client, job, payload(job)).status_code == 200
        restored = client.get(f"/api/ai/draft-jobs/{job['id']}").json()["job"]
        expected = sha256(content).hexdigest()
        assert restored["source"]["sha256"] == expected
    assert all(row["source_hash"] == expected for row in db["inventory"].rows)


def test_opt_in_proof_harness_accepts_versioned_review_without_provider_calls(monkeypatch, capsys):
    import importlib.util
    from pathlib import Path
    script = Path(__file__).resolve().parents[1] / "scripts" / "ai_live_extraction_verification.py"
    spec = importlib.util.spec_from_file_location("ai_proof_integrity_offline", script)
    proof = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(proof)
    monkeypatch.setattr(proof, "OpenAIDraftExtractor", FakeExtractor)
    monkeypatch.setenv("RUN_AI_LIVE_EXTRACTION_PROOF", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-test-key-no-provider-call")
    assert proof.main() == 0
    import json
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "pass"
    assert report["official_records_written"] is False
    assert report["official_collection_rows"]["inventory"] == 0
    assert report["official_collection_rows"]["ai_work_repair_tickets"] == 0
