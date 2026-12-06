"""Additional deterministic schedules; exact-head real handlers and seed service.
Uses the already-verified isolated in-memory domain harness, never a real DB.
"""
import asyncio, contextlib, io, json, runpy
from datetime import datetime, timezone, timedelta
from bson import ObjectId
with contextlib.redirect_stdout(io.StringIO()):
    g=runpy.run_path('/private/tmp/equinesync-pr487-e56053a/evidence/actions/probe_handlers.py')
db,DB,client,actor,seed_data=g['db'],g['DB'],g['client'],g['actor'],g['seed_data']
add,hdr,response,rows=g['add'],g['hdr'],g['response'],g['rows']
report={}
original_now=seed_data._iso_now
started='2026-10-23T12:00:00.100000+00:00'
seed_data._iso_now=lambda: started
stamp=int(datetime(2026,10,23,12,0,0,tzinfo=timezone.utc).timestamp()).to_bytes(4,'big')
old_oid=ObjectId(stamp+b'\xff'*5+b'\x00\x00\x01')
new_oid=ObjectId(stamp+b'\x01'*5+b'\x00\x00\x02')
assert new_oid<old_oid and new_oid.generation_time==old_oid.generation_time
# Same-second two-process IDs: the later-inserted row sorts below an old max.
sdb=DB();asyncio.run(sdb.horses.insert_one({'_id':old_oid,'id':'before-reset','created_at':'2026-10-23T12:00:00.010000+00:00'}))
async def later_same_second(query):
    await sdb.horses.insert_one({'_id':new_oid,'id':'after-reset','created_at':'2026-10-23T12:00:00.200000+00:00'})
    report['seed_same_second_other_process']={'captured_delete':query,'old_id':str(old_oid),'new_id':str(new_oid),'new_sorts_before_old':new_oid<old_oid}
sdb.horses.before_delete=later_same_second
asyncio.run(seed_data.run_seed(sdb))
report['seed_same_second_other_process']['surviving_horses']=sdb.horses.rows
assert not sdb.horses.rows
# Generation scans are sequential: a later row inserted before its collection's scan is included.
sdb2=DB()
async def born_during_generation(query):
    await sdb2.owners.insert_one({'id':'born-after-start-during-scan','created_at':'2026-10-23T12:00:01+00:00'})
sdb2.owners.before_find=born_during_generation
asyncio.run(seed_data.run_seed(sdb2))
report['seed_row_born_during_generation_scan']={'started':started,'created_at':'2026-10-23T12:00:01+00:00','surviving_owners':sdb2.owners.rows}
assert not sdb2.owners.rows
# A newly inserted non-ObjectId row without created_at matches the unconditional fallback.
sdb3=DB()
async def late_legacy_id(query):
    await sdb3.horses.insert_one({'_id':'late-new-row','id':'legacy-id-born-after-snapshot'})
    report['seed_new_non_objectid_without_created_at']={'captured_delete':query}
sdb3.horses.before_delete=late_legacy_id
asyncio.run(seed_data.run_seed(sdb3))
report['seed_new_non_objectid_without_created_at']['surviving_horses']=sdb3.horses.rows
assert not sdb3.horses.rows
seed_data._iso_now=original_now
# D02 residual: older reject lands, another action approves, old receipt reconciles live status.
add('users',{'id':'audit-after-target','role':'horse_owner','role_status':'pending','account_status':'active'})
db.users.fault='after'
first=client.post('/api/admin/portal/users/audit-after-target/reject',headers=hdr('reject-action'),json={'review_note':'first rejection'})
assert first.status_code==503,first.text
aid=first.json()['detail']['action_id']
approved=client.post('/api/admin/portal/users/audit-after-target/approve',headers=hdr('approve-action'),json={});assert approved.status_code==200,approved.text
reconcile=client.post('/api/admin/portal/users/audit-after-target/reject',headers=hdr('reject-action'),json={'review_note':'first rejection'});assert reconcile.status_code==200,reconcile.text
resolution=next(r for r in rows('admin.user.reject') if r['metadata'].get('phase')=='resolution' and r['metadata'].get('action_id')==aid)
report['old_rejection_resolution_after_is_later_approval']={'first':response(first),'later_approve':response(approved),'reconcile':response(reconcile),'resolution':resolution}
assert resolution['metadata']['after']['role_status']=='active'
# Suspend cutoff: real issuer inserts a token between handler-entry timestamp and effect.
# Also show existing revoked_at vs revoked schema mismatch separately.
import auth_security
add('users',{'id':'suspend-cutoff','role':'horse_owner','role_status':'active','account_status':'active','session_version':0})
old_raw=asyncio.run(auth_security.issue_refresh_token(db,'suspend-cutoff',session_version=0))
raws={}
async def refresh_before_suspension_write(q,u):
    assert u['$set']['account_status']=='suspended'
    raws['during']=await auth_security.issue_refresh_token(db,'suspend-cutoff',session_version=0)
    raws['cutoff']=u['$set']['suspended_at']
db.users.before_update=refresh_before_suspension_write
suspend=client.post('/api/admin/portal/users/suspend-cutoff/suspend',headers=hdr('clock-suspend'))
assert suspend.status_code==200,suspend.text
old=asyncio.run(db.refresh_tokens.find_one({'token_hash':auth_security._hash_token(old_raw)}))
during=asyncio.run(db.refresh_tokens.find_one({'token_hash':auth_security._hash_token(raws['during'])}))
reactivate=client.post('/api/admin/portal/users/suspend-cutoff/reactivate',headers=hdr('clock-reactivate'))
assert reactivate.status_code==200,reactivate.text
old_consumed=asyncio.run(auth_security.consume_refresh_token(db,old_raw))
during_consumed=asyncio.run(auth_security.consume_refresh_token(db,raws['during']))
report['suspend_wallclock_cutoff_and_legacy_schema']={'suspend':response(suspend),'reactivate':response(reactivate),'cutoff':raws['cutoff'],'old_refresh':{k:old.get(k) for k in ('created_at','revoked','revoked_at','revoked_reason')},'during_refresh':{k:during.get(k) for k in ('created_at','revoked','revoked_at','revoked_reason')},'old_proof_accepted_after_reactivation':old_consumed['session_version']==0,'during_proof_accepted_after_reactivation':during_consumed['session_version']==0}
assert old.get('revoked_at') and not old['revoked']
assert during['created_at']>raws['cutoff'] and during.get('revoked_at') is None and not during['revoked']
print(json.dumps(report,indent=2,default=str))
