import asyncio, copy, json, os, sys, uuid
from datetime import datetime, timezone
from types import SimpleNamespace
os.environ.update(APP_ENV='test',ALLOW_SEED_ROUTE='true',JWT_SECRET='synthetic-review-secret-not-real',MONGO_URL='mongodb://127.0.0.1:1',DB_NAME='synthetic_pr487')
sys.path.insert(0,'/private/tmp/equinesync-pr487-945a5ca/source/backend')
from pymongo.errors import DuplicateKeyError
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
def match(row,q):
    for k,v in q.items():
        if k=='$and':
            if not all(match(row,x) for x in v):return False
            continue
        found=get(row,k)
        if isinstance(v,dict) and '$exists' in v:
            if (found is not MISSING)!=v['$exists']:return False
        elif isinstance(v,dict) and '$in' in v:
            if found not in v['$in']:return False
        elif found is MISSING:
            if v is not None:return False
        elif found!=v:return False
    return True
class Cursor:
    def __init__(self,rows):self.rows=rows
    async def to_list(self,length=None):return copy.deepcopy(self.rows[:length])
    def sort(self,*args):return self
class Collection:
    def __init__(self):self.rows=[];self.fault=None;self.delayed=None
    async def insert_one(self,row):
        d=copy.deepcopy(row);d.setdefault('_id',uuid.uuid4().hex)
        if any(r['_id']==d['_id'] for r in self.rows):raise DuplicateKeyError('synthetic duplicate')
        self.rows.append(d);return SimpleNamespace(acknowledged=True,inserted_id=d['_id'])
    async def find_one(self,q,projection=None):
        row=next((r for r in self.rows if match(r,q)),None)
        if row is None:return None
        if projection and any(v==1 for v in projection.values()):
            out={k:copy.deepcopy(get(row,k)) for k,v in projection.items() if v==1 and get(row,k) is not MISSING}
            if projection.get('_id',1):out['_id']=row['_id']
            return out
        return {k:copy.deepcopy(v) for k,v in row.items() if not projection or projection.get(k)!=0}
    def find(self,q,projection=None):return Cursor([r for r in self.rows if match(r,q)])
    async def update_one(self,q,update,*args,**kw):
        if self.fault=='before':
            self.fault=None;self.delayed=(copy.deepcopy(q),copy.deepcopy(update),copy.deepcopy(kw));raise ConnectionError('synthetic delayed write')
        row=next((r for r in self.rows if match(r,q)),None)
        if row is None and kw.get('upsert'):
            row={k:copy.deepcopy(v) for k,v in q.items() if not isinstance(v,dict)};row.setdefault('_id',uuid.uuid4().hex);self.rows.append(row)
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
from seed_data import run_seed
actor={'id':'founder-synthetic','email':'founder@example.invalid','role':'admin','platform_role':'super_admin','_privileged_session':{'ok':True,'step_up_at':datetime.now(timezone.utc).isoformat()}}
async def current():return actor
async def labels(ids):return {}
async def seed_current(creds,request):return actor
async def track(*a,**kw):pass
app=FastAPI();app.include_router(billing.build_router(db=db,get_current_user=current),prefix='/api')
router=APIRouter(route_class=AuditedRoute)
ctx=SimpleNamespace(db=GuardedDB(db),get_current_user=remember_user(current),facility_label_map=labels)
users.register(router,ctx);support.register(router,ctx);app.include_router(router,prefix='/api')
app.include_router(admin.build_router(db=db,get_current_user=seed_current,track=track,run_seed=run_seed),prefix='/api')
client=TestClient(app,raise_server_exceptions=False)
def add(coll,row):asyncio.run(db[coll].insert_one(row))
def response(r):return {'status':r.status_code,'body':r.json() if r.headers.get('content-type','').startswith('application/json') else r.text}
def hdr(key):return {'Idempotency-Key':key,'Authorization':'Bearer synthetic'}
def rows(action):return [copy.deepcopy(r) for r in db.audit_log.rows if r['action']==action]
report={}
# A landed pro assignment is completed using B's standard payload and actor.
add('users',{'id':'provider-A','role':'veterinarian','provider_billing_tier':'standard'})
db.users.fault='after'
url='/api/admin/billing/providers/provider-A/fee-tier'
a=client.put(url,headers=hdr('fee-first'),json={'tier':'pro','reason':'reason-A'})
assert a.status_code==503,a.text
aid=a.json()['detail']['action_id']
actor['id']='second-founder-synthetic'
b=client.put(url,headers=hdr('fee-second'),json={'tier':'standard','reason':'reason-B'})
assert b.status_code==200,b.text
old_ledger=next(r for r in db.billing_actions.rows if r.get('audit_action_id')==aid)
resolution=next(r for r in rows('admin.billing.fee_tier.assign') if r['metadata'].get('phase')=='resolution' and r['metadata']['action_id']==aid)
report['sibling_settlement_uses_other_input']={'first':response(a),'second':response(b),'original_action_ledger':old_ledger,'original_resolution':resolution,'first_actual_tier':'pro'}
assert old_ledger['new_fee_tier']=='standard' and old_ledger['reason']=='reason-B' and old_ledger['performed_by']=='second-founder-synthetic'
# A delayed set write is repeated by retry, B then changes, late A still matches.
actor['id']='founder-synthetic'
from bson import ObjectId
oid=ObjectId('000000000000000000000001');add('support_tickets',{'_id':oid,'id':'ticket-delay','status':'new','internal_notes':[]})
url=f'/api/admin/portal/support/st_{oid}/status'
db.support_tickets.fault='before'
a1=client.post(url,headers=hdr('status-first'),json={'status':'in_progress'})
assert a1.status_code==503,a1.text
a2=client.post(url,headers=hdr('status-first'),json={'status':'in_progress'})
assert a2.status_code==200,a2.text
b2=client.post(url,headers=hdr('status-second'),json={'status':'resolved'})
assert b2.status_code==200,b2.text
before=asyncio.run(db.support_tickets.find_one({'_id':oid}))['status']
q,u,kw=db.support_tickets.delayed;late=asyncio.run(db.support_tickets.update_one(q,u,**kw));after=asyncio.run(db.support_tickets.find_one({'_id':oid}))['status']
report['late_set_write_overwrites_new_action']={'first':response(a1),'retry':response(a2),'second_action':response(b2),'before_late':before,'late_matched':late.matched_count,'after_late':after}
assert before=='resolved' and after=='in_progress' and late.matched_count==1
# Completed old suspend replay bypasses prepare/target auth and re-revokes sessions.
add('users',{'id':'target-suspend','role':'horse_owner','account_status':'active','role_status':'active'})
url='/api/admin/portal/users/target-suspend/suspend'
s1=client.post(url,headers=hdr('suspend-first'),json={});assert s1.status_code==200,s1.text
asyncio.run(db.users.update_one({'id':'target-suspend'},{'$set':{'account_status':'active'}}))
add('refresh_tokens',{'user_id':'target-suspend','revoked_at':None,'token_hash':'synthetic-new-session'})
actor['platform_role']='support_admin'
s2=client.post(url,headers=hdr('suspend-first'),json={})
fresh=client.post(url,headers=hdr('suspend-fresh'),json={})
refresh=asyncio.run(db.refresh_tokens.find_one({'token_hash':'synthetic-new-session'}))
report['suspend_replay_bypasses_authority_and_revokes_again']={'first':response(s1),'replay_after_actor_demoted':response(s2),'fresh_request_same_demoted_actor':response(fresh),'new_refresh_row':refresh,'target_account_status':asyncio.run(db.users.find_one({'id':'target-suspend'}))['account_status']}
assert s2.status_code==200 and fresh.status_code==403 and refresh['revoked_at'] is not None
# Actual reset finishes domain deletion then loses its final barn update ack.
actor['platform_role']='super_admin';db.barns.fault='after'
add('horses',{'id':'old-horse'})
seed1=client.post('/api/seed',headers=hdr('seed-first'),json={'confirm':'SEED'})
assert seed1.status_code==503,seed1.text
add('horses',{'id':'new-horse-created-after-first-reset'})
seed2=client.post('/api/seed',headers=hdr('seed-first'),json={'confirm':'SEED'})
report['seed_retry_deletes_new_records']={'first':response(seed1),'retry':response(seed2),'new_horse_survived':any(r['id']=='new-horse-created-after-first-reset' for r in db.horses.rows),'seed_intents':len(rows('admin.seed.intent'))}
assert seed2.status_code==200 and not report['seed_retry_deletes_new_records']['new_horse_survived']
assert report['seed_retry_deletes_new_records']['seed_intents']==1
# User review note lives in the newly added claim plan despite body minimization statement.
add('users',{'id':'target-note','role':'horse_owner','account_status':'active','role_status':'pending_review'})
note=client.post('/api/admin/portal/users/target-note/request-info',headers=hdr('review-note-key'),json={'review_note':'SYNTHETIC-PRIVATE-REVIEW-NOTE'})
assert note.status_code==200,note.text
private_claim=next(r for r in claims._store(db).rows.values() if r['resource_id']=='target-note')
report['review_note_persisted_in_claim']={'response':response(note),'claim_plan':private_claim['plan']}
assert private_claim['plan']['set']['review_note']=='SYNTHETIC-PRIVATE-REVIEW-NOTE'
# Completed KYC replay re-runs the pointer mutation and regresses a later review.
add('users',{'id':'kyc-person','role':'veterinarian','stripe_connect_account_id':'acct_synthetic','payout_eligibility':{'status':'restricted'}})
url='/api/admin/billing/kyc/accounts/individual/kyc-person/review'
k1=client.post(url,headers=hdr('kyc-first'),json={'outcome':'needs_follow_up','note':'original review'})
assert k1.status_code==200,k1.text
k2=client.post(url,headers=hdr('kyc-second'),json={'outcome':'cleared','note':'later review'})
assert k2.status_code==200,k2.text
pointer_before=asyncio.run(db.users.find_one({'id':'kyc-person'}))['payout_eligibility']['last_admin_action_id']
k3=client.post(url,headers=hdr('kyc-first'),json={'outcome':'needs_follow_up','note':'original review'})
pointer_after=asyncio.run(db.users.find_one({'id':'kyc-person'}))['payout_eligibility']['last_admin_action_id']
report['completed_kyc_replay_reverts_pointer']={'first':response(k1),'second':response(k2),'replay':response(k3),'pointer_before_replay':pointer_before,'pointer_after_replay':pointer_after,'review_count':len(db.provider_kyc_reviews.rows)}
assert k3.status_code==200 and pointer_before==k2.json()['action']['id'] and pointer_after==k1.json()['action']['id'] and len(db.provider_kyc_reviews.rows)==2
# Actual rewrap service: replay omits the original pagination cursor; a retry
# rederives against mutable active-key configuration rather than a fixed plan.
from routes import retention as retention_routes
from core import recovery_disposition as disposition, input_recovery
app.include_router(retention_routes.build_router(db=db,get_current_user=current),prefix='/api')
active_key=['key-two'];wrap_calls=[]
input_recovery.configuration=lambda: (active_key[0],{'key-one':'synthetic','key-two':'synthetic','key-three':'synthetic'},'synthetic-policy')
input_recovery._unwrap=lambda row,keys: b'synthetic-data-key'
def synthetic_wrap(key,row,active,kek):
    wrap_calls.append({'draft_id':row['draft_id'],'key_id':active})
    return {'key_id':active,'ciphertext':'synthetic-placeholder'}
input_recovery._wrap=synthetic_wrap
async def no_holds(db):return []
disposition.active_holds=no_holds
for i in [1,2]:
    add('private_input_recovery',{'draft_id':f'draft-{i}','state':'active','revision':1,'retention_policy_id':'synthetic-policy','wrapped_key':{'key_id':'key-one','ciphertext':'synthetic-placeholder'}})
url='/api/admin/retention/recovery/rewrap'
r1=client.post(url,headers=hdr('rewrap-page'),json={'apply':True,'limit':1})
r2=client.post(url,headers=hdr('rewrap-page'),json={'apply':True,'limit':1})
assert r1.status_code==200 and r2.status_code==200,(r1.text,r2.text)
report['rewrap_replay_drops_pagination']={'first':response(r1),'replay':response(r2)}
assert r1.json()['next_after']=='draft-1' and 'next_after' not in r2.json()
# Fresh third draft; process a batch whose last wrapped-key write lands but loses ack.
# Returning an operator-reconfigured active key on retry changes the effect again.
active_key[0]='key-three';db.private_input_recovery.fault='after'
w1=client.post(url,headers=hdr('rewrap-uncertain'),json={'apply':True,'limit':1})
assert w1.status_code==503,w1.text
active_key[0]='key-two'
w2=client.post(url,headers=hdr('rewrap-uncertain'),json={'apply':True,'limit':1})
assert w2.status_code==200,w2.text
report['rewrap_retry_uses_changed_configuration']={'first':response(w1),'retry':response(w2),'wrap_calls':wrap_calls,'draft':asyncio.run(db.private_input_recovery.find_one({'draft_id':'draft-1'}))}
assert [r['key_id'] for r in wrap_calls if r['draft_id']=='draft-1']==['key-two','key-three','key-two']
print(json.dumps(report,indent=2,default=str))
