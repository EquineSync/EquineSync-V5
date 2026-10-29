"""FF-30-R012: a document request records the stored text version its signers saw (founder row 17)."""
import asyncio
import json
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core import agreement_text_receipts as receipts
from core import agreement_texts as texts
from core.document_signing import DOCUSIGN_DEFAULT_AUTH_SERVER, DOCUSIGN_DEMO_BASE_URL, docusign_hmac_signature
from core.mongo import mongo_client_kwargs

MANAGER = {"id": "mgr-1", "role": "barn_manager", "barn_id": "barn"}
TEMPLATE = {"id": "t-1", "barn_id": "barn", "document_type": "general_liability_waiver", "version": 1,
            "status": "active", "workflow_kind": "provider_signature", "provider": "docusign",
            "provider_template_id": "ds-tmpl-1"}
WAIVER = "1. Riding is dangerous.\n2. Wear a helmet.\n"
ENV = {
    "DOCUSIGN_INTEGRATION_KEY": "integration-key", "DOCUSIGN_USER_ID": "user-guid",
    "DOCUSIGN_ACCOUNT_ID": "api-account-guid", "DOCUSIGN_PRIVATE_KEY": "FAKE_DOCUSIGN_KEY_FOR_TESTS",
    "DOCUSIGN_AUTH_SERVER": DOCUSIGN_DEFAULT_AUTH_SERVER, "DOCUSIGN_BASE_URL": DOCUSIGN_DEMO_BASE_URL,
    "DOCUSIGN_SANDBOX_ENVELOPES_ENABLED": "true", "DOCUSIGN_SANDBOX_SIGNER_EMAIL": "sandbox-signer@example.com",
    "DOCUSIGN_SANDBOX_SIGNER_NAME": "Sandbox Signer", "DOCUSIGN_WEBHOOKS_ENABLED": "true",
    "DOCUSIGN_WEBHOOK_SECRET": "webhook-secret", "DOCUSIGN_CONNECT_CONFIGURATION_ID": "cfg-1",
}


def request_row(rid="r-1", **extra):
    return {"id": rid, "barn_id": "barn", "template_id": "t-1", "document_type": "general_liability_waiver",
            "workflow_kind": "provider_signature", "provider": "docusign", "subject_user_id": "rider-1",
            "subject_student_profile_id": None, "signer_roles": ["subject"], "required_signer_user_ids": ["rider-1"],
            "provider_envelope_id": None, "status": "draft", "local_status": "draft", **extra}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("AI_FEATURES", "agreement_explanation")
    envelope_status = {"value": "created"}

    def fake_envelope(*, request_id, **kwargs):
        return {"provider_envelope_id": "env-" + request_id, "provider_status": envelope_status["value"]}
    monkeypatch.setattr("routes.document_signatures.create_docusign_sandbox_envelope", fake_envelope)

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_agreement_receipts_test_" + uuid.uuid4().hex]
            try:
                await texts.ensure_indexes(db)
                await db.document_templates.insert_one(dict(TEMPLATE))
                await db.document_requests.insert_one(request_row())
                from routes.document_signatures import build_router
                app = FastAPI()
                app.include_router(build_router(db=db, get_current_user=lambda: MANAGER), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    await scenario(db, api, envelope_status)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def add_text(db, text, expected):
    return await texts.add_version(db, template=TEMPLATE, text=text, created_by="mgr-1",
                                   expected_latest_version=expected)


async def envelope(api, rid="r-1"):
    return await api.post(f"/api/document-signatures/requests/{rid}/sandbox-envelope")


async def webhook(api, status, envelope_id="env-r-1"):
    payload = {"event": "envelope-" + status, "configurationId": "cfg-1",
               "data": {"accountId": "api-account-guid", "envelopeId": envelope_id,
                        "envelopeSummary": {"status": status, "statusChangedDateTime": "2026-10-27T12:00:00Z"}}}
    body = json.dumps(payload, separators=(",", ":")).encode()
    return await api.post("/api/document-signatures/docusign/webhook", content=body,
                          headers={"X-DocuSign-Signature-1": docusign_hmac_signature(body, "webhook-secret"),
                                   "Content-Type": "application/json"})


async def stored(db, rid="r-1"):
    return await db.document_requests.find_one({"id": rid}, {"_id": 0})


def cites(ref, version_row):
    return (ref["state"], ref["version_id"], ref["version"], ref["sha256"]) == (
        "recorded", version_row["id"], version_row["version"], version_row["sha256"])


def test_every_signer_event_cites_the_version_the_envelope_was_created_against(on_mongo):
    async def scenario(db, api, status):
        v1 = await add_text(db, WAIVER, 0)
        created = await envelope(api)
        assert created.status_code == 200, created.text
        assert cites(created.json()[receipts.ENVELOPE_FIELD], v1)
        # A newer text after the envelope exists changes nothing the signers saw.
        v2 = await add_text(db, WAIVER + "3. New clause.\n", 1)
        for provider_status in ("sent", "delivered", "completed"):
            assert (await webhook(api, provider_status)).json()["matched"] is True
        row = await stored(db)
        assert cites(row[receipts.ENVELOPE_FIELD], v1)
        assert set(row[receipts.RECEIPTS_FIELD]) == {"sent", "viewed", "signed"}
        for event in ("sent", "viewed", "signed"):
            assert cites(row[receipts.RECEIPTS_FIELD][event], v1)
            assert row[receipts.RECEIPTS_FIELD][event]["sha256"] != v2["sha256"]
        assert row["local_status"] == "completed" and WAIVER not in json.dumps(row)
    on_mongo(scenario)


def test_an_envelope_created_as_sent_records_the_sent_receipt_at_once(on_mongo):
    async def scenario(db, api, status):
        v1 = await add_text(db, WAIVER, 0)
        status["value"] = "sent"
        body = (await envelope(api)).json()
        assert cites(body[receipts.RECEIPTS_FIELD]["sent"], v1)
        assert cites((await stored(db))[receipts.RECEIPTS_FIELD]["sent"], v1)
    on_mongo(scenario)


def test_receipts_are_written_once_and_never_changed_by_repeated_events(on_mongo):
    async def scenario(db, api, status):
        await add_text(db, WAIVER, 0)
        await envelope(api)
        await webhook(api, "completed")
        first = (await stored(db))[receipts.RECEIPTS_FIELD]["signed"]
        await webhook(api, "completed")
        await webhook(api, "delivered")
        row = await stored(db)
        assert row[receipts.RECEIPTS_FIELD]["signed"] == first
        assert set(row[receipts.RECEIPTS_FIELD]) == {"signed", "viewed"}
    on_mongo(scenario)


def test_concurrent_events_write_one_receipt(on_mongo):
    async def scenario(db, api, status):
        await add_text(db, WAIVER, 0)
        await envelope(api)
        doc = await stored(db)
        results = await asyncio.gather(*[
            receipts.record_receipt(db, "document_requests", doc, local_status="completed", now=f"2026-10-27T12:00:0{n}Z")
            for n in range(5)])
        assert len({json.dumps(r, sort_keys=True) for r in results}) == 1
        assert (await stored(db))[receipts.RECEIPTS_FIELD]["signed"] == results[0]
    on_mongo(scenario)


def test_no_stored_text_is_recorded_as_such_never_guessed(on_mongo):
    async def scenario(db, api, status):
        body = (await envelope(api)).json()
        assert body[receipts.ENVELOPE_FIELD]["state"] == "no_stored_text"
        assert "version_id" not in body[receipts.ENVELOPE_FIELD]
        await add_text(db, WAIVER, 0)  # added later: not what this envelope carried
        await webhook(api, "completed")
        signed = (await stored(db))[receipts.RECEIPTS_FIELD]["signed"]
        assert signed["state"] == "no_stored_text" and "version_id" not in signed
    on_mongo(scenario)


def test_a_tampered_newest_version_is_recorded_as_failed_and_the_envelope_flow_is_unchanged(on_mongo):
    async def scenario(db, api, status):
        v1 = await add_text(db, WAIVER, 0)
        await db[texts.COLLECTION].update_one({"id": v1["id"]}, {"$set": {"text": "changed"}})
        created = await envelope(api)
        assert created.status_code == 200 and (await stored(db))["provider_envelope_id"] == "env-r-1"
        assert created.json()[receipts.ENVELOPE_FIELD]["state"] == "integrity_failed"
        assert "version_id" not in created.json()[receipts.ENVELOPE_FIELD]
    on_mongo(scenario)


def test_a_request_enveloped_before_the_switch_gets_an_honest_receipt(on_mongo, monkeypatch):
    async def scenario(db, api, status):
        await add_text(db, WAIVER, 0)
        monkeypatch.setenv("AI_FEATURES", "")
        off = (await envelope(api)).json()
        assert receipts.ENVELOPE_FIELD not in off
        await webhook(api, "sent")
        assert receipts.RECEIPTS_FIELD not in await stored(db)
        monkeypatch.setenv("AI_FEATURES", "agreement_explanation")
        await webhook(api, "completed")
        signed = (await stored(db))[receipts.RECEIPTS_FIELD]["signed"]
        assert signed["state"] == "not_recorded_at_envelope_creation" and "version_id" not in signed
    on_mongo(scenario)


def test_switch_off_reads_and_writes_nothing_new(on_mongo, monkeypatch):
    async def scenario(db, api, status):
        await add_text(db, WAIVER, 0)
        monkeypatch.delenv("AI_FEATURES")
        await envelope(api)
        for provider_status in ("sent", "delivered", "completed"):
            await webhook(api, provider_status)
        row = await stored(db)
        assert receipts.ENVELOPE_FIELD not in row and receipts.RECEIPTS_FIELD not in row
    on_mongo(scenario)


def test_a_version_added_for_another_docusign_template_is_not_cited(on_mongo):
    async def scenario(db, api, status):
        await texts.add_version(db, template={**TEMPLATE, "provider_template_id": "ds-old"}, text=WAIVER,
                                created_by="mgr-1", expected_latest_version=0)
        envelope_ref = (await envelope(api)).json()[receipts.ENVELOPE_FIELD]
        assert envelope_ref["state"] == "provider_template_mismatch" and "version_id" not in envelope_ref
        assert envelope_ref["provider_template_id"] == "ds-tmpl-1"
        await webhook(api, "completed")
        signed = (await stored(db))[receipts.RECEIPTS_FIELD]["signed"]
        assert signed["state"] == "provider_template_mismatch" and "version_id" not in signed
    on_mongo(scenario)


def test_a_row_from_another_barn_under_this_template_is_never_cited(on_mongo):
    async def scenario(db, api, status):
        await texts.add_version(db, template={**TEMPLATE, "barn_id": "other"}, text=WAIVER, created_by="x",
                                expected_latest_version=0)
        envelope_ref = (await envelope(api)).json()[receipts.ENVELOPE_FIELD]
        assert envelope_ref["state"] == "integrity_failed" and "version_id" not in envelope_ref
    on_mongo(scenario)


def test_a_failed_receipt_write_never_breaks_the_envelope_or_its_audit(on_mongo, monkeypatch):
    async def scenario(db, api, status):
        await add_text(db, WAIVER, 0)
        status["value"] = "sent"
        audit_rows = []

        async def fake_audit(**kwargs):
            audit_rows.append(kwargs["action"])

        async def broken(*args, **kwargs):
            raise RuntimeError("database unavailable")
        monkeypatch.setattr("routes.document_signatures.audit.record", fake_audit)
        monkeypatch.setattr(receipts, "_record", broken)
        created = await envelope(api)
        assert created.status_code == 200 and (await stored(db))["provider_envelope_id"] == "env-r-1"
        assert (await webhook(api, "completed")).status_code == 200
        assert audit_rows == ["document_request.sandbox_envelope_created", "document_request.provider_status_updated"]
        assert receipts.RECEIPTS_FIELD not in await stored(db)
    on_mongo(scenario)


def test_switch_off_never_reads_the_text_store(on_mongo, monkeypatch):
    async def scenario(db, api, status):
        monkeypatch.delenv("AI_FEATURES")

        async def forbidden(*args, **kwargs):
            raise AssertionError("the text store was read while the switch is off")
        monkeypatch.setattr(texts, "latest", forbidden)
        assert (await envelope(api)).status_code == 200
        assert (await webhook(api, "completed")).status_code == 200
    on_mongo(scenario)


def test_other_statuses_record_no_receipt(on_mongo):
    async def scenario(db, api, status):
        await add_text(db, WAIVER, 0)
        await envelope(api)
        for provider_status in ("declined", "voided", "something-new"):
            await webhook(api, provider_status)
        assert receipts.RECEIPTS_FIELD not in await stored(db)
    on_mongo(scenario)
