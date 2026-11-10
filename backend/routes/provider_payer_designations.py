"""Owner-made provider payer designations (FF-27-R010). Every route is 404
while ``PROVIDER_FEATURES=payer_designation`` is off. No provider or payment
effects: a designation only decides who reads and pays later invoices."""
from datetime import date
from typing import Literal, Optional
from uuid import uuid4
import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from pymongo.errors import DuplicateKeyError

from core import billing_access
from core import billing_responsibility as br
from core import provider_payer_designation as ppd
from core.provider_access import PROVIDER_ROLES
from core.tenancy import barn_filter, find_barn_doc, resolve_barn_id


class DesignationIn(BaseModel):
    request_id: str = Field(min_length=12, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    horse_id: str = Field(min_length=1, max_length=100)
    provider_user_id: str = Field(min_length=1, max_length=100)
    payer_kind: Literal['user', 'facility']
    payer_user_id: Optional[str] = Field(None, min_length=1, max_length=100)
    effective_from: date
    effective_through: Optional[date] = None

    @model_validator(mode='after')
    def validate_payer(self):
        if (self.payer_kind == 'user') != bool(self.payer_user_id):
            raise ValueError('Name the adult payer, or choose the barn without naming a person')
        if self.effective_through and self.effective_through < self.effective_from:
            raise ValueError('The designation must end after it starts')
        return self


class AcceptanceIn(BaseModel):
    version: int = Field(gt=0)
    accept_responsibility: bool


class RevokeIn(BaseModel):
    version: int = Field(gt=0)
    reason: str = Field(min_length=3, max_length=500)


def _require_enabled():
    if not ppd.enabled():
        raise HTTPException(404, 'Not found')


def build_router(*, db, get_current_user):
    router = APIRouter()

    @router.get('/billing/provider-payer-designations')
    async def list_designations(user=Depends(get_current_user)):
        _require_enabled()
        billing_access.require_not_minor(user)
        who = [{'owner_id': user['id']}, {'payer_kind': 'user', 'payer_id': user['id']}]
        if user.get('role') in ppd.FACILITY_PAYER_ROLES:
            who.append({'payer_kind': 'facility', 'payer_id': resolve_barn_id(user)})
        if ppd.co_owners_decide():
            # C98: every owner of a horse sees, and may end, the current owner's designations for it, whoever made
            # them; not a previous owner's (owner_id pins each clause to the horse's owner now). The owner check runs
            # only on horses that have ever had a designation, not on every horse in the barn.
            designated = await db[ppd.COLLECTION].distinct('horse_id', barn_filter(user, {}))
            for horse in await db.horses.find(barn_filter(user, {'id': {'$in': designated}}), {'_id': 0}).to_list(length=None):
                if horse.get('owner_id') and await ppd.decides_for_horse(db, user, horse):
                    who.append({'horse_id': horse['id'], 'owner_id': horse['owner_id']})
        return await db[ppd.COLLECTION].find(barn_filter(user, {'$or': who}), {'_id': 0, 'open_key': 0, 'create_request_hash': 0}
                                             ).sort('created_at', -1).to_list(length=None)

    @router.post('/billing/provider-payer-designations')
    async def create(body: DesignationIn, user=Depends(get_current_user)):
        _require_enabled()
        billing_access.require_not_minor(user)
        if not await ppd.owner_may_act(db, user):
            raise HTTPException(403, 'Adult billing eligibility is required to designate a payer')
        horse = await db.horses.find_one(barn_filter(user, {'id': body.horse_id}), {'_id': 0})
        if not horse or not horse.get('owner_id') or not await ppd.decides_for_horse(db, user, horse):
            raise HTTPException(404, 'Horse not found')
        provider = await db.users.find_one({'id': body.provider_user_id, 'role': {'$in': sorted(PROVIDER_ROLES)}},
                                           {'_id': 0, 'id': 1, 'full_name': 1, 'email': 1})
        if not provider:
            raise HTTPException(404, 'Provider not found')
        barn_id = resolve_barn_id(user)
        if body.payer_kind == 'user':
            if body.payer_user_id == horse['owner_id']:  # the horse's owner pays by default, whoever designates (C96)
                raise HTTPException(409, 'You already pay this provider by default' if horse['owner_id'] == user['id']
                                    else "The horse's owner already pays this provider by default")
            payer = await br.require_adult(db, user, body.payer_user_id)
            payer_id, payer_name = payer['id'], payer.get('full_name')
        else:
            barn = await find_barn_doc(db, barn_id, {'_id': 0, 'name': 1, 'status': 1}) or {}
            if barn.get('status') == 'disabled':
                raise HTTPException(409, 'Facility unavailable')
            payer_id, payer_name = barn_id, barn.get('name') or 'Current facility'
        terms = body.model_dump(mode='json', exclude={'request_id'})
        payload_hash = hashlib.sha256(json.dumps(terms, sort_keys=True).encode()).hexdigest()
        request_key = hashlib.sha256(f"{barn_id}:{user['id']}:{body.request_id}".encode()).hexdigest()
        row = {'id': str(uuid4()), 'barn_id': barn_id, 'horse_id': horse['id'], 'horse_name': horse.get('name'),
               'provider_user_id': provider['id'], 'provider_name': provider.get('full_name') or provider.get('email'),
               'owner_id': horse['owner_id'], 'payer_kind': body.payer_kind, 'payer_id': payer_id, 'payer_name': payer_name,
               'effective_from': terms['effective_from'], 'effective_through': terms.get('effective_through'),
               'version': 1, 'status': 'pending', 'actions': sorted(ppd.ACTIONS), 'accepted_version': None,
               'created_at': br.now(), 'created_by': user['id'], 'legal_signature_claim': False}
        await ppd.ensure_indexes(db)
        # A designation the previous owner left open ends with the sale.
        await ppd.lapse_if_owner_changed(db, await db[ppd.COLLECTION].find_one(
            {'open_key': ppd.open_key(barn_id, horse['id'], provider['id'])}, {'_id': 0}), horse)
        try:
            await db[ppd.COLLECTION].insert_one({**row, '_id': request_key, 'create_request_hash': payload_hash,
                                                 'open_key': ppd.open_key(barn_id, horse['id'], provider['id'])})
        except DuplicateKeyError:
            prior = await db[ppd.COLLECTION].find_one({'_id': request_key, 'barn_id': barn_id, 'created_by': user['id']},
                                                      {'_id': 0, 'open_key': 0})
            if prior is None:
                raise HTTPException(409, 'This provider already has an open payer designation for this horse; revoke it first') from None
            if prior.pop('create_request_hash', None) != payload_hash:
                raise HTTPException(409, 'This designation request was already used with different terms') from None
            return prior
        return row

    @router.post('/billing/provider-payer-designations/{designation_id}/accept')
    async def accept(designation_id: str, body: AcceptanceIn, user=Depends(get_current_user)):
        _require_enabled()
        if not body.accept_responsibility:
            raise HTTPException(422, 'Review and explicitly accept paying this provider for this horse')
        scope = barn_filter(user, {'id': designation_id, 'version': body.version})
        row = await db[ppd.COLLECTION].find_one(scope, {'_id': 0, 'open_key': 0, 'create_request_hash': 0})
        if not row or not await ppd.acts_for_payer(db, user, row.get('payer_kind'), row.get('payer_id')):
            raise HTTPException(404, 'Designation not found')
        if row.get('status') == 'active' and row.get('accepted_version') == body.version:
            return row
        if row.get('status') != 'pending':
            raise HTTPException(409, 'Designation changed; review the current version')
        result = await db[ppd.COLLECTION].update_one({**scope, 'status': 'pending'}, {'$set': {
            'status': 'active', 'accepted_version': body.version, 'accepted_by': user['id'], 'accepted_at': br.now(),
            'acceptance_statement': "I reviewed and accept paying this provider's invoices for this horse"}})
        if not result.matched_count:
            raise HTTPException(409, 'Designation changed; review the current version')
        return await db[ppd.COLLECTION].find_one(scope, {'_id': 0, 'open_key': 0, 'create_request_hash': 0})

    @router.post('/billing/provider-payer-designations/{designation_id}/revoke')
    async def revoke(designation_id: str, body: RevokeIn, user=Depends(get_current_user)):
        _require_enabled()
        billing_access.require_not_minor(user)
        scope = barn_filter(user, {'id': designation_id, 'version': body.version, 'status': {'$in': ['pending', 'active']}})
        row = await db[ppd.COLLECTION].find_one(scope, {'_id': 0})
        # The horse owner it belongs to (row.owner_id; with C98 on, any one of that horse's owners), or the payer it
        # names, may end it. created_by and revoked_by name who acted.
        owner_side = bool(row) and row.get('owner_id') == user['id']
        if row and not owner_side and ppd.co_owners_decide():
            horse = await db.horses.find_one(barn_filter(user, {'id': row.get('horse_id')}), {'_id': 0})
            owner_side = (bool(horse) and horse.get('owner_id') == row.get('owner_id')
                          and await ppd.decides_for_horse(db, user, horse))
        if not row or (not owner_side and not await ppd.acts_for_payer(db, user, row.get('payer_kind'), row.get('payer_id'))):
            raise HTTPException(404, 'Designation not found')
        result = await db[ppd.COLLECTION].update_one(scope, {'$set': {'status': 'revoked', 'revoked_at': br.now(),
            'revoked_by': user['id'], 'revocation_reason': body.reason}, '$unset': {'open_key': ''}, '$inc': {'version': 1}})
        if not result.matched_count:
            raise HTTPException(409, 'Designation changed or was already revoked')
        return {'status': 'revoked'}

    return router
