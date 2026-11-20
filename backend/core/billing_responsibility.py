"""Recorded adult responsibility (QR-009; BIL-R013/R067).

A reviewed source reference alone grants nothing. A specific adult must accept
that immutable reviewed version. Authority is re-read for every invoice action.
This facility lane does not invent a trainer program or a signing ceremony.
"""
from datetime import date, datetime, timezone
from fastapi import HTTPException
from core import billing_access, billing_age, invoice_service_periods
from core.tenancy import barn_filter, resolve_barn_id

COLLECTION = 'billing_responsibilities'
ISSUER_ROLES = frozenset({'admin', 'barn_owner', 'barn_manager'})
ACTIONS = frozenset({'read_assigned', 'pay_assigned'})
SUBJECT_FIELDS = ('horse_id', 'rider_id', 'student_profile_id')


def now():
    return datetime.now(timezone.utc).isoformat()


def require_issuer(user):
    billing_access.require_not_minor(user)
    if user.get('role') not in ISSUER_ROLES:
        raise HTTPException(403, 'Facility invoice operator authority required')


async def member_in_context(db, user, target_id):
    from core.active_barn import apply_active_barn
    person = await db.users.find_one({'id': target_id}, {'_id': 0})
    if not person or person.get('disabled') or person.get('status') in {'disabled', 'deleted', 'suspended'} or person.get('account_status') in {'disabled', 'deleted', 'suspended'}:
        raise HTTPException(409, 'The account is unavailable in this facility')
    person["barn_id"] = resolve_barn_id(person)  # same in-memory legacy-primary home rule as get_current_user
    try:
        await apply_active_barn(db, person, resolve_barn_id(user))
    except HTTPException as error:
        if error.status_code != 403:
            raise
        raise HTTPException(409, 'The account is unavailable in this facility') from None
    return person


async def require_adult(db, user, payer_id):
    payer = await member_in_context(db, user, payer_id)
    if not await billing_age.eligible(db, payer):
        raise HTTPException(409, 'The payer must confirm adult billing age eligibility and be available in this facility')
    return payer


async def adult_members(db, user):
    memberships = await db.account_memberships.find({'membership_status': 'active', 'account_type': 'facility',
        '$or': [{'barn_id': resolve_barn_id(user)}, {'account_id': resolve_barn_id(user)}]}, {'_id': 0, 'user_id': 1}).to_list(length=None)
    candidates = await db.users.find({'$or': [barn_filter(user, {}), {'id': {'$in': [r['user_id'] for r in memberships]}}]},
        {'_id': 0, 'id': 1, 'full_name': 1, 'email': 1, 'role': 1, 'minor_status': 1, 'barn_id': 1, 'account_status': 1}).to_list(length=None)
    valid = []
    for candidate in candidates:
        try:
            member = await member_in_context(db, user, candidate['id'])
            if await billing_age.eligible(db, member):
                valid.append({k: member.get(k) for k in ('id', 'full_name', 'email', 'role', 'minor_status')})
        except HTTPException:
            pass
    return valid


def _active(row, on=None):
    day = (on or date.today()).isoformat()
    return bool(row and row.get('status') == 'active' and row.get('accepted_version') == row.get('version')
                and row.get('effective_from', '9999') <= day
                and (not row.get('effective_through') or day <= row['effective_through']))


async def resolve_assignment(db, user, doc, *, action='read_assigned', service_date=None, authority_date=None):
    """Validate current record/version, actor-independent payer and exact subject.

    A caller must separately authorize acting as issuer or as the named payer.
    Returning a record here never grants staff access to someone else's bills.
    authority_date is used only by prospective preview/apply; read/pay/issue
    callers omit it and must have authority active today.
    """
    key = doc.get('payer_assignment_id')
    if not key:
        if doc.get('payer_assignment_version') is not None:
            raise HTTPException(409, 'Billing responsibility is incomplete')
        return None
    row = await db[COLLECTION].find_one(barn_filter(user, {'id': key}), {'_id': 0})
    if (not _active(row, authority_date) or row.get('version') != doc.get('payer_assignment_version')
            or row.get('payer_user_id') != doc.get('owner_id')
            or row.get('issuer_kind') != 'facility' or row.get('issuer_id') != resolve_barn_id(user)
            or action not in row.get('actions', [])):
        raise HTTPException(409, 'Billing responsibility changed or is unavailable; review the current assignment')
    for field in SUBJECT_FIELDS:
        if (row.get(field) or None) != (doc.get(field) or None):
            raise HTTPException(409, 'Invoice subject does not match the accepted billing responsibility')
    if row.get('source_reference') != doc.get('billing_agreement_id'):
        raise HTTPException(409, 'Invoice agreement does not match the accepted billing responsibility')
    try:
        service_dates = invoice_service_periods.authority_dates(doc, service_date) if service_date else []
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(409, 'The recorded service dates need issuer review') from None
    for day in service_dates:
        try:
            service = date.fromisoformat(day)
        except (ValueError, TypeError):
            raise HTTPException(409, 'A valid service date is required') from None
        if not _active(row, service):
            raise HTTPException(409, 'The service date is outside the accepted responsibility period')
    for field, collection in [('horse_id', 'horses'), ('rider_id', 'riders'), ('student_profile_id', 'student_profiles')]:
        if row.get(field):
            subject = await db[collection].find_one(barn_filter(user, {'id': row[field]}), {'_id': 0})
            if not subject or subject.get('deleted_at') or subject.get('status') in {'deleted', 'inactive', 'archived'}:
                raise HTTPException(409, 'The service subject is no longer available in this facility')
    barn = await db.barns.find_one({'id': resolve_barn_id(user)}, {'_id': 0, 'status': 1})
    if barn and barn.get('status') == 'disabled':
        raise HTTPException(409, 'Facility unavailable')
    await require_adult(db, user, row['payer_user_id'])
    return row


async def can_read_personal(db, user, invoice):
    from core.trainer_billing_authority import program_bound
    billing_access.require_not_minor(user)
    if program_bound(invoice):
        return False
    if invoice.get('owner_id') != user.get('id') or invoice.get('status') == 'draft':
        return False
    if invoice.get('payer_assignment_id'):
        try:
            await resolve_assignment(db, user, invoice)
            return True
        except HTTPException:
            return False
    # Compatibility is intentionally limited to the historical payer roles.
    return user.get('role') in billing_access.PAYER_ROLES


async def require_personal(db, user, invoice, *, action='read_assigned', expected_version=None):
    if not await can_read_personal(db, user, invoice):
        raise HTTPException(404, 'Invoice not found')
    if invoice.get('payer_assignment_id'):
        if action == 'pay_assigned' and expected_version != invoice.get('payer_assignment_version'):
            raise HTTPException(409, 'Refresh this bill and review its current responsibility before paying')
        await resolve_assignment(db, user, invoice, action=action)


async def personal_invoices(db, user):
    billing_access.require_not_minor(user)
    rows = await db.invoices.find(barn_filter(user, {'owner_id': user['id']}), {'_id': 0}).sort('due_date', -1).to_list(length=None)
    visible = []
    for row in rows:
        if await can_read_personal(db, user, row):
            visible.append(row)
    return visible


async def capabilities(db, user):
    empty = {'draft_invoices': False, 'manage_invoices': False, 'manage_responsibilities': False, 'my_bills': False, 'review_responsibility': False, 'trainer_agreements': False, 'trainer_invoices': False, 'historical_bills': False}
    if billing_access.is_minor_account(user) or await billing_age.age_conflict(db, user):
        return empty
    pending = await db[COLLECTION].find_one(barn_filter(user, {'payer_user_id': user['id'], 'status': 'pending'}), {'_id': 0, 'id': 1})
    active = await db[COLLECTION].find(barn_filter(user, {'payer_user_id': user['id'], 'status': 'active'}), {'_id': 0}).to_list(length=None)
    adult = await billing_age.eligible(db, user)
    provider_bill = await db.provider_invoices.find_one(barn_filter(user, {'owner_id': user['id'], 'status': {'$in': ['open', 'paid', 'refunded', 'void']}}), {'_id': 0, 'id': 1}) if adult else None
    from core import provider_payer_designation as ppd
    if adult and not provider_bill and ppd.enabled():
        provider_bill = bool(await ppd.visible_provider_invoices(db, user))
    purchase = await db.trainer_package_purchases.find_one(barn_filter(user, {'purchased_by_user_id': user['id']}), {'_id': 0, 'id': 1}) if adult else None
    from core.financial_disclosure import historical_invoices
    try:
        # Exact historical grants can survive ended membership. They do not
        # establish ordinary payer eligibility in the user's current barn.
        history = await historical_invoices(db, user)
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        history = []
    from core.trainer_billing_authority import can_discover_workspace
    trainer_bill = await db.invoices.find_one(barn_filter(user, {'owner_id': user['id'], 'issuer_kind': 'trainer_program', 'status': {'$ne': 'draft'}}), {'_id': 0, 'id': 1}) if adult else None
    from core.billing_draft_preparation import available as draft_available
    return {'draft_invoices': await draft_available(db, user),
            'manage_invoices': user.get('role') in billing_access.STAFF_ROLES,
            'manage_responsibilities': user.get('role') in ISSUER_ROLES,
            'my_bills': user.get('role') in billing_access.PAYER_ROLES or (adult and (any(_active(r) for r in active) or bool(provider_bill) or bool(purchase) or bool(trainer_bill))),
            'review_responsibility': adult and bool(pending),
            'historical_bills': bool(history),
            # Discovery only: the trainer endpoint still checks the current
            # actor and filters every issued row independently. An issuer role
            # alone does not establish personal adult-payer eligibility.
            'trainer_invoices': adult,
            'trainer_agreements': await can_discover_workspace(db, user)}


async def payer_choices(db, user, *, draft_only=False):
    billing_access.require_not_minor(user)
    if draft_only:
        from core.billing_draft_preparation import require as require_draft
        await require_draft(db, user)
    elif user.get('role') not in billing_access.STAFF_ROLES:
        raise HTTPException(403, 'Barn staff only')
    users = await adult_members(db, user)
    names = {r['id']: r for r in users}
    rows = [{k: r.get(k) for k in ('id', 'full_name', 'email', 'role')} for r in users
            if r.get('role') in billing_access.PAYER_ROLES]
    if draft_only or user.get('role') in ISSUER_ROLES:
        assignments = await db[COLLECTION].find(barn_filter(user, {'status': 'active'}), {'_id': 0}).to_list(length=None)
        # FF-06-R005: an assignment stays on a merged profile, but choosing it would bill new work to that profile.
        named = sorted({row['horse_id'] for row in assignments if row.get('horse_id')})
        merged = {h['id'] for h in await db.horses.find(barn_filter(user, {'id': {'$in': named}, 'lifecycle_state': 'merged'}),
                                                        {'_id': 0, 'id': 1}).to_list(length=None)} if named else set()
        for row in assignments:
            payer = names.get(row['payer_user_id'])
            if not _active(row) or not payer or row.get('horse_id') in merged:
                continue
            if draft_only:
                binding = {"owner_id": payer["id"], "payer_assignment_id": row["id"],
                    "payer_assignment_version": row["version"], "billing_agreement_id": row["source_reference"],
                    **{field: row.get(field) for field in SUBJECT_FIELDS}}
                try:
                    await resolve_assignment(db, user, binding)
                except HTTPException:
                    continue
            rows.append({**{k: payer.get(k) for k in ('id', 'full_name', 'email', 'role')},
                         'payer_user_id': payer['id'], 'payer_assignment_id': row['id'], 'payer_assignment_version': row['version'],
                         **{field: row.get(field) for field in SUBJECT_FIELDS},
                         'billing_agreement_id': row['source_reference'], 'reviewed_terms': row['reviewed_terms'],
                         'effective_from': row['effective_from'], 'effective_through': row.get('effective_through')})
    return [{k: v for k, v in row.items() if k not in {'email', 'reviewed_terms'}} for row in rows] if draft_only else rows
