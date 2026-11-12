import httpx
import pytest
from bson import ObjectId
from fastapi import FastAPI
from core import audit
from routes.admin_portal import build_router
from core.editor_commands import COLLECTION
from test_onboarding_recovery_commands import run_db
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)
from audit_test_support import fake_audit_store  # noqa: E402  (P01-E2: the fail-closed tier needs an acknowledging store)

async def app_for(db,user):
    async def current():return user
    app=FastAPI();app.include_router(build_router(db=db,get_current_user=current));return app
async def src(c,adapter,subject):
    r=await c.get('/editor-sources/'+adapter,params={'subject_id':subject});assert r.status_code==200,r.text;return r.json()['source_version']
def cmd(subject,data,version,key='admin-command'):
    return {'request_id':key,'base_version':version,'context':{'subject_id':subject,'source_version':'everyday-editor:v1'},'data':data}

@pytest.mark.requires_mongo
def test_facility_profile_receipt_scope_stale_source_and_barn_admin_denial(_require_mongo,monkeypatch):
    async def noop(**kwargs):pass
    monkeypatch.setattr(audit,'record',noop);fake_audit_store(monkeypatch)  # P01-E2: the admin editors are fail-closed now; an acknowledging in-memory store
    async def check(db):
        user={'id':'operator','barn_id':'own','role':'admin','platform_role':'super_admin','_privileged_session':proven_verdict()}
        await db.users.insert_one(dict(user));await db.barns.insert_one({'id':'target','name':'Before','status':'active','stripe_customer_id':'private-provider-reference'})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=await app_for(db,user)),base_url='http://test') as c:
            v=await src(c,'admin_facility_editor','target');b=cmd('target',{'name':'After','notes':'Private operator note'},v)
            r=await c.post('/editor-commands/admin_facility_editor/edit',json=b);assert r.status_code==200,r.text
            assert (await db.barns.find_one({'id':'target'}))['name']=='After'
            assert (await c.post('/editor-commands/admin_facility_editor/edit',json=b)).json()==r.json()
            row=await db[COLLECTION].find_one({});assert 'Private operator note' not in str(row) and 'private-provider-reference' not in str(row)
            stale=await c.post('/editor-commands/admin_facility_editor/edit',json={**b,'request_id':'new-stale'})
            assert stale.status_code==409 and stale.json()['detail']['code']=='editor_command_rejected'
            user.pop('platform_role');assert (await c.get('/editor-sources/admin_facility_editor',params={'subject_id':'target'})).status_code==403
    run_db(check)

@pytest.mark.requires_mongo
def test_support_note_is_single_effect_and_never_enters_receipt_or_audit(_require_mongo,monkeypatch):
    calls=[]
    async def audit_record(**kwargs):calls.append(kwargs)
    monkeypatch.setattr(audit,'record',audit_record);store=fake_audit_store(monkeypatch)  # P01-E2: the note is a fail-closed action; its intent / outcome rows land here
    async def check(db):
        user={'id':'support','barn_id':'own','platform_role':'support_admin','_privileged_session':proven_verdict()};await db.users.insert_one(dict(user))
        oid=ObjectId();await db.support_tickets.insert_one({'_id':oid,'id':'ticket','status':'new','internal_notes':[]})
        subject='st_'+str(oid)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=await app_for(db,user)),base_url='http://test') as c:
            b=cmd(subject,{'body':'Private ticket note'},await src(c,'admin_support_editor',subject));b['context']['record_id']='note'
            r=await c.post('/editor-commands/admin_support_editor/notes',json=b);assert r.status_code==200,r.text
            await c.post('/editor-commands/admin_support_editor/notes',json=b)
            assert len((await db.support_tickets.find_one({'id':'ticket'}))['internal_notes'])==1
            assert 'Private ticket note' not in str(await db[COLLECTION].find_one({})) and 'Private ticket note' not in str([x.get('metadata') for x in calls])
            assert 'Private ticket note' not in str(store.rows) and [r['action'] for r in store.rows if r['action'].startswith('admin.portal.support')]==['admin.portal.support.add_note.intent','admin.portal.support.add_note']
            await db.users.update_one({'id':'support'},{'$set':{'platform_role':'billing_admin','_privileged_session':proven_verdict()}})
            assert (await c.get('/editor-commands/admin_support_editor/notes/admin-command')).status_code==403
    run_db(check)

@pytest.mark.requires_mongo
def test_actual_admin_write_rejects_racing_new_field(_require_mongo,monkeypatch):
    async def noop(**kwargs):pass
    monkeypatch.setattr(audit,'record',noop);fake_audit_store(monkeypatch)  # P01-E2: the admin editors are fail-closed now; an acknowledging in-memory store
    async def check(db):
        user={'id':'operator','barn_id':'own','platform_role':'super_admin','_privileged_session':proven_verdict()};await db.users.insert_one(dict(user));await db.barns.insert_one({'id':'target','name':'Before'})
        class Collection:
            def __getattr__(self,k):return getattr(db.barns,k)
            async def update_one(self,q,u,*a,**kw):
                if '$and' in q:await db.barns.update_one({'id':'target'},{'$set':{'concurrent_added':'preserve'}})
                return await db.barns.update_one(q,u,*a,**kw)
        class Wrapped:
            def __getitem__(self,k):return Collection() if k=='barns' else db[k]
            def __getattr__(self,k):return self[k]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=await app_for(Wrapped(),user)),base_url='http://test') as c:
            b=cmd('target',{'name':'Would overwrite'},await src(c,'admin_facility_editor','target'))
            r=await c.post('/editor-commands/admin_facility_editor/edit',json=b);assert r.status_code==409,r.text
            row=await db.barns.find_one({'id':'target'});assert row['name']=='Before' and row['concurrent_added']=='preserve'
            assert (await c.get('/editor-commands/admin_facility_editor/edit/admin-command')).json()['state']=='pending'
    run_db(check)

@pytest.mark.requires_mongo
def test_invalid_admin_input_has_no_claim_and_review_contains_only_allowed_fields(_require_mongo,monkeypatch):
    async def noop(**kwargs):pass
    monkeypatch.setattr(audit,'record',noop);fake_audit_store(monkeypatch)  # P01-E2: the admin editors are fail-closed now; an acknowledging in-memory store
    async def check(db):
        user={'id':'operator','barn_id':'own','platform_role':'super_admin','_privileged_session':proven_verdict()}
        await db.users.insert_one(dict(user));await db.barns.insert_one({'id':'target','name':'Before','status':'active','stripe_customer_id':'secret-reference'})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=await app_for(db,user)),base_url='http://test') as c:
            v=await src(c,'admin_facility_editor','target')
            r=await c.post('/editor-commands/admin_facility_editor/edit',json=cmd('target',{'contact_email':'broken'},v))
            assert r.status_code==422 and r.json()['detail']['code']=='editor_command_rejected'
            assert await db[COLLECTION].count_documents({})==0
            r=await c.get('/editor-sources/admin_facility_editor',params={'subject_id':'target','review':'true'})
            assert r.status_code==200,r.text
            assert r.json()['review']==[{'label':'current record','values':{'name':'Before','status':'active'}}]
            assert 'secret-reference' not in r.text
    run_db(check)

@pytest.mark.requires_mongo
def test_admin_lost_receipt_recovers_atomic_effect_without_duplicate_note(_require_mongo,monkeypatch):
    async def noop(**kwargs):pass
    monkeypatch.setattr(audit,'record',noop);fake_audit_store(monkeypatch)  # P01-E2: the admin editors are fail-closed now; an acknowledging in-memory store
    async def check(db):
        user={'id':'support','barn_id':'own','platform_role':'support_admin','_privileged_session':proven_verdict()};await db.users.insert_one(dict(user))
        oid=ObjectId();subject='st_'+str(oid)
        await db.support_tickets.insert_one({'_id':oid,'id':'ticket','status':'new','internal_notes':[]})
        class BrokenReceipt:
            def __getattr__(self,k):return getattr(db[COLLECTION],k)
            async def update_one(self,q,u,*a,**kw):
                if u.get('$set',{}).get('state')=='completed' and not u['$set'].get('reconciled_from_domain_proof'):raise RuntimeError('reply lost after effect')
                return await db[COLLECTION].update_one(q,u,*a,**kw)
        class Wrapped:
            def __getitem__(self,k):return BrokenReceipt() if k==COLLECTION else db[k]
            def __getattr__(self,k):return self[k]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=await app_for(Wrapped(),user),raise_app_exceptions=False),base_url='http://test') as c:
            body=cmd(subject,{'body':'Must appear once'},await src(c,'admin_support_editor',subject));body['context']['record_id']='note'
            # R-487-D07: an opted-in command reads a lost final write back and answers held (409), never a 500
            lost=await c.post('/editor-commands/admin_support_editor/notes',json=body)
            assert lost.status_code==409 and lost.json()['detail']['code']=='editor_receipt_pending',lost.text
            reply=await c.get('/editor-commands/admin_support_editor/notes/admin-command')
            assert reply.status_code==200 and reply.json()['state']=='completed'
            await c.get('/editor-commands/admin_support_editor/notes/admin-command')
            assert len((await db.support_tickets.find_one({'id':'ticket'}))['internal_notes'])==1
            assert 'Must appear once' not in reply.text
            wrong=cmd(subject,{'status':'resolved'},await src(c,'admin_support_editor',subject),'different-command');wrong['context']['record_id']='note'
            assert (await c.post('/editor-commands/admin_support_editor/status',json=wrong)).status_code==422
            assert await db[COLLECTION].count_documents({})==1
    run_db(check)

def test_private_admin_pending_reference_is_bound_to_action_and_editor():
    from fastapi import HTTPException
    from core.recovery_admin_editors import validate_payload
    for pending in ({'request_id':'bad','action':'disable','state':'unknown'}, {'request_id':'valid-reference','action':'charge','state':'unknown'}, {'request_id':'valid-reference','action':'disable','state':'completed'}):
        with pytest.raises(HTTPException):validate_payload('admin_facility_status_editor',{'form':{},'pendingCreate':pending},{'record_id':'disable'})
    good={'form':{},'pendingCreate':{'request_id':'valid-reference','action':'disable','state':'unknown'}}
    validate_payload('admin_facility_status_editor',good,{'record_id':'disable'})
    with pytest.raises(HTTPException):validate_payload('admin_facility_status_editor',good,{'record_id':'reenable'})

@pytest.mark.requires_mongo
def test_admin_noop_has_exact_proof_even_if_final_receipt_is_lost(_require_mongo,monkeypatch):
    async def noop(**kwargs):pass
    monkeypatch.setattr(audit,'record',noop);fake_audit_store(monkeypatch)  # P01-E2: the admin editors are fail-closed now; an acknowledging in-memory store
    async def check(db):
        user={'id':'operator','barn_id':'own','platform_role':'super_admin','_privileged_session':proven_verdict()}
        await db.users.insert_many([dict(user),{'id':'target','barn_id':'own','role_status':'active','account_status':'active'}])
        class BrokenReceipt:
            def __getattr__(self,k):return getattr(db[COLLECTION],k)
            async def update_one(self,q,u,*a,**kw):
                if u.get('$set',{}).get('state')=='completed' and not u['$set'].get('reconciled_from_domain_proof'):raise RuntimeError('lost')
                return await db[COLLECTION].update_one(q,u,*a,**kw)
        class Wrapped:
            def __getitem__(self,k):return BrokenReceipt() if k==COLLECTION else db[k]
            def __getattr__(self,k):return self[k]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=await app_for(Wrapped(),user),raise_app_exceptions=False),base_url='http://test') as c:
            b=cmd('target',{},await src(c,'admin_user_action_editor','target'));b['context']['record_id']='reactivate'
            # R-487-D07: an opted-in command reads a lost final write back and answers held (409), never a 500
            lost=await c.post('/editor-commands/admin_user_action_editor/reactivate',json=b)
            assert lost.status_code==409 and lost.json()['detail']['code']=='editor_receipt_pending',lost.text
            r=await c.get('/editor-commands/admin_user_action_editor/reactivate/admin-command');assert r.json()['state']=='completed'
            from core.helpers import _user_safe
            assert '_editor_command_proofs' not in _user_safe(await db.users.find_one({'id':'target'}))
    run_db(check)


def test_install_fails_closed_when_a_declared_route_is_missing():
    import re
    from fastapi import APIRouter
    from core.admin_editor_commands import SPECS,install
    _,_,method,path,_,_=SPECS[0]
    with pytest.raises(RuntimeError,match=re.escape(f'{method} {path}')):install(APIRouter(),None,lambda:None)


def test_an_emergency_access_draft_is_a_super_admins_alone():
    import asyncio
    from fastapi import HTTPException
    from core import recovery_admin_editors as editors
    from privileged_session_support import proven_verdict
    context = {'adapter': 'admin_emergency_access_editor', 'source_version': editors.SOURCE_VERSION}

    def check(role):
        class Users:
            async def find_one(self, *_a):
                return {'platform_role': role}
        db = type('Db', (), {'users': Users()})()
        return asyncio.run(editors.authorize(db, {'id': 'a', 'platform_role': role, '_privileged_session': proven_verdict()}, context))
    assert check('super_admin') is None
    for role in ('platform_admin', 'support_admin', 'billing_admin', 'read_only_auditor'):
        with pytest.raises(HTTPException) as refused:
            check(role)
        assert refused.value.status_code == 403
    editors.validate_payload('admin_emergency_access_editor', {'form': {'barnId': 'b', 'reason': 'r', 'summary': 's'}, 'baseVersion': 'new'})
    with pytest.raises(HTTPException):
        editors.validate_payload('admin_emergency_access_editor', {'form': {'password': 'x'}, 'baseVersion': 'new'})
    for forged in ({'request_id': 'attempt-1', 'action': 'disable', 'state': 'sending'}, {'request_id': 'attempt-1', 'action': 'open', 'state': 'done'}):
        with pytest.raises(HTTPException) as refused:
            editors.validate_payload('admin_emergency_access_editor', {'form': {'barnId': 'b'}, 'baseVersion': 'new', 'pendingCreate': forged})
        assert refused.value.status_code == 422

