from pathlib import Path
import json,uuid
from datetime import datetime,timedelta,timezone
import pytest,httpx
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorCollection
from test_admin_action_claims_p01e2 import actor,_hdr,_ticket,_notes,_fault
from core import barn_platform_fee as bf
from routes import admin_billing_actions as billing
R=Path('/private/tmp/equinesync-pr487-37788f2/evidence/root')
def save(name,obj):(R/(name+'.json')).write_text(json.dumps(obj,indent=2,default=str))

@pytest.mark.parametrize('known_key',[False,True])
def test_real_transport_loss_identity_controls(actor,monkeypatch,known_key):
    oid,url=_ticket(actor.db); raw=actor.raw
    headers=_hdr(actor,'review-known-'+uuid.uuid4().hex) if known_key else actor.headers
    original=raw._transport.handle_request; lost=[False]
    def drop(request):
        response=original(request)
        if not lost[0] and request.method=='POST' and request.url.path==url:
            lost[0]=True; response.close();raise httpx.ReadError('synthetic whole response lost',request=request)
        return response
    monkeypatch.setattr(raw._transport,'handle_request',drop)
    with pytest.raises(httpx.ReadError):raw.post(url,headers=headers,json={'body':'one intended note'})
    after_first=len(_notes(actor.db,oid))
    retry=raw.post(url,headers=headers,json={'body':'one intended note'})
    after_second=len(_notes(actor.db,oid))
    save('identity_'+str(known_key),{'known_key':known_key,'notes_after_first':after_first,'notes_after_retry':after_second,'retry_status':retry.status_code,'body':retry.json()})
    if known_key:assert retry.status_code==200 and after_first==after_second==1
    else:assert retry.status_code==428 and after_first==after_second==0

@pytest.mark.parametrize('change_defaults',[False,True])
def test_barn_historical_asof_configuration(actor,monkeypatch,change_defaults):
    moment=[datetime.now(timezone.utc)]
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):return moment[0]
    monkeypatch.setattr(billing,'datetime',Clock)
    monkeypatch.setenv(bf.ENV_BPS,'75');monkeypatch.setenv(bf.ENV_CAP_CENTS,'2500')
    barn='historical-'+uuid.uuid4().hex;actor.db.barns.insert_one({'id':barn,'name':'Review synthetic barn'})
    body={'mode':'override','bps':50,'cap_cents':1000,'reason':'scheduled synthetic policy','effective_from':(moment[0]+timedelta(minutes=30)).isoformat()}
    url=f'/api/admin/billing/barns/{barn}/platform-fee';headers=_hdr(actor,'history-'+uuid.uuid4().hex)
    _fault(monkeypatch,'barns',mode='after')
    first=actor.raw.put(url,headers=headers,json=body);assert first.status_code==503,first.text
    aid=first.json()['detail']['action_id'];claim=actor.db.admin_action_claims.find_one({'action_id':aid})
    moment[0]+=timedelta(hours=1)
    if change_defaults:
        monkeypatch.setenv(bf.ENV_BPS,'100');monkeypatch.setenv(bf.ENV_CAP_CENTS,'3000')
    retry=actor.raw.put(url,headers=headers,json=body);assert retry.status_code==200,retry.text
    entry=actor.db.billing_actions.find_one({'audit_action_id':aid},{'_id':0})
    save('historical_config_'+str(change_defaults),{'config_changed_before_settlement':change_defaults,'statuses':[first.status_code,retry.status_code],'original_recorded_default':claim['plan']['previous_view']['effective'],'entry':entry,'current':retry.json()['current']['effective']})
    assert entry['scheduled'] is True
    assert (entry['effective_bps'],entry['effective_cap_cents'])==((100,3000) if change_defaults else (75,2500))
    assert claim['plan']['previous_view']['effective']['bps']==75

@pytest.mark.parametrize('schedule',['during_first_delete','late_delete_after_error'])
def test_reset_later_insert_with_preallocated_id(actor,monkeypatch,schedule):
    monkeypatch.setenv('ALLOW_SEED_ROUTE','true')
    # Both identifiers are generated before the reset; only old is inserted then.
    before=datetime.now(timezone.utc)-timedelta(seconds=10)
    old=ObjectId.from_datetime(before-timedelta(seconds=1)); delayed_id=ObjectId.from_datetime(before)
    actor.db.horses.insert_one({'_id':old,'id':'existing-before-reset'})
    inserted={};fresh={'_id':delayed_id,'id':'inserted-after-reset-start'}
    def insert_late():
        fresh['created_at']=datetime.now(timezone.utc).isoformat()
        actor.db.horses.insert_one(dict(fresh));inserted['at']=fresh['created_at']
    if schedule=='during_first_delete':
        original=AsyncIOMotorCollection.delete_many;armed=[True]
        async def patched(self,*args,**kwargs):
            if armed[0] and self.name=='horses':
                armed[0]=False;insert_late();inserted['filter']=args[0]
            return await original(self,*args,**kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection,'delete_many',patched)
    else: fault=_fault(monkeypatch,'horses',mode='before',method='delete_many')
    r=actor.raw.post('/api/seed',headers=_hdr(actor,'reset-'+uuid.uuid4().hex),json={'confirm':'SEED'})
    if schedule=='late_delete_after_error':
        assert r.status_code==503,r.text
        insert_late(); args,kwargs=fault['delayed'];inserted['filter']=args[0]
        inserted['late_deleted_count']=actor.db.horses.delete_many(*args,**kwargs).deleted_count
    else:assert r.status_code==200,r.text
    survived=actor.db.horses.find_one({'_id':delayed_id}) is not None
    save('seed_preallocated_'+schedule,{'schedule':schedule,'status':r.status_code,'late_record':fresh,'observation':inserted,'new_record_survived':survived,'old_record_removed':actor.db.horses.find_one({'_id':old}) is None})
    assert inserted and not survived
