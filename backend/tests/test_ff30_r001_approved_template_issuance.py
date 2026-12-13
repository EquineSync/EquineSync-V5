"""FF-30-R001 PR A (COMMS_FEATURES=approved_template_issuance; #1701 item 17, switched per the lead's Q35 ruling): an
agreement is issued only from an approved template. Nothing approves a template yet (Q11's accession writer is PR 2), so
with the switch on, creating a request, sending it, and the older sandbox-envelope route each refuse
approval_profile_needed, naming the dependency, before anything is written. The template list gives each template its
approval state. Switched off, everything is as before.

Real Mongo through the real routes; DocuSign's HTTP calls are faked as test_docusign_sending.py fakes them.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core import agreement_texts as texts
from core.document_workflows import build_template_contract
from core.mongo import mongo_client_kwargs
from test_docusign_sending import AGREEMENT, BARN, MANAGER, ds, minor_setup, request_row, user  # noqa: F401

ISSUING = "docusign_send,approved_template_issuance"
WAITS = "Issuing waits on template approval, which isn't set up: who approves an agreement template is still being decided."
CREATE_REFUSED = {"code": "approval_profile_needed", "dependency": "template_approval_policy",
                  "message": "This template isn't approved for issuing yet, so no request was created. " + WAITS}
SEND_REFUSED = {"code": "approval_profile_needed", "dependency": "template_approval_policy",
                "message": "This agreement's template isn't approved for issuing yet, so it wasn't sent. " + WAITS}
NOT_APPROVED = {"state": "approval_profile_needed", "message": "Not approved for issuing: template approval isn't set up yet."}
NEW_REQUEST = {"template_id": "tpl-1", "subject_user_id": "owner"}


@pytest.fixture
def run(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def go(scenario):
        async def main():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_ff30_r001_test_" + uuid.uuid4().hex]
            texts._indexed.discard(db.name)
            try:
                await texts.ensure_indexes(db)
                await db.users.insert_many([dict(MANAGER, account_status="active"),
                                            user("owner", minor_status="adult", birthdate="1985-01-01"),
                                            user("mom"), user("dad"), user("teen")])
                await db.document_templates.insert_one({
                    **build_template_contract("boarding_facility_services_agreement", template_id="tpl-1", barn_id=BARN,
                                              provider_template_id="p-1", status="active"),
                    "display_name": "Boarding agreement", "created_at": "2026-12-01T00:00:00Z"})
                await texts.add_version(db, template=await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0}),
                                        text=AGREEMENT, created_by="mgr", expected_latest_version=0)
                from routes.document_signatures import build_router
                from routes.docusign_sending import build_router as build_sending
                app = FastAPI()
                app.state.quick_add_db = db
                app.include_router(build_router(get_current_user=lambda: MANAGER, db=db, include_webhook=False), prefix="/api")
                app.include_router(build_sending(db=db, get_current_user=lambda: MANAGER), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(main())
    return go


def create(api):
    return api.post("/api/document-signatures/requests", headers={"X-Editor-Request-ID": "request-0001"}, json=NEW_REQUEST)


def send(api):
    return api.post("/api/document-signatures/requests/req-1/docusign-send", json={})


@pytest.fixture
def sandbox(monkeypatch):
    import routes.document_signatures as routes
    made = []

    def fake(**kwargs):
        made.append(kwargs)
        return {"provider_envelope_id": "env-sandbox", "provider_status": "created"}
    monkeypatch.setattr(routes, "create_docusign_sandbox_envelope", fake)
    return made


def sandbox_envelope(api):
    return api.post("/api/document-signatures/requests/req-1/sandbox-envelope")


def test_switched_on_creating_a_request_is_refused_before_anything_is_written(run, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        r = await create(api)
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == CREATE_REFUSED
        # A clean refusal: the quick-add claim is released, so the sheet keeps its input and may try again.
        assert r.json().get("code") == "quick_add_rejected"
        assert await db.quick_add_command_receipts.count_documents({}) == 0
        assert await db.document_requests.count_documents({}) == 0
        assert await db.audit_log.count_documents({}) == 0
    run(scenario)


def test_switched_on_sending_is_refused_and_nothing_is_sent(run, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        r = await send(api)
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == SEND_REFUSED
        assert ds.created == [] and ds.lookups == []
        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert row == request_row()
    run(scenario)


def test_switched_on_a_minors_agreement_sends_no_guardian_copy(run, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        await minor_setup(db)
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"] == SEND_REFUSED, r.text
        assert ds.created == []
        assert await db.document_requests.count_documents({}) == 1      # no guardian copy was made
    run(scenario)


def test_switched_on_the_sandbox_envelope_route_is_refused(run, ds, sandbox, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        r = await sandbox_envelope(api)
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == SEND_REFUSED
        assert sandbox == []
        assert await db.document_requests.find_one({"id": "req-1"}, {"_id": 0}) == request_row()
    run(scenario)


def test_switched_on_the_template_list_says_each_template_needs_an_approval_profile(run, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        listed = (await api.get("/api/document-signatures/templates")).json()["templates"]
        assert [t["approval"] for t in listed] == [NOT_APPROVED]
    run(scenario)


def test_switched_off_creating_sending_and_the_list_are_as_before(run, ds, sandbox):  # noqa: F811
    async def scenario(db, api):
        made = await create(api)
        assert made.status_code == 200, made.text
        assert await db.document_requests.count_documents({}) == 1
        await db.document_requests.insert_one(request_row())
        sent = await send(api)
        assert sent.status_code == 200, sent.text
        assert len(ds.created) == 1
        listed = (await api.get("/api/document-signatures/templates")).json()["templates"]
        assert "approval" not in listed[0]
    run(scenario)


def test_switched_off_the_sandbox_envelope_route_is_as_before(run, ds, sandbox):  # noqa: F811
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        r = await sandbox_envelope(api)
        assert r.status_code == 200, r.text
        assert len(sandbox) == 1
    run(scenario)
