"""Command-specific AI intake receipts: no automatic provider retry or domain save."""
import asyncio
import os
import uuid

import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from pymongo.errors import AutoReconnect, DuplicateKeyError

from routes.ai_assistant import build_router
from test_ai_draft_pipeline import FakeDb, FakeCollection, FakeExtractor, app_for
from test_input_recovery import _require_local_test_mongo

USER = {"id": "intake-author", "barn_id": "intake-barn", "role": "barn_manager"}
BODY = {"idempotency_key": "one-intent-123", "source_type": "photo_inventory", "source_text": "Two feed bags and a broom.", "prompt": "Prepare draft candidates."}


class UniqueCollection(FakeCollection):
    async def insert_one(self, doc, **kwargs):
        if "_id" in doc and any(row.get("_id") == doc["_id"] for row in self.rows):
            raise DuplicateKeyError("duplicate extraction receipt")
        return await super().insert_one(doc, **kwargs)


class Extractor(FakeExtractor):
    def __init__(self, *, fail=False):
        self.calls = 0
        self.fail = fail

    async def extract(self, **kwargs):
        self.calls += 1
        if self.fail:
            raise RuntimeError("synthetic provider failure")
        return await super().extract(**kwargs)


def setup():
    db = FakeDb()
    db["ai_draft_jobs"] = UniqueCollection()
    return db, Extractor()


def test_lost_response_retry_and_receipt_do_not_extract_or_charge_again(monkeypatch):
    db, extractor = setup()
    monkeypatch.setenv("AI_DAILY_JOB_LIMIT", "1")
    with TestClient(app_for(db, USER, extractor=extractor)) as client:
        first = client.post("/api/ai/draft-jobs", json=BODY)
        assert first.status_code == 201, first.text
        # Treat first response as lost: exact retry survives even exhausted budget.
        replay = client.post("/api/ai/draft-jobs", json=BODY)
        assert replay.status_code == 201 and replay.json()["create_replayed"]
        assert replay.json()["job"] == first.json()["job"]
        for _ in range(3):
            receipt = client.get("/api/ai/draft-jobs/create-receipts/" + BODY["idempotency_key"])
            assert receipt.status_code == 200
            assert receipt.headers["cache-control"] == "no-store, private"
            assert receipt.json()["job"] == first.json()["job"]
        new = client.post("/api/ai/draft-jobs", json={**BODY, "idempotency_key": "new-intent-123"})
        assert new.status_code == 429
    assert extractor.calls == 1
    assert len(db["ai_draft_jobs"].rows) == len(db["ai_draft_sources"].rows) == 1
    assert db["ai_usage_daily"].rows[0]["draft_jobs_created"] == 1
    assert "inventory" not in db and "ai_draft_reviews" not in db
    assert BODY["source_text"] not in str(db["ai_draft_jobs"].rows)
    assert BODY["prompt"] not in str(db["ai_draft_jobs"].rows)


@pytest.mark.parametrize("change", [{"source_text": "Other input"}, {"prompt": "Other instruction"}, {"source_type": "voice_transcript"}, {"requested_output": "other"}])
def test_changed_command_with_same_key_conflicts_without_second_extraction(change):
    db, extractor = setup()
    with TestClient(app_for(db, USER, extractor=extractor)) as client:
        assert client.post("/api/ai/draft-jobs", json=BODY).status_code == 201
        conflict = client.post("/api/ai/draft-jobs", json={**BODY, **change})
        assert conflict.status_code == 409
        assert conflict.json()["detail"]["code"] == "create_request_conflict"
    assert extractor.calls == 1 and len(db["ai_draft_jobs"].rows) == 1


def test_failed_extractor_is_a_recorded_attempt_and_cannot_be_replayed():
    db, _ = setup()
    extractor = Extractor(fail=True)
    with TestClient(app_for(db, USER, extractor=extractor)) as client:
        assert client.post("/api/ai/draft-jobs", json=BODY).status_code == 502
        replay = client.post("/api/ai/draft-jobs", json=BODY)
        assert replay.status_code == 201
        assert replay.json()["job"]["status"] == "extraction_failed"
        receipt = client.get("/api/ai/draft-jobs/create-receipts/" + BODY["idempotency_key"])
        assert receipt.json()["job"]["status"] == "extraction_failed"
    assert extractor.calls == 1 and db["ai_usage_daily"].rows[0]["draft_jobs_created"] == 1


@pytest.mark.parametrize("actor,code", [({**USER, "id": "other"}, 404), ({**USER, "barn_id": "other"}, 404), ({**USER, "role": "rider"}, 403)])
def test_receipt_current_authority_scope_does_not_leak(actor, code):
    db, extractor = setup()
    with TestClient(app_for(db, USER, extractor=extractor)) as client:
        first = client.post("/api/ai/draft-jobs", json=BODY).json()["job"]
    with TestClient(app_for(db, actor, extractor=extractor)) as other:
        denied = other.get("/api/ai/draft-jobs/create-receipts/" + BODY["idempotency_key"])
        assert denied.status_code == code and first["id"] not in denied.text
    assert extractor.calls == 1


def test_uncertain_reservation_never_resumes_provider_and_absent_receipt_has_no_effect():
    db, extractor = setup()
    insert = db["ai_draft_jobs"].insert_one

    async def lost_ack(doc, **kwargs):
        await insert(doc, **kwargs)
        raise AutoReconnect("synthetic lost insertion acknowledgment")

    db["ai_draft_jobs"].insert_one = lost_ack
    with TestClient(app_for(db, USER, extractor=extractor), raise_server_exceptions=False) as client:
        assert client.post("/api/ai/draft-jobs", json=BODY).status_code == 500
        replay = client.post("/api/ai/draft-jobs", json=BODY)
        assert replay.status_code == 201 and replay.json()["job"]["status"] == "running"
        assert client.get("/api/ai/draft-jobs/create-receipts/not-yet-known-123").status_code == 404
    assert extractor.calls == 0 and len(db["ai_draft_jobs"].rows) == 1
    assert not db.get("ai_draft_sources", FakeCollection()).rows


def test_auxiliary_audit_failure_cannot_relabel_completed_paid_extraction():
    db, extractor = setup()

    async def unavailable(**kwargs):
        raise RuntimeError("synthetic auxiliary audit outage")

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=lambda: USER, extractor=extractor,
                                   audit_record=unavailable), prefix="/api")
    with TestClient(app) as client:
        first = client.post("/api/ai/draft-jobs", json=BODY)
        assert first.status_code == 201 and first.json()["job"]["status"] == "draft_ready"
        receipt = client.get("/api/ai/draft-jobs/create-receipts/" + BODY["idempotency_key"])
        assert receipt.json()["job"]["status"] == "draft_ready"
        assert client.post("/api/ai/draft-jobs", json=BODY).json()["create_replayed"]
    assert extractor.calls == 1


@pytest.mark.requires_mongo
def test_real_mongo_concurrent_claims_start_only_one_extractor(_require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient
    from starlette.requests import Request
    from routes.ai_assistant import DraftJobCreateIn
    uri = os.environ["MONGO_URL"]
    _require_local_test_mongo(uri)

    async def run():
        mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000, directConnection=True)
        name = "es_ai_create_receipts_" + uuid.uuid4().hex
        db = mongo[name]
        entered, release = asyncio.Event(), asyncio.Event()

        class BlockingExtractor(Extractor):
            async def extract(self, **kwargs):
                self.calls += 1
                entered.set()
                await release.wait()
                return await FakeExtractor.extract(self, **kwargs)

        extractor = BlockingExtractor()
        async def audit_record(**kwargs):
            return None
        router = build_router(db=db, get_current_user=lambda: USER, extractor=extractor, audit_record=audit_record)
        create = next(r.endpoint for r in router.routes if r.name == "create_draft_job")
        receipt = next(r.endpoint for r in router.routes if r.name == "get_create_receipt")
        request = Request({"type": "http", "headers": []})
        tasks = []
        try:
            tasks = [asyncio.create_task(create(DraftJobCreateIn(**BODY), request, USER)) for _ in range(8)]
            await asyncio.wait_for(entered.wait(), 3)
            running = await receipt(BODY["idempotency_key"], Response(), USER)
            assert running["job"]["status"] == "running"
            release.set()
            results = await asyncio.gather(*tasks)
            assert len({r["job"]["id"] for r in results}) == 1
            assert extractor.calls == 1
            assert sum(r.get("create_replayed", False) for r in results) == 7
            assert await db.ai_draft_jobs.count_documents({}) == 1
            assert await db.ai_draft_sources.count_documents({}) == 1
            assert (await db.ai_usage_daily.find_one({}))["draft_jobs_created"] == 1
            assert (await receipt(BODY["idempotency_key"], Response(), USER))["job"]["status"] == "draft_ready"
            assert "inventory" not in await db.list_collection_names()
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
            await mongo.drop_database(name)
            mongo.close()
    asyncio.run(run())
