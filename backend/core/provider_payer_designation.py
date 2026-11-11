"""Provider invoice payer designation (FF-27-R010; QR-009 extended, QR-004).

The horse owner is the default payer for a provider's invoices on that horse.
The owner may designate another adult, or the barn if it agrees, for one
provider. The named adult (or a barn owner or manager, for the barn) accepts an
immutable version, and authority is re-read on every read and pay, as in
``core.billing_responsibility``. A guardian link alone grants nothing.

A designation that no longer holds (revoked, expired, superseded, a payer who
is no longer an adult or no longer current in the barn, or a new horse owner)
hands the invoice back to the owner, so an open invoice always has someone able
to pay it. The designated person then loses read and pay at once.

Who decides (founder C98, 4 Nov 2026): any one of a horse's owners designates
or ends a payer, and the history names who (``created_by``, ``revoked_by``); a
minor owner's guardian acts for them (C104). The designation stays the horse
owner's (``owner_id`` is the horse's), so it holds while that owner does. Behind
``FINANCE_FEATURES=co_owner_payers``; off, only the horse's ``owner_id`` decides.

Behind ``PROVIDER_FEATURES=payer_designation``; off, the owner is the payer.
Designations are stored apart from ``billing_responsibilities`` so no facility
issuer path (list, revoke, payer choices, payer changes) can see or end one.
"""
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import billing_access, billing_age, provider_features
from core import billing_responsibility as br
from core.tenancy import find_barn_doc, resolve_barn_id

FEATURE = 'payer_designation'
COLLECTION = 'provider_payer_designations'
PAYER_KINDS = frozenset({'user', 'facility'})
# Who may accept for, and pay as, the barn when the barn is the payer.
FACILITY_PAYER_ROLES = br.ISSUER_ROLES
ACTIONS = br.ACTIONS
STAMP_FIELDS = ('payer_kind', 'payer_id', 'payer_name', 'payer_designation_id', 'payer_designation_version')


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def open_key(barn_id: str, horse_id: str, provider_user_id: str) -> str:
    """One pending or active designation per barn, horse and provider."""
    return f'{barn_id}:{horse_id}:{provider_user_id}'


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index('id', unique=True, name='ppd_id')
    await db[COLLECTION].create_index('open_key', unique=True, sparse=True, name='ppd_one_open')


def _context(barn_id: str) -> Dict[str, Any]:
    # br.require_adult checks membership in resolve_barn_id(context).
    return {'barn_id': barn_id}


async def payer_holds(db, row: Dict[str, Any]) -> bool:
    """The designated payer may still pay in the designation's barn."""
    if row.get('payer_kind') == 'facility':
        if row.get('payer_id') != row.get('barn_id'):
            return False
        barn = await find_barn_doc(db, row['barn_id'], {'_id': 0, 'id': 1, 'status': 1})
        return barn is not None and barn.get('status') != 'disabled'
    try:
        await br.require_adult(db, _context(row['barn_id']), row.get('payer_id'))
    except HTTPException:
        return False
    return True


async def _holding(db, row: Optional[Dict[str, Any]], horse: Optional[Dict[str, Any]], provider_user_id: str) -> bool:
    return bool(row and horse and br._active(row) and set(ACTIONS) <= set(row.get('actions') or [])
                and row.get('horse_id') == horse.get('id') and row.get('barn_id') == horse.get('barn_id')
                and row.get('owner_id') == horse.get('owner_id') and row.get('provider_user_id') == provider_user_id
                and await payer_holds(db, row))


async def lapse_if_owner_changed(db, row: Optional[Dict[str, Any]], horse: Optional[Dict[str, Any]]) -> bool:
    """A designation belongs to the owner who made it. Once the horse has a
    different owner it ends for good: it frees the open slot for the new owner
    and cannot revive if ownership later returns."""
    if (not row or not horse or not horse.get('owner_id') or row.get('status') not in ('pending', 'active')
            or row.get('horse_id') != horse.get('id') or row.get('barn_id') != horse.get('barn_id')
            or row.get('owner_id') == horse.get('owner_id')):
        return False
    # Not pinned to the read status: an accept racing this still ends.
    await db[COLLECTION].update_one({'id': row['id'], 'owner_id': row['owner_id'], 'status': {'$in': ['pending', 'active']}},
        {'$set': {'status': 'lapsed', 'lapsed_at': br.now(), 'lapse_reason': 'horse_owner_changed'},
         '$unset': {'open_key': ''}, '$inc': {'version': 1}})
    return True


def _owner_basis(owner_id: Optional[str], owner_name: Optional[str] = None) -> Dict[str, Any]:
    return {'basis': 'default_owner', 'payer_kind': 'user', 'payer_id': owner_id, 'payer_name': owner_name,
            'payer_designation_id': None, 'payer_designation_version': None}


def _designated_basis(row: Dict[str, Any]) -> Dict[str, Any]:
    return {'basis': 'designated', 'payer_kind': row['payer_kind'], 'payer_id': row['payer_id'],
            'payer_name': row.get('payer_name'), 'payer_designation_id': row['id'],
            'payer_designation_version': row['version']}


def basis_ref(basis: Dict[str, Any]) -> str:
    if basis['basis'] == 'designated':
        return f"designated:{basis['payer_designation_id']}:{basis['payer_designation_version']}"
    return 'default_owner'


async def provider_payer(db, user, *, horse: Dict[str, Any], provider_user_id: str) -> Dict[str, Any]:
    """Who pays a new invoice from this provider for this horse. ``user`` is
    the issuing provider; the payer is resolved in the horse's barn, not the
    provider's. Stamp every key except ``basis`` on the invoice at issue."""
    owner = await db.users.find_one({'id': horse.get('owner_id')}, {'_id': 0, 'full_name': 1}) or {}
    default = _owner_basis(horse.get('owner_id'), owner.get('full_name'))
    if not enabled() or not horse.get('owner_id'):
        return default
    row = await db[COLLECTION].find_one({'open_key': open_key(horse.get('barn_id'), horse.get('id'), provider_user_id)}, {'_id': 0})
    if await lapse_if_owner_changed(db, row, horse):
        return default
    return _designated_basis(row) if await _holding(db, row, horse, provider_user_id) else default


async def current_basis(db, invoice: Dict[str, Any]) -> Dict[str, Any]:
    """The invoice's payer now: its stamped designation while that still
    holds, otherwise the horse owner on the invoice."""
    default = _owner_basis(invoice.get('owner_id'))
    if not enabled() or not invoice.get('payer_designation_id'):
        return default
    row = await db[COLLECTION].find_one({'id': invoice['payer_designation_id'], 'barn_id': invoice.get('barn_id')}, {'_id': 0})
    horse = await db.horses.find_one({'id': invoice.get('horse_id'), 'barn_id': invoice.get('barn_id')},
                                     {'_id': 0, 'id': 1, 'barn_id': 1, 'owner_id': 1})
    if await lapse_if_owner_changed(db, row, horse):
        return default
    if (not row or row.get('version') != invoice.get('payer_designation_version')
            or row.get('owner_id') != invoice.get('owner_id')
            or row.get('payer_kind') != invoice.get('payer_kind') or row.get('payer_id') != invoice.get('payer_id')
            or not await _holding(db, row, horse, invoice.get('provider_user_id'))):
        return default
    return _designated_basis(row)


def co_owners_decide(env=None) -> bool:
    from core import finance_features  # read when used: harnesses stub core modules
    return finance_features.enabled(finance_features.CO_OWNER_PAYERS, env)


async def decides_for_horse(db, user, horse: Optional[Dict[str, Any]]) -> bool:
    """This person may designate or end a payer for this horse's provider invoices: any one of its owners, by its owner
    fields or an owner record, or a minor owner's guardian, never someone the owner removed (founder C98, C104;
    ``horse_ledger_grants.decides_as_owner``, as for a provider handover). Off, only the horse's ``owner_id``."""
    if not horse or not user.get('id'):
        return False
    if not co_owners_decide():
        return horse.get('owner_id') == user['id']
    from core import horse_ledger_grants as hlg
    return await hlg.decides_as_owner(db, user, horse)


# Owner-record links a candidate search reads: RECORD_PEOPLE_FIELDS plus the paying-account link, wider than the
# rule on purpose (decides_for_horse then refuses an account link), so the search never hides a horse from an owner.
_RECORD_LINK_FIELDS = ('user_id', 'owner_user_id', 'account_user_id', 'linked_user_id', 'user_ids')


async def decided_horses(db, user, barn_id: Optional[str]) -> List[Dict[str, Any]]:
    """With C98 on, the barn's horses this person may designate a payer for (``decides_for_horse``); off, none.
    Candidates come from the owner side's own paths, read as widely as the rule (named on the horse; on an owner
    record the horse names, in any barn; a minor owner's guardian), and each candidate is then decided by the rule
    itself, so the search costs the person's own horses, not the barn's. A horse whose owner_id is this person is
    left out: both callers already read those by owner_id, and deciding it again only costs queries."""
    uid = user.get('id')
    if not co_owners_decide() or not uid or not barn_id:
        return []
    from core import care_item_instructions as cii  # read when used: harnesses stub core modules
    from core import leasee_grants as owners
    records = [r['id'] for r in await db.owners.find({'$or': [{f: uid} for f in _RECORD_LINK_FIELDS]},
                                                     {'_id': 0, 'id': 1}).to_list(length=None) if r.get('id')]
    names = [uid, *records]
    clauses: List[Dict[str, Any]] = [{f: {'$in': names}} for f in (*owners.OWNER_FIELDS, *owners.OWNER_LIST_FIELDS)]
    guarded = await cii.guardian_horse_ids(db, user, barn_id)
    if guarded:
        clauses.append({'id': {'$in': guarded}})
    horses = await db.horses.find({'barn_id': barn_id, '$or': clauses}, {'_id': 0}).to_list(length=None)
    return [h for h in horses if h.get('owner_id') and h['owner_id'] != uid and await decides_for_horse(db, user, h)]


async def _owner_side_of_invoice(db, user, invoice: Dict[str, Any], decided: Optional[set] = None) -> bool:
    """The invoice's owner; with C98 on, also anyone who decides for its horse while the horse is still that
    owner's (an invoice issued before a sale, or before owner_id moved, stays with the owner it was issued to).
    ``decided``: the (horse id, owner id) pairs a list already decided for this person (``decided_horses``), so a
    list decides each horse once, not once per invoice."""
    if user.get('id') and user.get('id') == invoice.get('owner_id'):
        return True
    if not co_owners_decide() or not invoice.get('horse_id') or not invoice.get('owner_id'):
        return False
    if decided is not None:
        return (invoice['horse_id'], invoice['owner_id']) in decided
    horse = await db.horses.find_one({'id': invoice['horse_id'], 'barn_id': invoice.get('barn_id')}, {'_id': 0})
    return bool(horse) and horse.get('owner_id') == invoice['owner_id'] and await decides_for_horse(db, user, horse)


async def owner_may_act(db, user) -> bool:
    # The same bar /billing/my-provider-invoices has always applied.
    if billing_access.is_minor_account(user):
        return False
    return user.get('role') in billing_access.PAYER_ROLES or await billing_age.eligible(db, user)


async def acts_for_payer(db, user, payer_kind: str, payer_id: Optional[str]) -> bool:
    """This person may accept for, or pay as, a designated payer now."""
    if billing_access.is_minor_account(user):
        return False
    if payer_kind == 'facility':
        return (user.get('role') in FACILITY_PAYER_ROLES and resolve_barn_id(user) == payer_id
                and await billing_age.eligible(db, user))
    if user.get('id') != payer_id:
        return False
    try:
        await br.require_adult(db, user, user['id'])
    except HTTPException:
        return False
    return True


async def _is_payer(db, user, basis: Dict[str, Any]) -> bool:
    if basis['basis'] == 'default_owner':
        return user.get('id') == basis['payer_id'] and await owner_may_act(db, user)
    return await acts_for_payer(db, user, basis['payer_kind'], basis['payer_id'])


async def provider_invoice_access(db, user, invoice: Dict[str, Any], *,
                                  decided: Optional[set] = None) -> Optional[Dict[str, Any]]:
    """What this person may do with a provider invoice now; None is no access.
    The issuing provider's own access is decided by the provider routes."""
    if (not invoice or invoice.get('status') == 'draft' or invoice.get('barn_id') != resolve_barn_id(user)
            or billing_access.is_minor_account(user)):
        return None
    basis = await current_basis(db, invoice)
    view = {**{k: basis[k] for k in ('basis', 'payer_kind', 'payer_id', 'payer_name')}, 'basis_ref': basis_ref(basis)}
    if await _is_payer(db, user, basis):
        return {**view, 'access': 'payer', 'can_pay': True}
    if await _owner_side_of_invoice(db, user, invoice, decided) and await owner_may_act(db, user):
        # The owner keeps the welfare view and sees who pays, without checkout; with C98 on, so does each owner
        # who may choose that payer (a co-owner, an owner record's people, a minor owner's guardian).
        return {**view, 'access': 'owner_view', 'can_pay': False}
    return None


async def require_provider_invoice_payer(db, user, invoice: Dict[str, Any], *,
                                         expected_basis_ref: Optional[str] = None) -> Dict[str, Any]:
    access = await provider_invoice_access(db, user, invoice)
    if not access:
        raise HTTPException(404, 'Invoice not found')
    if not access['can_pay']:
        raise HTTPException(403, 'Another adult pays this invoice')
    if expected_basis_ref is not None and expected_basis_ref != access['basis_ref']:
        raise HTTPException(409, 'Who pays this invoice changed; refresh and review it before paying')
    return access


async def visible_provider_invoices(db, user, extra_query: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Non-draft provider invoices this person may see in their current
    barn, each with ``payer_access`` attached."""
    if billing_access.is_minor_account(user):
        return []
    barn_id = resolve_barn_id(user)
    who = [{'owner_id': user.get('id')}]
    decided: Optional[set] = None
    if enabled():
        who.append({'payer_kind': 'user', 'payer_id': user.get('id')})
        if user.get('role') in FACILITY_PAYER_ROLES:
            who.append({'payer_kind': 'facility', 'payer_id': barn_id})
        # C98: the horses this person decides for, each pinned to its current owner (never a previous owner's),
        # decided once here and handed to each row's access check.
        decided = {(h['id'], h['owner_id']) for h in await decided_horses(db, user, barn_id)}
        who += [{'horse_id': hid, 'owner_id': oid} for hid, oid in sorted(decided)]
    query = {'$and': [extra_query or {}, {'barn_id': barn_id, 'status': {'$ne': 'draft'}, '$or': who}]}
    rows = await db.provider_invoices.find(query, {'_id': 0}).sort('created_at', -1).to_list(length=None)
    visible = []
    for row in rows:
        access = await provider_invoice_access(db, user, row, decided=decided)
        if access:
            visible.append({**row, 'payer_access': access})
    return visible
