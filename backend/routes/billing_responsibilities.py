"""Facility-reviewed responsibility plus explicit adult acceptance; no provider effects."""
from datetime import date
from typing import Optional, Literal
from uuid import uuid4
import hashlib
import json
from pymongo.errors import DuplicateKeyError
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator
from core import billing_responsibility as br
from core.tenancy import barn_filter, resolve_barn_id
from core import billing_age


class BillingAgeConfirmationIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(min_length=12, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    birthdate: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    confirm_accuracy: StrictBool
    policy_id: str = Field(min_length=1, max_length=100)


class BillingAgeRoute(APIRoute):
    """Default validation errors echo inputs; DOB must not enter responses."""
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def safe_validation(request):
            try:
                return await handler(request)
            except RequestValidationError:
                raise HTTPException(422, 'Review the date of birth and explicitly confirm the current billing age declaration',
                                    headers={'Cache-Control': 'no-store, private'}) from None
            except HTTPException as exc:
                exc.headers = {**(exc.headers or {}), 'Cache-Control': 'no-store, private'}
                raise
        return safe_validation


class ResponsibilityIn(BaseModel):
    request_id: Optional[str] = Field(None, min_length=12, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    payer_user_id: str = Field(min_length=1, max_length=100)
    horse_id: Optional[str] = None
    rider_id: Optional[str] = None
    student_profile_id: Optional[str] = None
    source_reference: str = Field(min_length=3, max_length=500)
    source_version: str = Field(min_length=1, max_length=100)
    reviewed_terms: str = Field(min_length=20, max_length=6000)
    effective_from: date
    effective_through: Optional[date] = None
    issuer_review_confirmed: bool

    @model_validator(mode='after')
    def validate_review(self):
        if not self.issuer_review_confirmed:
            raise ValueError('Confirm the reviewed responsibility and source agreement')
        if sum(bool(getattr(self, field)) for field in br.SUBJECT_FIELDS) > 1:
            raise ValueError('Choose one exact service subject per responsibility')
        if self.effective_through and self.effective_through < self.effective_from:
            raise ValueError('Responsibility end must follow its start')
        if not self.source_reference.strip() or not self.source_version.strip() or len(self.reviewed_terms.strip()) < 20:
            raise ValueError('Provide the source version and substantive reviewed terms')
        return self


class AcceptanceIn(BaseModel):
    version: int = Field(gt=0)
    accept_responsibility: bool


class RevokeIn(BaseModel):
    version: int = Field(gt=0)
    reason: str = Field(min_length=3, max_length=500)


class PayerChangeItem(BaseModel):
    kind: Literal['draft_invoice', 'recurring_period']
    id: str = Field(min_length=1, max_length=100)
    period: Optional[str] = Field(None, pattern=r'^\d{4}-(0[1-9]|1[0-2])$')

    @model_validator(mode='after')
    def period_required(self):
        if (self.kind == 'recurring_period') != bool(self.period):
            raise ValueError('A recurring period requires a month; a draft does not')
        if self.period:
            date.fromisoformat(self.period + '-01')
        return self


class PayerChangeIn(BaseModel):
    source_assignment_id: str = Field(min_length=1, max_length=100)
    source_assignment_version: int = Field(gt=0)
    target_assignment_id: str = Field(min_length=1, max_length=100)
    target_assignment_version: int = Field(gt=0)
    effective_date: date
    items: list[PayerChangeItem] = Field(min_length=1, max_length=100)

    @model_validator(mode='after')
    def no_duplicates(self):
        keys = {(i.kind, i.id, i.period) for i in self.items}
        if len(keys) != len(self.items):
            raise ValueError('Select each item only once')
        return self


class PayerChangeApplyIn(BaseModel):
    confirm_reviewed_preview: bool


def build_router(*, db, get_current_user):
    router = APIRouter()
    from routes.trainer_billing_authority import build_router as trainer_binding_router
    binding_router = trainer_binding_router(db=db, get_current_user=get_current_user)
    router.include_router(binding_router)
    from routes.provider_payer_designations import build_router as provider_payer_router
    router.include_router(provider_payer_router(db=db, get_current_user=get_current_user))

    from core import billing_payer_changes as changes
    age_router = APIRouter(route_class=BillingAgeRoute)

    @age_router.get('/billing/age-eligibility')
    async def age_eligibility(response: Response, user=Depends(get_current_user)):
        response.headers['Cache-Control'] = 'no-store, private'
        return await billing_age.readiness(db, user)

    @age_router.post('/billing/age-confirmation')
    async def confirm_age(body: BillingAgeConfirmationIn, response: Response, user=Depends(get_current_user)):
        response.headers['Cache-Control'] = 'no-store, private'
        return await billing_age.confirm(db, user, body.model_dump())

    @age_router.get('/billing/age-confirmation/receipts/{request_id}')
    async def age_receipt(request_id: str, response: Response, user=Depends(get_current_user)):
        response.headers['Cache-Control'] = 'no-store, private'
        return await billing_age.receipt(db, user, request_id)

    router.include_router(age_router)

    @router.get('/billing/payer-change-candidates/{assignment_id}')
    async def payer_change_candidates(assignment_id: str, user=Depends(get_current_user)):
        return await changes.candidates(db, user, assignment_id)

    @router.post('/billing/payer-changes/preview')
    async def payer_change_preview(body: PayerChangeIn, user=Depends(get_current_user)):
        return await changes.preview(db, user, body.model_dump(mode='json', exclude_none=True))

    @router.get('/billing/payer-changes/{preview_id}/receipt')
    async def payer_change_receipt(preview_id: str, user=Depends(get_current_user)):
        return await changes.receipt(db, user, preview_id)

    @router.post('/billing/payer-changes/{preview_id}/apply')
    async def payer_change_apply(preview_id: str, body: PayerChangeApplyIn, user=Depends(get_current_user)):
        if not body.confirm_reviewed_preview:
            raise HTTPException(422, 'Review and confirm the exact affected-item preview')
        return await changes.apply(db, user, preview_id)

    @router.get('/billing/capabilities')
    async def capabilities(user=Depends(get_current_user)):
        return await br.capabilities(db, user)

    @router.get('/billing/my-responsibilities')
    async def my_responsibilities(user=Depends(get_current_user)):
        await br.require_adult(db, user, user['id'])
        return await db[br.COLLECTION].find(barn_filter(user, {'payer_user_id': user['id']}), {'_id': 0}).sort('created_at', -1).to_list(length=None)

    @router.get('/billing/guardian-access-notice')
    async def guardian_access_notice(response: Response, user=Depends(get_current_user),
                                     responsibility_id: Optional[str] = Query(None, max_length=100),
                                     agreement_id: Optional[str] = Query(None, max_length=100),
                                     version: Optional[int] = Query(None, ge=1)):
        # Turning 18 (#1672): whether the acceptance screens show this login the financial-independence line (the
        # words approved on 27 Dec 2026, 8113098092). Only where it's true: a guardian link at this barn, since
        # accepting here settles only this barn's links; only while billing_takeover_ends_link is on; and, when the read
        # names the item being accepted, only if accepting it is the rider's own takeover (#2367, 8143254977).
        response.headers['Cache-Control'] = 'no-store'
        from core import billing_takeover
        return {'show': await billing_takeover.notice_applies(
            db, user_id=user['id'], barn_id=resolve_barn_id(user), responsibility_id=responsibility_id,
            agreement_id=agreement_id, version=version)}

    async def require_related_access(user):
        br.billing_access.require_not_minor(user)
        if user.get('role') not in br.billing_access.PAYER_ROLES:
            await br.require_adult(db, user, user['id'])

    @router.get('/billing/my-provider-invoices')
    async def my_provider_invoices(user=Depends(get_current_user)):
        await require_related_access(user)
        from core.billing_projection import project_provider_invoice
        from core import provider_payer_designation as ppd
        if ppd.enabled():
            # FF-27-R010: the owner's rows plus any this person pays as a designated payer.
            rows = await ppd.visible_provider_invoices(db, user)
            from core import paywall_gate
            if await paywall_gate.payment_required(db, user):
                # Founder 21h (lead, 15 Nov 2026): an owner who has not paid EquineSync is let in only to pay bills
                # issued to them, so they see the ones they pay, not the owner's view of a bill someone else pays.
                rows = [r for r in rows if (r.get('payer_access') or {}).get('can_pay')]
            return [{**r, 'financial_projection': project_provider_invoice(r)} for r in rows]
        rows = await db.provider_invoices.find(barn_filter(user, {'owner_id': user['id']}), {'_id': 0}).sort('created_at', -1).to_list(length=None)
        return [{**r, 'financial_projection': project_provider_invoice(r)} for r in rows if r.get('status') != 'draft']

    @router.get('/billing/my-package-purchases')
    async def my_package_purchases(user=Depends(get_current_user)):
        await require_related_access(user)
        from core.billing_projection import project_package_purchase
        rows = await db.trainer_package_purchases.find(barn_filter(user, {'purchased_by_user_id': user['id']}), {'_id': 0}).sort('created_at', -1).to_list(length=None)
        return [{**{key: row.get(key) for key in ('id', 'package_name', 'trainer_name', 'status', 'created_at', 'amount_cents', 'settlement_status', 'lesson_credits_remaining', 'refunded_amount_cents')},
                 'financial_projection': project_package_purchase(row)} for row in rows]

    @router.get('/billing/responsibility-candidates')
    async def candidates(user=Depends(get_current_user)):
        br.require_issuer(user)
        return [{k: r[k] for k in ('id', 'full_name', 'role')} for r in await br.adult_members(db, user)]

    @router.get('/billing/responsibilities')
    async def list_responsibilities(user=Depends(get_current_user)):
        br.require_issuer(user)
        return await db[br.COLLECTION].find(barn_filter(user, {}), {'_id': 0}).sort('created_at', -1).to_list(length=None)

    @router.get('/billing/responsibilities/create-receipts/{request_id}')
    async def create_receipt(request_id: str, user=Depends(get_current_user)):
        br.require_issuer(user)
        key = hashlib.sha256(f"{resolve_barn_id(user)}:{user['id']}:{request_id}".encode()).hexdigest()
        row = await db[br.COLLECTION].find_one({'_id': key, 'barn_id': resolve_barn_id(user), 'reviewed_by': user['id']}, {'_id': 0})
        if not row:
            raise HTTPException(404, 'Responsibility creation receipt not found')
        return {'state': 'complete', 'responsibility': row}

    @router.post('/billing/responsibilities')
    async def create(body: ResponsibilityIn, user=Depends(get_current_user)):
        br.require_issuer(user)
        payer = await br.require_adult(db, user, body.payer_user_id)
        subject_name = payer.get('full_name') or 'Payer services'
        for field, collection in [('horse_id', 'horses'), ('rider_id', 'riders'), ('student_profile_id', 'student_profiles')]:
            if getattr(body, field):
                subject = await db[collection].find_one(barn_filter(user, {'id': getattr(body, field)}), {'_id': 0, 'id': 1, 'name': 1, 'full_name': 1})
                if not subject:
                    raise HTTPException(404, 'Service subject not found in this facility')
                subject_name = subject.get('name') or subject.get('full_name') or 'Selected service subject'
        row = body.model_dump(mode='json', exclude={'issuer_review_confirmed', 'request_id'})
        payload_hash = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
        request_key = hashlib.sha256(f"{resolve_barn_id(user)}:{user['id']}:{body.request_id}".encode()).hexdigest() if body.request_id else None
        from core.tenancy import find_barn_doc
        barn = await find_barn_doc(db, resolve_barn_id(user), {'_id': 0, 'name': 1}) or {}
        row.update(subject_name=subject_name, payer_name=payer.get('full_name'), issuer_name=barn.get('name') or 'Current facility',
                   id=str(uuid4()), barn_id=resolve_barn_id(user), issuer_kind='facility', issuer_id=resolve_barn_id(user),
                   version=1, status='pending', actions=sorted(br.ACTIONS), accepted_version=None,
                   created_at=br.now(), reviewed_by=user['id'], reviewed_by_role=user.get('role'),
                   review_attestation='Issuer reviewed responsibility against the referenced agreement and terms',
                   evidence_kind='recorded_responsibility_review', legal_signature_claim=False)
        stored = dict(row)
        if request_key:
            stored.update(_id=request_key, create_request_hash=payload_hash)
        try:
            await db[br.COLLECTION].insert_one(stored)
        except DuplicateKeyError:
            prior = await db[br.COLLECTION].find_one({'_id': request_key, 'barn_id': resolve_barn_id(user), 'reviewed_by': user['id']}, {'_id': 0})
            if not prior or prior.get('create_request_hash') != payload_hash:
                raise HTTPException(409, 'This responsibility request was already used with different terms')
            return prior
        return row

    @router.post('/billing/responsibilities/{assignment_id}/accept')
    async def accept(assignment_id: str, body: AcceptanceIn, user=Depends(get_current_user)):
        await br.require_adult(db, user, user['id'])
        if not body.accept_responsibility:
            raise HTTPException(422, 'Review and explicitly accept the financial responsibility')
        scope = barn_filter(user, {'id': assignment_id, 'payer_user_id': user['id'], 'version': body.version})
        row = await db[br.COLLECTION].find_one(scope, {'_id': 0})
        if not row:
            raise HTTPException(404, 'Responsibility not found')
        if row.get('status') == 'active' and row.get('accepted_version') == body.version:
            return row
        if row.get('status') != 'pending':
            raise HTTPException(409, 'Responsibility changed; review the current version')
        result = await db[br.COLLECTION].update_one({**scope, 'status': 'pending'}, {'$set': {
            'status': 'active', 'accepted_version': body.version, 'accepted_by': user['id'], 'accepted_at': br.now(),
            'acceptance_statement': 'I reviewed and accept responsibility for the listed services and terms'}})
        if not result.matched_count:
            raise HTTPException(409, 'Responsibility changed; review the current version')
        # Turning 18 PR 3 (#1672): the rider's own acceptance may end a guardian link (IDENTITY_FEATURES=
        # billing_takeover_ends_link); the acceptance stands whatever that finds.
        from core import billing_takeover
        await billing_takeover.after_acceptance(db, barn_id=row.get('barn_id'), payer_user_id=user['id'])
        return await db[br.COLLECTION].find_one(scope, {'_id': 0})

    @router.post('/billing/responsibilities/{assignment_id}/revoke')
    async def revoke(assignment_id: str, body: RevokeIn, user=Depends(get_current_user)):
        br.require_issuer(user)
        scope = barn_filter(user, {'id': assignment_id, 'version': body.version, 'status': {'$in': ['pending', 'active']}})
        result = await db[br.COLLECTION].update_one(scope, {'$set': {'status': 'revoked', 'revoked_at': br.now(),
            'revoked_by': user['id'], 'revocation_reason': body.reason}, '$inc': {'version': 1}})
        if not result.matched_count:
            raise HTTPException(409, 'Responsibility changed or was already revoked')
        return {'status': 'revoked'}

    from core.finance_editor_commands import register as register_finance_editors
    register_finance_editors(router, db, get_current_user, "responsibility")
    # The grant routes are declared by the binding router; the commands mount here.
    register_finance_editors(router, db, get_current_user, "trainer_grants", declared_in=binding_router)

    return router
