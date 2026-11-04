"""A barn owner runs Documents as a manager does (FD-2026-10-02-43, lead 4 Nov 2026).

Real routes and real MongoDB. Each read the Documents page makes is here, because one refusal among them blanks the page.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from core import agreement_explanations, barn_scope
from core.mongo import mongo_client_kwargs
from core.permissions import require_permission

BARN = "barn"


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
    from routes import agreement_texts, docusign_sending, document_signatures, paperwork_review
    assert document_signatures.DOCUMENT_MANAGER_ROLES is barn_scope.BARN_MANAGEMENT_ROLES
    assert docusign_sending.DOCUMENT_MANAGER_ROLES is barn_scope.BARN_MANAGEMENT_ROLES
    assert agreement_texts.DOCUMENT_MANAGER_ROLES is barn_scope.BARN_MANAGEMENT_ROLES
    assert paperwork_review.DOCUMENT_MANAGER_ROLES is barn_scope.BARN_MANAGEMENT_ROLES
    assert agreement_explanations.MANAGERS is barn_scope.BARN_MANAGEMENT_ROLES


@pytest.mark.parametrize("role", ["admin", "barn_owner", "barn_manager"])
def test_management_gets_every_read_the_page_makes(on_mongo, role):
    async def scenario(db, api):
        for path in ("document-types", "templates", "requests", "docusign-send/mode"):
            response = await api.get(f"/api/document-signatures/{path}")
            assert response.status_code == 200, (path, response.text)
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
