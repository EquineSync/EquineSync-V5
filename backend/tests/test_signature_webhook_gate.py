"""FF-30-R010 / FF-30-R007: verified DocuSign events can only move a request forward.

Real MongoDB, behind COMMS_FEATURES=signature_webhook_gate. Duplicate, stale,
backwards and second-terminal events never change the request; an unknown
status only flags attention; a delivery failure is recorded on its own; an
unknown envelope is quarantined without payload; two racing events cannot
both apply.
"""
import asyncio
import json
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core import signature_webhook_gate as gate
from core.document_signing import docusign_hmac_signature
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION, PROVIDER_DOCUSIGN, WORKFLOW_PROVIDER_SIGNATURE
from core.mongo import mongo_client_kwargs

ENV = {"DOCUSIGN_WEBHOOKS_ENABLED": "true", "DOCUSIGN_WEBHOOK_SECRET": "webhook-secret",
       "DOCUSIGN_CONNECT_CONFIGURATION_ID": "22209160", "DOCUSIGN_ACCOUNT_ID": "api-account-guid",
       "COMMS_FEATURES": "signature_webhook_gate"}


def request_row(status="sent", changed_at="2026-10-27T10:00:00Z", **extra):
    return {"id": "req-1", "barn_id": "barn-a", "provider_envelope_id": "env-1", "provider": PROVIDER_DOCUSIGN,
            "workflow_kind": WORKFLOW_PROVIDER_SIGNATURE, "status": status, "local_status": status,
            "provider_status_changed_at": changed_at, **extra}


def event(status, changed_at, envelope="env-1", name="envelope-updated"):
    return {"event": name, "configurationId": "22209160", "generatedDateTime": changed_at,
            "data": {"accountId": "api-account-guid", "envelopeId": envelope,
                     "envelopeSummary": {"status": status, "statusChangedDateTime": changed_at,
                                         "emailSubject": "PRIVATE SUBJECT"}}}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    audits = []

    async def record(**kwargs):
        audits.append(kwargs)
    monkeypatch.setattr("routes.document_signatures.audit.record", record)

    def run(scenario, rows=()):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_signature_gate_test_" + uuid.uuid4().hex]
            try:
                if rows:
                    await db[DOCUMENT_REQUESTS_COLLECTION].insert_many([dict(r) for r in rows])
                from routes.document_signatures import build_router
                app = FastAPI()
                app.include_router(build_router(get_current_user=lambda: {}, db=db), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    async def send(payload):
                        body = json.dumps(payload, separators=(",", ":")).encode()
                        return await api.post("/api/document-signatures/docusign/webhook", content=body,
                                              headers={"X-DocuSign-Signature-1": docusign_hmac_signature(body, "webhook-secret")})
                    await scenario(db, send, audits)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def stored(db):
    return await db[DOCUMENT_REQUESTS_COLLECTION].find_one({"id": "req-1"}, {"_id": 0})


def test_forward_steps_apply_and_completion_is_marked_callback_only(on_mongo):
    async def scenario(db, send, audits):
        r = await send(event("delivered", "2026-10-27T11:00:00Z"))
        assert r.json() == {"accepted": True, "matched": True, "status": "viewed", "outcome": "applied"}
        r = await send(event("completed", "2026-10-27T12:00:00.123Z"))
        assert r.json()["status"] == "completed"
        row = await stored(db)
        assert row["local_status"] == row["status"] == "completed"
        assert row["provider_completion_evidence"] == "callback_only"
        assert [a["action"] for a in audits] == ["document_request.provider_status_updated"] * 2
    on_mongo(scenario, rows=[request_row()])


@pytest.mark.parametrize("status,changed_at,outcome", [
    ("sent", "2026-10-27T13:00:00Z", "duplicate"),
    ("delivered", "2026-10-27T09:00:00Z", "stale"),
    ("created", "2026-10-27T13:00:00Z", "regression"),
])
def test_duplicate_stale_and_backward_events_change_nothing(on_mongo, status, changed_at, outcome):
    async def scenario(db, send, audits):
        before = await stored(db)
        r = await send(event(status, changed_at))
        assert r.status_code == 200 and r.json()["outcome"] == outcome and r.json()["status"] == "sent"
        assert await stored(db) == before
        assert audits[-1]["action"] == "document_request.provider_status_ignored"
        assert audits[-1]["metadata"]["webhook_outcome"] == outcome
    on_mongo(scenario, rows=[request_row()])


@pytest.mark.parametrize("terminal", ["completed", "declined", "voided", "expired"])
def test_a_terminal_request_never_moves_again(on_mongo, terminal):
    async def scenario(db, send, audits):
        before = await stored(db)
        for status in ("sent", "delivered", "completed", "declined", "voided", "expired"):
            r = await send(event(status, "2026-10-28T10:00:00Z"))
            assert r.json()["status"] == terminal
            assert r.json()["outcome"] in ("duplicate", "terminal_conflict", "regression")
        assert await stored(db) == before
    on_mongo(scenario, rows=[request_row(terminal)])


def test_an_unknown_provider_status_only_flags_attention(on_mongo):
    async def scenario(db, send, audits):
        r = await send(event("mystery_status", "2026-10-27T11:00:00Z"))
        assert r.json() == {"accepted": True, "matched": True, "status": "viewed", "outcome": "unknown_provider_status"}
        row = await stored(db)
        assert row["local_status"] == row["status"] == "viewed" and row["provider_attention"] is True
        assert row["provider_status"] == "mystery_status"
    on_mongo(scenario, rows=[request_row("viewed")])


def test_a_delivery_failure_is_its_own_state_not_a_decline_or_no_response(on_mongo):
    async def scenario(db, send, audits):
        r = await send(event("sent", "2026-10-27T11:00:00Z", name="recipient-autoresponded"))
        assert r.json()["outcome"] == "delivery_failure" and r.json()["status"] == "sent"
        row = await stored(db)
        assert row["delivery_state"] == "failed" and row["delivery_failed_at"] == "2026-10-27T11:00:00Z"
        assert row["local_status"] == "sent"
    on_mongo(scenario, rows=[request_row()])


def test_an_unknown_envelope_is_quarantined_once_without_payload(on_mongo):
    async def scenario(db, send, audits):
        for _ in range(2):
            r = await send(event("completed", "2026-10-27T11:00:00Z", envelope="env-unknown"))
            assert r.json() == {"accepted": True, "matched": False, "quarantined": True}
        rows = await db[gate.QUARANTINE_COLLECTION].find({}).to_list(10)
        assert len(rows) == 1 and rows[0]["count"] == 2 and rows[0]["envelope_id"] == "env-unknown"
        assert rows[0]["reason"] == "unknown_envelope"
        assert "PRIVATE SUBJECT" not in json.dumps(rows[0], default=str)
        assert await db[DOCUMENT_REQUESTS_COLLECTION].count_documents({}) == 0
        assert audits == []
    on_mongo(scenario)


def test_a_status_that_changed_after_the_decision_is_refused_for_retry(on_mongo, monkeypatch, mongo_client):
    async def scenario(db, send, audits):
        real = gate.decide

        def racing(doc, **kwargs):
            outcome = real(doc, **kwargs)
            # Another event lands between this one's read and its write.
            mongo_client[db.name][DOCUMENT_REQUESTS_COLLECTION].update_one(
                {"id": "req-1"}, {"$set": {"local_status": "declined", "status": "declined"}})
            return outcome
        monkeypatch.setattr(gate, "decide", racing)
        r = await send(event("completed", "2026-10-27T12:00:00Z"))
        assert r.status_code == 409
        assert (await stored(db))["local_status"] == "declined"
    on_mongo(scenario, rows=[request_row("viewed")])


def test_with_the_switch_off_the_existing_behaviour_is_unchanged(on_mongo, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES")

    async def scenario(db, send, audits):
        r = await send(event("sent", "2026-10-27T09:00:00Z"))
        assert r.json() == {"accepted": True, "matched": True, "status": "sent"}
        r = await send(event("completed", "2026-10-27T11:00:00Z", envelope="env-unknown"))
        assert r.json() == {"accepted": True, "matched": False}
        assert await db[gate.QUARANTINE_COLLECTION].count_documents({}) == 0
    on_mongo(scenario, rows=[request_row("completed")])
