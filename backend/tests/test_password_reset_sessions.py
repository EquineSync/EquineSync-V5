"""Controlled helper/transaction-model tests, not real Mongo/JWT app proof.

The model verifies required session use and rollback/retry boundaries. Real
replica-set concurrency and normal-auth/private-recovery cases are separate.
"""
import asyncio
import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from bson.int64 import Int64
from fastapi import HTTPException
from pymongo.errors import PyMongoError

from auth_security import consume_refresh_token, issue_refresh_token, session_revoked
from core.auth_tokens import PURPOSE_PASSWORD_RESET, _hash, issue_token
from core.password_reset_sessions import reset_sessions
from core.session_epochs import MAX_EPOCH, RESET_MARKER, epoch, proof_epoch, user_epoch

NOW = datetime(2026, 10, 19, 12, tzinfo=timezone.utc)


def run(call):
    return asyncio.run(call)


def matches(row, query):
    for key, value in query.items():
        if isinstance(value, dict) and '$exists' in value:
            if (key in row) != value['$exists']:
                return False
        elif isinstance(row.get(key), list) and not isinstance(value, (list, dict)) and value in row[key]:
            continue  # a scalar against an array field matches an element (P01-D: the recovery-hash claim)
        elif key not in row or row[key] != value:
            return False
    return True


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, length):
        return copy.deepcopy(self.rows[:length])


class Collection:
    def __init__(self, db, name, rows=()):
        self.db, self.name, self.rows = db, name, copy.deepcopy(list(rows))

    def observed(self, method, session):
        self.db.operations.append((self.name, method, session))
        if session is not None and self.db.fail_at == len(self.db.operations):
            raise PyMongoError('Controlled precommit fault')

    def find(self, query, projection=None, *, session=None):
        self.observed('find', session)
        return Cursor([r for r in self.rows if matches(r, query)])

    async def find_one(self, query, projection=None, **kwargs):
        rows = await self.find(query, projection, **kwargs).to_list(1)
        return rows[0] if rows else None

    async def insert_one(self, row, *, session=None):
        self.observed('insert_one', session)
        self.rows.append(copy.deepcopy({'_id': f'{self.name}-{len(self.rows)}', **row}))

    async def update_one(self, query, update, *, session=None, **kwargs):
        return await self.update(query, update, False, session)

    async def update_many(self, query, update, *, session=None):
        return await self.update(query, update, True, session)

    async def update(self, query, update, many, session):
        self.observed('update_many' if many else 'update_one', session)
        if self.db.before_update:
            hook, self.db.before_update = self.db.before_update, None
            hook(self.name, query, update)
        count = 0
        for row in self.rows:
            if matches(row, query):
                row.update(copy.deepcopy(update.get('$set', {})))
                for key, delta in update.get('$inc', {}).items():
                    row[key] = row.get(key, 0) + delta
                for key, gone in update.get('$pull', {}).items():
                    if isinstance(row.get(key), list):  # P01-D: the atomic recovery-code claim
                        row[key] = [item for item in row[key] if item != gone]
                count += 1
                if not many:
                    break
        self.db.updates.append(copy.deepcopy(update))
        return SimpleNamespace(matched_count=count, modified_count=count)

    async def delete_many(self, query):
        self.rows[:] = [r for r in self.rows if not matches(r, query)]


class Session:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def with_transaction(self, callback, **kwargs):
        assert kwargs['read_concern'].level == 'snapshot'
        assert kwargs['write_concern'].document == {'w': 'majority'}
        assert kwargs['max_commit_time_ms'] == 10000
        snapshot = self.db.snapshot()
        try:
            if self.db.retry_once:
                self.db.calls += 1
                await callback(self)
                self.db.restore(snapshot)
            self.db.calls += 1
            result = await callback(self)
        except Exception:
            self.db.restore(snapshot)
            raise
        if self.db.commit_reply_lost:
            # A controlled commit happened; an exception is not rollback proof.
            raise PyMongoError('Controlled result loss after commit')
        return result


class DB:
    names = ('users', 'auth_tokens', 'refresh_tokens', 'mfa_attempts')

    def __init__(self):
        self.operations, self.updates = [], []
        self.fail_at, self.calls = None, 0
        self.retry_once = self.commit_reply_lost = self.unsupported = False
        self.before_update = None
        for name in self.names:
            setattr(self, name, Collection(self, name))
        self.client = self

    async def start_session(self):
        if self.unsupported:
            raise NotImplementedError('Transactions unavailable')
        return Session(self)

    def snapshot(self):
        return {n: copy.deepcopy(getattr(self, n).rows) for n in self.names}

    def restore(self, snapshot):
        for n, rows in snapshot.items():
            getattr(self, n).rows = copy.deepcopy(rows)


def fixture(*, legacy=False, marker=False):
    db = DB()
    db.users.rows = [
        {'_id': 'u', 'id': 'user', 'email': 'unit@example.com', 'role': 'horse_owner',
         'session_version': 4, 'password_hash': 'old-hash', 'mfa_enabled': True,
         'mfa_secret': 'synthetic-factor', 'mfa_pending_secret': 'pending-factor',
         'mfa_recovery_hashes': ['recovery-a'], 'mfa_trusted_devices': [{'hash': 'device-a'}]},
        {'_id': 'other', 'id': 'other', 'session_version': 8, RESET_MARKER: 8, 'password_hash': 'other-hash'}]
    if marker:
        db.users.rows[0][RESET_MARKER] = 4
    for raw, purpose, uid in [('selected', PURPOSE_PASSWORD_RESET, 'user'), ('peer', PURPOSE_PASSWORD_RESET, 'user'), ('verify', 'email_verify', 'user'), ('foreign', PURPOSE_PASSWORD_RESET, 'other')]:
        row = {'_id': raw, 'token_hash': _hash(raw), 'purpose': purpose, 'user_id': uid,
               'used': False, 'expires_at': (NOW + timedelta(hours=1)).isoformat()}
        if not legacy and purpose == PURPOSE_PASSWORD_RESET:
            row['session_version'] = 4 if uid == 'user' else 8
        db.auth_tokens.rows.append(row)
    db.refresh_tokens.rows = [{'id': 'own-refresh', 'user_id': 'user', 'revoked': False}, {'id': 'other-refresh', 'user_id': 'other', 'revoked': False}]
    return db


@pytest.mark.parametrize('value', [None, True, False, -1, '0', '', 0.0, 1.5, [], {}, MAX_EPOCH + 1])
def test_malformed_epochs_never_become_legacy(value):
    with pytest.raises(ValueError):
        epoch(value)
    assert session_revoked({'session_version': value}, {'sv': 0})
    assert session_revoked({'session_version': 0}, {'sv': value})


@pytest.mark.parametrize('value', [0, 4, Int64(4), MAX_EPOCH])
def test_valid_bson_epochs_and_exact_equality(value):
    assert epoch(value) == value
    assert not session_revoked({'session_version': value}, {'sv': value})
    assert session_revoked({'session_version': value}, {'sv': int(value) + 1})


@pytest.mark.parametrize('purpose', ['mfa', 'mfa_device', 'email_verify', None, True, [], {}])
@pytest.mark.parametrize('version', [0, 7])
def test_non_access_jwts_are_not_bearer_credentials(purpose, version):
    assert session_revoked({'session_version': version}, {'sv': version, 'purpose': purpose})
    assert not session_revoked({'session_version': version}, {'sv': version})
    assert not session_revoked({'session_version': version}, {'sv': version, 'purpose': 'access'})


def test_legacy_is_absent_only_and_cutoff_persists():
    assert user_epoch({}) == 0
    assert proof_epoch({'session_version': 4}, {}) == 4
    for marker in [None, False, 0, 4]:
        with pytest.raises(ValueError):
            proof_epoch({'session_version': 4, RESET_MARKER: marker}, {})
    with pytest.raises(ValueError):
        user_epoch({'session_version': 4, RESET_MARKER: 5})


@pytest.mark.parametrize('legacy', [False, True])
def test_reset_one_atomic_effect_preserves_other_user_factor_and_email_token(legacy):
    db = fixture(legacy=legacy)
    before = db.snapshot()
    result = run(reset_sessions(db, 'selected', 'new-hash', NOW))
    assert result == {'id': 'user', 'email': 'unit@example.com', 'role': 'horse_owner'}
    user = db.users.rows[0]
    assert user['password_hash'] == 'new-hash'
    assert user['session_version'] == user[RESET_MARKER] == 5
    assert user['mfa_trusted_devices'] == []
    for key in ('mfa_secret', 'mfa_pending_secret', 'mfa_enabled', 'mfa_recovery_hashes'):
        assert user[key] == before['users'][0][key]
    assert db.users.rows[1] == before['users'][1]
    assert db.auth_tokens.rows[0]['used'] is True and db.auth_tokens.rows[1]['used'] is True
    assert db.auth_tokens.rows[2:] == before['auth_tokens'][2:]
    # Ended as sign out everywhere ends them, so each device can still be reported lost (core/lost_device.py).
    assert db.refresh_tokens.rows == [{'id': 'own-refresh', 'user_id': 'user', 'revoked': True,
                                       'revoked_reason': 'all_sessions_ended'}, before['refresh_tokens'][1]]
    assert all(isinstance(session, Session) for _, _, session in db.operations)
    assert db.calls == 1
    after = db.snapshot()
    with pytest.raises(HTTPException) as error:
        run(reset_sessions(db, 'selected', 'losing-hash', NOW))
    assert error.value.status_code == 400 and db.snapshot() == after


@pytest.mark.parametrize('mutation', ['expired', 'used', 'wrong-purpose', 'missing-user', 'duplicate-user', 'null-epoch', 'null-marker', 'old-proof', 'future-proof', 'null-proof', 'overflow', 'invalid-expiry'])
def test_rejected_reset_preserves_every_required_state(mutation):
    db = fixture()
    token, user = db.auth_tokens.rows[0], db.users.rows[0]
    if mutation == 'expired': token['expires_at'] = (NOW - timedelta(seconds=1)).isoformat()
    elif mutation == 'used': token['used'] = True
    elif mutation == 'wrong-purpose': token['purpose'] = 'email_verify'
    elif mutation == 'missing-user': db.users.rows.pop(0)
    elif mutation == 'duplicate-user': db.users.rows.append({**user, '_id': 'duplicate'})
    elif mutation == 'null-epoch': user['session_version'] = None
    elif mutation == 'null-marker': user[RESET_MARKER] = None
    elif mutation == 'old-proof': token['session_version'] = 3
    elif mutation == 'future-proof': token['session_version'] = 5
    elif mutation == 'null-proof': token['session_version'] = None
    elif mutation == 'overflow': user['session_version'] = token['session_version'] = MAX_EPOCH
    elif mutation == 'invalid-expiry': token['expires_at'] = None
    before = db.snapshot()
    with pytest.raises(HTTPException) as error:
        run(reset_sessions(db, 'selected', 'new-hash', NOW))
    assert error.value.status_code == 400
    assert db.snapshot() == before


@pytest.mark.parametrize('fault', range(1, 7))
def test_each_transaction_read_write_fault_rolls_controlled_state_back(fault):
    db = fixture()
    before = db.snapshot()
    db.fail_at = fault
    with pytest.raises(HTTPException) as error:
        run(reset_sessions(db, 'selected', 'new-hash', NOW))
    assert error.value.status_code == 503
    assert db.snapshot() == before


def test_unsupported_transaction_never_uses_sequential_fallback():
    db = fixture()
    before = db.snapshot()
    db.unsupported = True
    with pytest.raises(HTTPException) as error:
        run(reset_sessions(db, 'selected', 'new-hash', NOW))
    assert error.value.status_code == 503 and db.operations == [] and db.snapshot() == before


def test_lost_commit_reply_stays_unknown_without_replay():
    db = fixture()
    db.commit_reply_lost = True
    with pytest.raises(HTTPException) as error:
        run(reset_sessions(db, 'selected', 'new-hash', NOW))
    assert error.value.detail['code'] == 'password_reset_outcome_unconfirmed'
    assert db.users.rows[0]['session_version'] == 5
    assert db.users.rows[0]['password_hash'] == 'new-hash'
    assert db.calls == 1


def test_callback_retry_uses_same_hash_time_and_one_final_effect():
    db = fixture()
    db.retry_once = True
    run(reset_sessions(db, 'selected', 'prepared-once-hash', NOW))
    writes = [u['$set'] for u in db.updates if 'password_hash' in u.get('$set', {})]
    assert db.calls == 2 and writes[0] == writes[1]
    assert db.users.rows[0]['session_version'] == 5
    assert {r.get('used_at') for r in db.auth_tokens.rows[:2]} == {NOW.isoformat()}


def test_late_link_and_refresh_cannot_upgrade_old_proof():
    db = fixture()
    run(reset_sessions(db, 'selected', 'new-hash', NOW))
    for legacy in [False, True]:
        row = {'_id': f'late-{legacy}', 'token_hash': _hash(f'late-{legacy}'), 'purpose': PURPOSE_PASSWORD_RESET, 'user_id': 'user', 'used': False, 'expires_at': (NOW + timedelta(hours=1)).isoformat()}
        if not legacy: row['session_version'] = 4
        db.auth_tokens.rows.append(row)
        with pytest.raises(HTTPException):
            run(reset_sessions(db, f'late-{legacy}', 'obsolete-hash', NOW))
    raw = run(issue_refresh_token(db, 'user', session_version=4))
    with pytest.raises(HTTPException):
        run(consume_refresh_token(db, raw))
    current = run(issue_refresh_token(db, 'user', session_version=5))
    assert run(consume_refresh_token(db, current))['session_version'] == 5


def test_legacy_refresh_pre_reset_retains_nonzero_epoch_and_after_reset_denies():
    db = fixture()
    raw = run(issue_refresh_token(db, 'user', session_version=4))
    db.refresh_tokens.rows[-1].pop('session_version')
    assert run(consume_refresh_token(db, raw))['session_version'] == 4
    run(reset_sessions(db, 'selected', 'new-hash', NOW))
    db.refresh_tokens.rows[-1]['revoked'] = False
    with pytest.raises(HTTPException):
        run(consume_refresh_token(db, raw))


def test_new_links_require_explicit_valid_proof_email_verification_unchanged():
    db = DB()
    for bad in [None, True, '4', -1]:
        with pytest.raises(ValueError):
            run(issue_token(db, 'user', PURPOSE_PASSWORD_RESET, 1, session_version=bad))
    assert db.auth_tokens.rows == []
    run(issue_token(db, 'user', 'email_verify', 1))
    assert 'session_version' not in db.auth_tokens.rows[0]
