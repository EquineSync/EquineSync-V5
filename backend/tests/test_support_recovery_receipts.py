"""Support input recovery receipts preserve the existing authenticated intake."""
import asyncio
import os
import uuid

import pytest
from bson import ObjectId
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from starlette.requests import Request

from routes.support import build_router, SupportTicketCreate
from test_ai_draft_pipeline import FakeDb
from test_ai_create_receipts import UniqueCollection
from test_input_recovery import _require_local_test_mongo

USER = {"id": "support-author", "barn_id": "support-barn", "role": "horse_owner"}
BODY = {"request_id": "support-intent-123", "subject": "Synthetic issue", "message": "Synthetic private report detail.", "category": "bug", "severity": "medium", "preferred_contact": "app"}


class Db(FakeDb):
    def __getattr__(self, key):
        return self[key]


@pytest.fixture
def audit_sink(monkeypatch):
    events = []
    async def audit(**kwargs):
        events.append(kwargs)
    monkeypatch.setattr('routes.support.audit.record', audit)
    return events


def client(db, user=USER):
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=lambda: user), prefix="/api")
    return TestClient(app)


def test_support_lost_response_replay_one_ticket_and_private_receipt(audit_sink):
    db = Db(); db['support_tickets'] = UniqueCollection()
    with client(db) as api:
        first = api.post('/api/support/tickets', json=BODY)
        assert first.status_code == 201, first.text
        ticket = first.json()['ticket']
        assert ObjectId.is_valid(ticket['admin_ref'][3:])
        assert api.post('/api/support/tickets', json=BODY).json() == first.json()
        received = api.get('/api/support/tickets/create-receipts/'+BODY['request_id'])
        assert received.status_code == 200 and received.json() == first.json()
        assert received.headers['cache-control'] == 'no-store, private'
        assert BODY['message'] not in received.text and BODY['subject'] not in received.text
        assert api.post('/api/support/tickets', json={**BODY, 'message':'Changed private input'}).status_code == 409
    assert len(db.support_tickets.rows) == len(audit_sink) == 1
    assert BODY['message'] not in str(audit_sink)


@pytest.mark.parametrize('other', [{**USER, 'id':'other'}, {**USER, 'barn_id':'other'}])
def test_support_receipt_scope_and_missing_receipt_have_no_effect(other, audit_sink):
    db = Db()
    with client(db) as api:
        assert api.post('/api/support/tickets', json=BODY).status_code == 201
    with client(db, other) as api:
        result = api.get('/api/support/tickets/create-receipts/'+BODY['request_id'])
        assert result.status_code == 404 and 'ticket_' not in result.text
    assert len(db.support_tickets.rows) == len(audit_sink) == 1


def test_auxiliary_audit_outage_does_not_invalidate_durable_ticket(monkeypatch):
    db = Db()
    async def fail(**kwargs):
        raise RuntimeError('synthetic audit outage')
    monkeypatch.setattr('routes.support.audit.record', fail)
    with client(db) as api:
        result = api.post('/api/support/tickets', json=BODY)
        assert result.status_code == 201
        assert api.get('/api/support/tickets/create-receipts/'+BODY['request_id']).json() == result.json()
    assert len(db.support_tickets.rows) == 1


@pytest.mark.requires_mongo
def test_support_simultaneous_requests_preserve_one_admin_compatible_ticket(_require_mongo, audit_sink):
    from motor.motor_asyncio import AsyncIOMotorClient
    uri=os.environ['MONGO_URL']; _require_local_test_mongo(uri)
    async def run():
        mongo=AsyncIOMotorClient(uri,directConnection=True,serverSelectionTimeoutMS=3000)
        name='es_support_receipts_'+uuid.uuid4().hex; db=mongo[name]
        router=build_router(db=db,get_current_user=lambda:USER)
        create=next(r.endpoint for r in router.routes if r.name=='create_support_ticket')
        receipt=next(r.endpoint for r in router.routes if r.name=='get_create_receipt')
        try:
            results=await asyncio.gather(*(create(SupportTicketCreate(**BODY),Request({'type':'http','headers':[]}),USER) for _ in range(8)))
            assert len({r['ticket']['id'] for r in results})==1
            assert await db.support_tickets.count_documents({})==1
            ticket=(await receipt(BODY['request_id'],Response(),USER))['ticket']
            assert await db.support_tickets.find_one({'_id':ObjectId(ticket['admin_ref'][3:])})
            assert len(audit_sink)==1
        finally:
            await mongo.drop_database(name); mongo.close()
    asyncio.run(run())
