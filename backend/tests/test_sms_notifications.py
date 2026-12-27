from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from notifications import (
    ensure_indexes,
    _expected_twilio_signature,
    _hash_value,
    _is_sms_configured,
    _safe_sms_body,
    _twilio_basic_auth,
    build_router,
)
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)


ROOT = Path(__file__).resolve().parents[2]


def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, expected in (query or {}).items():
        if doc.get(key) != expected:
            return False
    return True


class _Collection:
    def __init__(self, rows=None):
        self.rows: List[Dict[str, Any]] = list(rows or [])
        self.indexes: List[Dict[str, Any]] = []

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if _matches(row, query):
                return {k: v for k, v in row.items() if k != "_id"}
        return None

    async def insert_one(self, doc):
        self.rows.append(dict(doc))

    async def update_one(self, query, update, upsert=False):
        for row in self.rows:
            if _matches(row, query):
                row.update((update or {}).get("$set", {}))
                return type("UpdateResult", (), {"matched_count": 1})()
        if upsert:
            doc = dict(query)
            doc.update((update or {}).get("$set", {}))
            self.rows.append(doc)
        return type("UpdateResult", (), {"matched_count": 0})()

    async def update_many(self, query, update):
        count = 0
        for row in self.rows:
            if _matches(row, query):
                row.update((update or {}).get("$set", {}))
                count += 1
        return type("UpdateResult", (), {"matched_count": count, "modified_count": count})()

    async def create_index(self, *args, **kwargs):
        self.indexes.append({"args": args, "kwargs": kwargs})
        return None


class _FakeDB:
    def __init__(self):
        self.notifications = _Collection()
        self.notification_preferences = _Collection()
        self.push_device_tokens = _Collection()
        self.push_send_attempts = _Collection()
        self.sms_consent_records = _Collection()
        self.sms_delivery_events = _Collection()
        self.audit_log = _Collection()
        self.message_recipient_outcomes = _Collection()   # FF-28-R009: indexed by notifications.ensure_indexes
        self.push_proof_requests = _Collection()   # FF-01-R010 item 6: indexed by notifications.ensure_indexes

    def __getitem__(self, name):
        return getattr(self, name)


def _client(user=None):
    db = _FakeDB()

    async def get_current_user():
        return dict(user or {"id": "founder-1", "role": "admin", "platform_role": "platform_admin", "_privileged_session": proven_verdict(), "barn_id": "barn-1"})

    app = FastAPI()
    app.include_router(build_router(db, get_current_user), prefix="/api")
    return TestClient(app), db


def test_sms_consent_stores_active_preference_and_hashed_audit_record():
    client, db = _client()

    response = client.put(
        "/api/notifications/sms-consent",
        json={
            "sms_enabled": True,
            "phone_number": "(816) 601-9036",
            "source": "contact_preferences",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["sms_enabled"] is True
    assert payload["sms_consent_status"] == "opted_in"
    assert payload["sms_phone_hash"] == _hash_value("+18166019036")
    assert "sms_phone_number" not in payload
    assert db.notification_preferences.rows[0]["sms_phone_number"] == "+18166019036"
    assert db.sms_consent_records.rows[0]["phone_hash"] == _hash_value("+18166019036")
    assert "phone_e164" not in db.sms_consent_records.rows[0]


def test_generic_preferences_cannot_enable_sms_without_consent_record():
    client, db = _client()

    response = client.put(
        "/api/notifications/preferences",
        json={
            "inbox_enabled": True,
            "email_enabled": True,
            "sms_enabled": True,
            "sms_phone_number": "(816) 601-9036",
            "sms_consent_status": "opted_in",
        },
    )

    assert response.status_code == 400
    assert "sms-consent" in response.text
    assert db.notification_preferences.rows == []
    assert db.sms_consent_records.rows == []


def test_twilio_stop_keyword_opts_out_by_phone_hash_without_raw_event_storage():
    client, db = _client()
    db.notification_preferences.rows.append({
        "user_id": "founder-1",
        "sms_enabled": True,
        "sms_phone_number": "+18166019036",
        "sms_phone_hash": _hash_value("+18166019036"),
        "sms_consent_status": "opted_in",
    })

    response = client.post(
        "/api/notifications/sms/inbound",
        data={"From": "+18166019036", "Body": "STOP", "MessageSid": "SM123"},
    )

    assert response.status_code == 200
    assert "opted out" in response.text
    assert db.notification_preferences.rows[0]["sms_enabled"] is False
    assert db.notification_preferences.rows[0]["sms_consent_status"] == "opted_out"
    assert db.sms_delivery_events.rows[0]["phone_hash"] == _hash_value("+18166019036")
    assert "phone_e164" not in db.sms_delivery_events.rows[0]


def test_twilio_help_keyword_returns_branded_help_message():
    client, _db = _client()

    response = client.post(
        "/api/notifications/sms/inbound",
        data={"From": "+18166019036", "Body": "HELP", "MessageSid": "SM124"},
    )

    assert response.status_code == 200
    assert "EquineSync: For help" in response.text
    assert "Reply STOP" in response.text


def test_twilio_help_with_advanced_opt_out_returns_empty_reply_and_records_it():
    """F-36-1 (Directive 36, 11 Oct 2026): when Twilio's Advanced Opt-Out has
    already answered HELP (``OptOutType`` present), the app records the keyword
    and sends no second reply."""
    client, db = _client()

    response = client.post(
        "/api/notifications/sms/inbound",
        data={"From": "+18166019036", "Body": "HELP", "MessageSid": "SM125", "OptOutType": "HELP"},
    )

    assert response.status_code == 200
    assert "<Message>" not in response.text
    assert db.sms_delivery_events.rows[0]["keyword"] == "HELP"
    assert db.sms_delivery_events.rows[0]["provider_replied"] is True


def test_twilio_stop_with_advanced_opt_out_still_opts_out_without_a_second_reply():
    client, db = _client()
    db.notification_preferences.rows.append({
        "user_id": "founder-1",
        "sms_enabled": True,
        "sms_phone_hash": _hash_value("+18166019036"),
        "sms_consent_status": "opted_in",
    })

    response = client.post(
        "/api/notifications/sms/inbound",
        data={"From": "+18166019036", "Body": "STOP", "MessageSid": "SM126", "OptOutType": "STOP"},
    )

    assert response.status_code == 200
    assert "<Message>" not in response.text
    assert db.notification_preferences.rows[0]["sms_consent_status"] == "opted_out"
    assert db.sms_consent_records.rows[0]["status"] == "opted_out"


def test_twilio_keyword_without_advanced_opt_out_still_gets_the_app_reply():
    client, db = _client()

    response = client.post(
        "/api/notifications/sms/inbound",
        data={"From": "+18166019036", "Body": "START", "MessageSid": "SM127"},
    )

    assert response.status_code == 200
    assert "now opted in" in response.text
    assert db.sms_delivery_events.rows[0]["provider_replied"] is False


class _FakeTwilioResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _FakeTwilioClient:
    """Stands in for httpx.AsyncClient; records the send and answers like Twilio."""
    sent: List[Dict[str, Any]] = []
    status_code = 201

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, data=None, auth=None):
        type(self).sent.append({"url": url, "data": data})
        if type(self).status_code >= 400:
            return _FakeTwilioResponse(type(self).status_code, {"message": "opted out"})
        return _FakeTwilioResponse(201, {"sid": "SM900", "status": "queued"})


def _enable_live_sms(monkeypatch):
    monkeypatch.setenv("TWILIO_SMS_ENABLED", "true")
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC123")
    monkeypatch.setenv("TWILIO_MESSAGING_SERVICE_SID", "MG123")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "token")
    monkeypatch.delenv("TWILIO_API_KEY_SID", raising=False)
    monkeypatch.delenv("TWILIO_API_KEY_SECRET", raising=False)
    import notifications as notifications_module
    _FakeTwilioClient.sent = []
    _FakeTwilioClient.status_code = 201
    monkeypatch.setattr(notifications_module.httpx, "AsyncClient", _FakeTwilioClient)


def test_sms_proof_send_writes_a_hashed_event_and_an_audit_row(monkeypatch):
    """36-C (Directive 36): the proof send is a platform act on the founder's
    own number; it carries an audit row with hashes only."""
    _enable_live_sms(monkeypatch)
    client, db = _client()

    response = client.post("/api/notifications/sms/proof-send", json={"phone_number": "(816) 601-9036"})

    assert response.status_code == 200
    assert _FakeTwilioClient.sent[0]["data"]["To"] == "+18166019036"
    event = db.sms_delivery_events.rows[0]
    assert event["direction"] == "outbound_proof"
    assert event["phone_hash"] == _hash_value("+18166019036")
    assert "+18166019036" not in str(event)
    assert len(db.audit_log.rows) == 1
    entry = db.audit_log.rows[0]
    assert entry["action"] == "notifications.sms.proof_send"
    assert entry["outcome"] == "success"
    assert entry["resource_id"] == event["id"]
    assert entry["metadata"]["recipient_digest"] == event["phone_hash"]
    assert entry["metadata"]["message_sid_digest"] == _hash_value("SM900")
    assert "+18166019036" not in str(entry)
    assert "SM900" not in str(entry)


def test_sms_proof_send_provider_error_still_writes_an_audit_row(monkeypatch):
    _enable_live_sms(monkeypatch)
    _FakeTwilioClient.status_code = 400
    client, db = _client()

    response = client.post("/api/notifications/sms/proof-send", json={"phone_number": "+18166019036"})

    assert response.status_code == 502
    assert db.sms_delivery_events.rows[0]["status"] == "provider_error"
    assert db.audit_log.rows[0]["outcome"] == "failure"
    assert db.audit_log.rows[0]["resource_id"] == db.sms_delivery_events.rows[0]["id"]


def test_twilio_inbound_rejects_bad_signature_when_validation_enabled(monkeypatch):
    monkeypatch.setenv("TWILIO_VALIDATE_WEBHOOK_SIGNATURES", "true")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("TWILIO_WEBHOOK_BASE_URL", "http://testserver")
    client, _db = _client()

    response = client.post(
        "/api/notifications/sms/inbound",
        data={"From": "+18166019036", "Body": "HELP", "MessageSid": "SM124"},
        headers={"X-Twilio-Signature": "invalid"},
    )

    assert response.status_code == 403


def test_twilio_inbound_accepts_valid_signature_when_validation_enabled(monkeypatch):
    monkeypatch.setenv("TWILIO_VALIDATE_WEBHOOK_SIGNATURES", "true")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("TWILIO_WEBHOOK_BASE_URL", "http://testserver")
    client, _db = _client()
    params = {"From": "+18166019036", "Body": "HELP", "MessageSid": "SM124"}
    signature = _expected_twilio_signature(
        "http://testserver/api/notifications/sms/inbound",
        params,
        "test-token",
    )

    response = client.post(
        "/api/notifications/sms/inbound",
        data=params,
        headers={"X-Twilio-Signature": signature},
    )

    assert response.status_code == 200
    assert "EquineSync: For help" in response.text


def test_twilio_signature_validation_uses_all_callback_form_fields(monkeypatch):
    monkeypatch.setenv("TWILIO_VALIDATE_WEBHOOK_SIGNATURES", "true")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("TWILIO_WEBHOOK_BASE_URL", "http://testserver")
    client, _db = _client()
    params = {
        "MessageSid": "SM125",
        "MessageStatus": "delivered",
        "To": "+18166019036",
        "ErrorCode": "",
        "AccountSid": "AC123",
        "NumMedia": "0",
    }
    signature = _expected_twilio_signature(
        "http://testserver/api/notifications/sms/status",
        params,
        "test-token",
    )

    response = client.post(
        "/api/notifications/sms/status",
        data=params,
        headers={"X-Twilio-Signature": signature},
    )

    assert response.status_code == 200


def test_twilio_status_callback_logs_status_without_raw_phone():
    client, db = _client()

    response = client.post(
        "/api/notifications/sms/status",
        data={
            "MessageSid": "SM125",
            "MessageStatus": "delivered",
            "To": "+18166019036",
            "ErrorCode": "",
        },
    )

    assert response.status_code == 200
    row = db.sms_delivery_events.rows[0]
    assert row["message_sid"] == "SM125"
    assert row["status"] == "delivered"
    assert row["phone_hash"] == _hash_value("+18166019036")
    assert "phone_e164" not in row


def test_sms_proof_send_is_blocked_until_live_sending_is_enabled(monkeypatch):
    monkeypatch.delenv("TWILIO_SMS_ENABLED", raising=False)
    client, _db = _client()

    response = client.post(
        "/api/notifications/sms/proof-send",
        json={"phone_number": "+18166019036"},
    )

    assert response.status_code == 409


def test_sms_proof_send_and_drain_are_refused_to_a_barn_admin():
    """Audit batch 3: both act for the whole platform, so a barn's own admin
    or manager (no platform role) is refused before anything is sent."""
    for role in ("admin", "barn_manager"):
        client, _db = _client({"id": "barn-admin", "role": role, "barn_id": "barn-1"})
        assert client.post("/api/notifications/sms/proof-send", json={"phone_number": "+18166019036"}).status_code == 403
        assert client.post("/api/notifications/drain").status_code == 403



def test_sms_proof_send_is_refused_to_a_support_admin_before_anything_is_sent(monkeypatch):
    """FF-01-R008 clause 3: the proof cards moved to the Admin Portal, whose sidebar hides the page from the other
    platform roles. The route is the guard: a support admin, with or without a barn role that sends barn texts, is
    refused with live SMS on, and nothing is sent or recorded."""
    _enable_live_sms(monkeypatch)
    for barn_role in ("horse_owner", "admin"):
        client, db = _client({"id": "support-1", "role": barn_role, "platform_role": "support_admin",
                              "_privileged_session": proven_verdict(), "barn_id": "barn-1"})
        assert client.post("/api/notifications/sms/proof-send", json={"phone_number": "+18166019036"}).status_code == 403
        assert _FakeTwilioClient.sent == [] and db.sms_delivery_events.rows == []


def test_the_portal_section_for_the_proofs_is_exactly_the_sms_proofs_two_roles():
    # FF-01-R008 clause 3: the Admin Portal's Monitoring Proof section is shown to the roles the SMS proof route lets
    # send. The route's own check is the guard; this keeps the section from widening past it.
    from routes.admin_portal._helpers import SECTION_CAPABILITIES

    assert SECTION_CAPABILITIES["monitoring_proof"] == ["super_admin", "platform_admin"]


def test_sms_config_accepts_twilio_api_key_credentials(monkeypatch):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC123")
    monkeypatch.setenv("TWILIO_MESSAGING_SERVICE_SID", "MG123")
    monkeypatch.delenv("TWILIO_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("TWILIO_API_KEY_SID", "SK123")
    monkeypatch.setenv("TWILIO_API_KEY_SECRET", "secret")

    assert _is_sms_configured() is True
    assert _twilio_basic_auth() == ("SK123", "secret")


def test_sms_config_still_accepts_twilio_auth_token(monkeypatch):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC123")
    monkeypatch.setenv("TWILIO_MESSAGING_SERVICE_SID", "MG123")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "token")
    monkeypatch.delenv("TWILIO_API_KEY_SID", raising=False)
    monkeypatch.delenv("TWILIO_API_KEY_SECRET", raising=False)

    assert _is_sms_configured() is True
    assert _twilio_basic_auth() == ("AC123", "token")


def test_server_mounts_twilio_callbacks_outside_product_facility_gate():
    server_src = (ROOT / "backend" / "server.py").read_text()
    public_mount = "api_router.include_router(build_sms_webhook_router(db))"
    gated_mount = "build_notifications_router(db, get_current_user, include_sms_webhooks=False)"

    assert public_mount in server_src
    assert gated_mount in server_src
    assert server_src.index(public_mount) < server_src.index(gated_mount)


def test_sms_safe_body_rejects_sensitive_detail_terms():
    with pytest.raises(Exception):
        _safe_sms_body(
            "EquineSync: A minor account detail is ready. Reply STOP to opt out or HELP for help."
        )


def test_notification_indexes_keep_push_lookup_and_sms_hash_indexes():
    db = _FakeDB()

    asyncio.run(ensure_indexes(db))

    assert any(
        idx["args"][0] == [("user_id", 1), ("token_hash", 1)]
        and idx["kwargs"].get("unique") is True
        for idx in db.push_device_tokens.indexes
    )
    assert any(
        idx["args"][0] == [("user_id", 1), ("enabled", 1), ("updated_at", -1)]
        for idx in db.push_device_tokens.indexes
    )
    assert any(
        idx["args"][0] == [("token_hash", 1), ("enabled", 1)]
        for idx in db.push_device_tokens.indexes
    )
    assert any(
        idx["args"][0] == [("phone_hash", 1), ("created_at", -1)]
        for idx in db.sms_consent_records.indexes
    )
    assert any(idx["args"][0] == [("message_id", 1)] for idx in db.message_recipient_outcomes.indexes)
