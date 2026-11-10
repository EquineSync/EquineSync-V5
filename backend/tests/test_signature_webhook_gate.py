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
            "provider_status_changed_at": changed_at, "provider_status_changed_basis": gate.CHANGED_AT_BASIS, **extra}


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
    receipts = []

    async def record(**kwargs):
        audits.append(kwargs)
    monkeypatch.setattr("routes.document_signatures.audit.record", record)

    async def receipt(db, collection, doc, *, local_status, now):
        receipts.append(local_status)
    monkeypatch.setattr("routes.document_signatures.agreement_text_receipts.record_receipt", receipt)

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
                    run.receipts = receipts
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


PROVIDER_FOR = {"completed": "completed", "declined": "declined", "voided": "voided", "expired": "expired"}


@pytest.mark.parametrize("terminal", ["completed", "declined", "voided", "expired"])
def test_a_terminal_request_never_moves_again(on_mongo, terminal):
    async def scenario(db, send, audits):
        before = await stored(db)
        for status in ("sent", "delivered", "completed", "declined", "voided", "expired"):
            r = await send(event(status, "2026-10-28T10:00:00Z"))
            assert r.json()["status"] == terminal
            expected = "duplicate" if status == PROVIDER_FOR[terminal] else "terminal_conflict"
            assert r.json()["outcome"] == expected, status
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


def test_an_automatic_email_reply_is_its_own_state_not_a_decline_or_no_response(on_mongo):
    async def scenario(db, send, audits):
        r = await send(event("sent", "2026-10-27T11:00:00Z", name="recipient-autoresponded"))
        assert r.json()["outcome"] == "delivery_autoresponded" and r.json()["status"] == "sent"
        row = await stored(db)
        assert row["delivery_state"] == "autoresponded" and row["delivery_autoresponded_at"] == "2026-10-27T11:00:00Z"
        assert row["local_status"] == "sent"
        # The recipient then opened it: the reply was not a lost email after all.
        await send(event("delivered", "2026-10-27T12:00:00Z"))
        row = await stored(db)
        assert row["local_status"] == "viewed" and row["delivery_state"] == "recipient_engaged"
    on_mongo(scenario, rows=[request_row()])


def test_an_automatic_reply_after_a_terminal_state_is_ignored(on_mongo):
    async def scenario(db, send, audits):
        before = await stored(db)
        r = await send(event("completed", "2026-10-28T11:00:00Z", name="recipient-autoresponded"))
        assert r.json()["outcome"] == "terminal_conflict"
        assert await stored(db) == before
    on_mongo(scenario, rows=[request_row("completed")])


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
    run = on_mongo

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
        assert audits == [] and run.receipts == []
        # DocuSign's retry is then judged against the state that won.
        monkeypatch.setattr(gate, "decide", real)
        r = await send(event("completed", "2026-10-27T12:00:00Z"))
        assert r.json()["outcome"] == "terminal_conflict" and r.json()["status"] == "declined"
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


def test_a_row_without_local_status_and_a_seven_digit_docusign_time_apply(on_mongo):
    row = request_row()
    row.pop("local_status")

    async def scenario(db, send, audits):
        r = await send(event("delivered", "2026-10-27T11:00:00.1234567Z"))
        assert r.json()["outcome"] == "applied"
        stored_row = await stored(db)
        assert stored_row["local_status"] == stored_row["status"] == "viewed"
        assert stored_row["webhook_last_applied"]["status"] == "viewed"
    on_mongo(scenario, rows=[row])


def test_a_time_recorded_before_the_gate_never_marks_a_forward_event_stale(on_mongo):
    row = request_row(changed_at="2026-10-30T00:00:00Z", provider_status_changed_basis=None)

    async def scenario(db, send, audits):
        r = await send(event("delivered", "2026-10-27T11:00:00Z"))
        assert r.json()["outcome"] == "applied"
    on_mongo(scenario, rows=[row])


def test_receipts_are_written_on_apply_and_rerun_on_a_duplicate_only(on_mongo):
    async def scenario(db, send, audits):
        await send(event("delivered", "2026-10-27T11:00:00Z"))   # applied
        await send(event("delivered", "2026-10-27T11:00:00Z"))   # duplicate retry
        await send(event("sent", "2026-10-27T12:00:00Z"))        # regression
        await send(event("mystery", "2026-10-27T12:00:00Z"))     # attention only
        assert on_mongo.receipts == ["viewed", "viewed"]
    on_mongo(scenario, rows=[request_row()])


def test_audit_metadata_carries_the_outcome_and_no_provider_payload(on_mongo):
    async def scenario(db, send, audits):
        await send(event("delivered", "2026-10-27T11:00:00Z"))
        meta = audits[-1]["metadata"]
        assert meta["webhook_outcome"] == "applied" and meta["incoming_local_status"] == "viewed"
        assert "PRIVATE SUBJECT" not in json.dumps(audits[-1], default=str)
        assert not {"provider_envelope_id", "provider_status"} & set(meta)
    on_mongo(scenario, rows=[request_row()])


def test_attention_and_callback_only_completion_reach_paperwork_review_and_the_owner_page():
    from datetime import datetime, timezone
    from core import paperwork_review
    from routes.document_signatures import _owner_document_projection
    template = {"id": "t-1", "document_type": "general_liability_waiver", "version": 1, "created_at": "2026-10-01"}
    viewed = request_row("viewed", provider_attention=True, template_id="t-1")
    out = paperwork_review.match([template], [viewed], {"t-1": 1}, "adult", datetime.now(timezone.utc))
    assert "request_status_needs_attention" in out["uncertain"]
    done = request_row("completed", provider_completion_evidence="callback_only", template_id="t-1")
    out = paperwork_review.match([template], [done], {"t-1": 1}, "adult", datetime.now(timezone.utc))
    assert out["finding"] == "match" and "completion_evidence_callback_only" in out["uncertain"]
    projected = _owner_document_projection(request_row("sent", provider_attention=True, delivery_state="autoresponded"))
    assert projected["status"] == "sent" and projected["provider_attention"] is True
    assert projected["delivery_state"] == "autoresponded"
    assert _owner_document_projection(request_row("sent"))["provider_attention"] is False


def test_an_odd_status_after_a_terminal_state_raises_no_flag(on_mongo):
    async def scenario(db, send, audits):
        before = await stored(db)
        r = await send(event("timedout", "2026-10-28T10:00:00Z"))
        assert r.json()["outcome"] == "terminal_conflict" and r.json()["status"] == "completed"
        assert await stored(db) == before
    on_mongo(scenario, rows=[request_row("completed")])


def test_an_automatic_reply_after_the_recipient_viewed_is_ignored(on_mongo):
    async def scenario(db, send, audits):
        before = await stored(db)
        r = await send(event("delivered", "2026-10-27T10:00:00Z", name="recipient-autoresponded"))
        assert r.json()["outcome"] == "autoresponded_after_engagement"
        assert await stored(db) == before
    on_mongo(scenario, rows=[request_row("viewed")])


def test_the_reply_time_is_the_event_time_not_the_envelope_status_time(on_mongo):
    async def scenario(db, send, audits):
        payload = event("sent", "2026-10-27T10:00:00Z", name="recipient-autoresponded")
        payload["generatedDateTime"] = "2026-10-27T10:07:30Z"
        await send(payload)
        assert (await stored(db))["delivery_autoresponded_at"] == "2026-10-27T10:07:30Z"
    on_mongo(scenario, rows=[request_row()])


def test_an_applied_status_without_a_time_keeps_the_last_recorded_time(on_mongo):
    async def scenario(db, send, audits):
        payload = event("delivered", "2026-10-27T11:00:00Z")
        del payload["data"]["envelopeSummary"]["statusChangedDateTime"]
        assert (await send(payload)).json()["outcome"] == "applied"
        row = await stored(db)
        assert row["provider_status_changed_at"] == "2026-10-27T10:00:00Z"
        assert row["provider_status_changed_basis"] == gate.CHANGED_AT_BASIS
        # So an older event is still recognised as stale.
        assert (await send(event("completed", "2026-10-27T09:00:00Z"))).json()["outcome"] == "stale"
    on_mongo(scenario, rows=[request_row()])


def test_a_reply_that_lands_between_a_view_decision_and_its_write_forces_a_retry(on_mongo, monkeypatch, mongo_client):
    async def scenario(db, send, audits):
        real = gate.decide

        def racing(doc, **kwargs):
            outcome = real(doc, **kwargs)
            mongo_client[db.name][DOCUMENT_REQUESTS_COLLECTION].update_one(
                {"id": "req-1"}, {"$set": {"delivery_state": "autoresponded"}})
            return outcome
        monkeypatch.setattr(gate, "decide", racing)
        assert (await send(event("delivered", "2026-10-27T11:00:00Z"))).status_code == 409
        monkeypatch.setattr(gate, "decide", real)
        await send(event("delivered", "2026-10-27T11:00:00Z"))
        row = await stored(db)
        assert row["local_status"] == "viewed" and row["delivery_state"] == "recipient_engaged"
    on_mongo(scenario, rows=[request_row()])


def test_paperwork_review_ignores_attention_on_a_request_that_has_ended():
    from datetime import datetime, timezone
    from core import paperwork_review
    template = {"id": "t-1", "document_type": "general_liability_waiver", "version": 1, "created_at": "2026-10-01"}
    old = request_row("voided", provider_attention=True, template_id="t-1", id="req-old")
    out = paperwork_review.match([template], [old], {"t-1": 1}, "adult", datetime.now(timezone.utc))
    assert "request_status_needs_attention" not in out["uncertain"]


def test_an_unusable_event_time_falls_back_to_the_receipt_time(on_mongo):
    async def scenario(db, send, audits):
        payload = event("sent", "2026-10-27T10:00:00Z", name="recipient-autoresponded")
        payload["generatedDateTime"] = {"not": "a time"}
        await send(payload)
        value = (await stored(db))["delivery_autoresponded_at"]
        assert value.startswith("20") and "not" not in value
    on_mongo(scenario, rows=[request_row()])


# A Connect configuration without the envelope summary sends only the event's
# name (staging, 31 Oct: the founder's signed envelope arrived as a bare
# "envelope-completed" and was flagged for attention instead of completing).
def named_event(name, generated="2026-10-27T11:00:00Z", envelope="env-1"):
    return {"event": name, "configurationId": "22209160", "generatedDateTime": generated,
            "data": {"accountId": "api-account-guid", "envelopeId": envelope}}


def test_envelope_event_names_carry_the_status():
    from core.document_signing import docusign_webhook_status
    assert docusign_webhook_status(named_event("envelope-completed")) == "completed"
    assert docusign_webhook_status(named_event("Envelope-Delivered")) == "delivered"
    assert docusign_webhook_status(named_event("envelope-voided")) == "voided"
    # One recipient declining ends the envelope.
    assert docusign_webhook_status(named_event("recipient-declined")) == "declined"
    # The summary, when present, still decides; an unknown name passes through as it is.
    assert docusign_webhook_status(event("sent", "2026-10-27T11:00:00Z", name="envelope-completed")) == "sent"
    assert docusign_webhook_status(named_event("envelope-purged")) == "envelope-purged"


def test_named_envelope_events_move_the_request_forward(on_mongo):
    async def scenario(db, send, audits):
        r = await send(named_event("envelope-delivered", "2026-10-27T11:00:00Z"))
        assert r.json()["outcome"] == "applied" and r.json()["status"] == "viewed"
        r = await send(named_event("envelope-completed", "2026-10-27T12:00:00Z"))
        assert r.json()["outcome"] == "applied" and r.json()["status"] == "completed"
        row = await stored(db)
        assert row["local_status"] == "completed" and row["provider_completion_evidence"] == "callback_only"
        assert not row.get("provider_attention")
    on_mongo(scenario, rows=[request_row()])


def test_events_that_leave_the_status_change_nothing_and_raise_no_flag(on_mongo):
    async def scenario(db, send, audits):
        before = await stored(db)
        for name in ("recipient-sent", "recipient-resent", "recipient-delivered", "recipient-completed",
                     "envelope-resent", "envelope-corrected"):
            r = await send(named_event(name))
            assert r.json()["outcome"] == "no_status_change" and r.json()["status"] == "sent", name
        assert await stored(db) == before
        assert {a["action"] for a in audits} == {"document_request.provider_status_ignored"}
        # Any other unreadable event still flags attention.
        r = await send(named_event("recipient-authenticationfailed"))
        assert r.json()["outcome"] == "unknown_provider_status" and (await stored(db))["provider_attention"] is True
    on_mongo(scenario, rows=[request_row()])


def test_with_the_switch_off_named_events_complete_and_progress_is_ignored(on_mongo, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES")

    async def scenario(db, send, audits):
        r = await send(named_event("recipient-completed"))
        assert r.json()["outcome"] == "no_status_change" and (await stored(db))["local_status"] == "sent"
        r = await send(named_event("envelope-completed"))
        assert r.json() == {"accepted": True, "matched": True, "status": "completed"}
        assert (await stored(db))["local_status"] == "completed"
    on_mongo(scenario, rows=[request_row()])


def test_a_recipients_decline_declines_the_request(on_mongo):
    async def scenario(db, send, audits):
        r = await send(named_event("recipient-declined", "2026-10-27T11:00:00Z"))
        assert r.json()["outcome"] == "applied" and r.json()["status"] == "declined"
        # The envelope's own decline that follows is a duplicate.
        r = await send(named_event("envelope-declined", "2026-10-27T11:00:05Z"))
        assert r.json()["outcome"] == "duplicate"
    on_mongo(scenario, rows=[request_row()])


def test_a_late_named_event_never_reopens_or_regresses(on_mongo):
    async def scenario(db, send, audits):
        r = await send(named_event("envelope-sent", "2026-10-27T13:00:00Z"))
        assert r.json()["outcome"] == "terminal_conflict" and (await stored(db))["local_status"] == "completed"
    on_mongo(scenario, rows=[request_row("completed")])

    async def viewed(db, send, audits):
        r = await send(named_event("envelope-sent", "2026-10-27T13:00:00Z"))
        assert r.json()["outcome"] == "regression" and (await stored(db))["local_status"] == "viewed"
    on_mongo(viewed, rows=[request_row("viewed")])


def test_a_named_completion_keeps_docusigns_event_time_for_ordering_only(on_mongo):
    async def scenario(db, send, audits):
        await send(named_event("envelope-completed", "2026-10-27T11:30:00Z"))
        row = await stored(db)
        assert row["provider_event_at"] == "2026-10-27T11:30:00Z"
        # Staleness still reads only the envelope's own status time, which this event did not carry.
        assert row["provider_status_changed_at"] == "2026-10-27T10:00:00Z"
    on_mongo(scenario, rows=[request_row()])


def test_guardian_copies_order_by_docusigns_event_time_when_there_is_no_status_time():
    from core.guardian_envelopes import _completion_key
    signed_first = {"provider_event_at": "2026-10-27T11:00:00Z", "updated_at": "2026-10-27T12:05:00Z",
                    "provider_envelope_id": "env-b"}
    received_first = {"provider_event_at": "2026-10-27T11:10:00Z", "updated_at": "2026-10-27T11:11:00Z",
                      "provider_envelope_id": "env-a"}
    assert _completion_key(signed_first) < _completion_key(received_first)


def test_a_kept_send_time_never_orders_guardian_copies():
    """Copies sent with the switch off keep their send times as status times; a
    summary-less completion leaves those, so ordering must read the completion."""
    from core.guardian_envelopes import _completion_key
    sent_first_signed_last = {"provider_status_changed_at": "2026-10-27T10:00:00Z",
                              "provider_event_at": "2026-10-27T12:00:00Z", "provider_envelope_id": "env-a"}
    sent_last_signed_first = {"provider_status_changed_at": "2026-10-27T10:01:00Z",
                              "provider_event_at": "2026-10-27T11:00:00Z", "provider_envelope_id": "env-b"}
    assert _completion_key(sent_last_signed_first) < _completion_key(sent_first_signed_last)


def test_a_summary_less_completion_after_a_status_time_records_when_it_completed(on_mongo):
    async def scenario(db, send, audits):
        # The row already carries a status time (10:00) from its send.
        await send(named_event("envelope-completed", "2026-10-27T12:00:00Z"))
        row = await stored(db)
        assert row["provider_status_changed_at"] == "2026-10-27T10:00:00Z"
        assert row["provider_event_at"] == "2026-10-27T12:00:00Z"
    on_mongo(scenario, rows=[request_row()])


def test_with_the_switch_off_the_applied_event_time_is_recorded_and_no_status_events_change_nothing(on_mongo, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES")

    async def scenario(db, send, audits):
        for event in ("envelope-resent", "envelope-corrected"):
            r = await send(named_event(event, "2026-10-27T10:30:00Z"))
            assert r.json()["outcome"] == "no_status_change" and (await stored(db))["local_status"] == "sent"
        r = await send(named_event("recipient-declined", "2026-10-27T11:00:00Z"))
        assert r.json()["status"] == "declined"
        assert (await stored(db))["provider_event_at"] == "2026-10-27T11:00:00Z"
    on_mongo(scenario, rows=[request_row()])
