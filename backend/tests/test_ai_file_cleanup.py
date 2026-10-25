"""A7 prospective File lifecycle. All provider traffic is a local adapter.

State-machine tests use acknowledged in-memory CAS; the final race test also
uses a fresh local Mongo database. Neither test mode uses provider credentials.
"""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import os
import uuid
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from routes.ai_assistant import _job_projection
from services.ai_draft_extractor import OpenAIDraftExtractor
from services.ai_file_cleanup import (
    JobFileCleanup, AIFileCleanupConflict, AIFileCleanupStateError, cleanup_projection,
)
from test_ai_draft_pipeline import FakeDb, FakeStorage, app_for


USER = {"id": "a7-author", "barn_id": "a7-barn", "role": "barn_manager"}
FILE = "file-synthetic-a7"


def job_fixture():
    return {"id": "a7-job", "source_id": "a7-source", "source_type": "invoice",
            "user_id": USER["id"], "barn_id": USER["barn_id"], "status": "running"}


async def ready(db, *, clock=None):
    job = job_fixture()
    await db["ai_draft_jobs"].insert_one(deepcopy(job))
    tracker = JobFileCleanup(db, job, **({"clock": clock} if clock else {}))
    await tracker.begin_upload()
    await tracker.register_file(FILE)
    await tracker.initial_cleanup(FILE, AsyncMock(return_value="provider_response_unconfirmed"))
    await db["ai_draft_jobs"].update_one({"id": job["id"]}, {"$set": {"status": "extraction_failed"}})
    return job, tracker


@pytest.mark.anyio
async def test_failed_delete_is_durable_then_fresh_tracker_confirms_only_exact_provider_ack():
    db = FakeDb()
    job, _ = await ready(db)
    pending = await db["ai_draft_jobs"].find_one({"id": job["id"]})
    assert pending["provider_file_cleanup"]["status"] == "cleanup_pending"
    delete = AsyncMock(return_value="provider_confirmed_deleted")
    reopened = JobFileCleanup(db, job)
    completed = await reopened.attempt("explicit-retry-01", delete)
    assert completed["provider_file_cleanup"]["status"] == "confirmed_deleted"
    delete.assert_awaited_once_with(FILE)
    assert cleanup_projection(completed)["confirmation_basis"] == "provider_delete_acknowledgment"
    assert FILE not in json.dumps(_job_projection(completed))
    assert (await reopened.attempt("explicit-retry-01", delete)) == completed
    assert (await reopened.attempt("other-click-after-done", delete)) == completed
    assert delete.await_count == 1
    assert len(db) == 1  # No source, official-save, usage, notification or audit mutation.


@pytest.mark.anyio
async def test_same_key_and_concurrent_distinct_key_claims_cannot_repeat_delete():
    db = FakeDb()
    job, _ = await ready(db)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    async def slow(file_id):
        calls.append(file_id); entered.set(); await release.wait()
        return "provider_response_unconfirmed"
    winner = asyncio.create_task(JobFileCleanup(db, job).attempt("one-retry-key", slow))
    await entered.wait()
    same = await JobFileCleanup(db, job).attempt("one-retry-key", slow)
    assert same["provider_file_cleanup"]["status"] == "cleanup_in_progress"
    with pytest.raises(AIFileCleanupConflict):
        await JobFileCleanup(db, job).attempt("other-retry-key", slow)
    release.set(); await winner
    assert calls == [FILE]


@pytest.mark.anyio
async def test_attempt_cap_and_running_or_unknown_identity_do_not_call_provider():
    db = FakeDb(); job, tracker = await ready(db)
    delete = AsyncMock(return_value="transport_outcome_unknown")
    await tracker.attempt("explicit-retry-01", delete)
    await tracker.attempt("explicit-retry-02", delete)
    with pytest.raises(AIFileCleanupConflict, match="limit"):
        await tracker.attempt("explicit-retry-03", delete)
    assert delete.await_count == 2
    assert cleanup_projection(await tracker._load())["retry_allowed"] is False
    db2 = FakeDb(); job2, _ = await ready(db2)
    await db2["ai_draft_jobs"].update_one({"id": job2["id"]}, {"$set": {"status": "running"}})
    with pytest.raises(AIFileCleanupConflict, match="running"):
        await JobFileCleanup(db2, job2).attempt("explicit-retry-01", delete)
    unknown = {**job2, "status": "extraction_failed", "provider_file_cleanup": {"status": "upload_outcome_unknown", "attempts": []}}
    db2["ai_draft_jobs"].rows = [unknown]
    with pytest.raises(AIFileCleanupConflict, match="verified"):
        await JobFileCleanup(db2, unknown).attempt("explicit-retry-01", delete)
    assert delete.await_count == 2


@pytest.mark.anyio
@pytest.mark.parametrize("commit_before_error", [False, True])
async def test_lost_final_journal_ack_is_held_or_reconciled_without_automatic_retry(commit_before_error):
    db = FakeDb(); job, _ = await ready(db)
    collection = db["ai_draft_jobs"]; original = collection.update_one
    async def lost(query, update, **kwargs):
        if update["$set"]["provider_file_cleanup"]["status"] == "confirmed_deleted":
            if commit_before_error: await original(query, update, **kwargs)
            raise RuntimeError("synthetic private failure detail")
        return await original(query, update, **kwargs)
    collection.update_one = lost
    delete = AsyncMock(return_value="provider_confirmed_deleted")
    with pytest.raises(AIFileCleanupStateError):
        await JobFileCleanup(db, job).attempt("explicit-retry-01", delete)
    current = await JobFileCleanup(db, job).attempt("explicit-retry-01", delete)
    assert current["provider_file_cleanup"]["status"] == ("confirmed_deleted" if commit_before_error else "cleanup_in_progress")
    assert delete.await_count == 1
    assert "synthetic private failure detail" not in json.dumps(current)


@pytest.mark.anyio
async def test_expired_inflight_lease_requires_new_explicit_key_and_remains_bounded():
    now = datetime(2026, 10, 17, tzinfo=timezone.utc)
    db = FakeDb(); job, tracker = await ready(db, clock=lambda: now)
    original = db["ai_draft_jobs"].update_one
    async def lose_final(query, update, **kwargs):
        if update["$set"]["provider_file_cleanup"]["status"] == "confirmed_deleted": raise RuntimeError("lost")
        return await original(query, update, **kwargs)
    db["ai_draft_jobs"].update_one = lose_final
    with pytest.raises(AIFileCleanupStateError):
        await tracker.attempt("explicit-retry-01", AsyncMock(return_value="provider_confirmed_deleted"))
    db["ai_draft_jobs"].update_one = original
    later = JobFileCleanup(db, job, clock=lambda: now + timedelta(seconds=121))
    delete = AsyncMock(return_value="provider_file_not_found")
    await later.attempt("explicit-retry-01", delete)
    delete.assert_not_awaited()
    final = await later.attempt("explicit-retry-02", delete)
    assert final["provider_file_cleanup"]["status"] == "cleanup_pending"
    assert cleanup_projection(final)["attempt_count"] == 3
    assert cleanup_projection(final)["retry_allowed"] is False


@pytest.mark.anyio
@pytest.mark.parametrize("code,body,expected", [
    (200, {"id": FILE, "deleted": True}, "provider_confirmed_deleted"),
    (200, {"id": "file-other", "deleted": True}, "provider_response_unconfirmed"),
    (200, {"id": FILE, "deleted": False}, "provider_response_unconfirmed"),
    (200, {"deleted": True}, "provider_response_unconfirmed"),
    (200, [], "provider_response_unconfirmed"),
    (404, {}, "provider_file_not_found"),
    (500, {"private": "provider error"}, "provider_response_unconfirmed"),
])
async def test_delete_response_classification_never_infers_absence(code, body, expected):
    extractor = OpenAIDraftExtractor(api_key="synthetic-offline")
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(code, json=body))) as client:
        assert await extractor._delete_openai_file(client, FILE) == expected


@pytest.mark.anyio
async def test_real_pdf_failure_keeps_pending_cleanup_and_stops_semantic_fallback():
    db = FakeDb(); job = job_fixture(); await db["ai_draft_jobs"].insert_one(job)
    calls = []; real_client = httpx.AsyncClient
    def transport(req):
        calls.append((req.method, req.url.path))
        if req.method == "DELETE": return httpx.Response(500, json={"private": "detail"})
        if req.url.path == "/v1/files": return httpx.Response(200, json={"id": FILE})
        assert json.loads(req.content)["store"] is False
        return httpx.Response(200, json={"status": "incomplete", "output_text": "{}"})
    extractor = OpenAIDraftExtractor(api_key="synthetic-offline")
    with patch("services.ai_draft_extractor.httpx.AsyncClient", side_effect=lambda **kw: real_client(transport=httpx.MockTransport(transport), **kw)), \
         patch.object(extractor, "_extract_pdf_text") as fallback:
        with pytest.raises(RuntimeError, match="not complete"):
            await extractor.extract(source_type="invoice", prompt="Draft only", file_bytes=b"%PDF fake", mime_type="application/pdf", file_lifecycle=JobFileCleanup(db, job))
    fallback.assert_not_called()
    state = (await db["ai_draft_jobs"].find_one({"id": job["id"]}))["provider_file_cleanup"]
    assert state["status"] == "cleanup_pending" and state["file_id"] == FILE
    assert calls == [("POST", "/v1/files"), ("POST", "/v1/responses"), ("DELETE", f"/v1/files/{FILE}")]


@pytest.mark.anyio
async def test_journal_failure_prevents_upload_and_known_file_failure_prevents_generation():
    for fail_stage in ("begin", "register"):
        db = FakeDb(); job = job_fixture(); await db["ai_draft_jobs"].insert_one(job)
        tracker = JobFileCleanup(db, job)
        setattr(tracker, "begin_upload" if fail_stage == "begin" else "register_file", AsyncMock(side_effect=AIFileCleanupStateError("not durable")))
        calls = []; real_client = httpx.AsyncClient
        def transport(req):
            calls.append(req.url.path)
            return httpx.Response(200, json={"id": FILE})
        extractor = OpenAIDraftExtractor(api_key="synthetic-offline")
        with patch("services.ai_draft_extractor.httpx.AsyncClient", side_effect=lambda **kw: real_client(transport=httpx.MockTransport(transport), **kw)), patch.object(extractor, "_extract_pdf_text") as fallback:
            with pytest.raises(AIFileCleanupStateError):
                await extractor.extract(source_type="invoice", prompt="Draft only", file_bytes=b"%PDF fake", mime_type="application/pdf", file_lifecycle=tracker)
        fallback.assert_not_called()
        assert calls == ([] if fail_stage == "begin" else ["/v1/files"])


@pytest.mark.anyio
async def test_all_response_builders_explicitly_disable_storage_without_changing_review_boundary():
    extractor = OpenAIDraftExtractor(api_key="synthetic-offline")
    with patch.object(extractor, "_responses", new=AsyncMock(return_value={"output_text": "{}"})) as response:
        await extractor._extract_text(source_type="invoice", prompt="Review", text="Synthetic")
        await extractor._extract_image(source_type="photo_inventory", prompt="Review", file_bytes=b"fake", mime_type="image/png")
        await extractor._extract_pdf_images(source_type="invoice", prompt="Review", page_image_urls=["data:image/png;base64,AA=="])
    assert response.await_count == 3
    assert all(call.args[0]["store"] is False for call in response.await_args_list)


@pytest.mark.anyio
async def test_response_transport_enforces_false_even_if_a_caller_requests_storage():
    seen = []; real_client = httpx.AsyncClient
    def transport(req):
        seen.append(json.loads(req.content)); return httpx.Response(200, json={"output_text": "{}"})
    with patch("services.ai_draft_extractor.httpx.AsyncClient", side_effect=lambda **kw: real_client(transport=httpx.MockTransport(transport), **kw)):
        await OpenAIDraftExtractor(api_key="synthetic-offline")._responses({"model": "gpt-4.1-mini", "store": True})
    assert seen == [{"model": "gpt-4.1-mini", "store": False}]


@pytest.mark.anyio
async def test_actual_job_routes_persist_failed_pdf_cleanup_and_retry_without_new_generation():
    db = FakeDb()
    storage = FakeStorage()
    content = b"%PDF synthetic source"
    storage.objects["synthetic/private.pdf"] = content
    await db["ai_draft_sources"].insert_one({
        "id": "a7-uploaded-source", "barn_id": USER["barn_id"], "user_id": USER["id"],
        "source_type": "invoice", "status": "uploaded", "mime_type": "application/pdf",
        "storage_key": "synthetic/private.pdf", "byte_size": len(content),
    })
    calls = []; delete_count = 0; real_client = httpx.AsyncClient
    def transport(req):
        nonlocal delete_count
        calls.append((req.method, req.url.path))
        if req.method == "DELETE":
            delete_count += 1
            return httpx.Response(500 if delete_count == 1 else 200, json={"id": FILE, "deleted": delete_count > 1})
        if req.url.path == "/v1/files": return httpx.Response(200, json={"id": FILE})
        assert json.loads(req.content)["store"] is False
        return httpx.Response(200, json={"status": "incomplete", "output_text": "{}"})
    extractor = OpenAIDraftExtractor(api_key="synthetic-offline")
    with patch("services.ai_draft_extractor.httpx.AsyncClient", side_effect=lambda **kw: real_client(transport=httpx.MockTransport(transport), **kw)), TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        result = client.post("/api/ai/draft-jobs", json={"source_type": "invoice", "source_id": "a7-uploaded-source", "idempotency_key": "a7-create-exact"})
        assert result.status_code == 502
        stored = db["ai_draft_jobs"].rows[0]; job_id = stored["id"]
        pending = client.get(f"/api/ai/draft-jobs/{job_id}").json()["job"]
        assert pending["provider_file_cleanup"]["status"] == "cleanup_pending"
        assert pending["provider_persistence_policy"] == "responses-store-false-v1"
        assert FILE not in json.dumps(pending)
        usage = deepcopy(db["ai_usage_daily"].rows)
        retry = client.post(f"/api/ai/draft-jobs/{job_id}/provider-file-cleanup", json={"request_id": "explicit-a7-retry"})
        assert retry.status_code == 200, retry.text
        assert retry.json()["job"]["provider_file_cleanup"]["status"] == "confirmed_deleted"
        assert retry.json()["job"]["status"] == "extraction_failed"
        assert retry.json()["job"]["output_version"] == pending["output_version"]
        assert db["ai_usage_daily"].rows == usage
        assert not db["inventory"].rows and not db["ai_work_repair_tickets"].rows
    assert calls == [("POST", "/v1/files"), ("POST", "/v1/responses"), ("DELETE", f"/v1/files/{FILE}"), ("DELETE", f"/v1/files/{FILE}")]


@pytest.mark.anyio
async def test_retry_route_scope_projection_and_replay_leave_job_output_and_usage_unchanged():
    db = FakeDb(); job, _ = await ready(db)
    before = deepcopy(db["ai_draft_jobs"].rows[0]); version = _job_projection(before)["output_version"]
    extractor = OpenAIDraftExtractor(api_key="synthetic-offline")
    with patch.object(extractor, "delete_remote_file", new=AsyncMock(return_value="provider_confirmed_deleted")) as delete:
        for actor, status in [({**USER, "id": "other"}, 404), ({**USER, "barn_id": "other"}, 404), ({**USER, "role": "rider"}, 403)]:
            with TestClient(app_for(db, actor, extractor=extractor)) as client:
                assert client.post("/api/ai/draft-jobs/a7-job/provider-file-cleanup", json={"request_id": "explicit-retry-01"}).status_code == status
        delete.assert_not_awaited()
        with TestClient(app_for(db, USER, extractor=extractor)) as client:
            result = client.post("/api/ai/draft-jobs/a7-job/provider-file-cleanup", json={"request_id": "explicit-retry-01"})
            assert result.status_code == 200, result.text
            assert result.headers["cache-control"] == "no-store, private"
            assert result.json()["job"]["output_version"] == version
            assert FILE not in result.text
            assert client.post("/api/ai/draft-jobs/a7-job/provider-file-cleanup", json={"request_id": "explicit-retry-01"}).json() == result.json()
        assert delete.await_count == 1
    assert set(db) <= {"ai_draft_jobs", "ai_draft_sources", "inventory", "ai_work_repair_tickets"}
    assert all(not collection.rows for name, collection in db.items() if name != "ai_draft_jobs")


@pytest.mark.anyio
async def test_legacy_jobs_are_untracked_and_do_not_receive_invented_policy_or_ids():
    job = {**job_fixture(), "status": "draft_ready"}
    output = _job_projection(job)
    assert output["provider_persistence_policy"] == "not_recorded"
    assert output["provider_file_cleanup"]["status"] == "not_recorded"
    assert output["provider_file_cleanup"]["retry_allowed"] is False


@pytest.mark.anyio
@pytest.mark.requires_mongo
async def test_real_mongo_cas_limits_concurrent_attempts_to_one_exact_file():
    from motor.motor_asyncio import AsyncIOMotorClient
    from test_input_recovery import _require_local_test_mongo
    url = os.environ.get("INPUT_RECOVERY_TEST_MONGO_URL")
    if not url: pytest.skip("local test Mongo is not configured")
    _require_local_test_mongo(url)
    client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=2000)
    name = "es_a7_cleanup_" + uuid.uuid4().hex
    assert name not in await client.list_database_names()
    db = client[name]
    try:
        job, _ = await ready(db)
        barrier = asyncio.Barrier(2); calls = []
        async def delete(file_id):
            calls.append(file_id); return "provider_confirmed_deleted"
        contenders = [JobFileCleanup(db, job), JobFileCleanup(db, job)]
        for contender in contenders:
            original = contender._replace
            async def both_read_before_cas(previous, state, original=original):
                if state["status"] == "cleanup_in_progress": await barrier.wait()
                return await original(previous, state)
            contender._replace = both_read_before_cas
        results = await asyncio.gather(*[c.attempt(f"explicit-race-{i}", delete) for i, c in enumerate(contenders)], return_exceptions=True)
        assert sum(isinstance(r, AIFileCleanupConflict) for r in results) == 1
        result = next(r for r in results if isinstance(r, dict))
        assert calls == [FILE]
        assert result["provider_file_cleanup"]["status"] == "confirmed_deleted"
        assert await db.ai_draft_jobs.count_documents({}) == 1
    finally:
        await client.drop_database(name); client.close()


@pytest.mark.anyio
async def test_timed_out_delete_records_unknown_outcome_without_an_automatic_second_attempt():
    db = FakeDb(); job, _ = await ready(db)
    cancelled = asyncio.Event(); calls = []
    async def never_finishes(file_id):
        calls.append(file_id)
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
    with patch("services.ai_file_cleanup.DELETE_TIMEOUT_SECONDS", 0.01):
        result = await JobFileCleanup(db, job).attempt("explicit-timeout-01", never_finishes)
    assert cancelled.is_set() and calls == [FILE]
    state = result["provider_file_cleanup"]
    assert state["status"] == "cleanup_pending"
    assert state["last_outcome"] == "transport_outcome_unknown"
    assert len(state["attempts"]) == 2
    assert state["attempts"][-1]["request_id"] == "explicit-timeout-01"
    assert cleanup_projection(result)["retry_allowed"] is True
    assert (await JobFileCleanup(db, job).attempt("explicit-timeout-01", never_finishes)) == result
    assert calls == [FILE]
