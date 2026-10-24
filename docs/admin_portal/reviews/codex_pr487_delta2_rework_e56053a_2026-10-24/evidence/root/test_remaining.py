import json, uuid
from pathlib import Path
from datetime import datetime, timedelta, timezone
import httpx
from test_admin_action_claims_p01e2 import actor, _ticket, _notes, _hdr, _fault
from routes import admin_billing_actions as billing
R=Path('/private/tmp/equinesync-pr487-e56053a/evidence/root')
def save(name, obj): (R/(name+'.json')).write_text(json.dumps(obj,indent=2,default=str))

def test_canonical_whole_http_response_loss_without_presubmission_key(actor,monkeypatch):
    oid,url=_ticket(actor.db)
    transport=actor.client._transport
    original=transport.handle_request
    lost=[False]
    def drop_once(request):
        response=original(request)
        if not lost[0] and request.method=='POST' and request.url.path==url:
            lost[0]=True
            response.close()
            raise httpx.ReadError('synthetic whole response lost after server completion',request=request)
        return response
    monkeypatch.setattr(transport,'handle_request',drop_once)
    error=None
    try: actor.client.post(url,headers=actor.headers,json={'body':'same intended private support note'})
    except httpx.ReadError: error='ReadError: no response body or server-generated key received'
    before=len(_notes(actor.db,oid))
    retry=actor.client.post(url,headers=actor.headers,json={'body':'same intended private support note'})
    notes=_notes(actor.db,oid)
    actions=list(actor.db.admin_action_claims.find({'resource_id':actor.db.support_tickets.find_one({'_id':oid})['id']}))
    save('canonical_response_loss',{'initial_transport_error':error,'notes_after_lost_response':before,'retry_status':retry.status_code,'notes_after_retry':len(notes),'distinct_action_ids':[r['action_id'] for r in actions],'states':[r['state'] for r in actions],'key_supplied':[r['key_supplied'] for r in actions]})
    assert error and before==1 and retry.status_code==200 and len(notes)==2
    assert len({r['action_id'] for r in actions})==2

def test_client_known_key_is_safe_under_same_whole_response_loss(actor,monkeypatch):
    oid,url=_ticket(actor.db)
    original=actor.client._transport.handle_request
    lost=[False]
    def drop_once(request):
        response=original(request)
        if not lost[0] and request.method=='POST' and request.url.path==url:
            lost[0]=True; response.close(); raise httpx.ReadError('synthetic whole response lost',request=request)
        return response
    monkeypatch.setattr(actor.client._transport,'handle_request',drop_once)
    headers=_hdr(actor,'review-client-known-'+uuid.uuid4().hex)
    try: actor.client.post(url,headers=headers,json={'body':'same intended private support note'})
    except httpx.ReadError: pass
    retry=actor.client.post(url,headers=headers,json={'body':'same intended private support note'})
    save('client_key_control',{'retry_status':retry.status_code,'notes':len(_notes(actor.db,oid)),'replayed':retry.json().get('replayed')})
    assert retry.status_code==200 and len(_notes(actor.db,oid))==1 and retry.json()['replayed']

def test_scheduled_fee_resolution_changes_historical_ledger(actor,monkeypatch):
    real_datetime=datetime
    moment=[datetime.now(timezone.utc)]
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None): return moment[0]
    monkeypatch.setattr(billing,'datetime',Clock)
    scheduled=(moment[0]+timedelta(minutes=30)).isoformat()
    body={'mode':'override','bps':50,'cap_cents':1000,'effective_from':scheduled,'reason':'synthetic scheduled policy'}
    ids=['fee-control-'+uuid.uuid4().hex,'fee-lost-'+uuid.uuid4().hex]
    for barn in ids: actor.db.barns.insert_one({'id':barn,'name':'Synthetic review barn'})
    control=actor.client.put(f'/api/admin/billing/barns/{ids[0]}/platform-fee',headers=_hdr(actor,'control-'+uuid.uuid4().hex),json=body)
    assert control.status_code==200,control.text
    _fault(monkeypatch,'barns',mode='after')
    headers=_hdr(actor,'delayed-fee-'+uuid.uuid4().hex)
    first=actor.client.put(f'/api/admin/billing/barns/{ids[1]}/platform-fee',headers=headers,json=body)
    assert first.status_code==503,first.text
    aid=first.json()['detail']['action_id']
    assert actor.db.billing_actions.find_one({'audit_action_id':aid}) is None
    moment[0]+=timedelta(hours=1)
    retry=actor.client.put(f'/api/admin/billing/barns/{ids[1]}/platform-fee',headers=headers,json=body)
    assert retry.status_code==200,retry.text
    entry=actor.db.billing_actions.find_one({'audit_action_id':aid},{'_id':0})
    save('barn_historical_ledger',{'control_initial_ledger':control.json()['action'],'lost_ack_status':first.status_code,'reconciled_status':retry.status_code,'reconciled_entry':entry,'reconciliation_clock':moment[0].isoformat(),'history_entries':len(actor.db.barns.find_one({'id':ids[1]}).get('platform_fee_policy_history',[]))})
    assert control.json()['action']['scheduled'] is True and control.json()['action']['effective_bps']==75
    assert entry['scheduled'] is False and entry['effective_bps']==50
    assert entry['created_at']<scheduled

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorCollection
@pytest.mark.parametrize('schedule',['same_second_other_process','insert_during_generation','undated_string_id'])
def test_actual_mongo_seed_boundary_deletes_new_row(actor,monkeypatch,schedule):
    monkeypatch.setenv('ALLOW_SEED_ROUTE','true')
    now=datetime.now(timezone.utc)
    prefix=int(now.timestamp()).to_bytes(4,'big')
    old_id=ObjectId(prefix+b'\xff'*8)
    actor.db.horses.insert_one({'_id':old_id,'id':'old-review-horse','created_at':now.isoformat()})
    collection='owners' if schedule=='insert_during_generation' else 'horses'
    fresh_id='new-string-review' if schedule=='undated_string_id' else ObjectId(prefix+b'\x00'*8)
    fresh={'_id':fresh_id,'id':'new-during-reset','created_at':(now+timedelta(seconds=30)).isoformat()}
    if schedule=='undated_string_id': fresh.pop('created_at')
    fired=[False]
    method='find_one' if schedule=='insert_during_generation' else 'delete_many'
    original=getattr(AsyncIOMotorCollection,method)
    async def patched(self,*args,**kwargs):
        q=args[0] if args else {}
        boundary = q.get('_id')=={'$type':'objectId'} if method=='find_one' else '$or' in q
        if not fired[0] and self.name==collection and boundary:
            fired[0]=True
            await self.insert_one(dict(fresh))
        return await original(self,*args,**kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection,method,patched)
    result=actor.client.post('/api/seed',headers=_hdr(actor,'seed-bound-'+uuid.uuid4().hex),json={'confirm':'SEED'})
    survived=actor.db[collection].find_one({'_id':fresh_id}) is not None
    save('seed_'+schedule,{'schedule':schedule,'injection_fired':fired[0],'status':result.status_code,'collection':collection,'new_row_survived':survived,'new_row':fresh,'old_object_id':old_id})
    assert fired[0] and result.status_code==200 and not survived,result.text
