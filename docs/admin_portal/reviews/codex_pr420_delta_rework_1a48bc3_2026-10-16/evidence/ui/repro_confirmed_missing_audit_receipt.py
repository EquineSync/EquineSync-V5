import os,sys,asyncio,json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import httpx
from motor.motor_asyncio import AsyncIOMotorClient
ROOT=Path('/tmp/equinesync-pr420-1a48bc3/source/backend')
os.environ['MONGO_URL']='mongodb://127.0.0.1:27017'
os.environ['DB_NAME']='codex_review_p01e'
sys.path[:0]=[str(ROOT),str(ROOT/'tests')]
from core import audit
from core.editor_commands import COLLECTION
from test_admin_editor_recovery import app_for,src,cmd
class Store:
    def __init__(self): self.rows=[]
    async def insert_one(self,row):
        if row['action'] in ('admin.user.suspend','admin.facility.disabled'):
            raise RuntimeError('synthetic outcome-store failure')
        self.rows.append(row)
        return SimpleNamespace(acknowledged=True)
async def main():
    client=AsyncIOMotorClient(os.environ['MONGO_URL'],directConnection=True,serverSelectionTimeoutMS=3000)
    name='codex_p01e_editor_review_'+uuid4().hex
    db=client[name]
    results=[]
    try:
        await client.admin.command('ping')
        user={'id':'review-operator','barn_id':'review-barn','role':'horse_owner','platform_role':'super_admin'}
        await db.users.insert_one(dict(user))
        await db.users.insert_one({'id':'review-target','barn_id':'review-barn','role_status':'active','account_status':'active','role':'horse_owner'})
        await db.barns.insert_one({'id':'review-facility','name':'Synthetic Review Facility','status':'active'})
        store=Store();audit.db=SimpleNamespace(audit_log=store);audit.reset_health_for_tests()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=await app_for(db,user),raise_app_exceptions=False),base_url='http://test') as c:
            for adapter,action,subject,data in [('admin_user_action_editor','suspend','review-target',{}),('admin_facility_status_editor','disable','review-facility',{'reason_category':'abuse','reason_details':'synthetic test'})]:
                b=cmd(subject,data,await src(c,adapter,subject),key='review-'+action)
                b['context']['record_id']=action
                response=await c.post('/editor-commands/'+adapter+'/'+action,json=b)
                receipt=await c.get('/editor-commands/'+adapter+'/'+action+'/review-'+action)
                result={'adapter':adapter,'status':response.status_code,'response':response.json(),'receipt_status':receipt.status_code,'receipt':receipt.json()}
                row=await db['users' if action=='suspend' else 'barns'].find_one({'id':subject})
                result['domain_status']=row.get('account_status') if action=='suspend' else row.get('status')
                result['audit_rows']=[{'action':r['action'],'action_id':r['metadata'].get('action_id')} for r in store.rows]
                result['audit_health']=audit.health()
                assert result['response']['result']['audit_outcome_recorded'] is False
                assert result['receipt']['result']['audit_action_id'] == result['response']['result']['audit_action_id']
                results.append(result)
        print(json.dumps({'local_mongo_only':True,'results':results},indent=2))
    finally:
        await client.drop_database(name);client.close()
asyncio.run(main())
