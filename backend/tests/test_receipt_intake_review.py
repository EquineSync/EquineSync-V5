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
        extraction["receipt_review_version"] = result["version"]
        # A second screen selects a different manual receipt. The first choice cannot authorize it.
        second = await client.post(path + "/confirm", json=separate["choice"])
        assert second.status_code == 200 and second.json()["version"] != result["version"]
        assert (await client.post("/api/ai/draft-jobs", json=extraction)).status_code == 409
        assert (await client.post(path + "/confirm", json=review["choice"])).json() == result
        # A paired manual source can be withdrawn after confirmation but before extraction.
        await db.ai_draft_sources.update_one({"id": manual}, {"$set": {"discarded_at": "synthetic-withdrawal"}})
        assert (await client.post("/api/ai/draft-jobs", json=extraction)).status_code == 404
        await db.ai_draft_sources.update_one({"id": manual}, {"$unset": {"discarded_at": ""}})
    run_review(monkeypatch, case)


def test_the_review_names_the_email_date_its_import_recorded(monkeypatch):
    """FF-40-R002 (Q5 a): the review carries the email's date, as the import recorded it from Gmail's internalDate, to
    show beside the kept PDF. It is a read: run_review checks nothing was written, and the date is not in the choice."""
    async def case(as_user, db, mail, manual, lookalike):
        review = (await as_user("mgr").get(f"/api/ai/receipt-intake/{mail}")).json()
        [imported] = await db[gmail.inbox.IMPORTS].find({"source_id": mail}).to_list(10)
        assert imported["message_date"] == "2025-10-26T17:33:20+00:00"   # internalDate 1761500000000 in the fixture
        assert review.get("message_date") == imported["message_date"]
        assert "message_date" not in review["choice"]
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
        if change in ("destination", "insufficient_bytes"):
            assert refused.status_code == 429 and refused.json()["detail"]["code"] == "receipt_budget_exhausted"
            assert refused.json()["detail"]["limit"] == ("daily_job_limit" if change == "destination" else "daily_source_byte_limit")
        else:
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
        mail, manual, lookalike = await import_receipts(client, storage, data, other)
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
        request = {"source_type": "invoice", "source_id": mail, "idempotency_key": "receipt-byte-check",
                   "receipt_review_version": choice["version"]}
        first = await client.post("/api/ai/draft-jobs", json=request)
        assert first.status_code == 201, first.text
        assert reads == [key] and sent == [data]

        monkeypatch.setattr(storage, "read_bytes", original_read)
        storage.put_bytes(key=key, data=data, mime_type="application/pdf")
        replacement = (await client.get(path, params={"manual_source_id": lookalike})).json()["choice"]
        assert replacement["version"] != request["receipt_review_version"]
        assert (await client.post(path + "/confirm", json=replacement)).status_code == 200
        changed = await client.post("/api/ai/draft-jobs", json={**request, "receipt_review_version": replacement["version"]})
        assert changed.status_code == 409 and changed.json()["detail"]["code"] == "create_request_conflict"
        recovered = await client.get("/api/ai/draft-jobs/create-receipts/receipt-byte-check")
        assert recovered.status_code == 200 and recovered.json()["job"]["source_id"] == mail
        assert recovered.json()["job"]["id"] == first.json()["job"]["id"]
        assert await db.ai_draft_jobs.count_documents({}) == 1 and sent == [data]
        replay = await client.post("/api/ai/draft-jobs", json=request)
        assert replay.status_code == 201 and replay.json()["create_replayed"]
        assert replay.json()["job"]["id"] == first.json()["job"]["id"] and sent == [data]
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


@pytest.mark.parametrize("withdrawal", ["actor", "late_budget", "cancel_then_budget"])
def test_stale_guided_receipt_refusal_restores_the_attempt(monkeypatch, withdrawal):
    from core.ai_workflows import COMMANDS, WORKFLOWS, Coordinator
    data = (FIXTURES / "synthetic-hay-receipt.pdf").read_bytes()
    other = (FIXTURES / "synthetic-hay-receipt-lookalike.pdf").read_bytes()
    monkeypatch.setattr(gmail, "PDF", data)

    async def check(as_user, db, google, storage):
        client = as_user("mgr")
        await gmail._connect(as_user)
        mail, _, _ = await import_receipts(client, storage, data, other)
        path = f"/api/ai/receipt-intake/{mail}"
        choice = (await client.get(path)).json()["choice"]
        assert (await client.post(path + "/confirm", json=choice)).status_code == 200
        created = await client.post("/api/ai/workflows", json={"request_id": "create_receipt_workflow",
            "title": "Private synthetic receipt", "sources": [{"client_id": "s0", "label": "receipt", "source_type": "invoice"}]})
        assert created.status_code == 201, created.text
        workflow = created.json()["workflow"]
        slot = workflow["sources"][0]
        target = f"/api/ai/workflows/{workflow['id']}/commands"
        body = {"request_id": "denied_receipt_generation", "action": "generate", "payload": {
            "source_slot_id": slot["id"], "expected_source_version": slot["version"], "source_id": mail, "receipt_review_version": choice["version"]}}
        generate = Coordinator.generate
        entered = []

        async def revoke_after_claim(self, wid, command, request, user):
            entered.append(command["request_id"])
            if withdrawal == "cancel_then_budget":
                live = await client.get(f"/api/ai/workflows/{wid}")
                running = live.json()["workflow"]["sources"][0]
                cancel = await client.post(target, json={"request_id": "cancel_running_receipt", "action": "cancel",
                    "payload": {"sources": [{"source_slot_id": running["id"], "expected_source_version": running["version"],
                                             "generation_request_id": command["request_id"]}]}})
                assert cancel.status_code == 200 and cancel.json()["command"]["state"] == "completed", cancel.text
            if withdrawal == "actor":
                await db.users.update_one({"id": "mgr"}, {"$set": {"disabled": True}})
            else:
                from routes import ai_assistant as ai
                original = ai._check_ai_budget_capacity
                calls = []
                def changed_budget(**kw):
                    calls.append(1)
                    if len(calls) == 2:
                        kw["usage"] = {**kw["usage"], "draft_jobs_created": kw["config"]["daily_job_limit"]}
                    return original(**kw)
                monkeypatch.setattr(ai, "_check_ai_budget_capacity", changed_budget)
            return await generate(self, wid, command, request, user)
        monkeypatch.setattr(Coordinator, "generate", revoke_after_claim)
        refused = await client.post(target, json=body)
        if withdrawal == "actor":
            assert refused.status_code == 403 and "workflow" not in refused.json(), refused.text
            assert (await client.get(target + "/" + body["request_id"])).status_code == 403
        else:
            assert refused.status_code == 200 and refused.json()["command"]["state"] == "rejected", refused.text
        held = await db[COMMANDS].find_one({"request_id": body["request_id"]})
        assert held["state"] == "rejected"
        assert held["error_code"] == ("receipt_review_required" if withdrawal == "actor" else "receipt_budget_exhausted")
        stored = (await db[WORKFLOWS].find_one({"_id": workflow["id"]}))["sources"][0]
        assert not stored["generation_in_flight"] and stored["attempt_count"] == 0
        if withdrawal == "cancel_then_budget":
            assert stored["state"] == "cancelled" and stored["cancel_request_id"] == "cancel_running_receipt"
            assert stored["generation_request_id"] == body["request_id"]
            from types import SimpleNamespace
            from core.ai_workflow_cleanup import run_pass
            from core.ai_workflows import CLEANUP
            cleaned = await run_pass(db, SimpleNamespace(configured=lambda: True))
            assert cleaned["checked"] == 1 and cleaned["attempted"] == 0
            cleanup = await db[CLEANUP].find_one({"generation_request_id": body["request_id"]})
            assert (cleanup["state"], cleanup["reason"]) == ("not_applicable", "generation_not_dispatched")
        else:
            assert stored["state"] == "empty"
        await db.users.update_one({"id": "mgr"}, {"$unset": {"disabled": ""}})
        replay = await client.post(target, json=body)
        assert replay.status_code == 200 and replay.json()["command"]["state"] == "rejected"
        assert replay.json()["workflow"]["sources"][0]["capabilities"]["can_generate"]
        assert entered == [body["request_id"]] and await db.ai_draft_jobs.count_documents({}) == 0
    gmail._run(check, monkeypatch, include_ai=True)
