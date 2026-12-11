import asyncio, copy, json, os, sys, uuid
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
os.environ.update(APP_ENV='test',ALLOW_SEED_ROUTE='true',JWT_SECRET='synthetic-review-secret-not-real',MONGO_URL='mongodb://127.0.0.1:1',DB_NAME='synthetic_pr487')
sys.path.insert(0,'/private/tmp/equinesync-pr487-e56053a/source/backend')
from pymongo.errors import DuplicateKeyError
from bson import ObjectId
MISSING=object()
def get(row,path,default=MISSING):
    for part in path.split('.'):
        if not isinstance(row,dict) or part not in row:return default
        row=row[part]
    return row
def put(row,path,val):
    bits=path.split('.')
    for p in bits[:-1]:row=row.setdefault(p,{})
    row[bits[-1]]=copy.deepcopy(val)
def condition(found,v):
    if not isinstance(v,dict) or not any(k.startswith('$') for k in v):return found==v or (found is MISSING and v is None)
    for op,val in v.items():
        if op=='$exists':
            if (found is not MISSING)!=val:return False
        elif op=='$in':
            if found not in val:return False
        elif op=='$not':
            if condition(found,val):return False
        elif op=='$type':
            if val=='objectId' and not isinstance(found,ObjectId):return False
        elif op in ('$lte','$lt','$gt'):
            if found is MISSING:return False
            # Mongo predicates type-bracket comparisons.
            if isinstance(found,ObjectId)!=isinstance(val,ObjectId):return False
            if op=='$lte' and not found<=val:return False
            if op=='$lt' and not found<val:return False
            if op=='$gt' and not found>val:return False
        else:raise AssertionError(('unsupported query',op,val))
    return True
def match(row,q):
    for k,v in q.items():
        if k=='$and':
            if not all(match(row,x) for x in v):return False
        elif k=='$or':
            if not any(match(row,x) for x in v):return False
        elif not condition(get(row,k),v):return False
    return True
class Cursor:
    def __init__(self,rows):self.rows=rows
    async def to_list(self,length=None):return copy.deepcopy(self.rows[:length])
    def sort(self,key,direction=None):
        pairs=key if isinstance(key,list) else [(key,direction)]
        for name,direct in reversed(pairs):self.rows.sort(key=lambda r:get(r,name,None),reverse=direct<0)
        return self
class Collection:
    def __init__(self):self.rows=[];self.fault=None;self.delayed=None;self.before_update=None;self.before_find=None;self.before_delete=None
    async def insert_one(self,row):
        d=copy.deepcopy(row);d.setdefault('_id',ObjectId())
        if any(r['_id']==d['_id'] for r in self.rows):raise DuplicateKeyError('synthetic duplicate')
        self.rows.append(d);return SimpleNamespace(acknowledged=True,inserted_id=d['_id'])
    async def find_one(self,q,projection=None,sort=None):
        if self.before_find:
            fn=self.before_find;self.before_find=None;await fn(q)
        selected=[r for r in self.rows if match(r,q)]
        if sort:selected=Cursor(selected).sort(sort).rows
        row=selected[0] if selected else None
        if row is None:return None
        if projection and any(v==1 for v in projection.values()):
            out={k:copy.deepcopy(get(row,k)) for k,v in projection.items() if v==1 and get(row,k) is not MISSING}
            if projection.get('_id',1):out['_id']=row['_id']
            return out
        return {k:copy.deepcopy(v) for k,v in row.items() if not projection or projection.get(k)!=0}
    def find(self,q,projection=None):return Cursor([r for r in self.rows if match(r,q)])
    async def update_one(self,q,update,*args,**kw):
        if self.before_update:
            fn=self.before_update;self.before_update=None;await fn(q,update)
        if self.fault=='before':
            self.fault=None;self.delayed=(copy.deepcopy(q),copy.deepcopy(update),copy.deepcopy(kw));raise ConnectionError('synthetic delayed write')
        row=next((r for r in self.rows if match(r,q)),None)
        if row is None and kw.get('upsert'):
            row={k:copy.deepcopy(v) for k,v in q.items() if not isinstance(v,dict)};row.setdefault('_id',ObjectId());self.rows.append(row)
        if row is not None:
            for k,v in update.get('$set',{}).items():put(row,k,v)
            for k,v in update.get('$inc',{}).items():put(row,k,get(row,k,0)+v)
            for k,v in update.get('$push',{}).items():
                if get(row,k) is MISSING:put(row,k,[])
                get(row,k).append(copy.deepcopy(v))
        if self.fault=='after':self.fault=None;raise ConnectionError('synthetic lost acknowledgement')
        return SimpleNamespace(matched_count=int(row is not None),acknowledged=True)
    async def update_many(self,q,update,*args,**kw):
        chosen=[r for r in self.rows if match(r,q)]
        for r in chosen:
            for k,v in update.get('$set',{}).items():put(r,k,v)
        return SimpleNamespace(matched_count=len(chosen),acknowledged=True)
    async def delete_many(self,q):
        if self.before_delete:
            fn=self.before_delete;self.before_delete=None;await fn(q)
        before=len(self.rows);self.rows[:]=[r for r in self.rows if not match(r,q)]
        return SimpleNamespace(deleted_count=before-len(self.rows),acknowledged=True)
class DB:
    def __init__(self):self.cols={}
    def __getitem__(self,k):return self.cols.setdefault(k,Collection())
    __getattr__=__getitem__
db=DB();sys.modules['core.db']=SimpleNamespace(db=db)
from fastapi import FastAPI, APIRouter
from fastapi.testclient import TestClient
from core import audit, admin_action_claims as claims
from core.audit_route import AuditedRoute, remember_user
from core.admin_editor_commands import GuardedDB
from routes import admin_billing_actions as billing, admin
from routes.admin_portal import users, support
import seed_data
actor={'id':'founder-synthetic','email':'founder@example.invalid','role':'admin','platform_role':'super_admin','_privileged_session':{'ok':True,'step_up_at':datetime.now(timezone.utc).isoformat()}}
async def current():return actor
async def labels(ids):return {}
async def seed_current(creds,request):return actor
async def track(*a,**kw):pass
app=FastAPI();app.include_router(billing.build_router(db=db,get_current_user=current),prefix='/api')
router=APIRouter(route_class=AuditedRoute)
ctx=SimpleNamespace(db=GuardedDB(db),get_current_user=remember_user(current),facility_label_map=labels)
users.register(router,ctx);support.register(router,ctx);app.include_router(router,prefix='/api')
app.include_router(admin.build_router(db=db,get_current_user=seed_current,track=track,run_seed=seed_data.run_seed),prefix='/api')
client=TestClient(app,raise_server_exceptions=False)
def add(coll,row):asyncio.run(db[coll].insert_one(row))
def response(r):return {'status':r.status_code,'body':r.json() if r.headers.get('content-type','').startswith('application/json') else r.text}
def hdr(key):return {'Idempotency-Key':key,'Authorization':'Bearer synthetic'}
def rows(action):return [copy.deepcopy(r) for r in db.audit_log.rows if r['action']==action]
report={}
# D02: earlier assignment keeps its own inputs and actor under sibling settlement.
add('users',{'id':'provider-A','role':'veterinarian','provider_billing_tier':'standard'})
db.users.fault='after';url='/api/admin/billing/providers/provider-A/fee-tier'
a=client.put(url,headers=hdr('fee-first'),json={'tier':'pro','reason':'reason-A'});assert a.status_code==503,a.text
aid=a.json()['detail']['action_id'];actor['id']='second-founder-synthetic'
b=client.put(url,headers=hdr('fee-second'),json={'tier':'standard','reason':'reason-B'});assert b.status_code==200,b.text
old_ledger=next(r for r in db.billing_actions.rows if r.get('audit_action_id')==aid)
resolution=next(r for r in rows('admin.billing.fee_tier.assign') if r['metadata'].get('phase')=='resolution' and r['metadata']['action_id']==aid)
report['D02_sibling_immutable_original']={'first':response(a),'second':response(b),'original_action_ledger':old_ledger,'original_resolution':resolution}
assert old_ledger['new_fee_tier']=='pro' and old_ledger['reason']=='reason-A' and old_ledger['performed_by']=='founder-synthetic'
assert resolution['metadata']['initiated_by']=='founder-synthetic' and resolution['metadata']['resolved_by']=='second-founder-synthetic'
# D03: delayed original cannot match after retry and later action.
actor['id']='founder-synthetic';oid=ObjectId('000000000000000000000001');add('support_tickets',{'_id':oid,'id':'ticket-delay','status':'new','internal_notes':[]})
url=f'/api/admin/portal/support/st_{oid}/status';db.support_tickets.fault='before'
a1=client.post(url,headers=hdr('status-first'),json={'status':'in_progress'});assert a1.status_code==503,a1.text
a2=client.post(url,headers=hdr('status-first'),json={'status':'in_progress'});assert a2.status_code==200,a2.text
b2=client.post(url,headers=hdr('status-second'),json={'status':'resolved'});assert b2.status_code==200,b2.text
q,u,kw=db.support_tickets.delayed;late=asyncio.run(db.support_tickets.update_one(q,u,**kw));after=asyncio.run(db.support_tickets.find_one({'_id':oid}))['status']
report['D03_late_set_fenced']={'retry':response(a2),'new_action':response(b2),'late_matched':late.matched_count,'after_late':after}
assert after=='resolved' and late.matched_count==0
# D01: fresh permission recheck on replay; completed replay does no revocation.
add('users',{'id':'target-suspend','role':'horse_owner','account_status':'active','role_status':'active'})
url='/api/admin/portal/users/target-suspend/suspend'
s1=client.post(url,headers=hdr('suspend-first'),json={});assert s1.status_code==200,s1.text
asyncio.run(db.users.update_one({'id':'target-suspend'},{'$set':{'account_status':'active'}}))
add('refresh_tokens',{'user_id':'target-suspend','revoked_at':None,'token_hash':'synthetic-new-session','created_at':datetime.now(timezone.utc).isoformat()})
actor['platform_role']='support_admin'
s2=client.post(url,headers=hdr('suspend-first'),json={});fresh=client.post(url,headers=hdr('suspend-fresh'),json={})
actor['platform_role']='super_admin';s3=client.post(url,headers=hdr('suspend-first'),json={})
refresh=asyncio.run(db.refresh_tokens.find_one({'token_hash':'synthetic-new-session'}))
report['D01_completed_suspend_authorized_readonly']={'demoted_replay':response(s2),'demoted_fresh':response(fresh),'privileged_replay':response(s3),'new_session':refresh}
assert s2.status_code==fresh.status_code==403 and s3.status_code==200 and refresh['revoked_at'] is None
# D06: uncertain actual reset held, newly created record spared.
db.barns.fault='after';add('horses',{'id':'old-horse'})
seed1=client.post('/api/seed',headers=hdr('seed-first'),json={'confirm':'SEED'});assert seed1.status_code==503,seed1.text
add('horses',{'id':'new-horse-created-after-first-reset'})
seed2=client.post('/api/seed',headers=hdr('seed-first'),json={'confirm':'SEED'})
report['D06_uncertain_seed_held']={'first':response(seed1),'retry':response(seed2),'new_horse_survived':any(r['id']=='new-horse-created-after-first-reset' for r in db.horses.rows),'seed_intents':len(rows('admin.seed.intent'))}
assert seed2.status_code==409 and report['D06_uncertain_seed_held']['new_horse_survived'] and report['D06_uncertain_seed_held']['seed_intents']==1
# Nprivacy: review note no longer on claim.
add('users',{'id':'target-note','role':'horse_owner','account_status':'active','role_status':'pending_review'})
note=client.post('/api/admin/portal/users/target-note/request-info',headers=hdr('review-note-key'),json={'review_note':'SYNTHETIC-PRIVATE-REVIEW-NOTE'});assert note.status_code==200,note.text
private_claim=next(r for r in claims._store(db).rows.values() if r['resource_id']=='target-note')
report['Nprivacy_note_excluded_from_claim']={'claim_plan':private_claim['plan']}
assert 'SYNTHETIC-PRIVATE-REVIEW-NOTE' not in str(private_claim)
# D01: completed KYC replay read-only; current pointer B unchanged.
add('users',{'id':'kyc-person','role':'veterinarian','stripe_connect_account_id':'acct_synthetic','payout_eligibility':{'status':'restricted'}})
url='/api/admin/billing/kyc/accounts/individual/kyc-person/review'
k1=client.post(url,headers=hdr('kyc-first'),json={'outcome':'needs_follow_up','note':'original review'});assert k1.status_code==200,k1.text
k2=client.post(url,headers=hdr('kyc-second'),json={'outcome':'cleared','note':'later review'});assert k2.status_code==200,k2.text
k3=client.post(url,headers=hdr('kyc-first'),json={'outcome':'needs_follow_up','note':'original review'})
pointer_after=asyncio.run(db.users.find_one({'id':'kyc-person'}))['payout_eligibility']['last_admin_action_id']
report['D01_kyc_replay_pointer_unchanged']={'first':response(k1),'second':response(k2),'replay':response(k3),'pointer':pointer_after}
assert k3.status_code==200 and pointer_after==k2.json()['action']['id'] and len(db.provider_kyc_reviews.rows)==2
# Nrewrap + D06: actual service, synthetic wrapping and keys, preserved cursor and uncertain retry held.
from routes import retention as retention_routes
from core import recovery_disposition as disposition, input_recovery
app.include_router(retention_routes.build_router(db=db,get_current_user=current),prefix='/api')
active_key=['key-two'];wrap_calls=[]
input_recovery.configuration=lambda: (active_key[0],{'key-one':'synthetic','key-two':'synthetic','key-three':'synthetic'},'synthetic-policy')
input_recovery._unwrap=lambda row,keys: b'synthetic-data-key'
def synthetic_wrap(key,row,active,kek):
    wrap_calls.append({'draft_id':row['draft_id'],'key_id':active});return {'key_id':active,'ciphertext':'synthetic-placeholder'}
input_recovery._wrap=synthetic_wrap
async def no_holds(db):return []
disposition.active_holds=no_holds
for i in [1,2]:add('private_input_recovery',{'draft_id':f'draft-{i}','state':'active','revision':1,'retention_policy_id':'synthetic-policy','wrapped_key':{'key_id':'key-one','ciphertext':'synthetic-placeholder'}})
url='/api/admin/retention/recovery/rewrap'
r1=client.post(url,headers=hdr('rewrap-page'),json={'apply':True,'limit':1});r2=client.post(url,headers=hdr('rewrap-page'),json={'apply':True,'limit':1})
assert r1.status_code==r2.status_code==200,(r1.text,r2.text)
report['Nrewrap_replay_preserves_pagination']={'first':response(r1),'replay':response(r2)}
assert r1.json()['next_after']==r2.json()['next_after']=='draft-1'
active_key[0]='key-three';db.private_input_recovery.fault='after'
w1=client.post(url,headers=hdr('rewrap-uncertain'),json={'apply':True,'limit':1});assert w1.status_code==503,w1.text
active_key[0]='key-two'
w2=client.post(url,headers=hdr('rewrap-uncertain'),json={'apply':True,'limit':1});assert w2.status_code==409,w2.text
report['D06_uncertain_rewrap_held']={'first':response(w1),'retry':response(w2),'wrap_calls':wrap_calls}
assert [r['key_id'] for r in wrap_calls if r['draft_id']=='draft-1']==['key-two','key-three']
print(json.dumps(report,indent=2,default=str))
