from copy import deepcopy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core import financial_import_observations as fio
from core.retention import LEGAL_RECORD_COLLECTIONS
from routes.ai_assistant import _output_version
from routes.financial_import_observations import build_router
from test_ai_care_checklists import DB

ROOT = '/api/billing/import-observations'


@pytest.fixture(autouse=True)
def no_external_connections(monkeypatch):
    import socket
    original = socket.socket.connect
    def guarded(sock, address):
        if sock.family in {socket.AF_INET, socket.AF_INET6}:
            raise AssertionError('This in-memory suite must not use a network connection')
        return original(sock, address)
    monkeypatch.setattr(socket.socket, 'connect', guarded)


def setup():
    db = DB()
    actor = {'id': 'manager', 'barn_id': 'barn', 'role': 'barn_manager', 'email_verified': True}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{'id': 'barn', 'status': 'active'}]
    job = {'id': 'source', 'barn_id': 'barn', 'user_id': 'manager', 'source_type': 'invoice',
           'source_id': 'uploaded-private-source', 'source_sha256': 'c' * 64, 'status': 'draft_ready',
           'draft_result': {'draft_payment_review': {'candidate_status': 'paid', 'basis': ['Screenshot says $40 paid'],
                'matched_processor_event': 'model-invented-event', 'official_payment_status_change_allowed': True},
                'draft_reconciliation_questions': ['Which existing invoice, if any, matches this receipt?']}}
    db.ai_draft_jobs.rows = [job]
    app = FastAPI()
    async def user(): return deepcopy(actor)
    app.include_router(build_router(db=db, get_current_user=user), prefix='/api')
    body = {'job_id': 'source', 'output_version': _output_version(job), 'confirm_unverified': True}
    return db, actor, job, body, TestClient(app)


def test_exact_review_is_replayable_and_never_records_money():
    db, actor, job, body, client = setup()
    # Seed unrelated official domains so effects, including inventory replay,
    # are distinguished from an explicitly retained review observation.
    for name in ['invoices', 'inventory', 'billing_actions', 'notifications', 'invoice_financial_commands']:
        db[name].rows = [{'id': 'unchanged', 'amount': 40}]
    before = {k: deepcopy(v.rows) for k, v in db.items()}
    first = client.post(ROOT, json=body)
    assert first.status_code == 200, first.text
    row = first.json()
    assert row['state'] == 'unverified' and row['observation']['source_claim'] == 'paid'
    assert row['observation']['basis'] == ['Screenshot says $40 paid']
    assert 'matched_processor_event' not in str(row)
    assert 'official_payment_status_change_allowed' not in str(row)
    assert client.post(ROOT, json=body).json() == row
    assert len(db[fio.COLLECTION].rows) == 1
    assert db.ai_draft_jobs.rows[0]['financial_observation_revision'] == 1
    for name, values in before.items():
        if name not in {'ai_draft_jobs', 'users', 'barns'}: assert db[name].rows == values
    assert db.users.rows[0]['_financial_observation_revision'] == 1
    assert db.barns.rows[0]['_financial_observation_revision'] == 1
    receipt = client.get(f"{ROOT}/receipt/source/{body['output_version']}")
    assert receipt.json()['observation'] == row
    listing = client.get(ROOT)
    assert listing.json()['observations'] == [row]
    assert 'no-store' in listing.headers['cache-control']
    assert LEGAL_RECORD_COLLECTIONS[fio.COLLECTION] == 'created_at'


@pytest.mark.parametrize('role', ['rider', 'parent', 'horse_owner', 'groom', 'working_student', 'trainer'])
def test_other_roles_do_not_gain_facility_financial_review(role):
    db, actor, job, body, client = setup()
    actor['role'] = role; db.users.rows[0]['role'] = role
    assert client.post(ROOT, json=body).status_code == 403
    assert client.get(ROOT).status_code == 403
    assert not db[fio.COLLECTION].rows


@pytest.mark.parametrize('change', [
    {'user_id': 'other'}, {'barn_id': 'other'}, {'deleted_at': 'now'}, {'discarded_at': 'now'},
    {'review_status': 'rejected'}, {'status': 'provider_outcome_unknown'},
])
def test_foreign_removed_or_uncertain_sources_cannot_enter_review(change):
    db, actor, job, body, client = setup()
    job.update(change)
    assert client.post(ROOT, json=body).status_code == 404
    assert not db[fio.COLLECTION].rows


def test_changed_output_and_unconfirmed_or_forged_payloads_have_no_effect():
    db, actor, job, body, client = setup()
    assert client.post(ROOT, json={**body, 'confirm_unverified': False}).status_code == 422
    assert client.post(ROOT, json={**body, 'amount_cents': 4000}).status_code == 422
    job['draft_result']['draft_payment_review']['basis'] = ['Changed evidence']
    assert client.post(ROOT, json=body).status_code == 409
    assert not db[fio.COLLECTION].rows


@pytest.mark.parametrize('update', [{'disabled': True}, {'session_version': 1}, {'minor_status': 'minor_13_to_17'}])
def test_fresh_authority_is_checked_for_reads_and_writes(update):
    db, actor, job, body, client = setup()
    assert client.post(ROOT, json=body).status_code == 200
    db.users.rows[0].update(update)
    assert client.get(ROOT).status_code in {401, 403}
    assert client.get(f"{ROOT}/receipt/source/{body['output_version']}").status_code in {401, 403}
    assert client.post(ROOT, json=body).status_code in {401, 403}
    assert len(db[fio.COLLECTION].rows) == 1


def test_read_is_private_to_reviewer_and_receipt_paths_validate_input():
    db, actor, job, body, client = setup()
    assert client.post(ROOT, json=body).status_code == 200
    db[fio.COLLECTION].rows.append({'id': 'not-mine', 'barn_id': 'barn', 'user_id': 'other'})
    assert len(client.get(ROOT).json()['observations']) == 1
    assert client.get(ROOT + '/receipt/source/invalid').status_code == 422


def test_source_compare_and_swap_failure_rolls_back_observation(monkeypatch):
    db, actor, job, body, client = setup()
    from types import SimpleNamespace
    async def changed(*args, **kwargs): return SimpleNamespace(matched_count=0)
    monkeypatch.setattr(db.ai_draft_jobs, 'update_one', changed)
    assert client.post(ROOT, json=body).status_code == 409
    assert not db[fio.COLLECTION].rows


def test_incomplete_source_does_not_invent_financial_evidence():
    db, actor, job, body, client = setup()
    job['draft_result']['draft_payment_review']['basis'] = []
    body['output_version'] = _output_version(job)
    assert client.post(ROOT, json=body).status_code == 422
    assert not db[fio.COLLECTION].rows


def test_explicit_kept_copy_survives_source_deletion_without_payment_effects():
    db, actor, job, body, client = setup()
    kept = client.post(ROOT, json=body).json()
    job['deleted_at'] = 'now'
    assert client.get(ROOT).json()['observations'] == [kept]
    assert client.get(f"{ROOT}/receipt/source/{body['output_version']}").status_code == 404
    assert client.post(ROOT, json=body).status_code == 404
    assert len(db[fio.COLLECTION].rows) == 1
    assert not db.invoices.rows and not db.notifications.rows


@pytest.mark.parametrize('collection', ['users', 'account_memberships', 'barns'])
def test_authority_write_fence_failure_rolls_back_every_private_effect(monkeypatch, collection):
    db, actor, job, body, client = setup()
    # The authenticated request uses a secondary facility membership.
    db.users.rows[0]['barn_id'] = 'home'
    db.account_memberships.rows = [{'id': 'member', 'user_id': 'manager', 'barn_id': 'barn',
        'account_type': 'facility', 'membership_status': 'active', 'role': 'barn_manager'}]
    before = {name: deepcopy(db[name].rows) for name in ['users', 'account_memberships', 'barns', 'ai_draft_jobs']}
    from types import SimpleNamespace
    async def changed(*args, **kwargs): return SimpleNamespace(matched_count=0)
    monkeypatch.setattr(db[collection], 'update_one', changed)
    assert client.post(ROOT, json=body).status_code == 409
    assert not db[fio.COLLECTION].rows
    for name, rows in before.items(): assert db[name].rows == rows


def test_nested_authority_reads_and_fences_share_transaction_session(monkeypatch):
    db, actor, job, body, client = setup()
    db.users.rows[0]['barn_id'] = 'home'
    db.account_memberships.rows = [{'id': 'member', 'user_id': 'manager', 'barn_id': 'barn',
        'account_type': 'facility', 'membership_status': 'active', 'role': 'barn_manager'}]
    seen = []
    for name, method_name in [('account_memberships', 'find'), ('barns', 'find_one'), ('users', 'update_one'), ('account_memberships', 'update_one'), ('barns', 'update_one')]:
        original = getattr(db[name], method_name)
        if method_name == 'find':
            def recording(*args, _original=original, _name=name, _method=method_name, **kwargs):
                seen.append((_name, _method, kwargs.get('session')))
                return _original(*args, **kwargs)
        else:
            async def recording(*args, _original=original, _name=name, _method=method_name, **kwargs):
                seen.append((_name, _method, kwargs.get('session')))
                return await _original(*args, **kwargs)
        monkeypatch.setattr(db[name], method_name, recording)
    assert client.post(ROOT, json=body).status_code == 200
    writes = [row for row in seen if row[1] == 'update_one']
    session = writes[0][2]
    assert session is not None and all(row[2] is session for row in writes)
    assert any(name == 'account_memberships' and method == 'find' and value is session for name, method, value in seen)
    assert any(name == 'barns' and method == 'find_one' and value is session for name, method, value in seen)
