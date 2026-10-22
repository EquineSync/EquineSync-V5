"""Full assembled-app local HTTP reproduction of partial reset resurrection.
No external service calls. Synthetic account in a disposable local database.
Only injected fault: refresh_tokens.update_many during actual reset.run.
"""
import asyncio, importlib.util, json, os, sys, uuid
from pathlib import Path
ROOT=Path('/tmp/equinesync-pr465-bddc715/source')
DB_NAME='equinesync_test_pr465_auth_reset_'+uuid.uuid4().hex[:12]
sys.path[:0]=[str(ROOT/'backend'),str(ROOT/'backend/tests')]
os.environ.update(APP_ENV='test', DB_NAME=DB_NAME, MONGO_URL='mongodb://127.0.0.1:27017',SCHEDULER_ENABLED='false',ENABLE_SCHEDULER='false',RATE_LIMIT_ENABLED='false')
from conftest import apply_test_env_defaults
apply_test_env_defaults()
from server import app
from core.db import db, client as mongo_client
from core import mfa
from routes.auth import hash_pwd
import httpx

spec=importlib.util.spec_from_file_location('reset_probe_e2e',ROOT/'scripts/reset_platform_mfa.py')
reset=importlib.util.module_from_spec(spec);spec.loader.exec_module(reset)
class FailRefresh:
    def __init__(self,real): self.real=real
    def __getattr__(self,k): return getattr(self.real,k)
    async def update_many(self,*a,**kw): raise RuntimeError('synthetic refresh revocation outage')
class FailDB:
    def __init__(self,real): self.real=real
    def __getattr__(self,k): return FailRefresh(self.real[k]) if k=='refresh_tokens' else self.real[k]
    def __getitem__(self,k):return getattr(self,k)

async def main():
    secret=mfa.generate_secret();password='synthetic-password-465-e2e'
    email='reviewer-synthetic-465@example.invalid';uid='reviewer-synthetic-465'
    codes,hashes=mfa.new_recovery_codes()
    await db.users.insert_one({'id':uid,'email':email,'full_name':'Synthetic local reviewer','role':'horse_owner','platform_role':'super_admin','barn_id':'primary','email_verified':True,'minor_status':'adult','password_hash':hash_pwd(password),'mfa_enabled':True,'mfa_secret':secret,'mfa_recovery_hashes':hashes,'mfa_trusted_devices':[],'session_version':0})
    result={'head':'bddc7152bed8bed366f8c913bcb69f187ee8b1b2','scope':'full server.app via httpx ASGITransport; real auth and admin-portal routers; real local Mongo; no lifespan or provider calls','observations':[]}
    def record(step,response):
        result['observations'].append({'step':step,'http_status':response.status_code})
        assert response.status_code==200,(step,response.status_code,response.text)
        return response.json()
    def bearer(token):return {'Authorization':'Bearer '+token}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://local.test') as api:
            initial_login=record('initial_password_login',await api.post('/api/auth/login',json={'email':email,'password':password}))
            original=record('initial_mfa_verify',await api.post('/api/auth/mfa/verify',json={'challenge':initial_login['challenge'],'code':mfa.totp_now(secret)}))
            record('initial_portal_access',await api.get('/api/admin/portal/me',headers=bearer(original['token'])))
            args=reset.parse_args(['--email',email,'--operator','synthetic reviewer','--reason','local fault injection','--ticket','TEST-465','--apply'])
            try:await reset.run(FailDB(db),args,out=lambda s:None)
            except RuntimeError as e:result['reset_exception']=str(e)
            else:raise AssertionError('reset should fail')
            row=await db.users.find_one({'id':uid})
            result['after_reset']={'mfa_enabled':row['mfa_enabled'],'session_version':row['session_version'],'active_refresh_rows':await db.refresh_tokens.count_documents({'user_id':uid,'revoked':False}),'unrevoked_privileged_rows':await db.privileged_sessions.count_documents({'user_id':uid,'revoked_at':None}),'reset_audit_rows':await db.audit_log.count_documents({'action':reset.AUDIT_ACTION})}
            result['retry_reset_exit']=await reset.run(db,args,out=lambda s:None)
            old_denied=await api.get('/api/admin/portal/me',headers=bearer(original['token']))
            assert old_denied.status_code==401
            result['observations'].append({'step':'old_access_token_after_reset','http_status':old_denied.status_code})
            new_pwd=record('new_password_login_after_partial_reset',await api.post('/api/auth/login',json={'email':email,'password':password}))
            assert not new_pwd.get('mfa_required')
            enrollment=record('new_factor_enroll',await api.post('/api/auth/mfa/enroll',headers=bearer(new_pwd['token'])))
            confirmation=record('new_factor_confirm',await api.post('/api/auth/mfa/confirm',headers=bearer(new_pwd['token']),json={'code':mfa.totp_now(enrollment['secret'])}))
            result['reenrollment_sign_in_again']=confirmation['sign_in_again']
            # Original session has NOT presented this newly enrolled factor.
            refreshed=record('OLD_refresh_after_reenrollment',await api.post('/api/auth/refresh',json={'refresh_token':original['refresh_token']}))
            portal=record('OLD_session_restored_portal_access',await api.get('/api/admin/portal/me',headers=bearer(refreshed['token'])))
            result['old_session_restored_without_new_factor']=True
            result['final_reset_audit_rows']=await db.audit_log.count_documents({'action':reset.AUDIT_ACTION})
        return result
    finally:
        await asyncio.sleep(.2)
        await mongo_client.drop_database(DB_NAME)
        mongo_client.close()

if __name__=='__main__':
    result=asyncio.run(main())
    Path(__file__).with_suffix('.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result,indent=2))
