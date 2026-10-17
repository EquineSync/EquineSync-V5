import os,sys,asyncio,json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import httpx
from motor.motor_asyncio import AsyncIOMotorClient
ROOT=Path('/tmp/equinesync-pr420-b7d1026/source/backend')
os.environ['MONGO_URL']='mongodb://127.0.0.1:27017'
os.environ['DB_NAME']='codex_review_p01e'
sys.path[:0]=[str(ROOT),str(ROOT/'tests')]
from core import audit
from core.editor_commands import COLLECTION
from test_admin_editor_recovery import app_for,src,cmd
class Store:
    def __init__(self):self.rows=[];self.read_fails=True;self.reads=0
    async def insert_one(self,row):
        self.rows.append(dict(row));return SimpleNamespace(acknowledged=True)
    async def find_one(self,query,projection=None):
        self.reads+=1
        if self.read_fails:raise RuntimeError('synthetic audit read failure')
        return next((r for r in self.rows if r['metadata'].get('action_id')==query.get('metadata.action_id') and r['metadata'].get('phase')=='outcome'),None)
async def main():
    client=AsyncIOMotorClient(os.environ['MONGO_URL'],directConnection=True,serverSelectionTimeoutMS=3000)
    name='codex_p01e_unknown_receipt_'+uuid4().hex;db=client[name]
    results=[]
    try:
        await client.admin.command('ping')
        user={'id':'review-operator','barn_id':'review-barn','role':'horse_owner','platform_role':'super_admin'}
        await db.users.insert_one(dict(user))
        await db.users.insert_one({'id':'review-target','barn_id':'review-barn','role_status':'active','account_status':'active','role':'horse_owner'})
        store=Store();audit.db=SimpleNamespace(audit_log=store);audit.reset_health_for_tests()
        class BrokenReceipt:
            def __getattr__(self,k):return getattr(db[COLLECTION],k)
            async def update_one(self,q,u,*args,**kwargs):
                if u.get('$set',{}).get('state')=='completed' and not u['$set'].get('reconciled_from_domain_proof'):
                    raise RuntimeError('synthetic receipt write failure after domain effect')
                return await db[COLLECTION].update_one(q,u,*args,**kwargs)
        class Wrapped:
            def __getitem__(self,k):return BrokenReceipt() if k==COLLECTION else db[k]
            def __getattr__(self,k):return self[k]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=await app_for(Wrapped(),user),raise_app_exceptions=False),base_url='http://test') as c:
            b=cmd('review-target',{},await src(c,'admin_user_action_editor','review-target'),key='review-suspend')
            b['context']['record_id']='suspend'
            response=await c.post('/editor-commands/admin_user_action_editor/suspend',json=b)
            receipt=await c.get('/editor-commands/admin_user_action_editor/suspend/review-suspend')
            first={'status':receipt.status_code,'body':receipt.json(),'audit_read_calls':store.reads}
            store.read_fails=False
            after=await c.get('/editor-commands/admin_user_action_editor/suspend/review-suspend')
            second={'status':after.status_code,'body':after.json(),'audit_read_calls':store.reads}
            row=await db.users.find_one({'id':'review-target'})
            result={'local_mongo_only':True,'post_status':response.status_code,'domain_status':row['account_status'],'recovery_with_audit_store_unreadable':first,'after_audit_store_recovers':second,'audit_rows':[{'action':r['action'],'outcome':r['outcome'],'action_id':r['metadata'].get('action_id')} for r in store.rows],'audit_health':audit.health()}
            assert response.status_code==500
            assert first['body']['state']=='completed' and first['body']['result']['audit_outcome_recorded'] is None
            assert second['body']['result']['audit_outcome_recorded'] is True and second['body']['result']['audit_outcome']=='success'
            assert len(store.rows)==2 and len(row.get('_editor_command_proofs',{}))==1
            print(json.dumps(result,indent=2))
    finally:await client.drop_database(name);client.close()
asyncio.run(main())
