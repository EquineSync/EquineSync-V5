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
    """Keeps what it is sent, so a test can count what a retry left behind.

    ``fail_on`` refuses a path before anything is stored. ``lose_answer_on`` stores it and then answers 503,
    as when the connection drops after Attio did the work; it is (method, end of path)."""

    def __init__(self, fail_on=None):
        self.calls, self.fail_on, self.lose_answer_on = [], fail_on, None
        self.companies, self.notes, self.entries = {}, [], []
        self.person_company, self.domain_company = None, None
        self.emails, self.name = [], None

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        path, method = request.url.path, request.method
        self.calls.append((method, path, dict(request.url.params), request.headers.get("authorization"), body))
        if self.fail_on and self.fail_on in path:
            return httpx.Response(503, json={"message": "unavailable"})
        answer = self._answer(method, path, request.url.params, body.get("data") or {})
        if self.lose_answer_on and method == self.lose_answer_on[0] and path.endswith(self.lose_answer_on[1]):
            return httpx.Response(503, json={"message": "unavailable"})
        return answer

    def _answer(self, method, path, params, data):
        if (method, path) == ("PUT", "/v2/objects/people/records"):
            sent = [e["email_address"] for e in data["values"]["email_addresses"]]
            keep = self.emails if params.get("multiselect_values", "replace") == "add" else []
            self.emails = keep + [e for e in sent if e not in keep]
            if "name" in data["values"]:
                self.name = data["values"]["name"]
            self.person_company = self.person_company or self.domain_company     # Attio's own link, by domain
            return httpx.Response(200, json={"data": {"id": {"record_id": "rec-1"}}})
        if (method, path) == ("GET", "/v2/objects/people/records/rec-1"):
            # An ended link stays in Attio's answer with the time it ended.
            links = [{"target_object": "companies", "target_record_id": "co-former", "active_until": "2026-01-01T00:00:00Z"}]
            if self.person_company:
                links.append({"target_object": "companies", "target_record_id": self.person_company, "active_until": None})
            names = [{"full_name": "Former Name", "active_until": "2026-01-01T00:00:00Z"}]
            if self.name:
                names.append({"full_name": str(self.name), "active_until": None})
            return httpx.Response(200, json={"data": {"id": {"record_id": "rec-1"},
                                                      "values": {"company": links, "name": names}}})
        if (method, path) == ("PATCH", "/v2/objects/people/records/rec-1"):
            name = data["values"]["name"]
            if not isinstance(name, str) and set(name[0]) != {"first_name", "last_name", "full_name"}:
                return httpx.Response(400, json={"message": "all three name properties must be set"})
            self.name = name
            return httpx.Response(200, json={"data": {}})
        if (method, path) == ("POST", "/v2/objects/companies/records"):
            company = f"co-{len(self.companies) + 1}"
            self.companies[company] = data["values"]
            if data["values"].get("team") == [{"target_object": "people", "target_record_id": "rec-1"}]:
                self.person_company = company
            return httpx.Response(200, json={"data": {"id": {"record_id": company}}})
        if (method, path) == ("POST", "/v2/notes"):
            self.notes.append(data)
            return httpx.Response(200, json={"data": {}})
        if (method, path) == ("GET", "/v2/notes"):
            at, size = int(params["offset"]), int(params["limit"])
            if size > 50:
                return httpx.Response(400, json={"message": "limit is 50 at most"})
            mine = [n for n in self.notes if n["parent_record_id"] == params["parent_record_id"]]
            return httpx.Response(200, json={"data": [{"content_plaintext": n["content"]} for n in mine[at:at + size]]})
        if (method, path) == ("PUT", "/v2/lists/leads/entries"):
            if data["parent_object"] != "companies":
                return httpx.Response(400, json={"message": "wrong parent object"})
            if data["parent_record_id"] not in self.entries:
                self.entries.append(data["parent_record_id"])
            return httpx.Response(200, json={"data": {}})
        return httpx.Response(404, json={"message": f"no fake for {method} {path}"})


async def make_due(db):
    await db[attio_leads.OUTBOX].update_one({}, {"$set": {"next_attempt_at": datetime(2000, 1, 1, tzinfo=timezone.utc)}})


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


def test_a_lead_with_a_barn_becomes_a_person_a_note_and_a_linked_company_on_the_list(world):
    async def scenario(db, api, attio):
        r = await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        assert r.status_code == 200 and r.json() == {"received": True}
        assert [(m, p) for m, p, *_ in attio.calls] == [
            ("PUT", "/v2/objects/people/records"), ("POST", "/v2/notes"), ("GET", "/v2/objects/people/records/rec-1"),
            ("PATCH", "/v2/objects/people/records/rec-1"),
            ("POST", "/v2/objects/companies/records"), ("PUT", "/v2/lists/leads/entries")]
        assert {auth for _, _, _, auth, _ in attio.calls} == {"Bearer test-attio-key"}
        assert attio.calls[0][2]["matching_attribute"] == "email_addresses"
        assert attio.emails == ["dana@example.com"]
        assert attio.name == [{"first_name": "Dana", "last_name": "Rivers", "full_name": "Dana Rivers"}]
        [note] = attio.notes
        assert (note["parent_object"], note["parent_record_id"]) == ("people", "rec-1")
        assert "Rivers Farm" in note["content"] and "Twenty stalls" in note["content"]
        assert attio.companies == {"co-1": {"name": [{"value": "Rivers Farm"}],
                                            "team": [{"target_object": "people", "target_record_id": "rec-1"}]}}
        # No stage: the list's default applies to a new company, and a stage set by hand is never reset.
        assert attio.calls[5][4]["data"] == {"parent_record_id": "co-1", "parent_object": "companies", "entry_values": {}}
        assert await db[attio_leads.OUTBOX].count_documents({}) == 0
        assert sorted(await db.list_collection_names()) in ([], [attio_leads.OUTBOX])
    world(scenario)


@pytest.mark.parametrize("barn", [None, "   "])
def test_a_lead_without_a_barn_is_a_person_and_a_note_only(world, barn):
    async def scenario(db, api, attio):
        await api.post("/api/public/leads", json={**LEAD, "barn_name": barn, "form_token": aged_token()})
        assert len(attio.notes) == 1 and attio.name
        assert not any("companies" in path or "lists" in path for _, path, *_ in attio.calls)
        assert await db[attio_leads.OUTBOX].count_documents({}) == 0
    world(scenario)


def test_a_person_who_has_a_company_keeps_it_and_no_company_is_looked_up_by_name(world):
    async def scenario(db, api, attio):
        attio.person_company = "co-theirs"
        await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        assert attio.companies == {} and attio.entries == ["co-theirs"]
        assert not any("query" in path or "matching_attribute" in params
                       for _, path, params, _, _ in attio.calls if "companies" in path)
    world(scenario)


def test_a_contact_attio_already_has_keeps_their_name_addresses_and_company(world):
    """Anyone can type a known contact's address, so the form only fills what is blank."""
    async def scenario(db, api, attio):
        attio.emails, attio.name = ["dana@rivers.example", "dana@example.com"], "Dana Rivers-Holt"
        attio.person_company = "co-theirs"
        await api.post("/api/public/leads", json={**LEAD, "name": "Someone Else", "form_token": aged_token()})
        assert attio.emails == ["dana@rivers.example", "dana@example.com"] and attio.name == "Dana Rivers-Holt"
        assert attio.person_company == "co-theirs" and attio.companies == {} and attio.entries == ["co-theirs"]
        assert not any(method == "PATCH" for method, *_ in attio.calls)
        content = attio.notes[0]["content"]        # what was typed is still there to read, and says what it is
        assert content.startswith("These details were typed on the website and have not been verified.")
        assert "Name: Someone Else" in content
    world(scenario)


def test_a_company_attio_links_from_the_address_is_used_and_no_second_one_is_made(world):
    async def scenario(db, api, attio):
        attio.domain_company = "co-by-domain"         # linked while the person is being saved, not before
        await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        assert attio.companies == {} and attio.entries == ["co-by-domain"]
    world(scenario)


def test_a_name_attio_refuses_keeps_nothing_else_back_and_the_retry_sets_it(world):
    async def scenario(db, api, attio):
        attio.lose_answer_on = ("PATCH", "/rec-1")
        await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        [held] = await db[attio_leads.OUTBOX].find({}).to_list(5)
        assert held["last_error"] == "name:503" and "name_settled" not in held["progress"]
        assert len(attio.notes) == 1 and attio.entries == ["co-1"]
        attio.lose_answer_on, attio.name = None, None          # this time it was never stored
        await make_due(db)
        assert await attio_leads.flush(db, force=True) == 1
        assert attio.name[0]["full_name"] == "Dana Rivers" and len(attio.notes) == 1 and attio.entries == ["co-1"]
    world(scenario)


@pytest.mark.parametrize("gone, forgotten, kept", [
    (("POST", "/v2/notes"), "person_id", set()),
    (("PUT", "/v2/lists/leads/entries"), "company_id", {"person_id", "note_posted", "name_settled"})])
def test_a_saved_record_that_is_gone_from_attio_is_not_asked_for_again(world, gone, forgotten, kept):
    async def scenario(db, api, attio):
        normal = attio.handler
        attio.handler = lambda request: (httpx.Response(404, json={}) if (request.method, request.url.path) == gone
                                         else normal(request))
        await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        [held] = await db[attio_leads.OUTBOX].find({}).to_list(5)
        assert forgotten not in held["progress"] and set(held["progress"]) == kept | {"ref"}
        attio.handler = normal
        await make_due(db)
        assert await attio_leads.flush(db, force=True) == 1
        assert len(attio.notes) == 1 and attio.entries == ["co-1"]
    world(scenario)


def test_two_flushes_at_once_send_a_held_lead_once(world):
    async def scenario(db, api, attio):
        attio.fail_on = "/objects"
        await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        attio.fail_on = None
        await make_due(db)
        sent = await asyncio.gather(*[attio_leads.flush(db, force=True) for _ in range(4)])
        assert sum(sent) == 1 and len(attio.notes) == 1 and len(attio.companies) == 1
    world(scenario)


def test_an_attempt_that_dies_half_way_leaves_the_notes_reference_behind(world, monkeypatch):
    async def scenario(db, api, attio):
        lead = {"name": "Dana Rivers", "email": "dana@example.com", "barn_name": "Rivers Farm", "role": "other"}
        past, far = datetime(2000, 1, 1, tzinfo=timezone.utc), datetime(2099, 1, 1, tzinfo=timezone.utc)
        await db[attio_leads.OUTBOX].insert_one({"_id": "older", "lead": lead, "attempts": 1, "expires_at": far,
                                                 "next_attempt_at": past, "created_at": past})
        real = attio_leads.post_lead

        async def dies_after(lead, **kw):
            await real(lead, **kw)
            raise asyncio.CancelledError          # the process stops before the row is deleted
        monkeypatch.setattr(attio_leads, "post_lead", dies_after)
        with pytest.raises(asyncio.CancelledError):
            await attio_leads.flush(db, force=True)
        monkeypatch.setattr(attio_leads, "post_lead", real)
        await make_due(db)
        assert await attio_leads.flush(db, force=True) == 1
        assert len(attio.notes) == 1 and len(attio.companies) == 1
    world(scenario)


def test_a_slow_attio_does_not_keep_the_visitor_waiting(world, monkeypatch):
    monkeypatch.setattr(public_leads, "POST_DEADLINE_SECONDS", 0.3)

    async def scenario(db, api, attio):
        real = attio_leads._call

        async def slow_list(http, method, step, url, **kw):
            if step == "list_entry":
                await asyncio.sleep(5)
            return await real(http, method, step, url, **kw)
        monkeypatch.setattr(attio_leads, "_call", slow_list)
        began = time.monotonic()
        r = await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        assert r.json() == {"received": True} and time.monotonic() - began < 4
        [held] = await db[attio_leads.OUTBOX].find({}).to_list(5)
        assert held["last_error"] == "deadline"
        assert held["progress"]["note_posted"] is True and held["progress"]["company_id"] == "co-1"
    world(scenario)


def test_a_lead_whose_note_is_in_attio_is_never_asked_for_again(world, monkeypatch, caplog):
    async def scenario(db, api, attio):
        monkeypatch.setattr(attio_leads, "OUTBOX_CAP", 0)            # nothing can be held
        attio.fail_on = "/lists/"
        with caplog.at_level("WARNING"):
            r = await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        assert r.status_code == 200 and r.json() == {"received": True} and len(attio.notes) == 1
        assert "could not be held" in caplog.text and "dana" not in caplog.text.lower()
    world(scenario)


def test_the_tries_are_spread_over_more_than_two_days_and_end_before_the_row_expires(world):
    async def scenario(db, api, attio):
        attio.fail_on = "/objects"
        await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        waited = 0.0
        for _ in range(attio_leads.MAX_ATTEMPTS - 1):
            await make_due(db)
            before = datetime.now(timezone.utc)
            assert await attio_leads.flush(db, force=True) == 0
            [held] = await db[attio_leads.OUTBOX].find({}).to_list(5)
            waited += (held["next_attempt_at"].replace(tzinfo=timezone.utc) - before).total_seconds() / 86400
        assert held["attempts"] == attio_leads.MAX_ATTEMPTS
        assert 2 < waited < attio_leads.OUTBOX_KEEP_DAYS
    world(scenario)


def test_a_list_that_refuses_the_lead_does_not_lose_the_note_and_a_retry_does_not_repeat_it(world):
    async def scenario(db, api, attio):
        attio.fail_on = "/lists/"
        r = await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        assert r.json() == {"received": True} and len(attio.notes) == 1
        [held] = await db[attio_leads.OUTBOX].find({}).to_list(5)
        assert held["last_error"] == "list_entry:503"
        assert {k: v for k, v in held["progress"].items() if k != "ref"} == {
            "person_id": "rec-1", "note_posted": True, "name_settled": True, "company_id": "co-1"}
        await make_due(db)
        assert await attio_leads.flush(db, force=True) == 0        # still refused
        attio.fail_on, before = None, len(attio.calls)
        await make_due(db)
        assert await attio_leads.flush(db, force=True) == 1
        assert [(m, p) for m, p, *_ in attio.calls[before:]] == [("PUT", "/v2/lists/leads/entries")]
        assert len(attio.notes) == 1 and len(attio.companies) == 1 and attio.entries == ["co-1"]
        assert await db[attio_leads.OUTBOX].count_documents({}) == 0
    world(scenario)


@pytest.mark.parametrize("lost", [("POST", "/notes"), ("POST", "/companies/records"), ("PUT", "/entries")])
def test_a_step_whose_answer_was_lost_is_not_done_twice(world, lost):
    async def scenario(db, api, attio):
        attio.lose_answer_on = lost
        await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        assert await db[attio_leads.OUTBOX].count_documents({}) == 1
        attio.lose_answer_on = None
        await make_due(db)
        assert await attio_leads.flush(db, force=True) == 1
        assert len(attio.notes) == 1 and list(attio.companies) == ["co-1"] and attio.entries == ["co-1"]
    world(scenario)


def test_a_retry_saves_the_steps_it_finished(world):
    async def scenario(db, api, attio):
        attio.fail_on = "/notes"
        await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        attio.fail_on = "/lists/"
        await make_due(db)
        assert await attio_leads.flush(db, force=True) == 0
        [held] = await db[attio_leads.OUTBOX].find({}).to_list(5)
        assert held["progress"]["note_posted"] is True and held["progress"]["company_id"] == "co-1"
    world(scenario)


def test_the_note_is_found_past_the_first_page_and_another_leads_note_is_not_taken_for_it(world):
    async def scenario(db, api, attio):
        other = {"parent_object": "people", "parent_record_id": "rec-1", "content": "Reference: 000000000000"}
        attio.notes = [dict(other) for _ in range(attio_leads.NOTE_PAGE)]
        attio.lose_answer_on = ("POST", "/notes")
        await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        assert len(attio.notes) == attio_leads.NOTE_PAGE + 1
        attio.lose_answer_on = None
        await make_due(db)
        assert await attio_leads.flush(db, force=True) == 1
        assert len(attio.notes) == attio_leads.NOTE_PAGE + 1       # found on the second page
        attio.fail_on = "/notes"                                   # this one was never stored
        await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        attio.fail_on = None
        await make_due(db)
        assert await attio_leads.flush(db, force=True) == 1
        assert len(attio.notes) == attio_leads.NOTE_PAGE + 2
    world(scenario)


@pytest.mark.parametrize("answer", [httpx.Response(503, json={}), httpx.Response(200, json={"data": None})])
def test_a_retry_that_cannot_read_the_notes_waits_and_does_not_post(world, answer):
    async def scenario(db, api, attio):
        attio.lose_answer_on = ("POST", "/notes")
        await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        attio.lose_answer_on, normal = None, attio.handler
        attio.handler = lambda request: (httpx.Response(answer.status_code, content=answer.content)
                                         if (request.method, request.url.path) == ("GET", "/v2/notes") else normal(request))
        await make_due(db)
        assert await attio_leads.flush(db, force=True) == 0
        assert len(attio.notes) == 1
        [held] = await db[attio_leads.OUTBOX].find({}).to_list(5)
        assert held["last_error"].startswith("note_lookup:")
    world(scenario)


def test_a_lead_held_before_progress_was_kept_is_still_sent(world):
    async def scenario(db, api, attio):
        lead = {"name": "Dana Rivers", "email": "dana@example.com", "phone": None, "barn_name": "Rivers Farm",
                "role": "other", "horse_count": None, "message": None}
        far = datetime(2099, 1, 1, tzinfo=timezone.utc)
        await db[attio_leads.OUTBOX].insert_one({"_id": "older", "lead": lead, "attempts": 1, "expires_at": far,
                                                 "next_attempt_at": datetime(2000, 1, 1, tzinfo=timezone.utc),
                                                 "created_at": datetime(2000, 1, 1, tzinfo=timezone.utc)})
        assert await attio_leads.flush(db, force=True) == 1
        assert len(attio.notes) == 1 and attio.entries == ["co-1"]
    world(scenario)


def test_a_failed_post_is_held_only_for_retry_and_a_later_flush_sends_and_deletes_it(world):
    async def scenario(db, api, attio):
        attio.fail_on = "/notes"
        r = await api.post("/api/public/leads", json={**LEAD, "form_token": aged_token()})
        assert r.json() == {"received": True}
        [held] = await db[attio_leads.OUTBOX].find({}).to_list(5)
        assert held["lead"]["email"] == "dana@example.com" and held["last_error"] == "note:503"
        assert set(held["lead"]) == {"name", "email", "phone", "barn_name", "role", "horse_count", "message",
                                     "consent_version", "consent_at", "source_page"}
        attio.fail_on = None
        await make_due(db)
        assert await attio_leads.flush(db, force=True) == 1
        assert await db[attio_leads.OUTBOX].count_documents({}) == 0
    world(scenario)


def test_an_expired_or_exhausted_held_lead_is_dropped_and_the_log_gives_only_a_count(world, caplog):
    async def scenario(db, api, attio):
        far, past = datetime(2099, 1, 1, tzinfo=timezone.utc), datetime(2000, 1, 1, tzinfo=timezone.utc)
        await db[attio_leads.OUTBOX].insert_many([
            {"_id": "old", "lead": {"email": "dana@example.com"}, "attempts": 1, "next_attempt_at": far, "expires_at": past},
            {"_id": "tired", "lead": {}, "attempts": attio_leads.MAX_ATTEMPTS, "next_attempt_at": past, "expires_at": far},
            {"_id": "on-its-last-try", "lead": {}, "attempts": attio_leads.MAX_ATTEMPTS, "next_attempt_at": far,
             "expires_at": far}])
        with caplog.at_level("WARNING", logger=attio_leads.logger.name):
            await attio_leads.flush(db, force=True)
        assert [r["_id"] async for r in db[attio_leads.OUTBOX].find({})] == ["on-its-last-try"]
        assert "2 held website lead(s) dropped" in caplog.text and "dana" not in caplog.text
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


def test_a_blank_name_is_refused_and_a_one_word_name_goes_as_text(world):
    async def scenario(db, api, attio):
        assert (await api.post("/api/public/leads", json={**LEAD, "name": "   ", "form_token": aged_token()})).status_code == 422
        await api.post("/api/public/leads", json={**LEAD, "name": "Cher", "form_token": aged_token()})
        assert attio.name == "Cher"      # the object form needs a last name; text is read as a first name
        assert [attio_leads._name(n) for n in ("Dana,Rivers", "Cher,", ",")] == ["Dana Rivers", "Cher", None]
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


@pytest.mark.parametrize("path", ["/api/public/leads", "/api/public/lead-form"])
def test_sentry_gets_nothing_a_visitor_typed(path):
    from core import monitoring
    typed = {"name": "Dana Rivers", "email": "dana@example.com", "message": "Twenty stalls"}
    frames = [{"module": m, "vars": {"doc": dict(typed)}} for m in ("fastapi.routing", "pymongo.pool", "core.attio_leads")]
    error = {"request": {"url": f"https://api.example{path}", "data": dict(typed)},
             "exception": {"values": [{"stacktrace": {"frames": frames}}]}}
    trace = {"type": "transaction", "transaction": path,
             "request": {"url": f"https://api.example{path}", "data": dict(typed)}}
    for sent in (monitoring._before_send(error, {}), monitoring._before_send_transaction(trace, {})):
        assert sent["request"]["data"] == "[Filtered]"
        assert not any(value in repr(sent) for value in typed.values())
