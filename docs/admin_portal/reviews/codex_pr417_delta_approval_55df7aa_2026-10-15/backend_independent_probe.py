import sys, os, json, asyncio, logging, socket
from pathlib import Path
sys.dont_write_bytecode=True
root=Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
sys.path[:0]=[str(root/'backend'),str(root/'backend/tests')]
os.environ.clear()
os.environ.update({'PATH':'/usr/bin:/bin','MONGO_URL':'mongodb://127.0.0.1:27017','DB_NAME':'codex_offline_pr417_delta','APP_ENV':'test','JWT_SECRET':'equinesync-codex-test-only-secret-long-enough','CORS_ORIGINS':'*','RATE_LIMIT_ENABLED':'false','STRIPE_API_KEY':'sk_test_offline_fixture','STRIPE_WEBHOOK_SECRET':'whsec_offline_fixture','RESEND_API_KEY':'re_offline_fixture','EMAIL_FROM':'tests@equinesync.invalid'})
def blocked_connect(*a,**k): raise AssertionError('Offline review probe prohibits socket.connect')
socket.socket.connect=blocked_connect
logging.disable(logging.CRITICAL)
import test_admin_portal_observed_vs_zero_p01g as t
from core import audit
async def quiet(**kw): pass
audit.record=quiet
results=[]
def record(name, **facts):results.append({'case':name,**facts})
def reset():t.dashboard_mod._KPI_CACHE={'ts':0.0,'data':None}
def get(db,path):
    response=t._client(db).get('/api/admin/portal/'+path)
    assert response.status_code==200,response.text
    return response.json()
def good_db():
    db=t._db();db.subscriptions.aggregate=t._aggregate_ok([{'_id':None,'total':1499}]);db.billing_events.aggregate=t._aggregate_ok([]);return db

db=good_db()
for eid,created,processed in [('evt_older_created','2026-10-15T01:00:00+00:00','2026-10-15T03:00:00+00:00'),('evt_newer_created','2026-10-15T02:00:00+00:00','2026-10-15T02:30:00+00:00')]:
    db.billing_events.rows.append({'stripe_event_id':eid,'processing_status':t.producer.STATUS_PROCESSING,'event_created_at':created})
    t.producer._now_iso=lambda:processed
    asyncio.run(t.producer._finalize(db,eid,t.producer.STATUS_OK,summary='fixture',barn_id='b1'))
for slug in ['stripe','webhooks']:
    body=get(db,'integrations/'+slug)
    assert body['status_label']=='healthy'
    assert body['last_processed_at']=='2026-10-15T03:00:00+00:00'
    assert body['last_successful_event_at']=='2026-10-15T01:00:00+00:00'
    record('latest_processed_'+slug,status=body['status_label'],processed=body['last_processed_at'],event_created=body['last_successful_event_at'])

for state in ['processing','ok','retry_502','metadata_missing_retryable','metadata_missing_permanent','unknown_event','not_subscription_event','processed']:
    db=good_db();t._ok_event(db,'evt_state','2026-10-15T01:00:00+00:00','2026-10-15T01:01:00+00:00');db.billing_events.rows[0]['processing_status']=state
    for slug in ['stripe','webhooks']:
        body=get(db,'integrations/'+slug)
        wanted='healthy' if state=='ok' else 'attention' if state in t.producer.REPLAY_STATUSES else 'configured_unobserved'
        assert body['status_label']==wanted,(state,slug,body)
        record('producer_status_'+slug,producer_status=state,label=body['status_label'])

for method in ['find_one','count_documents','aggregate']:
    db=good_db();t._ok_event(db,'evt_ok','2026-10-15T01:00:00+00:00','2026-10-15T01:01:00+00:00');t._fail(db,'billing_events',method)
    for slug in ['stripe','webhooks'] if method!='aggregate' else ['stripe']:
        body=get(db,'integrations/'+slug)
        assert body['status_label']=='unavailable' and body['observed']['status']=='unavailable'
        assert body['observed']['last_valid_observation_at']==(None if method=='find_one' else '2026-10-15T01:01:00+00:00')
        record('integration_failure_'+slug,method=method,unavailable=body['observed']['unavailable'],last_valid=body['observed']['last_valid_observation_at'])

db=good_db();t._fail(db,'subscriptions','count_documents');body=get(db,'subscription-health')
assert body['_coverage']=={'observed':2,'expected':12}
assert len(body['_unavailable'])==10 and body['webhook_health']=={'failed_last_24h':0,'stuck_in_retry':0}
assert all(v is None for group in ['status_counts','provider_counts'] for v in body[group].values())
record('subscription_collection_failure',coverage=body['_coverage'],unavailable=body['_unavailable'],webhook_health=body['webhook_health'])

db=good_db();inner=db.subscriptions.count_documents
async def apple_failure(query):
    if query=={'billing_provider':'apple'}:raise RuntimeError('provider fixture failure')
    return await inner(query)
db.subscriptions.count_documents=apple_failure
body=get(db,'subscription-health')
assert body['_coverage']=={'observed':11,'expected':12} and body['_unavailable']==['provider.apple']
assert body['provider_counts']['apple'] is None and body['status_counts']['active']==1 and body['provider_counts']['google']==0
record('individual_provider_failure',coverage=body['_coverage'],unavailable=body['_unavailable'])

reset();db=good_db();t._fail_all(db)
for path,expected in [('kpis',11),('subscription-health',12),('reports/usage?window=30d',6),('reports/subscriptions?window=30d',4),('reports/facilities?window=30d',5)]:
    body=get(db,path)
    assert body['_coverage']=={'observed':0,'expected':expected} and body['_data_through'] is None and body['_generated_at'] and body['_partial']
    record('all_fail_'+path,coverage=body['_coverage'],data_through=body['_data_through'],generated_at_present=bool(body['_generated_at']))

reset();db=good_db();first=get(db,'kpis');assert first['_coverage']=={'observed':11,'expected':11}
t._fail_all(db);cached=get(db,'kpis');assert cached==first
t.dashboard_mod._KPI_CACHE['ts']=-1e20
failed=get(db,'kpis');assert failed['_coverage']=={'observed':0,'expected':11} and failed['_data_through'] is None
assert t.dashboard_mod._KPI_CACHE['data']==first
recovered=get(good_db(),'kpis');assert recovered['_coverage']=={'observed':11,'expected':11} and recovered['_data_through']
record('cache_good_failure_recovery',cache_hit_identical=True,expired_failure_data_through=failed['_data_through'],recovered_coverage=recovered['_coverage'])
out=Path('/tmp/equinesync-pr417-delta-backend/probe_results.json')
out.write_text(json.dumps({'head':'55df7aaae07fbadb73a48d8cccdeb724f1c26cf9','passed':True,'count':len(results),'network':'socket.connect blocked','cases':results},indent=2)+'\n')
print(json.dumps({'passed':True,'cases':len(results),'output':str(out)}))
