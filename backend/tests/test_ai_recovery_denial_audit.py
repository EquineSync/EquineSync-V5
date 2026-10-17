"""Real JWT/auth + local Mongo: revoked AI recovery emits a minimized audit."""
import asyncio
import json
import logging
import os
from uuid import uuid4

import httpx
import pytest
from fastapi import Depends, FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import auth, logging_config
from core.middleware import RequestContextMiddleware
from routes.input_recovery import build_router as recovery_router
from routes.ai_assistant import build_router as ai_router, _output_version
from test_input_recovery import config, encrypted, _require_local_test_mongo


class NoProvider:
    def configured(self):
        # The availability probe is local metadata, never provider dispatch.
        return False

    def __getattr__(self, name):
        raise AssertionError('Provider access excluded from this denial test')


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.addFilter(logging_config.ContextFilter())
        self.addFilter(logging_config.RedactionFilter())
        self.setFormatter(logging_config.JsonFormatter())
        self.rows = []

    def emit(self, record):
        self.rows.append(json.loads(self.format(record)))


def scenario(monkeypatch, fn):
    uri = os.environ.get('INPUT_RECOVERY_TEST_MONGO_URL')
    if not uri:
        pytest.skip('Set isolated loopback Mongo for real-auth recovery denial audit')
    _require_local_test_mongo(uri)

    async def run():
        mongo = AsyncIOMotorClient(uri, directConnection=True)
        db = mongo['es_ai_denial_audit_' + uuid4().hex]
        monkeypatch.setattr(auth, 'db', db)
        await db.users.insert_one({'id': 'author', 'barn_id': 'home', 'role': 'barn_manager',
                                   'email': 'private-email@example.invalid', 'email_verified': True})
        await db.account_memberships.insert_one({'id': 'cedar-grant', 'user_id': 'author', 'barn_id': 'cedar',
            'account_type': 'facility', 'membership_status': 'active', 'role': 'barn_manager'})
        job = {'id': 'retained-job', 'user_id': 'author', 'barn_id': 'cedar',
               'draft_result': {'draft_tasks': [{'title': 'PRIVATE_SOURCE_CANARY'}]}}
        await db.ai_draft_jobs.insert_one(job)
        token = auth.create_token('author', 'barn_manager', 'home')
        app = FastAPI()
        app.add_middleware(RequestContextMiddleware)
        app.include_router(recovery_router(db=db, get_current_user=auth.get_current_user), prefix='/api')
        app.include_router(ai_router(db=db, get_current_user=auth.get_current_user,
                                    extractor=NoProvider(), storage_client=NoProvider()), prefix='/api')

        @app.get('/api/unrelated')
        async def unrelated(user=Depends(auth.get_current_user)):
            return {'id': user['id']}

        capture = LogCapture()
        logger = logging.getLogger('equinesync.request')
        before = logger.level
        logger.addHandler(capture)
        logger.setLevel(logging.INFO)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test',
                headers={'Authorization': 'Bearer ' + token, 'X-Active-Barn': 'cedar'}) as c:
                opened = await c.post('/api/recovery-drafts/open', json={'adapter': 'ai_review',
                    'record_id': job['id'], 'source_version': _output_version(job)})
                assert opened.status_code == 200, opened.text
                opened = opened.json()
                path = '/api/recovery-drafts/' + opened['draft_id']
                payload = encrypted(opened, {'reviewNote': 'PRIVATE_REVIEW_CANARY'})
                assert (await c.put(path, json=payload)).status_code == 200
                await db.account_memberships.update_one({'id': 'cedar-grant'}, {'$set': {'membership_status': 'revoked'}})
                capture.rows.clear()
                await fn(c, db, opened, path, payload, token, capture)
        finally:
            logger.removeHandler(capture)
            logger.setLevel(before)
            await mongo.drop_database(db.name)
            mongo.close()
    asyncio.run(run())


def test_revoked_private_resume_and_official_save_have_attributed_content_free_audit(monkeypatch):
    async def run(c, db, opened, path, payload, token, capture):
        attempts = [
            ('GET', '/api/ai/draft-jobs/retained-job', None, 'ai_draft'),
            ('GET', path, None, 'private_input_recovery'),
            ('PUT', path, payload, 'private_input_recovery'),
            ('POST', '/api/ai/draft-jobs/retained-job/official-save', {'review_note': 'PRIVATE_BODY_CANARY'}, 'ai_draft'),
            ('GET', path + '/ai-history', None, 'private_input_recovery'),
        ]
        for n, (method, route, body, resource) in enumerate(attempts):
            rid = 'denial-case-' + str(n)
            response = await c.request(method, route + '?source=PRIVATE_QUERY_CANARY', json=body,
                                       headers={'X-Request-ID': rid, 'User-Agent': 'PRIVATE_HEADER_CANARY'})
            assert response.status_code == 403 and response.json() == {'detail': 'You are not a member of that barn'}
            assert response.headers['x-request-id'] == rid
            row = await db.audit_log.find_one({'metadata.request_id': rid}, {'_id': 0})
            assert row['action'] == 'ai_recovery.context_denied' and row['outcome'] == 'denied' and row['status_code'] == 403
            assert row['actor_user_id'] == 'author' and row['actor_role'] == 'barn_manager' and row['barn_id'] == 'home'
            assert row['resource_type'] == resource and row['resource_id'] is None
            assert row['actor_email'] is None and row['user_agent'] is None and row['ip'] is None
            assert row['metadata'] == {'reason': 'active_context_unavailable', 'method': method, 'request_id': rid}
            rendered = json.dumps(row)
            assert not any(value in rendered for value in ('PRIVATE_', 'private-email', token, 'retained-job', opened['draft_id'], 'cedar'))
        assert await db.audit_log.count_documents({}) == len(attempts)
        assert len([row for row in capture.rows if row.get('status_code') == 403]) == len(attempts)
        assert 'PRIVATE_' not in json.dumps(capture.rows)
        for collection in ('inventory', 'tasks', 'invoices', 'ai_draft_reviews', 'ai_work_repair_tickets'):
            assert await db[collection].count_documents({}) == 0
        assert await db.ai_draft_jobs.count_documents({}) == 1
        assert await db.private_input_recovery.count_documents({}) == 1
        saved = await db.private_input_recovery.find_one({'draft_id': opened['draft_id']})
        assert saved['revision'] == 1
    scenario(monkeypatch, run)


def test_unrelated_or_unauthenticated_requests_do_not_create_ai_recovery_audit(monkeypatch):
    async def run(c, db, opened, path, payload, token, capture):
        assert (await c.get('/api/unrelated')).status_code == 403
        assert (await c.get(path, headers={'Authorization': 'Bearer invalid'})).status_code == 401
        assert await db.audit_log.count_documents({}) == 0
        assert (await c.get('/api/unrelated', headers={'X-Active-Barn': 'home'})).status_code == 200
        assert await db.audit_log.count_documents({}) == 0
    scenario(monkeypatch, run)


def test_audit_database_failure_preserves_original_denial_and_never_dispatches(monkeypatch):
    async def run(c, db, opened, path, payload, token, capture):
        attempts = []

        class BrokenAudit:
            async def insert_one(self, entry):
                attempts.append(entry)
                raise RuntimeError('Synthetic audit storage unavailable')

        class DbWithUnavailableAudit:
            audit_log = BrokenAudit()
            def __getattr__(self, name): return getattr(db, name)
            def __getitem__(self, name): return db[name]

        monkeypatch.setattr(auth, 'db', DbWithUnavailableAudit())
        response = await c.put(path, json=payload, headers={'X-Request-ID': 'audit-unavailable'})
        assert response.status_code == 403 and response.json() == {'detail': 'You are not a member of that barn'}
        assert len(attempts) == 1 and attempts[0]['metadata']['request_id'] == 'audit-unavailable'
        assert 'PRIVATE_' not in json.dumps(attempts)
        assert await db.audit_log.count_documents({}) == 0
        assert (await db.private_input_recovery.find_one({'draft_id': opened['draft_id']}))['revision'] == 1
        assert await db.ai_draft_reviews.count_documents({}) == 0
    scenario(monkeypatch, run)
