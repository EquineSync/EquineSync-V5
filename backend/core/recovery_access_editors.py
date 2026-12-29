"""Raw drafts for explicit access decisions; preservation is never consent."""
from fastapi import HTTPException
from core.tenancy import resolve_barn_id
from core import barn_scope, horse_ledger_grants as hlg, leasee_grants as lg

FORMS = {
    'access_barn': {'invoiceTrainer', 'coverTrainer', 'draftStaff'},
    'access_delegation': {'to_user_id', 'capabilities', 'ends_at', 'reason', 'revokeId', 'revokeReason'},
    'access_guardian': {'editing', 'picked', 'disputed', 'reason', 'evidence', 'liftId', 'liftReason'},
    'access_contact': {'scope', 'adult_user_id', 'reason'},
    'access_ledger': {'grant', 'revokeFor', 'revokeReason', 'extendFor', 'extendTo', 'removal', 'approveFor', 'successor', 'listing'},
    'access_sharing': {'groups'},
    'access_lease': {'grant', 'revokeFor', 'revokeReason', 'termsFor', 'termsDraft'},
    'access_report': {'details', 'about', 'studentId', 'guardianId', 'anonymous'},
    'access_report_close': {'outcome', 'note'},
    'access_guardian_selection': {'studentId'},
    'access_contact_selection': {'studentId'},
}


def deny(status=403):
    raise HTTPException(status, 'This access editor is not available in the current context.')


async def authorize(db, user, context):
    name = context['adapter'].removeprefix('care_editor_')
    subject, barn = context['subject_id'], resolve_barn_id(user)
    if context.get('record_id') is not None: deny(422)
    if name in {'access_barn', 'access_delegation', 'access_report', 'access_guardian_selection', 'access_contact_selection'}:
        if subject != barn: deny()
        if name == 'access_barn' and not (barn_scope.is_barn_management(user) or user.get('role') == 'trainer'): deny()
        if name == 'access_delegation' and user.get('role') not in {'admin', 'barn_manager', 'trainer'}: deny()
        if name in {'access_guardian_selection', 'access_contact_selection'}:
            from core.minor_contact_restrictions import active_guardian_links_for
            if user.get('role') not in {'admin', 'barn_manager', 'trainer'} and not await active_guardian_links_for(db, user['id']): deny()
        return
    if name in {'access_guardian', 'access_contact'}:
        student = await db.student_profiles.find_one({'id': subject, 'barn_id': barn}, {'_id': 0})
        if not student: deny(404)
        if name == 'access_guardian':
            from routes.student_guardians import _require_student_manager
            _require_student_manager(user)
            # A person withheld from the student gets the same 404 as for a profile that isn't there.
            from core import student_reach
            if (await student_reach.withheld_from(db, user_id=user.get('id'), unread=student_reach.RIDER_UNREAD)).names(
                    profile_id=subject):
                deny(404)
        else:
            from core.minor_contact_restrictions import is_active_guardian_of
            if not await is_active_guardian_of(db, user['id'], subject): deny()
        return
    if name == 'access_report_close':
        from core.safeguarding import is_lead
        row = await db.safeguarding_reports.find_one({'id': subject, 'barn_id': barn}, {'_id': 0})
        # Never its subject, and never its reporter (lead review): neither may close or restore it, nor read its source.
        if not row or not is_lead(user) or user['id'] in (row.get('about_user_id'), row.get('reported_by_user_id')): deny(404)
        return
    horse = await db.horses.find_one({'id': subject}, {'_id': 0})
    owner = await hlg.acts_as_owner(db, user, horse)  # FF-07-R001: owner records count; a minor owner does not act
    sharing_owner = name == 'access_sharing' and hlg.is_owner_of(user, horse or {})  # horse sharing: unchanged
    if not horse or (horse.get('barn_id') != barn and not owner and not sharing_owner): deny(404)
    if hlg.is_removed_custodian(user, horse): deny()
    if name == 'access_sharing' and not hlg.is_owner_of(user, horse): deny()
    if name == 'access_ledger' and not hlg.grantor_role(user, horse, owner=owner): deny()
    if name == 'access_lease' and not lg.grantor_role(user, horse, owner=owner): deny()


async def snapshot(db, user, context):
    await authorize(db, user, context)
    name = context['adapter'].removeprefix('care_editor_')
    subject, barn = context['subject_id'], resolve_barn_id(user)
    evidence = {'role': user.get('role'), 'context': context, '_access_rows': {}}
    queries = {}
    if name == 'access_barn': queries = {'barn_privilege_grants': {'barn_id': barn}}
    elif name == 'access_delegation': queries = {'delegations': {'barn_id': barn}}
    elif name in {'access_guardian', 'access_contact'}:
        queries = {'student_profiles': {'id': subject}, 'guardian_links': {'student_profile_id': subject, 'barn_id': barn}}
        if name == 'access_contact': queries['minor_contact_restrictions'] = {'student_profile_id': subject, 'guardian_user_id': user['id']}
    elif name in {'access_ledger', 'access_sharing', 'access_lease'}:
        queries = {'horses': {'id': subject}}
        if name != 'access_sharing': queries.update({hlg.COLLECTION: {'horse_id': subject}, hlg.REMOVAL_COLLECTION: {'horse_id': subject}})
    elif name == 'access_report_close': queries = {'safeguarding_reports': {'id': subject, 'barn_id': barn}}
    else: queries = {'users': {'id': user['id'], 'barn_id': barn}}
    if name == 'access_barn' and not barn_scope.is_barn_management(user):
        queries['barn_privilege_grants']['$or'] = [{'grantor_user_id': user['id']}, {'grantee_user_id': user['id']}]
    if name == 'access_delegation' and user.get('role') not in {'admin', 'barn_manager'}:
        queries['delegations']['$or'] = [{'from_user_id': user['id']}, {'to_user_id': user['id']}]
    for collection, query in queries.items():
        rows = await db[collection].find(query, {'_id': 0}).sort('id', 1).to_list(1001)
        if len(rows) > 1000: raise HTTPException(409, 'This access inventory requires paging before editing.')
        evidence['_access_rows'][collection] = rows
    if name in {'access_ledger', 'access_lease'}:
        stubs = await _review_stubs(db, user, evidence['_access_rows'])
        if stubs: evidence['_review_stubs'] = stubs
    return evidence


async def _review_stubs(db, user, rows):
    """The move gap (the lead, 15 Nov 2026): what the review shows, in place of a ledger grant or custodian removal another
    barn wrote, to a reader who does not act as the owner; and the fence as this reader may see it. The rows themselves
    stay in the evidence, which guards the write; only the review reads these. Empty for the owner."""
    horse = (rows.get('horses') or [None])[0]
    if not horse or await hlg.acts_as_owner(db, user, horse): return {}
    stubs, hidden, shown = {}, set(), set()
    for row in rows.get(hlg.COLLECTION, []):
        if row.get('grant_type') != hlg.GRANT_TYPE: continue
        if not hlg.written_elsewhere(row, horse):
            shown.add(row.get('grantee_user_id'))
            continue
        hidden.add(row.get('grantee_user_id'))
        live = hlg.effective_status(row) in (hlg.STATUS_ACTIVE, hlg.STATUS_PENDING)   # as the listing reads it
        stub = {'grant_type': row.get('grant_type'), 'status': hlg.effective_status(row), 'written_elsewhere': True}
        stub.update({'id': row.get('id'), 'category': row.get('category'), 'redactions': row.get('redactions')} if live
                    else {'created_at': row.get('created_at')})
        stubs.setdefault(hlg.COLLECTION, {})[row.get('id')] = stub
    removals = rows.get(hlg.REMOVAL_COLLECTION, [])
    for row in removals:
        if hlg.written_elsewhere(row, horse):
            stubs.setdefault(hlg.REMOVAL_COLLECTION, {})[row.get('id')] = {
                'status': row.get('status'), 'created_at': row.get('created_at'), 'written_elsewhere': True}
    fenced, elsewhere = hlg.fence_as_read(horse, removals)
    # The viewer list by account id: only people a grant written here gives it (another barn's grantee by name only).
    viewers = list(horse.get(hlg.HORSE_FIELD) or [])
    kept = [u for u in viewers if u not in hidden or u in shown]
    if elsewhere['count'] or kept != viewers:
        stubs['horses'] = {horse.get('id'): {'removed_custodian_user_ids': fenced, 'removed_elsewhere': elsewhere,
                                             hlg.HORSE_FIELD: kept}}
    return stubs
