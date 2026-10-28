"""FF-45-R004 (founder rows B9/B35): the website's demo-request form posts leads to
Attio. EquineSync stores no lead beyond a failed post awaiting retry; the public
endpoint is rate-limited, ignores bots (honeypot, form-age token) with the same
answer, and is dormant behind EXPERIENCE_FEATURES=lead_form.

Attio is a mock transport; the outbox is real MongoDB.
"""
import asyncio
import json
import time
import uuid
from datetime import datetime, timezone

import httpx
import pytest
from fastapi import FastAPI

from core import attio_leads
from core.mongo import mongo_client_kwargs
from routes import public_leads

ENV = {"EXPERIENCE_FEATURES": "lead_form", "ATTIO_API_KEY": "test-attio-key", "ATTIO_LEADS_LIST": "leads"}
LEAD = {"name": "Dana Rivers", "email": "Dana@Example.com", "role": "barn_owner_or_manager", "barn_name": "Rivers Farm",
        "horse_count": 24, "message": "Twenty stalls, two trainers.", "consent": True}


class FakeAttio:
    def __init__(self, fail_on=None):
        self.calls, self.fail_on = [], fail_on

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        self.calls.append((request.method, request.url.path, dict(request.url.params), request.headers.get("authorization"), body))
        if self.fail_on and self.fail_on in request.url.path:
            return httpx.Response(503, json={"message": "unavailable"})
        if request.url.path.endswith("/objects/people/records"):
            return httpx.Response(200, json={"data": {"id": {"record_id": "rec-1"}}})
        return httpx.Response(200, json={"data": {}})


@pytest.fixture
def world(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    attio = FakeAttio()
    real_client = httpx.AsyncClient
    monkeypatch.setattr(attio_leads.httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(lambda r: attio.handler(r))))

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_public_leads_test_" + uuid.uuid4().hex]
            try:
                app = FastAPI()
                app.include_router(public_leads.build_router(db), prefix="/api")
                async with real_client(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    await scenario(db, api, attio)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


def aged_token(seconds=10):
    return public_leads.form_token(time.time() - seconds)


def test_a_lead_becomes_an_attio_person_a_pipeline_entry_and_a_note_and_nothing_is_stored(world):
    async def scenario(db, api, attio):
        r = await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        assert r.status_code == 200 and r.json() == {"received": True}
        (m1, p1, q1, auth, person), (m2, p2, _, _, entry), (m3, p3, _, _, note) = attio.calls
        assert (m1, p1, q1) == ("PUT", "/v2/objects/people/records", {"matching_attribute": "email_addresses"})
        assert auth == "Bearer test-attio-key"
        assert person["data"]["values"]["email_addresses"] == [{"email_address": "dana@example.com"}]
        assert person["data"]["values"]["name"][0] == {"first_name": "Dana", "last_name": "Rivers", "full_name": "Dana Rivers"}
        assert (m2, p2) == ("PUT", "/v2/lists/leads/entries")
        # No stage: the list's default applies to a new lead, and an existing contact's stage is never reset.
        assert entry["data"] == {"parent_record_id": "rec-1", "parent_object": "people", "entry_values": {}}
        assert (m3, p3) == ("POST", "/v2/notes") and "Rivers Farm" in note["data"]["content"]
        assert "Twenty stalls" in note["data"]["content"]
        assert await db[attio_leads.OUTBOX].count_documents({}) == 0
        assert sorted(await db.list_collection_names()) in ([], [attio_leads.OUTBOX])
    world(scenario)


def test_a_failed_post_is_held_only_for_retry_and_a_later_flush_sends_and_deletes_it(world):
    async def scenario(db, api, attio):
        attio.fail_on = "/notes"
        r = await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        assert r.json() == {"received": True}
        [held] = await db[attio_leads.OUTBOX].find({}).to_list(5)
        assert held["lead"]["email"] == "dana@example.com" and held["last_error"] == "note:503"
        assert set(held["lead"]) == {"name", "email", "phone", "barn_name", "role", "horse_count", "message"}
        attio.fail_on = None
        await db[attio_leads.OUTBOX].update_one({}, {"$set": {"next_attempt_at": datetime(2000, 1, 1, tzinfo=timezone.utc)}})
        assert await attio_leads.flush(db, force=True) == 1
        assert await db[attio_leads.OUTBOX].count_documents({}) == 0
    world(scenario)


def test_an_expired_or_exhausted_held_lead_is_dropped(world):
    async def scenario(db, api, attio):
        far, past = datetime(2099, 1, 1, tzinfo=timezone.utc), datetime(2000, 1, 1, tzinfo=timezone.utc)
        await db[attio_leads.OUTBOX].insert_many([
            {"_id": "old", "lead": {}, "attempts": 1, "next_attempt_at": far, "expires_at": past},
            {"_id": "tired", "lead": {}, "attempts": attio_leads.MAX_ATTEMPTS, "next_attempt_at": far, "expires_at": far}])
        await attio_leads.flush(db, force=True)
        assert await db[attio_leads.OUTBOX].count_documents({}) == 0
    world(scenario)


@pytest.mark.parametrize("change", [
    {"company_website": "http://spam.example"},           # honeypot filled
    {"form_token": None},                                 # replaced below with a brand-new token
    {"form_token": "1700000000.deadbeef"},                # forged
])
def test_bots_get_the_same_answer_and_nothing_is_posted_or_stored(world, change):
    async def scenario(db, api, attio):
        body = {**LEAD, "form_token": aged_token(), **change}
        if change.get("form_token", "x") is None:
            body["form_token"] = public_leads.form_token()   # posted the instant the page loaded
        r = await api.post("/api/public/leads", json=body)
        assert r.status_code == 200 and r.json() == {"received": True}
        assert attio.calls == [] and await db[attio_leads.OUTBOX].count_documents({}) == 0
    world(scenario)


def test_a_token_older_than_two_hours_is_refused_and_a_fresh_one_is_accepted():
    assert public_leads.token_ok(public_leads.form_token(time.time() - 3 * 3600)) is False
    assert public_leads.token_ok(public_leads.form_token(time.time() - 60)) is True


def test_consent_is_required_and_malformed_input_is_refused(world):
    async def scenario(db, api, attio):
        assert (await api.post("/api/public/leads", json={**LEAD, "consent": False, "form_token": aged_token()})).status_code == 422
        assert (await api.post("/api/public/leads", json={**LEAD, "email": "nope", "form_token": aged_token()})).status_code == 422
        assert (await api.post("/api/public/leads", json={**LEAD, "role": "admin", "form_token": aged_token()})).status_code == 422
        assert (await api.post("/api/public/leads", json={**LEAD, "extra": 1, "form_token": aged_token()})).status_code == 422
        assert attio.calls == []
    world(scenario)


def test_the_switch_off_disables_the_form_and_the_post(world, monkeypatch):
    monkeypatch.delenv("EXPERIENCE_FEATURES")

    async def scenario(db, api, attio):
        assert (await api.get("/api/public/lead-form")).json() == {"enabled": False}
        assert (await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})).status_code == 404
    world(scenario)


def test_the_form_offers_a_signed_token_and_the_roles(world):
    async def scenario(db, api, attio):
        body = (await api.get("/api/public/lead-form")).json()
        assert body["enabled"] is True and body["roles"] == list(public_leads.ROLES)
        assert public_leads.token_ok(body["form_token"], now=time.time() + 10)
    world(scenario)


def test_without_attio_configured_the_lead_waits_in_the_outbox(world, monkeypatch):
    monkeypatch.delenv("ATTIO_API_KEY")

    async def scenario(db, api, attio):
        await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        [held] = await db[attio_leads.OUTBOX].find({}).to_list(5)
        assert held["last_error"] == "not_configured" and attio.calls == []
    world(scenario)


def test_the_routes_are_rate_limited_and_the_assembled_app_serves_them_without_login(app):
    post = next(r for r in app.routes if getattr(r, "path", "") == "/api/public/leads")
    get = next(r for r in app.routes if getattr(r, "path", "") == "/api/public/lead-form")
    assert any(getattr(d, "dependency", None) is public_leads.lead_rate_limiter for d in post.dependencies)
    assert any(getattr(d, "dependency", None) is public_leads.form_rate_limiter for d in get.dependencies)


def _request(headers=None, host="10.0.0.1"):
    from starlette.requests import Request
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request({"type": "http", "headers": raw, "client": (host, 1234), "path": "/api/public/leads",
                    "method": "POST", "query_string": b"", "server": ("t", 80), "scheme": "http"})


def test_the_limit_keys_on_the_address_the_proxy_appended_not_one_the_client_chose():
    from fastapi import HTTPException
    assert public_leads.visitor_address(_request({"X-Forwarded-For": "6.6.6.6, 203.0.113.9"})) == "203.0.113.9"
    assert public_leads.visitor_address(_request()) == "10.0.0.1"
    limiter = public_leads.build_visitor_limiter("2/hour", enabled=True)

    async def hit(xff):
        await limiter(_request({"X-Forwarded-For": xff}))
    for spoof in ("1.1.1.1, 198.51.100.7", "2.2.2.2, 198.51.100.7"):
        asyncio.run(hit(spoof))  # a client-chosen prefix does not open a new bucket
    with pytest.raises(HTTPException) as caught:
        asyncio.run(hit("3.3.3.3, 198.51.100.7"))
    assert caught.value.status_code == 429
    asyncio.run(hit("198.51.100.8"))  # another visitor is unaffected


def test_the_limit_key_follows_the_shared_client_ip_rule(monkeypatch):
    from core.client_ip import STATE_KEY
    # What ClientIpMiddleware stored for the request wins over the headers.
    stored = _request({"X-Forwarded-For": "6.6.6.6, 203.0.113.9"})
    stored.scope.setdefault("state", {})[STATE_KEY] = "198.51.100.20"
    assert public_leads.visitor_address(stored) == "198.51.100.20"
    # A header whose trusted entry is not an address is one "unknown" bucket,
    # never the first entry and never the proxy's own socket address.
    for bad in ("6.6.6.6, not-an-ip", "6.6.6.6, "):
        assert public_leads.visitor_address(_request({"X-Forwarded-For": bad})) == "unknown"
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "2")
    assert public_leads.visitor_address(_request({"X-Forwarded-For": "6.6.6.6, 203.0.113.9, 10.1.1.1"})) == "203.0.113.9"
    assert public_leads.visitor_address(_request({"X-Forwarded-For": "203.0.113.9"})) == "unknown"


@pytest.mark.parametrize("headers", [None, {"X-Forwarded-For": "6.6.6.6, 203.0.113.9"}, {"X-Forwarded-For": "6.6.6.6, bad"},
                                     {"X-Forwarded-For": "[2001:db8::1]:443"}, {"X-Forwarded-For": "198.51.100.7:5678"}])
@pytest.mark.parametrize("hops", ["1", "2"])
def test_the_lead_form_key_is_always_the_shared_limiters_key(monkeypatch, headers, hops):
    from core.client_ip import client_ip
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", hops)
    request = _request(headers)
    assert public_leads.visitor_address(request) == (client_ip(request) or "unknown")


@pytest.mark.parametrize("token", ["1700000000.é", "²³.abc", "①.x", "abc", "", "9" * 40 + ".x"])
def test_a_malformed_token_is_ignored_never_an_error(world, token):
    async def scenario(db, api, attio):
        r = await api.post("/api/public/leads", json={**LEAD, "form_token": token})
        assert r.status_code == 200 and r.json() == {"received": True}
        assert attio.calls == []
    world(scenario)


def test_a_token_from_a_tab_left_open_is_answered_honestly(world):
    async def scenario(db, api, attio):
        r = await api.post("/api/public/leads", json={**LEAD, "form_token": public_leads.form_token(time.time() - 3 * 3600)})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "form_expired"
        assert attio.calls == [] and await db[attio_leads.OUTBOX].count_documents({}) == 0
    world(scenario)


def test_an_unexpected_attio_answer_is_held_and_never_raises(world):
    async def scenario(db, api, attio):
        attio.handler = lambda request: httpx.Response(200, content=b"<html>proxy</html>")
        r = await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        assert r.json() == {"received": True}
        [held] = await db[attio_leads.OUTBOX].find({}).to_list(5)
        assert held["last_error"] == "person:bad_body"
        assert "test-attio-key" not in json.dumps(held, default=str)
    world(scenario)


def test_a_blank_name_is_refused_and_a_one_word_name_sends_no_empty_last_name(world):
    async def scenario(db, api, attio):
        assert (await api.post("/api/public/leads", json={**LEAD, "name": "   ", "form_token": aged_token()})).status_code == 422
        await api.post("/api/public/leads", json={**LEAD, "name": "Cher", "form_token": aged_token()})
        name = attio.calls[0][4]["data"]["values"]["name"][0]
        assert name == {"first_name": "Cher", "full_name": "Cher"}
    world(scenario)


def test_held_leads_expire_by_a_ttl_index_and_the_outbox_is_capped(world, monkeypatch):
    async def scenario(db, api, attio):
        monkeypatch.setattr(attio_leads, "OUTBOX_CAP", 1)
        attio.fail_on = "/objects"
        assert (await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})).status_code == 200
        indexes = await db[attio_leads.OUTBOX].index_information()
        assert any(i.get("expireAfterSeconds") == 0 and i["key"] == [("expires_at", 1)] for i in indexes.values())
        [held] = await db[attio_leads.OUTBOX].find({}).to_list(5)
        assert isinstance(held["expires_at"], datetime)
        # The outbox is full: the visitor is told to try later instead of a false "received".
        r = await api.post("/api/public/leads", json={**LEAD, "email": "other@example.com", "form_token": aged_token()})
        assert r.status_code == 503
    world(scenario)


def test_sentry_drops_local_variables_from_these_modules():
    from core import monitoring
    assert {"core.attio_leads", "routes.public_leads"} <= set(monitoring._NO_LOCALS_MODULES)
