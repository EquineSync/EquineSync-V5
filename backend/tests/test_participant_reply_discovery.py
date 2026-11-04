"""Normal JWT/real Mongo recovery-discovery controls; no UI/provider proof."""
from copy import deepcopy
import uuid
import pytest
from core import input_recovery as recovery
from test_participant_inbox_reads import seed, headers, ACTORS, BARN, row
from test_participant_replies import payload

DISCOVERY='/api/recovery-drafts'

def open_reply(client,actor=('owner','horse_owner'),root='incoming-owner'):
    context=payload(client,actor,root)
    result=client.post('/api/recovery-drafts/open',headers=headers(*actor),json={'adapter':'participant_reply','subject_id':root,'record_id':root,'source_version':context['expected_context_version']})
    assert result.status_code==200,result.text
    return context,result.json()

def discover(client,actor=('owner','horse_owner'),**params):
    return client.get(DISCOVERY,headers=headers(*actor),params={'adapter':'participant_reply','subject_id':'incoming-'+actor[0],**params})

@pytest.mark.parametrize('actor',ACTORS)
def test_discovery_is_current_owned_metadata_not_key_body_or_send_grant(client,isolated_app_database,actor):
    db=seed(isolated_app_database);root='incoming-'+actor[0];_,private=open_reply(client,actor,root)
    result=discover(client,actor);assert result.status_code==200,result.text
    assert result.json()['drafts']==[{k:private[k] for k in ('draft_id','subject_id','record_id','source_version')}]
    assert not {'key_b64','binding','snapshot','body','ciphertext_b64'} & result.json()['drafts'][0].keys()
    assert result.headers['cache-control']=='no-store, private'
    assert db.messages.count_documents({})==3 and db.message_send_commands.count_documents({})==0
    assert db.notifications.count_documents({})==0

def test_discovery_does_not_include_other_authors_or_accept_staff_role(client,isolated_app_database):
    db=seed(isolated_app_database);_,owner=open_reply(client);_,rider=open_reply(client,('rider','rider'),'incoming-rider')
    assert [r['draft_id'] for r in discover(client).json()['drafts']]==[owner['draft_id']]
    denied=discover(client,('trainer','trainer'));assert denied.status_code==403 and rider['draft_id'] not in denied.text

@pytest.mark.parametrize('change',['revoked','role','disabled','facility'])
def test_current_actor_or_facility_restriction_hides_discovery_metadata(client,isolated_app_database,change):
    db=seed(isolated_app_database);_,private=open_reply(client)
    if change=='revoked':db.account_memberships.update_one({'user_id':'owner'},{'$set':{'membership_status':'revoked'}})
    elif change=='role':db.account_memberships.update_one({'user_id':'owner'},{'$set':{'role':'trainer'}})
    elif change=='disabled':db.users.update_one({'id':'owner'},{'$set':{'disabled':True}})
    else:db.barns.update_one({'id':BARN},{'$set':{'status':'disabled'}})
    response=discover(client);assert response.status_code in {401,403},response.text
    assert private['draft_id'] not in response.text and db.private_input_recovery.count_documents({'state':'active'})==1

def test_stale_unsent_draft_remains_held_and_is_never_migrated_deleted_or_made_sendable(client,isolated_app_database):
    db=seed(isolated_app_database);_,private=open_reply(client);save_words(client,private)
    before=deepcopy(db.private_input_recovery.find_one({'draft_id':private['draft_id']}))
    db.messages.update_one({'id':'incoming-owner'},{'$set':{'body':'Current changed root'}})
    response=discover(client);assert response.status_code==200 and response.json()['drafts']==[] and response.json()['held_drafts'] is True
    assert response.json()['unconfirmed_draft_ids']==[]
    assert db.private_input_recovery.find_one({'draft_id':private['draft_id']})==before
    assert db.message_send_commands.count_documents({})==0

def test_completed_original_reply_discovers_exact_old_parent_version_and_receipt_without_new_send(client,isolated_app_database):
    db=seed(isolated_app_database);body,private=open_reply(client)
    made=client.post('/api/messages/conversation/replies',headers=headers(),params={'conversation_id':'incoming-owner'},json=body)
    assert made.status_code==201,made.text
    current=client.get('/api/messages/conversation',headers=headers(),params={'conversation_id':'incoming-owner'});assert current.status_code==200
    assert current.json()['context_version']!=body['expected_context_version']
    found=discover(client);assert found.status_code==200,found.text
    assert found.json()['drafts']==[{k:private[k] for k in ('draft_id','subject_id','record_id','source_version')}]
    restored=client.get('/api/recovery-drafts/'+private['draft_id'],headers=headers());assert restored.status_code==200,restored.text
    receipt=client.get('/api/messages/conversation/reply-receipts',headers=headers(),params={'conversation_id':'incoming-owner','request_id':body['request_id']})
    assert receipt.status_code==200 and receipt.json()['result']==made.json()['result']
    assert db.message_send_commands.count_documents({})==1 and db.messages.count_documents({})==4

@pytest.mark.parametrize('mutation',['membership','binding'])
def test_late_actor_or_saved_binding_change_cannot_release_prior_descriptor(client,isolated_app_database,monkeypatch,mutation):
    db=seed(isolated_app_database);_,private=open_reply(client);original=recovery.authorize;hit=[]
    async def revoke(store,user,context,**kwargs):
        result=await original(store,user,context,**kwargs)
        if context.get('draft_id')==private['draft_id'] and not hit:
            hit.append(True)
            if mutation=='membership':db.account_memberships.update_one({'user_id':'owner'},{'$set':{'membership_status':'revoked'}})
            else:db.private_input_recovery.update_one({'draft_id':private['draft_id']},{'$set':{'record_id':'foreign-parent'}})
        return result
    monkeypatch.setattr(recovery,'authorize',revoke)
    result=discover(client);assert hit
    assert result.status_code in {403,409} and private['draft_id'] not in result.text

def test_discovery_paginates_only_current_owned_descriptors_without_keys(client,isolated_app_database):
    db=seed(isolated_app_database);body=payload(client);ids=sorted(str(uuid.uuid4()) for _ in range(101))
    db.private_input_recovery.insert_many([{'draft_id':d,'scope_key':'synthetic-'+d,'user_id':'owner','barn_id':BARN,'adapter':'participant_reply','subject_id':'incoming-owner','record_id':'incoming-owner','source_version':body['expected_context_version'],'state':'active'} for d in ids])
    first=discover(client);assert first.status_code==200,first.text
    assert len(first.json()['drafts'])==100 and first.json()['has_more'] is True and first.json()['next_after']==ids[99]
    last=discover(client,after=first.json()['next_after']);assert last.status_code==200 and [d['draft_id'] for d in last.json()['drafts']]==[ids[100]] and last.json()['has_more'] is False
    assert db.private_input_recovery.count_documents({})==101 and db.message_send_commands.count_documents({})==0

@pytest.mark.parametrize('actor',ACTORS)
def test_real_authority_query_aliases_transport_reserved_root_and_original_reply_once(client,isolated_app_database,actor):
    db=seed(isolated_app_database);old='incoming-'+actor[0];root='$$ROOT/slash?literal#é%'
    db.messages.update_one({'id':old},{'$set':{'id':root}})
    detail=client.get('/api/messages/conversation',headers=headers(*actor),params={'conversation_id':root});assert detail.status_code==200,detail.text
    body={'request_id':'opaque-root-reply-20261019','parent_message_id':root,'expected_context_version':detail.json()['context_version'],'body':'Synthetic deliberate text','attachment_ids':[]}
    made=client.post('/api/messages/conversation/replies',headers=headers(*actor),params={'conversation_id':root},json=body);assert made.status_code==201,made.text
    received=client.get('/api/messages/conversation/reply-receipts',headers=headers(*actor),params={'conversation_id':root,'request_id':body['request_id']})
    assert received.status_code==200 and received.json()['result']['conversation_id']==root
    assert db.messages.count_documents({})==4 and db.message_send_commands.count_documents({})==1


def test_optional_context_filter_is_exact_and_cannot_broaden_other_adapter_discovery(client,isolated_app_database):
    db=seed(isolated_app_database);_,private=open_reply(client)
    exact=discover(client,subject_id='incoming-owner');assert exact.status_code==200
    assert [row['draft_id'] for row in exact.json()['drafts']]==[private['draft_id']]
    other=discover(client,subject_id='incoming-rider');assert other.status_code==404 and private['draft_id'] not in other.text
    db.messages.insert_one(row('authorized-other-owner','owner'))
    narrow=discover(client,subject_id='authorized-other-owner');assert narrow.status_code==200 and narrow.json()['drafts']==[] and narrow.json()['held_drafts'] is False
    invalid=client.get(DISCOVERY,headers=headers(),params={'adapter':'ai_review','subject_id':'incoming-owner'})
    assert invalid.status_code==422 and private['draft_id'] not in invalid.text


def report_branch(client,private):
    reported=client.post('/api/recovery-drafts/'+private['draft_id']+'/branches',headers=headers(),json={'device_id':str(uuid.uuid4()),'branch_id':str(uuid.uuid4()),'state':'retained','revision':1,'write_id':str(uuid.uuid4())})
    assert reported.status_code==200,reported.text

def save_words(client,private):
    from test_participant_replies import cipher
    saved=client.put('/api/recovery-drafts/'+private['draft_id'],headers=headers(),json=cipher(private,{'form':{'body':'Private unsent words','attachment_ids':[]},'pendingCreate':None}))
    assert saved.status_code==200,saved.text

def test_stale_owned_exact_root_holds_new_input_but_other_roots_and_hidden_roots_do_not_leak_presence(client,isolated_app_database):
    db=seed(isolated_app_database);_,private=open_reply(client);save_words(client,private)
    before=deepcopy(db.private_input_recovery.find_one({'draft_id':private['draft_id']}))
    db.messages.update_one({'id':'incoming-owner'},{'$set':{'body':'Updated authorized body'}})
    stale=discover(client,subject_id='incoming-owner');assert stale.status_code==200,stale.text
    assert stale.json()['drafts']==[] and stale.json()['held_drafts'] is True
    db.messages.insert_one(row('other-owner','owner'))
    unrelated=discover(client,subject_id='other-owner');assert unrelated.status_code==200 and unrelated.json()['held_drafts'] is False and unrelated.json()['drafts']==[]
    db.messages.update_one({'id':'incoming-owner'},{'$set':{'visibility':'internal'}})
    denied=discover(client,subject_id='incoming-owner');assert denied.status_code==404 and 'held_drafts' not in denied.json() and private['draft_id'] not in denied.text
    assert db.private_input_recovery.find_one({'draft_id':private['draft_id']})==before
    assert db.message_send_commands.count_documents({})==0

def correct(client,monkeypatch,body='Lesson moves to noon.'):
    monkeypatch.setenv('COMMS_FEATURES','message_corrections')
    made=client.post('/api/messages/incoming-owner/corrections',headers=headers('trainer','trainer'),json={'body':body,'expected_version':1,'request_id':'cor-'+uuid.uuid4().hex[:12]})
    assert made.status_code==200,made.text

def test_opening_a_conversation_and_typing_nothing_never_holds_a_reply_after_a_correction(client,isolated_app_database,monkeypatch):
    """Opening makes an empty record. A real correction makes it stale. It held every new reply, with nothing to protect."""
    db=seed(isolated_app_database);_,private=open_reply(client)
    empty=deepcopy(db.private_input_recovery.find_one({'draft_id':private['draft_id']}))
    assert empty['snapshot'] is None and empty['revision']==0
    correct(client,monkeypatch)
    found=discover(client,subject_id='incoming-owner',device_check='true');assert found.status_code==200,found.text
    assert found.json()['drafts']==[] and found.json()['held_drafts'] is False
    # The server can't call it empty: the words may be on the device, so it's named back to its author to check.
    assert found.json()['unconfirmed_draft_ids']==[private['draft_id']]
    assert db.private_input_recovery.find_one({'draft_id':private['draft_id']})==empty   # discovery changes nothing
    body,fresh=open_reply(client)
    assert fresh['draft_id']!=private['draft_id'] and fresh['source_version']!=private['source_version']
    made=client.post('/api/messages/conversation/replies',headers=headers(),params={'conversation_id':'incoming-owner'},json=body)
    assert made.status_code==201,made.text

def test_a_device_that_reported_unsaved_words_holds_with_nothing_on_the_server(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);_,private=open_reply(client);report_branch(client,private)
    assert db.private_recovery_branches.count_documents({'draft_id':private['draft_id']})==1
    correct(client,monkeypatch)
    found=discover(client,subject_id='incoming-owner',device_check='true').json()
    assert found['held_drafts'] is True and found['unconfirmed_draft_ids']==[]

def test_a_discarded_branch_does_not_hold(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);_,private=open_reply(client)
    db.private_recovery_branches.insert_one({'_id':'b1','draft_id':private['draft_id'],'state':'discarded'})
    correct(client,monkeypatch)
    assert discover(client,subject_id='incoming-owner',device_check='true').json()['held_drafts'] is False

def test_unconfirmed_ids_are_only_ever_the_callers_own(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);_,mine=open_reply(client)
    db.private_input_recovery.insert_one({**db.private_input_recovery.find_one({'draft_id':mine['draft_id']},{'_id':0}),'_id':'someone-else','draft_id':'someone-else','user_id':'rider','scope_key':'other'})
    correct(client,monkeypatch)
    assert discover(client,subject_id='incoming-owner',device_check='true').json()['unconfirmed_draft_ids']==[mine['draft_id']]

def test_no_other_form_is_told_about_held_or_unconfirmed_replies(client,isolated_app_database):
    seed(isolated_app_database)
    other=client.get(DISCOVERY,headers=headers(),params={'adapter':'owner_update_edit'});assert other.status_code==200,other.text
    assert not {'held_drafts','unconfirmed_draft_ids'} & other.json().keys()

def test_words_saved_before_a_correction_still_hold_a_new_reply(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);_,private=open_reply(client);save_words(client,private)
    correct(client,monkeypatch)
    found=discover(client,subject_id='incoming-owner',device_check='true');assert found.status_code==200,found.text
    assert found.json()['drafts']==[] and found.json()['held_drafts'] is True

@pytest.mark.parametrize('kept',[{'revision':1},{'lifecycle':{'version':1,'kind':'completion_marker'}},{'snapshot':{'revision':1}}],ids=['saved_then_cleared','completion_marker','snapshot'])
def test_anything_but_a_provably_empty_record_still_holds(client,isolated_app_database,monkeypatch,kept):
    db=seed(isolated_app_database);_,private=open_reply(client)
    db.private_input_recovery.update_one({'draft_id':private['draft_id']},{'$set':kept})
    correct(client,monkeypatch)
    assert discover(client,subject_id='incoming-owner',device_check='true').json()['held_drafts'] is True

@pytest.mark.parametrize('state,held',[('ready',True),('staging',True),('discarded',False)])
def test_a_preserved_file_holds_even_with_no_text(client,isolated_app_database,monkeypatch,state,held):
    from core.recovery_attachments import COLLECTION
    db=seed(isolated_app_database);_,private=open_reply(client)
    db[COLLECTION].insert_one({'_id':private['draft_id']+':file','draft_id':private['draft_id'],'state':state})
    correct(client,monkeypatch)
    assert discover(client,subject_id='incoming-owner',device_check='true').json()['held_drafts'] is held

def test_an_empty_record_on_another_conversation_changes_nothing_here(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);db.messages.insert_one(row('other-owner','owner'));open_reply(client,root='other-owner')
    _,private=open_reply(client);save_words(client,private);correct(client,monkeypatch)
    assert discover(client,subject_id='other-owner',device_check='true').json()['held_drafts'] is False
    assert discover(client,subject_id='incoming-owner',device_check='true').json()['held_drafts'] is True

def test_a_client_that_does_not_check_its_device_stays_held(client,isolated_app_database,monkeypatch):
    """An older bundle or a native shell reads only held_drafts, so it must not be told a record it can't check is fine."""
    db=seed(isolated_app_database);_,private=open_reply(client)
    correct(client,monkeypatch)
    found=discover(client,subject_id='incoming-owner').json()
    assert found['held_drafts'] is True and found['unconfirmed_draft_ids']==[]

@pytest.mark.parametrize('mutation',['root_visibility','root_addressee','actor_role'])
def test_exact_root_and_current_actor_rechecked_after_metadata_authorization(client,isolated_app_database,monkeypatch,mutation):
    db=seed(isolated_app_database);_,private=open_reply(client);original=recovery.authorize;hit=[]
    async def revoke(store,user,context,**kwargs):
        result=await original(store,user,context,**kwargs)
        if context.get('draft_id')==private['draft_id'] and not hit:
            hit.append(True)
            if mutation=='root_visibility':db.messages.update_one({'id':'incoming-owner'},{'$set':{'visibility':'internal'}})
            elif mutation=='root_addressee':db.messages.update_one({'id':'incoming-owner'},{'$set':{'to_user_id':'peer'}})
            else:db.account_memberships.update_one({'user_id':'owner'},{'$set':{'role':'trainer'}})
        return result
    monkeypatch.setattr(recovery,'authorize',revoke)
    result=discover(client,subject_id='incoming-owner');assert hit
    assert result.status_code in {401,403,404,409},result.text
    assert private['draft_id'] not in result.text and 'held_drafts' not in result.json()

@pytest.mark.parametrize('completed',[False,True])
def test_completion_descriptor_requires_canonical_own_receipt_not_lifecycle_alone_and_preserves_marker(client,isolated_app_database,completed):
    from test_participant_replies import cipher
    db=seed(isolated_app_database);body,private=open_reply(client)
    if completed:
        made=client.post('/api/messages/conversation/replies',headers=headers(),params={'conversation_id':'incoming-owner'},json=body);assert made.status_code==201,made.text
    saved=client.put('/api/recovery-drafts/'+private['draft_id'],headers=headers(),json=cipher(private,{'_recovery_completed':True}))
    assert saved.status_code==200,saved.text
    before=deepcopy(db.private_input_recovery.find_one({'draft_id':private['draft_id']}))
    found=discover(client,subject_id='incoming-owner');assert found.status_code==200,found.text
    descriptor=found.json()['drafts'][0]
    assert descriptor=={**{k:private[k] for k in ('draft_id','subject_id','record_id','source_version')},**({'completed_reply':True} if completed else {})}
    assert found.json()['held_drafts'] is (not completed)
    assert db.private_input_recovery.find_one({'draft_id':private['draft_id']})==before and before['state']=='active'
    assert not {'snapshot','key_b64','body','ciphertext_b64','request_id'} & descriptor.keys()
    assert db.message_send_commands.count_documents({})==int(completed) and db.notifications.count_documents({})==0


def test_completion_proof_cannot_survive_late_own_root_revocation(client,isolated_app_database,monkeypatch):
    from test_participant_replies import cipher
    from core import participant_replies
    db=seed(isolated_app_database);body,private=open_reply(client)
    assert client.post('/api/messages/conversation/replies',headers=headers(),params={'conversation_id':'incoming-owner'},json=body).status_code==201
    assert client.put('/api/recovery-drafts/'+private['draft_id'],headers=headers(),json=cipher(private,{'_recovery_completed':True})).status_code==200
    original=participant_replies.get_receipt;hit=[]
    async def revoke(*args,**kwargs):
        value=await original(*args,**kwargs)
        if not hit:hit.append(True);db.messages.update_one({'id':'incoming-owner'},{'$set':{'visibility':'internal'}})
        return value
    monkeypatch.setattr(participant_replies,'get_receipt',revoke)
    response=discover(client,subject_id='incoming-owner');assert hit and response.status_code==404,response.text
    assert 'completed_reply' not in response.text and 'held_drafts' not in response.text and private['draft_id'] not in response.text

# Founder, 4 Nov 2026: a saved reply its author can't open any more can be discarded by them.
def stale(client,isolated_app_database,monkeypatch,*,words=None):
    db=seed(isolated_app_database);_,private=open_reply(client)
    if words is not None:
        from test_participant_replies import cipher
        saved=client.put('/api/recovery-drafts/'+private['draft_id'],headers=headers(),json=cipher(private,words))
        assert saved.status_code==200,saved.text
    correct(client,monkeypatch)
    monkeypatch.setenv('COMMS_FEATURES','message_corrections,saved_reply_discard')
    return db,private

UNSENT={'form':{'body':'Private unsent words','attachment_ids':[]},'pendingCreate':None}

def test_with_the_switch_off_nothing_new_is_listed(client,isolated_app_database,monkeypatch):
    _,private=stale(client,isolated_app_database,monkeypatch,words=UNSENT)
    monkeypatch.setenv('COMMS_FEATURES','message_corrections')
    assert 'stuck_drafts' not in discover(client,subject_id='incoming-owner',device_check='true').json()

def test_a_saved_reply_that_cant_be_opened_is_named_to_its_author_and_a_screen_that_doesnt_ask_isnt_told(client,isolated_app_database,monkeypatch):
    db,private=stale(client,isolated_app_database,monkeypatch,words=UNSENT)
    found=discover(client,subject_id='incoming-owner',device_check='true').json()
    assert found['held_drafts'] is True
    assert found['stuck_drafts']==[{'draft_id':private['draft_id'],'revision':1,'on_server':True}] and found['other_hold'] is False
    assert 'stuck_drafts' not in discover(client,subject_id='incoming-owner').json()

def test_one_that_can_still_be_opened_is_not_listed(client,isolated_app_database,monkeypatch):
    seed(isolated_app_database);open_reply(client)
    monkeypatch.setenv('COMMS_FEATURES','saved_reply_discard')
    assert discover(client,subject_id='incoming-owner',device_check='true').json()['stuck_drafts']==[]

def test_discarding_it_clears_the_hold_and_a_new_reply_goes_out(client,isolated_app_database,monkeypatch):
    db,private=stale(client,isolated_app_database,monkeypatch,words=UNSENT)
    copy=discover(client,subject_id='incoming-owner',device_check='true').json()['stuck_drafts'][0]
    gone=client.delete('/api/recovery-drafts/'+copy['draft_id'],headers=headers(),params={'expected_revision':copy['revision']})
    assert gone.status_code==200,gone.text
    after=discover(client,subject_id='incoming-owner',device_check='true').json()
    assert after['held_drafts'] is False and after['stuck_drafts']==[]
    body,_=open_reply(client)
    made=client.post('/api/messages/conversation/replies',headers=headers(),params={'conversation_id':'incoming-owner'},json=body)
    assert made.status_code==201,made.text

def test_a_send_not_yet_confirmed_cant_be_discarded(client,isolated_app_database,monkeypatch):
    db,private=stale(client,isolated_app_database,monkeypatch,words={'form':{'body':'Words','attachment_ids':[]},'pendingCreate':{'request_id':'pending-1'}})
    assert discover(client,subject_id='incoming-owner',device_check='true').json()['other_hold'] is True
    row=db.private_input_recovery.find_one({'draft_id':private['draft_id']})
    refused=client.delete('/api/recovery-drafts/'+private['draft_id'],headers=headers(),params={'expected_revision':row['revision']})
    assert refused.status_code==409 and refused.json()['detail']['code']=='recovery_submission_unresolved'
    assert discover(client,subject_id='incoming-owner',device_check='true').json()['held_drafts'] is True

def test_only_the_author_is_told_or_can_discard(client,isolated_app_database,monkeypatch):
    db,private=stale(client,isolated_app_database,monkeypatch,words=UNSENT)
    assert discover(client,actor=('trainer','trainer'),subject_id='incoming-owner',device_check='true').status_code==403
    refused=client.delete('/api/recovery-drafts/'+private['draft_id'],headers=headers('trainer','trainer'),params={'expected_revision':1})
    assert refused.status_code==404
    assert db.private_input_recovery.find_one({'draft_id':private['draft_id']})['state']=='active'

def test_a_copy_only_a_device_can_speak_for_says_so(client,isolated_app_database,monkeypatch):
    db,private=stale(client,isolated_app_database,monkeypatch)
    found=discover(client,subject_id='incoming-owner',device_check='true').json()
    assert found['stuck_drafts']==[{'draft_id':private['draft_id'],'revision':0,'on_server':False}]
    assert found['held_drafts'] is False

def test_nothing_is_offered_while_a_send_is_unresolved(client,isolated_app_database,monkeypatch):
    db,private=stale(client,isolated_app_database,monkeypatch,words=UNSENT)
    db.private_input_recovery.update_one({'draft_id':private['draft_id']},{'$set':{'lifecycle':{'unresolved_command':True}}})
    found=discover(client,subject_id='incoming-owner',device_check='true').json()
    assert found['other_hold'] is True and found['held_drafts'] is True

def test_what_a_copy_written_over_a_completion_marker_does(client,isolated_app_database):
    """Pinned, not endorsed: the server takes it, because resolving a real conflict writes a chosen copy over a marker on
    purpose. So the screen must not offer an empty copy (protectedDraftJournal.readConflicts). The row stops reading as a
    completed reply. The API still accepts a new reply, but the page stays bound to this row, so a person here stays held."""
    from test_participant_replies import cipher
    db=seed(isolated_app_database);body,private=open_reply(client)
    made=client.post('/api/messages/conversation/replies',headers=headers(),params={'conversation_id':'incoming-owner'},json=body)
    assert made.status_code==201,made.text
    marked=client.put('/api/recovery-drafts/'+private['draft_id'],headers=headers(),json=cipher(private,{'_recovery_completed':True}))
    assert marked.status_code==200,marked.text
    assert discover(client,subject_id='incoming-owner',device_check='true').json()['drafts'][0]['completed_reply'] is True
    over=cipher({**private,'revision':1},{'form':{'body':'','attachment_ids':[]},'pendingCreate':None})
    assert client.put('/api/recovery-drafts/'+private['draft_id'],headers=headers(),json={**over,'write_id':'reply-over-write-20261104'}).status_code==200
    assert db.private_input_recovery.find_one({'draft_id':private['draft_id']})['lifecycle']['kind']=='active_snapshot'
    found=discover(client,subject_id='incoming-owner',device_check='true').json()
    assert 'completed_reply' not in found['drafts'][0] and found['held_drafts'] is False
    current=client.get('/api/messages/conversation',headers=headers(),params={'conversation_id':'incoming-owner'}).json()
    latest=current['messages'][-1]['id']
    again=client.post('/api/messages/conversation/replies',headers=headers(),params={'conversation_id':'incoming-owner'},json={**body,'request_id':'second-reply-20261104','parent_message_id':latest,'expected_context_version':current['context_version'],'body':'A second reply'})
    assert again.status_code==201,again.text
