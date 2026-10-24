"""Actual seed endpoint + seeder, synthetic DB/auth; no lifespan/network/.env."""
import asyncio, json, sys
from datetime import datetime,timezone
sys.path.insert(0,'/private/tmp/equinesync-pr487-9589afb/evidence/policy')
# Reuse only pure fake classes, without executing the lower-level probe.
scope={}; src=open('/private/tmp/equinesync-pr487-9589afb/evidence/policy/probe_seed_intent.py').read(); exec(src[:src.index('async def main():')],scope)
DB=scope['DB']; audit=scope['audit']; run_seed=scope['run_seed']
from routes import admin
from fastapi.security import HTTPAuthorizationCredentials
from fastapi import HTTPException
admin.is_production=lambda:False
admin.allow_seed_route=lambda:True
async def main():
    db=DB();audit.db=db
    user={'id':'synthetic-founder','role':'admin','platform_role':'super_admin','barn_id':'synthetic','_privileged_session':{'ok':True,'step_up_at':datetime.now(timezone.utc).isoformat()}}
    async def auth(*args,**kwargs):return user
    async def track(*args,**kwargs):pass
    router=admin.build_router(db=db,get_current_user=auth,track=track,run_seed=run_seed)
    endpoint=next(r.endpoint for r in router.routes if r.path=='/seed')
    reply=await endpoint(body=admin.SeedBody(confirm='SEED'),request=None,creds=HTTPAuthorizationCredentials(scheme='Bearer',credentials='synthetic'))
    result={'route':'POST /api/seed','mode':'non-production, enabled route, valid synthetic super-admin with fresh step-up','response':reply,'retained_actions':[r['action'] for r in db.audit_log.rows],'audit_store_events':[v for v in db.events if len(v)>1 and v[1]=='audit_log']}
    assert reply['audit_intent_recorded'] is True
    assert result['retained_actions']==['admin.seed']
    # A separate initial audit-store outage refuses before actual seed effects.
    db2=DB();audit.db=db2
    async def refuse(row):raise RuntimeError('synthetic outage')
    db2.audit_log.insert_one=refuse
    router2=admin.build_router(db=db2,get_current_user=auth,track=track,run_seed=run_seed)
    endpoint2=next(r.endpoint for r in router2.routes if r.path=='/seed')
    try: await endpoint2(body=admin.SeedBody(confirm='SEED'),request=None,creds=HTTPAuthorizationCredentials(scheme='Bearer',credentials='synthetic'))
    except HTTPException as e:
        result['outage_control']={'status':e.status_code,'detail':e.detail,'effect_events':db2.events}
        assert e.status_code==503 and not db2.events
    else:raise AssertionError('outage unexpectedly admitted')
    print(json.dumps(result,indent=2))
asyncio.run(main())
