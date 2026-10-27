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
        assert entry["data"] == {"parent_record_id": "rec-1", "parent_object": "people", "entry_values": {"stage": "Lead"}}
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
        await db[attio_leads.OUTBOX].update_one({}, {"$set": {"next_attempt_at": "2000-01-01T00:00:00+00:00"}})
        assert await attio_leads.flush(db) == 1
        assert await db[attio_leads.OUTBOX].count_documents({}) == 0
    world(scenario)


def test_an_expired_or_exhausted_held_lead_is_dropped(world):
    async def scenario(db, api, attio):
        await db[attio_leads.OUTBOX].insert_many([
            {"_id": "old", "lead": {}, "attempts": 1, "next_attempt_at": "2099-01-01", "expires_at": "2000-01-01"},
            {"_id": "tired", "lead": {}, "attempts": attio_leads.MAX_ATTEMPTS, "next_attempt_at": "2099-01-01",
             "expires_at": "2099-01-01"}])
        await attio_leads.flush(db)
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


def test_the_post_is_rate_limited_and_the_assembled_app_serves_it_without_login(app):
    route = next(r for r in app.routes if getattr(r, "path", "") == "/api/public/leads")
    assert any(getattr(d, "dependency", None) is public_leads.lead_rate_limiter for d in route.dependencies)
    limiter = public_leads.build_rate_limiter("2/hour", enabled=True)

    class Req:
        client = type("C", (), {"host": "203.0.113.9"})()
        url = type("U", (), {"path": "/api/public/leads"})()

    async def hit():
        await limiter(Req())
    asyncio.run(hit())
    asyncio.run(hit())
    with pytest.raises(Exception):
        asyncio.run(hit())
