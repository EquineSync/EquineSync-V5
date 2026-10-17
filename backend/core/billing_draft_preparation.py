"""BA-P11: current draft preparation is not financial authority.

Checks are action/read boundaries, not atomic locks on unrelated account/grant
writers. No default role, historical invoice or correction grant is changed.
"""
from fastapi import HTTPException
from core import barn_scope, billing_age
from core.tenancy import resolve_barn_id

KIND = 'invoice_draft_preparation'
GRANTEE_ROLES = frozenset({'trainer', 'groom', 'working_student'})


async def current_adult(db, user):
    person = await billing_age.current_person(db, user)
    if not await billing_age.eligible(db, person):
        raise HTTPException(403, 'Current adult billing eligibility is required')
    barn = await db.barns.find_one({'id': resolve_barn_id(user)}, {'_id': 0, 'status': 1})
    if barn and str(barn.get('status') or '').lower() in {'disabled', 'deleted', 'suspended'}:
        raise HTTPException(403, 'This facility is unavailable')
    return person


async def require_management(db, user):
    person = await current_adult(db, user)
    barn_scope.require_barn_management(person, 'Only current facility management grants draft preparation')
    return person


async def require(db, user):
    person = await current_adult(db, user)
    if person.get('role') not in GRANTEE_ROLES:
        raise HTTPException(403, 'Current invoice draft-preparation authority required')
    row = await db.barn_privilege_grants.find_one({'barn_id': resolve_barn_id(user), 'kind': KIND,
        'grantee_user_id': person['id'], 'status': 'active'}, {'_id': 0, 'id': 1})
    if not row:
        raise HTTPException(403, 'Current invoice draft-preparation authority required')
    return person


async def available(db, user):
    try:
        await require(db, user)
        return True
    except HTTPException:
        return False


DRAFT_FIELDS = frozenset({'id', 'invoice_number', 'issue_date', 'due_date', 'service_from', 'service_through',
    'owner_id', 'horse_id', 'rider_id', 'student_profile_id', 'payer_assignment_id', 'payer_assignment_version',
    'billing_agreement_id', 'items', 'subtotal', 'discount', 'tax_rate', 'tax_amount', 'total', 'status', 'notes',
    'created_at', 'created_by_user_id', 'created_by_role'})


def project(user, invoice):
    if (not invoice or invoice.get('barn_id') != resolve_barn_id(user)
            or invoice.get('created_by_user_id') != user.get('id') or invoice.get('status') != 'draft'
            or invoice.get('issuer_kind') == 'trainer_program' or invoice.get('trainer_program_id')):
        raise HTTPException(404, 'Your unsent invoice draft was not found')
    return {k: v for k, v in invoice.items() if k in DRAFT_FIELDS}


async def validate_payer(db, user, doc):
    from core import billing_responsibility as br, billing_access
    if doc.get('payer_assignment_id'):
        await br.resolve_assignment(db, user, doc, service_date=doc.get('issue_date'))
    else:
        if doc.get('payer_assignment_version') is not None:
            raise HTTPException(409, 'Billing responsibility is incomplete')
        payer = await br.require_adult(db, user, doc.get('owner_id'))
        if payer.get('role') not in billing_access.PAYER_ROLES:
            raise HTTPException(409, 'Choose an accepted adult payer responsibility')
        if doc.get('horse_id'):
            horse = await db.horses.find_one({'id': doc['horse_id'], 'barn_id': resolve_barn_id(user),
                'owner_id': doc['owner_id']}, {'_id': 0, 'id': 1, 'status': 1, 'deleted_at': 1})
            if not horse or horse.get('deleted_at') or horse.get('status') in {'deleted', 'inactive', 'archived'}:
                raise HTTPException(409, 'The selected horse is unavailable for this payer')
        if any(doc.get(k) for k in ('rider_id', 'student_profile_id', 'billing_agreement_id')):
            raise HTTPException(409, 'Choose an accepted responsibility for this service subject')
