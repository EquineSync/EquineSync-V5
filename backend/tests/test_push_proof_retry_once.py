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
from typing import Any, Dict, List

import pytest
from pymongo.errors import DuplicateKeyError

from test_fcm_push_notifications import FCM_TOKEN, MANAGER, _client, _Coll, _DB, _matches
import notifications
from core import fcm_push
from notifications import PUSH_PROOF_REQUEST_COLLECTION, PUSH_SEND_COLLECTION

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
    answers.append({"provider": "fcm", "http_status": 500, "provider_ok": False, "provider_response_shape": "json"})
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


def test_a_send_left_mid_way_by_a_dead_worker_is_retaken_after_the_stale_window(world):
    db, client, sends, _ = world
    then = notifications._now() - notifications.PUSH_PROOF_STALE_CLAIM - timedelta(seconds=5)
    _claims(db).append({"user_id": MANAGER["id"], "request_id": "req-0005-abcd", "state": "sending",
                        "claimed_at": then.isoformat(), "claimed_at_dt": then})
    r = client.post(SEND, json={"request_id": "req-0005-abcd"})
    assert r.status_code == 200, r.text
    assert len(sends) == 1 and _claims(db)[0]["state"] == "sent"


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
