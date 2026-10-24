import asyncio, copy, json, os, socket, sys, types
from pathlib import Path
from datetime import datetime, timezone
from types import SimpleNamespace
os.environ.update(APP_ENV='development', ALLOW_SEED_ROUTE='true', JWT_SECRET='synthetic-review-secret-not-a-real-key', MONGO_URL='mongodb://127.0.0.1:1', DB_NAME='synthetic_pr487')
sys.path.insert(0, '/private/tmp/equinesync-pr487-9589afb/source/backend')
# No actual datastore/service is used. Modules use this explicit in-memory DB.
class Collection:
    def __init__(self): self.rows=[]; self.lose_next_ack=False; self.updates=0
    async def insert_one(self, row):
        self.rows.append(copy.deepcopy(row)); return SimpleNamespace(acknowledged=True)
    async def find_one(self, q, projection=None):
        row=next((r for r in self.rows if all(r.get(k)==v for k,v in q.items())),None)
        return copy.deepcopy(row)
    async def update_one(self, q, update, *args, **kwargs):
        self.updates += 1
        row=next((r for r in self.rows if all(r.get(k)==v for k,v in q.items())),None)
        if row is None and kwargs.get('upsert'):
            row=dict(q); self.rows.append(row)
        if row is not None:
            row.update(copy.deepcopy(update.get('$set',{})))
            for k,v in update.get('$push',{}).items(): row.setdefault(k,[]).append(copy.deepcopy(v))
        if self.lose_next_ack:
            self.lose_next_ack=False
            raise ConnectionError('synthetic acknowledged-write response lost')
        return SimpleNamespace(matched_count=int(row is not None),acknowledged=True)
    async def delete_many(self,q):
        count=len(self.rows); self.rows.clear(); return SimpleNamespace(deleted_count=count, acknowledged=True)
class DB:
    def __init__(self): self.cols={}
    def __getitem__(self,k): return self.cols.setdefault(k,Collection())
    __getattr__=__getitem__
db=DB(); sys.modules['core.db']=SimpleNamespace(db=db)
from fastapi import FastAPI, APIRouter
from fastapi.testclient import TestClient
from bson import ObjectId
from core import audit
from core.audit_route import AuditedRoute, remember_user
from routes.admin_portal import support
from core.admin_editor_commands import GuardedDB
actor={'id':'synthetic-founder','email':'founder@example.invalid','role':'admin','platform_role':'super_admin','_privileged_session':{'ok':True,'step_up_at':datetime.now(timezone.utc).isoformat()}}
async def current_user(): return actor
async def labels(ids): return {}
app=FastAPI(); router=APIRouter(route_class=AuditedRoute)
support.register(router,SimpleNamespace(db=GuardedDB(db), get_current_user=remember_user(current_user),facility_label_map=labels))
app.include_router(router,prefix='/api')
client=TestClient(app, raise_server_exceptions=False)
oid=ObjectId('000000000000000000000001'); db.support_tickets.rows.append({'_id':oid,'id':'synthetic-ticket','internal_notes':[]})
db.support_tickets.lose_next_ack=True
path=f'/api/admin/portal/support/st_{oid}/notes'; body={'body':'SYNTHETIC-NOTE'}
r1=client.post(path,json=body,headers={'Idempotency-Key':'same-note-request'})
n1=len(db.support_tickets.rows[0]['internal_notes'])
r2=client.post(path,json=body,headers={'Idempotency-Key':'same-note-request'})
rows=copy.deepcopy(db.audit_log.rows)
summary={'canonical_note_lost_ack':{'first_status':r1.status_code,'first_body':r1.text,'notes_after_first':n1,'retry_status':r2.status_code,'retry_body':r2.json(),'notes_after_retry':len(db.support_tickets.rows[0]['internal_notes']),'note_ids':[n['id'] for n in db.support_tickets.rows[0]['internal_notes']],'intent_ids':[r['metadata']['action_id'] for r in rows if r['action'].endswith('.intent')],'outcomes':[(r['outcome'],r['metadata']['action_id']) for r in rows if r['action']=='admin.portal.support.add_note']}}
assert r1.status_code==500 and n1==1 and r2.status_code==200
assert summary['canonical_note_lost_ack']['notes_after_retry']==2
assert len(set(summary['canonical_note_lost_ack']['intent_ids']))==2
# Real seed runner + real seed route + same in-memory datastore/audit collection.
from routes import admin
from seed_data import run_seed
async def seed_current(creds, request): return actor
async def track(*args, **kwargs): pass
seedapp=FastAPI(); seedapp.include_router(admin.build_router(db=db,get_current_user=seed_current,track=track,run_seed=run_seed),prefix='/api')
seedclient=TestClient(seedapp,raise_server_exceptions=False)
r3=seedclient.post('/api/seed',json={'confirm':'SEED'},headers={'Authorization':'Bearer synthetic'})
summary['seed_deletes_its_intent']={'status':r3.status_code,'body':r3.json(),'audit_actions_remaining':[r['action'] for r in db.audit_log.rows],'intents_remaining':len([r for r in db.audit_log.rows if r['action']=='admin.seed.intent']),'attempts_remaining':len([r for r in db.audit_log.rows if r['action']=='admin.seed.attempt'])}
assert r3.status_code==200
assert summary['seed_deletes_its_intent']['intents_remaining']==0
assert r3.json()['audit_intent_recorded'] is True


# Fee-tier state lands, acknowledgement is lost before ledger/outcome details.
from routes import admin_billing_actions as billing
billingapp=FastAPI(); billingapp.include_router(billing.build_router(db=db,get_current_user=current_user),prefix='/api')
billingclient=TestClient(billingapp,raise_server_exceptions=False)
db.users.rows.append({'id':'synthetic-provider','role':'veterinarian','full_name':'Synthetic Provider','provider_billing_tier':'standard'})
db.users.lose_next_ack=True
fee_path='/api/admin/billing/providers/synthetic-provider/fee-tier'; fee_body={'tier':'pro','reason':'synthetic test'}
f1=billingclient.put(fee_path,json=fee_body,headers={'Idempotency-Key':'same-fee-request'})
f2=billingclient.put(fee_path,json=fee_body,headers={'Idempotency-Key':'same-fee-request'})
fee_audit=[r for r in db.audit_log.rows if r['action'].startswith('admin.billing.fee_tier.assign')]
summary['fee_tier_ack_loss_no_reconciliation']={'first_status':f1.status_code,'first_body':f1.text,'retry_status':f2.status_code,'retry_body':f2.json(),'tier_after':db.users.rows[-1]['provider_billing_tier'],'billing_ledger_rows':len(db.billing_actions.rows),'audit_rows':[{'action':r['action'],'outcome':r['outcome'],'metadata':r['metadata']} for r in fee_audit]}
assert f1.status_code==500 and f2.status_code==200 and f2.json()['noop'] is True
assert len(db.billing_actions.rows)==0 and db.users.rows[-1]['provider_billing_tier']=='pro'
assert [r['outcome'] for r in fee_audit]==['intent','uncertain']
# The real recovery runner emits nested counts, which the new wrapper drops.
class Cursor:
    def __init__(self, rows): self.rows=rows
    def sort(self,*args): return self
    async def to_list(self, n): return copy.deepcopy(self.rows[:n])
def find(self, query, projection=None):
    return Cursor([r for r in self.rows if all(r.get(k)==v for k,v in query.items())])
Collection.find=find
from core import input_recovery
input_recovery.configuration=lambda: ('synthetic-current-key',{},'synthetic-policy')
db.private_input_recovery.rows.append({'draft_id':'synthetic-draft','retention_policy_id':'synthetic-policy','wrapped_key':{'key_id':'synthetic-current-key'}})
from routes import retention as retention_routes
rewrapapp=FastAPI(); rewrapapp.include_router(retention_routes.build_router(db=db,get_current_user=current_user),prefix='/api')
rewrapclient=TestClient(rewrapapp,raise_server_exceptions=False)
r4=rewrapclient.post('/api/admin/retention/recovery/rewrap',json={'apply':True,'limit':10})
rewrap_outcome=[r for r in db.audit_log.rows if r['action']=='admin.retention.recovery.rewrap'][-1]
summary['rewrap_counts_discarded']={'status':r4.status_code,'response':r4.json(),'outcome_metadata':rewrap_outcome['metadata']}
assert r4.status_code==200 and r4.json()['counts']=={'already_current':1}
assert 'counts' not in rewrap_outcome['metadata'] and 'already_current' not in rewrap_outcome['metadata']
print(json.dumps(summary,indent=2,default=str))
