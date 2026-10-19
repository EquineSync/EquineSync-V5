import os,sys,json,asyncio
from copy import deepcopy
from types import SimpleNamespace
import httpx
from fastapi import APIRouter,FastAPI
os.environ['MONGO_URL']='mongodb://127.0.0.1:27017'
os.environ['DB_NAME']='codex_review_p01e'
sys.path[:0]=['/tmp/equinesync-pr420-3b2ff03/source/backend','/tmp/equinesync-pr420-3b2ff03/source/backend/tests']
from core import audit
from core.editor_commands import register_editor_command,COLLECTION
from test_admin_audit_durability_p01e import _AuditColl,PA
from test_owner_sees_everything import _RichDB

async def case(commit_before_raise):
    db=_RichDB(); store=_AuditColl(); audit.db=SimpleNamespace(audit_log=store);audit.reset_health_for_tests()
    effect_ready=asyncio.Event();release=asyncio.Event();effects=[];proof={};faults=[]
    async def user():return dict(PA)
    async def authorize(*a):return None
    async def execute(parsed,request,u,context,base,request_id):
        async with audit.required_action(action='review.editor.effect',user=u) as act:
            act.effect_started();effects.append(request_id)
            proof.update(id='target',ok=True,receipt_id='proof-marker',audit_action_id=act.action_id)
            effect_ready.set();await release.wait()
        return {'id':'target','ok':True,**act.summary()}
    async def reconcile(u,context,row):
        found=await audit.outcome_status(proof['audit_action_id'])
        metadata=found if found.get('audit_outcome_recorded') is True else {'audit_action_id':proof['audit_action_id'],'audit_outcome_recorded':None}
        return {'state':'completed','result':{**proof,**metadata}}
    router=APIRouter();register_editor_command(router,db=db,get_current_user=user,adapter='review_probe',action='effect',model=dict,authorize=authorize,execute=execute,reconcile=reconcile)
    app=FastAPI();app.include_router(router)
    coll=db[COLLECTION];original=coll.update_one
    async def fail_carry(q,u,*a,**kw):
        if 'result.audit_action_id' in q:
            faults.append(deepcopy(q))
            if commit_before_raise:await original(q,u,*a,**kw)
            raise RuntimeError('synthetic lost carry acknowledgement')
        return await original(q,u,*a,**kw)
    coll.update_one=fail_carry
    route='/editor-commands/review_probe/effect';body={'request_id':'review-carry-fault','base_version':'v1','context':{'subject_id':'target','source_version':'v1'},'data':{}}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,raise_app_exceptions=False),base_url='http://test') as c:
        running=asyncio.create_task(c.post(route,json=body));await asyncio.wait_for(effect_ready.wait(),5)
        early=await c.get(route+'/review-carry-fault');assert early.status_code==200
        assert early.json()['result']['audit_outcome_recorded'] is None
        release.set();original_post=await running
        assert original_post.status_code==500
        after_fault=deepcopy(coll.rows[0]['result'])
        assert after_fault['audit_outcome_recorded'] is (True if commit_before_raise else None)
        assert after_fault['receipt_id']=='proof-marker'
        coll.update_one=original
        later=await c.get(route+'/review-carry-fault');replay=await c.post(route,json=body)
        for r in [later,replay]:
            assert r.status_code==200 and r.json()['state']=='completed'
            assert r.json()['result']['audit_action_id']==proof['audit_action_id']
            assert r.json()['result']['audit_outcome_recorded'] is True
            assert r.json()['result']['receipt_id']=='proof-marker'
        assert len(effects)==1 and len(faults)==1 and len(coll.rows)==1
        return {'commit_before_raise':commit_before_raise,'original_POST_status':original_post.status_code,'stored_after_fault':after_fault,
                'recovered_receipt':later.json(),'same_id_replay':replay.json(),'domain_calls':len(effects),'carry_predicate':faults[0]}
async def main():print(json.dumps([await case(False),await case(True)],indent=2))
asyncio.run(main())
