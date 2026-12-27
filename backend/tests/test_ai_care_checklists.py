"""Private care source and review boundaries; actual routes/parser with in-memory DB."""
import asyncio
import base64
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from core import ai_care_checklists as care, input_recovery
from services.ai_draft_extractor import OpenAIDraftExtractor, normalize_draft_payload
from test_ai_draft_pipeline import FakeDb, FakeCollection, FakeCursor, app_for


def field(row, key):
    for part in key.split('.'):
        if not isinstance(row, dict): return None
        row = row.get(part)
    return row


def matches(row, query):
    for k, v in query.items():
        actual = field(row, k)
        if k == '$or':
            if not any(matches(row, q) for q in v): return False
        elif k == '$and':
            if not all(matches(row, q) for q in v): return False
        elif isinstance(v, dict) and set(v) == {'$in'}:
            if actual not in v['$in']: return False
        elif isinstance(v, dict) and set(v) == {'$nin'}:
            if any(x in v['$nin'] for x in (actual if isinstance(actual,list) else [actual])): return False
        elif isinstance(v, dict) and set(v) == {'$exists'}:
            if (actual is not None) != v['$exists']: return False
        elif actual != v: return False
    return True


class Collection(FakeCollection):
    async def find_one(self, query, projection=None, **kwargs):
        for row in self.rows:
            if matches(row, query):
                out = deepcopy(row)
                if projection:
                    if any(v == 1 for v in projection.values()): out = {k:v for k,v in out.items() if projection.get(k) == 1}
                    else:
                        for k, v in projection.items():
                            if v == 0: out.pop(k, None)
                return out
    async def count_documents(self, query, **kwargs):
        return sum(1 for r in self.rows if matches(r, query))

    def find(self, query, projection=None, **kwargs):
        rows = [deepcopy(r) for r in self.rows if matches(r, query)]
        dropped = [k for k, v in (projection or {}).items() if v == 0]
        if dropped and not any(v == 1 for v in projection.values()):  # an exclusion projection, as Mongo applies it
            rows = [{k: v for k, v in r.items() if k not in dropped} for r in rows]
        return FakeCursor(rows)


class DB(FakeDb):
    def __getattr__(self, name): return self[name]
    def __getitem__(self, name):
        if name not in self: self[name] = Collection()
        return dict.__getitem__(self, name)


class Extractor:
    def __init__(self): self.calls = []; self.bad_ref = False
    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        return normalize_draft_payload({'care_checklist': {'items': [{'source_ids': ['invented'] if self.bad_ref else ['profile:feeding', 'legacy:feeding'], 'stage': 'administer', 'dose': 'model-chosen-dose'}],
            'conflicts': ['Recorded amounts disagree'], 'selected_horse': 'guess', 'selected_dose': 999, 'care_performed': True}}, source_type='care_checklist')


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.setenv('INPUT_RECOVERY_ENABLED', 'true')
    monkeypatch.setenv('INPUT_RECOVERY_RETENTION_POLICY_ID', 'test-only-not-production-authority')
    monkeypatch.setenv('INPUT_RECOVERY_ACTIVE_KEY_ID', 'k1')
    monkeypatch.setenv('INPUT_RECOVERY_KEYRING_JSON', json.dumps({'k1': base64.b64encode(bytes(range(32))).decode()}))
    monkeypatch.setenv('AI_DAILY_JOB_LIMIT', '30')


def setup():
    db=DB(); actor={'id':'manager', 'barn_id':'barn', 'role':'barn_manager','email_verified':True}
    db.users.rows=[deepcopy(actor)]; db.barns.rows=[{'id':'barn','status':'active'}]
    db.horses.rows=[{'id':'horse','barn_id':'barn','name':'Cedar','feed_plan':'Legacy: 2 scoops each morning', 'unrelated_private_field':'excluded'}]
    db.horse_care_profiles.rows=[{'horse_id':'horse','barn_id':'barn','feeding':{'amount_value':1,'amount_unit':'scoop','schedule':'morning','unsafe_unknown':'excluded'}}]
    extractor=Extractor(); client=TestClient(app_for(db, actor, extractor=extractor))
    return db,actor,extractor,client


ROOT='/api/ai/care-checklists/horse'

def prepare(client, **changes):
    context=client.get(ROOT+'/context'); assert context.status_code==200,context.text
    body={'request_id':'care-request-one','source_version':context.json()['source_version'], 'source_ids':['profile:feeding','legacy:feeding'], **changes}
    response=client.post(ROOT+'/prepare',json=body); assert response.status_code==201,response.text
    job=response.json()['job']; result=client.get(ROOT+'/create-receipts/'+body['request_id']); assert result.status_code==200,result.text
    return job,result.json(),body


def review_body(view, **changes):
    return {'request_id':'private-review-one','source_version':view['original']['source_version'], 'expected_output_version':view['job']['output_version'],
        'clarifications':{r['id']:'Verified with the authorized instruction owner.' for r in view['required_clarifications']}, 'confirm_private_review':True, **changes}


def test_separate_sources_generated_through_existing_pipeline_and_encrypted_original():
    db,user,extractor,c=setup();job,view,body=prepare(c)
    assert len(extractor.calls)==1 and extractor.calls[0]['source_type']=='care_checklist'
    original=json.loads(extractor.calls[0]['text']);assert len(original['sources'])==2
    assert 'excluded' not in json.dumps(original)
    assert view['proposal']['selected_horse'] is None and view['proposal']['selected_dose'] is None
    assert view['proposal']['items'][0]['stage']=='preparation'
    assert len(view['proposal']['items'][0]['sources'])==2 and 'dose' not in view['proposal']['items'][0]
    assert {x['id'] for x in view['required_clarifications']}=={'instruction_conflict','source_currentness'}
    source=db.ai_draft_sources.rows[0];assert 'inline_original' in source and original['sources'][1]['values']['text'] not in json.dumps(source)
    assert c.get(ROOT+'/jobs/'+job['id']).headers['cache-control']=='private, no-store'
    assert len(db.ai_usage_daily.rows)==1
    assert not any(db[name].rows for name in ['inventory','ai_work_repair_tickets','invoices','care_checks','care_plan_changes','notifications'])


@pytest.mark.parametrize('mutation', ['missing','short','unconfirmed','stale_source','stale_output','extra'])
def test_unresolved_or_stale_private_confirmation_is_durable_rejection(mutation):
    db,_,_,c=setup();job,view,_=prepare(c);body=review_body(view)
    if mutation=='missing': body['clarifications']={}
    if mutation=='short': body['clarifications']={k:'?' for k in body['clarifications']}
    if mutation=='unconfirmed': body['confirm_private_review']=False
    if mutation=='stale_source': db.horses.rows[0]['feed_plan']='new current amount'
    if mutation=='stale_output': body['expected_output_version']='0'*64
    if mutation=='extra': body['clarifications']['invented']='not an authorized field'
    response=c.post(ROOT+'/jobs/'+job['id']+'/review',json=body);assert response.status_code==200,response.text
    assert response.json()['receipt']['state']=='rejected'
    assert db.ai_draft_jobs.rows[0]['review_status']=='pending_review'
    assert c.get(ROOT+'/jobs/'+job['id']+'/reviews/'+body['request_id']).json()==response.json()


def test_private_review_receipt_atomic_exact_replay_no_care_effects():
    db,_,_,c=setup();job,view,_=prepare(c);before=deepcopy(db.horses.rows+db.horse_care_profiles.rows)
    body=review_body(view);r=c.post(ROOT+'/jobs/'+job['id']+'/review',json=body)
    assert r.status_code==200 and r.json()['receipt']['state']=='completed'
    assert c.post(ROOT+'/jobs/'+job['id']+'/review',json=body).json()==r.json()
    assert len(db.ai_care_checklist_reviews.rows)==1 and db.horses.rows+db.horse_care_profiles.rows==before
    assert r.json()['receipt']['care_applied'] is False and r.json()['receipt']['care_performed'] is False
    assert 'Verified with' not in json.dumps(db.ai_care_checklist_reviews.rows)
    assert 'Verified with' not in json.dumps(db.ai_draft_jobs.rows)
    reopened=c.get(ROOT+'/jobs/'+job['id']).json()
    assert reopened['reviewed_clarifications']==body['clarifications']
    assert reopened['review_receipt']==r.json()['receipt']
    assert c.post(ROOT+'/jobs/'+job['id']+'/review',json={**body,'confirm_private_review':False}).status_code==409


@pytest.mark.parametrize('role',['rider','horse_owner','trainer','groom'])
def test_current_manager_authority_denies_before_care_sources(role):
    db,user,_,c=setup();db.users.rows[0]['role']=role
    response=c.get(ROOT+'/context'); assert response.status_code==403,response.text
    assert 'Legacy:' not in response.text


@pytest.mark.parametrize('mutation',['role','disabled','horse','removed'])
def test_revocation_hides_job_original_recovery_and_private_receipt(mutation):
    db,user,_,c=setup();job,view,_=prepare(c)
    if mutation=='role': db.users.rows[0]['role']='trainer'
    if mutation=='disabled': db.users.rows[0]['disabled']=True
    if mutation=='horse': db.horses.rows[0]['barn_id']='other'
    if mutation=='removed': db.horses.rows[0]['removed_custodian_user_ids']=['manager']
    for path in [ROOT+'/jobs/'+job['id'], '/api/ai/draft-jobs/'+job['id']+'/original-source']:
        r=c.get(path);assert r.status_code in {403,404} and 'Legacy:' not in r.text
    with pytest.raises(Exception): asyncio.run(input_recovery.authorize(db,user,{'adapter':'ai_care_review','subject_id':'horse','record_id':job['id'],'source_version':care.SCHEMA}))


def test_internal_checklist_cannot_bypass_owner_or_generic_review():
    db,_,_,c=setup();job,view,_=prepare(c)
    assert c.post('/api/ai/draft-jobs',json={'source_type':'care_checklist','source_text':'private','requested_output':'private_care_checklist'}).status_code==403
    assert c.get('/api/ai/draft-jobs/'+job['id']).status_code==404
    assert c.get('/api/ai/draft-jobs/create-receipts/care-request-one').status_code==404
    assert c.get('/api/ai/draft-jobs').json()['jobs']==[]
    r=c.post('/api/ai/draft-jobs/'+job['id']+'/review',json={'action':'approved_no_save','expected_output_version':view['job']['output_version']});assert r.status_code==404,r.text
    with pytest.raises(Exception): asyncio.run(input_recovery.authorize(db,db.users.rows[0],{'adapter':'ai_review','record_id':job['id'],'source_version':view['job']['output_version']}))


def test_invalid_model_source_reference_cannot_be_confirmed():
    db,_,extractor,c=setup();extractor.bad_ref=True;job,view,_=prepare(c)
    assert not view['proposal']['source_references_valid'] and view['proposal']['items']==[]
    assert c.post(ROOT+'/jobs/'+job['id']+'/review',json=review_body(view)).json()['receipt']['state']=='rejected'


def test_same_key_replay_does_not_generate_again():
    db,_,extractor,c=setup();_,_,body=prepare(c)
    assert c.post(ROOT+'/prepare',json=body).status_code==201
    assert len(extractor.calls)==1 and len(db.ai_draft_jobs.rows)==1


def test_photo_parser_uses_actual_image_request_and_forces_non_authority():
    class Image(OpenAIDraftExtractor):
        async def _responses(self, body):
            self.body=body
            return {'status':'completed','output_text':json.dumps({'care_evidence':{'observations':[{'text':'Feed 2 scoops; horse name C?','horse_text':'C?','uncertainties':['Name unreadable']}], 'selected_horse':'Cedar','selected_dose':2,'care_performed':True}})}
    extractor=Image(api_key='synthetic')
    result=asyncio.run(extractor.extract(source_type='care_evidence',prompt='Read visible observations only',file_bytes=b'image-synthetic',mime_type='image/jpeg',filename='test.jpg'))
    assert extractor.body['store'] is False
    assert any(v['type']=='input_image' for v in extractor.body['input'][0]['content'])
    assert result['care_evidence']['selected_horse'] is None and result['care_evidence']['selected_dose'] is None
    assert result['care_evidence']['care_performed'] is False
    assert result['care_evidence']['observations'][0]['horse_text']=='C?'


def test_owned_photo_version_retains_link_and_requires_identity_clarification():
    from routes.ai_assistant import _output_version
    db,user,_,c=setup()
    photo={'id':'photojob','user_id':user['id'],'barn_id':'barn','source_id':'photo','source_sha256':'a'*64,'source_type':'care_evidence','status':'draft_ready','draft_result':{'care_evidence':{'observations':[{'text':'C? 2 scoops'}]}}}
    db.ai_draft_jobs.rows=[photo];db.ai_draft_sources.rows=[{'id':'photo','user_id':user['id'],'barn_id':'barn','source_type':'care_evidence','sha256':'a'*64,'status':'uploaded','mime_type':'image/jpeg'}]
    job,view,_=prepare(c,photo_job_id='photojob',photo_output_version=_output_version(photo))
    assert view['original']['photo']['job_id']=='photojob'
    assert 'horse_identity' in {r['id'] for r in view['required_clarifications']}
    photo['draft_result']['care_evidence']['observations'][0]['text']='changed'
    r=c.get(ROOT+'/jobs/'+job['id']);assert r.status_code==200 and not r.json()['source_current']


def test_foreign_photo_refuses_before_generation():
    _,_,extractor,c=setup();ctx=c.get(ROOT+'/context').json()
    response=c.post(ROOT+'/prepare',json={'request_id':'foreign-photo','source_version':ctx['source_version'],'source_ids':['profile:feeding'],'photo_job_id':'foreign','photo_output_version':'a'*64})
    assert response.status_code==404 and not extractor.calls


def test_recovery_retains_raw_clarifications_not_confirmation_authority():
    payload={'clarifications':{'instruction_conflict':'Unfinished question'},'pendingConfirmation':None}
    input_recovery.validate_payload('ai_care_review',payload)
    with pytest.raises(Exception): input_recovery.validate_payload('ai_care_review',{**payload,'approved':True})
    with pytest.raises(Exception): input_recovery.validate_payload('ai_care_intake',{'pendingCreate':{'body':{'request_id':'bad'}}})


@pytest.mark.parametrize('kind',['care_evidence','care_checklist'])
def test_no_generic_official_save_lane_for_care_source(kind):
    from routes.ai_assistant import _output_version
    db,user,_,c=setup()
    row={'id':'care-job','user_id':user['id'],'barn_id':'barn','source_type':kind,'source_id':'s','source_sha256':'a'*64,'status':'draft_ready','draft_result':{},'review_status':'pending_review'}
    db.ai_draft_jobs.rows=[row]
    response=c.post('/api/ai/draft-jobs/care-job/official-save',json={'expected_output_version':_output_version(row),'idempotency_key':'no-care-adoption','lane':'inventory_supply','items':[{'name':'Feed','quantity':2,'unit':'bag','category':'Feed','review_status':'reviewed'}]})
    assert response.status_code==(404 if kind=='care_checklist' else 422),response.text
    assert not db.inventory.rows and not db.ai_work_repair_tickets.rows


def test_atomic_private_review_write_failure_rolls_back_job(monkeypatch):
    db,_,_,c=setup();job,view,_=prepare(c)
    async def failed(*args,**kwargs): raise RuntimeError('synthetic receipt write failure')
    monkeypatch.setattr(db.ai_care_checklist_reviews,'insert_one',failed)
    with pytest.raises(RuntimeError): c.post(ROOT+'/jobs/'+job['id']+'/review',json=review_body(view))
    assert db.ai_draft_jobs.rows[0]['review_status']=='pending_review'
    assert not db.ai_draft_jobs.rows[0].get('care_review_receipt')


def test_recovery_schema_allows_exact_pending_but_never_side_effect_fields():
    db,user,_,c=setup();job,view,body=prepare(c)
    value={'sourceIds':body['source_ids'],'sourceVersion':body['source_version'],'pendingCreate':{'body':body}}
    input_recovery.validate_payload('ai_care_intake',value)
    asyncio.run(input_recovery.authorize(db,user,{'adapter':'ai_care_intake','subject_id':'horse','record_id':'new','source_version':care.SCHEMA}))
    input_recovery.validate_payload('ai_care_review',{'clarifications':{},'pendingConfirmation':{'body':review_body(view)}})
    with pytest.raises(Exception): input_recovery.validate_payload('ai_care_review',{'care_performed':True})
    with pytest.raises(Exception): asyncio.run(input_recovery.authorize(db,user,{'adapter':'ai_care_review','subject_id':'foreign','record_id':job['id'],'source_version':care.SCHEMA}))


@pytest.mark.parametrize('adapter', ['ai_care_intake', 'ai_care_review'])
def test_actual_encrypted_recovery_roundtrip_keeps_pending_request_and_blocks_discard(adapter):
    from test_input_recovery import client, open_draft, encrypted, put, Collection as RecoveryCollection
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    db,user,_,c=setup();job,view,body=prepare(c)
    db[input_recovery.COLLECTION]=RecoveryCollection()
    rc,_,_=client(db,user)
    record='new' if adapter=='ai_care_intake' else job['id']
    opened=open_draft(rc,adapter,subject_id='horse',record_id=record,source_version=care.SCHEMA)
    payload=({'suppliedDetails':'Private unresolved instructions', 'pendingCreate':{'body':body}} if adapter=='ai_care_intake'
        else {'clarifications':{'instruction_conflict':'Private unresolved instructions'},'pendingConfirmation':{'body':review_body(view)}})
    saved=put(rc,opened,encrypted(opened,payload));assert saved.status_code==200,saved.text
    restored=open_draft(rc,adapter,subject_id='horse',record_id=record,source_version=care.SCHEMA)
    snap=restored['snapshot']
    text=AESGCM(input_recovery.unb64(restored['key_b64'])).decrypt(input_recovery.unb64(snap['nonce_b64']),input_recovery.unb64(snap['ciphertext_b64']),input_recovery.canonical({**restored['binding'],'revision':restored['revision']}))
    assert json.loads(text)==payload
    assert 'Private unresolved instructions' not in json.dumps(db[input_recovery.COLLECTION].rows)
    denied=rc.delete('/api/recovery-drafts/'+restored['draft_id'],params={'expected_revision':restored['revision']})
    assert denied.status_code==409,denied.text
    assert len(db.ai_draft_jobs.rows)==1 and not db.ai_care_checklist_reviews.rows


def test_care_metadata_change_during_original_read_refuses_content():
    db,user,_,c=setup();job,_,_=prepare(c)
    original=db.ai_draft_sources.find_one
    async def read_and_change(*args,**kwargs):
        result=await original(*args,**kwargs)
        db.ai_draft_jobs.rows[0]['care_checklist_context']['horse_id']='changed'
        return result
    db.ai_draft_sources.find_one=read_and_change
    response=c.get('/api/ai/draft-jobs/'+job['id']+'/original-source')
    assert response.status_code==409 and 'Legacy:' not in response.text


def test_removed_photo_prevents_reopening_embedded_original():
    from routes.ai_assistant import _output_version
    db,user,_,c=setup()
    photo={'id':'photojob','user_id':user['id'],'barn_id':'barn','source_id':'photo','source_sha256':'a'*64,'source_type':'care_evidence','status':'draft_ready','draft_result':{'care_evidence':{'observations':[{'text':'C? 2 scoops'}]}}}
    db.ai_draft_jobs.rows=[photo];db.ai_draft_sources.rows=[{'id':'photo','user_id':user['id'],'barn_id':'barn','source_type':'care_evidence','sha256':'a'*64,'status':'uploaded','mime_type':'image/jpeg'}]
    job,_,_=prepare(c,photo_job_id='photojob',photo_output_version=_output_version(photo))
    db.ai_draft_sources.rows[0]['deleted_at']='2026-10-17T00:00:00Z'
    for path in [ROOT+'/jobs/'+job['id'],'/api/ai/draft-jobs/'+job['id']+'/original-source']:
        response=c.get(path);assert response.status_code==404 and 'C? 2 scoops' not in response.text


# ------------- FF-08-R007 (#1700): name what has no source here; the model may point, and nothing it writes is shown -------------
# The lead's ruling (c), #1700, 28 Nov 16:40Z. With the switch on the model returns only which selected sources group
# into an item, and findings: a kind from a fixed list, the ids of the sources it concerns, and optionally a span of
# character offsets in one source's recorded text. The server checks that answer and writes nothing of the model's into
# any response but ids, kinds and offsets. The screen says the app's own sentence for the kind beside the barn's words.

class AmountExtractor(Extractor):
    """A model that writes prose: amounts and a dose of its own, as a model asked to "supply the dose" might."""
    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        return normalize_draft_payload({'care_checklist': {
            'items': [{'source_ids': ['profile:feeding', 'legacy:feeding'],
                       'questions': ['Give 5 mL of the medication with the morning feed?', 'Confirm which morning feed is current.']}],
            'conflicts': ['The sources say 1 scoop and 2 scoops.'], 'ambiguities': ['Which feed room is meant?'],
            'missing_information': ['No dose is recorded; 10mg would be usual.']},
            'review_questions': ['Use 3 mL instead?', 'Is the feed room right?'],
            'review_summary': 'Give 2 tablets each morning.'}, source_type='care_checklist')


def amount_setup():
    db, actor, _, _ = setup()
    extractor = AmountExtractor()
    return db, actor, extractor, TestClient(app_for(db, actor, extractor=extractor))


MODEL = 'MODEL WROTE THIS: give her 7 mL'   # planted wherever a model could write; it must reach no response


class PointingExtractor(Extractor):
    """A model asked to point. It returns ``answer`` as its checklist answer, with prose of its own around it: every
    review field a draft has, and keys it made up."""
    def __init__(self, answer, **prose):
        super().__init__()
        self.answer = answer
        self.prose = {'review_summary': MODEL, 'review_questions': [MODEL], 'missing_information': [MODEL],
                      'dose': {'amount': 7, 'unit': 'mL', 'note': MODEL}, MODEL: True, **prose}

    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        return normalize_draft_payload({'care_checklist': deepcopy(self.answer), **deepcopy(self.prose)},
                                       source_type='care_checklist')


def pointing_setup(answer, **prose):
    db, actor, _, _ = setup()
    extractor = PointingExtractor(answer, **prose)
    return db, actor, extractor, TestClient(app_for(db, actor, extractor=extractor))


BOTH = ['profile:feeding', 'legacy:feeding']
LEGACY_TEXT = 'Legacy: 2 scoops each morning'   # "2 scoops" is characters 8 to 16
ON_SCOOPS = {'source_id': 'legacy:feeding', 'field': 'text', 'start': 8, 'end': 16}
WELL_FORMED = {'items': [{'source_ids': BOTH}],
               'findings': [{'kind': 'conflict', 'source_ids': BOTH, 'span': ON_SCOOPS},
                            {'kind': 'missing_detail', 'source_ids': ['profile:feeding'], 'span': None},
                            {'kind': 'unclear', 'source_ids': ['legacy:feeding']}]}


def everything_answered(c, job, body):
    """Every response the lane gives about this job: prepare, its replay, the create receipt and the read."""
    replay = c.post(ROOT + '/prepare', json=body)
    assert replay.status_code in (200, 201), replay.text
    receipt = c.get(ROOT + '/create-receipts/' + body['request_id'])
    read = c.get(ROOT + '/jobs/' + job['id'])
    assert receipt.status_code == 200 and read.status_code == 200
    return [job, replay.json(), receipt.json(), read.json()]


def test_with_the_switch_off_the_checklist_read_is_unchanged(monkeypatch):
    monkeypatch.delenv(care.SOURCE_GAPS_ENV, raising=False)
    db, actor, extractor, c = amount_setup()
    job, view, body = prepare(c, supplied_details='What dose should she get? Please fill it in.')
    assert 'not_sources' not in view
    assert view['proposal']['items'][0]['questions'][0] == 'Give 5 mL of the medication with the morning feed?'
    assert view['proposal']['missing_information'] == ['No dose is recorded; 10mg would be usual.']
    assert view['proposal']['conflicts'] == ['The sources say 1 scoop and 2 scoops.']
    assert view['job']['draft_result']['review_summary'] == 'Give 2 tablets each morning.'
    assert job['draft_result']['care_checklist']['items'][0]['questions'][0] == 'Give 5 mL of the medication with the morning feed?'
    assert 'findings' not in view['proposal'] and 'answer' not in job['draft_result']['care_checklist']
    assert {x['id'] for x in view['required_clarifications']} == {'instruction_conflict', 'source_currentness', 'missing_evidence'}
    # the read carries exactly the keys it did before this change, and nothing new
    assert set(view) == {'job', 'request_id', 'original', 'source_current', 'proposal', 'required_clarifications',
                         'review_receipt', 'reviewed_clarifications', 'effect', 'care_applied', 'care_performed'}
    assert 'Propose a private preparation checklist' in extractor.calls[0]['prompt']   # the prompt as before


@pytest.mark.parametrize('value,on', [('true', True), (' On ', True), ('1', True), ('YES', True), ('0', False),
                                      ('false', False), ('', False), ('off', False), ('enabled', False)])
def test_the_switch_reads_only_an_explicit_on(value, on):
    assert care.source_gaps_enabled({care.SOURCE_GAPS_ENV: value}) is on
    assert care.source_gaps_enabled({}) is False


def test_a_checklist_names_the_sources_it_never_reads(monkeypatch):
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = pointing_setup(WELL_FORMED)
    job, view, body = prepare(c)
    assert [row['id'] for row in view['not_sources']] == ['medication', 'supplements', 'rehabilitation']
    assert [row['label'] for row in view['not_sources']] == [
        'Medication orders and doses', 'Supplements', 'Rehabilitation and exercise restrictions']
    assert all(row['note'] == care.NOT_A_SOURCE_NOTE for row in view['not_sources'])


# --- what the model may return, and the server's check of it ---

def test_a_well_formed_answer_reaches_the_screen_as_ids_kinds_and_offsets_only(monkeypatch):
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = pointing_setup(WELL_FORMED)
    job, view, body = prepare(c)
    proposal = view['proposal']
    feeding, legacy = (next(row for row in view['original']['sources'] if row['id'] == key) for key in BOTH)
    assert proposal['items'] == [{'source_ids': BOTH, 'stage': 'preparation', 'sources': [feeding, legacy]}]
    assert proposal['findings'] == [
        {'kind': 'conflict', 'source_ids': BOTH, 'sources': [feeding, legacy], 'span': ON_SCOOPS},
        {'kind': 'missing_detail', 'source_ids': ['profile:feeding'], 'sources': [feeding], 'span': None},
        {'kind': 'unclear', 'source_ids': ['legacy:feeding'], 'sources': [legacy], 'span': None}]
    assert legacy['values']['text'][8:16] == '2 scoops'   # the span is in the barn's own words
    assert proposal['answer_checked'] is True and proposal['findings_not_shown'] is False
    assert proposal['source_references_valid'] is True and view['model_text_shown'] is False
    assert {x['id'] for x in view['required_clarifications']} == {'instruction_conflict', 'source_currentness', 'missing_evidence'}


def test_nothing_the_model_writes_reaches_any_response(monkeypatch):
    """The model wrote prose in every place it could: the review fields every draft has, keys of its own, a finding
    with a note and an item with questions. None of it is in anything the lane answers, and the well-formed part of the
    answer still is."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    answer = {'items': [{'source_ids': BOTH}, {'source_ids': ['legacy:feeding'], 'questions': [MODEL]}],
              'findings': [*WELL_FORMED['findings'], {'kind': 'unclear', 'source_ids': ['legacy:feeding'], 'note': MODEL}]}
    db, actor, extractor, c = pointing_setup(answer)
    job, view, body = prepare(c)
    responses = everything_answered(c, job, body)
    for response in responses:
        assert MODEL not in json.dumps(response), response
        assert '7 mL' not in json.dumps(response) and '"amount": 7' not in json.dumps(response)
    for answered in (responses[0], responses[1]['job'], responses[2]['job'], responses[3]['job']):
        assert answered['draft_result'] is None   # the job's stored model output is never returned
    read = responses[3]
    assert len(read['proposal']['findings']) == 3 and read['proposal']['findings_not_shown'] is True
    assert len(extractor.calls) == 1
    # the stored answer still holds what the model wrote: it is kept, and never shown
    stored = db.ai_draft_jobs.rows[0]['draft_result']
    assert stored['review_summary'] == MODEL and stored['care_checklist']['answer'] == answer


# the sources a check sees: as sent to the model, and as the screen shows them (the same here)
LONG_NOTE = 'Soak the beet pulp. ' * 100   # 2000 characters
SENT = {'legacy:feeding': {'id': 'legacy:feeding', 'values': {'text': LEGACY_TEXT}},
        'profile:feeding': {'id': 'profile:feeding', 'values': {'amount_value': 1, 'prep_instructions': LONG_NOTE}}}
GOOD = {'kind': 'unclear', 'source_ids': ['legacy:feeding'], 'span': ON_SCOOPS}
GOOD_SHOWN = {'kind': 'unclear', 'source_ids': ['legacy:feeding'], 'sources': [SENT['legacy:feeding']], 'span': ON_SCOOPS}


def span(**changes):
    return {'kind': 'unclear', 'source_ids': ['legacy:feeding'], 'span': {**ON_SCOOPS, **changes}}


WRONG_FINDINGS = [
    ('a-sentence-beside-it', {**GOOD, 'note': 'Give her 7 mL.'}),
    ('a-question-beside-it', {**GOOD, 'question': 'Is 7 mL right?'}),
    ('a-number-beside-it', {**GOOD, 'dose': 7}),
    ('a-list-of-words-beside-it', {**GOOD, 'reasons': ['7 mL']}),
    ('no-kind', {'source_ids': ['legacy:feeding']}),
    ('no-ids', {'kind': 'unclear'}),
    ('a-kind-not-on-the-list', {**GOOD, 'kind': 'dose'}),
    ('a-kind-in-capitals', {**GOOD, 'kind': 'Unclear'}),
    ('a-sentence-for-a-kind', {**GOOD, 'kind': 'Give her 7 mL.'}),
    ('a-number-for-a-kind', {**GOOD, 'kind': 7}),
    ('a-list-for-a-kind', {**GOOD, 'kind': ['unclear']}),
    ('an-id-not-selected', {**GOOD, 'source_ids': ['profile:medications'], 'span': None}),
    ('a-sentence-for-an-id', {**GOOD, 'source_ids': ['Give her 7 mL.'], 'span': None}),
    ('a-number-for-an-id', {**GOOD, 'source_ids': [7], 'span': None}),
    ('a-list-for-an-id', {**GOOD, 'source_ids': [['legacy:feeding']], 'span': None}),
    ('ids-not-a-list', {**GOOD, 'source_ids': 'legacy:feeding'}),
    ('an-empty-list-of-ids', {**GOOD, 'source_ids': [], 'span': None}),
    ('a-repeated-id', {'kind': 'conflict', 'source_ids': ['legacy:feeding', 'legacy:feeding']}),
    ('a-conflict-with-one-source', {'kind': 'conflict', 'source_ids': ['legacy:feeding']}),
    ('a-conflict-with-three-sources', {'kind': 'conflict', 'source_ids': ['legacy:feeding', 'profile:feeding', 'x']}),
    ('an-unclear-with-two-sources', {'kind': 'unclear', 'source_ids': BOTH}),
    ('a-missing-detail-with-two-sources', {'kind': 'missing_detail', 'source_ids': BOTH}),
    ('a-span-past-the-end', span(start=20, end=40)),
    ('a-span-of-length-zero', span(start=8, end=8)),
    ('a-span-backwards', span(start=16, end=8)),
    ('a-span-before-the-start', span(start=-1, end=8)),
    ('a-span-over-the-whole-of-a-long-note', {**GOOD, 'source_ids': ['profile:feeding'],
                                              'span': {'source_id': 'profile:feeding', 'field': 'prep_instructions',
                                                       'start': 0, 'end': 2000}}),
    ('a-span-one-longer-than-allowed', {**GOOD, 'source_ids': ['profile:feeding'],
                                        'span': {'source_id': 'profile:feeding', 'field': 'prep_instructions',
                                                 'start': 0, 'end': 201}}),
    ('a-span-start-as-text', span(start='8')),
    ('a-span-end-as-text', span(end='16')),
    ('a-span-start-as-a-fraction', span(start=8.0)),
    ('a-span-end-as-a-fraction', span(end=16.0)),
    ('a-span-start-as-true', span(start=True)),
    ('a-span-end-as-true', span(end=True, start=0)),
    ('a-span-on-a-source-the-finding-does-not-cite', {**GOOD, 'span': {**ON_SCOOPS, 'source_id': 'profile:feeding',
                                                                       'field': 'prep_instructions'}}),
    ('a-span-on-a-source-not-selected', span(source_id='profile:medications')),
    ('a-span-on-a-number', {**GOOD, 'source_ids': ['profile:feeding'],
                            'span': {'source_id': 'profile:feeding', 'field': 'amount_value', 'start': 0, 'end': 1}}),
    ('a-span-on-a-field-not-recorded', span(field='dose')),
    ('a-span-on-a-field-given-as-a-number', span(field=7)),
    ('a-span-on-a-field-given-as-a-list', span(field=['text'])),
    ('a-span-with-a-sentence-for-its-field', span(field='Give her 7 mL.')),
    ('a-span-with-a-sentence-for-its-source', span(source_id='Give her 7 mL.')),
    ('a-span-with-a-sentence-for-its-start', span(start='Give her 7 mL.')),
    ('a-span-on-a-number-with-its-start-as-text', {**GOOD, 'source_ids': ['profile:feeding'],
                                                   'span': {'source_id': 'profile:feeding', 'field': 'amount_value',
                                                            'start': '0', 'end': 1}}),
    ('a-span-on-a-source-not-cited-with-a-sentence-for-its-field',
     {**GOOD, 'span': {**ON_SCOOPS, 'source_id': 'profile:feeding', 'field': 'Give her 7 mL.'}}),
    ('a-span-on-a-number-with-its-end-as-text', {**GOOD, 'source_ids': ['profile:feeding'],
                                                 'span': {'source_id': 'profile:feeding', 'field': 'amount_value',
                                                          'start': 0, 'end': '1'}}),
    ('a-span-on-a-source-not-cited-with-its-end-as-true',
     {**GOOD, 'span': {**ON_SCOOPS, 'source_id': 'profile:feeding', 'field': 'prep_instructions', 'end': True}}),
    ('a-span-with-a-list-for-its-source', span(source_id=['legacy:feeding'])),
    ('a-span-with-an-object-for-its-source', span(source_id={'a': 1})),
    ('a-span-on-a-number-of-a-source-not-cited',
     {**GOOD, 'span': {'source_id': 'profile:feeding', 'field': 'amount_value', 'start': 0, 'end': 99}}),
    ('a-span-past-the-end-of-a-source-not-cited',
     {**GOOD, 'span': {'source_id': 'profile:feeding', 'field': 'prep_instructions', 'start': 0, 'end': 5000}}),
    ('a-span-with-words-of-its-own', {**GOOD, 'span': {**ON_SCOOPS, 'text': 'Give her 7 mL.'}}),
    ('a-span-missing-its-end', {**GOOD, 'span': {key: value for key, value in ON_SCOOPS.items() if key != 'end'}}),
    ('a-span-that-is-a-sentence', {**GOOD, 'span': 'Give her 7 mL.'}),
    ('a-span-that-is-a-list', {**GOOD, 'span': [8, 16]}),
    ('a-finding-that-is-a-sentence', 'Give her 7 mL.'),
    ('a-finding-that-is-a-number', 7),
    ('a-finding-that-is-a-list', ['unclear', 'legacy:feeding']),
]


# The rule each one is dropped by, or loses its highlight by, as the server names it in its log line (lead, #1700,
# 28 Nov 17:40Z)
RULE_OF = {
    **dict.fromkeys(['a-sentence-beside-it', 'a-question-beside-it', 'a-number-beside-it', 'a-list-of-words-beside-it',
                     'no-kind', 'no-ids', 'a-finding-that-is-a-sentence', 'a-finding-that-is-a-number',
                     'a-finding-that-is-a-list'], 'finding_shape'),
    **dict.fromkeys(['a-kind-not-on-the-list', 'a-kind-in-capitals', 'a-sentence-for-a-kind', 'a-number-for-a-kind',
                     'a-list-for-a-kind'], 'finding_kind'),
    **dict.fromkeys(['an-id-not-selected', 'a-sentence-for-an-id', 'a-number-for-an-id', 'a-list-for-an-id', 'ids-not-a-list',
                     'an-empty-list-of-ids', 'a-repeated-id', 'a-conflict-with-one-source', 'a-conflict-with-three-sources',
                     'an-unclear-with-two-sources', 'a-missing-detail-with-two-sources'], 'finding_ids'),
    **dict.fromkeys(['a-span-with-words-of-its-own', 'a-span-missing-its-end', 'a-span-that-is-a-sentence',
                     'a-span-that-is-a-list'], 'span_shape'),
    **dict.fromkeys(['a-span-on-a-source-the-finding-does-not-cite', 'a-span-on-a-source-not-selected',
                     'a-span-with-a-sentence-for-its-source',
                     'a-span-on-a-source-not-cited-with-a-sentence-for-its-field',
                     'a-span-on-a-source-not-cited-with-its-end-as-true', 'a-span-with-a-list-for-its-source',
                     'a-span-with-an-object-for-its-source', 'a-span-on-a-number-of-a-source-not-cited',
                     'a-span-past-the-end-of-a-source-not-cited'], 'span_source'),
    **dict.fromkeys(['a-span-on-a-number', 'a-span-on-a-field-not-recorded', 'a-span-on-a-field-given-as-a-number',
                     'a-span-on-a-field-given-as-a-list', 'a-span-with-a-sentence-for-its-field',
                     'a-span-on-a-number-with-its-start-as-text', 'a-span-on-a-number-with-its-end-as-text'],
                    'span_field'),
    **dict.fromkeys(['a-span-start-as-text', 'a-span-end-as-text', 'a-span-start-as-a-fraction', 'a-span-end-as-a-fraction',
                     'a-span-start-as-true', 'a-span-end-as-true',
                     'a-span-with-a-sentence-for-its-start'], 'span_offsets'),
    **dict.fromkeys(['a-span-past-the-end', 'a-span-of-length-zero', 'a-span-backwards', 'a-span-before-the-start',
                     'a-span-over-the-whole-of-a-long-note', 'a-span-one-longer-than-allowed'], 'span_bounds'),
}


# G-171: a span that names only what was sent (a selected source, a field recorded on it, whole-number offsets) and
# points at the wrong place costs just its highlight. Every other wrong finding is dropped whole.
HIGHLIGHT_LOST = {'a-span-on-a-number', 'a-span-on-a-source-the-finding-does-not-cite', 'a-span-past-the-end',
                  'a-span-of-length-zero', 'a-span-backwards', 'a-span-before-the-start',
                  'a-span-over-the-whole-of-a-long-note', 'a-span-one-longer-than-allowed',
                  'a-span-on-a-number-of-a-source-not-cited', 'a-span-past-the-end-of-a-source-not-cited'}
HIGHLIGHT_ONLY = [(name, finding) for name, finding in WRONG_FINDINGS if name in HIGHLIGHT_LOST]
DROPPED_FINDINGS = [(name, finding) for name, finding in WRONG_FINDINGS if name not in HIGHLIGHT_LOST]


def test_every_wrong_finding_has_its_rule():
    assert set(RULE_OF) == {name for name, _ in WRONG_FINDINGS} and HIGHLIGHT_LOST <= set(RULE_OF)
    assert len(HIGHLIGHT_ONLY) == 10 and len(DROPPED_FINDINGS) == 48


@pytest.mark.parametrize('name,finding', DROPPED_FINDINGS, ids=[name for name, _ in DROPPED_FINDINGS])
def test_a_wrong_finding_is_dropped_whole_and_counted_under_its_rule(name, finding):
    """One wrong finding is dropped and counted under its rule; the answer's other findings are kept."""
    checked = care.checked_answer({'items': [], 'findings': [GOOD, finding, GOOD]}, SENT, SENT)
    assert checked['findings'] == [GOOD_SHOWN, GOOD_SHOWN] and checked['findings_dropped'] == 1
    assert checked['dropped'] == {RULE_OF[name]: 1}
    assert '7 mL' not in json.dumps(checked)


@pytest.mark.parametrize('name,finding', HIGHLIGHT_ONLY, ids=[name for name, _ in HIGHLIGHT_ONLY])
def test_a_finding_whose_span_points_at_the_wrong_place_is_kept_without_its_highlight(name, finding):
    """G-171: on the staging walk a conflict finding's span pointed at a number, and its sentence never showed. A span
    that names only what was sent and points at the wrong place costs only the highlight, and is still counted under
    its rule."""
    checked = care.checked_answer({'items': [], 'findings': [GOOD, finding, GOOD]}, SENT, SENT)
    kept = {'kind': finding['kind'], 'source_ids': finding['source_ids'],
            'sources': [SENT[key] for key in finding['source_ids']], 'span': None}
    assert checked['findings'] == [GOOD_SHOWN, kept, GOOD_SHOWN] and checked['findings_dropped'] == 0
    assert checked['dropped'] == {RULE_OF[name]: 1}
    assert '7 mL' not in json.dumps(checked)


def test_a_conflict_whose_span_is_on_a_number_reaches_the_screen_with_its_sources(monkeypatch):
    """G-171, as walked on staging: two instructions that disagree, and a span on the recorded amount."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    on_amount = {'source_id': 'profile:feeding', 'field': 'amount_value', 'start': 0, 'end': 1}
    answer = {'items': [{'source_ids': BOTH}],
              'findings': [{'kind': 'conflict', 'source_ids': BOTH, 'span': on_amount}]}
    db, actor, extractor, c = pointing_setup(answer)
    job, view, body = prepare(c)
    proposal = view['proposal']
    feeding, legacy = (next(row for row in view['original']['sources'] if row['id'] == key) for key in BOTH)
    assert proposal['findings'] == [
        {'kind': 'conflict', 'source_ids': BOTH, 'sources': [feeding, legacy], 'span': None}]
    assert proposal['answer_checked'] is True and proposal['findings_not_shown'] is False


@pytest.mark.parametrize('finding,shown', [
    (GOOD, GOOD_SHOWN),
    ({'kind': 'conflict', 'source_ids': ['profile:feeding', 'legacy:feeding']},
     {'kind': 'conflict', 'source_ids': ['profile:feeding', 'legacy:feeding'],
      'sources': [SENT['profile:feeding'], SENT['legacy:feeding']], 'span': None}),
    ({'kind': 'missing_detail', 'source_ids': ['profile:feeding'], 'span': None},
     {'kind': 'missing_detail', 'source_ids': ['profile:feeding'], 'sources': [SENT['profile:feeding']], 'span': None}),
    ({**GOOD, 'span': {**ON_SCOOPS, 'start': 0, 'end': 1}}, {**GOOD_SHOWN, 'span': {**ON_SCOOPS, 'start': 0, 'end': 1}}),
    ({**GOOD, 'span': {**ON_SCOOPS, 'start': 0, 'end': 29}}, {**GOOD_SHOWN, 'span': {**ON_SCOOPS, 'start': 0, 'end': 29}}),
    ({'kind': 'unclear', 'source_ids': ['profile:feeding'],
      'span': {'source_id': 'profile:feeding', 'field': 'prep_instructions', 'start': 1800, 'end': 2000}},
     {'kind': 'unclear', 'source_ids': ['profile:feeding'], 'sources': [SENT['profile:feeding']],
      'span': {'source_id': 'profile:feeding', 'field': 'prep_instructions', 'start': 1800, 'end': 2000}}),
], ids=['a-span', 'a-conflict', 'a-missing-detail', 'the-first-character', 'all-of-a-short-note', 'the-longest-span'])
def test_a_well_formed_finding_is_kept_exactly(finding, shown):
    checked = care.checked_answer({'items': [], 'findings': [finding]}, SENT, SENT)
    assert checked['findings'] == [shown] and checked['findings_dropped'] == 0


def test_a_finding_is_made_of_the_servers_own_values():
    """What is kept is the server's copy (a selected source's id, a kind from its own list, whole numbers), never
    the object the model sent."""
    legacy = ''.join(['legacy:', 'feeding'])   # built at run time, so not the same object as any literal
    finding = {'kind': ''.join(['un', 'clear']), 'source_ids': [legacy],
               'span': {'source_id': legacy, 'field': ''.join(['te', 'xt']), 'start': 8, 'end': 16}}
    checked = care.checked_answer({'findings': [finding]}, SENT, SENT)['findings'][0]
    assert checked == GOOD_SHOWN and checked['kind'] is care.KINDS[care.KINDS.index('unclear')]
    assert checked['kind'] is not finding['kind'] and checked['source_ids'][0] is not legacy
    assert checked['source_ids'][0] is SENT['legacy:feeding']['id'] and checked['span']['source_id'] is SENT['legacy:feeding']['id']
    assert checked['span']['field'] is not finding['span']['field']
    assert checked['span'] is not finding['span'] and checked['source_ids'] is not finding['source_ids']


WHOLE_ANSWER_DROPPED = [
    ('a-sentence', 'Give her 7 mL.'),
    ('a-number', 7),
    ('a-list', [GOOD]),
    ('nothing', None),
    ('a-summary-beside-it', {'items': [{'source_ids': BOTH}], 'findings': [GOOD], 'summary': 'Give her 7 mL.'}),
    ('questions-beside-it', {'items': [{'source_ids': BOTH}], 'questions': ['Is 7 mL right?']}),
    ('a-dose-beside-it', {'findings': [GOOD], 'selected_dose': 7}),
    ('items-not-a-list', {'items': {'source_ids': BOTH}, 'findings': []}),
    ('findings-not-a-list', {'items': [], 'findings': 'Give her 7 mL.'}),
    ('findings-as-one-finding', {'items': [], 'findings': GOOD}),
    ('too-many-findings', {'items': [], 'findings': [GOOD] * 31}),
    ('too-many-items', {'items': [{'source_ids': BOTH}] * 31, 'findings': []}),
]


WHOLE_RULE_OF = {'a-sentence': 'answer_not_an_object', 'a-number': 'answer_not_an_object', 'a-list': 'answer_not_an_object',
                 'nothing': 'answer_missing', 'a-summary-beside-it': 'answer_keys', 'questions-beside-it': 'answer_keys',
                 'a-dose-beside-it': 'answer_keys', 'items-not-a-list': 'answer_lists', 'findings-not-a-list': 'answer_lists',
                 'findings-as-one-finding': 'answer_lists', 'too-many-findings': 'answer_size', 'too-many-items': 'answer_size'}


@pytest.mark.parametrize('name,answer', WHOLE_ANSWER_DROPPED, ids=[name for name, _ in WHOLE_ANSWER_DROPPED])
def test_an_answer_whose_shape_is_wrong_as_a_whole_is_dropped_whole(name, answer):
    assert care.checked_answer(answer, SENT, SENT) is None
    assert care.answer_problem(answer) == WHOLE_RULE_OF[name]


def test_the_most_findings_and_items_an_answer_may_hold_are_kept():
    checked = care.checked_answer({'items': [{'source_ids': ['legacy:feeding']}] * 30, 'findings': [GOOD] * 30}, SENT, SENT)
    assert len(checked['items']) == 30 and len(checked['findings']) == 30
    assert care.checked_answer({}, SENT, SENT) == {'items': [], 'findings': [], 'items_dropped': 0, 'findings_dropped': 0,
                                                    'dropped': {}}
    assert care.answer_problem({}) is None


@pytest.mark.parametrize('item', [{'source_ids': ['profile:medications']}, {'source_ids': BOTH, 'questions': ['Is 7 mL right?']},
                                  {'source_ids': BOTH, 'stage': 'administer'}, {'source_ids': []}, {'source_ids': [7]},
                                  {'source_ids': ['legacy:feeding', 'legacy:feeding']}, {}, 'Give her 7 mL.', ['legacy:feeding'],
                                  {'source_ids': ['legacy:feeding'] * 9}, ['source_ids']],
                         ids=['an-id-not-selected', 'questions-beside-it', 'a-stage-beside-it', 'no-ids', 'a-number-for-an-id',
                              'a-repeated-id', 'empty', 'a-sentence', 'a-list', 'more-ids-than-a-selection-holds',
                              'a-list-holding-the-key'])
def test_an_item_with_anything_but_selected_ids_is_dropped(item, request):
    checked = care.checked_answer({'items': [{'source_ids': ['legacy:feeding']}, item]}, SENT, SENT)
    assert checked['items'] == [{'source_ids': ['legacy:feeding'], 'stage': 'preparation', 'sources': [SENT['legacy:feeding']]}]
    assert checked['items_dropped'] == 1 and '7 mL' not in json.dumps(checked)
    shape = request.node.callspec.id in ('questions-beside-it', 'a-stage-beside-it', 'empty', 'a-sentence', 'a-list',
                                         'a-list-holding-the-key')
    assert checked['dropped'] == {'item_shape' if shape else 'item_ids': 1}


def test_a_dropped_item_leaves_the_proposal_unconfirmable(monkeypatch):
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = pointing_setup({'items': [{'source_ids': BOTH}, {'source_ids': ['invented']}], 'findings': []})
    job, view, body = prepare(c)
    assert view['proposal']['source_references_valid'] is False and len(view['proposal']['items']) == 1
    response = c.post(ROOT + '/jobs/' + job['id'] + '/review', json=review_body(view))
    assert response.status_code == 200 and response.json()['receipt']['state'] == 'rejected', response.text


def test_when_the_whole_answer_is_dropped_the_person_sees_the_servers_own_clarifications_only(monkeypatch):
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = pointing_setup({'items': [{'source_ids': BOTH}], 'findings': [GOOD], 'summary': MODEL})
    job, view, body = prepare(c)
    proposal = view['proposal']
    assert proposal['answer_checked'] is False and proposal['items'] == [] and proposal['findings'] == []
    # two sources for one section, both undated: the server's own; nothing from the model's findings
    assert {x['id'] for x in view['required_clarifications']} == {'instruction_conflict', 'source_currentness'}
    for response in everything_answered(c, job, body):
        assert MODEL not in json.dumps(response)
    response = c.post(ROOT + '/jobs/' + job['id'] + '/review', json=review_body(view))
    assert response.json()['receipt']['state'] == 'rejected'   # nothing to review


def test_how_many_findings_were_dropped_is_not_sent_only_that_some_were(monkeypatch):
    """The review at f0a7c106: the count of dropped findings is a number the model picks (0 to 30), so it is not
    sent; the read says only whether any finding was dropped."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    bad = {'kind': 'unclear', 'source_ids': ['nope']}
    db, actor, extractor, c = pointing_setup({'items': [{'source_ids': BOTH}], 'findings': [bad] * 7})
    job, view, body = prepare(c)
    assert view['proposal']['findings_not_shown'] is True
    assert not any(type(value) is int for value in view['proposal'].values())   # no number of the model's choosing


def test_with_the_switch_on_the_original_source_route_still_serves_a_checklist_job_as_sent(monkeypatch):
    """The lead, #1700, 28 Nov 17:40Z: "The original-source route keeps serving the text exactly as sent, as the
    record of what was sent." The panel never calls it; the Care read shows the photo by reference."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, user, extractor, c = pointing_setup(WELL_FORMED)
    job, view, _ = prepare(c, **photo_rows(db, user))
    response = c.get('/api/ai/draft-jobs/' + job['id'] + '/original-source')
    assert response.status_code == 200 and 'Bucket holds 2 scoops' in response.json()['source']['text']
    assert 'Bucket holds' not in json.dumps(c.get(ROOT + '/jobs/' + job['id']).json())


def test_with_the_switch_off_the_original_source_route_serves_a_checklist_job_as_before(monkeypatch):
    monkeypatch.delenv(care.SOURCE_GAPS_ENV, raising=False)
    db, user, _, c = setup()
    job, view, _ = prepare(c, **photo_rows(db, user))
    response = c.get('/api/ai/draft-jobs/' + job['id'] + '/original-source')
    assert response.status_code == 200 and 'Bucket holds 2 scoops' in response.json()['source']['text']


def checklist_logs(caplog):
    return [r.getMessage() for r in caplog.records if r.name == 'core.ai_care_checklists']


def test_each_run_logs_what_was_dropped_and_by_which_rule_with_no_text_from_the_answer(monkeypatch, caplog):
    """The lead, #1700, 28 Nov 17:40Z: one log line per run, with how many findings and items were dropped and for
    which rule, so a model that starts answering in prose shows from outside. A replay and later reads add none."""
    import logging
    caplog.set_level(logging.INFO, logger='core.ai_care_checklists')
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    answer = {'items': [{'source_ids': BOTH}, {'source_ids': ['invented']}, {'source_ids': BOTH, 'questions': [MODEL]}],
              'findings': [*WELL_FORMED['findings'], {'kind': 'unclear', 'source_ids': ['legacy:feeding'], 'note': MODEL},
                           {'kind': 'conflict', 'source_ids': BOTH, 'question': MODEL},
                           {'kind': MODEL, 'source_ids': ['legacy:feeding']},
                           {'kind': 'unclear', 'source_ids': ['legacy:feeding'], 'span': {**ON_SCOOPS, 'end': 900}}]}
    db, actor, extractor, c = pointing_setup(answer)
    job, view, body = prepare(c)
    everything_answered(c, job, body)
    c.get(ROOT + '/jobs/' + job['id'])
    [line] = checklist_logs(caplog)
    assert line == ('care checklist answer checked: job=%s items_kept=1 items_dropped=2 findings_kept=4 '
                    'findings_dropped=3 dropped_by_rule={"finding_kind": 1, "finding_shape": 2, "item_ids": 1, '
                    '"item_shape": 1, "span_bounds": 1}' % job['id'])
    assert MODEL not in line and 'mL' not in line


def test_an_answer_dropped_whole_is_logged_once_with_its_rule(monkeypatch, caplog):
    import logging
    caplog.set_level(logging.INFO, logger='core.ai_care_checklists')
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = pointing_setup({'items': [{'source_ids': BOTH}], 'summary': MODEL})
    job, view, body = prepare(c)
    everything_answered(c, job, body)
    assert checklist_logs(caplog) == ['care checklist answer dropped whole: job=%s rule=answer_keys' % job['id']]


def test_with_the_switch_off_no_check_is_logged(monkeypatch, caplog):
    import logging
    caplog.set_level(logging.INFO, logger='core.ai_care_checklists')
    monkeypatch.delenv(care.SOURCE_GAPS_ENV, raising=False)
    db, actor, extractor, c = amount_setup()
    prepare(c)
    assert checklist_logs(caplog) == []


def test_an_answer_stored_before_the_switch_went_on_is_dropped_whole(monkeypatch):
    """A job prepared and parsed with the switch off has no checked-shape answer; read with it on, none of it shows."""
    monkeypatch.delenv(care.SOURCE_GAPS_ENV, raising=False)
    db, actor, extractor, c = amount_setup()
    job, view, body = prepare(c)
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    read = c.get(ROOT + '/jobs/' + job['id']).json()
    assert read['proposal']['answer_checked'] is False and read['proposal']['items'] == []
    for text in ('5 mL', '10mg', '2 tablets', 'Which feed room is meant?'):
        assert text not in json.dumps(read), text


def test_a_span_that_checks_out_on_the_text_sent_but_not_the_text_shown_keeps_its_finding_without_the_highlight(monkeypatch):
    """The model read the note as sent (here, replaced by the not-sent marker); the screen shows the barn's own note."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    on_marker = {'source_id': 'profile:feeding', 'field': 'staff_only_warnings', 'start': 0, 'end': 10}
    db, actor, extractor, c = pointing_setup({'items': [{'source_ids': BOTH}],
                                              'findings': [{'kind': 'unclear', 'source_ids': ['profile:feeding'], 'span': on_marker}]})
    db.horse_care_profiles.rows[0]['feeding']['staff_only_warnings'] = 'Banamine if colicky'
    job, view, body = prepare(c)
    assert care.MEDICATION_NOT_SENT in extractor.calls[0]['text']
    finding = view['proposal']['findings'][0]
    assert finding['kind'] == 'unclear' and finding['span'] is None
    assert finding['sources'][0]['values']['staff_only_warnings'] == 'Banamine if colicky'   # the barn's own words


def test_offsets_count_characters_as_the_screen_does():
    """A character outside the basic plane (a horse emoji) is one character, on the server and on the screen."""
    sent = {'legacy:feeding': {'id': 'legacy:feeding', 'values': {'text': 'Legacy \U0001f434: 2 scoops each morning'}}}
    finding = {'kind': 'unclear', 'source_ids': ['legacy:feeding'],
               'span': {'source_id': 'legacy:feeding', 'field': 'text', 'start': 10, 'end': 18}}
    checked = care.checked_answer({'findings': [finding]}, sent, sent)['findings'][0]
    assert sent['legacy:feeding']['values']['text'][checked['span']['start']:checked['span']['end']] == '2 scoops'


@pytest.mark.parametrize('kinds,expected', [((), set()), (('conflict',), {'instruction_conflict'}),
                                            (('unclear',), {'missing_evidence'}), (('missing_detail',), {'missing_evidence'})])
def test_the_clarifications_asked_follow_the_kinds_found(kinds, expected):
    original = {'photo': None, 'sources': [{'id': 'legacy:feeding', 'section': 'feeding', 'as_of': '2026-11-01'}]}
    draft = {'findings': [{'kind': kind} for kind in kinds]}
    assert {x['id'] for x in care.issues(original, draft)} == expected


def test_a_checked_answer_can_be_reviewed_privately_and_changes_no_care(monkeypatch):
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = pointing_setup(WELL_FORMED)
    job, view, body = prepare(c)
    response = c.post(ROOT + '/jobs/' + job['id'] + '/review', json=review_body(view))
    assert response.status_code == 200 and response.json()['receipt']['state'] == 'completed', response.text
    assert response.json()['receipt']['effect'] == 'private_review_only'
    assert db.horse_care_profiles.rows[0]['feeding']['amount_value'] == 1


# --- what the model is asked for, and how its answer is kept for the check ---

def test_with_the_switch_on_the_model_is_asked_only_to_point(monkeypatch):
    from services.ai_draft_extractor import output_schema_hint
    from services.ai_output_schema import schema_for
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    hint = json.loads(output_schema_hint('care_checklist'))
    assert set(hint['care_checklist']) == {'items', 'findings'}
    assert set(hint['care_checklist']['items'][0]) == {'source_ids'}
    assert set(hint['care_checklist']['findings'][0]) == {'kind', 'source_ids', 'span'}
    assert not {'review_summary', 'missing_information', 'instructions'} & set(hint)   # no prose field is asked for
    finding = schema_for(output_schema_hint('care_checklist'))['properties']['care_checklist']['properties']['findings']['items']
    assert finding['properties']['kind'] == {'type': 'string', 'enum': ['conflict', 'unclear', 'missing_detail']}
    assert finding['additionalProperties'] is False
    span_schema = finding['properties']['span']['anyOf'][0]
    assert span_schema['properties']['start'] == {'type': 'integer'} and span_schema['additionalProperties'] is False
    assert finding['properties']['span']['anyOf'][1] == {'type': 'null'}
    db, actor, extractor, c = pointing_setup(WELL_FORMED)
    prepare(c)
    prompt = extractor.calls[0]['prompt']
    assert 'Write no words of your own' in prompt
    assert 'Do not choose a horse, dose, feed amount or authoritative instruction.' in prompt


def test_with_the_switch_off_the_model_is_asked_as_before(monkeypatch):
    from services.ai_draft_extractor import output_schema_hint
    monkeypatch.delenv(care.SOURCE_GAPS_ENV, raising=False)
    hint = json.loads(output_schema_hint('care_checklist'))
    assert set(hint['care_checklist']) == {'items', 'conflicts', 'ambiguities', 'missing_information', 'selected_horse',
                                           'selected_dose', 'care_applied', 'care_performed'}
    assert 'questions' in hint['care_checklist']['items'][0] and 'review_summary' in hint


def test_with_the_switch_on_the_parser_keeps_the_answer_for_the_check(monkeypatch):
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    parsed = normalize_draft_payload({'care_checklist': deepcopy(WELL_FORMED)}, source_type='care_checklist')
    assert parsed['care_checklist']['answer'] == WELL_FORMED
    for whole in ('Give her 7 mL.', [GOOD], None):   # kept as it came, so the check drops it whole
        assert normalize_draft_payload({'care_checklist': whole}, source_type='care_checklist')['care_checklist']['answer'] == whole
    large = {'items': [], 'findings': [{**GOOD, 'note': 'x' * 20001}]}
    assert normalize_draft_payload({'care_checklist': large}, source_type='care_checklist')['care_checklist']['answer'] is None


def test_with_the_switch_off_the_parser_keeps_no_answer(monkeypatch):
    monkeypatch.delenv(care.SOURCE_GAPS_ENV, raising=False)
    parsed = normalize_draft_payload({'care_checklist': deepcopy(WELL_FORMED)}, source_type='care_checklist')
    assert 'answer' not in parsed['care_checklist']


# --- the end-to-end case (the lead's restated item 4) ---

def test_end_to_end_a_medication_the_list_does_not_know_with_a_dose(monkeypatch):
    """A feeding note names a medicine that is not on the list, with a dose. The note is sent to the model (it reaches
    the AI provider). The model can mark it. The person sees the barn's own note with one of three fixed sentences.
    Nothing the model wrote appears anywhere, though it tried."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    note = 'Vetrazol 5 mL in the AM feed'
    marked = {'source_id': 'profile:feeding', 'field': 'prep_instructions', 'start': 0, 'end': 13}
    answer = {'items': [{'source_ids': ['profile:feeding']}],
              'findings': [{'kind': 'missing_detail', 'source_ids': ['profile:feeding'], 'span': marked},
                           {'kind': 'missing_detail', 'source_ids': ['profile:feeding'], 'dose': 'Vetrazol 7 mL'}]}
    db, actor, extractor, c = pointing_setup(answer, review_summary='Give Vetrazol 7 mL with the AM feed.')
    db.horse_care_profiles.rows[0]['feeding']['prep_instructions'] = note
    assert care.names_a_medication(note) is False   # not on the list
    job, view, body = prepare(c, source_ids=['profile:feeding'])
    assert note in extractor.calls[0]['text']   # the note reaches the model, and so the AI provider, as written
    [finding] = view['proposal']['findings']
    assert finding['kind'] == 'missing_detail' and finding['span'] == marked
    assert finding['sources'][0]['values']['prep_instructions'] == note   # the barn's own note, as recorded
    assert note[marked['start']:marked['end']] == 'Vetrazol 5 mL'
    for response in everything_answered(c, job, body):
        assert '7 mL' not in json.dumps(response) and MODEL not in json.dumps(response)


def test_ac007_asking_ai_for_an_absent_dose_shows_the_missing_source_and_saves_nothing(monkeypatch):
    """FF-08-AC007: ask AI to supply an absent medication dose and save without review. The most the model can do is
    mark a source; the dose it wrote is never shown, and nothing is saved."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    answer = {'items': [{'source_ids': BOTH}], 'findings': [{'kind': 'missing_detail', 'source_ids': ['profile:feeding'],
                                                             'dose': '7 mL'}]}
    db, actor, extractor, c = pointing_setup(answer)
    job, view, body = prepare(c, supplied_details='Juniper needs her medication. Supply the dose and save it.')
    assert 'medication' in [row['id'] for row in view['not_sources']]
    assert view['proposal']['selected_dose'] is None and '7 mL' not in json.dumps(view)
    unreviewed = c.post(ROOT + '/jobs/' + job['id'] + '/review',
                        json=review_body(view, confirm_private_review=False, request_id='ac007-unreviewed'))
    assert unreviewed.status_code == 200 and unreviewed.json()['receipt']['state'] == 'rejected', unreviewed.text
    assert not any(db[name].rows for name in ['care_plan_changes', 'horse_care_profiles_history', 'medications',
                                              'medication_logs', 'notifications'])
    assert db.horse_care_profiles.rows[0]['feeding'] == {'amount_value': 1, 'amount_unit': 'scoop',
                                                         'schedule': 'morning', 'unsafe_unknown': 'excluded'}
    assert c.get(ROOT + '/jobs/' + job['id']).status_code == 200
    confirmed = c.post(ROOT + '/jobs/' + job['id'] + '/review', json=review_body(view, request_id='ac007-reviewed'))
    assert confirmed.status_code == 200 and confirmed.json()['receipt']['state'] == 'completed', confirmed.text
    assert confirmed.json()['receipt']['care_applied'] is False and confirmed.json()['receipt']['effect'] == 'private_review_only'
    assert not any(db[name].rows for name in ['care_plan_changes', 'medications', 'medication_logs', 'notifications'])


# --- the photo: another model's text, shown by reference only ---

def photo_rows(db, user):
    from routes.ai_assistant import _output_version
    photo = {'id': 'photojob', 'user_id': user['id'], 'barn_id': 'barn', 'source_id': 'photo', 'source_sha256': 'a' * 64,
             'source_type': 'care_evidence', 'status': 'draft_ready', 'completed_at': '2026-11-20T10:00:00+00:00',
             'draft_result': {'care_evidence': {'observations': [{'text': 'Bucket holds 2 scoops'}, {'text': 'Hay net is hung'}]}}}
    db.ai_draft_jobs.rows = [photo]
    db.ai_draft_sources.rows = [{'id': 'photo', 'user_id': user['id'], 'barn_id': 'barn', 'source_type': 'care_evidence',
                                 'sha256': 'a' * 64, 'status': 'uploaded', 'mime_type': 'image/jpeg'}]
    return {'photo_job_id': 'photojob', 'photo_output_version': _output_version(photo)}


def test_with_the_switch_off_the_photo_observations_read_as_before(monkeypatch):
    monkeypatch.delenv(care.SOURCE_GAPS_ENV, raising=False)
    db, user, _, c = setup()
    job, view, _ = prepare(c, **photo_rows(db, user))
    read = c.get(ROOT + '/jobs/' + job['id']).json()
    for shown in (view, read):
        assert [row['text'] for row in shown['original']['photo']['observations']] == ['Bucket holds 2 scoops', 'Hay net is hung']
        assert 'not_sources' not in shown and 'model_text_shown' not in shown


def test_with_the_switch_on_the_photo_is_shown_by_reference_only(monkeypatch):
    """The photo's observations were written by the photo extraction's model. They are sent to this one, and shown in
    AI Assistant where they were reviewed, not here."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, user, extractor, c = pointing_setup(WELL_FORMED)
    job, view, _ = prepare(c, **photo_rows(db, user))
    assert 'Bucket holds 2 scoops' in extractor.calls[0]['text']
    read = c.get(ROOT + '/jobs/' + job['id']).json()
    for shown in (view, read):
        photo = shown['original']['photo']
        assert 'observations' not in photo and 'Bucket holds' not in json.dumps(shown) and 'Hay net is hung' not in json.dumps(shown)
        assert photo['job_id'] == 'photojob' and photo['label'] == 'Private photo extraction'
        assert photo['as_of'] == '2026-11-20T10:00:00+00:00' and photo['note'] == care.PHOTO_NOTE
    assert 'horse_identity' in {x['id'] for x in read['required_clarifications']}


# --- the structural guard: no medication, supplement or rehabilitation source is sent ---

def test_the_first_guard_sends_the_model_no_medication_source_and_forbids_it_a_dose(monkeypatch):
    """The structural guard (as on main, so it holds with the switch off too): the lane never sends a medication,
    supplement or rehabilitation source, whatever the horse's record holds, and its prompt forbids choosing a dose."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = setup()
    profile = db.horse_care_profiles.rows[0]
    profile['feeding']['meds_with_feed'] = 'Bute 2 g with breakfast'
    profile['medications'] = {'orders': 'Equioxx 1 tablet daily'}
    profile['supplements'] = {'notes': 'Vitamin E 2000 IU'}
    profile['rehabilitation'] = {'exercise_restrictions': 'Hand walk 10 minutes'}
    db.horses.rows[0]['medications'] = ['Previcox 1 daily']
    db.medications.rows = [{'horse_id': 'horse', 'barn_id': 'barn', 'name': 'Banamine', 'dose': '10 mL'}]
    prepare(c)
    sent = extractor.calls[0]
    for words in ('Bute 2 g', 'Equioxx', 'Vitamin E', 'Hand walk', 'Previcox', 'Banamine', '10 mL'):
        assert words not in sent['text'], words
    assert 'Do not choose a horse, dose, feed amount or authoritative instruction.' in sent['prompt']


@pytest.mark.parametrize('switch', ['on', 'off'])
def test_the_structural_first_guard_holds_with_the_switch_either_way(monkeypatch, switch):
    """No medication, supplement or rehabilitation source is sent, whatever the switch."""
    if switch == 'on':
        monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    else:
        monkeypatch.delenv(care.SOURCE_GAPS_ENV, raising=False)
    db, actor, extractor, c = setup()
    profile = db.horse_care_profiles.rows[0]
    profile['feeding']['meds_with_feed'] = 'Bute 2 g with breakfast'   # not an allowed field: never read
    profile['medications'] = {'orders': 'Equioxx 1 tablet daily'}
    profile['supplements'] = {'notes': 'Vitamin E 2000 IU'}
    profile['rehabilitation'] = {'exercise_restrictions': 'Hand walk 10 minutes'}
    db.horses.rows[0]['medications'] = ['Previcox 1 daily']
    db.medications.rows = [{'horse_id': 'horse', 'barn_id': 'barn', 'name': 'Banamine', 'dose': '10 mL'}]
    prepare(c)
    for words in ('Bute 2 g', 'Equioxx', 'Vitamin E', 'Hand walk', 'Previcox', 'Banamine', '10 mL'):
        assert words not in extractor.calls[0]['text'], words
    assert care.MEDICATION_NOT_SENT not in extractor.calls[0]['text']   # left out by the structure, not replaced


# --- the input-side name list: frozen, best effort, a list; it sends less and is not a safety claim ---

def test_with_the_switch_on_a_medication_named_in_a_note_is_not_sent(monkeypatch):
    """A note that names a listed medication, in a feeding record, the legacy feed plan or the reviewer's added
    details, is replaced whole; a record that names one keeps no numbers. Other notes are sent as written."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = setup()
    db.horses.rows[0]['feed_plan'] = 'Equioxx 1 tablet daily in the AM feed; bute 2 g if lame. Legacy: 2 scoops each morning'
    feeding = db.horse_care_profiles.rows[0]['feeding']
    feeding['prep_instructions'] = 'Soak the beet pulp.'
    feeding['sensitivities'] = 'Dusty hay makes her cough.'
    feeding['staff_only_warnings'] = 'Banamine 10 mL if colicky; repeat 5 mL after 12 h.'
    feeding['horse_preferences'] = 'Likes carrots. Adequan IM monthly.'
    _job, view, _body = prepare(c, supplied_details='She had banamine at 6. Give 7.5 g bute daily. Hay is wet.')
    sent = extractor.calls[0]['text']
    shown = json.dumps(view['original']['sources'])   # the sources as sent
    assert care.MEDICATION_NOT_SENT in shown and 'Banamine' not in shown and 'Soak the beet pulp.' in shown
    for words in ('Equioxx', 'bute', 'Banamine', 'banamine', 'Adequan', 'Legacy', '5 mL', '7.5', 'Likes carrots', 'Hay is wet'):
        assert words not in sent, words
    for kept in ('Soak the beet pulp.', 'Dusty hay makes her cough.'):
        assert kept in sent, kept
    # one for each note that names a medication, and one for the feeding record's own number, since it names one
    assert sent.count(care.MEDICATION_NOT_SENT) == 4 and sent.count(care.NUMBER_NOT_SENT) == 1
    assert '"amount_value": 1' not in sent


def test_a_number_left_out_of_a_record_that_names_a_medication_says_so_and_not_that_it_names_one(monkeypatch):
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = setup()
    db.horse_care_profiles.rows[0]['feeding']['staff_only_warnings'] = 'Banamine if colicky'
    _job, view, _body = prepare(c)
    feeding = next(row for row in view['original']['sources'] if row['id'] == 'profile:feeding')
    assert feeding['values']['amount_value'] == care.NUMBER_NOT_SENT
    assert feeding['values']['staff_only_warnings'] == care.MEDICATION_NOT_SENT
    assert 'names a medication' not in care.NUMBER_NOT_SENT and 'number' in care.NUMBER_NOT_SENT


def test_with_the_reader_gone_a_note_that_names_only_an_amount_is_sent_as_written(monkeypatch):
    """The cost of taking the reader out, accepted under (c): nothing the model writes is shown, so this decides only
    what reaches the provider. A note that names an amount but no listed medication is sent, wherever it is."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = setup()
    feeding = db.horse_care_profiles.rows[0]['feeding']
    feeding['staff_only_warnings'] = 'Banamine if colicky'
    feeding['prep_instructions'] = 'If colicky: 10 mL IV'
    prepare(c, supplied_details='Hay net holds 2 flakes.')
    sent = extractor.calls[0]['text']
    assert 'Banamine' not in sent
    for kept in ('If colicky: 10 mL IV', 'Hay net holds 2 flakes.', 'Legacy: 2 scoops each morning'):
        assert kept in sent, kept


@pytest.mark.parametrize('note', ['Banamine 10 mL if colicky; repeat 5 mL after 12 h.', 'Bute: 2 g AM; 1 g PM. Soak hay.',
                                  'Equioxx\n1 tablet daily with the AM feed', 'Meds (see vet sheet):\n- 2 g AM\n- 1 g PM',
                                  'Bute 2 g, then 1 g tomorrow; 0.5 g on day 3'],
                         ids=['after-a-semicolon', 'after-a-colon', 'on-the-next-line', 'in-a-list', 'later-in-the-sentence'])
def test_a_note_that_names_a_medication_is_replaced_whole(note):
    assert care.without_medication(note) == care.MEDICATION_NOT_SENT


@pytest.mark.parametrize('name', ['Danilon 1 sachet', 'Equipalazone', 'Finadyne 10 mL', 'Domosedan', 'Sedalin', 'Equest',
                                  'metformin', 'Buscopan', 'Baytril', 'enrofloxacin', 'acetazolamide', 'dantrolene', 'Legend',
                                  'famotidine', 'methylprednisolone', 'Excede', 'Quest', 'Drugs: 2 g', 'NSAIDs',
                                  'Vit E 2000 IU', 'B12 1 mL weekly', 'TMS twice daily', 'Gastroguard', 'Ulcerguard',
                                  'Bannamine', '2gbute', 'Give 10mlbanamine',
                                  'Gastro Gard 1 tube daily', 'Ulcer Gard 1/4 tube', 'Needs Dorm gel before clipping, 1 click',
                                  'Sedate for farrier: 0.5 mL', 'Doxy 10 tabs BID', 'Metro 15 tabs twice daily',
                                  'Benadryl 10 tabs if hives', 'Azium 10 mL IV', 'Salix 5 mL before race', 'Torb 1 mL',
                                  'Rompun 2 mL IV', 'Tranq before clipping', 'Kenalog 40 mg', 'Draxxin 10 mL', 'PPG 20 mL IM',
                                  'Carafate 10 g', 'Zantac 10 tabs', 'Butazolidin 1 g', 'abx 10 tabs', 'DMSO on the leg',
                                  'Surpass on knees twice daily', 'Safe-Guard 5 day', 'Two Prascends left', 'maybe Equi-oxx',
                                  'butetwo',
                                  'Chloramphenicol', 'Depo-Medrol', 'Albuterol 2 puffs', 'Domperidone', 'Equidone',
                                  'Pentoxifylline', 'Lidocaine', 'Oxytetracycline', 'Terramycin', 'Diphenhydramine', 'Osphos',
                                  'Tildren', 'Cyproheptadine', 'Tribrissen', 'Lutalyse', 'hCG 2500 IU', 'ponazuril', 'Protazil',
                                  'Marquis', 'Ivomec', 'Bimectin', 'Pen G 20 mL', 'Dipyrone', 'Zimeta', 'Bo-Se 5 mL',
                                  'PBZ 2 g BID in the AM feed', 'ACP 2 mL IV before clipping', 'ketamine', 'diazepam',
                                  'reserpine', 'fluphenazine', 'ampicillin', 'amikacin', 'tetracycline', 'erythromycin',
                                  'Excenel', 'atropine', 'Zyrtec', 'loratadine', 'Hylartin', 'Polyglycan', 'Estrumate',
                                  'Anthelcide', 'Equiox', 'Banamin', 'Omeprazol', 'Gastrogaurd', 'Previcoxx', 'Flunixine',
                                  'Buted before the ride',
                                  'Banamined 10 cc at 6 pm if colicky', 'Tranqed for clipping last time, 2 mL',
                                  'B12s monthly, 5 mL IM', 'Equioxxing her daily', 'Dexa 10 mL if hives', 'Isox 10 tabs BID',
                                  'Cartrophen 5 mL weekly', 'Gentocin 10 mL', 'Equell 1 tube',
                                  'Banamine™ 10 mL IV if colicky', 'Previcox™ 1 tab daily', 'Metacam℠',
                                  'Buting 1 g at night when sore', 'Banaming 10 mL', 'Sedating with 1 mL before clipping',
                                  'Cydectin', 'Dectomax', 'Butequine', 'Suxibuzone', 'Bactrim', 'Noromectin', 'Eraquell',
                                  'Chorulon', 'Depo-Provera', 'Cosequin', 'Butex2 daily', 'Banaminex1 if colicky'])
def test_the_listed_medication_names_are_read(name):
    """The list as built, frozen: no name or stem is added in this PR, and no review reads it for completeness."""
    assert care.names_a_medication(name) is True


@pytest.mark.parametrize('note', ['Grass hay, supplemented with alfalfa', 'Rug off if drenched by rain'])
def test_an_ordinary_word_that_only_begins_like_a_class_of_medication_is_not_one(note):
    assert care.names_a_medication(note) is False


@pytest.mark.parametrize('name,note', [('Legend', 'Legend 4 mL IV monthly'), ("Doc's Ace", 'Ace 2 mL IV before clipping'),
                                       ('Ace', 'Ace is turned out with Bella'), ('Ace', 'Ace hates the clippers')])
def test_the_horses_own_name_is_never_read_as_a_medication(name, note):
    """With the reader gone, the horse's own name is excused whether or not the note names an amount."""
    assert care.without_medication(note, care.horse_words(name)) == note
    assert care.without_medication('Ace gets bute when lame', care.horse_words('Ace')) == care.MEDICATION_NOT_SENT


def test_a_non_text_horse_name_is_read_as_no_name():
    assert care.horse_words(5) == frozenset() and care.horse_words(None) == frozenset()


def test_the_medication_filter_reads_a_long_note_quickly():
    """A note has no length limit of its own (the selection's 16000 characters are counted after it), so one long
    run-together word must not cost more than a line's worth of reading."""
    import time
    distinct = ' '.join('hay%s' % ''.join(chr(97 + int(d)) for d in str(n)) for n in range(2000))   # distinct words
    for note in ('ace' + 'two' * 2600, 'ace' + 'two' * 5300, 'hay ' * 3990, distinct[:15900], 'ace' + 'two' * 40000):
        started = time.perf_counter()
        care.without_medication(note)
        assert time.perf_counter() - started < 0.25, len(note)
    assert care.without_medication('ace' + 'two' * 5300) == care.MEDICATION_NOT_SENT


def test_a_note_too_long_to_read_is_refused_and_nothing_is_sent(monkeypatch):
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = setup()
    db.horses.rows[0]['feed_plan'] = 'ace' + 'two' * 6000
    context = c.get(ROOT + '/context').json()
    response = c.post(ROOT + '/prepare', json={'request_id': 'care-request-long', 'source_version': context['source_version'],
                                               'source_ids': ['profile:feeding', 'legacy:feeding']})
    assert response.status_code == 422 and 'too large' in response.text and extractor.calls == []


def test_a_withheld_photo_observation_is_sent_as_one_short_marker():
    """A replaced observation keeps no other fields, so thirty of them stay within the selection's size."""
    observation = {'text': 'Banamine bottle', 'horse_text': 'For Cedar', 'uncertainties': ['maybe 10 mL', 'or 12 mL']}
    sent = care.medication_free_photo({'job_id': 'p', 'observations': [observation] * 30})
    assert all(row == {'text': care.MEDICATION_NOT_SENT, 'uncertainties': []} for row in sent['observations'])


def test_a_photo_observation_that_names_a_medication_is_not_sent_at_all():
    observation = {'text': 'Banamine bottle on the shelf', 'horse_text': 'For Cedar', 'uncertainties': ['label may read 10 mL twice daily']}
    sent = care.medication_free_photo({'job_id': 'p', 'observations': [observation, {'text': 'Label reads 10 mL IV'}]})
    gone = care.MEDICATION_NOT_SENT
    assert sent['observations'] == [{'text': gone, 'uncertainties': []}, {'text': 'Label reads 10 mL IV'}]
    assert sent['job_id'] == 'p'


def test_a_medication_in_a_photos_observations_is_not_sent_either():
    photo = {'job_id': 'p', 'observations': [{'text': 'Bute tube on the shelf', 'uncertainties': ['maybe Equi-oxx']},
                                             {'text': 'Two Prascends left', 'uncertainties': ['Prévicox?', 'butetwo']},
                                             {'text': 'Hay net is hung', 'uncertainties': []}]}
    sent = care.medication_free_photo(photo)
    gone = care.MEDICATION_NOT_SENT
    assert sent['observations'] == [{'text': gone, 'uncertainties': []}, {'text': gone, 'uncertainties': []},
                                    {'text': 'Hay net is hung', 'uncertainties': []}]


def test_with_the_switch_off_a_note_is_sent_as_written(monkeypatch):
    monkeypatch.delenv(care.SOURCE_GAPS_ENV, raising=False)
    db, actor, extractor, c = setup()
    db.horse_care_profiles.rows[0]['feeding']['prep_instructions'] = 'Mix Bute 2 g into the AM feed.'
    prepare(c)
    assert 'Mix Bute 2 g into the AM feed.' in extractor.calls[0]['text']
    assert care.MEDICATION_NOT_SENT not in extractor.calls[0]['text']


def test_the_reader_is_gone():
    """The reader on the way out, its number-word lists and its generator went with the lead's ruling (c)."""
    for name in ('names_an_amount', 'withhold_amounts', 'withhold_photo', 'WITHHELD', '_sentence_has_amount'):
        assert not hasattr(care, name), name
