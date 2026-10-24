from pathlib import Path
import json, uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorCollection
from test_admin_action_claims_p01e2 import actor, _hdr, _fault, _provider, _ledger
from test_admin_audit_p01e2 import _Flaky
from core import barn_platform_fee as bf, audit, admin_action_claims as claims
from routes import admin_billing_actions as billing
R=Path('/private/tmp/equinesync-pr487-10216db/evidence/root')
def save(name,obj): (R/(name+'.json')).write_text(json.dumps(obj,indent=2,default=str))

@pytest.mark.parametrize('mode',['scheduled','default'])
@pytest.mark.parametrize('legacy_plan',[False,True])
def test_barn_defaults_frozen_and_legacy_never_invented(actor,monkeypatch,mode,legacy_plan):
    moment=[datetime.now(timezone.utc)]
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None): return moment[0]
    monkeypatch.setattr(billing,'datetime',Clock)
    monkeypatch.setenv(bf.ENV_BPS,'75');monkeypatch.setenv(bf.ENV_CAP_CENTS,'2500')
    barn='review-'+uuid.uuid4().hex;row={'id':barn,'name':'Synthetic review barn'}
    if mode=='default':row[bf.POLICY_FIELD]={'mode':'override','bps':40,'cap_cents':900,'effective_from':None}
    actor.db.barns.insert_one(row)
    body={'mode':'default','reason':'synthetic default transition'} if mode=='default' else {'mode':'override','bps':50,'cap_cents':1000,'reason':'synthetic scheduled transition','effective_from':(moment[0]+timedelta(minutes=30)).isoformat()}
    url=f'/api/admin/billing/barns/{barn}/platform-fee';headers=_hdr(actor,'barn-'+uuid.uuid4().hex)
    _fault(monkeypatch,'barns',mode='after')
    first=actor.raw.put(url,headers=headers,json=body);assert first.status_code==503,first.text
    aid=first.json()['detail']['action_id'];claim=actor.db.admin_action_claims.find_one({'action_id':aid})
    frozen=claim['plan']['historical_effective'];assert (frozen['bps'],frozen['cap_cents'])==(75,2500)
    # Compatibility fixture: before this delta the same persisted plan lacked this new field.
    if legacy_plan:actor.db.admin_action_claims.update_one({'action_id':aid},{'$unset':{'plan.historical_effective':''}})
    moment[0]+=timedelta(hours=1)
    monkeypatch.setenv(bf.ENV_BPS,'100');monkeypatch.setenv(bf.ENV_CAP_CENTS,'3000')
    retry=actor.raw.put(url,headers=headers,json=body);assert retry.status_code==200,retry.text
    entry=actor.db.billing_actions.find_one({'audit_action_id':aid},{'_id':0})
    replay=actor.raw.put(url,headers=headers,json=body);assert replay.status_code==200
    assert actor.db.billing_actions.count_documents({'audit_action_id':aid})==1
    assert replay.json()['action']==retry.json()['action']
    assert entry['historical_terms_recorded'] is (not legacy_plan)
    assert entry['created_at']==claim['plan']['now']
    if legacy_plan:
        assert all(entry[k] is None for k in ['effective_bps','effective_cap_cents','effective_mode','scheduled'])
    else:
        assert (entry['effective_bps'],entry['effective_cap_cents'])==(75,2500)
        assert entry['scheduled'] is (mode=='scheduled')
    current=retry.json()['current']['effective'];assert current['bps']==(50 if mode=='scheduled' else 100)
    save('barn_'+mode+'_legacy_'+str(legacy_plan),{'statuses':[first.status_code,retry.status_code,replay.status_code],'frozen_original':frozen,'legacy_plan':legacy_plan,'entry':entry,'current':current,'ledger_count':1})

@pytest.mark.parametrize('legacy_plan',[False,True])
def test_provider_frozen_rate_and_legacy_unknown(actor,monkeypatch,legacy_plan):
    uid,url=_provider(actor.db);headers=_hdr(actor,'provider-'+uuid.uuid4().hex)
    body={'tier':'pro','reason':'synthetic rate transition'}
    _fault(monkeypatch,'users',mode='after')
    first=actor.raw.put(url,headers=headers,json=body);assert first.status_code==503,first.text
    aid=first.json()['detail']['action_id'];claim=actor.db.admin_action_claims.find_one({'action_id':aid})
    original=claim['plan']['effective_bps']
    if legacy_plan:actor.db.admin_action_claims.update_one({'action_id':aid},{'$unset':{'plan.effective_bps':''}})
    # Simulate a later resolver version; historical evidence must not use it.
    monkeypatch.setattr(billing,'effective_fee_bps',lambda tier,override:777)
    retry=actor.raw.put(url,headers=headers,json=body);assert retry.status_code==200,retry.text
    entry=_ledger(actor.db,uid)[0]
    assert entry['historical_terms_recorded'] is (not legacy_plan)
    assert entry['effective_bps']==(None if legacy_plan else original)
    assert retry.json()['current']['effective_bps']==777
    save('provider_legacy_'+str(legacy_plan),{'statuses':[first.status_code,retry.status_code],'legacy_plan':legacy_plan,'original_rate':original,'entry':entry,'current':retry.json()['current']})

@pytest.mark.parametrize('store_down',[False,True])
@pytest.mark.parametrize('with_key',[False,True])
def test_seed_refusal_never_issues_destructive_write(actor,monkeypatch,store_down,with_key):
    monkeypatch.setenv('ALLOW_SEED_ROUTE','true')
    old=ObjectId.from_datetime(datetime.now(timezone.utc)-timedelta(seconds=30));late=ObjectId.from_datetime(datetime.now(timezone.utc)-timedelta(seconds=10))
    actor.db.horses.insert_one({'_id':old,'id':'old-review-row'})
    actor.db.audit_log.insert_one({'id':'preexisting-history','action':'review.previous'})
    deletes=[]
    async def forbidden(self,*args,**kwargs):
        deletes.append({'collection':self.name,'args':args}); raise AssertionError('refused reset issued a delete')
    monkeypatch.setattr(AsyncIOMotorCollection,'delete_many',forbidden)
    monkeypatch.setattr(AsyncIOMotorCollection,'delete_one',forbidden)
    if store_down:
        flaky=_Flaky(audit.db.audit_log);flaky.refuse=True;monkeypatch.setattr(audit,'db',SimpleNamespace(audit_log=flaky))
    headers=_hdr(actor,'seed-'+uuid.uuid4().hex) if with_key else actor.headers
    first=actor.raw.post('/api/seed',headers=headers,json={'confirm':'SEED'})
    actor.db.horses.insert_one({'_id':late,'id':'inserted-after-refusal','created_at':datetime.now(timezone.utc).isoformat()})
    retry=actor.raw.post('/api/seed',headers=headers,json={'confirm':'SEED'})
    assert first.status_code==retry.status_code==409,(first.text,retry.text)
    assert first.json()['detail']['code']==retry.json()['detail']['code']=='starter_reset_unavailable'
    assert deletes==[] and actor.db.horses.count_documents({})==2
    assert actor.db.audit_log.find_one({'id':'preexisting-history'})
    assert actor.db[claims.COLLECTION].count_documents({'action':'admin.seed'})==0
    assert actor.db.audit_log.count_documents({'action':{'$in':['admin.seed.intent','admin.seed']}})==0
    rows=list(actor.db.audit_log.find({'action':'admin.seed.attempt'},{'_id':0}))
    if not store_down:
        assert len(rows)==2 and all(x['outcome']=='denied' and x['status_code']==409 for x in rows)
    else:assert rows==[]
    save('seed_key_'+str(with_key)+'_down_'+str(store_down),{'statuses':[first.status_code,retry.status_code],'destructive_calls':deletes,'horses_remaining':2,'claims':0,'intent_and_outcome_rows':0,'attempt_rows':len(rows),'denial_persistence_confirmed':not store_down})
