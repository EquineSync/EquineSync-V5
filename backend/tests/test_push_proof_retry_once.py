"""FF-01-R010 item 6 (Reliability): a retried push proof never buzzes the phone twice.

The Settings card sends one request id per send intent and keeps it across an
unknown-outcome retry. The route claims the id (unique per user) before
sending: a retry of a sent id replays the earlier result and sends nothing; a
failed id, or one left mid-send by a dead worker, may send again; one still
being sent answers 409. A request with no id behaves as before.

Real router; the fake database below enforces the claim index the app builds
in ensure_indexes. The FCM transport is the one external call.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List

import pytest
from pymongo.errors import DuplicateKeyError

from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_fcm_push_notifications import EXPO_TOKEN, FCM_TOKEN, MANAGER, _client, _Coll, _DB, _matches
import notifications
from core import fcm_push
from notifications import PUSH_PROOF_REQUEST_COLLECTION, PUSH_PROOF_UNKNOWN_DETAIL, PUSH_SEND_COLLECTION, build_router

ROOT = Path(__file__).resolve().parents[2]

SEND = "/api/notifications/push-proof/send-me"


def _match(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, wanted in (query or {}).items():
        if key == "$or":
            if not any(_match(doc, clause) for clause in wanted):
                return False
        elif isinstance(wanted, dict) and set(wanted) == {"$lt"}:
            if doc.get(key) is None or not doc.get(key) < wanted["$lt"]:
                return False
        elif not _matches(doc, {key: wanted}):
            return False
    return True


class _Claims(_Coll):
    """push_proof_requests: unique (user_id, request_id), as ensure_indexes builds it."""

    async def insert_one(self, doc):
        if any(r["user_id"] == doc["user_id"] and r["request_id"] == doc["request_id"] for r in self.rows):
            raise DuplicateKeyError("E11000 duplicate key error collection: push_proof_requests")
        self.rows.append(dict(doc))

    async def find_one(self, query, projection=None, sort=None):
        rows = [r for r in self.rows if _match(r, query)]
        return dict(rows[0]) if rows else None

    async def update_one(self, query, update, upsert=False):
        for row in self.rows:
            if _match(row, query):
                row.update(update.get("$set", {}))
                return type("R", (), {"matched_count": 1, "modified_count": 1})()
        return type("R", (), {"matched_count": 0, "modified_count": 0})()


@pytest.fixture
def world(monkeypatch, tmp_path):
    key = tmp_path / "sa.json"
    key.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("FCM_PROJECT_ID", "equinesync-pilot")
    monkeypatch.setenv("FCM_SERVICE_ACCOUNT_FILE", str(key))
    sends: List[str] = []
    answers: List[Dict[str, Any]] = []

    async def fake_send(token, *, title, body, data=None, **kwargs):
        sends.append(token)
        return answers.pop(0) if answers else {"provider": "fcm", "http_status": 200, "provider_ok": True,
                                               "provider_response_shape": "json", "message_id_present": True}

    monkeypatch.setattr(fcm_push, "send_message", fake_send)
    db = _DB()
    db._colls[PUSH_PROOF_REQUEST_COLLECTION] = _Claims()
    client = _client(db, MANAGER)
    assert client.post("/api/notifications/push-token",
                       json={"provider": "fcm", "push_token": FCM_TOKEN, "platform": "ios"}).status_code == 200
    return db, client, sends, answers


def _claims(db):
    return db[PUSH_PROOF_REQUEST_COLLECTION].rows


def test_a_retry_with_the_same_request_id_replays_and_sends_nothing(world):
    db, client, sends, _ = world
    first = client.post(SEND, json={"request_id": "req-0001-abcd"})
    second = client.post(SEND, json={"request_id": "req-0001-abcd"})
    assert first.status_code == 200 and second.status_code == 200, (first.text, second.text)
    assert len(sends) == 1
    assert second.json() == {**first.json(), "replayed": True}
    assert len(db[PUSH_SEND_COLLECTION].rows) == 1
    assert [e["action"] for e in db["audit_log"].rows].count("notifications.push.proof_send") == 1
    assert [(c["request_id"], c["state"]) for c in _claims(db)] == [("req-0001-abcd", "sent")]


def test_without_a_request_id_each_call_sends_as_before(world):
    db, client, sends, _ = world
    assert client.post(SEND).status_code == 200
    assert client.post(SEND).status_code == 200
    assert len(sends) == 2 and _claims(db) == []


def test_a_new_request_id_is_a_new_send(world):
    _, client, sends, _ = world
    assert client.post(SEND, json={"request_id": "req-0001-abcd"}).status_code == 200
    assert client.post(SEND, json={"request_id": "req-0002-abcd"}).status_code == 200
    assert len(sends) == 2


def test_a_failed_send_may_be_retried_with_its_id(world):
    db, client, sends, answers = world
    answers.append({"provider": "fcm", "http_status": 400, "provider_ok": False, "provider_response_shape": "json"})
    failed = client.post(SEND, json={"request_id": "req-0003-abcd"})
    assert failed.status_code == 502
    assert _claims(db)[0]["state"] == "failed"
    retried = client.post(SEND, json={"request_id": "req-0003-abcd"})
    assert retried.status_code == 200, retried.text
    assert "replayed" not in retried.json()
    assert len(sends) == 2 and _claims(db)[0]["state"] == "sent"


def test_an_id_still_being_sent_answers_409_and_sends_nothing(world):
    db, client, sends, _ = world
    now = notifications._now()
    _claims(db).append({"user_id": MANAGER["id"], "request_id": "req-0004-abcd", "state": "sending",
                        "claimed_at": now.isoformat(), "claimed_at_dt": now})
    r = client.post(SEND, json={"request_id": "req-0004-abcd"})
    assert r.status_code == 409 and "already being sent" in r.json()["detail"]
    assert sends == [] and _claims(db)[0]["state"] == "sending"


def test_a_send_left_mid_way_past_the_stale_window_is_unknown_and_is_not_sent_again(world):
    """A worker killed after the provider accepted, or a call stalled for minutes:
    the phone may have it, so a retry is told so and nothing is sent (round 3 review)."""
    db, client, sends, _ = world
    then = notifications._now() - notifications.PUSH_PROOF_STALE_CLAIM - timedelta(seconds=5)
    _claims(db).append({"user_id": MANAGER["id"], "request_id": "req-0005-abcd", "state": "sending",
                        "lease": "old-lease", "claimed_at": then.isoformat(), "claimed_at_dt": then})
    r = client.post(SEND, json={"request_id": "req-0005-abcd"})
    assert r.status_code == 409 and r.json()["detail"] == PUSH_PROOF_UNKNOWN_DETAIL
    assert sends == [] and _claims(db)[0]["state"] == "unknown"


def test_request_ids_belong_to_one_person(world):
    db, client, sends, _ = world
    assert client.post(SEND, json={"request_id": "req-0006-abcd"}).status_code == 200
    other = _client(db, {**MANAGER, "id": "u-mgr-2"})
    assert other.post("/api/notifications/push-token",
                      json={"provider": "fcm", "push_token": FCM_TOKEN[:-1] + "z", "platform": "ios"}).status_code == 200
    r = other.post(SEND, json={"request_id": "req-0006-abcd"})
    assert r.status_code == 200 and "replayed" not in r.json()
    assert len(sends) == 2


@pytest.mark.parametrize("bad", ["short", "has space-in-it", "x" * 81, "semi;colon-0001"])
def test_a_malformed_request_id_is_refused_before_anything_is_sent(world, bad):
    db, client, sends, _ = world
    r = client.post(SEND, json={"request_id": bad})
    assert r.status_code == 422 and sends == [] and _claims(db) == []


def test_the_claim_index_is_unique_per_person_and_claims_expire():
    built: List[Any] = []

    class _Recording(_Coll):
        async def create_index(self, keys, **kwargs):
            built.append((keys, kwargs))

    db = _DB()
    db._colls[PUSH_PROOF_REQUEST_COLLECTION] = _Recording()
    asyncio.run(notifications.ensure_indexes(db))
    assert ([("user_id", 1), ("request_id", 1)], {"unique": True}) in built
    assert ("claimed_at_dt", {"expireAfterSeconds": 86400}) in built


# Review of d15d56ef: settle the claim where the outcome is known.

class _FlakyAttempts(_Coll):
    """push_send_attempts whose next insert fails once (a Mongo blip after the provider accepted)."""

    def __init__(self):
        super().__init__()
        self.fail_next = False

    async def insert_one(self, doc):
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("AutoReconnect: primary stepped down")
        await super().insert_one(doc)


def _lenient(db, user=MANAGER):
    async def get_current_user():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(db, get_current_user, include_sms_webhooks=False), prefix="/api")
    return TestClient(app, raise_server_exceptions=False)


def test_a_push_the_provider_accepted_is_never_sent_again_even_if_bookkeeping_then_fails(world):
    db, _, sends, _ = world
    attempts = _FlakyAttempts()
    db._colls[PUSH_SEND_COLLECTION] = attempts
    client = _lenient(db)
    attempts.fail_next = True
    first = client.post(SEND, json={"request_id": "req-0101-abcd"})
    assert first.status_code == 500  # the answer is lost; the card keeps its id
    assert _claims(db)[0]["state"] == "sent"
    retry = client.post(SEND, json={"request_id": "req-0101-abcd"})
    assert retry.status_code == 200 and retry.json()["replayed"] is True
    assert len(sends) == 1


def test_a_send_that_failed_mid_request_is_unknown_and_a_retry_does_not_resend(world, monkeypatch):
    db, client, sends, _ = world

    async def broken(token, **kwargs):
        sends.append(token)
        raise httpx_timeout()

    monkeypatch.setattr(fcm_push, "send_message", broken)
    first = client.post(SEND, json={"request_id": "req-0102-abcd"})
    assert first.status_code == 502
    assert _claims(db)[0]["state"] == "unknown"
    retry = client.post(SEND, json={"request_id": "req-0102-abcd"})
    assert retry.status_code == 409 and retry.json()["detail"] == PUSH_PROOF_UNKNOWN_DETAIL
    assert len(sends) == 1


def httpx_timeout():
    import httpx
    return httpx.ReadTimeout("read timed out")


def test_a_provider_refusal_is_failed_and_may_be_retried_but_an_accepted_one_replays(world):
    db, client, sends, answers = world
    answers.append({"provider": "fcm", "http_status": 404, "provider_ok": False, "provider_response_shape": "json"})
    assert client.post(SEND, json={"request_id": "req-0103-abcd"}).status_code == 502
    assert _claims(db)[0]["state"] == "failed"
    assert client.post(SEND, json={"request_id": "req-0103-abcd"}).status_code == 200
    assert client.post(SEND, json={"request_id": "req-0103-abcd"}).json()["replayed"] is True
    assert len(sends) == 2


class _FakeExpoResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self.headers = {"content-type": "application/json"}
        self._payload = payload if payload is not None else {"data": {"status": "ok", "id": "ticket-1"}}

    def json(self):
        return self._payload


def _expo_world(monkeypatch, behaviour):
    sends: List[Any] = []

    class _Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, json=None):
            sends.append(json)
            return behaviour()

    monkeypatch.setattr(notifications.httpx, "AsyncClient", _Client)
    db = _DB()
    db._colls[PUSH_PROOF_REQUEST_COLLECTION] = _Claims()
    db._colls[PUSH_SEND_COLLECTION] = _FlakyAttempts()
    client = _lenient(db)
    assert client.post("/api/notifications/push-token",
                       json={"expo_push_token": EXPO_TOKEN, "platform": "ios"}).status_code == 200
    return db, client, sends


def test_expo_accepted_then_bookkeeping_fails_replays(monkeypatch):
    db, client, sends = _expo_world(monkeypatch, lambda: _FakeExpoResponse())
    db[PUSH_SEND_COLLECTION].fail_next = True
    assert client.post(SEND, json={"request_id": "req-0201-abcd"}).status_code == 500
    assert _claims(db)[0]["state"] == "sent"
    retry = client.post(SEND, json={"request_id": "req-0201-abcd"})
    assert retry.status_code == 200 and retry.json()["replayed"] is True and len(sends) == 1


def test_expo_timeout_is_unknown_and_its_ticket_error_is_failed(monkeypatch):
    def timeout():
        raise httpx_timeout()

    db, client, sends = _expo_world(monkeypatch, timeout)
    assert client.post(SEND, json={"request_id": "req-0202-abcd"}).status_code == 502
    assert _claims(db)[0]["state"] == "unknown"
    assert client.post(SEND, json={"request_id": "req-0202-abcd"}).status_code == 409 and len(sends) == 1

    refused, client2, sends2 = _expo_world(
        monkeypatch, lambda: _FakeExpoResponse(payload={"data": {"status": "error", "message": "DeviceNotRegistered"}}))
    assert client2.post(SEND, json={"request_id": "req-0203-abcd"}).status_code == 502
    assert _claims(refused)[0]["state"] == "failed"


class _NoIndexClaims(_Claims):
    async def create_index(self, keys, **kwargs):
        raise RuntimeError("index build failed")


def test_without_the_claim_index_the_proof_sends_as_before_and_writes_no_claim(world):
    db, client, sends, _ = world
    db._colls[PUSH_PROOF_REQUEST_COLLECTION] = _NoIndexClaims()
    assert client.post(SEND, json={"request_id": "req-0301-abcd"}).status_code == 200
    assert client.post(SEND, json={"request_id": "req-0301-abcd"}).status_code == 200
    assert len(sends) == 2 and db[PUSH_PROOF_REQUEST_COLLECTION].rows == []


def test_a_claim_index_failure_never_stops_the_other_notification_indexes():
    db = _DB()
    db._colls[PUSH_PROOF_REQUEST_COLLECTION] = _NoIndexClaims()
    asyncio.run(notifications.ensure_indexes(db))
    assert [("phone_hash", 1), ("created_at", -1)] in db["sms_delivery_events"].indexes


def test_the_card_names_the_unknown_outcome_answer_exactly():
    card = (ROOT / "frontend" / "src" / "components" / "PushProofCard.jsx").read_text(encoding="utf-8")
    assert f'const UNKNOWN_OUTCOME_DETAIL = "{PUSH_PROOF_UNKNOWN_DETAIL}";' in card


# Review of 13891245: a claim the sender could not record is unknown, never failed.

class _BlipOnSettle(_Claims):
    """The claim write fails once when it would set ``fail_state`` (a Mongo blip)."""

    def __init__(self, fail_state):
        super().__init__()
        self.fail_state = fail_state

    async def update_one(self, query, update, upsert=False):
        if update.get("$set", {}).get("state") == self.fail_state:
            self.fail_state = None
            raise RuntimeError("NotWritablePrimary")
        return await super().update_one(query, update, upsert)


def test_when_recording_the_accepted_send_fails_a_retry_still_sends_nothing(world):
    db, _, sends, _ = world
    db._colls[PUSH_PROOF_REQUEST_COLLECTION] = _BlipOnSettle("sent")
    client = _lenient(db)
    assert client.post(SEND, json={"request_id": "req-0401-abcd"}).status_code == 500
    assert _claims(db)[0]["state"] == "unknown"
    retry = client.post(SEND, json={"request_id": "req-0401-abcd"})
    assert retry.status_code == 409 and retry.json()["detail"] == PUSH_PROOF_UNKNOWN_DETAIL
    assert len(sends) == 1


def test_when_recording_an_unknown_outcome_fails_it_is_still_unknown(world, monkeypatch):
    db, _, sends, _ = world
    db._colls[PUSH_PROOF_REQUEST_COLLECTION] = _BlipOnSettle("unknown")

    async def broken(token, **kwargs):
        sends.append(token)
        raise httpx_timeout()

    monkeypatch.setattr(fcm_push, "send_message", broken)
    client = _lenient(db)
    assert client.post(SEND, json={"request_id": "req-0402-abcd"}).status_code == 500
    assert _claims(db)[0]["state"] == "unknown"  # the route's catch-all recorded it
    assert client.post(SEND, json={"request_id": "req-0402-abcd"}).status_code == 409
    assert len(sends) == 1


def test_a_refusal_before_any_provider_call_is_failed_and_may_be_sent_once_fixed(world, monkeypatch):
    db, client, sends, _ = world
    monkeypatch.delenv("FCM_PROJECT_ID", raising=False)
    assert client.post(SEND, json={"request_id": "req-0403-abcd"}).status_code == 503
    assert _claims(db)[0]["state"] == "failed" and sends == []
    monkeypatch.setenv("FCM_PROJECT_ID", "equinesync-pilot")
    assert client.post(SEND, json={"request_id": "req-0403-abcd"}).status_code == 200
    assert len(sends) == 1


# Round 3 review: a provider 5xx may follow a delivery; claims carry a lease.

def test_an_fcm_5xx_is_unknown_and_a_retry_sends_nothing(world):
    db, client, sends, answers = world
    answers.append({"provider": "fcm", "http_status": 503, "provider_ok": False, "provider_response_shape": "json"})
    assert client.post(SEND, json={"request_id": "req-0501-abcd"}).status_code == 502
    assert _claims(db)[0]["state"] == "unknown"
    retry = client.post(SEND, json={"request_id": "req-0501-abcd"})
    assert retry.status_code == 409 and retry.json()["detail"] == PUSH_PROOF_UNKNOWN_DETAIL
    assert len(sends) == 1


def test_an_expo_5xx_is_unknown_but_its_4xx_is_failed(monkeypatch):
    db, client, sends = _expo_world(monkeypatch, lambda: _FakeExpoResponse(status_code=504, payload={}))
    assert client.post(SEND, json={"request_id": "req-0502-abcd"}).status_code == 502
    assert _claims(db)[0]["state"] == "unknown"
    assert client.post(SEND, json={"request_id": "req-0502-abcd"}).status_code == 409 and len(sends) == 1

    refused, client2, _ = _expo_world(monkeypatch, lambda: _FakeExpoResponse(status_code=400, payload={}))
    assert client2.post(SEND, json={"request_id": "req-0503-abcd"}).status_code == 502
    assert _claims(refused)[0]["state"] == "failed"


class _RetakenMidway(_Claims):
    """Another request retakes the claim the moment this one marks it failed."""

    async def update_one(self, query, update, upsert=False):
        result = await super().update_one(query, update, upsert)
        if update.get("$set", {}).get("state") == "failed" and result.modified_count:
            self.rows[0].update({"state": "sending", "lease": "other-request"})
        return result


def test_a_request_never_settles_a_claim_another_request_has_retaken(world):
    db, _, sends, answers = world
    db._colls[PUSH_PROOF_REQUEST_COLLECTION] = _RetakenMidway()
    answers.append({"provider": "fcm", "http_status": 400, "provider_ok": False, "provider_response_shape": "json"})
    client = _lenient(db)
    assert client.post(SEND, json={"request_id": "req-0504-abcd"}).status_code == 502
    # This request's catch-all ran after the retake; it must not touch the other request's claim.
    assert _claims(db)[0]["state"] == "sending" and _claims(db)[0]["lease"] == "other-request"


# Round 4 review: only a 4xx is a definite FCM refusal.

@pytest.mark.parametrize("answer", [
    {"provider": "fcm", "http_status": 200, "provider_ok": False, "provider_response_shape": "non_json"},
    {"provider": "fcm", "provider_ok": False, "error": "fcm_not_configured"},
])
def test_an_fcm_answer_that_is_not_a_clear_refusal_is_unknown(world, answer):
    db, client, sends, answers = world
    answers.append(answer)
    assert client.post(SEND, json={"request_id": "req-0601-abcd"}).status_code == 502
    assert _claims(db)[0]["state"] == "unknown"
    assert client.post(SEND, json={"request_id": "req-0601-abcd"}).status_code == 409
    assert len(sends) == 1


def test_a_generic_content_refusal_with_a_claim_is_failed_and_sends_nothing(world, monkeypatch):
    db, client, sends, _ = world
    from fastapi import HTTPException

    def refuse(*args, **kwargs):
        raise HTTPException(500, "push_not_generic")

    monkeypatch.setattr(notifications, "_require_generic_push", refuse)
    assert client.post(SEND, json={"request_id": "req-0602-abcd"}).status_code == 500
    assert _claims(db)[0]["state"] == "failed" and sends == []
