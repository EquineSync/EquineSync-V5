"""Actual mounted scheduling owner and guardian/arena rules, synthetic DB only."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError
from core import schedule_change_proposals as sc, input_recovery
from routes.operations import build_router
from test_ai_care_checklists import DB, Collection, matches


class GuardedCollection(Collection):
    def __init__(self, name, db):
        super().__init__(); self.name, self.db = name, db
    async def insert_one(self, doc, **kwargs):
        assert self.name == sc.COLLECTION, 'Unexpected domain effect: ' + self.name
        if self.db.before_insert:
            callback, self.db.before_insert = self.db.before_insert, None
            await callback(doc)
        if any(row.get('_id') == doc.get('_id') for row in self.rows): raise DuplicateKeyError('duplicate')
        self.rows.append(deepcopy(doc)); self.db.writes.append((self.name, deepcopy(doc)))
        return SimpleNamespace(inserted_id=doc['_id'])
    async def update_one(self, *args, **kwargs): raise AssertionError('No domain updates allowed')
    async def update_many(self, *args, **kwargs): raise AssertionError('No domain updates allowed')
    async def delete_one(self, *args, **kwargs): raise AssertionError('No deletion allowed')


class Store(DB):
    def __init__(self): super().__init__(); self.writes=[]; self.before_insert=None
    def __getitem__(self, name):
        if name not in self: self[name]=GuardedCollection(name,self)
        return dict.__getitem__(self,name)


ROOT='/api/lesson-change-proposals'

def setup(role='trainer'):
    db=Store(); actor={'id':'trainer','barn_id':'barn','role':role,'email_verified':True}
    db.users.rows=[deepcopy(actor)]; db.barns.rows=[{'id':'barn','status':'active'}]
    db.lessons.rows=[{'id':'lesson','barn_id':'barn','trainer_id':'trainer','rider_id':'rider','horse_id':'horse','start_time':'2026-11-02T10:00:00Z','duration_min':30,'status':'scheduled','updated_at':'v1'}]
    db.riders.rows=[{'id':'rider','barn_id':'barn','full_name':'Synthetic rider','birthdate':'2014-01-01','minor_status':'under_13'}]
    db.arena_schedule_blocks.rows=[{'id':'block','barn_id':'barn','data':{'date':'2026-11-02','arena_name':'Indoor','start_time':'11:00','end_time':'12:00','status':'approved','title':'Other private title'}}]
    db.ai_draft_sources.rows=[{'id':'source','user_id':'trainer','barn_id':'barn','source_type':'lesson_schedule','sha256':'a'*64,'status':'uploaded'}]
    db.ai_draft_jobs.rows=[{'id':'job','user_id':'trainer','barn_id':'barn','source_type':'lesson_schedule','source_id':'source','source_sha256':'a'*64,'status':'draft_ready','draft_result':{'draft_schedule_candidates':[{'date':'2026-11-02','start_time':'11:00','duration':30,'location':'Indoor','send_allowed':True,'guardian_approved':True}], 'draft_notification_preview':{'message':'Untrusted source text','send_allowed':True}}}]
    async def current(): return deepcopy(actor)
    async def lists(*args,**kwargs): return []
    app=FastAPI(); app.include_router(build_router(db=db,get_current_user=current,list_collection=lists,clean=lambda x:x,new_id=lambda:'unused'),prefix='/api')
    return db,actor,TestClient(app)


def selection(**changes):
    return {'job_id':'job','lesson_id':'lesson','candidate_index':0,'proposed_date':'2026-11-02','proposed_time':'11:15','duration_min':30,'arena_name':'Indoor','reason':'Review the recorded time change.',**changes}


def body(client, **changes):
    view=client.post(ROOT+'/context',json=selection()); assert view.status_code==200,view.text
    return {**selection(),'request_id':'request-one','expected_output_version':view.json()['output_version'],'context_version':view.json()['context_version'],'confirm_review':True,**changes}


def test_real_guardian_arena_holds_no_calendar_or_send():
    db,_,client=setup(); before=deepcopy(db.lessons.rows)
    response=client.post(ROOT+'/confirm',json=body(client)); assert response.status_code==201,response.text
    row=response.json(); view=row['reviewed_context']
    assert row['state']=='held_for_agreement' and row['messages_sent'] is False and row['calendar_changed'] is False
    assert view['blockers']==['scheduling_agreement_required','guardian_agreement_required','arena_agreement_required']
    assert view['arena']['conflict_count']==1 and view['guardian']['decision']!='allow'
    assert view['communications']['send_allowed'] is False
    assert 'send_allowed' not in view['candidate'] and 'guardian_approved' not in view['candidate']
    assert db.lessons.rows==before and len(db.writes)==1
    assert 'Other private title' not in response.text and 'Untrusted source text' not in response.text
    assert response.headers['cache-control']=='private, no-store'


def test_existing_clear_adult_rules_still_do_not_approve_or_send():
    db,_,client=setup(); db.riders.rows[0].update(birthdate='1990-01-01',minor_status='adult'); db.arena_schedule_blocks.rows=[]
    response=client.post(ROOT+'/confirm',json=body(client)); assert response.status_code==201,response.text
    view=response.json()['reviewed_context']; assert view['blockers']==['scheduling_agreement_required']
    assert view['guardian']['decision']=='allow' and view['guardian']['change_agreement_approved'] is False
    assert view['arena']['requires_review'] is False and view['communications']['status']=='not_approved'


@pytest.mark.parametrize('mutation', ['lesson','job','source','rider','arena','guardian'])
def test_exact_version_rejects_changed_current_source(mutation):
    db,_,client=setup(); command=body(client)
    if mutation=='lesson': db.lessons.rows[0]['updated_at']='v2'
    elif mutation=='job': db.ai_draft_jobs.rows[0]['draft_result']['draft_schedule_candidates'][0]['start_time']='12:00'
    elif mutation=='source': db.ai_draft_sources.rows[0]['sha256']='b'*64
    elif mutation=='rider': db.riders.rows[0]['minor_status']='unknown'; db.riders.rows[0]['birthdate']=None
    elif mutation=='arena': db.arena_schedule_blocks.rows[0]['data']['end_time']='12:30'
    else: db.guardian_links.rows=[{'id':'new-link','barn_id':'barn','student_profile_id':'rider:rider','guardian_user_id':'guardian','status':'pending'}]
    response=client.post(ROOT+'/confirm',json=command)
    assert response.status_code==201,response.text
    assert response.json()['state']=='rejected' and len(db.writes)==1
    assert response.json()['calendar_changed'] is False
    replay=client.post(ROOT+'/confirm',json=command)
    assert replay.json()==response.json() and len(db.writes)==1


@pytest.mark.parametrize('role',['horse_owner','groom','working_student','barn_owner','parent'])
def test_denied_roles_have_no_source_or_proposal_disclosure(role):
    db,_,client=setup(role); response=client.get(ROOT+'/sources')
    assert response.status_code==403 and db.writes==[]


@pytest.mark.parametrize('field,value',[('trainer_id','other'),('barn_id','foreign')])
def test_current_lesson_ownership(field,value):
    db,_,client=setup(); db.lessons.rows[0][field]=value
    assert client.post(ROOT+'/context',json=selection()).status_code==404
    assert db.writes==[]


def test_revoked_current_actor_cannot_read_receipt_or_history():
    db,_,client=setup(); command=body(client); assert client.post(ROOT+'/confirm',json=command).status_code==201
    db.users.rows[0]['disabled']=True
    for path in [ROOT,ROOT+'/sources',ROOT+'/receipts/request-one']:
        assert client.get(path).status_code==403


def test_exact_replay_and_changed_request_conflict():
    db,_,client=setup(); command=body(client)
    first=client.post(ROOT+'/confirm',json=command); second=client.post(ROOT+'/confirm',json=command)
    assert first.status_code==second.status_code==201 and first.json()==second.json() and len(db.writes)==1
    assert client.post(ROOT+'/confirm',json={**command,'reason':'Different review'}).status_code==409
    assert len(db.writes)==1


def test_concurrent_same_request_unique_insert_returns_winner():
    db,_,client=setup(); command=body(client)
    async def winner(row): db[sc.COLLECTION].rows.append(deepcopy(row))
    db.before_insert=winner
    response=client.post(ROOT+'/confirm',json=command)
    assert response.status_code==201 and len(db[sc.COLLECTION].rows)==1 and db.writes==[]


def test_concurrent_changed_request_never_returns_other_body():
    db,_,client=setup(); command=body(client)
    async def winner(row):
        other=deepcopy(row); other['body_hash']='different'; db[sc.COLLECTION].rows.append(other)
    db.before_insert=winner
    assert client.post(ROOT+'/confirm',json=command).status_code==409


def test_lost_reply_original_receipt_read_is_effect_free():
    db,_,client=setup(); command=body(client)
    assert client.post(ROOT+'/confirm',json=command).status_code==201
    before=deepcopy(db.writes)
    receipt=client.get(ROOT+'/receipts/request-one'); assert receipt.status_code==200
    assert receipt.json()['request_id']==command['request_id'] and db.writes==before
    assert client.get(ROOT+'/receipts/unrecorded').status_code==404 and db.writes==before


def test_history_reports_current_changes_without_authorizing_mutation():
    db,_,client=setup(); assert client.post(ROOT+'/confirm',json=body(client)).status_code==201
    db.arena_schedule_blocks.rows=[]
    recent=client.get(ROOT); assert recent.status_code==200,recent.text
    row=recent.json()['proposals'][0]
    assert row['source_current'] is False and row['state']=='held_for_agreement'
    assert row['current_context']['arena']['requires_review'] is False
    assert row['reviewed_context']['arena']['requires_review'] is True
    assert len(db.writes)==1


def test_foreign_owned_job_and_deleted_source_are_denied():
    db,_,client=setup(); db.ai_draft_jobs.rows[0]['user_id']='someone-else'
    assert client.get(ROOT+'/sources').json()=={'jobs':[]}
    assert client.post(ROOT+'/context',json=selection()).status_code==404
    db.ai_draft_jobs.rows[0]['user_id']='trainer'; db.ai_draft_sources.rows[0]['deleted_at']='now'
    assert client.post(ROOT+'/context',json=selection()).status_code==404


@pytest.mark.parametrize('collection', ['ai_draft_jobs', 'ai_draft_sources'])
@pytest.mark.parametrize('after_review', [False, True])
def test_discarded_source_or_job_cannot_support_a_new_proposal(collection, after_review):
    db, _, client = setup()
    command = body(client) if after_review else None
    before_lessons = deepcopy(db.lessons.rows)
    before_arena = deepcopy(db.arena_schedule_blocks.rows)
    # Discard is an independent marker; legacy ready/uploaded status may remain.
    db[collection].rows[0]['discarded_at'] = '2026-10-18T00:00:00Z'
    assert client.get(ROOT+'/sources').json() == {'jobs': []}
    assert client.post(ROOT+'/context', json=selection()).status_code == 404
    assert db.writes == []
    if command:
        response = client.post(ROOT+'/confirm', json=command)
        assert response.status_code == 201, response.text
        assert response.json()['state'] == 'rejected'
        assert response.json()['calendar_changed'] is False
        assert response.json()['messages_sent'] is False
        assert len(db.writes) == 1 and db.writes[0][0] == sc.COLLECTION
        replay = client.get(ROOT+'/receipts/'+command['request_id'])
        assert replay.json() == response.json() and len(db.writes) == 1
    assert db.lessons.rows == before_lessons and db.arena_schedule_blocks.rows == before_arena


@pytest.mark.parametrize('changes',[{'candidate_index':True},{'duration_min':0},{'proposed_time':'11:00Z'},{'proposed_date':'2026-02-30'},{'arena_name':' '},{'proposed_time':'23:45','duration_min':60}])
def test_malformed_or_overnight_proposal_no_effect(changes):
    db,_,client=setup(); response=client.post(ROOT+'/context',json=selection(**changes))
    assert response.status_code==422,response.text
    assert db.writes==[]


def test_confirmation_required_and_recovery_preserves_only_input():
    db,actor,client=setup(); command=body(client,confirm_review=False)
    assert client.post(ROOT+'/confirm',json=command).status_code==422
    context={'adapter':'schedule_change_review','subject_id':'barn','record_id':'new','source_version':sc.SCHEMA}
    payload={'form':{k:str(v) for k,v in selection().items()},'pendingConfirmation':{'body':{**command,'confirm_review':True}}}
    input_recovery.validate_payload('schedule_change_review',payload,context)
    asyncio.run(input_recovery.authorize(db,actor,context))
    with pytest.raises(Exception): input_recovery.validate_payload('schedule_change_review',{**payload,'confirmed':True},context)
    db.users.rows[0]['disabled']=True
    with pytest.raises(Exception): asyncio.run(input_recovery.authorize(db,actor,context))
    assert db.writes==[]


def test_rejected_job_or_unretained_source_cannot_be_adopted():
    db,_,client=setup(); db.ai_draft_jobs.rows[0]['review_status']='rejected'
    assert client.post(ROOT+'/context',json=selection()).status_code==404
    db.ai_draft_jobs.rows[0]['review_status']='pending_review'; db.ai_draft_sources.rows[0]['status']='created'
    assert client.post(ROOT+'/context',json=selection()).status_code==404
    db.ai_draft_sources.rows[0]['status']='inline_ready'
    assert client.post(ROOT+'/context',json=selection()).status_code==200
    assert db.writes==[]


def test_lesson_removed_from_author_scope_is_not_released_by_history():
    db,_,client=setup(); assert client.post(ROOT+'/confirm',json=body(client)).status_code==201
    db.lessons.rows[0]['trainer_id']='other'
    assert client.get(ROOT).json()=={'proposals':[]}
    assert client.get(ROOT+'/receipts/request-one').status_code==404


def test_concurrent_source_change_before_insert_is_rejected():
    db,actor,client=setup(); command=body(client)
    original=db.arena_schedule_blocks.find
    calls=[0]
    def changed(query, projection=None, **kwargs):
        calls[0]+=1
        if calls[0]==2: db.arena_schedule_blocks.rows[0]['data']['end_time']='13:00'
        return original(query,projection,**kwargs)
    db.arena_schedule_blocks.find=changed
    response=client.post(ROOT+'/confirm',json=command)
    assert response.status_code==201 and response.json()['state']=='rejected'
    assert len(db.writes)==1
