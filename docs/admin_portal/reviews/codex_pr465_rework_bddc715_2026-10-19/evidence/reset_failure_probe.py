"""Offline/local-Mongo recovery failure probes; writes only its random test DB."""
import asyncio, importlib.util, json, os, subprocess, sys, uuid
from pathlib import Path
from datetime import datetime, timezone
ROOT=Path('/tmp/equinesync-pr465-bddc715/source')
sys.path[:0]=[str(ROOT/'backend'),str(ROOT/'backend/tests')]
os.environ.setdefault('APP_ENV','test')
os.environ.setdefault('JWT_SECRET','equinesync-test-jwt-secret-not-for-production-use')
os.environ.setdefault('MONGO_URL','mongodb://127.0.0.1:27017')
os.environ.setdefault('DB_NAME','equinesync_test_pr465_reset_unused')
from motor.motor_asyncio import AsyncIOMotorClient
from core import privileged_session as ps
from auth_security import issue_refresh_token, consume_refresh_token, session_revoked
spec=importlib.util.spec_from_file_location('review_reset',ROOT/'scripts/reset_platform_mfa.py')
reset=importlib.util.module_from_spec(spec); spec.loader.exec_module(reset)

class FailCollection:
    def __init__(self, coll, method, after=False): self.coll,self.method,self.after=coll,method,after
    def __getattr__(self,name):
        attr=getattr(self.coll,name)
        if name!=self.method: return attr
        async def fail(*a,**kw):
            if self.after: await attr(*a,**kw)
            raise RuntimeError('synthetic injected '+name+' failure')
        return fail
class DB:
    def __init__(self,db,name,method,after=False): self.db,self.name,self.method,self.after=db,name,method,after
    def __getattr__(self,name):
        c=getattr(self.db,name)
        return FailCollection(c,self.method,self.after) if name==self.name else c
    def __getitem__(self,name): return getattr(self,name)
async def seed(db):
    user={'id':'platform_probe','email':'platform_probe@example.invalid','role':'horse_owner','platform_role':'super_admin','mfa_enabled':True,'mfa_secret':'JBSWY3DPEHPK3PXP','mfa_recovery_hashes':['synthetic-hash'],'mfa_trusted_devices':[],'session_version':0}
    await db.users.insert_one(user.copy())
    claims=await ps.open_session(db,user,amr=['pwd','otp'])
    raw=await issue_refresh_token(db,user['id'],session_claims=claims)
    return user,claims,raw
async def case(db,name,collection,method,after=False):
    for n in await db.list_collection_names(): await db[n].delete_many({})
    original,claims,raw=await seed(db)
    args=reset.parse_args(['--email',original['email'],'--operator','synthetic reviewer','--reason','fault-path test','--ticket','TEST-465','--apply'])
    output=[]
    try: result=await reset.run(DB(db,collection,method,after),args,out=output.append); error=None
    except RuntimeError as e: result=None; error=str(e)
    post=await db.users.find_one({'id':original['id']})
    prior=await db.privileged_sessions.find_one({'sid':claims['sid']})
    record={'case':name,'exception':error,'return':result,'mfa_enabled_after':post['mfa_enabled'],'session_version_after':post['session_version'],'old_access_refused':session_revoked(post,{'sv':0}),'active_refresh_rows':await db.refresh_tokens.count_documents({'revoked':False}),'old_privileged_row_revoked':bool(prior['revoked_at']),'reset_audit_rows':await db.audit_log.count_documents({'action':reset.AUDIT_ACTION})}
    record['retry_result']=await reset.run(db,args,out=output.append)
    assert record['mfa_enabled_after'] is False and record['reset_audit_rows']==0 and record['retry_result']==4
    if collection in ('refresh_tokens','users'):
        # Model completion of documented re-enrollment by persisting new factor;
        # then run the real refresh consumer and privilege evaluator unchanged.
        await db.users.update_one({'id':original['id']},{'$set':{'mfa_enabled':True,'mfa_secret':'KRSXG5DSNFXGOIDB'}})
        refreshed=await consume_refresh_token(db,raw)
        payload={**refreshed['record']['session_claims'],'sv':refreshed['user'].get('session_version') or 0}
        v=await ps.evaluate(db,refreshed['user'],payload,'/api/admin/portal/me')
        record['old_refresh_accepted_after_reenrollment']=True
        record['renewed_access_refused']=session_revoked(refreshed['user'],payload)
        record['old_session_privilege_after_reenrollment']=v['ok']
        assert v['ok'] is True and record['renewed_access_refused'] is False
    assert not any('DONE:' in line for line in output)
    return record
async def main():
    c=AsyncIOMotorClient('mongodb://127.0.0.1:27017',serverSelectionTimeoutMS=3000)
    name='equinesync_test_pr465_reset_'+uuid.uuid4().hex
    db=c[name]
    try:
        await c.admin.command('ping')
        cases=[]
        for args in [('refresh_revocation_failure','refresh_tokens','update_many',False),('audit_write_failure','audit_log','insert_one',False),('reset_write_landed_reply_lost','users','update_one',True)]: cases.append(await case(db,*args))
        help_proc=subprocess.run([sys.executable,'-m','scripts.reset_platform_mfa','--help'],cwd=ROOT/'backend',env={'PATH':'/usr/local/bin:/usr/bin:/bin','HOME':str(ROOT.parent)},capture_output=True,text=True)
        assert help_proc.returncode==1 and 'No module named scripts.reset_platform_mfa' in help_proc.stderr
        return {'head':'bddc7152bed8bed366f8c913bcb69f187ee8b1b2','cases':cases,'documented_cli':{'exit_code':help_proc.returncode,'stderr':help_proc.stderr.strip()},'test_scope':'Actual reset.run, real local Mongo, one injected exception at a named boundary; reenrollment state model plus actual consume_refresh_token/evaluate, no external calls, no real account','cleanup':'test database dropped in finally'}
    finally: await c.drop_database(name); c.close()
if __name__=='__main__':
    result=asyncio.run(main())
    Path(__file__).with_suffix('.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result,indent=2))
