"""A barn owner runs Documents as a manager does (FD-2026-10-02-43, lead 4 Nov 2026).

Real routes and real MongoDB. The page's document reads are here because one refusal among them blanks all three lists, and
so are its creates, which pass the private-draft check as well as the route's own: a role the route admits still gets a dead
sheet if that check refuses it.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from core import agreement_explanations, barn_scope, input_recovery
from core.mongo import mongo_client_kwargs
from core.permissions import require_permission

BARN = "barn"
DOCUMENT_TYPE = "boarding_facility_services_agreement"


def who(role):
    return {"id": "person-1", "role": role, "barn_id": BARN}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send")

    def run(scenario, role):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_barn_owner_docs_test_" + uuid.uuid4().hex]
            try:
                from routes.document_signatures import build_router
                from routes.docusign_sending import build_router as build_sending
                app = FastAPI()
                app.state.quick_add_db = db
                app.include_router(build_router(get_current_user=lambda: who(role), db=db, include_webhook=False), prefix="/api")
                app.include_router(build_sending(db=db, get_current_user=lambda: who(role)), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


def test_there_is_one_list_of_who_manages_documents():
    from core import docusign_envelopes
    from routes import agreement_texts, docusign_sending, document_signatures, paperwork_review
    assert docusign_envelopes.FACILITY_COUNTERSIGNER_ROLES is barn_scope.BARN_MANAGEMENT_ROLES
    assert document_signatures.DOCUMENT_MANAGER_ROLES is barn_scope.BARN_MANAGEMENT_ROLES
    assert docusign_sending.DOCUMENT_MANAGER_ROLES is barn_scope.BARN_MANAGEMENT_ROLES
    assert agreement_texts.DOCUMENT_MANAGER_ROLES is barn_scope.BARN_MANAGEMENT_ROLES
    assert paperwork_review.DOCUMENT_MANAGER_ROLES is barn_scope.BARN_MANAGEMENT_ROLES
    assert agreement_explanations.MANAGERS is barn_scope.BARN_MANAGEMENT_ROLES


@pytest.mark.parametrize("role", ["admin", "barn_owner", "barn_manager"])
def test_management_gets_every_read_the_page_makes(on_mongo, role):
    async def scenario(db, api):
        for path in ("document-types", "templates", "requests", "providers", "docusign-send/mode"):
            response = await api.get(f"/api/document-signatures/{path}")
            assert response.status_code == 200, (path, response.text)
    on_mongo(scenario, role)


ADD_SHEETS = ("quick_add_forms_signatures", "quick_add_document_template", "quick_add_document_request")


@pytest.mark.parametrize("role", ["admin", "barn_owner", "barn_manager"])
def test_management_can_open_and_send_every_add_sheet_on_the_page(on_mongo, role):
    async def scenario(db, api):
        for adapter in ADD_SHEETS:
            await input_recovery.authorize(db, who(role), {"adapter": adapter})
        made = await api.post("/api/document-signatures/templates", headers={"X-Editor-Request-ID": "template-0001"},
                              json={"document_type": DOCUMENT_TYPE})
        assert made.status_code in (200, 201), made.text
        assert await db.document_templates.count_documents({}) == 1
    on_mongo(scenario, role)


@pytest.mark.parametrize("role", ["horse_owner", "parent", "rider"])
def test_nobody_outside_opens_those_sheets(on_mongo, role):
    async def scenario(db, api):
        for adapter in ADD_SHEETS:
            with pytest.raises(HTTPException):
                await input_recovery.authorize(db, who(role), {"adapter": adapter})
    on_mongo(scenario, role)


@pytest.mark.parametrize("role", ["trainer", "groom", "working_student", "horse_owner", "parent", "rider"])
def test_nobody_else_comes_in_with_them(on_mongo, role):
    async def scenario(db, api):
        for path in ("templates", "requests", "docusign-send/mode"):
            assert (await api.get(f"/api/document-signatures/{path}")).status_code == 403, path
    on_mongo(scenario, role)


@pytest.mark.parametrize("role", ["trainer", "horse_owner", "parent"])
def test_who_could_read_document_types_still_can(on_mongo, role):
    async def scenario(db, api):
        assert (await api.get("/api/document-signatures/document-types")).status_code == 200
    on_mongo(scenario, role)


def test_docusign_stays_behind_its_own_switch(on_mongo, monkeypatch):
    async def scenario(db, api):
        monkeypatch.setenv("COMMS_FEATURES", "")
        assert (await api.get("/api/document-signatures/docusign-send/mode")).status_code == 404
    on_mongo(scenario, "barn_owner")


def test_the_compliance_export_of_forms_follows_them():
    from core import report_exports
    sources = {source.key: source.read_capability for source in report_exports.FAMILIES["compliance"].sources}
    assert sources["document_requests"] == sources["digital_forms"] == "document_forms:read"


def test_the_forms_records_open_to_a_barn_owner_and_communication_stays_as_it_was():
    from routes.backlog import MODULES, _require_module_permission
    module = MODULES["forms-signatures"]
    for action in ("read", "write"):
        _require_module_permission(who("barn_owner"), module, action)
    for capability in ("communication:read", "communication:write"):
        with pytest.raises(HTTPException):
            require_permission(who("barn_owner"), capability)
    with pytest.raises(HTTPException):
        _require_module_permission(who("rider"), module, "write")
