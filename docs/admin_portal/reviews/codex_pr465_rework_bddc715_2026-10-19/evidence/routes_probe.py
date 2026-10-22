from datetime import datetime, timedelta, timezone
import json
from privileged_session_support import establish_privileged_session
from core.privileged_session import HEADER


def test_stale_stepup_protected_control_and_unguarded_mutations(client, isolated_app_database):
    db=isolated_app_database
    db.users.insert_one({'id':'routes-operator','role':'admin','platform_role':'super_admin','barn_id':'routes-home','email_verified':True,'full_name':'Synthetic Operator'})
    db.barns.insert_many([{'id':'routes-home','status':'active'},{'id':'routes-disabled','status':'disabled'}])
    db.users.insert_one({'id':'routes-target','role':'horse_owner','barn_id':'routes-home','account_status':'suspended','full_name':'Synthetic Target'})
    db.users.insert_one({'id':'routes-provider','role':'service_provider','barn_id':'routes-home','full_name':'Synthetic Provider'})
    token=establish_privileged_session(db,'routes-operator')
    db.privileged_sessions.update_many({'user_id':'routes-operator'},{'$set':{'step_up_at':(datetime.now(timezone.utc)-timedelta(minutes=11)).isoformat()}})
    h={'Authorization':'Bearer '+token}
    results=[]
    for method,path,body in [
        ('POST','/api/admin/portal/users/routes-target/suspend',None),
        ('POST','/api/admin/portal/users/routes-target/reactivate',None),
        ('POST','/api/admin/portal/facilities/routes-disabled/reenable',None),
        ('POST','/api/admin/provider-invoices/run',None),
    ]:
        r=client.request(method,path,headers=h,json=body)
        results.append({'method':method,'path':path,'status':r.status_code,'privileged_header':r.headers.get(HEADER),'body':r.json()})
    assert results[0]['status']==403 and results[0]['privileged_header']=='step_up_required'
    assert [r['status'] for r in results[1:]]==[200,200,200],results
    assert db.users.find_one({'id':'routes-target'})['account_status']=='active'
    assert db.barns.find_one({'id':'routes-disabled'})['status']=='active'
    print(json.dumps({'control':'11-minute-old second-factor proof, active privileged session','observed':results},indent=2))

def test_notification_platform_branch_bypasses_mfa(client, isolated_app_database, monkeypatch):
    from core.auth import create_token
    import notifications
    db=isolated_app_database
    uid='routes-push-operator'
    db.users.insert_one({'id':uid,'role':'horse_owner','platform_role':'super_admin','barn_id':'routes-home','mfa_enabled':True,'email_verified':True,'full_name':'Synthetic Operator'})
    token=create_token(uid,'horse_owner','routes-home')
    db[notifications.PUSH_TOKEN_COLLECTION].insert_one({'user_id':uid,'enabled':True,'provider':'expo','expo_push_token':'ExponentPushToken[synthetic-route-review]','token_hash':'synthetic-hash','token_hash_short':'synthetic','updated_at':datetime.now(timezone.utc).isoformat()})
    calls=[]
    class Response:
        status_code=200
        headers={'content-type':'application/json'}
        def json(self): return {'data':{'status':'ok','id':'synthetic-ticket'}}
    class Http:
        def __init__(self,*a,**kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self,*args): pass
        async def post(self,url,**kwargs):
            calls.append({'url':url,'target':'synthetic-own-device'})
            return Response()
    monkeypatch.setattr(notifications.httpx,'AsyncClient',Http)
    h={'Authorization':'Bearer '+token}
    control=client.get('/api/admin/portal/me',headers=h)
    r=client.post('/api/notifications/push-proof/send-me',headers=h)
    assert control.status_code==403 and control.headers.get(HEADER)=='no_session'
    assert r.status_code==200 and len(calls)==1,(r.status_code,r.text,calls)
    print(json.dumps({'control_status':control.status_code,'control_header':control.headers.get(HEADER),'push_status':r.status_code,'provider_stub_calls':calls,'response':r.json()},indent=2))
