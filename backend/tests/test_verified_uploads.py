"""FF-31-R001: an upload is confirmed against what the store holds, not the
client's word (COMMS_FEATURES=verified_uploads).

Real MongoDB with a fake store. The provider grant check is stubbed here (it
is tested in the provider document suites); this file is about verification.
"""
import asyncio
import uuid

import pytest
from fastapi import HTTPException

from core import horse_documents as hdocs
from core import provider_documents as pdocs
from core import upload_verification
from core.mongo import mongo_client_kwargs

PROVIDER = {"id": "prov-1", "role": "service_provider", "barn_id": "barn-a", "full_name": "Dr. Hale"}
OWNER = {"id": "owner-1", "role": "horse_owner", "barn_id": "barn-a", "full_name": "Owner"}
HORSE = {"id": "h-1", "barn_id": "barn-a", "name": "Halo", "owner_id": "owner-1"}


class Store:
    def __init__(self, answer):
        self.answer, self.keys = answer, []

    def name(self):
        return "fake"

    async def stat(self, key):
        self.keys.append(key)
        await asyncio.sleep(0.05)  # a real store answers later: concurrent confirmations overlap here
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def provider_row(**extra):
    return {"id": "pdoc-1", "barn_id": "barn-a", "horse_id": "h-1", "provider_user_id": "prov-1", "kind": "vet_report",
            "title": "Exam", "filename": "exam.pdf", "mime_type": "application/pdf", "byte_size": 2048,
            "storage_key": "k/exam.pdf", "status": pdocs.STATUS_PENDING, "sha256": None,
            "created_at": "2026-10-27T00:00:00+00:00", "uploaded_at": None, **extra}


def horse_row(**extra):
    return {"id": "hdoc-1", "barn_id": "barn-a", "horse_id": "h-1", "kind": "coggins", "title": "Coggins",
            "filename": "c.pdf", "mime_type": "application/pdf", "byte_size": 4096, "storage_key": "k/c.pdf",
            "status": hdocs.STATUS_PENDING, "uploaded_by_user_id": "owner-1", "uploaded_at": None, **extra}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setenv("COMMS_FEATURES", "verified_uploads")

    async def granted(db, user, horse_id):
        return HORSE
    monkeypatch.setattr(pdocs, "require_provider_horse_access", granted)

    def run(scenario, store):
        monkeypatch.setattr(pdocs, "get_provider", lambda: store)
        monkeypatch.setattr("storage.get_provider", lambda: store)

        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_verified_uploads_test_" + uuid.uuid4().hex]
            try:
                await db[pdocs.COLLECTION].insert_one(provider_row())
                await db[hdocs.COLLECTION].insert_one(horse_row())
                await scenario(db)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


GOOD_PROVIDER = {"exists": True, "size": 2048, "content_type": "application/pdf"}


def test_a_provider_document_matching_the_store_is_confirmed_and_marked_verified(on_mongo):
    store = Store(GOOD_PROVIDER)

    async def scenario(db):
        out = await pdocs.confirm_upload(db, PROVIDER, "pdoc-1", byte_size=2048)
        assert out["status"] == pdocs.STATUS_UPLOADED and store.keys == ["k/exam.pdf"]
        assert (await db[pdocs.COLLECTION].find_one({"id": "pdoc-1"}))["storage_verified_at"]
    on_mongo(scenario, store)


@pytest.mark.parametrize("answer,status", [
    ({"exists": False}, 409),                                                     # never uploaded
    ({"exists": True, "size": 1, "content_type": "application/pdf"}, 409),        # size differs from the intent
    ({"exists": True, "size": 2048, "content_type": "text/html"}, 409),           # type differs
    ({"exists": True, "size": 2048, "content_type": ""}, 409),                    # type missing: fails closed
    ({"exists": True, "size": "big", "content_type": "application/pdf"}, 409),    # size unreadable
    (None, 409),                                                                  # store cannot tell: fail closed
    (RuntimeError("R2 timeout"), 503),                                            # store error: retry
])
def test_a_provider_confirmation_the_store_does_not_back_is_refused_and_nothing_changes(on_mongo, answer, status):
    async def scenario(db):
        with pytest.raises(HTTPException) as caught:
            # The client claims the right size; only the store's answer counts.
            await pdocs.confirm_upload(db, PROVIDER, "pdoc-1", byte_size=2048)
        assert caught.value.status_code == status
        if answer == {"exists": False}:
            assert caught.value.detail == "The file has not finished uploading."
        row = await db[pdocs.COLLECTION].find_one({"id": "pdoc-1"})
        assert row["status"] == pdocs.STATUS_PENDING and "storage_verified_at" not in row
    on_mongo(scenario, Store(answer))


async def _horse_side_effects(db):
    return {"superseded": (await db[hdocs.COLLECTION].find_one({"id": "hdoc-old"}))["status"],
            "request": (await db[hdocs.REQUESTS_COLLECTION].find_one({"id": "req-1"}))["status"],
            "notices": await db.notifications.count_documents({"event_type": "document.request_fulfilled"})}


async def _horse_world(db):
    await db[hdocs.COLLECTION].update_one({"id": "hdoc-1"}, {"$set": {"supersedes_document_id": "hdoc-old"}})
    await db[hdocs.COLLECTION].insert_one(horse_row(id="hdoc-old", status=hdocs.STATUS_UPLOADED, storage_key="k/old.pdf"))
    await db[hdocs.REQUESTS_COLLECTION].insert_one({"id": "req-1", "horse_id": "h-1", "kind": "coggins", "status": "open"})
    await db.users.insert_one({"id": "mgr-1", "role": "barn_manager", "barn_id": "barn-a"})


@pytest.mark.parametrize("answer,status", [
    ({"exists": False}, 409), (None, 409), (RuntimeError("R2 down"), 503),
    ({"exists": True, "size": 10, "content_type": "application/pdf"}, 409),
    ({"exists": True, "size": 4096, "content_type": "image/png"}, 409),
])
def test_a_refused_horse_confirmation_changes_nothing_at_all(on_mongo, answer, status):
    async def scenario(db):
        await _horse_world(db)
        before = await _horse_side_effects(db)
        with pytest.raises(HTTPException) as caught:
            await hdocs.confirm_upload(db, OWNER, HORSE, "hdoc-1", byte_size=4096)
        assert caught.value.status_code == status
        assert (await db[hdocs.COLLECTION].find_one({"id": "hdoc-1"}))["status"] == hdocs.STATUS_PENDING
        assert await _horse_side_effects(db) == before
    on_mongo(scenario, Store(answer))


def test_two_confirmations_at_once_fulfil_the_request_and_notify_exactly_once(on_mongo, monkeypatch):
    async def scenario(db):
        await _horse_world(db)

        class Requests:
            """Both confirmations read the request while it is still open."""
            def __init__(self, coll):
                self.coll = coll

            async def find_one(self, *a, **k):
                found = await self.coll.find_one(*a, **k)
                await asyncio.sleep(0.05)
                return found

            def __getattr__(self, name):
                return getattr(self.coll, name)

        class Db:
            def __getitem__(self, name):
                return Requests(db[name]) if name == hdocs.REQUESTS_COLLECTION else db[name]

            def __getattr__(self, name):
                return getattr(db, name)
        spy = Db()
        outs = await asyncio.gather(hdocs.confirm_upload(spy, OWNER, HORSE, "hdoc-1", byte_size=4096),
                                    hdocs.confirm_upload(spy, OWNER, HORSE, "hdoc-1", byte_size=4096))
        assert all(o["status"] == hdocs.STATUS_UPLOADED for o in outs)
        row = await db[hdocs.COLLECTION].find_one({"id": "hdoc-1"})
        assert row["storage_verified_at"] and row["storage_etag"] == '"etag-1"' and row["request_id"] == "req-1"
        assert "side_effects_pending" not in row
        effects = await _horse_side_effects(db)
        assert effects == {"superseded": hdocs.STATUS_SUPERSEDED, "request": "fulfilled", "notices": 1}
    on_mongo(scenario, Store({"exists": True, "size": 4096, "content_type": "application/pdf; charset=binary",
                              "etag": '"etag-1"'}))


def test_a_side_effect_that_failed_is_finished_by_the_retry_without_doing_anything_twice(on_mongo, monkeypatch):
    async def scenario(db):
        await _horse_world(db)
        real = hdocs.notify_users
        calls = {"n": 0}

        async def flaky(*a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("mail queue down")
            return await real(*a, **k)
        monkeypatch.setattr(hdocs, "notify_users", flaky)
        with pytest.raises(RuntimeError):
            await hdocs.confirm_upload(db, OWNER, HORSE, "hdoc-1", byte_size=4096)
        row = await db[hdocs.COLLECTION].find_one({"id": "hdoc-1"})
        assert row["status"] == hdocs.STATUS_UPLOADED and row["side_effects_pending"] is True
        # The request was fulfilled before the notice failed; the retry must not fulfil or notify again
        # for a request that is no longer open, and clears the pending mark.
        out = await hdocs.confirm_upload(db, OWNER, HORSE, "hdoc-1", byte_size=4096)
        assert out["status"] == hdocs.STATUS_UPLOADED
        assert "side_effects_pending" not in await db[hdocs.COLLECTION].find_one({"id": "hdoc-1"})
        effects = await _horse_side_effects(db)
        assert effects["superseded"] == hdocs.STATUS_SUPERSEDED and effects["request"] == "fulfilled"
    on_mongo(scenario, Store({"exists": True, "size": 4096, "content_type": "application/pdf"}))


def test_a_failure_before_the_request_is_fulfilled_is_finished_by_the_retry(on_mongo, monkeypatch):
    async def scenario(db):
        await _horse_world(db)
        real = hdocs.manager_user_ids
        calls = {"n": 0}
        # Fail the supersede step's neighbour: the request lookup happens after it; break it once.
        original = hdocs._after_upload

        async def dies_first(db_, user, horse, row):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("process died right after the claim")
            return await original(db_, user, horse, row)
        monkeypatch.setattr(hdocs, "_after_upload", dies_first)
        with pytest.raises(RuntimeError):
            await hdocs.confirm_upload(db, OWNER, HORSE, "hdoc-1", byte_size=4096)
        assert (await _horse_side_effects(db))["request"] == "open"
        await hdocs.confirm_upload(db, OWNER, HORSE, "hdoc-1", byte_size=4096)
        assert await _horse_side_effects(db) == {"superseded": hdocs.STATUS_SUPERSEDED, "request": "fulfilled", "notices": 1}
        assert real is hdocs.manager_user_ids
    on_mongo(scenario, Store({"exists": True, "size": 4096, "content_type": "application/pdf"}))


def test_an_already_confirmed_provider_document_is_returned_without_asking_the_store(on_mongo):
    store = Store(None)

    async def scenario(db):
        await db[pdocs.COLLECTION].update_one({"id": "pdoc-1"}, {"$set": {"status": pdocs.STATUS_UPLOADED,
                                                                         "uploaded_at": "2026-10-27T01:00:00+00:00"}})
        out = await pdocs.confirm_upload(db, PROVIDER, "pdoc-1", byte_size=2048)
        assert out["status"] == pdocs.STATUS_UPLOADED and store.keys == []
    on_mongo(scenario, store)


def test_with_the_switch_off_the_store_is_not_asked(on_mongo, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES")
    store = Store(None)

    async def scenario(db):
        out = await pdocs.confirm_upload(db, PROVIDER, "pdoc-1", byte_size=2048)
        assert out["status"] == pdocs.STATUS_UPLOADED and store.keys == []
        assert "storage_verified_at" not in await db[pdocs.COLLECTION].find_one({"id": "pdoc-1"})
    on_mongo(scenario, store)


def test_the_s3_store_reads_size_and_type_and_reports_a_missing_object():
    from botocore.exceptions import ClientError
    from storage import S3CompatibleStorage

    class Client:
        def __init__(self, answer):
            self.answer = answer

        def head_object(self, Bucket, Key):
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

    store = S3CompatibleStorage.__new__(S3CompatibleStorage)
    store.bucket = "b"
    store._client = Client({"ContentLength": 2048, "ContentType": "application/pdf"})
    assert asyncio.run(store.stat("k")) == {"exists": True, "size": 2048, "content_type": "application/pdf", "etag": None,
                                           "version_id": None, "last_modified": None}
    # FF-31-R002 PR C (B34): the object's identity too, so a scan verdict is bound to the exact bytes scanned: the
    # version where the store keeps versions, and when the object was written.
    from datetime import datetime, timezone
    written = datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc)
    store._client = Client({"ContentLength": 2048, "ContentType": "application/pdf", "ETag": '"e-1"',
                            "VersionId": "v-1", "LastModified": written})
    assert asyncio.run(store.stat("k")) == {"exists": True, "size": 2048, "content_type": "application/pdf",
                                           "etag": '"e-1"', "version_id": "v-1",
                                           "last_modified": "2026-12-18T03:00:00+00:00"}
    for code in ("404", "NoSuchKey", "NotFound"):
        store._client = Client(ClientError({"Error": {"Code": code}}, "HeadObject"))
        assert asyncio.run(store.stat("k")) == {"exists": False}
    store._client = Client(ClientError({"Error": {"Code": "403"}}, "HeadObject"))
    with pytest.raises(ClientError):
        asyncio.run(store.stat("k"))


def test_the_local_stub_store_cannot_verify():
    from storage import LocalDevStorage
    assert asyncio.run(LocalDevStorage().stat("k")) is None
    assert upload_verification.VERIFIED_UPLOADS == "verified_uploads"


def test_with_the_switch_on_the_upload_link_signs_the_exact_length(monkeypatch):
    from urllib.parse import parse_qs, urlparse
    from storage import S3CompatibleStorage
    store = S3CompatibleStorage(endpoint_url="https://example.r2.cloudflarestorage.com", region="auto",
                                access_key="AKIDEXAMPLE", secret_key="secret", bucket="b", public_base_url="https://cdn")

    def signed(url):
        return parse_qs(urlparse(url).query)["X-Amz-SignedHeaders"][0].split(";")
    monkeypatch.setenv("COMMS_FEATURES", "verified_uploads")
    kwargs = upload_verification.signed_length_kwargs(2048)
    assert kwargs == {"signed_length": 2048}
    on = store.prepare_upload(key="k/a.pdf", mime="application/pdf", byte_size=2048, **kwargs).upload_url
    assert "content-length" in signed(on) and "content-type" in signed(on)
    # Other uploads (attachments, logos) never pass it, switch on or off.
    other = store.prepare_upload(key="k/logo.png", mime="image/png", byte_size=10).upload_url
    assert "content-length" not in signed(other)
    monkeypatch.delenv("COMMS_FEATURES")
    assert upload_verification.signed_length_kwargs(2048) == {}


def test_a_failure_between_fulfilling_the_request_and_recording_it_is_repaired_by_the_retry(on_mongo, monkeypatch):
    async def scenario(db):
        await _horse_world(db)
        real = hdocs._coll
        state = {"fail": True}

        class Coll:
            def __init__(self, coll):
                self.coll = coll

            async def update_one(self, query, update, *a, **k):
                if state["fail"] and "request_id" in (update.get("$set") or {}):
                    state["fail"] = False
                    raise RuntimeError("died before the link was written")
                return await self.coll.update_one(query, update, *a, **k)

            def __getattr__(self, name):
                return getattr(self.coll, name)
        monkeypatch.setattr(hdocs, "_coll", lambda db_: Coll(real(db_)))
        with pytest.raises(RuntimeError):
            await hdocs.confirm_upload(db, OWNER, HORSE, "hdoc-1", byte_size=4096)
        assert "request_id" not in await db[hdocs.COLLECTION].find_one({"id": "hdoc-1"})
        out = await hdocs.confirm_upload(db, OWNER, HORSE, "hdoc-1", byte_size=4096)
        assert out.get("request_id") == "req-1"
        row = await db[hdocs.COLLECTION].find_one({"id": "hdoc-1"})
        assert row["request_id"] == "req-1" and "side_effects_pending" not in row
    on_mongo(scenario, Store({"exists": True, "size": 4096, "content_type": "application/pdf"}))
