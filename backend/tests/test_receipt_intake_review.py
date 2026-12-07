"""Real Gmail and manual upload routes with a local mailbox and private object store."""
import hashlib
from pathlib import Path
from urllib.parse import urlparse

import pytest
import test_inbox_gmail as gmail

FIXTURES = Path(__file__).resolve().parents[2] / "frontend/src/pages/__fixtures__"


async def import_receipts(client, storage, data, other):
    request = {"request_id": "receipt-test", "message_id": "m1", "part_id": "1", "source_type": "invoice"}
    response = await client.post("/api/inbox/gmail/import", json=request)
    assert response.status_code == 200, response.text
    mail = response.json()["source"]["id"]

    async def upload(name, content):
        intent = await client.post("/api/ai/draft-jobs/upload-intents", json={
            "source_type": "invoice", "filename": name, "mime_type": "application/pdf", "byte_size": len(content)})
        assert intent.status_code == 201, intent.text
        source_id = intent.json()["source"]["id"]
        key = urlparse(intent.json()["upload"]["url"]).path.lstrip("/")
        storage.put_bytes(key=key, data=content, mime_type="application/pdf")
        confirmed = await client.post(f"/api/ai/draft-jobs/upload-intents/{source_id}/confirm", json={
            "source_id": source_id, "sha256": hashlib.sha256(content).hexdigest(), "byte_size": len(content)})
        assert confirmed.status_code == 200, confirmed.text
        return source_id

    return mail, await upload("manual-copy.pdf", data), await upload("similar.pdf", other)


def run_review(monkeypatch, case):
    data = (FIXTURES / "synthetic-hay-receipt.pdf").read_bytes()
    other = (FIXTURES / "synthetic-hay-receipt-lookalike.pdf").read_bytes()
    monkeypatch.setattr(gmail, "PDF", data)

    async def exercise(as_user, db, google, storage):
        await gmail._connect(as_user)
        await db.barns.insert_one({"id": "barn-a", "name": "Synthetic Hay Barn", "status": "active"})
        mail, manual, lookalike = await import_receipts(as_user("mgr"), storage, data, other)
        sources = await db.ai_draft_sources.find({}).to_list(10)
        history = await db[gmail.inbox.IMPORTS].find({}).to_list(10)
        before = {n: await db[n].count_documents({}) for n in await db.list_collection_names()}
        await case(as_user, db, mail, manual, lookalike)
        after = {n: await db[n].count_documents({}) for n in await db.list_collection_names()}
        assert before == after
        for row in sources:
            retained = await db.ai_draft_sources.find_one({"id": row["id"]})
            retained.pop("receipt_review", None)
            assert retained == row
        assert await db[gmail.inbox.IMPORTS].find({}).to_list(10) == history

    gmail._run(exercise, monkeypatch, include_ai=True)


def test_cross_source_identity_lookalike_and_repeat(monkeypatch):
    async def case(as_user, db, mail, manual, lookalike):
        client = as_user("mgr")
        path = f"/api/ai/receipt-intake/{mail}"
        extraction = {"source_type": "invoice", "source_id": mail, "idempotency_key": "receipt-review-probe"}
        assert (await client.post("/api/ai/draft-jobs", json=extraction)).status_code == 409
        exact = await client.get(path)
        assert exact.status_code == 200, exact.text
        review = exact.json()
        assert [(s["origin"], s["id"]) for s in review["sources"]] == [("gmail", mail), ("manual", manual)]
        assert review["comparison"] == "exact_bytes"
        assert (await client.get(path)).json() == review
        separate = (await client.get(path, params={"manual_source_id": lookalike})).json()
        assert separate["comparison"] == "different_bytes" and separate["sources"][1]["id"] == lookalike
        assert (await as_user("other").get(path)).status_code == 404
        assert (await db.ai_draft_sources.find_one({"id": mail})).get("receipt_review") is None
        confirmed = await as_user("mgr").post(path + "/confirm", json=review["choice"])
        assert confirmed.status_code == 200, confirmed.text
        result = confirmed.json()
        assert result["barn_id"] == "barn-a" and result["destination_id"] == "draft_extraction"
        assert result["candidate_type"] == "invoice" and result["source_id"] == mail
        assert (await client.post(path + "/confirm", json=review["choice"])).json() == result
        assert (await db.ai_draft_sources.find_one({"id": mail}))["receipt_review"] == result
        # A paired manual source can be withdrawn after confirmation but before extraction.
        await db.ai_draft_sources.update_one({"id": manual}, {"$set": {"discarded_at": "synthetic-withdrawal"}})
        assert (await client.post("/api/ai/draft-jobs", json=extraction)).status_code == 404
        await db.ai_draft_sources.update_one({"id": manual}, {"$unset": {"discarded_at": ""}})
    run_review(monkeypatch, case)


@pytest.mark.parametrize("change", ["role", "barn", "source", "destination", "insufficient_bytes", "choice"])
def test_changed_receipt_destination_or_authority_refuses_confirmation(monkeypatch, change):
    async def case(as_user, db, mail, manual, lookalike):
        client = as_user("mgr")
        path = f"/api/ai/receipt-intake/{mail}"
        proposed = await client.get(path)
        assert proposed.status_code == 200, proposed.text
        choice = proposed.json()["choice"]
        if change == "role":
            await db.users.update_one({"id": "mgr"}, {"$set": {"role": "trainer"}})
        elif change == "barn":
            monkeypatch.setitem(gmail.USERS, "mgr", {**gmail.USERS["mgr"], "barn_id": "barn-b"})
            client = as_user("mgr")
        elif change == "source":
            choice = {**choice, "manual_source_id": lookalike}
        elif change in ("destination", "insufficient_bytes"):
            monkeypatch.setenv("AI_DAILY_JOB_LIMIT", "1")
            from routes import ai_assistant as ai
            monkeypatch.setenv("AI_DAILY_SOURCE_BYTE_LIMIT", "650")
            await db.ai_usage_daily.insert_one({"barn_id": "barn-a", "date": ai._today_key(),
                "draft_jobs_created": int(change == "destination"), "source_bytes_processed": 649})
        else:
            choice = {**choice, "destination_id": "inventory_supply"}
        refused = await client.post(path + "/confirm", json=choice)
        assert refused.status_code in (403, 404, 409, 422), refused.text
        assert (await db.ai_draft_sources.find_one({"id": mail})).get("receipt_review") is None
        if change in ("destination", "insufficient_bytes"):
            await db.ai_usage_daily.drop()
    run_review(monkeypatch, case)


def test_extraction_consumes_the_verified_buffer(monkeypatch):
    from test_ai_draft_pipeline import FakeExtractor
    data = (FIXTURES / "synthetic-hay-receipt.pdf").read_bytes()
    other = (FIXTURES / "synthetic-hay-receipt-lookalike.pdf").read_bytes()
    monkeypatch.setattr(gmail, "PDF", data)
    sent = []
    original_extract = FakeExtractor.extract

    async def extract(self, **kwargs):
        sent.append(kwargs["file_bytes"])
        return await original_extract(self, **kwargs)
    monkeypatch.setattr(FakeExtractor, "extract", extract)

    async def case(as_user, db, google, storage):
        client = as_user("mgr")
        await gmail._connect(as_user)
        mail, manual, _ = await import_receipts(client, storage, data, other)
        path = f"/api/ai/receipt-intake/{mail}"
        choice = (await client.get(path)).json()["choice"]
        assert (await client.post(path + "/confirm", json=choice)).status_code == 200
        assert not sent
        key = (await db.ai_draft_sources.find_one({"id": mail}))["storage_key"]
        reads = []
        original_read = storage.read_bytes

        def read(**kw):
            result = original_read(**kw)
            if kw["key"] == key:
                reads.append(key)
                storage.put_bytes(key=key, data=other, mime_type="application/pdf")
            return result

        monkeypatch.setattr(storage, "read_bytes", read)
        r = await client.post("/api/ai/draft-jobs", json={"source_type": "invoice", "source_id": mail,
                                                          "idempotency_key": "receipt-byte-check"})
        assert r.status_code == 201, r.text
        assert reads == [key] and sent == [data]
    gmail._run(case, monkeypatch, include_ai=True)


def test_guided_receipt_recovery_keeps_references_without_approval():
    from core.recovery_ai_workflow import validate
    from fastapi import HTTPException
    attachment = {"source_id": "ai_src_gmail", "type": "application/pdf", "status": "confirmed",
                  "name": "receipt.pdf", "origin": "gmail", "manualSourceId": "ai_src_manual"}
    payload = {"sources": [{"client_id": "receipt-slot", "source_type": "invoice", "attachment": attachment}]}
    validate(payload)
    attachment["confirmedDestination"] = True
    with pytest.raises(HTTPException):
        validate(payload)


def test_stale_guided_receipt_refusal_restores_the_attempt():
    import asyncio
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    from core.ai_workflows import Coordinator, COMMANDS
    previous = {"attempt_count": 2, "state": "failed", "generation_request_id": "previous", "job_id": None}
    source = {**previous, "id": "slot", "attempt_count": 3, "state": "running",
              "generation_request_id": "current", "generation_in_flight": True}
    claim = {"_id": "claim", "request_id": "current", "state": "running", "source_slot_id": "slot",
             "before_generation": previous, "draft_body": {"source_type": "invoice", "source_id": "ai_src_mail"}}
    collection = AsyncMock()
    collection.find_one.return_value = claim
    coordinator = Coordinator({COMMANDS: collection}, AsyncMock(side_effect=HTTPException(
        409, {"code": "receipt_review_required"})))
    coordinator.load = AsyncMock(return_value={"sources": [source]})
    coordinator.persist = AsyncMock()
    coordinator.transaction = lambda fn: fn(None)
    asyncio.run(coordinator.generate("workflow", claim, None, {"id": "reviewer"}))
    assert not source["generation_in_flight"] and source["attempt_count"] == 2
    assert source["state"] == previous["state"] and source["generation_request_id"] == "previous"
    assert claim["state"] == "rejected" and claim["error_code"] == "receipt_review_required"
