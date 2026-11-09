"""Dedicated loopback Mongo proofs; no live server or notification provider."""
import asyncio
from copy import deepcopy
import os
from urllib.parse import urlsplit
import uuid

import httpx
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient
import pytest

from routes.horse_ledger import build_router


OWNER = {"id": "owner", "barn_id": "receipt-barn", "role": "horse_owner"}
# "guardian" is the verified guardian of a minor co-owner ("kid"): founder B7-5, a guardian link that stands, not the
# horse record's guardian field alone.
HORSE = {"id": "horse", "barn_id": "receipt-barn", "primary_owner_id": "owner",
         "guardian_user_id": "guardian", "secondary_owner_ids": ["other-owner", "kid"]}
GUARDIANSHIP = {
    "users": [{"id": "kid", "role": "rider", "barn_id": "receipt-barn", "account_status": "active",
               "minor_status": "minor_13_to_17", "student_profile_id": "sp-kid"},
              {"id": "guardian", "role": "parent", "barn_id": "receipt-barn", "account_status": "active"}],
    "student_profiles": [{"id": "sp-kid", "barn_id": "receipt-barn", "minor_status": "minor_13_to_17",
                          "linked_user_id": "kid"}],
    "guardian_links": [{"id": "gl-kid", "student_profile_id": "sp-kid", "guardian_user_id": "guardian",
                        "barn_id": "receipt-barn", "status": "active", "authority_scopes": ["COMMUNICATION"]}],
}
BODY = {"request_type": "question", "message": "Please check the water bucket.", "preferred_contact": "app"}
PATH = "/api/horse-ledger/horse/owner-service-requests"


def local_case(case, *, lost_response=False):
    uri = os.environ.get("OWNER_REQUEST_RECEIPTS_TEST_MONGO_URL")
    if not uri:
        pytest.skip("Set OWNER_REQUEST_RECEIPTS_TEST_MONGO_URL to a dedicated loopback test database")
    parsed = urlsplit(uri)
    assert parsed.scheme == "mongodb" and parsed.hostname in {"127.0.0.1", "localhost", "::1"} and not parsed.username and not parsed.password

    async def run():
        mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=2500)
        db = mongo[f"es_owner_request_receipts_{uuid.uuid4().hex}"]
        actor = deepcopy(OWNER)
        try:
            await db.horses.insert_one(deepcopy(HORSE))
            for name, rows in GUARDIANSHIP.items():
                await db[name].insert_many(deepcopy(rows))

            class LoseFirstInsertResponse:
                lost = False

                def __getattr__(self, name):
                    return getattr(db.service_requests, name)

                async def insert_one(self, *args, **kwargs):
                    result = await db.service_requests.insert_one(*args, **kwargs)
                    if not self.lost:
                        self.lost = True
                        raise RuntimeError("simulated transport loss after domain insert")
                    return result

            class FaultDb:
                service_requests = LoseFirstInsertResponse()

                def __getattr__(self, name):
                    return getattr(db, name)

                def __getitem__(self, name):
                    return db[name]

            app = FastAPI()
            app.include_router(build_router(db=FaultDb() if lost_response else db, get_current_user=lambda: actor), prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as client:
                await case(client, db, actor)
        finally:
            await mongo.drop_database(db.name)
            mongo.close()

    asyncio.run(run())


def test_concurrent_identical_retries_create_one_request_and_body_mismatch_is_refused():
    async def case(client, db, actor):
        request_id = str(uuid.uuid4())
        body = {**BODY, "request_id": request_id}
        responses = await asyncio.gather(*(client.post(PATH, json=body) for _ in range(8)))
        assert [r.status_code for r in responses] == [200] * 8
        assert len({r.json()["id"] for r in responses}) == 1
        assert sum(not r.json()["receipt_replayed"] for r in responses) == 1
        assert await db.service_requests.count_documents({}) == 1
        changed = await client.post(PATH, json={**body, "message": "Different request"})
        assert changed.status_code == 409
        assert (await db.service_requests.find_one({}))["message"] == BODY["message"]
        receipt = (await client.get(f"{PATH}/create-receipts/{request_id}")).json()
        assert receipt["state"] == "complete" and receipt["request_created"] is True
        assert receipt["request"]["message"] == BODY["message"]
        assert "create_request_hash" not in receipt["request"]
        assert receipt["notification"] == {"status": "not_emitted", "reason": "owner_request_saved_only"}
        assert set(await db.list_collection_names()) - set(GUARDIANSHIP) == {"horses", "service_requests"}
    local_case(case)


def test_response_lost_after_insert_is_reconciled_and_retry_does_not_duplicate():
    async def case(client, db, actor):
        request_id = str(uuid.uuid4())
        body = {**BODY, "request_id": request_id}
        response = await client.post(PATH, json=body)
        assert response.status_code == 500
        assert await db.service_requests.count_documents({}) == 1
        receipt = await client.get(f"{PATH}/create-receipts/{request_id}")
        assert receipt.status_code == 200 and receipt.json()["state"] == "complete"
        replay = await client.post(PATH, json=body)
        assert replay.status_code == 200 and replay.json()["receipt_replayed"] is True
        assert replay.json()["id"] == receipt.json()["id"]
        assert await db.service_requests.count_documents({}) == 1
    local_case(case, lost_response=True)


def test_current_author_horse_barn_guardian_and_removed_access_are_checked_before_receipt():
    async def case(client, db, actor):
        request_id = str(uuid.uuid4())
        body = {**BODY, "request_id": request_id}
        original = await client.post(PATH, json=body)
        assert original.status_code == 200
        lookup = f"{PATH}/create-receipts/{request_id}"
        actor["id"] = "other-owner"
        assert (await client.get(lookup)).json()["state"] == "unknown"
        actor["id"] = "unrelated"
        assert (await client.get(lookup)).status_code == 404
        assert (await client.post(PATH, json=body)).status_code == 404
        actor.update(OWNER, barn_id="other-barn")
        assert (await client.get(lookup)).status_code == 404
        actor.update(OWNER, role="barn_manager")
        assert (await client.get(lookup)).status_code == 403
        assert (await client.post(PATH, json=body)).status_code == 403
        actor.update(OWNER)
        await db.horses.update_one({"id": "horse"}, {"$set": {"removed_custodian_user_ids": ["owner"]}})   # FD-27: never an owner
        assert (await client.get(lookup)).status_code == 200
        actor.update(id="guardian", role="parent")
        assert (await client.get(lookup)).status_code == 200   # the owner's receipt, read by their guardian
        await db.horses.update_one({"id": "horse"}, {"$set": {"removed_custodian_user_ids": ["guardian"]}})
        assert (await client.get(lookup)).status_code == 404
        assert (await client.post(PATH, json=body)).status_code == 404
        await db.horses.update_one({"id": "horse"}, {"$set": {"removed_custodian_user_ids": []}})
        guardian = await client.post(PATH, json=body)
        assert guardian.status_code == 200 and guardian.json()["id"] != original.json()["id"]
        assert (await client.get(lookup)).json()["id"] == guardian.json()["id"]
        assert await db.service_requests.count_documents({}) == 2
    local_case(case)


def test_unknown_receipt_is_read_only_and_exact_replay_survives_rate_cap():
    async def case(client, db, actor):
        request_id = str(uuid.uuid4())
        unknown = await client.get(f"{PATH}/create-receipts/{request_id}")
        assert unknown.status_code == 200
        assert unknown.json() == {"state": "unknown", "request_id": request_id, "request_created": None}
        assert await db.service_requests.count_documents({}) == 0
        body = {**BODY, "request_id": request_id}
        original = await client.post(PATH, json=body)
        for _ in range(4):
            assert (await client.post(PATH, json={**BODY, "request_id": str(uuid.uuid4())})).status_code == 200
        assert (await client.post(PATH, json={**BODY, "request_id": str(uuid.uuid4())})).status_code == 429
        replay = await client.post(PATH, json=body)
        assert replay.status_code == 200 and replay.json()["id"] == original.json()["id"]
        assert await db.service_requests.count_documents({}) == 5
    local_case(case)


@pytest.mark.parametrize("request_id", ["", "short", 123, [], "a" * 129])
def test_invalid_key_is_rejected_without_request_creation(request_id):
    async def case(client, db, actor):
        response = await client.post(PATH, json={**BODY, "request_id": request_id})
        assert response.status_code == 422
        assert await db.service_requests.count_documents({}) == 0
    local_case(case)


def test_legacy_request_without_key_remains_available_and_guardian_input_rules_are_preserved():
    async def case(client, db, actor):
        legacy = await client.post(PATH, json=BODY)
        assert legacy.status_code == 200 and legacy.json()["request_created"] is True
        assert legacy.json()["notification"]["status"] == "not_emitted"
        for change in ({"request_type": "unknown"}, {"preferred_contact": "sms"}, {"message": ""}, {"message": "x" * 2500}, {"staff_note": "not allowed"}):
            response = await client.post(PATH, json={**BODY, **change, "request_id": str(uuid.uuid4())})
            assert response.status_code == 422, response.text
        assert await db.service_requests.count_documents({}) == 1
    local_case(case)
