"""Context-only corrective controls and explicitly attributed historical-method diagnostic.

The snapshot seam runs one exact159 METHOD with current unmocked authorizers/JWT/Mongo;
it is not an actual full159 backend execution. Current controls never use that seam.
"""
from pathlib import Path
import hashlib
import pytest
from core import input_recovery as recovery
from test_participant_reply_discovery import seed,headers,open_reply,discover,BARN

SNAPSHOT_SHA = '3a141cddfb0ff6907981d1017559a0e4095894ac72f1725a58a285d40bdf02ca'

@pytest.mark.parametrize('mutation',['internal','unaddressed'])
def test_controlled_159_historical_method_reproduces_late_descriptor_release(client,isolated_app_database,monkeypatch,record_property,mutation):
    db=seed(isolated_app_database);_,private=open_reply(client);before_count=db.private_input_recovery.count_documents({});original=recovery.authorize;hit=[]
    async def late(store,user,context,**kwargs):
        value=await original(store,user,context,**kwargs)
        if context.get('draft_id')==private['draft_id'] and not hit:
            hit.append(True);db.messages.update_one({'id':'incoming-owner'}, {'$set': {'visibility':'internal'} if mutation=='internal' else {'to_user_id':'peer'}})
        return value
    path=Path(__file__).parent/'fixtures/participant_discovery_159.py.txt';raw=path.read_bytes();assert hashlib.sha256(raw).hexdigest()==SNAPSHOT_SHA
    namespace=dict(vars(recovery));namespace['authorize']=late;exec(compile(raw,str(path),'exec'),namespace)
    current_method=recovery.RecoveryStore.discover
    async def historical(store,*args,device_check=False,**kwargs):
        # The route passes a flag the pinned method predates.
        return await namespace['discover'](store,*args,**kwargs)
    try:
        with monkeypatch.context() as scoped:
            scoped.setattr(recovery.RecoveryStore,'discover',historical)
            response=client.get('/api/recovery-drafts',headers=headers(),params={'adapter':'participant_reply'})
            assert hit and response.status_code==200,response.text
            assert response.json()['drafts']==[{k:private[k] for k in ('draft_id','subject_id','record_id','source_version')}]
            record_property('controlled_historical_method','159e62b.discover '+SNAPSHOT_SHA)
            record_property('observed_historical_unauthorized_descriptor_status',response.status_code)
            record_property('observed_metadata_keys',','.join(sorted(response.json()['drafts'][0])))
    finally:
        assert recovery.RecoveryStore.discover is current_method
    assert db.private_input_recovery.count_documents({})==before_count and db.message_send_commands.count_documents({})==0
    denied=client.get('/api/recovery-drafts',headers=headers(),params={'adapter':'participant_reply'})
    assert denied.status_code==422 and private['draft_id'] not in denied.text and 'held_drafts' not in denied.text
    record_property('actual_current_omitted_context_status',denied.status_code)


def test_current_missing_context_fails_before_private_or_root_authorizer_and_ordinary_subject_stays_positive(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);_,private=open_reply(client);original=recovery.authorize;calls=[]
    async def trace(*args,**kwargs):calls.append(True);return await original(*args,**kwargs)
    monkeypatch.setattr(recovery,'authorize',trace)
    missing=client.get('/api/recovery-drafts',headers=headers(),params={'adapter':'participant_reply'})
    assert missing.status_code==422 and not calls and private['draft_id'] not in missing.text
    positive=discover(client);assert positive.status_code==200 and positive.json()['drafts'][0]['draft_id']==private['draft_id']
    assert calls and db.message_send_commands.count_documents({})==0

@pytest.mark.parametrize('size',[129,256])
def test_unicode_codepoint_root_bounds_unchanged_actual_JWT_and_exact_context(client,isolated_app_database,size):
    db=seed(isolated_app_database);root='🐴'*size;db.messages.update_one({'id':'incoming-owner'},{'$set':{'id':root}})
    response=client.get('/api/messages/conversation',headers=headers(),params={'conversation_id':root})
    assert response.status_code==200 and response.json()['conversation_id']==root
    opened=client.post('/api/recovery-drafts/open',headers=headers(),json={'adapter':'participant_reply','subject_id':root,'record_id':root,'source_version':response.json()['context_version']})
    assert opened.status_code==200,opened.text
    found=discover(client,subject_id=root);assert found.status_code==200 and found.json()['drafts'][0]['subject_id']==root
    assert db.messages.count_documents({})==3 and db.message_send_commands.count_documents({})==0
