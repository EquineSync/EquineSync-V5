"""FD-2026-09-11-02 — push through Firebase Cloud Messaging for the Capacitor shell.

The shell registers FCM tokens beside the retired Expo harness's tokens; the
founder's push proof dispatches by provider; the FCM transport talks to the
HTTP v1 endpoint and records safe diagnostics only. Real router, fake DB (no
Mongo, no mocking of Motor calls); Google's endpoint is stood in for with an
httpx transport, which is the only external call.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import fcm_push  # noqa: E402
from notifications import PUSH_PROOF_BODY, PUSH_SEND_COLLECTION, PUSH_TOKEN_COLLECTION, PushTokenIn, build_router  # noqa: E402

FCM_TOKEN = "dGVzdC1mY20tcmVnaXN0cmF0aW9u:APA91bH" + "x" * 120
EXPO_TOKEN = "ExpoPushToken[aaaaaaaaaaaaaaaaaaaaaa]"
MANAGER = {"id": "u-mgr", "role": "barn_manager", "barn_id": "barn-1", "email": "m@x.test"}


def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    def one(actual, wanted):
        if isinstance(wanted, dict) and set(wanted) == {"$ne"}:
            return actual != wanted["$ne"]
        return actual == wanted
    return all(one(doc.get(k), v) for k, v in (query or {}).items())


class _Coll:
    def __init__(self):
        self.rows: List[Dict[str, Any]] = []
        self.indexes: List[Any] = []

    async def create_index(self, keys, **kwargs):
        self.indexes.append(keys)

    async def find_one(self, query, projection=None, sort=None):
        rows = [r for r in self.rows if _matches(r, query)]
        if sort:
            field, direction = sort[0]
            rows.sort(key=lambda r: str(r.get(field) or ""), reverse=direction < 0)
        return dict(rows[0]) if rows else None

    async def insert_one(self, doc):
        self.rows.append(dict(doc))

    async def update_one(self, query, update, upsert=False):
        for row in self.rows:
            if _matches(row, query):
                row.update(update.get("$set", {}))
                for key in update.get("$unset", {}):
                    row.pop(key, None)
                return
        if upsert:
            doc = dict(query)
            doc.update(update.get("$setOnInsert", {}))
            doc.update(update.get("$set", {}))
            self.rows.append(doc)
            return
        raise AssertionError(f"update_one matched nothing: {query}")

    async def update_many(self, query, update):
        class _Result:
            modified_count = 0
        result = _Result()
        for row in self.rows:
            if _matches(row, query):
                row.update(update.get("$set", {}))
                result.modified_count += 1
        return result


class _DB:
    def __init__(self):
        self._colls: Dict[str, _Coll] = {}

    def __getitem__(self, name):
        return self._colls.setdefault(name, _Coll())

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self[name]


def _client(db: _DB, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(db, get_current_user, include_sms_webhooks=False), prefix="/api")
    return TestClient(app)


def test_the_token_model_accepts_fcm_tokens_and_keeps_the_expo_contract():
    fcm = PushTokenIn(provider="fcm", push_token=FCM_TOKEN, platform="IOS")
    assert (fcm.provider, fcm.platform, fcm.token) == ("fcm", "ios", FCM_TOKEN)
    expo = PushTokenIn(expo_push_token=EXPO_TOKEN, platform="android")
    assert (expo.provider, expo.token) == ("expo", EXPO_TOKEN)
    for bad in (
        dict(provider="fcm", platform="ios"),                        # no token
        dict(provider="fcm", push_token="short", platform="ios"),    # too short
        dict(provider="fcm", push_token=EXPO_TOKEN + "x" * 60, platform="ios"),  # Expo-shaped
        dict(provider="fcm", push_token="a b" + "c" * 80, platform="ios"),       # bad charset
        dict(provider="apns", push_token=FCM_TOKEN, platform="ios"),  # unknown provider
        dict(provider="expo", platform="ios"),                       # expo without its token
    ):
        with pytest.raises(ValidationError):
            PushTokenIn(**bad)
    assert fcm_push.valid_fcm_token(FCM_TOKEN) and not fcm_push.valid_fcm_token(EXPO_TOKEN)


def test_registration_stores_the_fcm_token_under_its_own_key_and_echoes_only_the_hash():
    db = _DB()
    client = _client(db, MANAGER)
    r = client.post("/api/notifications/push-token", json={
        "provider": "fcm", "push_token": FCM_TOKEN, "platform": "android", "device_id": "dev-1",
        "permission_status": "granted", "enabled": True,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["provider"] == "fcm" and body["platform"] == "android" and len(body["token_hash"]) == 12
    assert FCM_TOKEN not in r.text
    row = db[PUSH_TOKEN_COLLECTION].rows[0]
    assert row["provider"] == "fcm" and row["push_token"] == FCM_TOKEN and row["expo_push_token"] is None
    assert row["token_hash_short"] == body["token_hash"] and row["enabled"] is True
    assert row["privacy_policy"] == "generic_previews_only"

    # the same device registering again updates in place (one row per token)
    r2 = client.post("/api/notifications/push-token", json={"provider": "fcm", "push_token": FCM_TOKEN, "platform": "android"})
    assert r2.status_code == 200 and len(db[PUSH_TOKEN_COLLECTION].rows) == 1

    # an Expo registration still works and lands under its own key
    r3 = client.post("/api/notifications/push-token", json={"expo_push_token": EXPO_TOKEN, "platform": "ios"})
    assert r3.status_code == 200 and r3.json()["provider"] == "expo"
    expo_row = next(x for x in db[PUSH_TOKEN_COLLECTION].rows if x["provider"] == "expo")
    assert expo_row["expo_push_token"] == EXPO_TOKEN and expo_row["push_token"] is None

    # disable covers both providers
    r4 = client.post("/api/notifications/push-token/disable")
    assert r4.json() == {"ok": True, "disabled_count": 2, "scope": "account"}
    assert all(not x["enabled"] for x in db[PUSH_TOKEN_COLLECTION].rows)


def test_the_proof_send_answers_503_until_fcm_is_configured(monkeypatch):
    monkeypatch.delenv("FCM_PROJECT_ID", raising=False)
    monkeypatch.delenv("FCM_SERVICE_ACCOUNT_FILE", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    assert fcm_push.fcm_configured() is False
    db = _DB()
    client = _client(db, MANAGER)
    client.post("/api/notifications/push-token", json={"provider": "fcm", "push_token": FCM_TOKEN, "platform": "ios"})
    r = client.post("/api/notifications/push-proof/send-me")
    assert r.status_code == 503 and r.json()["detail"] == "fcm_not_configured"
    assert db[PUSH_SEND_COLLECTION].rows == []


@pytest.mark.anyio
async def test_the_fcm_transport_sends_the_generic_body_and_records_safe_diagnostics(monkeypatch):
    monkeypatch.setenv("FCM_PROJECT_ID", "equinesync-pilot")
    seen: Dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"name": "projects/equinesync-pilot/messages/0:1"})

    result = await fcm_push.send_message(
        FCM_TOKEN, title="EquineSync", body=PUSH_PROOF_BODY, data={"type": "founder_push_proof", "privacy": "generic"},
        transport=httpx.MockTransport(handler), bearer="test-bearer",
    )
    assert seen["url"] == "https://fcm.googleapis.com/v1/projects/equinesync-pilot/messages:send"
    assert seen["auth"] == "Bearer test-bearer"
    message = seen["body"]["message"]
    assert message["token"] == FCM_TOKEN
    assert message["notification"] == {"title": "EquineSync", "body": PUSH_PROOF_BODY}
    assert message["data"] == {"type": "founder_push_proof", "privacy": "generic"}
    assert message["android"]["priority"] == "high" and message["apns"]["payload"]["aps"]["sound"] == "default"
    assert result["provider_ok"] is True and result["http_status"] == 200 and result["message_id_present"] is True
    assert FCM_TOKEN not in json.dumps(result)

    def rejecting(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"code": 404, "status": "NOT_FOUND", "message": "Requested entity was not found.",
                                                    "details": [{"@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError",
                                                                 "errorCode": "UNREGISTERED"}]}})

    result = await fcm_push.send_message(FCM_TOKEN, title="EquineSync", body=PUSH_PROOF_BODY,
                                         transport=httpx.MockTransport(rejecting), bearer="test-bearer")
    assert result["provider_ok"] is False and result["http_status"] == 404
    assert result["fcm_error_status"] == "NOT_FOUND" and result["fcm_error_code"] == "UNREGISTERED"
    assert "Requested entity" not in json.dumps(result) and FCM_TOKEN not in json.dumps(result)


def test_the_proof_route_dispatches_fcm_tokens_through_the_transport_and_records_no_token(monkeypatch, tmp_path):
    key = tmp_path / "sa.json"
    key.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("FCM_PROJECT_ID", "equinesync-pilot")
    monkeypatch.setenv("FCM_SERVICE_ACCOUNT_FILE", str(key))
    assert fcm_push.fcm_configured() is True

    calls: List[Dict[str, Any]] = []

    async def fake_send(token, *, title, body, data=None, **kwargs):
        calls.append({"token": token, "title": title, "body": body, "data": data})
        return {"provider": "fcm", "http_status": 200, "provider_ok": True, "provider_response_shape": "json",
                "message_id_present": True}

    # The transport is the one external call; the route's contract is what is under test.
    monkeypatch.setattr(fcm_push, "send_message", fake_send)

    db = _DB()
    client = _client(db, MANAGER)
    client.post("/api/notifications/push-token", json={"provider": "fcm", "push_token": FCM_TOKEN, "platform": "ios"})
    r = client.post("/api/notifications/push-proof/send-me")
    assert r.status_code == 200, r.text
    assert r.json()["provider"] == "fcm" and r.json()["message"] == PUSH_PROOF_BODY
    assert calls and calls[0]["token"] == FCM_TOKEN and calls[0]["body"] == PUSH_PROOF_BODY
    record = db[PUSH_SEND_COLLECTION].rows[0]
    assert record["provider"] == "fcm" and record["purpose"] == "founder_push_proof" and record["provider_ok"] is True
    assert FCM_TOKEN not in json.dumps(record) and record["token_hash"] == db[PUSH_TOKEN_COLLECTION].rows[0]["token_hash"]
    # F-37-1: the proof carries an audit row, digests only
    entry = db["audit_log"].rows[0]
    assert entry["action"] == "notifications.push.proof_send" and entry["outcome"] == "success"
    assert entry["resource_id"] == record["id"] and FCM_TOKEN not in json.dumps(entry)
    assert entry["metadata"]["device_digest"] == record["token_hash"][:16]

    # a non-manager may not fire the proof
    owner = _client(db, {"id": "u-owner", "role": "horse_owner", "barn_id": "barn-1"})
    assert owner.post("/api/notifications/push-proof/send-me").status_code == 403

    # A7: the founder is a horse_owner by barn role and super_admin by platform
    # role; the platform role may fire the proof to its own registered device.
    founder = _client(db, {"id": "u-founder", "role": "horse_owner", "platform_role": "super_admin", "_privileged_session": proven_verdict(), "barn_id": "barn-1"})
    assert founder.post("/api/notifications/push-proof/send-me").status_code == 404  # no token of their own yet
    founder_token = "Zm91bmRlci1kZXZpY2U:APA91bF" + "y" * 120
    assert founder.post("/api/notifications/push-token", json={"provider": "fcm", "push_token": founder_token, "platform": "android"}).status_code == 200
    r = founder.post("/api/notifications/push-proof/send-me")
    assert r.status_code == 200, r.text
    assert calls[-1]["token"] == founder_token



@pytest.mark.parametrize("user", [
    {"id": "u-trainer", "role": "trainer", "barn_id": "barn-1"},
    {"id": "u-support", "role": "horse_owner", "platform_role": "support_admin", "_privileged_session": proven_verdict(),
     "barn_id": "barn-1"},
    {"id": "u-support-rider", "role": "rider", "platform_role": "support_admin", "_privileged_session": proven_verdict(),
     "barn_id": "barn-1"},
])
def test_the_push_proof_is_refused_to_anyone_not_a_barn_admin_manager_or_proof_platform_role(monkeypatch, tmp_path, user):
    """FF-01-R008 clause 3: the Admin Portal's sidebar hides Monitoring Proof from the other platform roles, but the
    route is the guard. A trainer, and a support admin whose barn role is neither admin nor manager, are refused with
    their own device registered and FCM set up, and nothing is sent or recorded."""
    key = tmp_path / "sa.json"
    key.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("FCM_PROJECT_ID", "equinesync-pilot")
    monkeypatch.setenv("FCM_SERVICE_ACCOUNT_FILE", str(key))
    calls: List[str] = []

    async def fake_send(token, **kwargs):
        calls.append(token)
        return {"provider": "fcm", "http_status": 200, "provider_ok": True}

    monkeypatch.setattr(fcm_push, "send_message", fake_send)
    db = _DB()
    client = _client(db, user)
    assert client.post("/api/notifications/push-token",
                       json={"provider": "fcm", "push_token": FCM_TOKEN, "platform": "ios"}).status_code == 200
    assert client.post("/api/notifications/push-proof/send-me").status_code == 403
    assert calls == [] and db[PUSH_SEND_COLLECTION].rows == []


def test_a_sign_out_that_names_its_device_disables_only_that_device(monkeypatch):
    """F-37-1 (13 Oct 2026): the founder's Android sign-out disabled the iPhone
    too. With a device_id only that device's token is disabled; without one
    (the web) the account-wide behaviour stays."""
    db = _DB()
    client = _client(db, MANAGER)
    client.post("/api/notifications/push-token", json={"provider": "fcm", "push_token": FCM_TOKEN, "platform": "ios", "device_id": "iphone-1"})
    android_token = "YW5kcm9pZC1kZXZpY2U:APA91bG" + "z" * 120
    client.post("/api/notifications/push-token", json={"provider": "fcm", "push_token": android_token, "platform": "android", "device_id": "fold-1"})
    r = client.post("/api/notifications/push-token/disable", json={"device_id": "fold-1"})
    assert r.json() == {"ok": True, "disabled_count": 1, "scope": "device"}
    by_device = {row["device_id"]: row["enabled"] for row in db[PUSH_TOKEN_COLLECTION].rows}
    assert by_device == {"iphone-1": True, "fold-1": False}
    r = client.post("/api/notifications/push-token/disable")
    assert r.json() == {"ok": True, "disabled_count": 1, "scope": "account"}
    assert all(not row["enabled"] for row in db[PUSH_TOKEN_COLLECTION].rows)


def test_a_device_token_belongs_to_whoever_registered_it_last():
    """A sign-out that could not disable its token (offline, failed) must not
    leave the previous person receiving this device's pushes once someone else
    signs in on it; their other devices and a disabled registration are untouched."""
    db = _DB()
    first = {"id": "u-first", "role": "horse_owner", "barn_id": "barn-1", "email": "a@x.test"}
    second = {"id": "u-second", "role": "barn_manager", "barn_id": "barn-1", "email": "b@x.test"}
    other_token = "b3RoZXItZGV2aWNl:APA91bK" + "y" * 120
    _client(db, first).post("/api/notifications/push-token", json={"provider": "fcm", "push_token": FCM_TOKEN, "platform": "ios", "device_id": "shared-1"})
    _client(db, first).post("/api/notifications/push-token", json={"provider": "fcm", "push_token": other_token, "platform": "ios", "device_id": "own-2"})
    # The second person registering the same token disabled = no takeover yet.
    r = _client(db, second).post("/api/notifications/push-token", json={"provider": "fcm", "push_token": FCM_TOKEN, "platform": "ios", "device_id": "shared-1", "enabled": False})
    assert r.status_code == 200
    rows = {(row["user_id"], row["device_id"]): row for row in db[PUSH_TOKEN_COLLECTION].rows}
    assert rows[("u-first", "shared-1")]["enabled"] is True
    r = _client(db, second).post("/api/notifications/push-token", json={"provider": "fcm", "push_token": FCM_TOKEN, "platform": "ios", "device_id": "shared-1"})
    assert r.status_code == 200
    rows = {(row["user_id"], row["device_id"]): row for row in db[PUSH_TOKEN_COLLECTION].rows}
    assert rows[("u-second", "shared-1")]["enabled"] is True
    assert rows[("u-first", "shared-1")]["enabled"] is False
    assert rows[("u-first", "shared-1")]["disabled_reason"] == "device_reassigned"
    assert rows[("u-first", "own-2")]["enabled"] is True
    # Registering again as the same person keeps their own row enabled.
    _client(db, second).post("/api/notifications/push-token", json={"provider": "fcm", "push_token": FCM_TOKEN, "platform": "ios", "device_id": "shared-1"})
    assert {(row["user_id"], row["device_id"]): row["enabled"] for row in db[PUSH_TOKEN_COLLECTION].rows}[("u-second", "shared-1")] is True
    # The first person reclaiming the device re-enables their row and drops the old reason.
    _client(db, first).post("/api/notifications/push-token", json={"provider": "fcm", "push_token": FCM_TOKEN, "platform": "ios", "device_id": "shared-1"})
    rows = {(row["user_id"], row["device_id"]): row for row in db[PUSH_TOKEN_COLLECTION].rows}
    assert rows[("u-first", "shared-1")]["enabled"] is True
    assert "disabled_reason" not in rows[("u-first", "shared-1")] and "disabled_at" not in rows[("u-first", "shared-1")]
    assert rows[("u-second", "shared-1")]["enabled"] is False


def test_a_takeover_leaves_rows_that_are_already_disabled_as_they_were():
    """Only another person's *enabled* row is taken over. A row already disabled
    (here by an earlier sign-out) keeps its own disabled_at and reason."""
    db = _DB()
    first = {"id": "u-first", "role": "horse_owner", "barn_id": "barn-1", "email": "a@x.test"}
    second = {"id": "u-second", "role": "barn_manager", "barn_id": "barn-1", "email": "b@x.test"}
    _client(db, first).post("/api/notifications/push-token", json={"provider": "fcm", "push_token": FCM_TOKEN, "platform": "ios", "device_id": "shared-1"})
    row = next(stored for stored in db[PUSH_TOKEN_COLLECTION].rows if stored["user_id"] == "u-first")
    row.update({"enabled": False, "disabled_at": "2026-11-01T00:00:00+00:00", "disabled_reason": "signed_out", "updated_at": "2026-11-01T00:00:00+00:00"})
    before = dict(row)
    r = _client(db, second).post("/api/notifications/push-token", json={"provider": "fcm", "push_token": FCM_TOKEN, "platform": "ios", "device_id": "shared-1"})
    assert r.status_code == 200
    assert next(stored for stored in db[PUSH_TOKEN_COLLECTION].rows if stored["user_id"] == "u-first") == before

