"""Image quota admission uses verified dimensions, never compressed-byte tokens."""
import copy
import io
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from routes.ai_assistant import _today_key
from test_ai_create_receipts import Extractor, UniqueCollection
from test_ai_draft_pipeline import FakeDb, FakeStorage, app_for

USER = {"id": "image-author", "barn_id": "image-barn", "role": "barn_manager"}


def image_bytes(size=(1448, 1086), compress_level=0):
    output = io.BytesIO()
    Image.new("RGB", size, (40, 80, 120)).save(output, format="PNG", compress_level=compress_level)
    return output.getvalue()


class ImageStorage(FakeStorage):
    def __init__(self, content):
        super().__init__()
        self.content = content
        self.presign_count = 0

    def presigned_put(self, **kwargs):
        self.presign_count += 1
        return super().presigned_put(**kwargs)

    def read_bytes(self, *, key, mime_type, max_bytes=None):
        self.read_count += 1
        return SimpleNamespace(bytes_value=self.content, mime_type=mime_type)


class ImageExtractor(Extractor):
    model = "gpt-4.1-mini"


def fixtures(content=None):
    db = FakeDb()
    db["ai_draft_jobs"] = UniqueCollection()
    return db, ImageStorage(content if content is not None else image_bytes()), ImageExtractor()


def upload(client, content, declared=None):
    size = len(content) if declared is None else declared
    intent = client.post("/api/ai/draft-jobs/upload-intents", json={
        "source_type": "photo_inventory", "filename": "synthetic.png", "mime_type": "image/png", "byte_size": size,
    })
    assert intent.status_code == 201, intent.text
    source = intent.json()["source"]
    confirmed = client.post(f"/api/ai/draft-jobs/upload-intents/{source['id']}/confirm", json={"source_id": source["id"], "byte_size": size, "sha256": "a" * 64})
    assert confirmed.status_code == 200, confirmed.text
    return {"idempotency_key": "image-intent-123", "source_type": "photo_inventory", "source_id": source["id"], "prompt": "Review visible inventory only."}


def test_normal_image_fits_token_quota_by_dimensions_not_compressed_bytes(monkeypatch):
    monkeypatch.setenv("AI_DAILY_ESTIMATED_TOKEN_LIMIT", "20000")
    db, storage, extractor = fixtures()
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        body = upload(client, storage.content)
        result = client.post("/api/ai/draft-jobs", json=body)
    assert result.status_code == 201, result.text
    assert extractor.calls == 1
    assert db["ai_usage_daily"].rows[0]["estimated_tokens_used"] < 20000


def test_known_byte_refusal_happens_before_presign_or_source_insert(monkeypatch):
    monkeypatch.setenv("AI_DAILY_SOURCE_BYTE_LIMIT", "310000")
    db, storage, extractor = fixtures(b"unused")
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        result = client.post("/api/ai/draft-jobs/upload-intents", json={
            "source_type": "photo_inventory", "filename": "synthetic.png", "mime_type": "image/png", "byte_size": 2377834,
        })
    assert result.status_code == 429, result.text
    assert storage.presign_count == storage.read_count == extractor.calls == 0
    assert not db.get("ai_draft_sources")
    assert db["ai_usage_daily"].rows == []


@pytest.mark.parametrize("width,height,expected", [(1, 1, 2), (32, 32, 2), (33, 32, 4), (1448, 1086, 2534), (1086, 1448, 2534), (2048, 2048, 6636), (4096, 4096, 6636), (4096, 512, 830)])
def test_image_patch_estimate_documented_boundaries(width, height, expected):
    from services.ai_usage_estimator import image_input_tokens
    assert image_input_tokens(width, height) == expected


def test_compression_changes_byte_quota_but_not_image_tokens_and_request_text_is_counted():
    from services.ai_usage_estimator import estimate_image_usage
    from services.ai_draft_extractor import image_request_text
    text = image_request_text("photo_inventory", "Count visible inventory. 不明")
    estimates = [estimate_image_usage(file_bytes=image_bytes(compress_level=level), mime_type="image/png", model="gpt-4.1-mini", request_text=text, output_token_budget=1800) for level in (0, 9)]
    assert estimates[0]["source_bytes"] > estimates[1]["source_bytes"] * 100
    for result in estimates:
        assert result["estimated_image_input_tokens"] == 2534
        assert result["estimated_text_input_tokens"] == len(text.encode("utf-8"))
        assert result["estimated_total_tokens"] == 2534 + len(text.encode("utf-8")) + 1800
        assert "Count visible" not in str(result)
    assert estimates[0]["estimated_total_tokens"] == estimates[1]["estimated_total_tokens"]


@pytest.mark.parametrize("model,supported", [("gpt-4.1-mini", True), ("gpt-4.1-mini-2025-04-14", True), ("gpt-4.1", False), ("gpt-4.1-mini-unknown", False), (None, False)])
def test_estimator_never_assumes_unknown_model_rules(model, supported):
    from services.ai_usage_estimator import supports_image_estimate
    assert supports_image_estimate(model=model, mime_type="image/png") is supported
    assert not supports_image_estimate(model=model, mime_type="application/pdf")
    assert not supports_image_estimate(model=model, mime_type="image/png", detail="original")


@pytest.mark.parametrize("config,usage,reason", [
    ({"AI_DAILY_JOB_LIMIT": "2"}, {"draft_jobs_created": 2}, "job limit"),
    ({"AI_DAILY_ESTIMATED_TOKEN_LIMIT": "2000"}, {"estimated_tokens_used": 200}, "token budget"),
    ({"AI_DAILY_SOURCE_BYTE_LIMIT": "100"}, {"source_bytes_processed": 91}, "source processing budget"),
])
def test_early_refusal_is_server_authority_with_redacted_audit_and_unchanged_counters(monkeypatch, config, usage, reason):
    for name, value in config.items(): monkeypatch.setenv(name, value)
    db, storage, extractor = fixtures(b"unused")
    row = {"barn_id": USER["barn_id"], "date": _today_key(), **usage}
    db["ai_usage_daily"].rows.append(copy.deepcopy(row))
    audit = []
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor, audit_sink=audit)) as client:
        result = client.post("/api/ai/draft-jobs/upload-intents", json={"source_type": "photo_inventory", "filename": "private-name.png", "prompt_hint": "private words", "mime_type": "image/png", "byte_size": 10})
    assert result.status_code == 429 and reason in result.text
    assert storage.presign_count == storage.read_count == extractor.calls == 0
    assert not db.get("ai_draft_sources")
    assert db["ai_usage_daily"].rows == [row]
    assert audit[-1]["action"] == "ai.source.upload_intent.budget_refused"
    assert "private-name" not in str(audit) and "private words" not in str(audit)


@pytest.mark.parametrize("config", [{"AI_DAILY_SOURCE_BYTE_LIMIT": "10", "AI_DAILY_ESTIMATED_TOKEN_LIMIT": "1801", "AI_DAILY_JOB_LIMIT": "1"}, {"AI_DAILY_SOURCE_BYTE_LIMIT": "0", "AI_DAILY_ESTIMATED_TOKEN_LIMIT": "0", "AI_DAILY_JOB_LIMIT": "0"}, {"AI_BUDGET_ENFORCEMENT_ENABLED": "false", "AI_DAILY_SOURCE_BYTE_LIMIT": "1", "AI_DAILY_ESTIMATED_TOKEN_LIMIT": "1"}])
def test_equal_limits_zero_limits_and_disabled_enforcement_keep_existing_semantics(monkeypatch, config):
    for name, value in config.items(): monkeypatch.setenv(name, value)
    db, storage, extractor = fixtures(b"unused")
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        result = client.post("/api/ai/draft-jobs/upload-intents", json={"source_type": "photo_inventory", "filename": "synthetic.png", "mime_type": "image/png", "byte_size": 10})
    assert result.status_code == 201, result.text
    assert storage.presign_count == 1 and storage.read_count == extractor.calls == 0


def test_existing_confirmed_source_is_rechecked_before_storage_if_budget_changes(monkeypatch):
    db, storage, extractor = fixtures(image_bytes((32, 32)))
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        body = upload(client, storage.content)
        monkeypatch.setenv("AI_DAILY_SOURCE_BYTE_LIMIT", "1")
        result = client.post("/api/ai/draft-jobs", json=body)
    assert result.status_code == 429
    assert storage.read_count == extractor.calls == 0
    assert db["ai_draft_jobs"].rows == []


def test_final_dimension_estimate_refuses_before_job_provider_or_usage(monkeypatch):
    monkeypatch.setenv("AI_DAILY_ESTIMATED_TOKEN_LIMIT", "1801")
    db, storage, extractor = fixtures(image_bytes((32, 32)))
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        body = upload(client, storage.content)
        result = client.post("/api/ai/draft-jobs", json=body)
    assert result.status_code == 429
    assert storage.read_count == 1 and extractor.calls == 0
    assert db["ai_draft_jobs"].rows == [] and db["ai_usage_daily"].rows == []


@pytest.mark.parametrize("content,declared", [(b"not an image", None), (image_bytes((32, 32)), 10)])
def test_unverified_or_underdeclared_image_never_reaches_provider(content, declared):
    db, storage, extractor = fixtures(content)
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        body = upload(client, storage.content, declared)
        result = client.post("/api/ai/draft-jobs", json=body)
    assert result.status_code == 400
    assert extractor.calls == 0 and db["ai_draft_jobs"].rows == []
    assert db["ai_usage_daily"].rows == []


def test_image_estimate_is_prospective_and_completed_receipt_replays_at_exhausted_quota(monkeypatch):
    db, storage, extractor = fixtures(image_bytes((32, 32)))
    old = {"barn_id": USER["barn_id"], "date": _today_key(), "draft_jobs_created": 2, "estimated_tokens_used": 3771, "source_bytes_processed": 683}
    db["ai_usage_daily"].rows.append(copy.deepcopy(old))
    old_job = {"id": "historical", "status": "draft_ready", "usage_estimate": {"estimated_total_tokens": 1886}}
    db["ai_draft_jobs"].rows.append(copy.deepcopy(old_job))
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        body = upload(client, storage.content)
        first = client.post("/api/ai/draft-jobs", json=body)
        assert first.status_code == 201, first.text
        estimate = db["ai_draft_jobs"].rows[-1]["usage_estimate"]
        usage = copy.deepcopy(db["ai_usage_daily"].rows[0])
        assert usage["draft_jobs_created"] == 3
        assert usage["estimated_tokens_used"] == 3771 + estimate["estimated_total_tokens"]
        assert usage["source_bytes_processed"] == 683 + len(storage.content)
        assert db["ai_draft_jobs"].rows[0] == old_job
        monkeypatch.setenv("AI_DAILY_JOB_LIMIT", "1")
        replay = client.post("/api/ai/draft-jobs", json=body)
        assert replay.status_code == 201 and replay.json()["create_replayed"]
        assert replay.json()["job"] == first.json()["job"]
        changed = client.post("/api/ai/draft-jobs", json={**body, "prompt": "Different prompt"})
        assert changed.status_code == 409
    assert storage.read_count == extractor.calls == 1
    assert db["ai_usage_daily"].rows[0] == usage


def test_unknown_model_keeps_legacy_binary_estimate(monkeypatch):
    monkeypatch.setenv("AI_DAILY_ESTIMATED_TOKEN_LIMIT", "20000")
    db, storage, extractor = fixtures()
    extractor.model = "unknown-model"
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        body = upload(client, storage.content)
        result = client.post("/api/ai/draft-jobs", json=body)
    assert result.status_code == 429
    assert storage.read_count == extractor.calls == 0


def test_private_image_read_is_bounded_and_closes_the_stream():
    from services.ai_draft_extractor import AIStorageClient
    class Stream:
        def __init__(self): self.reads = []; self.closed = False
        def read(self, size): self.reads.append(size); return b"x" * size
        def close(self): self.closed = True
    stream = Stream()
    storage = AIStorageClient()
    storage.bucket = "synthetic"
    storage._s3 = lambda: SimpleNamespace(get_object=lambda **kwargs: {"Body": stream})
    with pytest.raises(ValueError, match="confirmed byte size"):
        storage.read_bytes(key="synthetic", mime_type="image/png", max_bytes=10)
    assert stream.reads == [11] and stream.closed


def test_malicious_huge_dimension_header_is_refused_before_pixel_decode():
    import struct
    import zlib
    content = bytearray(image_bytes((32, 32)))
    content[16:24] = struct.pack(">II", 1_000_000, 1_000_000)
    content[29:33] = struct.pack(">I", zlib.crc32(content[12:29]))
    db, storage, extractor = fixtures(bytes(content))
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        body = upload(client, storage.content)
        result = client.post("/api/ai/draft-jobs", json=body)
    assert result.status_code == 400
    assert extractor.calls == 0 and db["ai_draft_jobs"].rows == []


@pytest.mark.parametrize("max_pixels", [1000, 500])
def test_decompression_bomb_warning_and_error_both_fail_closed(monkeypatch, max_pixels):
    content = image_bytes((32, 32))
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", max_pixels)
    db, storage, extractor = fixtures(content)
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        body = upload(client, content)
        result = client.post("/api/ai/draft-jobs", json=body)
    assert result.status_code == 400 and extractor.calls == 0


def test_image_unknown_claim_ack_stays_held_without_provider_or_usage():
    from pymongo.errors import AutoReconnect
    db, storage, extractor = fixtures(image_bytes((32, 32)))
    original = db["ai_draft_jobs"].insert_one
    async def lost_ack(doc, **kwargs):
        await original(doc, **kwargs)
        raise AutoReconnect("synthetic lost claim acknowledgment")
    db["ai_draft_jobs"].insert_one = lost_ack
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor), raise_server_exceptions=False) as client:
        body = upload(client, storage.content)
        assert client.post("/api/ai/draft-jobs", json=body).status_code == 500
        replay = client.post("/api/ai/draft-jobs", json=body)
        assert replay.status_code == 201 and replay.json()["job"]["status"] == "running"
    assert storage.read_count == 1 and extractor.calls == 0
    assert db["ai_usage_daily"].rows == []


@pytest.mark.requires_mongo
def test_real_mongo_same_key_images_only_claim_one_usage_and_provider(_require_mongo, monkeypatch):
    monkeypatch.setenv("AI_DAILY_JOB_LIMIT", "1")
    import asyncio
    import os
    import uuid
    from fastapi import Response
    from motor.motor_asyncio import AsyncIOMotorClient
    from starlette.requests import Request
    from routes.ai_assistant import build_router, DraftJobCreateIn
    from test_input_recovery import _require_local_test_mongo
    uri = os.environ["MONGO_URL"]
    _require_local_test_mongo(uri)
    async def run():
        mongo = AsyncIOMotorClient(uri, directConnection=True, serverSelectionTimeoutMS=3000)
        name = "es_ai_image_receipt_" + uuid.uuid4().hex
        db = mongo[name]
        content = image_bytes((32, 32))
        storage = ImageStorage(content)
        entered, release = asyncio.Event(), asyncio.Event()
        class BlockingExtractor(ImageExtractor):
            async def extract(self, **kwargs):
                entered.set()
                await release.wait()
                return await super().extract(**kwargs)
        extractor = BlockingExtractor()
        async def audit(**kwargs): pass
        router = build_router(db=db, get_current_user=lambda: USER, storage_client=storage, extractor=extractor, audit_record=audit)
        create = next(r.endpoint for r in router.routes if r.name == "create_draft_job")
        receipt = next(r.endpoint for r in router.routes if r.name == "get_create_receipt")
        request = Request({"type": "http", "headers": []})
        source = {"id": "image-source", "barn_id": USER["barn_id"], "user_id": USER["id"], "source_type": "photo_inventory", "status": "uploaded", "mime_type": "image/png", "storage_key": "synthetic", "byte_size": len(content), "confirmed_byte_size": len(content)}
        body = DraftJobCreateIn(idempotency_key="concurrent-image-123", source_type="photo_inventory", source_id=source["id"])
        tasks = []
        try:
            await db.ai_draft_sources.insert_one(source)
            tasks = [asyncio.create_task(create(body, request, USER)) for _ in range(8)]
            await asyncio.wait_for(entered.wait(), 3)
            assert (await receipt(body.idempotency_key, Response(), USER))["job"]["status"] == "running"
            release.set()
            results = await asyncio.gather(*tasks)
            assert len({r["job"]["id"] for r in results}) == 1
            assert sum(r.get("create_replayed", False) for r in results) == 7
            assert extractor.calls == 1
            assert await db.ai_draft_jobs.count_documents({}) == 1
            usage = await db.ai_usage_daily.find_one({})
            job = await db.ai_draft_jobs.find_one({})
            assert usage["draft_jobs_created"] == 1
            assert usage["source_bytes_processed"] == len(content)
            assert usage["estimated_tokens_used"] == job["usage_estimate"]["estimated_total_tokens"]
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
            await mongo.drop_database(name)
            mongo.close()
    asyncio.run(run())


def test_overlarge_confirmed_size_cannot_unbound_storage_read_when_daily_enforcement_is_off(monkeypatch):
    monkeypatch.setenv("AI_BUDGET_ENFORCEMENT_ENABLED", "false")
    db, storage, extractor = fixtures(image_bytes((32, 32)))
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        body = upload(client, storage.content)
        db["ai_draft_sources"].rows[0]["confirmed_byte_size"] = 21 * 1024 * 1024
        result = client.post("/api/ai/draft-jobs", json=body)
    assert result.status_code == 400 and storage.read_count == extractor.calls == 0


def test_shared_image_text_and_detail_are_the_actual_provider_request():
    import asyncio
    from services.ai_draft_extractor import OpenAIDraftExtractor, image_request_text
    from services.ai_usage_estimator import IMAGE_DETAIL
    sent = []
    extractor = OpenAIDraftExtractor(api_key="synthetic-no-network")
    async def respond(payload):
        sent.append(payload)
        return {"output_text": '{"source_category":"photo_inventory","draft_inventory_candidates":[]}'}
    extractor._responses = respond
    asyncio.run(extractor._extract_image(source_type="photo_inventory", prompt="Review this exact task", file_bytes=b"synthetic", mime_type="image/png"))
    assert len(sent) == 1
    content = sent[0]["input"][0]["content"]
    assert content[0]["text"] == image_request_text("photo_inventory", "Review this exact task")
    assert content[1]["detail"] == IMAGE_DETAIL == "low"
    assert sent[0]["max_output_tokens"] == 1800


@pytest.mark.parametrize("winner_visible_on_usage_read", [1, 2])
def test_same_key_winner_during_either_admission_check_replays_instead_of_budget_denial(monkeypatch, winner_visible_on_usage_read):
    monkeypatch.setenv("AI_DAILY_JOB_LIMIT", "1")
    db, storage, extractor = fixtures(image_bytes((32, 32)))
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        body = upload(client, storage.content)
        first = client.post("/api/ai/draft-jobs", json=body)
        assert first.status_code == 201
        winner = copy.deepcopy(db["ai_draft_jobs"].rows[0])
        spent = copy.deepcopy(db["ai_usage_daily"].rows[0])
        # Model a concurrent request whose receipt/counter becomes visible only
        # after this request's initial receipt lookup. These are in-memory fixtures.
        db["ai_draft_jobs"].rows.clear()
        db["ai_usage_daily"].rows.clear()
        find_usage = db["ai_usage_daily"].find_one
        reads = 0
        async def make_winner_visible(query, projection=None, **kwargs):
            nonlocal reads
            reads += 1
            if reads == winner_visible_on_usage_read:
                db["ai_draft_jobs"].rows.append(winner)
                db["ai_usage_daily"].rows.append(spent)
            return await find_usage(query, projection, **kwargs)
        db["ai_usage_daily"].find_one = make_winner_visible
        replay = client.post("/api/ai/draft-jobs", json=body)
    assert replay.status_code == 201 and replay.json()["create_replayed"]
    assert replay.json()["job"] == first.json()["job"]
    assert extractor.calls == 1
    assert db["ai_usage_daily"].rows == [spent]
    assert len(db["ai_draft_jobs"].rows) == 1


@pytest.mark.parametrize("format_name,mime_type", [("JPEG", "image/jpeg"), ("WEBP", "image/webp")])
def test_supported_image_formats_use_their_verified_dimensions(format_name, mime_type):
    from services.ai_usage_estimator import estimate_image_usage
    stream = io.BytesIO()
    Image.new("RGB", (33, 32), (1, 2, 3)).save(stream, format=format_name)
    result = estimate_image_usage(file_bytes=stream.getvalue(), mime_type=mime_type, model="gpt-4.1-mini", request_text="Review", output_token_budget=1800)
    assert result["estimated_image_input_tokens"] == 4
    with pytest.raises(ValueError, match="format"):
        estimate_image_usage(file_bytes=stream.getvalue(), mime_type="image/png", model="gpt-4.1-mini", request_text="Review", output_token_budget=1800)


@pytest.mark.parametrize("failure_mode", ["confirmed_cap", "storage_size", "byte_mismatch", "invalid_image"])
@pytest.mark.parametrize("changed_request", [False, True])
def test_image_validation_refusal_reconciles_a_same_key_winner_without_clearing_unknown_receipt(failure_mode, changed_request):
    db, storage, extractor = fixtures(image_bytes((32, 32)))
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        body = upload(client, storage.content)
        first = client.post("/api/ai/draft-jobs", json=body)
        assert first.status_code == 201
        winner = copy.deepcopy(db["ai_draft_jobs"].rows[0])
        spent = copy.deepcopy(db["ai_usage_daily"].rows[0])
        db["ai_draft_jobs"].rows.clear()
        db["ai_usage_daily"].rows.clear()
        original_find = db["ai_usage_daily"].find_one
        async def concurrent_winner(query, projection=None, **kwargs):
            if not db["ai_draft_jobs"].rows:
                db["ai_draft_jobs"].rows.append(winner)
                db["ai_usage_daily"].rows.append(spent)
            return await original_find(query, projection, **kwargs)
        db["ai_usage_daily"].find_one = concurrent_winner
        if failure_mode == "confirmed_cap":
            db["ai_draft_sources"].rows[0]["confirmed_byte_size"] = 21 * 1024 * 1024
        elif failure_mode == "storage_size":
            def bad_read(**kwargs): raise ValueError("synthetic oversized stream")
            storage.read_bytes = bad_read
        elif failure_mode == "byte_mismatch":
            storage.content = b"short"
        else:
            storage.content = b"x" * len(storage.content)
        if changed_request:
            body = {**body, "prompt": "This is a changed request"}
        replay = client.post("/api/ai/draft-jobs", json=body)
    if changed_request:
        assert replay.status_code == 409, replay.text
        assert replay.json()["detail"]["code"] == "create_request_conflict"
    else:
        assert replay.status_code == 201, replay.text
        assert replay.json()["create_replayed"]
        assert replay.json()["job"] == first.json()["job"]
    assert extractor.calls == 1
    assert db["ai_usage_daily"].rows == [spent]
    assert db["ai_draft_jobs"].rows == [winner]


@pytest.mark.parametrize("status", [400, 429])
@pytest.mark.parametrize("late_winner", [False, True])
def test_keyed_image_admission_stays_held_even_when_winner_arrives_after_last_absent_read(monkeypatch, status, late_winner):
    db, storage, extractor = fixtures(image_bytes((32, 32)))
    with TestClient(app_for(db, USER, storage=storage, extractor=extractor)) as client:
        body = upload(client, storage.content)
        first = client.post("/api/ai/draft-jobs", json=body)
        assert first.status_code == 201
        winner = copy.deepcopy(db["ai_draft_jobs"].rows[0])
        spent = copy.deepcopy(db["ai_usage_daily"].rows[0])
        db["ai_draft_jobs"].rows.clear()
        db["ai_usage_daily"].rows.clear()
        if status == 400:
            storage.content = b"x" * len(storage.content)
        else:
            monkeypatch.setenv("AI_DAILY_ESTIMATED_TOKEN_LIMIT", "1801")
        original_find = db["ai_draft_jobs"].find_one
        reads = 0
        async def winner_after_snapshot(query, projection=None, **kwargs):
            nonlocal reads
            reads += 1
            observed = await original_find(query, projection, **kwargs)
            if reads == 2 and late_winner:
                assert observed is None
                db["ai_draft_jobs"].rows.append(winner)
                db["ai_usage_daily"].rows.append(spent)
            return observed
        db["ai_draft_jobs"].find_one = winner_after_snapshot
        refusal = client.post("/api/ai/draft-jobs", json=body)
        assert refusal.status_code == status
        assert refusal.json()["detail"]["code"] == "image_admission_requires_reconciliation"
        assert refusal.json()["detail"]["provider_started_by_this_attempt"] is False
        receipt = client.get("/api/ai/draft-jobs/create-receipts/" + body["idempotency_key"])
    assert extractor.calls == 1
    if late_winner:
        assert receipt.status_code == 200
        assert receipt.json()["job"] == first.json()["job"]
        assert db["ai_draft_jobs"].rows == [winner]
        assert db["ai_usage_daily"].rows == [spent]
    else:
        assert receipt.status_code == 404
        assert db["ai_draft_jobs"].rows == db["ai_usage_daily"].rows == []
