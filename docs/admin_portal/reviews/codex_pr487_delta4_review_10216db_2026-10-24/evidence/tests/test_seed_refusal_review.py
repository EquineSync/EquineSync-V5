"""Independent read-only reviewer probe: every reset branch refuses before domain access."""
import json
from pathlib import Path
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from core import audit
from routes.admin import build_router
from audit_test_support import fake_audit_store
from privileged_session_support import proven

OUT = Path(__file__).parent
OBSERVATIONS = []

class NoDomainAccess:
    def __init__(self):
        self.touches = []
    def __getattr__(self, name):
        self.touches.append(name)
        raise AssertionError('Reset touched domain database: ' + name)
    def __getitem__(self, name):
        return self.__getattr__(name)

CASES = [
    ('production', 'production', True, 'fresh', 'SEED', True, False, 404),
    ('disabled', 'test', False, 'fresh', 'SEED', True, False, 404),
    ('missing_credentials', 'test', True, 'fresh', 'SEED', False, False, 401),
    ('invalid_credentials', 'test', True, 'invalid', 'SEED', True, False, 403),
    ('customer', 'test', True, 'customer', 'SEED', True, False, 403),
    ('missing_confirmation', 'test', True, 'fresh', '', True, False, 400),
    ('platform_no_verdict', 'test', True, 'bare', 'SEED', True, False, 403),
    ('platform_stale_step_up', 'test', True, 'stale', 'SEED', True, False, 403),
    ('barn_admin', 'test', True, 'barn_admin', 'SEED', True, False, 409),
    ('platform_fresh', 'test', True, 'fresh', 'SEED', True, False, 409),
    ('platform_fresh_audit_outage', 'test', True, 'fresh', 'SEED', True, True, 409),
]

@pytest.mark.parametrize('name,env,enabled,actor,confirm,creds,outage,expected', CASES, ids=[x[0] for x in CASES])
def test_seed_refusal_without_domain_access(monkeypatch, name, env, enabled, actor, confirm, creds, outage, expected):
    monkeypatch.setenv('APP_ENV', env)
    monkeypatch.setenv('ALLOW_SEED_ROUTE', 'true' if enabled else 'false')
    coll = fake_audit_store(monkeypatch)
    if outage:
        async def no_store(doc):
            raise RuntimeError('synthetic unavailable audit store')
        monkeypatch.setattr(coll, 'insert_one', no_store)
    user = {'id': 'review-seed-operator', 'role': 'admin', 'platform_role': 'super_admin'}
    if actor == 'fresh':
        user = proven(user)
    elif actor == 'stale':
        user = proven(user, step_up=False)
    elif actor == 'customer':
        user = {'id': 'review-customer', 'role': 'horse_owner'}
    elif actor == 'barn_admin':
        user = {'id': 'review-barn-admin', 'role': 'admin'}
    async def current_user(credentials=None, request=None):
        if actor == 'invalid':
            raise HTTPException(401, 'synthetic invalid credential')
        return user
    calls = []
    async def run_seed(db):
        calls.append('seed')
        raise AssertionError('seed callback must be unreachable')
    async def track(*args, **kwargs):
        calls.append('track')
        raise AssertionError('track callback must be unreachable')
    domain = NoDomainAccess()
    app = FastAPI()
    app.include_router(build_router(db=domain, get_current_user=current_user, track=track, run_seed=run_seed), prefix='/api')
    headers = {'Authorization': 'Bearer synthetic'} if creds else {}
    # Deliberately no idempotency key: refused reset must never start a claim.
    with TestClient(app) as client:
        result = client.post('/api/seed', json={'confirm': confirm}, headers=headers)
    assert result.status_code == expected, result.text
    assert calls == []
    assert domain.touches == []
    attempts = coll.by_action('admin.seed.attempt')
    if outage:
        assert attempts == []
    else:
        assert len(attempts) == 1
        assert attempts[0]['outcome'] == 'denied'
        assert attempts[0]['status_code'] == expected
    if expected == 409:
        assert result.json()['detail']['code'] == 'starter_reset_unavailable'
    OBSERVATIONS.append({'case': name, 'status': result.status_code, 'detail': result.json()['detail'], 'persisted_attempt_count': len(attempts), 'domain_touches': domain.touches, 'callbacks': calls})
    (OUT/'seed_refusal_probe.json').write_text(json.dumps(OBSERVATIONS, indent=2)+'\n')
