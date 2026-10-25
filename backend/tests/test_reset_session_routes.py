"""Real route/JWT bodies with controlled in-memory storage, not full-app UAT."""
import asyncio
import copy
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient

import core.auth as core_auth
from core import mfa
from core.helpers import USER_SECRET_FIELDS, _user_safe
from core.session_epochs import RESET_MARKER
import routes.auth as auth
from test_password_reset_sessions import DB, fixture


async def nothing(*args, **kwargs):
    return None


async def no_rate_limit():
    return None


@pytest.fixture
def route_fixture(monkeypatch):
    db = fixture(marker=True)
    person = db.users.rows[0]
    person.update({'password_hash': auth.hash_pwd('synthetic-unit-password'),
                   'mfa_secret': 'JBSWY3DPEHPK3PXP', 'mfa_trusted_devices': [],
                   'email_verified': True})
    db.auth_tokens.rows[0]['expires_at'] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    events = []
    async def audit(**kwargs):
        events.append(kwargs)
    async def safe(_db, user):
        return _user_safe(user)
    monkeypatch.setattr(auth.audit, 'record', audit)
    monkeypatch.setattr(auth, 'user_safe_with_context', safe)
    monkeypatch.setattr(auth, '_send_reset_email', nothing)
    monkeypatch.setattr(auth, 'login_lockout_enabled', lambda: False)
    monkeypatch.setattr(auth, 'auth_rate_limiter', no_rate_limit)
    app = FastAPI()
    app.include_router(auth.build_router(db), prefix='/api')
    with TestClient(app) as client:
        yield db, client, events


def challenge(version=4, *, legacy=False):
    claims = {'sub': 'user', 'purpose': 'mfa', 'jti': 'synthetic-challenge',
              'exp': datetime.now(timezone.utc) + timedelta(minutes=5)}
    if not legacy:
        claims['sv'] = version
    return jwt.encode(claims, auth.JWT_SECRET, algorithm=auth.JWT_ALG)


@pytest.mark.parametrize('factory', ['core', 'router'])
@pytest.mark.parametrize('purpose', ['mfa', 'mfa_device', None, []])
def test_both_actual_bearer_dependencies_refuse_non_access_purpose(route_fixture, monkeypatch, factory, purpose):
    db, _, _ = route_fixture
    monkeypatch.setattr(core_auth, 'db', db)
    token = jwt.encode({'sub': 'user', 'sv': 4, 'purpose': purpose,
                        'exp': datetime.now(timezone.utc) + timedelta(minutes=5)},
                       auth.JWT_SECRET, algorithm=auth.JWT_ALG)
    dependency = core_auth.get_current_user if factory == 'core' else auth.make_current_user_dependency(db)
    with pytest.raises(HTTPException) as error:
        asyncio.run(dependency(HTTPAuthorizationCredentials(scheme='Bearer', credentials=token)))
    assert error.value.status_code == 401


def test_current_mfa_login_challenge_then_real_factor_and_remembered_device(route_fixture):
    db, client, _ = route_fixture
    initial = client.post('/api/auth/login', json={'email': 'unit@example.com', 'password': 'synthetic-unit-password'})
    assert initial.status_code == 200 and initial.json()['mfa_required'] is True
    claims = jwt.decode(initial.json()['challenge'], auth.JWT_SECRET, algorithms=[auth.JWT_ALG])
    assert claims['sv'] == 4 and claims['purpose'] == 'mfa'
    verified = client.post('/api/auth/mfa/verify', json={'challenge': initial.json()['challenge'], 'code': mfa.totp_now(db.users.rows[0]['mfa_secret']), 'remember_device': True})
    assert verified.status_code == 200
    out = verified.json()
    for field in USER_SECRET_FIELDS:
        assert field not in out['user']
    assert RESET_MARKER in USER_SECRET_FIELDS
    assert jwt.decode(out['token'], auth.JWT_SECRET, algorithms=[auth.JWT_ALG])['sv'] == 4
    device = jwt.decode(out['device_token'], auth.JWT_SECRET, algorithms=[auth.JWT_ALG])
    assert device['purpose'] == 'mfa_device' and device['sv'] == 4
    assert db.refresh_tokens.rows[-1]['session_version'] == 4
    direct = client.post('/api/auth/login', json={'email': 'unit@example.com', 'password': 'synthetic-unit-password', 'device_token': out['device_token']})
    assert direct.status_code == 200 and direct.json().get('token')


@pytest.mark.parametrize('legacy', [False, True])
def test_obsolete_challenge_refused_before_recovery_or_trust_side_effect(route_fixture, legacy):
    db, client, events = route_fixture
    db.users.rows[0]['session_version'] = 5
    db.users.rows[0][RESET_MARKER] = 5
    db.users.rows[0]['mfa_recovery_hashes'] = [mfa.hash_recovery('synthetic-recovery')]
    before = db.snapshot()
    reply = client.post('/api/auth/mfa/verify', json={'challenge': challenge(legacy=legacy), 'code': 'synthetic-recovery', 'remember_device': True})
    assert reply.status_code == 401
    assert db.snapshot() == before and events == [] and db.updates == []


def test_legacy_challenge_before_first_reset_retains_nonzero_epoch(route_fixture):
    db, client, _ = route_fixture
    db.users.rows[0].pop(RESET_MARKER)
    reply = client.post('/api/auth/mfa/verify', json={'challenge': challenge(legacy=True), 'code': mfa.totp_now(db.users.rows[0]['mfa_secret'])})
    assert reply.status_code == 200
    assert jwt.decode(reply.json()['token'], auth.JWT_SECRET, algorithms=[auth.JWT_ALG])['sv'] == 4
    assert db.refresh_tokens.rows[-1]['session_version'] == 4


def test_remember_device_cannot_restore_list_after_reset_during_await(route_fixture, monkeypatch):
    db, client, _ = route_fixture
    async def reset_during_login_audit(**kwargs):
        if kwargs['action'] == 'auth.login.success':
            db.users.rows[0].update({'session_version': 5, RESET_MARKER: 5, 'mfa_trusted_devices': []})
    monkeypatch.setattr(auth.audit, 'record', reset_during_login_audit)
    reply = client.post('/api/auth/mfa/verify', json={'challenge': challenge(), 'code': mfa.totp_now(db.users.rows[0]['mfa_secret']), 'remember_device': True})
    assert reply.status_code == 401
    assert db.users.rows[0]['mfa_trusted_devices'] == []
    # Any already-issued late refresh still carries obsolete proof, not5.
    assert db.refresh_tokens.rows[-1]['session_version'] == 4


def test_recovery_code_cas_refuses_epoch_change_before_update(route_fixture):
    db, client, _ = route_fixture
    db.users.rows[0]['mfa_recovery_hashes'] = [mfa.hash_recovery('synthetic-recovery')]
    def reset_now(name, query, update):
        # The consumed code leaves by a whole-list CAS ($set) or by the P01-D atomic claim ($pull);
        # either way the write is bound to the epoch snapshot read before it.
        assert name == 'users' and ('mfa_recovery_hashes' in update.get('$set', {}) or 'mfa_recovery_hashes' in update.get('$pull', {}))
        db.users.rows[0].update({'session_version': 5, RESET_MARKER: 5})
    db.before_update = reset_now
    reply = client.post('/api/auth/mfa/verify', json={'challenge': challenge(), 'code': 'synthetic-recovery'})
    assert reply.status_code == 401
    assert db.users.rows[0]['mfa_recovery_hashes'] == [mfa.hash_recovery('synthetic-recovery')]
    assert len(db.refresh_tokens.rows) == 2


def test_reset_route_confirms_only_after_commit_and_audits_no_private_state(route_fixture):
    db, client, events = route_fixture
    result = client.post('/api/auth/reset-password', json={'token': 'selected', 'new_password': 'synthetic-new-password'})
    assert result.status_code == 200 and result.json()['ok'] is True
    assert db.users.rows[0]['session_version'] == 5
    assert auth.verify_pwd('synthetic-new-password', db.users.rows[0]['password_hash'])
    completed = [r for r in events if r['action'] == 'auth.password_reset.completed']
    assert len(completed) == 1
    assert completed[0]['metadata'] == {'sessions_revoked': True}
    assert all(field not in completed[0]['user'] for field in USER_SECRET_FIELDS)


def test_unknown_commit_never_emits_completion_audit(route_fixture):
    db, client, events = route_fixture
    db.commit_reply_lost = True
    result = client.post('/api/auth/reset-password', json={'token': 'selected', 'new_password': 'synthetic-new-password'})
    assert result.status_code == 503
    assert result.json()['detail']['code'] == 'password_reset_outcome_unconfirmed'
    assert db.users.rows[0]['session_version'] == 5 and db.calls == 1
    assert not any(r['action'] == 'auth.password_reset.completed' for r in events)


def test_short_password_no_transaction_no_session_effect(route_fixture):
    db, client, _ = route_fixture
    before = db.snapshot()
    result = client.post('/api/auth/reset-password', json={'token': 'selected', 'new_password': 'short'})
    assert result.status_code == 400 and db.snapshot() == before and db.calls == 0


def test_forgot_preserves_nonenumeration_for_malformed_private_epoch(route_fixture):
    db, client, _ = route_fixture
    db.users.rows[0]['session_version'] = None
    before = db.snapshot()
    known = client.post('/api/auth/forgot-password', json={'email': 'unit@example.com'})
    absent = client.post('/api/auth/forgot-password', json={'email': 'absent@example.com'})
    assert known.status_code == absent.status_code == 200
    assert known.json() == absent.json()
    assert db.snapshot() == before
