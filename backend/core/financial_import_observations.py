"""Private, unverified import observations owned by the financial review workspace.

Keeping source evidence here never allocates money, establishes debt, creates an
invoice, or reports a processor settlement. Existing financial commands remain
the only way to record those separately reviewed effects.
"""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from core.ai_workflows import current_actor
from core.billing_responsibility import require_issuer
from core.tenancy import resolve_barn_id

COLLECTION = 'financial_import_observations'
PROTOCOL = 'financial-import-observation-v1'


class _SessionCollection:
    def __init__(self, collection, session):
        self.collection, self.session = collection, session

    def __getattr__(self, name):
        method = getattr(self.collection, name)
        def call(*args, **kwargs):
            return method(*args, **{**kwargs, 'session': self.session})
        return call


class _SessionStore:
    """Include nested membership/facility reads in the same Mongo snapshot."""
    def __init__(self, db, session):
        self.db, self.session = db, session

    def __getitem__(self, name):
        return _SessionCollection(self.db[name], self.session)

    def __getattr__(self, name):
        return self[name]


class Keep(BaseModel):
    model_config = ConfigDict(extra='forbid')
    job_id: str = Field(min_length=1, max_length=128)
    output_version: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirm_unverified: StrictBool


def fail(status, message):
    raise HTTPException(status, message)


async def actor_for(db, user, *, session=None):
    store = _SessionStore(db, session) if session is not None else db
    actor = await current_actor(store, user, session=session)
    require_issuer(actor)
    return actor


async def fence_authority(db, actor, session):
    """Conflict with concurrent revocation before retaining the review copy.

    Current authority was read in this transaction. A same-row write makes a
    concurrent user, membership or facility update abort/retry that snapshot.
    These counters convey no role or permission and create no domain action.
    """
    targets = [('users', {'id': actor['id']})]
    if actor.get('active_membership_id'):
        targets.append(('account_memberships', {'id': actor['active_membership_id'],
            'user_id': actor['id'], 'membership_status': 'active'}))
    barn = {'id': resolve_barn_id(actor)}
    if await db.barns.find_one(barn, session=session):
        targets.append(('barns', barn))
    for collection, query in targets:
        result = await db[collection].update_one(query, {'$inc': {'_financial_observation_revision': 1}}, session=session)
        if result.matched_count != 1:
            fail(409, 'Financial review access changed. Reopen the current workspace.')


def scope(actor):
    return {'barn_id': resolve_barn_id(actor), 'user_id': actor['id']}


def identity(actor, job_id, output_version):
    return 'fio_' + hashlib.sha256(json.dumps(
        [resolve_barn_id(actor), actor['id'], job_id, output_version], separators=(',', ':')
    ).encode()).hexdigest()


def text(value, limit=2000):
    return value[:limit] if isinstance(value, str) else None


def observation(job):
    result = job.get('draft_result') or {}
    if not isinstance(result, dict):
        fail(422, 'This source has no readable payment observation.')
    raw = result.get('draft_payment_review') or result.get('draft_payment_status_candidate')
    if not isinstance(raw, dict):
        fail(422, 'This source has no payment observation to review.')
    basis = raw.get('basis')
    basis = [basis] if isinstance(basis, str) else basis
    basis = [text(item) for item in (basis or []) if isinstance(item, str) and item.strip()][:30] if isinstance(basis, list) else []
    if not basis:
        fail(422, 'Review the source before keeping a financial observation; supporting source details are missing.')
    questions = result.get('draft_reconciliation_questions')
    return {'source_claim': text(raw.get('candidate_status') or raw.get('status')),
            'basis': basis,
            'questions': [text(item) for item in questions if isinstance(item, str)][:30] if isinstance(questions, list) else []}


async def source(db, actor, body, *, session=None):
    from routes.ai_assistant import _require_output_version
    row = await db.ai_draft_jobs.find_one({'id': body.job_id, **scope(actor)}, {'_id': 0}, session=session)
    if not row or row.get('deleted_at') or row.get('discarded_at') or row.get('review_status') == 'rejected' or row.get('status') not in {'draft_ready', 'draft_needs_manual_review'}:
        fail(404, 'The private source is unavailable.')
    if row.get('source_type') not in {'invoice', 'service_invoice'}:
        fail(422, 'Use a receipt or invoice source for financial import review.')
    _require_output_version(row, body.output_version)
    return row


def projection(row):
    return {key: deepcopy(row.get(key)) for key in (
        'id', 'protocol', 'state', 'job_id', 'output_version', 'source_type',
        'source_sha256', 'observation', 'created_at')}


async def keep(db, user, body):
    if not body.confirm_unverified:
        fail(422, 'Confirm that this is unverified source evidence, not a recorded payment.')
    actor = await actor_for(db, user)
    from routes.ai_assistant import _review_transaction

    async def commit(session):
        current = await actor_for(db, user, session=session)
        job = await source(db, current, body, session=session)
        key = identity(current, body.job_id, body.output_version)
        existing = await db[COLLECTION].find_one({'_id': key, **scope(current)}, session=session)
        if existing:
            return projection(existing)
        facts = observation(job)
        await fence_authority(db, current, session)
        # Serialize with changes to this exact source. No model-authored policy
        # or matched-payment claims are carried into the owning workspace.
        query = {'id': job['id'], **scope(current), **{name: job.get(name) for name in
                 ('source_id', 'source_type', 'source_sha256', 'draft_result', 'status', 'deleted_at', 'discarded_at', 'review_status')}}
        result = await db.ai_draft_jobs.update_one(query, {'$inc': {'financial_observation_revision': 1}}, session=session)
        if result.matched_count != 1:
            fail(409, 'The source changed. Reopen it before keeping the observation.')
        row = {'_id': key, 'id': key, **scope(current), 'protocol': PROTOCOL,
               'state': 'unverified', 'job_id': body.job_id, 'output_version': body.output_version,
               'confirmation': {'actor_id': current['id'], 'role': current['role'], 'unverified_evidence_only': True},
               'source_type': job['source_type'], 'source_sha256': job.get('source_sha256'),
               'observation': facts, 'created_at': datetime.now(timezone.utc).isoformat()}
        await db[COLLECTION].insert_one(row, session=session)
        return projection(row)

    result = await _review_transaction(db, commit, collections=(COLLECTION, 'ai_draft_jobs'))
    await actor_for(db, user)
    return result


async def receipt(db, user, job_id, output_version):
    actor = await actor_for(db, user)
    body = Keep(job_id=job_id, output_version=output_version, confirm_unverified=True)
    await source(db, actor, body)
    row = await db[COLLECTION].find_one({'_id': identity(actor, job_id, output_version), **scope(actor)})
    await actor_for(db, user)
    return {'protocol': PROTOCOL, 'observation': projection(row) if row else None}


async def list_observations(db, user):
    actor = await actor_for(db, user)
    rows = await db[COLLECTION].find(scope(actor), {'_id': 0}).sort('created_at', -1).limit(101).to_list(101)
    await actor_for(db, user)
    return {'protocol': PROTOCOL, 'observations': [projection(row) for row in rows[:100]], 'limited': len(rows) > 100}
