"""FF-05-R009 Gmail inbox import (docs/INBOX_GMAIL_IMPORT.md): dormant switch,
OAuth with PKCE and single-use state, read-only scope, structured search,
reviewed-results-only import with dedupe, a separate recurring opt-in that
only lists candidates and rechecks before each run, and disconnect that
revokes. Google is an httpx.MockTransport; storage is a fake. Runs on an
isolated loopback Mongo (HLC_TEST_MONGO_URL)."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import hlc_features
from core import inbox_gmail as inbox
from routes import inbox_gmail as routes
from routes.ai_assistant import AI_DRAFT_ALLOWED_ROLES

KEY = base64.b64encode(b"k" * 32).decode()
ENV = {
    hlc_features.ENV_VAR: inbox.FEATURE,
    "GOOGLE_INBOX_CLIENT_ID": "client-1",
    "GOOGLE_INBOX_CLIENT_SECRET": "secret-1",
    "GOOGLE_INBOX_REDIRECT_URI": "https://app.test/settings/inbox/gmail/callback",
    "INBOX_TOKEN_KEYRING_JSON": json.dumps({"k1": KEY}),
    "INBOX_TOKEN_ACTIVE_KEY_ID": "k1",
}
PDF = b"%PDF-1.4 receipt for hay delivery, total 412.50"
BODY_TEXT = b"Your feed order 4411 shipped. Total 129.00"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _message(mid, sender="Hay Co <billing@hayco.example>"):
    return {"id": mid, "threadId": "t-" + mid, "internalDate": "1761500000000",
            "payload": {"partId": "", "mimeType": "multipart/mixed",
                        "headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": "Invoice " + mid}],
                        "parts": [
                            {"partId": "0", "mimeType": "text/plain", "filename": "", "body": {"size": len(BODY_TEXT), "data": _b64(BODY_TEXT)}},
                            {"partId": "1", "mimeType": "application/pdf", "filename": "invoice.pdf", "body": {"size": len(PDF), "attachmentId": "att-1"}},
                            {"partId": "2", "mimeType": "application/zip", "filename": "archive.zip", "body": {"size": 99, "attachmentId": "att-2"}},
                        ]}}


class FakeGoogle:
    def __init__(self):
        self.challenges, self.revoked, self.queries, self.refresh_ok = {}, [], [], True
        self.scope = inbox.SCOPE
        self.messages = ["m1", "m2"]
        self.email = "Barn.Office@gmail.example"
        self.network_down = False
        self.message_params = []
        self.token_forms = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(inbox.TOKEN_URL):
            form = parse_qs(request.content.decode())
            self.token_forms.append({k: v[0] for k, v in form.items()})
            grant = form["grant_type"][0]
            if grant == "authorization_code":
                verifier = form["code_verifier"][0]
                expected = self.challenges.get(form["code"][0])
                actual = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
                if expected is None or expected != actual:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                return httpx.Response(200, json={"access_token": "at-1", "refresh_token": "rt-1",
                                                 "scope": self.scope, "expires_in": 3599})
            if grant == "refresh_token":
                if not self.refresh_ok or form["refresh_token"][0] in self.revoked:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                return httpx.Response(200, json={"access_token": "at-2", "scope": self.scope, "expires_in": 3599})
        if url.startswith(inbox.REVOKE_URL):
            self.revoked.append(parse_qs(request.content.decode())["token"][0])
            return httpx.Response(200)
        if not url.startswith(inbox.GMAIL_URL):
            return httpx.Response(404)
        assert request.headers["authorization"].startswith("Bearer at-")
        path = request.url.path.split("/users/me", 1)[1]
        if path == "/profile":
            return httpx.Response(200, json={"emailAddress": self.email})
        if path == "/messages":
            if self.network_down:
                raise httpx.ConnectError("down", request=request)
            self.queries.append(request.url.params.get("q"))
            return httpx.Response(200, json={"messages": [{"id": m} for m in self.messages]})
        if path.startswith("/messages/") and "/attachments/" in path:
            return httpx.Response(200, json={"data": _b64(PDF), "size": len(PDF)})
        if path.startswith("/messages/"):
            self.message_params.append(dict(request.url.params))
            return httpx.Response(200, json=_message(path.split("/")[2]))
        return httpx.Response(404)


class FakeStorage:
    def __init__(self):
        self.puts, self.deleted, self.fail = [], [], False

    def configured(self):
        return True

    def presigned_put(self, *, key, mime_type):
        return "https://storage.invalid/" + key

    def put_bytes(self, *, key, data, mime_type):
        if self.fail:
            raise RuntimeError("storage refused " + data[:8].decode("latin-1"))
        self.puts.append((key, data, mime_type))

    def delete_key(self, *, key):
        self.deleted.append(key)

    def read_bytes(self, *, key, mime_type, max_bytes=None):   # FF-40-R002: the importer opening what was stored
        data = next(stored for k, stored, _ in reversed(self.puts) if k == key)

        class Stored:
            bytes_value = data
        Stored.mime_type = mime_type
        return Stored()


USERS = {
    "mgr": {"id": "mgr", "role": "barn_manager", "barn_id": "barn-a", "email": "mgr@x.test"},
    "other": {"id": "other", "role": "barn_manager", "barn_id": "barn-a", "email": "other@x.test"},
    "rider": {"id": "rider", "role": "rider", "barn_id": "barn-a", "email": "rider@x.test"},
}


def _run(callback, monkeypatch, *, env=ENV, include_ai=False):
    url = os.getenv("HLC_TEST_MONGO_URL") or os.getenv("PAYER_TEST_MONGO_URL")
    if not url:
        pytest.skip("Set HLC_TEST_MONGO_URL to an isolated loopback Mongo")
    parsed = urlparse(url)
    if parsed.hostname not in {"127.0.0.1", "localhost"} or parsed.username or "," in parsed.netloc:
        raise RuntimeError("Only isolated loopback Mongo is permitted")
    for key in ENV:
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("routes.inbox_gmail.audit.record", AsyncMock())
    google, storage = FakeGoogle(), FakeStorage()
    monkeypatch.setattr(inbox, "_transport", httpx.MockTransport(google.handler))
    real_start = inbox.start

    async def start_and_note(db, cfg, user, barn_id, client="web"):
        out = await real_start(db, cfg, user, barn_id, client)
        query = parse_qs(urlparse(out["authorization_url"]).query)
        google.challenges["good-code"] = query["code_challenge"][0]
        return out
    monkeypatch.setattr(inbox, "start", start_and_note)

    async def main():
        client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=2000)
        db = client["es_hlc_inbox_" + uuid4().hex]
        await db.users.insert_many([dict(u) for u in USERS.values()])
        holder = {"user": USERS["mgr"]}

        async def current():
            return dict(holder["user"])

        app = FastAPI()
        app.include_router(routes.build_router(db=db, get_current_user=current, storage_client=storage), prefix="/api")
        if include_ai:
            from routes.ai_assistant import build_router as ai_router
            from test_ai_draft_pipeline import FakeExtractor
            app.include_router(ai_router(db=db, get_current_user=current, extractor=FakeExtractor(),
                                         storage_client=storage, audit_record=AsyncMock()), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                def as_user(uid):
                    holder["user"] = USERS[uid]
                    return c
                await callback(as_user, db, google, storage)
        finally:
            await client.drop_database(db.name)
            client.close()

    asyncio.run(main())


async def _connect(as_user, uid="mgr"):
    started = await as_user(uid).post("/api/inbox/gmail/connect/start")
    assert started.status_code == 200, started.text
    query = parse_qs(urlparse(started.json()["authorization_url"]).query)
    assert query["scope"] == [inbox.SCOPE] and query["code_challenge_method"] == ["S256"]
    assert query["access_type"] == ["offline"]
    done = await as_user(uid).post("/api/inbox/gmail/connect/complete",
                                   json={"code": "good-code", "state": query["state"][0]})
    assert done.status_code == 200, done.text
    return query["state"][0], done.json()["connection"]


def test_switch_off_hides_everything_but_capabilities(monkeypatch):
    async def check(as_user, db, google, storage):
        caps = await as_user("mgr").get("/api/inbox/gmail/capabilities")
        assert caps.status_code == 200 and caps.json()["available"] is False
        assert "not switched on" in caps.json()["reason"] and caps.json()["connection"] is None
        for method, path in (("post", "/connect/start"), ("post", "/search"), ("get", "/candidates"),
                             ("delete", "/connection")):
            resp = await getattr(as_user("mgr"), method)("/api/inbox/gmail" + path, **({"json": {}} if method == "post" else {}))
            assert resp.status_code in (404, 422), (path, resp.status_code)
            if resp.status_code == 422:  # body validation runs before the switch; prove the switch with a valid body
                resp = await as_user("mgr").post("/api/inbox/gmail" + path, json={"senders": ["a@b.example"]})
                assert resp.status_code == 404
    _run(check, monkeypatch, env={})


def test_switched_on_but_unconfigured_never_contacts_google(monkeypatch):
    async def check(as_user, db, google, storage):
        caps = (await as_user("mgr").get("/api/inbox/gmail/capabilities")).json()
        assert caps["available"] is False and "not configured" in caps["reason"]
        resp = await as_user("mgr").post("/api/inbox/gmail/connect/start")
        assert resp.status_code == 503
        assert google.queries == [] and google.revoked == []
    _run(check, monkeypatch, env={hlc_features.ENV_VAR: inbox.FEATURE, "GOOGLE_INBOX_CLIENT_ID": "only-this"})


def test_connect_uses_pkce_single_use_state_and_seals_the_token(monkeypatch):
    async def check(as_user, db, google, storage):
        state, conn = await _connect(as_user)
        assert conn["account_email"] == "barn.office@gmail.example" and conn["status"] == "active"
        assert conn["recurrence"]["enabled"] is False
        stored = await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}, {"_id": 0})
        assert "rt-1" not in json.dumps(stored) and "at-1" not in json.dumps(stored)
        assert inbox.open_token(inbox.config(), stored) == "rt-1"
        again = await as_user("mgr").post("/api/inbox/gmail/connect/complete", json={"code": "good-code", "state": state})
        assert again.status_code == 400 and again.json()["detail"]["code"] == "inbox_state_invalid"
        # A sealed token does not open under a different connection identity.
        with pytest.raises(Exception):
            inbox.open_token(inbox.config(), {**stored, "user_id": "other"})
    _run(check, monkeypatch)


def test_state_belongs_to_the_person_who_started_it(monkeypatch):
    async def check(as_user, db, google, storage):
        started = await as_user("mgr").post("/api/inbox/gmail/connect/start")
        state = parse_qs(urlparse(started.json()["authorization_url"]).query)["state"][0]
        stolen = await as_user("other").post("/api/inbox/gmail/connect/complete", json={"code": "good-code", "state": state})
        assert stolen.status_code == 400
        assert await db[inbox.CONNECTIONS].count_documents({}) == 0
    _run(check, monkeypatch)


def test_missing_read_only_scope_connects_nothing_and_revokes(monkeypatch):
    async def check(as_user, db, google, storage):
        google.scope = "openid"
        started = await as_user("mgr").post("/api/inbox/gmail/connect/start")
        state = parse_qs(urlparse(started.json()["authorization_url"]).query)["state"][0]
        resp = await as_user("mgr").post("/api/inbox/gmail/connect/complete", json={"code": "good-code", "state": state})
        assert resp.status_code == 400 and resp.json()["detail"]["code"] == "inbox_scope_not_granted"
        assert google.revoked == ["rt-1"]
        assert await db[inbox.CONNECTIONS].count_documents({}) == 0
    _run(check, monkeypatch)


def test_roles_without_ai_drafts_cannot_connect(monkeypatch):
    async def check(as_user, db, google, storage):
        assert "rider" not in AI_DRAFT_ALLOWED_ROLES
        resp = await as_user("rider").post("/api/inbox/gmail/connect/start")
        assert resp.status_code == 403
        caps = (await as_user("rider").get("/api/inbox/gmail/capabilities")).json()
        assert caps["can_connect"] is False
    _run(check, monkeypatch)


def test_search_builds_a_structured_query_and_returns_no_bodies(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        bad = await as_user("mgr").post("/api/inbox/gmail/search", json={"senders": ["x@y.example OR in:anywhere"]})
        assert bad.status_code == 422
        invalid = await as_user("mgr").post("/api/inbox/gmail/search", json={"subject_contains": "!!!"})
        assert invalid.status_code == 422 and not google.queries
        unknown = await as_user("mgr").post("/api/inbox/gmail/search", json={"q": "from:billing@hayco.example"})
        assert unknown.status_code == 422 and not google.queries
        resp = await as_user("mgr").post("/api/inbox/gmail/search", json={
            "senders": ["Billing@HayCo.example", "@feedstore.example"], "after": "2026-10-01",
            "has_attachment": True, "subject_contains": 'invoice") OR (label:all'})
        assert resp.status_code == 200, resp.text
        assert google.queries[-1] == ('from:(billing@hayco.example OR @feedstore.example) after:2026/10/01 '
                                      'has:attachment subject:("invoice OR label all")')
        body = resp.json()
        assert [m["message_id"] for m in body["messages"]] == ["m1", "m2"]
        assert all(params.get("fields") == inbox._STRUCTURE for params in google.message_params)
        parts = {p["part_id"]: p for p in body["messages"][0]["parts"]}
        assert parts["0"]["kind"] == "body" and parts["1"]["importable"] and not parts["2"]["importable"]
        assert BODY_TEXT.decode() not in resp.text and "rt-1" not in resp.text and "at-2" not in resp.text
    _run(check, monkeypatch)


def test_explicit_unfiltered_search_is_bounded_private_and_one_time(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        google.messages = [f"m{i}" for i in range(inbox.MAX_RESULTS + 2)]
        path = "/api/inbox/gmail/search"
        assert not google.queries
        response = await as_user("mgr").post(path, json={})
        assert response.status_code == 200, response.text
        assert google.queries == [None] and len(google.message_params) == inbox.MAX_RESULTS
        assert len(response.json()["messages"]) == response.json()["limit"] == inbox.MAX_RESULTS
        assert all(params["fields"] == inbox._STRUCTURE for params in google.message_params)
        assert BODY_TEXT.decode() not in response.text
        assert (await as_user("other").post(path, json={})).status_code == 404
        assert google.queries == [None]
        assert (await as_user("mgr").put("/api/inbox/gmail/recurrence", json={"enabled": True})).status_code == 422
        assert not (await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}))["recurrence"]["enabled"]
        for collection in (inbox.IMPORTS, inbox.CANDIDATES, inbox.SOURCES):
            assert await db[collection].count_documents({}) == 0
        assert (await as_user("mgr").delete("/api/inbox/gmail/connection")).status_code == 200
        assert (await as_user("mgr").post(path, json={})).status_code == 404
        assert google.queries == [None]
    _run(check, monkeypatch)


@pytest.mark.parametrize("withdrawal", ["account", "barn", "scope", "provider"])
def test_unfiltered_search_requires_current_authority_before_listing(monkeypatch, withdrawal):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        if withdrawal == "account":
            await db.users.update_one({"id": "mgr"}, {"$set": {"disabled": True}})
        elif withdrawal == "barn":
            monkeypatch.setitem(USERS, "mgr", {**USERS["mgr"], "barn_id": "unrelated-barn"})
        elif withdrawal == "scope":
            await db[inbox.CONNECTIONS].update_one({"user_id": "mgr"}, {"$set": {"scope": ""}})
        else:
            google.refresh_ok = False
        response = await as_user("mgr").post("/api/inbox/gmail/search", json={})
        assert response.status_code == (403 if withdrawal in {"account", "barn"} else 409), response.text
        assert "messages" not in response.json() and google.queries == [] and google.message_params == []
    _run(check, monkeypatch)


@pytest.mark.parametrize("at", ["after_listing", "after_last_structure"])
def test_unfiltered_search_withholds_results_after_consent_is_revoked(monkeypatch, at):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        google.messages = ["m1"]
        provider = inbox._gmail
        async def read_then_revoke(token, path, params=None):
            data = await provider(token, path, params)
            if path == ("/messages" if at == "after_listing" else "/messages/m1"):
                await inbox.revoke_for_user(db, "mgr")
            return data
        monkeypatch.setattr(inbox, "_gmail", read_then_revoke)
        response = await as_user("mgr").post("/api/inbox/gmail/search", json={})
        assert response.status_code == 409 and "messages" not in response.json()
        assert google.queries == [None] and len(google.message_params) == (0 if at == "after_listing" else 1)
    _run(check, monkeypatch)


def test_import_creates_one_private_source_and_dedupes(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        req = {"request_id": "imp-0001", "message_id": "m1", "part_id": "1", "source_type": "invoice"}
        first = await as_user("mgr").post("/api/inbox/gmail/import", json=req)
        assert first.status_code == 200, first.text
        src = first.json()["source"]
        assert first.json()["already_imported"] is False and src["status"] == "uploaded"
        assert src["sha256"] == hashlib.sha256(PDF).hexdigest() and src["mime_type"] == "application/pdf"
        assert len(storage.puts) == 1 and storage.puts[0][1] == PDF
        doc = await db.ai_draft_sources.find_one({"id": src["id"]}, {"_id": 0})
        assert doc["barn_id"] == "barn-a" and doc["origin"] == {"kind": "gmail", "connection_id": doc["origin"]["connection_id"],
                                                                 "message_id": "m1", "part_id": "1"}
        again = await as_user("mgr").post("/api/inbox/gmail/import", json={**req, "request_id": "imp-0002"})
        assert again.json()["already_imported"] is True and again.json()["source"]["id"] == src["id"]
        assert len(storage.puts) == 1
        ledger = await db[inbox.IMPORTS].find_one({"message_id": "m1"}, {"_id": 0})
        assert ledger["status"] == "imported" and ledger["sender"] == "billing@hayco.example"
        # The plain-text body imports as text; an excluded workspace type and a zip are refused.
        body = await as_user("mgr").post("/api/inbox/gmail/import", json={**req, "request_id": "imp-0003", "part_id": "0"})
        assert body.status_code == 200 and body.json()["source"]["mime_type"] == "text/plain"
        excluded = await as_user("mgr").post("/api/inbox/gmail/import", json={**req, "request_id": "imp-0004", "source_type": "billing_context"})
        assert excluded.status_code == 403
        # FF-30-R012: an agreement explanation's source is only ever the stored text version.
        explained = await as_user("mgr").post("/api/inbox/gmail/import", json={**req, "request_id": "imp-0006", "source_type": "agreement_explanation"})
        assert explained.status_code == 403
        zipped = await as_user("mgr").post("/api/inbox/gmail/import", json={**req, "request_id": "imp-0005", "part_id": "2"})
        assert zipped.status_code == 422
        assert await db[inbox.IMPORTS].count_documents({"part_id": "2"}) == 0
    _run(check, monkeypatch)


def test_the_importer_opens_the_imported_pdf_before_any_draft(monkeypatch):
    """FF-40-R002 end to end on Mongo: the import's own source row and stored copy, opened by the importer only
    (the five access cases are in test_inbox_gmail_original_pdf)."""
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        req = {"request_id": "imp-0001", "message_id": "m1", "part_id": "1", "source_type": "invoice"}
        src = (await as_user("mgr").post("/api/inbox/gmail/import", json=req)).json()["source"]
        url = f"/api/inbox/gmail/imports/{src['id']}/original"
        rows_before = {name: await db[name].count_documents({}) for name in await db.list_collection_names()}
        opened = await as_user("mgr").get(url)
        assert opened.status_code == 200, opened.text
        assert opened.content == PDF and opened.headers.get("content-type", "") == "application/pdf"
        assert "no-store" in opened.headers.get("cache-control", "")
        refused = await as_user("other").get(url)   # another manager in the same barn
        assert refused.status_code == 404 and PDF not in refused.content
        assert refused.json()["detail"]["code"] == "inbox_gmail_original_unavailable"
        text = await as_user("mgr").post("/api/inbox/gmail/import", json={**req, "request_id": "imp-0002", "part_id": "0"})
        body_url = f"/api/inbox/gmail/imports/{text.json()['source']['id']}/original"
        assert (await as_user("mgr").get(body_url)).status_code == 404   # a text body is not a PDF to open
        rows_after = {name: await db[name].count_documents({}) for name in await db.list_collection_names()}
        # Only the second import wrote anything: one source row and one ledger row. No draft job.
        assert rows_after == {**rows_before, "ai_draft_sources": rows_before["ai_draft_sources"] + 1,
                              inbox.IMPORTS: rows_before[inbox.IMPORTS] + 1}
        assert await db.ai_draft_jobs.count_documents({}) == 0
    _run(check, monkeypatch)


def test_switched_off_the_imported_pdf_route_is_not_there(monkeypatch):
    async def check(as_user, db, google, storage):
        assert (await as_user("mgr").get("/api/inbox/gmail/imports/ai_src_x/original")).status_code == 404
    _run(check, monkeypatch, env={})


def test_recurrence_is_a_separate_opt_in_that_lists_candidates_only(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        assert (await as_user("mgr").put("/api/inbox/gmail/recurrence", json={"enabled": True})).status_code == 422
        on = await as_user("mgr").put("/api/inbox/gmail/recurrence", json={"enabled": True, "senders": ["@hayco.example"]})
        assert on.status_code == 200 and on.json()["connection"]["recurrence"]["state"] == "on"
        counts = await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES)
        assert counts == {"checked": 1, "paused": 0, "found": 2, "retry": 0}
        assert "from:(@hayco.example)" in google.queries[-1] and "after:" in google.queries[-1]
        rows = (await as_user("mgr").get("/api/inbox/gmail/candidates")).json()["candidates"]
        assert {r["message_id"] for r in rows} == {"m1", "m2"}
        assert BODY_TEXT.decode() not in json.dumps(rows) and storage.puts == []
        assert await db.ai_draft_sources.count_documents({}) == 0
        again = await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES)
        assert again["found"] == 0 and await db[inbox.CANDIDATES].count_documents({}) == 2
        dismissed = await as_user("mgr").post(f"/api/inbox/gmail/candidates/{rows[0]['id']}/dismiss")
        assert dismissed.status_code == 200
        assert len((await as_user("mgr").get("/api/inbox/gmail/candidates")).json()["candidates"]) == 1
    _run(check, monkeypatch)


@pytest.mark.parametrize("change,reason", [
    ({"account_status": "suspended"}, "principal_not_current"),
    ({"role": "rider"}, "role_not_allowed"),
    ({"barn_id": "barn-z"}, "barn_membership_ended"),
])
def test_each_run_rechecks_the_person_and_pauses(monkeypatch, change, reason):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        await as_user("mgr").put("/api/inbox/gmail/recurrence", json={"enabled": True, "senders": ["@hayco.example"]})
        await db.users.update_one({"id": "mgr"}, {"$set": change})
        counts = await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES)
        assert counts["paused"] == 1 and counts["found"] == 0 and google.queries == []
        conn = await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"})
        assert conn["recurrence"]["state"] == "paused" and conn["recurrence"]["paused_reason"] == reason
        assert (await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES))["checked"] == 0  # stays paused
    _run(check, monkeypatch)


def test_google_refusing_the_token_marks_reconnect_and_pauses(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        await as_user("mgr").put("/api/inbox/gmail/recurrence", json={"enabled": True, "senders": ["@hayco.example"]})
        google.refresh_ok = False
        counts = await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES)
        assert counts["paused"] == 1
        conn = await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"})
        assert conn["status"] == "needs_reconnect" and conn["recurrence"]["paused_reason"] == "needs_reconnect"
        search = await as_user("mgr").post("/api/inbox/gmail/search", json={"senders": ["@hayco.example"]})
        assert search.status_code == 409
    _run(check, monkeypatch)


def test_disconnect_revokes_and_removes_token_and_candidates_but_keeps_sources(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        await as_user("mgr").post("/api/inbox/gmail/import", json={
            "request_id": "imp-0001", "message_id": "m1", "part_id": "1", "source_type": "invoice"})
        await as_user("mgr").put("/api/inbox/gmail/recurrence", json={"enabled": True, "senders": ["@hayco.example"]})
        await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES)
        resp = await as_user("mgr").delete("/api/inbox/gmail/connection")
        assert resp.json() == {"disconnected": True, "revocation_confirmed": True}
        assert google.revoked == ["rt-1"]
        assert await db[inbox.CONNECTIONS].count_documents({}) == 0
        assert await db[inbox.CANDIDATES].count_documents({}) == 0
        assert await db.ai_draft_sources.count_documents({}) == 1
        assert await db[inbox.IMPORTS].count_documents({}) == 1
    _run(check, monkeypatch)


def test_inbox_recurrence_job_is_declared_off_by_default():
    from core import background_jobs as bj
    job = next(j for j in bj.JOBS if j.name == "inbox_recurrence")
    assert job.on_when_unset is False and job.switch == "ENABLE_INBOX_RECURRENCE"
    assert bj.job_enabled(job, {}) is False and bj.job_enabled(job, {"ENABLE_INBOX_RECURRENCE": "true"}) is True
    assert bj.PROVIDER_CALL in job.effects


def test_bad_ids_never_reach_a_gmail_url(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        for message_id, part_id in (("m1/../profile", "1"), ("m1?x=1", "1"), ("m1", "1/../2"), ("m1", "1#x")):
            resp = await as_user("mgr").post("/api/inbox/gmail/import", json={
                "request_id": "imp-0009", "message_id": message_id, "part_id": part_id, "source_type": "invoice"})
            assert resp.status_code == 422, (message_id, part_id)
        assert google.message_params == [] and await db[inbox.IMPORTS].count_documents({}) == 0
    _run(check, monkeypatch)


def test_a_stale_import_claim_can_be_taken_over_but_a_live_one_cannot(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        key = {"user_id": "mgr", "barn_id": "barn-a", "message_id": "m1", "part_id": "1"}
        await db[inbox.IMPORTS].insert_one({**key, "id": "imp-live", "status": "importing", "owner": "x",
                                            "started_at": inbox._iso(inbox._now())})
        req = {"request_id": "imp-0001", "message_id": "m1", "part_id": "1", "source_type": "invoice"}
        busy = await as_user("mgr").post("/api/inbox/gmail/import", json=req)
        assert busy.status_code == 409 and storage.puts == []
        await db[inbox.IMPORTS].update_one(key, {"$set": {"started_at": "2026-01-01T00:00:00+00:00"}})
        taken = await as_user("mgr").post("/api/inbox/gmail/import", json=req)
        assert taken.status_code == 200 and len(storage.puts) == 1
        assert (await db[inbox.IMPORTS].find_one(key))["status"] == "imported"
    _run(check, monkeypatch)


def test_reconnecting_the_same_account_keeps_the_new_grant(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        await _connect(as_user)
        assert google.revoked == []  # revoking would end the app's grant for that account, new token included
        google.email = "someone.else@gmail.example"
        await _connect(as_user)
        assert google.revoked == ["rt-1"] and await db[inbox.CONNECTIONS].count_documents({}) == 1
    _run(check, monkeypatch)


def test_the_job_does_nothing_while_the_feature_is_off(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        await as_user("mgr").put("/api/inbox/gmail/recurrence", json={"enabled": True, "senders": ["@hayco.example"]})
        await db[inbox.CANDIDATES].insert_one({"id": "c-old", "connection_id": "x", "user_id": "mgr", "message_id": "m9",
                                               "expires_at": "2000-01-01T00:00:00+00:00", "status": "pending"})
        monkeypatch.setenv(hlc_features.ENV_VAR, "")
        counts = await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES)
        assert counts["checked"] == 0 and google.queries == []
        conn = await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"})
        assert conn["recurrence"]["state"] == "on" and await db[inbox.CANDIDATES].count_documents({}) == 1
    _run(check, monkeypatch)


def test_opt_in_from_a_second_barn_follows_that_membership(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        await db.account_memberships.insert_one({"id": "mem-b", "user_id": "mgr", "barn_id": "barn-b",
                                                 "account_type": "facility", "membership_status": "active",
                                                 "role": "barn_manager"})
        USERS["mgr"]["barn_id"] = "barn-b"  # the request acted in barn-b (X-Active-Barn)
        try:
            await as_user("mgr").put("/api/inbox/gmail/recurrence", json={"enabled": True, "senders": ["@hayco.example"]})
        finally:
            USERS["mgr"]["barn_id"] = "barn-a"
        counts = await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES)
        assert counts["paused"] == 0 and counts["found"] == 2
        assert {r["barn_id"] async for r in db[inbox.CANDIDATES].find({})} == {"barn-b"}
        await db.account_memberships.update_one({"id": "mem-b"}, {"$set": {"membership_status": "ended"}})
        await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES)
        conn = await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"})
        assert conn["recurrence"]["paused_reason"] == "barn_membership_ended"
    _run(check, monkeypatch)


def test_a_network_failure_skips_one_run_without_pausing_or_raising(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        await as_user("mgr").put("/api/inbox/gmail/recurrence", json={"enabled": True, "senders": ["@hayco.example"]})
        google.network_down = True
        counts = await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES)
        assert counts == {"checked": 1, "paused": 0, "found": 0, "retry": 1}
        conn = await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"})
        assert conn["recurrence"]["state"] == "on" and "last_run_at" not in conn["recurrence"]
        google.network_down = False
        assert (await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES))["found"] == 2
    _run(check, monkeypatch)


def test_expired_candidates_are_never_listed(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        await db[inbox.CANDIDATES].insert_many([
            {"id": "c-old", "connection_id": "x", "user_id": "mgr", "barn_id": "barn-a", "message_id": "m8",
             "status": "pending", "found_at": "2026-01-01", "expires_at": "2026-01-31T00:00:00+00:00"},
            {"id": "c-new", "connection_id": "x", "user_id": "mgr", "barn_id": "barn-a", "message_id": "m9",
             "status": "pending", "found_at": "2099-01-01", "expires_at": "2099-01-31T00:00:00+00:00"}])
        rows = (await as_user("mgr").get("/api/inbox/gmail/candidates")).json()["candidates"]
        assert [r["id"] for r in rows] == ["c-new"]
    _run(check, monkeypatch)


def test_monitoring_drops_frame_variables_for_inbox_and_http_client_frames():
    from core.monitoring import _before_send
    frames = [{"module": m, "vars": {"form": {"refresh_token": "rt-1"}}}
              for m in ("core.inbox_gmail", "routes.inbox_gmail", "httpx._client", "httpcore._async", "core.other")]
    event = {"exception": {"values": [{"stacktrace": {"frames": [dict(f) for f in frames]}}]},
             "threads": {"values": [{"stacktrace": {"frames": [dict(f) for f in frames]}}]}}
    out = _before_send(event, {})
    for section in ("exception", "threads"):
        kept = [f["module"] for f in out[section]["values"][0]["stacktrace"]["frames"] if "vars" in f]
        assert kept == []          # core.other too: no frame keeps its variables
    assert "rt-1" not in repr(inbox.config({**ENV}))


def test_a_storage_failure_imports_nothing_and_carries_no_file(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        storage.fail = True
        resp = await as_user("mgr").post("/api/inbox/gmail/import", json={
            "request_id": "imp-0001", "message_id": "m1", "part_id": "1", "source_type": "invoice"})
        assert resp.status_code == 503 and "PDF" not in resp.text
        assert await db.ai_draft_sources.count_documents({}) == 0 and await db[inbox.IMPORTS].count_documents({}) == 0
        storage.fail = False
        ok = await as_user("mgr").post("/api/inbox/gmail/import", json={
            "request_id": "imp-0001", "message_id": "m1", "part_id": "1", "source_type": "invoice"})
        assert ok.status_code == 200
    _run(check, monkeypatch)


def test_a_removed_source_releases_its_ledger_row(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        req = {"request_id": "imp-0001", "message_id": "m1", "part_id": "1", "source_type": "invoice"}
        first = (await as_user("mgr").post("/api/inbox/gmail/import", json=req)).json()["source"]
        await db.ai_draft_sources.update_one({"id": first["id"]}, {"$set": {"deleted_at": "2026-10-27T00:00:00+00:00"}})
        again = await as_user("mgr").post("/api/inbox/gmail/import", json={**req, "request_id": "imp-0002"})
        assert again.status_code == 200 and again.json()["already_imported"] is False
        assert again.json()["source"]["id"] != first["id"] and len(storage.puts) == 2
    _run(check, monkeypatch)


def test_an_unreachable_membership_store_retries_instead_of_pausing(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        await db.account_memberships.insert_one({"id": "mem-b", "user_id": "mgr", "barn_id": "barn-b",
                                                 "account_type": "facility", "membership_status": "active",
                                                 "role": "barn_manager"})
        USERS["mgr"]["barn_id"] = "barn-b"
        try:
            await as_user("mgr").put("/api/inbox/gmail/recurrence", json={"enabled": True, "senders": ["@hayco.example"]})
        finally:
            USERS["mgr"]["barn_id"] = "barn-a"

        async def refuse(db_, user, requested):
            raise inbox.HTTPException(403, "no")

        async def down(db_, user_id):
            raise RuntimeError("store down")
        monkeypatch.setattr(inbox, "apply_active_barn", refuse)
        monkeypatch.setattr(inbox, "_memberships_reachable", down)
        counts = await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES)
        assert counts["paused"] == 0 and counts["retry"] == 1
        assert (await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}))["recurrence"]["state"] == "on"
    _run(check, monkeypatch)


def test_seven_failed_runs_in_a_row_pause_visibly(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        await as_user("mgr").put("/api/inbox/gmail/recurrence", json={"enabled": True, "senders": ["@hayco.example"]})
        google.network_down = True
        for _ in range(inbox.MAX_CONSECUTIVE_FAILURES - 1):
            assert (await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES))["retry"] == 1
        last = await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES)
        assert last["paused"] == 1
        rec = (await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}))["recurrence"]
        assert rec["state"] == "paused" and rec["paused_reason"] == "repeated_failure"
    _run(check, monkeypatch)


def test_monitoring_strips_google_queries_from_breadcrumbs_spans_and_events():
    from core.monitoring import _before_breadcrumb, _before_send, _before_send_transaction
    url = "https://gmail.googleapis.com/gmail/v1/users/me/messages?q=from%3Avet%40clinic.example"
    crumb = _before_breadcrumb({"data": {"url": url, "http.query": "q=from:vet@clinic.example"}}, {})
    assert crumb["data"] == {"url": url.split("?")[0], "http.query": "[Filtered]"}
    txn = _before_send_transaction({"spans": [{"data": {"url": url, "http.query": "q=x"}},
                                              {"data": {"url": "https://api.stripe.com/v1/x?a=1", "http.query": "a=1"}}]}, {})
    assert txn["spans"][0]["data"]["http.query"] == "[Filtered]" and txn["spans"][1]["data"]["http.query"] == "[Filtered]"
    event = _before_send({"breadcrumbs": {"values": [{"data": {"url": url, "http.query": "q=x"}}]}}, {})
    assert "vet" not in json.dumps(event)


def test_deleted_accounts_lose_their_inbox_rows_with_the_other_per_account_rows():
    from core import retention
    assert {"inbox_connections", "inbox_oauth_states", "inbox_candidates", "inbox_imports"} <= set(
        retention.DELETED_ACCOUNT_COLLECTIONS)


def test_the_structure_mask_reaches_six_levels():
    assert inbox._STRUCTURE.count("parts(") == 5 and "body/data" not in inbox._STRUCTURE


def test_an_unconfigured_feature_still_shows_and_removes_an_existing_connection(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        monkeypatch.delenv("GOOGLE_INBOX_CLIENT_SECRET")
        caps = (await as_user("mgr").get("/api/inbox/gmail/capabilities")).json()
        assert caps["available"] is False and caps["connection"]["account_email"] == "barn.office@gmail.example"
        assert "refresh_token_envelope" not in json.dumps(caps)
        gone = await as_user("mgr").delete("/api/inbox/gmail/connection")
        assert gone.json() == {"disconnected": True, "revocation_confirmed": False}
        assert await db[inbox.CONNECTIONS].count_documents({}) == 0
    _run(check, monkeypatch)


def test_revoke_for_user_revokes_and_keeps_no_usable_token(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        await as_user("mgr").put("/api/inbox/gmail/recurrence", json={"enabled": True, "senders": ["@hayco.example"]})
        await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES)
        await inbox.revoke_for_user(db, "mgr")
        assert google.revoked == ["rt-1"]
        conn = await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}, {"_id": 0})
        assert conn["status"] == "revoked" and conn["revocation_confirmed"] is True
        assert "refresh_token_envelope" not in conn and conn["recurrence"]["enabled"] is False
        assert await db[inbox.CANDIDATES].count_documents({}) == 0
        assert (await inbox.run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES))["checked"] == 0
        await inbox.revoke_for_user(db, "mgr")  # a second call is harmless and keeps the recorded outcome
        assert google.revoked == ["rt-1"]
        assert (await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}))["revocation_confirmed"] is True
        for method, path, body in (("post", "/search", {"senders": ["@hayco.example"]}),
                                   ("post", "/import", {"request_id": "imp-0001", "message_id": "m1", "part_id": "1", "source_type": "invoice"}),
                                   ("put", "/recurrence", {"enabled": True, "senders": ["@hayco.example"]})):
            resp = await getattr(as_user("mgr"), method)("/api/inbox/gmail" + path, json=body)
            assert resp.status_code == 409, (path, resp.status_code)
    _run(check, monkeypatch)


def test_revoke_for_user_marks_revoked_even_when_google_is_unreachable(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)

        def down(request):
            raise httpx.ConnectError("down", request=request)
        monkeypatch.setattr(inbox, "_transport", httpx.MockTransport(down))
        await inbox.revoke_for_user(db, "mgr")
        conn = await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}, {"_id": 0})
        assert conn["status"] == "revoked" and conn["revocation_confirmed"] is False
        assert "refresh_token_envelope" not in conn
    _run(check, monkeypatch)


def test_revoke_for_user_runs_with_the_switch_off_and_cleans_up_without_configuration(monkeypatch):
    async def check(as_user, db, google, storage):
        await inbox.revoke_for_user(db, "nobody")  # no connection: nothing happens
        await _connect(as_user)
        monkeypatch.setenv(hlc_features.ENV_VAR, "")  # the switch gates new connections, not clean-up
        await inbox.revoke_for_user(db, "mgr")
        conn = await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}, {"_id": 0})
        assert google.revoked == ["rt-1"] and conn["status"] == "revoked" and conn["revocation_confirmed"] is True
        assert "refresh_token_envelope" not in conn
        await db.users.insert_one({"id": "other2", "role": "barn_manager", "barn_id": "barn-a"})
        await db[inbox.CONNECTIONS].insert_one({**conn, "id": "inbox_x", "user_id": "other2", "status": "active",
                                                "refresh_token_envelope": {"key_id": "k1", "nonce": "x", "ciphertext": "y"}})
        await db[inbox.CANDIDATES].insert_one({"id": "c-x", "connection_id": "inbox_x", "user_id": "other2",
                                               "message_id": "m7", "status": "pending"})
        monkeypatch.delenv("GOOGLE_INBOX_CLIENT_SECRET")  # unconfigured: no Google call, but the row is cleaned up
        await inbox.revoke_for_user(db, "other2")
        other = await db[inbox.CONNECTIONS].find_one({"user_id": "other2"}, {"_id": 0})
        assert other["status"] == "revoked" and other["status_reason"] == "account_deleted"
        assert other["revocation_confirmed"] is False and "refresh_token_envelope" not in other
        assert await db[inbox.CANDIDATES].count_documents({"connection_id": "inbox_x"}) == 0
        assert google.revoked == ["rt-1"]  # only the configured revocation above reached Google
    _run(check, monkeypatch)


def test_revoke_for_user_handles_an_unreadable_token_and_odd_errors_without_leaking(monkeypatch, caplog):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        monkeypatch.setenv("INBOX_TOKEN_KEYRING_JSON", json.dumps({"k1": base64.b64encode(b"z" * 32).decode()}))
        with caplog.at_level("WARNING"):
            await inbox.revoke_for_user(db, "mgr")  # the key no longer opens the token
        conn = await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}, {"_id": 0})
        assert conn["status"] == "revoked" and conn["revocation_confirmed"] is False and google.revoked == []
        assert "rt-1" not in caplog.text and "secret-1" not in caplog.text
    _run(check, monkeypatch)


def test_revoke_for_user_survives_a_non_network_error(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)

        async def boom(token):
            raise ValueError("unexpected " + token)
        monkeypatch.setattr(inbox, "revoke", boom)
        await inbox.revoke_for_user(db, "mgr")
        assert (await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}))["status"] == "revoked"
    _run(check, monkeypatch)


def test_a_refused_token_never_relabels_a_revoked_connection(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        conn = await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}, {"_id": 0})
        await inbox.revoke_for_user(db, "mgr")
        google.refresh_ok = False
        with pytest.raises(inbox.HTTPException):
            await inbox.access_token(db, inbox.config(), conn)  # a pass that loaded the row before revocation
        assert (await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}))["status"] == "revoked"
    _run(check, monkeypatch)


def test_revoke_for_user_without_any_configuration_still_drops_the_token(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        await as_user("mgr").put("/api/inbox/gmail/recurrence", json={"enabled": True, "senders": ["@hayco.example"]})
        for key in ("GOOGLE_INBOX_CLIENT_ID", "GOOGLE_INBOX_CLIENT_SECRET", "INBOX_TOKEN_KEYRING_JSON"):
            monkeypatch.delenv(key)  # nothing configured, as after a config gap
        await inbox.revoke_for_user(db, "mgr")
        conn = await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}, {"_id": 0})
        assert conn["status"] == "revoked" and conn["status_reason"] == "account_deleted"
        assert conn["revocation_confirmed"] is False and "refresh_token_envelope" not in conn
        assert conn["recurrence"]["enabled"] is False and conn["recurrence"]["state"] == "off"
        assert google.revoked == []  # the Google call is skipped, nothing else is
    _run(check, monkeypatch)


IOS_ID = "488320470089-abcdef.apps.googleusercontent.com"


def test_ios_sign_in_is_offered_only_when_its_client_is_configured(monkeypatch):
    async def check(as_user, db, google, storage):
        caps = (await as_user("mgr").get("/api/inbox/gmail/capabilities")).json()
        assert caps["clients"] == {"web": True, "ios": False} and caps["ios_return_scheme"] is None
        resp = await as_user("mgr").post("/api/inbox/gmail/connect/start", json={"client": "ios"})
        assert resp.status_code == 409 and resp.json()["detail"]["code"] == "inbox_ios_not_configured"
        assert (await as_user("mgr").post("/api/inbox/gmail/connect/start", json={"client": "android"})).status_code == 422
        assert await db[inbox.STATES].count_documents({}) == 0
    _run(check, monkeypatch)


def test_an_invalid_ios_client_id_is_ignored():
    assert inbox.config({**ENV, "GOOGLE_INBOX_IOS_CLIENT_ID": "not-a-google-client"}).ios_client_id is None
    assert inbox.config({**ENV, "GOOGLE_INBOX_IOS_CLIENT_ID": ".apps.googleusercontent.com"}).ios_client_id is None
    assert inbox.ios_redirect_uri(IOS_ID) == "com.googleusercontent.apps.488320470089-abcdef:/oauth2redirect"


def test_ios_sign_in_uses_pkce_without_a_secret_and_refreshes_through_the_same_client(monkeypatch):
    async def check(as_user, db, google, storage):
        caps = (await as_user("mgr").get("/api/inbox/gmail/capabilities")).json()
        assert caps["clients"] == {"web": True, "ios": True}
        assert caps["ios_return_scheme"] == "com.googleusercontent.apps.488320470089-abcdef"
        started = await as_user("mgr").post("/api/inbox/gmail/connect/start", json={"client": "ios"})
        query = parse_qs(urlparse(started.json()["authorization_url"]).query)
        assert query["client_id"] == [IOS_ID] and query["code_challenge_method"] == ["S256"]
        assert query["redirect_uri"] == ["com.googleusercontent.apps.488320470089-abcdef:/oauth2redirect"]
        done = await as_user("mgr").post("/api/inbox/gmail/connect/complete",
                                         json={"code": "good-code", "state": query["state"][0]})
        assert done.status_code == 200, done.text
        exchange = google.token_forms[-1]
        assert exchange["grant_type"] == "authorization_code" and exchange["client_id"] == IOS_ID
        assert "client_secret" not in exchange and exchange["redirect_uri"].endswith(":/oauth2redirect")
        assert (await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}))["client"] == "ios"
        resp = await as_user("mgr").post("/api/inbox/gmail/search", json={"senders": ["@hayco.example"]})
        assert resp.status_code == 200
        refresh = google.token_forms[-1]
        assert refresh["grant_type"] == "refresh_token" and refresh["client_id"] == IOS_ID
        assert "client_secret" not in refresh and "redirect_uri" not in refresh
    _run(check, monkeypatch, env={**ENV, "GOOGLE_INBOX_IOS_CLIENT_ID": IOS_ID})


def test_the_web_client_still_sends_its_secret(monkeypatch):
    async def check(as_user, db, google, storage):
        await _connect(as_user)
        assert google.token_forms[-1]["client_secret"] == "secret-1"
        assert (await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"}))["client"] == "web"
        await as_user("mgr").post("/api/inbox/gmail/search", json={"senders": ["@hayco.example"]})
        assert google.token_forms[-1]["client_secret"] == "secret-1" and google.token_forms[-1]["client_id"] == "client-1"
    _run(check, monkeypatch)


def test_an_ios_connection_needs_reconnecting_once_the_ios_client_is_removed(monkeypatch):
    async def check(as_user, db, google, storage):
        started = await as_user("mgr").post("/api/inbox/gmail/connect/start", json={"client": "ios"})
        state = parse_qs(urlparse(started.json()["authorization_url"]).query)["state"][0]
        assert (await as_user("mgr").post("/api/inbox/gmail/connect/complete",
                                          json={"code": "good-code", "state": state})).status_code == 200
        monkeypatch.delenv("GOOGLE_INBOX_IOS_CLIENT_ID")
        sent = len(google.token_forms)
        resp = await as_user("mgr").post("/api/inbox/gmail/search", json={"senders": ["@hayco.example"]})
        assert resp.status_code == 409 and resp.json()["detail"]["code"] == "inbox_reconnect_required"
        assert len(google.token_forms) == sent  # never refreshed through the web client
        conn = await db[inbox.CONNECTIONS].find_one({"user_id": "mgr"})
        assert conn["status"] == "needs_reconnect" and conn["status_reason"] == "client_unconfigured"
    _run(check, monkeypatch, env={**ENV, "GOOGLE_INBOX_IOS_CLIENT_ID": IOS_ID})
