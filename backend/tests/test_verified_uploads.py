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


def test_a_horse_document_is_verified_the_same_way(on_mongo):
    async def bad(db):
        with pytest.raises(HTTPException) as caught:
            await hdocs.confirm_upload(db, OWNER, HORSE, "hdoc-1", byte_size=4096)
        assert caught.value.status_code == 409
        assert (await db[hdocs.COLLECTION].find_one({"id": "hdoc-1"}))["status"] == hdocs.STATUS_PENDING
    on_mongo(bad, Store({"exists": True, "size": 10, "content_type": "application/pdf"}))

    async def good(db):
        out = await hdocs.confirm_upload(db, OWNER, HORSE, "hdoc-1", byte_size=4096)
        assert out["status"] == hdocs.STATUS_UPLOADED
        assert (await db[hdocs.COLLECTION].find_one({"id": "hdoc-1"}))["storage_verified_at"]
    on_mongo(good, Store({"exists": True, "size": 4096, "content_type": "application/pdf; charset=binary"}))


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
    assert asyncio.run(store.stat("k")) == {"exists": True, "size": 2048, "content_type": "application/pdf"}
    store._client = Client(ClientError({"Error": {"Code": "404"}}, "HeadObject"))
    assert asyncio.run(store.stat("k")) == {"exists": False}
    store._client = Client(ClientError({"Error": {"Code": "403"}}, "HeadObject"))
    with pytest.raises(ClientError):
        asyncio.run(store.stat("k"))


def test_the_local_stub_store_cannot_verify():
    from storage import LocalDevStorage
    assert asyncio.run(LocalDevStorage().stat("k")) is None
    assert upload_verification.VERIFIED_UPLOADS == "verified_uploads"
