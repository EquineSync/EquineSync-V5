"""Local Mongo proof: lost responses and concurrent retries create one invoice."""
import asyncio
import os
import uuid
from urllib.parse import urlsplit

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core.invoice_create_receipts import create_or_replay, lookup_receipt

USER = {"id": "issuer", "barn_id": "receipt-test-barn"}
BODY = {"owner_id": "payer", "items": [{"description": "Board", "amount": 500}]}


def test_receipts_with_real_mongo():
    uri = os.environ.get("INVOICE_RECEIPTS_TEST_MONGO_URL")
    if not uri:
        pytest.skip("Set INVOICE_RECEIPTS_TEST_MONGO_URL to the dedicated loopback test database")
    target = urlsplit(uri)
    assert target.scheme == "mongodb" and target.hostname in {"127.0.0.1", "localhost", "::1"} and not target.username and not target.password
    async def run():
        client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=2500)
        db = client[f"es_invoice_receipt_test_{uuid.uuid4().hex}"]
        calls = []

        async def create(*, invoice_id, receipt_key, payload_hash):
            calls.append(invoice_id)
            doc = {"_id": receipt_key, "id": invoice_id, "barn_id": USER["barn_id"],
                   "created_by_user_id": USER["id"], "create_request_hash": payload_hash, **BODY}
            await db.invoices.insert_one(doc)
            return {k: v for k, v in doc.items() if k != "_id"}

        try:
            request_id = str(uuid.uuid4())
            results = await asyncio.gather(*[
                create_or_replay(db, USER, request_id, BODY, create) for _ in range(8)
            ], return_exceptions=True)
            assert len(calls) == 1
            assert await db.invoices.count_documents({}) == 1
            assert all(isinstance(r, dict) or (isinstance(r, HTTPException) and r.status_code == 409) for r in results)
            original = await create_or_replay(db, USER, request_id, BODY, create)
            assert (await lookup_receipt(db, USER, request_id))["invoice"]["id"] == original["id"]
            assert len(calls) == 1
            with pytest.raises(HTTPException) as changed:
                await create_or_replay(db, USER, request_id, {**BODY, "notes": "changed"}, create)
            assert changed.value.status_code == 409
            for other in ({**USER, "id": "other"}, {**USER, "barn_id": "other"}):
                with pytest.raises(HTTPException) as denied:
                    await lookup_receipt(db, other, request_id)
                assert denied.value.status_code == 404

            async def lost_response(**kwargs):
                await create(**kwargs)
                raise RuntimeError("connection lost after insert")

            lost_id = str(uuid.uuid4())
            with pytest.raises(RuntimeError):
                await create_or_replay(db, USER, lost_id, BODY, lost_response)
            recovered = await create_or_replay(db, USER, lost_id, BODY, create)
            assert recovered["id"]
            assert len(calls) == 2
            assert await db.invoices.count_documents({}) == 2

            async def before_insert(**kwargs):
                raise RuntimeError("worker died before insert")

            unknown_id = str(uuid.uuid4())
            with pytest.raises(RuntimeError):
                await create_or_replay(db, USER, unknown_id, BODY, before_insert)
            with pytest.raises(HTTPException) as pending:
                await create_or_replay(db, USER, unknown_id, BODY, create)
            assert pending.value.detail["code"] == "invoice_creation_pending"
            assert (await lookup_receipt(db, USER, unknown_id))["state"] == "pending"
            assert len(calls) == 2
            # The previous receipt cannot resurrect a removed invoice.
            await db.invoices.delete_one({"id": original["id"]})
            with pytest.raises(HTTPException):
                await create_or_replay(db, USER, request_id, BODY, create)
            assert len(calls) == 2
        finally:
            await client.drop_database(db.name)
            client.close()

    asyncio.run(run())


@pytest.mark.parametrize("request_id", ["", "short", "../bad/request", "a" * 129])
def test_invalid_request_ids_refused_before_database_access(request_id):
    with pytest.raises(HTTPException) as exc:
        asyncio.run(lookup_receipt(None, USER, request_id))
    assert exc.value.status_code == 422
