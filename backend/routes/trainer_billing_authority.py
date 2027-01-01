"""Reviewed trainer agreement binding, separate from issuing or charging."""
from datetime import date
from typing import Literal, Optional
import hashlib
from pymongo.errors import DuplicateKeyError
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from core.lesson_allowance import valid_part_period_terms
from core import trainer_billing_authority as tba, trainer_named_rider_agreements as named
from core.tenancy import barn_filter, resolve_barn_id
from core import barn_scope, training_features
from core.trainer_program_commands import authority_lock
from core.lesson_coverage_safety import agreement_write


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class Beneficiary(Strict):
    kind: Literal['horse', 'rider', 'student']
    id: str = Field(min_length=1, max_length=100)


class NamedRiders(Strict):
    kind: Literal['named_riders']
    rider_ids: list[str] = Field(min_length=2, max_length=2)
    allowance_mode: Literal['shared', 'per_rider']

    @model_validator(mode='after')
    def distinct_riders(self):
        if len(set(self.rider_ids)) != 2 or any(not i or len(i) > 100 for i in self.rider_ids):
            raise ValueError('Choose two distinct named riders')
        self.rider_ids.sort()
        return self


class BindingIn(Strict):
    request_id: str = Field(min_length=12, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    program_id: Optional[str] = Field(None, max_length=100)
    program_name: str = Field(min_length=2, max_length=150)
    agreement_id: Optional[str] = Field(None, max_length=100)
    payer_user_id: str = Field(min_length=1, max_length=100)
    beneficiary: Beneficiary | NamedRiders = Field(discriminator="kind")
    source_reference: str = Field(min_length=3, max_length=500)
    source_version: str = Field(min_length=1, max_length=100)
    reviewed_terms: str = Field(min_length=20, max_length=6000)
    price_cents: int = Field(ge=0, le=1000000000, strict=True)
    currency: str = Field(pattern=r'^[A-Z]{3}$')
    cadence: Literal['one_off', 'weekly', 'monthly', 'contract_term']
    allowance_count: int = Field(ge=0, le=10000, strict=True)
    allowance_unit: str = Field(min_length=1, max_length=100)
    allowance_period: Literal['not_included', 'weekly', 'monthly', 'contract_term']
    # Omit legacy defaults from the proposal fingerprint so old receipts still replay.
    proration_method: Literal['by_day', 'by_week', 'full', 'custom'] = Field(
        default='by_day', exclude_if=lambda method: method == 'by_day')
    custom_count: Optional[int] = Field(None, strict=True, ge=0, exclude_if=lambda count: count is None)
    group_lesson_quarters: Optional[int] = Field(None, strict=True, ge=1, le=2, exclude_if=lambda rate: rate is None)
    effective_from: date
    effective_through: Optional[date] = None
    issuer_review_confirmed: bool

    @model_validator(mode='after')
    def coherent(self):
        if not self.issuer_review_confirmed:
            raise ValueError('Explicit source review is required')
        if self.effective_through and self.effective_through < self.effective_from:
            raise ValueError('The end date cannot precede the start')
        if self.agreement_id and not self.program_id:
            raise ValueError('Amendments require their existing program')
        if isinstance(self.beneficiary, NamedRiders) and not self.allowance_count:
            raise ValueError('Choose an allowance for the named riders')
        if (self.allowance_period == 'not_included') != (self.allowance_count == 0):
            raise ValueError('Specify the allowance or explicitly record none')
        if self.group_lesson_quarters is not None and (not self.allowance_count or self.beneficiary.kind == 'horse'):
            raise ValueError('Group coverage requires a rider or student lesson allowance')
        if not valid_part_period_terms(self.proration_method, self.custom_count, self.allowance_period, self.allowance_count):
            raise ValueError('Choose a part-period method for this allowance and a count from zero to the full count for custom')
        return self


class RespondIn(Strict):
    source_hash: Optional[str] = Field(None, pattern=r"^[0-9a-f]{64}$")
    version: int = Field(gt=0)
    accept: bool
    confirmed: bool


class WithdrawIn(Strict):
    request_id: str = Field(min_length=12, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    revision: int = Field(gt=0, strict=True)
    version: int = Field(gt=0, strict=True)
    comparison_version: Optional[int] = Field(gt=0, strict=True)
    confirmed: bool = Field(strict=True)


class RevokeIn(Strict):
    request_id: Optional[str] = Field(None, min_length=8, max_length=128)
    revision: int = Field(gt=0)
    reason: str = Field(min_length=3, max_length=500)
    confirmed: bool


class GrantIn(Strict):
    request_id: Optional[str] = Field(None, min_length=8, max_length=128)
    expected_revision: Optional[int] = Field(None, gt=0)
    grantee_user_id: str = Field(min_length=1, max_length=100)
    actions: list[str] = Field(min_length=1, max_length=8)
    effective_from: date
    effective_through: Optional[date] = None
    source_reference: str = Field(min_length=3, max_length=500)
    confirmed: bool

    @model_validator(mode='after')
    def valid(self):
        if not self.confirmed or set(self.actions) - tba.ACTIONS or len(self.actions) != len(set(self.actions)):
            raise ValueError('Confirm specific supported actions without duplicates')
        if self.effective_through and self.effective_through < self.effective_from:
            raise ValueError('Invalid authority period')
        return self


def require_contract_parties():
    if not training_features.enabled(training_features.CONTRACT_PARTIES):
        raise HTTPException(404, 'Not found')


def build_router(*, db, get_current_user):
    router = APIRouter(prefix='/billing/trainer-bindings')

    @router.get('')
    async def workspace(response: Response, include_named_riders: bool = False, user=Depends(get_current_user)):
        response.headers['Cache-Control'] = 'no-store'
        if include_named_riders:
            require_contract_parties()
        data = await tba.workspace(db, user)
        if include_named_riders:
            data['named_rider_versions'] = await named.visible_versions(db, user)
        return data

    @router.post('')
    async def create(body: BindingIn, user=Depends(get_current_user)):
        payload = body.model_dump(mode='json')
        # On amendments only, an explicitly cleared rate is a different command from keeping the accepted rate.
        if body.agreement_id and 'group_lesson_quarters' in body.model_fields_set:
            payload['group_lesson_quarters'] = body.group_lesson_quarters
        if isinstance(body.beneficiary, NamedRiders) or (body.agreement_id or '').startswith(named.PREFIX):
            require_contract_parties()
        if isinstance(body.beneficiary, NamedRiders):
            return await named.propose(db, user, payload)
        if (body.agreement_id or '').startswith(named.PREFIX):
            raise HTTPException(422, 'Use a new agreement for different parties')
        return await tba.create_binding(db, user, payload)

    @router.get('/receipts/{request_id}')
    async def receipt(request_id: str, response: Response, user=Depends(get_current_user),
                      operation: Literal['create_binding', 'withdraw_proposal', 'named_rider_proposal'] = 'create_binding'):
        response.headers['Cache-Control'] = 'no-store'
        if operation == 'named_rider_proposal':
            require_contract_parties()
            return await named.receipt(db, user, request_id)
        return await tba.receipt(db, user, request_id, operation=operation)

    @router.get('/legacy-review')
    async def legacy(response: Response, after: str = '', limit: int = Query(50, ge=1, le=200), user=Depends(get_current_user)):
        response.headers['Cache-Control'] = 'no-store'
        return await tba.legacy_review(db, user, after=after, limit=limit)

    @router.get('/agreements/{agreement_id}/versions/{version}')
    async def named_version(agreement_id: str, version: int, response: Response, user=Depends(get_current_user)):
        require_contract_parties()
        if not agreement_id.startswith(named.PREFIX):
            raise HTTPException(404, 'Agreement unavailable')
        response.headers['Cache-Control'] = 'private, no-store'
        return await named.read_version(db, user, agreement_id, version)

    @router.post('/agreements/{agreement_id}/respond')
    async def respond(agreement_id: str, body: RespondIn, user=Depends(get_current_user)):
        if agreement_id.startswith(named.PREFIX):
            require_contract_parties()
        if not body.confirmed:
            raise HTTPException(422, 'Review this exact version and explicitly confirm your response')
        if agreement_id.startswith(named.PREFIX):
            return await named.respond(db, user, agreement_id, body)
        if 'source_hash' in body.model_fields_set:
            raise HTTPException(422, 'Unexpected source hash for this agreement')
        answer = await tba.respond(db, user, agreement_id, body.version, body.accept)
        if body.accept and answer.get('status') == 'accepted':
            # Turning 18 PR 3 (#1672): the rider's own acceptance may end a guardian link (IDENTITY_FEATURES=
            # billing_takeover_ends_link); the acceptance stands whatever that finds.
            from core import billing_takeover
            # The agreement's own barn (the lead on #2307, 8061504833), read as respond just found it.
            agreement = await db[tba.AGREEMENTS].find_one({'id': agreement_id}, {'_id': 0, 'barn_id': 1}) or {}
            await billing_takeover.after_acceptance(db, barn_id=agreement.get('barn_id'), payer_user_id=user['id'])
        return answer

    @router.post('/agreements/{agreement_id}/withdraw')
    async def withdraw(agreement_id: str, body: WithdrawIn, user=Depends(get_current_user)):
        from core import trainer_agreement_changes
        return await trainer_agreement_changes.withdraw(db, user, agreement_id, **body.model_dump())

    @router.post('/agreements/{agreement_id}/revoke')
    async def revoke(agreement_id: str, body: RevokeIn, user=Depends(get_current_user)):
        if not body.confirmed:
            raise HTTPException(422, 'Confirm ending this agreement authority')
        row = await db[tba.AGREEMENTS].find_one(barn_filter(user, {'id': agreement_id}), {'_id': 0})
        if not row:
            raise HTTPException(404, 'Agreement unavailable')
        await tba.require_program_owner(db, user, row['program_id'])
        async with authority_lock(db, user, row['program_id'], action='revoke_authority', request_id=body.request_id):
            result = await agreement_write(db, user, row['trainer_user_id'], 'update_one', {'_id': agreement_id, 'revision': body.revision, 'status': 'active'},
                {'$set': {'status': 'revoked', 'revoked_by': user['id'], 'revoked_at': tba.now(), 'revocation_reason': body.reason}, '$inc': {'revision': 1}})
            if not result.matched_count:
                raise HTTPException(409, 'Agreement changed; reload before ending authority')
            return {'status': 'revoked', 'issued_history_changed': False}

    @router.get('/programs/{program_id}/grants')
    async def grants(program_id: str, user=Depends(get_current_user)):
        await tba.require_program_owner(db, user, program_id)
        return await db[tba.GRANTS].find(barn_filter(user, {'program_id': program_id}), {'_id': 0}).to_list(length=500)

    @router.post('/programs/{program_id}/grants')
    async def grant(program_id: str, body: GrantIn, user=Depends(get_current_user)):
        prog = await tba.require_program_owner(db, user, program_id)
        target = await tba.current_actor(db, {**(await tba.br.member_in_context(db, user, body.grantee_user_id)), 'barn_id': resolve_barn_id(user)})
        if not barn_scope.is_barn_staff(target) or target['id'] == user['id']:
            raise HTTPException(409, 'Choose another current staff member for delegated program actions')
        row = body.model_dump(mode='json', exclude={'confirmed', 'expected_revision'})
        row.update(id='tbg_' + hashlib.sha256(f'{program_id}:{body.grantee_user_id}'.encode()).hexdigest(), barn_id=resolve_barn_id(user), program_id=program_id, program_version=prog['version'],
            grantor_user_id=user['id'], source_reviewed_by=user['id'], source_reviewed_at=tba.now(), status='active', version=1, created_at=tba.now())
        row['_id'] = row['id']
        async with authority_lock(db, user, program_id, action='grant_authority', request_id=body.request_id):
            previous = await db[tba.GRANTS].find_one({'_id': row['id']})
            if previous:
                if body.expected_revision != previous['version']:
                    raise HTTPException(409, 'Review the current delegation version before replacing or regranting authority')
                prior = {k: v for k, v in previous.items() if k not in {'_id', 'history'}}
                row['version'] = previous['version'] + 1
                values = {k: v for k, v in row.items() if k != '_id'}
                changed = await db[tba.GRANTS].update_one({'_id': row['id'], 'version': previous['version'], 'status': previous['status']}, {'$set': values, '$push': {'history': prior}})
                if changed.matched_count != 1: raise HTTPException(409, 'Delegation changed before this grant was recorded')
            else:
                if body.expected_revision is not None: raise HTTPException(409, 'The prior delegation no longer matches')
                try: await db[tba.GRANTS].insert_one(row)
                except DuplicateKeyError: raise HTTPException(409, 'Delegation changed; review its current status') from None
            return {k: v for k, v in row.items() if k != '_id'}

    @router.post('/grants/{grant_id}/revoke')
    async def revoke_grant(grant_id: str, body: RevokeIn, user=Depends(get_current_user)):
        if not body.confirmed:
            raise HTTPException(422, 'Confirm ending these delegated actions')
        row = await db[tba.GRANTS].find_one(barn_filter(user, {'id': grant_id}), {'_id': 0})
        if not row:
            raise HTTPException(404, 'Program delegation unavailable')
        await tba.require_program_owner(db, user, row['program_id'])
        async with authority_lock(db, user, row['program_id'], action='revoke_authority', request_id=body.request_id):
            changed = await db[tba.GRANTS].update_one({'_id': grant_id, 'version': body.revision, 'status': 'active'},
                {'$set': {'status': 'revoked', 'revoked_by': user['id'], 'revoked_at': tba.now(), 'revocation_reason': body.reason, 'revoke_request_id': body.request_id}, '$inc': {'version': 1}})
            if not changed.matched_count:
                raise HTTPException(409, 'Delegation changed; reload before ending authority')
            return {'status': 'revoked'}

    return router
