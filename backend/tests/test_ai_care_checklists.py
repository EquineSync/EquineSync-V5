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


# ---------------- FF-08-R007 (#1700): name what has no source here, and withhold AI-written amounts ----------------

class AmountExtractor(Extractor):
    """The model writes amounts and a dose of its own, as a model asked to "supply the dose" might."""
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


WITHHELD = 'An AI line that named a number or an amount is not shown. Amounts come only from a recorded source.'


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
    assert 'withheld_text' not in view
    assert {x['id'] for x in view['required_clarifications']} == {'instruction_conflict', 'source_currentness', 'missing_evidence'}
    # the read carries exactly the keys it did before this change, and nothing new
    assert set(view) == {'job', 'request_id', 'original', 'source_current', 'proposal', 'required_clarifications',
                         'review_receipt', 'reviewed_clarifications', 'effect', 'care_applied', 'care_performed'}


@pytest.mark.parametrize('value,on', [('true', True), (' On ', True), ('1', True), ('YES', True), ('0', False),
                                      ('false', False), ('', False), ('off', False), ('enabled', False)])
def test_the_switch_reads_only_an_explicit_on(value, on):
    assert care.source_gaps_enabled({care.SOURCE_GAPS_ENV: value}) is on
    assert care.source_gaps_enabled({}) is False


def test_a_checklist_names_the_sources_it_never_reads(monkeypatch):
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = setup()   # this model names no amount, so nothing is left out
    job, view, body = prepare(c)
    assert view['withheld_lines'] == 0 and 'withheld_text' in view
    db, actor, extractor, c = amount_setup()
    job, view, body = prepare(c)
    assert [row['id'] for row in view['not_sources']] == ['medication', 'supplements', 'rehabilitation']
    assert [row['label'] for row in view['not_sources']] == [
        'Medication orders and doses', 'Supplements', 'Rehabilitation and exercise restrictions']
    assert all(row['note'] == care.NOT_A_SOURCE_NOTE for row in view['not_sources'])
    # Naming them asks nothing more of the reviewer: the required clarifications are as before.
    assert {x['id'] for x in view['required_clarifications']} == {'instruction_conflict', 'source_currentness', 'missing_evidence'}


class EchoExtractor(Extractor):
    """A model that copies a barn note it was sent, once with the dose and once without."""
    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        return normalize_draft_payload({'care_checklist': {
            'items': [{'source_ids': ['profile:feeding'],
                       'questions': ['Give Vetrazol 5 mL with the AM feed?', 'Is Vetrazol still given with the AM feed?']}],
            'missing_information': ['Vetrazol five mL is not in the medication record.']}}, source_type='care_checklist')


def test_end_to_end_a_medication_the_list_does_not_know_with_a_dose(monkeypatch):
    """The case that matters (lead, #1700, 28 Nov 14:38Z). A feeding note names a medication that is not on the list,
    with a dose. The note reaches the model as written. On the way out, each line with the dose's numeral or number word
    is withheld and counted. What a person can still see from the lane is a line naming the medication without an
    amount, and the barn's own note, shown as recorded beside the checklist."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, _, _ = setup()
    db.horse_care_profiles.rows[0]['feeding']['prep_instructions'] = 'Vetrazol 5 mL in the AM feed'
    extractor = EchoExtractor()
    c = TestClient(app_for(db, actor, extractor=extractor))
    assert care.names_a_medication('Vetrazol 5 mL in the AM feed') is False   # not on the list
    job, view, body = prepare(c, source_ids=['profile:feeding'])
    assert 'Vetrazol 5 mL in the AM feed' in extractor.calls[0]['text']        # reaches the model as written
    item = view['proposal']['items'][0]
    assert item['questions'] == [WITHHELD, 'Is Vetrazol still given with the AM feed?']   # the name, never the dose
    assert view['proposal']['missing_information'] == [WITHHELD]
    assert view['withheld_lines'] == 2
    feeding = next(row for row in item['sources'] if row['id'] == 'profile:feeding')
    assert feeding['values']['prep_instructions'] == 'Vetrazol 5 mL in the AM feed'   # the barn's note, as recorded
    assert '5 mL' not in json.dumps(view['proposal']['items'][0]['questions'])


def test_an_ai_line_that_names_an_amount_is_withheld_and_the_sources_stay_exact(monkeypatch):
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = amount_setup()
    job, view, body = prepare(c)
    item = view['proposal']['items'][0]
    assert item['questions'] == [WITHHELD, 'Confirm which morning feed is current.']
    assert view['proposal']['conflicts'] == [WITHHELD]
    assert view['proposal']['ambiguities'] == ['Which feed room is meant?']
    assert view['proposal']['missing_information'] == [WITHHELD]
    # What the barn recorded is shown exactly, amounts included: only the model's own words are withheld.
    feeding = next(row for row in item['sources'] if row['id'] == 'profile:feeding')
    assert feeding['values']['amount_value'] == 1 and feeding['values']['amount_unit'] == 'scoop'
    legacy = next(row for row in item['sources'] if row['id'] == 'legacy:feeding')
    assert legacy['values']['text'] == 'Legacy: 2 scoops each morning'
    for amount in ('5 mL', '10mg', '3 mL', '2 tablets'):  # nowhere in the read, the job's stored output included
        assert amount not in json.dumps(view), amount
        assert amount not in json.dumps(job), amount  # nor in what prepare itself answers
    assert view['withheld_text'] == WITHHELD
    assert view['job']['draft_result'] is None  # the stored model output isn't returned at all
    # The reader is told how many AI lines were left out (lead, #1700, 24 Nov 06:56Z), never the lines themselves.
    assert view['withheld_lines'] == 3


def test_the_first_guard_sends_the_model_no_medication_source_and_forbids_it_a_dose(monkeypatch):
    """The guard behind the withholding, its structural part (as on main, so it holds with the switch off too): the
    lane never sends a medication, supplement or rehabilitation source, whatever the horse's record holds, and its
    prompt forbids choosing a dose. The free-text part is pinned by the tests after this one."""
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


def test_with_the_switch_on_a_medication_named_in_a_note_is_not_sent(monkeypatch):
    """The first guard holds for free text too (the twenty-fifth and later reviews): a note that names a medication,
    in a feeding record, the legacy feed plan or the reviewer's added details, is not sent; in a record that names one,
    no other note that names an amount is sent either. Other notes are sent as written."""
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
    shown = json.dumps(view['original']['sources'])   # the sources as the panel shows them: as the checklist read them
    assert care.MEDICATION_NOT_SENT in shown and 'Banamine' not in shown and 'Soak the beet pulp.' in shown
    for words in ('Equioxx', 'bute', 'Banamine', 'banamine', 'Adequan', 'Legacy', '5 mL', '7.5', 'Likes carrots', 'Hay is wet'):
        assert words not in sent, words   # a note that names a medication is not sent at all: its dose may be anywhere in it
    for kept in ('Soak the beet pulp.', 'Dusty hay makes her cough.'):
        assert kept in sent, kept
    # one for each note that names a medication, and one for the feeding record's own amount, since that record names one
    assert sent.count(care.MEDICATION_NOT_SENT) == 4 and sent.count(care.AMOUNT_NOT_SENT) == 1
    assert '"amount_value": 1' not in sent


@pytest.mark.parametrize('note', ['Banamine 10 mL if colicky; repeat 5 mL after 12 h.', 'Bute: 2 g AM; 1 g PM. Soak hay.',
                                  'Equioxx\n1 tablet daily with the AM feed', 'Meds (see vet sheet):\n- 2 g AM\n- 1 g PM',
                                  'Bute 2 g, then 1 g tomorrow; 0.5 g on day 3'],
                         ids=['after-a-semicolon', 'after-a-colon', 'on-the-next-line', 'in-a-list', 'later-in-the-sentence'])
def test_a_dose_anywhere_in_a_note_that_names_a_medication_is_not_sent(note):
    assert care.without_medication(note) == care.MEDICATION_NOT_SENT


@pytest.mark.parametrize('name', ['Danilon 1 sachet', 'Equipalazone', 'Finadyne 10 mL', 'Domosedan', 'Sedalin', 'Equest',
                                  'metformin', 'Buscopan', 'Baytril', 'enrofloxacin', 'acetazolamide', 'dantrolene', 'Legend',
                                  'famotidine', 'methylprednisolone', 'Excede', 'Quest', 'Drugs: 2 g', 'NSAIDs',
                                  'Vit E 2000 IU', 'B12 1 mL weekly', 'TMS twice daily', 'Gastroguard', 'Ulcerguard',
                                  'Bannamine', '2gbute', 'Give 10mlbanamine',
                                  # the twenty-seventh review
                                  'Gastro Gard 1 tube daily', 'Ulcer Gard 1/4 tube', 'Needs Dorm gel before clipping, 1 click',
                                  'Sedate for farrier: 0.5 mL', 'Doxy 10 tabs BID', 'Metro 15 tabs twice daily',
                                  'Benadryl 10 tabs if hives', 'Azium 10 mL IV', 'Salix 5 mL before race', 'Torb 1 mL',
                                  'Rompun 2 mL IV', 'Tranq before clipping', 'Kenalog 40 mg', 'Draxxin 10 mL', 'PPG 20 mL IM',
                                  'Carafate 10 g', 'Zantac 10 tabs', 'Butazolidin 1 g', 'abx 10 tabs', 'DMSO on the leg',
                                  'Surpass on knees twice daily', 'Safe-Guard 5 day', 'Two Prascends left', 'maybe Equi-oxx',
                                  'butetwo',
                                  # the twenty-eighth review
                                  'Chloramphenicol', 'Depo-Medrol', 'Albuterol 2 puffs', 'Domperidone', 'Equidone',
                                  'Pentoxifylline', 'Lidocaine', 'Oxytetracycline', 'Terramycin', 'Diphenhydramine', 'Osphos',
                                  'Tildren', 'Cyproheptadine', 'Tribrissen', 'Lutalyse', 'hCG 2500 IU', 'ponazuril', 'Protazil',
                                  'Marquis', 'Ivomec', 'Bimectin', 'Pen G 20 mL', 'Dipyrone', 'Zimeta', 'Bo-Se 5 mL',
                                  # the twenty-ninth review
                                  'PBZ 2 g BID in the AM feed', 'ACP 2 mL IV before clipping', 'ketamine', 'diazepam',
                                  'reserpine', 'fluphenazine', 'ampicillin', 'amikacin', 'tetracycline', 'erythromycin',
                                  'Excenel', 'atropine', 'Zyrtec', 'loratadine', 'Hylartin', 'Polyglycan', 'Estrumate',
                                  'Anthelcide', 'Equiox', 'Banamin', 'Omeprazol', 'Gastrogaurd', 'Previcoxx', 'Flunixine',
                                  'Buted before the ride',
                                  # the thirtieth review: endings on a listed name, and more names
                                  'Banamined 10 cc at 6 pm if colicky', 'Tranqed for clipping last time, 2 mL',
                                  'B12s monthly, 5 mL IM', 'Equioxxing her daily', 'Dexa 10 mL if hives', 'Isox 10 tabs BID',
                                  'Cartrophen 5 mL weekly', 'Gentocin 10 mL', 'Equell 1 tube',
                                  # the thirty-first review
                                  'Banamine\u2122 10 mL IV if colicky', 'Previcox\u2122 1 tab daily', 'Metacam\u2120',
                                  'Buting 1 g at night when sore', 'Banaming 10 mL', 'Sedating with 1 mL before clipping',
                                  'Cydectin', 'Dectomax', 'Butequine', 'Suxibuzone', 'Bactrim', 'Noromectin', 'Eraquell',
                                  'Chorulon', 'Depo-Provera', 'Cosequin', 'Butex2 daily', 'Banaminex1 if colicky'])

def test_more_medication_names_are_read(name):
    assert care.names_a_medication(name) is True


@pytest.mark.parametrize('note', ['Grass hay, supplemented with alfalfa', 'Rug off if drenched by rain'])
def test_an_ordinary_word_that_only_begins_like_a_class_of_medication_is_not_one(note):
    assert care.names_a_medication(note) is False


@pytest.mark.parametrize('name,note', [('Legend', 'Legend 4 mL IV monthly'), ("Doc's Ace", 'Ace 2 mL IV before clipping')])
def test_a_horses_name_that_is_a_medication_still_counts_beside_an_amount(name, note):
    assert care.without_medication(note, care.horse_words(name)) == care.MEDICATION_NOT_SENT


@pytest.mark.parametrize('note', ['Ace is turned out with Bella', 'Ace hates the clippers'])
def test_the_horses_own_name_is_not_read_as_a_medication(note):
    ace = care.horse_words('Ace')
    assert care.without_medication(note, ace) == note
    assert care.without_medication('Ace gets bute when lame', ace) == care.MEDICATION_NOT_SENT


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


def test_in_a_record_that_names_a_medication_no_note_with_an_amount_is_sent(monkeypatch):
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = setup()
    feeding = db.horse_care_profiles.rows[0]['feeding']
    feeding['staff_only_warnings'] = 'Banamine if colicky'
    feeding['prep_instructions'] = 'If colicky: 10 mL IV'
    feeding['sensitivities'] = 'Dusty hay makes her cough.'
    prepare(c)
    sent = extractor.calls[0]['text']
    assert 'Banamine' not in sent and '10 mL' not in sent and 'Dusty hay makes her cough.' in sent
    assert '"amount_value": 1' not in sent and '"schedule": "morning"' in sent   # no number in a record that names one


def test_when_anything_sent_names_a_medication_no_amount_anywhere_in_the_selection_is_sent(monkeypatch):
    """The dose can sit in another source or another photo observation (the twenty-eighth review): the bottle and its
    label are two observations, the warning and the dose two sources. A source that names one keeps no numbers."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = setup()
    feeding = db.horse_care_profiles.rows[0]['feeding']
    feeding['staff_only_warnings'] = 'Banamine if colicky'
    feeding['grain_feed_type'] = 'Bute powder'
    feeding['amount_value'], feeding['amount_unit'] = 2, 'g'
    db.horses.rows[0]['feed_plan'] = 'If colicky: 10 mL IV, repeat after 12 h'
    prepare(c, supplied_details='Hay is wet.')
    sent = extractor.calls[0]['text']
    for words in ('Banamine', 'Bute', '10 mL', '"amount_value": 2', '12 h'):
        assert words not in sent, words
    assert 'Hay is wet.' in sent


@pytest.mark.parametrize('name,warning,dose', [('Ace', 'Ace before clipping', 'If needed: 1 mL IV'),
                                               ('Legend', 'Legend IV before shows', 'If due: 4 mL')])
def test_a_horse_named_after_a_medication_still_keeps_a_dose_in_another_note_from_the_model(monkeypatch, name, warning, dose):
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = setup()
    db.horses.rows[0]['name'] = name
    feeding = db.horse_care_profiles.rows[0]['feeding']
    feeding['staff_only_warnings'], feeding['prep_instructions'] = warning, dose
    prepare(c)
    assert dose not in extractor.calls[0]['text']


def test_in_a_record_that_names_a_medication_a_bare_fraction_is_not_sent(monkeypatch):
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = setup()
    feeding = db.horse_care_profiles.rows[0]['feeding']
    feeding['staff_only_warnings'] = 'Bute 1 g BID if lame'
    feeding['prep_instructions'] = 'Vet says keep her at half until the recheck'
    prepare(c)
    assert 'at half' not in extractor.calls[0]['text']


def test_a_withheld_photo_observation_is_sent_as_one_short_marker():
    """A replaced observation keeps no other fields, so thirty of them stay within the selection's size."""
    observation = {'text': 'Banamine bottle', 'horse_text': 'For Cedar', 'uncertainties': ['maybe 10 mL', 'or 12 mL']}
    sent = care.medication_free_photo({'job_id': 'p', 'observations': [observation] * 30})
    assert all(row == {'text': care.MEDICATION_NOT_SENT, 'uncertainties': []} for row in sent['observations'])


def test_an_amount_left_out_beside_a_medication_says_so_and_does_not_say_it_names_one(monkeypatch):
    """The narrow review at ec12426: a note that names only an amount, or a number, left out because the selection
    names a medication, says that, not that it names a medication."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = setup()
    db.horse_care_profiles.rows[0]['feeding']['staff_only_warnings'] = 'Banamine if colicky'
    _job, view, _body = prepare(c, supplied_details='Hay net holds 2 flakes.')
    original = view['original']
    assert original['supplied_details'] == care.AMOUNT_NOT_SENT
    legacy = next(row for row in original['sources'] if row['id'] == 'legacy:feeding')
    feeding = next(row for row in original['sources'] if row['id'] == 'profile:feeding')
    assert legacy['values']['text'] == care.AMOUNT_NOT_SENT and feeding['values']['amount_value'] == care.AMOUNT_NOT_SENT
    assert feeding['values']['staff_only_warnings'] == care.MEDICATION_NOT_SENT
    assert 'names a medication' not in care.AMOUNT_NOT_SENT


def test_a_dose_in_the_next_photo_observation_is_not_sent():
    photo = {'job_id': 'p', 'observations': [{'text': 'Banamine bottle on the shelf'},
                                             {'text': 'Label reads 10 mL IV every 12 hours'}, {'text': 'Hay net is hung'}]}
    gone = care.MEDICATION_NOT_SENT
    sent = care.medication_free_photo(photo, any_medication=True)
    assert sent['observations'] == [
        {'text': gone, 'uncertainties': []}, {'text': care.AMOUNT_NOT_SENT, 'uncertainties': []}, {'text': 'Hay net is hung'}]
    counter = [0]   # both markers are the lane's own: shown on the read as they are, and not counted
    assert care.withhold_photo({'photo': sent}, counter)['photo']['observations'] == sent['observations'] and counter == [0]
    plain = {'job_id': 'p', 'observations': [{'text': 'Hay net holds 2 flakes'}]}
    assert care.medication_free_photo(plain) == plain   # nothing named anywhere: an amount alone is sent


@pytest.mark.parametrize('switch', ['on', 'off'])
def test_the_structural_first_guard_holds_with_the_switch_either_way(monkeypatch, switch):
    """No medication, supplement or rehabilitation source is sent, whatever the switch (the free-text part can't hide
    a regression here: with the switch off it doesn't run)."""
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


def test_a_photo_observation_that_names_a_medication_is_not_sent_at_all():
    observation = {'text': 'Banamine bottle on the shelf', 'horse_text': 'For Cedar', 'uncertainties': ['label may read 10 mL twice daily']}
    sent = care.medication_free_photo({'job_id': 'p', 'observations': [observation, {'text': 'Hay net is hung'}]})
    gone = care.MEDICATION_NOT_SENT
    assert sent['observations'] == [{'text': gone, 'uncertainties': []}, {'text': 'Hay net is hung'}]
    assert sent['job_id'] == 'p'


def test_a_non_text_horse_name_is_read_as_no_name():
    assert care.horse_words(5) == frozenset() and care.horse_words(None) == frozenset()


def test_a_medication_in_a_photos_observations_is_not_sent_either():
    photo = {'job_id': 'p', 'observations': [{'text': 'Bute tube on the shelf', 'uncertainties': ['maybe Equi-oxx']},
                                             {'text': 'Two Prascends left', 'uncertainties': ['Pr\u00e9vicox?', 'butetwo']},
                                             {'text': 'Hay net is hung', 'uncertainties': []}]}
    sent = care.medication_free_photo(photo)
    gone = care.MEDICATION_NOT_SENT
    counter = [0]   # shown back on the read as the marker, not as an amount, and not counted
    assert care.withhold_photo({'photo': sent}, counter)['photo']['observations'][0]['text'] == gone and counter == [0]
    assert sent['observations'] == [{'text': gone, 'uncertainties': []}, {'text': gone, 'uncertainties': []},
                                    {'text': 'Hay net is hung', 'uncertainties': []}]
    assert sent['job_id'] == 'p'


def test_with_the_switch_off_a_note_is_sent_as_written(monkeypatch):
    monkeypatch.delenv(care.SOURCE_GAPS_ENV, raising=False)
    db, actor, extractor, c = setup()
    db.horse_care_profiles.rows[0]['feeding']['prep_instructions'] = 'Mix Bute 2 g into the AM feed.'
    prepare(c)
    assert 'Mix Bute 2 g into the AM feed.' in extractor.calls[0]['text']
    assert care.MEDICATION_NOT_SENT not in extractor.calls[0]['text']


# Owed before the switch goes on (lead, #1700, 24 Nov 06:56Z): these doses aren't caught yet. When one is, it moves to
# AMOUNTS. The first guard above is why they are a second line of defence, not the only one.
# "Give her a bute" and "she gets ii tabs" were the others; both are caught now (see AMOUNTS). A one-letter Roman numeral
# is left, since "i" is a pronoun and "v" a letter.
KNOWN_LIMITS = ['She gets i tab', 'Give v mL', 'She gets iv tabs']   # "iv" is also intravenous


@pytest.mark.parametrize('text', KNOWN_LIMITS, ids=['roman-i', 'roman-v', 'roman-iv'])
def test_the_known_limits_are_not_caught_yet(text):
    assert care.names_an_amount(text) is False


AMOUNTS = [
    'Give her a bute', 'Give 5 mL at 08:00', 'Give 5ml at 08:00', '2.5 cc twice a day', '1/2 tablet', 'Add 2 flakes',
    '3 lbs of grain', '100 IU', 'two scoops', 'half a tablet', 'Give 10 milligrams', '5 millilitres',
    '5 milliliters', '2 kilograms', '50 micrograms', '5 mls', '10 mgs', '2 ccs', '1000 IUs', '2 kgs',
    'Give a scoop of grain', 'Add a flake', '½ scoop', '1½ scoops', 'fifteen mL', 'twenty tablets', '2 pints',
    '1 gallon', '2 bales', '2 sachets', 'Dose:5mL', 'two full scoops', 'a couple of flakes', 'Give a 10-mL dose',
    'a 1-gram sachet', '1 scoopful', '2 scoopfuls', '1 cupful', '2 tablespoonfuls', '500 gm', '2 slices of hay',
    '3 biscuits', '2 wedges of hay', 'Hang 1 net at night', '1 measure of chaff', '2 servings', '1 vial',
    '1 bottle of oil', '1 coffee can of grain', '1 ltr', '1 million IU', 'Give 2g of bute',
    'Give 1 g phenylbutazone', 'Bute 2 g twice daily', 'Soak in 2 L of water', 'Give 10 units of insulin',
    'Feed 2% of body weight in hay', 'Feed 2 cans of grain', 'Give 2 tbs of oil', 'Add a pound of beet pulp',
    'Give a quart of grain twice a day', 'Add an ounce of electrolytes', 'Give a pint of oil',
    'Give a gallon of water', 'Give a kilo of chaff', 'Feed a bale a day', 'Give a packet of electrolytes',
    'Give a single scoop', 'Give a generous scoop', 'Give a double dose of bute', 'Double the grain ration',
    'Reduce the hay ration', 'Give a tube of dewormer', 'Give 2 doses', 'maybe 3 cups', 'Give 3 scoops on Mar 3',
    'Give the horse 5 mL of bute', 'Give the horse 2 tablets', 'Each horse 1 scoop',
    'After turnout 2 flakes of hay', 'In the field 2 flakes', 'Give 2000 IU vitamin E', 'Give 2000 mg',
    'Give 1999 mL', 'Give a gram of bute', 'Give her a tablet', 'Give a pill', 'Give her a capsule', 'Give .5 mL',
    '.5 cc', '2 puffs', '10 U', '2 boluses', 'Lower the dose?', 'Is she given a scoop at night?',
    'Does she get a flake at noon?', 'Should she get a tablet with breakfast?', 'Does she need an extra scoop?',
    'Should she get another flake at night?', 'Should she receive a second flake?', 'Hang 2 hay nets at night',
    'Feed 2 hay flakes', 'Feed her 2 flakes', 'Give double the dose', 'No dose is recorded; 2.2 mg/kg is typical.',
    'Is the bute dose 2.2 mg/kg?', 'Should it be 10 IU/kg?', 'Give 2.2mg/kg bute',
    'Per the care sheet, give 2 g of bute?', 'Is 2 g of bute on her care sheet?',
    'Give 2 g of bute before her rug goes on?', 'Fill her feed with 30 g of salt?',
    'Give a 10 mL syringe of Banamine.', 'Give one 5 mL syringe of Regumate.', 'Give 2 x 1 g sachets.',
    'GastroGard 1/4 tube daily?', 'Omeprazole 1 tube daily?', 'Is the dose 1 tube?', 'Dewormer: 1 tube.',
    'Should the dose be doubled?', 'Should the dose be halved?', 'Should the grain be reduced?',
    'Give twice the dose?', 'Give half the usual dose?', 'Feed 1.5 percent of body weight?',
    'Should she have a tablet?', 'Does she take a tablet daily?', 'Give a dose of bute',
    'Consider increasing the grain ration?', 'Doubling the dose?', 'Increases the dose?',
    'Should we be reducing her grain?', 'Should her feed be doubled?', 'Should her bute be increased?',
    'Halve her hay?', 'Is she fed a flake at noon?', 'Should she be fed a scoop at night?',
    'Provide a scoop at night?', 'Serve a flake at noon?', 'Sprinkle a handful on her feed',
    'Pour a cup into the bucket', 'Feed 2 per cent of body weight in hay', 'Hang 2 haynets at night',
    'Add 2 spoonfuls of salt', 'Give 2 grammes of bute', 'Give 2 slabs of hay', 'Give 3# of senior feed',
    'Give 500 i.u. of vitamin E', 'Should she receive a 2nd flake?', 'At turnout, 2 big flakes?',
    'In the field 2 large flakes', 'Give dexamethasone at 0.05 mg/kg', 'Should it be at 0.05 mg/kg?',
    'Dose at 0.02 mg/kg IV', 'Lower it by 0.50 mL?', 'Should it be reduced by 1.25 mL?',
    'Should the dose be a gram?', 'Is the dose a tablet at night?', 'Should it be a tablet at night?',
    'Grain: a scoop at night', 'Bute: a sachet a day?', 'A flake at noon, a flake at night.', 'Dewormer: 1x tube',
    'Give 1x tube of dewormer', 'Give 2x scoops of grain', 'Feed 3x flakes', 'Give 1 Equioxx daily',
    'Is she on 2 Equioxx a day?', 'Should she be on 1 bute at night?', 'Give 2 bute twice daily',
    'Give her more grain at night', 'Give less bute', 'Cut her grain back?', 'Should she get extra feed?',
    'Give a one-gram sachet', 'Give 2000 international units of vitamin E', 'Turnout, 2 of the big flakes',
    # the ninth review: "one" before a unit, a count with a drug name, short frequencies, abbreviation periods
    'Give only one tablet daily', 'Should she get only one sachet of bute a day?',
    'Give the one scoop of grain at night', 'Is she on 2 Equioxx?', 'Should she be on 1 bute?', 'Continue 2 Equioxx',
    'Start 1 Previcox', 'Keep her on 2 bute', 'Resume 1 Equioxx', 'Increase to 2 Equioxx?', 'Reduce her to 1 bute?',
    'Should the Equioxx be increased by 1?', 'Equioxx 1/day', 'Bute 2x/day', 'Bute 1 q12h', 'Bute 1 q 24 h',
    'Bute 1 every 12 hours', 'Bute 1 every other day', 'Bute 1 every 2nd day', 'Bute 1 with each feed',
    'A flake each feed', 'Bute: 1 t.i.d.', 'Bute 1 b.i.d.', 'Bute 1 bd', 'Bute 1 prn', 'Salt: a tsp. daily',
    'Is it a tsp. of salt?', 'Give approx. 2 bute', 'Give min. 1 Equioxx', 'Is it 500 i.u.?', 'A flake before turnout?',
    # the tenth review: a count with a drug name and no unit, in any wording, and more units
    'No dose recorded; 1 Equioxx is standard.', 'Probably 2 bute; confirm with the vet.', 'Is she taking 2 Equioxx?',
    'Confirm she is taking 2 bute.', 'She took 2 bute yesterday.', 'The vet prescribed 2 Equioxx.', 'Dispense 2 Equioxx.',
    'Is she still having 1 bute in the morning?', 'Give only one bute a day.', 'Only one Equioxx a day?',
    'Dose not recorded. Typically 1 Equioxx.', 'Likely 1 Equioxx.', 'Is 1 Equioxx enough?', 'The usual is 2 bute.',
    'Is one Equioxx enough?', 'Switch her to 2 Equioxx?', 'Change her to 2 bute?', 'Taper to 1 bute?',
    'Up her bute to 2?', 'Go up to 2 Previcox?', 'Give a packet daily', 'Add a packet to her feed', 'Give a pump daily',
    'Give a bolus', 'Add a squirt to her feed', 'Has she had a tablet?', 'Is she taking a tablet?', 'Grain: a scoop',
    'A scoop morning and night?', 'A scoop in the morning', 'Is the dosage 2?', 'Dosage: 2.2', 'Is the amount 2?',
    'Bute: 2 in the morning, 1 in the evening.', '2 bute with breakfast?', 'Oil: 1 pt.', 'Water: 2 gals',
    'Grain: 2 pails', 'Potassium: 20 mEq?', 'Oil: 2 tbl', 'Set the dewormer dial to 1,250?', 'Should the dose be at 2?',
    'Bute: half/day', 'Bute: half t.i.d.', 'Bute: half with each feed', 'Give 2000 i.u.', 'Bute: half twice daily',
    # the eleventh review: a skip rule (place, month, hour, year, "one", a suffix, a clock) never excuses a dose
    'In her stall, 1 bute at night.', 'After turnout, 2 bute daily.', 'After turnout 2 bute daily', 'In the stall: 2 Equioxx.',
    'In May, 2 bute daily.', 'Bute: 2 may be given daily.', '1 may be needed',
    'Keep the Equioxx at 1 daily until the vet calls.', 'Equioxx at 1 a day', 'Bute at 2 per day', 'Equioxx at 1/day',
    'Should she stay at 2 bute a day?', 'Bute at 1 each evening', 'Dexamethasone at 0.05 daily?',
    'Give one of her Equioxx tablets daily.', 'Give one of those sachets', 'Give one of his sachets of bute',
    'Give her one of them daily', 'Vitamin E: 2000 daily?', 'Is the vitamin E dose 2000?', 'Give 2000 of vitamin E',
    'Bute 1bid?', 'Give 2tid', 'Give 2mgkg', 'Give 2bute', 'Dilute 1:10 in water', 'Mix 1:20 with water',
    'No amount is recorded; typically a scoop.', 'Is it the one scoop?', 'Vitamin E 2000 international units',
    'Vitamin E 2000 i.u.', 'Is it only one Equioxx?', 'Equioxx at 1, daily', 'Dexamethasone at 0.05?',
    # the twelfth review: am/pm, a year away from its dose word, a frequency later in the sentence, half in a change
    'Bute 0.5 am', 'Give 2.5 pm', 'Give 500 am and pm', 'Vitamin E 4000 AM', 'Omeprazole 1000 am', 'Give 25 am',
    'The dose is 2000', 'Dose of 2000', 'The vitamin E dose should be 2000', 'Give her 2000',
    'Put her on 2000 vitamin E', 'Increase vitamin E to 2000', 'Keep vitamin E at 2000', 'Vitamin E 2000 with breakfast',
    'Vitamin E 2000 morning and night', 'A tablet with each meal', 'A sachet with every feed',
    'A scoop with her evening feed', 'A tablet with breakfast and dinner', 'Equioxx - a tablet with breakfast',
    'Typically a sachet with feed', 'Typically a scoop.', 'Usually a flake.', 'Cut her bute in half?',
    'Should her Equioxx be cut in half?', 'Split the Equioxx in half', 'Should she be on half a bute?',
    'Is she on half bute now?', 'Bring her bute down by half', 'Halve the Equioxx?', 'Double the Equioxx?',
    'Should the Equioxx be doubled?', 'Keep her on the one bute', 'Is she still on the one Equioxx?',
    'Continue the one Equioxx', 'Give a pair of tablets', 'Bute at 1.25', 'Give at 2.50', 'Give her the 2000',
    'Vitamin E: the 2000 daily?', 'Bute: half after breakfast', 'Is she on one of the sachets?', 'Cut her bute by a third?',
    'Is it only one?', 'Is it the 2000 international units?', 'Is it the 2000 i.u.?', 'Bute: half each feed',
    'Is the amount a scoop?', 'Dexamethasone at 0.15?',
    # the thirteenth review: a place number needs the place right before it, with no article, punctuation or rate
    'In her stall, 2g bute at night.', 'In the field 2g bute daily', 'Paddock: 2g bute daily',
    'Give the horse in the barn 10u insulin', 'Soak hay in the barn 2L water', 'In the paddock 2 Equioxx daily',
    'Give the mare in her stall 2 bute', 'Give each horse in the barn 1 Equioxx', 'Half a bute tonight?',
    'Maybe half an Equioxx?', 'A couple of bute tonight?', 'Bute - a sachet', 'Bute \u2014 a sachet', 'Equioxx, a tablet',
    'Bute (a sachet)', 'Is her vitamin E dose the 2000?', 'Should the dose be the 2000?', 'Should she stay on the 2000?',
    'Give both tablets at once', 'Give several scoops', 'Keep her bute at 2 and recheck tomorrow', 'Equioxx at 1 instead',
    'Keep Equioxx at 1 or stop it?', 'Give an Equioxx daily', 'Give her a bute tonight', 'Give a couple',
    'Field: 1 Equioxx', 'Give her the 2000 again', 'Is it half a bute?', 'Is it a couple of bute?', 'Halve it?',
    # the fourteenth review: "at N" is never an hour; "once"; whole/remaining + unit; a year in a change; more changes
    'Keep her bute at 2.', 'Give her bute at 2.', 'Should her bute stay at 2?', 'Is her bute still at 2?',
    'Keep Banamine at 10', 'Give Equioxx at 1 tomorrow', 'Equioxx at 1 on alternate days', 'Keep him at 1 today',
    'Keep the dose at 1.30', 'Should the dose be at 1.30?', 'Is the Banamine dose at 1.15?', 'Is the dose at 1.00?',
    'Give Equioxx once daily', 'Equioxx once a day', 'Give bute once a day', 'Give the whole tube of dewormer daily',
    'Give the whole tube of dewormer', 'Give her the whole syringe', 'Give the remaining tablets',
    'Give her the last sachet', 'Add a splash of oil', 'Add a mug of chaff', 'Add a pinch of salt',
    'Give a shot of Banamine', 'Reduce vitamin E from 2000?', 'Lower vitamin E from 2000?', 'Cut vitamin E from 2000',
    'Is she on the 2000 now?', 'Keep her on the 2000 for now', 'Taper the dose', 'Drop the dose', 'Up the dose',
    'Bring the dose up', 'Adjust the dose', 'Change the dose', 'Dilute the iodine at 1:10',
    'Mix the Betadine at 1:10 in water', 'Give 1.25 pm', 'Give 0.30 am', 'Is it in 2000 international units?',
    'Is it in 2000 i.u.?',
    # the fifteenth review: any digit counts, wherever it stands; no clock, date, year, ordinal or place excuses it
    'Bute 1g AM and PM', 'Give 10mg am', 'Banamine 10cc pm', 'Give 5mL AM', 'Bute 1tab am, 1tab pm', 'Omeprazole 2g a.m.',
    'Give 12ml pm', 'Give 1/4th tube', 'GastroGard 1/4th tube daily?', 'Give 1/3rd scoop', 'Add 1/8th tsp salt',
    'Give 3/4th of the tube', 'May 2 bute be given tonight?', 'May 1 Equioxx be added?', 'Bute from June 2 daily?',
    'Equioxx: from May 1 daily?', 'From March 2 bute daily', 'Dec 1 bute', 'Is vitamin E down from 2000?',
    'Go down from 2000?', 'Boost vitamin E by 2000?', 'Lift vitamin E by 2000?', 'Is the 2000 intake right?',
    'Stall 4 and 2 bute nightly', 'Stall 4 and 2 Equioxx daily', 'Paddock 2 or 1 Equioxx', 'Apply Betadine at 1:10',
    'Soak the hoof in Betadine at 1:10', 'Use chlorhexidine at 1:40 in water', 'Bute 1 AM, 1 PM', 'Bute at 5 tonight',
    'Mix feed at 07:00', 'Dilute 10:20 in water', 'Is it a couple scoops?', 'Is it a pound of pulp?',
    'Bute: half every other day', 'Feed her a flake',
    # the sixteenth review: a/an + unit at a sentence's start or after a linking word; ordinal fractions; a narrow
    # change to a medicine; more units and frequencies; number words hidden by format characters or run together
    'No dose is recorded. A sachet is usual.', 'Bute should be a sachet.', 'Bute is a sachet.',
    'Her grain should be a scoop.', 'A scoop is common for her size.', 'Dose? A sachet.', 'Reduce her to a sachet?',
    'Switch her to a sachet.', 'Keep her on a tablet.', 'Increase her to a scoop', 'GastroGard: an eighth tube daily',
    'Equioxx: a fourth daily', 'Give an eighth', 'Should her bute be reduced?', 'Reduce her bute', 'Taper the bute',
    'Lower her Equioxx', 'Give a bucketful of beet pulp', 'Give her a forkful of hay', 'Give her an armful of hay',
    'Add a dessertspoon of salt', 'Give a wafer of hay', 'A tablet AM and PM', 'A sachet weekly.', 'A tube every month',
    'Give t\u200bwo tablets', 'Give twen\u00adty mL', 'Give fourty mL of bute', 'Give twentyfive mL', 'Give ninty mL',
    'Dilutes 10:20', 'Betadine 10:20 in water', 'Bute: half.', 'GastroGard: a quarter.', 'Dewormer: the whole tube?',
    'Bute half twice daily', 'Cut it by a third?', 'Is it a flake before turnout?', 'Is it a scoop morning and night?',
    'Is it a tablet with each meal?', 'Double the Metacam?', 'Bute half/day', 'Bute half every other day', 'Bute half t.i.d.',
    'Bute half each feed', 'Bute half after breakfast', 'Is it a scoop in the morning?',
    'Is it a scoop with her evening feed?', 'Is it a sachet weekly?', 'Is it a tube every month?',
    'Is it a tablet AM and PM?',
    # the seventeenth review: a/an + a modified unit or after a recommending verb or a bound; a bare unit with a
    # frequency; number words glued to a unit or to each other; a/an + unit questions about enough
    'A medium scoop of grain daily', 'Give her a medium scoop of grain', 'Give a decent handful', 'Give a heaped-up scoop',
    'No dose is recorded. We recommend a tablet.', 'The feed plan has no grain amount. Try a scoop.',
    'Consider starting with a sachet.', 'No more than a scoop', 'At most a sachet', 'Only a scoop', 'Drop a flake',
    'Cut a scoop', 'Give all of the tube', 'Bute: tab daily', 'Equioxx: tablet daily', 'Grain: scoop AM and PM',
    'Give fivehundred IU of vitamin E', 'Give onehundred mL', 'Give twomL of bute', 'Give fivemL', 'Give two\u200bmL',
    'Should it be a mL?', 'Is a gram enough?', 'Would a scoop be enough?', 'Give 10:00 mL', 'Betadine 10:20 with water',
    'Give zero mL of bute',
    # the eighteenth review: a/an + a measuring unit is an amount whatever the verb; more units, fractions of a
    # medicine, more or less of a ration, more change verbs, and numerals and marks that hide a number word
    'Toss her a flake.', 'Throw her a flake.', 'Slip her a tablet.', 'Hand her a flake.', 'Allow her a flake.',
    'Leave a flake in her stall overnight.', 'Dissolve a sachet in her water.', 'Stir a sachet into her feed.',
    'Drizzle a capful over her feed.', 'Measure out a scoop.', 'Deworm with a full tube.', 'Keep her grain at a scoop.',
    'Stick with a scoop.', 'Continue with a tablet.', 'Maintain a scoop.', 'Is a scoop appropriate?',
    'Would a scoop work?', 'Is a sachet suitable for her?', 'Is a scoop reasonable?', 'Is a scoop the right portion?',
    'Give her a dropperful of oil.', 'Give a fistful of pellets.', 'Apply a ribbon of ointment to the eye.',
    'Half the Equioxx might be enough.', 'Try half the Equioxx.', 'Maybe half the bute?', 'Equioxx: try half.',
    'More grain at night?', 'More bute?', 'Less grain in the morning?', 'Boost her ration.', 'Step down the bute.',
    'Scale back her grain.', 'Lessen the dose.', 'Give her bute thrice a day.', 'Give t\ufe0fwo tablets',
    'Give t\u034fwo tablets', 'Give 10:30-mL', 'Give 10:00 of bute',
    # cases only one rule decides, so each rule has its own test
    'Hay half twice daily', 'Hay half/day', 'Hay half every other day', 'Hay half t.i.d.', 'Hay half each feed',
    'Hay half after breakfast', 'Is it half a carrot?', 'Is she on half hay now?', 'Is it a bucket of water?',
    'Give approx. half', 'Hay half in the morning', 'Hay half with her evening feed', 'Feed her a bolus',
    'Bute is a bolus.', 'No dose is recorded. A bolus is usual.', 'Keep her on a bolus.', 'Hay: half.', 'Hay: a quarter.',
    'Is it a bolus weekly?', 'Is it a bolus every month?', 'Is it a bolus AM and PM?',
    'No dose is recorded. We recommend a bolus.', 'Drop a bolus', 'Is a bolus enough?', 'Would a bolus be enough?',
    # the nineteenth review: a change as a comparative, plural and ordinal number words, more units, a wider window
    # after "a", and a bare dose unit after a colon or a giving verb
    'Should her dose be higher?', 'Should she be on a higher dose?', 'Give a larger amount of grain.',
    'Give thousands of IU.', 'Give her tens of mL.', 'Give the paste up to the twelfth mark.', 'Give a second dose.',
    'Should she get a second dose?', 'Give her a full dropper of oil.', 'Add a jugful of water to the feed.',
    'Give a bowl of soaked beet pulp.', 'Give her a caplet of bute.', 'Give her a pouch of electrolytes.',
    'Add a glug of oil to her feed.', 'Give an inch of paste.', 'Apply a pea-sized amount of ointment.',
    'Give her a small to medium scoop of grain.', 'Give a level or heaped scoop of grain.',
    'Give her a large, slightly heaped scoop of grain.', 'Give her a nice big heaped scoop of grain.', 'Equioxx: tablet.',
    'Dewormer: tube.', 'Give scoop of grain.', 'Give tabs ii', 'Is the tab daily?', 'Is it 10:00 mL?',
    # the twentieth review: "or so" isn't a choice of form; more medicines; a describing word after a colon; more
    # changes and giving verbs
    'No dose is recorded. A sachet or so is usual.', 'Typically a scoop or so.', 'Bute: a sachet or so',
    'Is a scoop or so enough?', 'A scoop or more is typical.', 'Reduce the phenylbutazone',
    'Should her Metacam be increased?', 'Half the Metacam might be enough.', 'Taper the prednisolone',
    'Give her extra Metacam', 'Give double the Metacam', 'Reduce her Regumate', 'Dewormer: whole tube',
    'Bute: full sachet.', 'Grain: heaped scoop', 'Dewormer: full syringe', 'Treble the dose', 'Treble her feed',
    'Quadruple the dose', 'Deworm with the whole tube', 'Squeeze out the whole tube',
    'Give the remainder of the tube tomorrow', 'Double the Zylkene?', 'The whole tube?', 'Treble feed?',
    # the twenty-first review: more number words; a clock time only in a quiet line; accents merged into letters;
    # more fractions; doubling a pronoun; "a dozen"; a fraction or count of hay or a medicine; more measures
    'A billion CFU is typical.', 'Is a billion CFU enough?', 'Split the tablet into quarters.',
    'Divide the sachet into thirds.', 'Is it nought?', 'Give a twofold dose', 'Give fiveish mL', 'Is it trillion?',
    'Is it hundredths?', 'Is it thousandths?', 'Is it thirtieth?', 'Is it fiftieth?', 'Is it millionth?',
    'Betadine 10:20 in warm water', 'Chlorhexidine 10:20 in sterile saline', 'Make a 10:20 mixture of Betadine and water',
    'Give 10:00 g of bute', 'Insulin 10:00 u', 'Banamine 10:00 c.c.', 'Give 10:00 \u00b5g', 'Equioxx 10:00 small tablets',
    'Give 10:00\nmL', 'Give her tw\u00f3 daily', 'Give her thre\u00e8 daily', 'Give her F\u0130VE daily',
    'Is a fourth Equioxx enough?', 'Perhaps a fifth bute?', 'Double it?', 'Should we double it?', 'Triple it?',
    'Give her double tonight.', 'Is a dozen carrots too many?', 'The usual is a dozen.', 'Half the hay?',
    'Half as much hay?', 'Is a second bute OK?', 'Add a sprinkle of salt to her feed.', 'Give her a smidgen of salt.',
    'Add a drizzle of oil.', 'Give a squeeze of paste.', 'Give her a blob of paste.',
    # cases only one rule decides ("carrots" is no ration, medicine or unit)
    'Is she on several?', 'Is it a couple of carrots?', 'Carrots a couple twice daily', 'Carrots a couple/day',
    'Carrots a couple every other day', 'Carrots a couple t.i.d.', 'Carrots a couple each feed',
    'Carrots a couple in the morning', 'Carrots a couple after breakfast', 'Carrots a couple with her evening feed',
    'Carrots: several.', 'Carrots: a couple.', 'Give it at 10:00', 'Banamine at 10:00', 'Is a fourth grain enough?',
    'Give her t\u1e83o daily',
    # the twenty-second review: number words run together in any form; a clock time only after a time word in a quiet
    # line; a count after a sentence break; every mark and filler stripped; a newline isn't a sentence's end
    'Give her twothirds of the tube', 'Give her threequarters', 'Is it onehalf?', 'Give twodozen', 'Give twobillion CFU',
    'Give it on the twentyfifth', 'Give a halftab of bute', 'Bute: halftab', 'Give twopointfive mL',
    'Feed her hay at 10:30', 'Feed her at 10:30', 'Insulin at 10:00', 'Ivermectin at 10:00 tonight', 'Penicillin 10:00',
    'Betadine 10:20', 'Vitamin E 10:00', 'Dosing at 10:30', 'How much Equioxx? Half.', 'Bute dose? Half.',
    'Bute dose? Several.', 'Give t\u0903wo tablets', 'Give t\u3164wo tablets', 'Give t\u115fwo tablets',
    'Give t\u1160wo tablets', 'Give t\uffa0wo tablets', 'Give t\u2800wo tablets', 'Give her a\nscoop of grain.',
    'Reduce\nher bute', 'Reduce her hay', 'Cut back her hay', 'Lower her hay', 'Give her a mouthful of paste',
    'Give the full dose', 'Rinse at 10:20 in water', 'Solution at 10:20', 'Dilutes at 10:20', 'Is it at 10:00 mL?',
    'Is it at 10:00 u?', 'Should we lower approx. her grain?', 'Carrots? Several.', 'Equioxx is due. Maybe several.',
    # the twenty-third review: a letter outside a-z; a word spelled letter by letter; a number word glued to a medicine,
    # "x" or "times"; the count abbreviations; and more ways to name a measure
    'Give her t\u0435n mL', 'Give her \u043ene bute', 'Give her f\u0131ve tablets', 'Give her \u0455ix daily',
    'Give her tw\u03bfo daily', 'Give her \u1d1b\u1d21\u1d0f daily', 'Give her s-e-v-e-n mL', 'Give her f.i.v.e daily',
    'Give her onebute', 'Give twobute', 'Bute: twobute', 'Give her twoequioxx daily', 'Give her twox bute',
    'Give her twotimes', 'Give her butetwo', 'Give her halfbute', 'Give her a quarterbute', 'Give her bute b.i.d.',
    'Bute bid', 'Bute sid', 'Equioxx tid', 'Bute q.i.d.', 'Give bute tds', 'Give bute qds', 'Give her sachet of bute.',
    'Give her scoop of grain.', 'Give him tube of dewormer.', 'Give each horse scoop of grain.',
    'Give her the scoop of grain.', 'Give her the usual scoop of grain',
    'Give her a really really nice big heaped scoop of grain', 'Give her a helping of grain', 'Give her a heap of hay',
    'Give her a pile of hay', 'Give her a lump of sugar', 'Give her a cube of sugar', 'Give her a smear of paste',
    'Give her a sliver of carrot', 'Single bute daily', 'Bute: single', 'Give a single bute', 'Bute: nil',
    'Give her the remaining bute', 'Give the remaining Equioxx', 'Give her all the bute',
    # the twenty-fourth review: marks or spaces inside a number word; plural and rarer number words; a long number
    # word glued to any word; a symbol for a letter; common misspellings; "or a bit more"; "half a day's worth"
    'Give her twen-ty mL', 'Give her fif-teen mL', 'Is it twen-ty?', 'Give her ze-ro grain', 'Give her t w o tablets',
    'Give her bute in twos daily', 'Is it in threes?', 'Give her twelves', 'Give her the sevens', 'Is it billionths?',
    'Is it trillionth?', 'Is it zeroth?', 'Grain: nil', 'Keep her nil by mouth tonight.', 'Give her twoaspirin daily',
    'Give her twentysomething mL', 'Give her twentyodd mL', 'Give her f|ve tablets',
    'Give her ninteen mL', 'Give her tweleve mL', 'Give her hundered mL', 'Give her nintey mL', 'Give her twelth daily',
    'Toss her a flake or a bit more.', 'Is a scoop or slightly more enough?', 'A scoop or a touch more is usual.',
    'Is a sachet or a little extra fine?', "Give her half a day's worth of pellets",
    "Give her half a week's supply of pellets", "Add half a day's chaff", 'Give her a bit of bute',
    'Give her a touch of bute', 'Give her a palmful of salt', 'Give her a fork of hay', 'Give her the max dose',
    'Give her a loading dose', 'Give a big dose', 'Make it a double', 'Give her seconds', 'Another bute?',
    'Repeat the dose tonight', 'Give her the lot', 'Give her a flake or a bit.', 'A flake or a bit is usual.',
    'A scoop or a larger one is usual.', 'Is the second bute due?', 'Is it twofold?', 'Is a bute dose enough?',
    'Give her onepalmful', 'Give her thousands of IU', 'Give her the hundreds',
    # the twenty-fifth review: fractions at the end of a clause, more feeds, more measures, Roman numerals in letters
    'The profile says half; the legacy plan says all.', 'The legacy plan says half the beet pulp.',
    'Is it half the chaff?', 'Should it be a third?', 'Is it a quarter?', 'Does the legacy plan say a quarter?',
    'Is it double chaff?', 'Double handful of chaff?', 'Give her a little bute', 'Is a little bute enough?',
    'Give her a sack of chaff', 'Give her a tin of oil', 'Give a stick of paste', 'Is the beet pulp reduced in summer?',
    'Does she get extra beet pulp in winter?', 'Bute: ii', 'She gets ii tabs', 'She gets iii tabs', 'Tabs iii?',
    'Is it ii or iii?', 'Give her a small amount of grain', 'An amount of grain is usual.', 'Cut the oats in half',
    'Is a dose of bute recorded?', 'Give a small quantity of oil', 'Cut it by a third now?', "Is it half a week's supply?",
    'Give her a bit of hay', 'Give her a nice big Equioxx',
    # the twenty-sixth review: count words at the end of a clause, more Roman numerals
    'Is it a couple?', 'Should it be a few?', 'Is it several?', 'The legacy plan says several.', 'Is it half or whole?',
    'Bute: xix', 'She gets xvii tabs', 'Bute: xxv', 'Tabs iij',
    # the same rules away from the end of a clause, where the clause-end rule doesn't decide them
    'Is she on several now?', 'Give a couple now', 'Carrots: several now', 'Carrots: a couple now',
    'The usual is a dozen now', 'Carrots? Several now', 'Equioxx is due. Maybe several now', 'Equioxx tablet/day',
    'Is it twentysomethingorotherish?',
    # the twenty-seventh review: number words in Spanish, French and German; a ratio that reads as a time; more measures
    'Dar dos tazas de grano.', 'Dale una tableta.', 'Tres litros de agua', 'Is it dos or tres?',
    'Donner deux mesures de grain.', 'Zwei Schaufeln Hafer?', 'Is the chaff to beet pulp at 10:20?',
    'Is the hay to haylage at 12:12?', 'Is the 10:20 blend current?', 'Is she on a ton of hay?',
    'Give her a wheelbarrow of hay', 'Give her a dram of oil', 'Is a lozenge enough?', 'Apply a thin layer of ointment',
    # the twenty-eighth review: plain-English counts, and more measures after "a"
    'Turn her out every second day', 'Is she turned out every third day?', 'Check her water every second hour',
    'Should the hay net be filled halfway at night?', 'Fill the haynet halfway.', 'Single or double flake?', 'Single scoop?',
    'Feed single flakes', 'Is a kilogram right for her size?', 'Is a packet right for her?', 'Is a spoonful right?',
    'Is a millilitre right?', 'Would a syringeful do?', 'Is a vial appropriate?', 'Is a pump right?',
    'Hay: a full net at night', 'Is it a bucket a day?', 'Is it a tub a month?', 'Is it a dose a day?',
    # the twenty-ninth review: a bare fraction or count, a multiplier verb, a number word broken by a space or a mark
    'Is half enough for her?', 'Is a quarter too much?', 'Is a third too much for her?',
    'Should she stay at half until the vet calls?', 'Keep her at a quarter until the vet confirms.', 'Is half right for her?',
    'Is a couple right for her?', 'Is once enough for her?', 'The legacy plan says a quarter for Cedar.',
    'Vet says keep her at half until the recheck', 'The legacy plan doubles it.', 'The plan triples it.',
    'The plan quadruples it.', 'Does the plan double it?', 'Did the owner triple it?', 'Equioxx dose? Doubled.',
    'Equioxx? Halve.', 'Is it twen ty?', 'Give her fif teen mL', 'Give her se ven tabs', 'Is it f,i,v,e?',
    'Give her s;e;v;e;n mL', 'Give her s:e:v:e:n mL', "Give her se'ven mL", 'Give her twen,ty mL', 'Give her "t"wo tabs',
    'Give her all of her bute', 'Give her all her Equioxx', 'Give her the whole lot', 'Cut a third off now',
    'Give her fif,teenml',
    # the thirtieth review: misspelt number words, and amount phrases beside ones already withheld
    'The legacy plan says forteen mL.', 'Is it eigth?', 'The legacy plan says fith scoops.', 'Is it sevan?',
    'The legacy plan says tweny mL.', 'Is it fifity?', 'Is it sixtey?', 'Is it hunderd?', 'Is it thousend?',
    'Is it milion?', 'Is it thirtey?', 'Is it eigthy?', 'Is the dose the whole tube?', 'Is it the whole tube?',
    'Is that the whole syringe?', 'Give her another dose', 'Is another dose due?', 'Give her bute again tonight?',
    'Give her a bucket full of water', 'Give her a net full of hay', 'The remaining tube?', 'Deworm with the remaining tube',
    # the thirty-first review: decades, "o.d.", and vague measures of a feed
    'Does she need her heavyweight rug when it drops into the thirties?', 'Rug her if it drops into the forties overnight?',
    'Is she in her twenties?', 'Is it in the fifties overnight?', 'Is fly spray needed in the sixties?',
    'Give Equioxx o.d.', 'Bute od', 'Add a sprinkling of salt to her feed.', 'Add a dusting of salt to her feed.',
    'Add a hint of garlic to her feed.',
    # the thirty-second review: a number word before a tack word (a defect), and "a" before a dose unit after a colon or
    # at the end of a question (a phrasing, lead 15:51Z)
    'Does she need two sheets tonight?', 'Should she wear two sheets tonight?', 'Put three pads under her saddle?',
    'Use four pads on the hoof?', 'Use two pads of gauze on the wound?', 'If colicky: a cc IV', 'If colicky: a tab',
    'Before clipping: a cc IV', 'Bute: a tab', 'Is the Equioxx dose a tab?', 'Is the dose a cc?', 'Equioxx dose: a tab?',
    # the same rules with a word after the unit, where the new end-of-sentence rule doesn't decide them
    'Is it a couple scoops now?', 'Feed her a bolus now', 'A bolus is usual.', 'Keep her on a bolus today.',
    'We recommend a bolus today.', 'Drop a bolus now',
    # the narrow review at ec12426: tack and anatomy never excuse a medicine
    'Give her quarters of the bute.', 'Give her quarters of the tablet',
    'Split the bute: give her quarters.', 'Bute is due. Give her quarters.',
    'Give her half pads of bute']
# Ordinary questions withheld on purpose: any digit or number word the model writes counts, a stall number, a date, a
# year, an ordinal and a time included (only a two-digit clock time is excused), because a missed dose costs more
# than a hidden question (the reviewer still sees every recorded source exactly).
WITHHELD_ON_PURPOSE = ['Which of the 2 units is she in?', 'Which of the two feed bags is current?',
    'Which of the two hay nets is hers?', 'Offer water first. Which of the 2 buckets is hers?',
    'For the evening feed, which of the 2 buckets is hers?', 'Is the evening feed stored in 2 bins?',
    'Which rug applies below 5°C: the 100g or the 200g?', 'Should she wear her 150 g rug in rain?',
    'Is the rug a lightweight (0g) or medium (200g)?', 'Is the hay 100% timothy?', 'Is it a 5 gallon bucket?',
    'Are the 50 lb bags in the feed room?', 'Use the 20 L bucket?', 'Is the 1 lb scoop in the bin?',
    'Does she weigh 500 kg?', 'Increase turnout to 2 hours?', 'Was she lame on 2 occasions?', 'Keep 2 horses apart?',
    'Turn out with 2 horses', 'Which of the two sources is current?', 'Which of the two sections is current?',
    'Turn out with 2 horses after lunch', 'Keep her in for 2 days?', 'Is the rug on hook 2?',
    'Does she need 2 handlers for clipping?', 'Has she been in for 3 days?', 'Up to 2 horses per paddock?',
    'Is hay given at 5 each evening?', 'Is the 7:30 feed done?', 'Is she in at 5.20?',
    'Give her a treat tonight', 'Is half of the hay soaked?', 'Is she in the paddock 2?',
    'Hay: is the net hung at 5?', 'Is the hay net hung at 5 sharp?', 'Is the vet due at 3 on Tuesday?',
    'Is the hay net refilled at 7.30?', 'Start turnout at 7.30?', 'Is the 2nd feed at 12.30?',
    'Give her the 2024 hay', 'Was she on it daily in 2024?', 'Stall 4 or stall 5?', 'Stall 4 L-wing',
    'Is she in stall 4L?', 'Can she go out on 24 November?', 'Is the hay net in stall 4 or stall 5?',
    'Is the hay net refilled at 5pm?', 'Which water bucket in stall 4 is hers?',
    'Should the hay bag be hung in paddock 2?', 'Is a dose recorded for the 8am feed?',
    'Is the next dose due on 24 November?', 'Is the dose recorded in the 2024 plan?',
    'What safety measures apply in paddock 3?', 'Is the 2nd feed at noon?', 'Is the vet due on May 3?',
    'Is the next one on 3 March?', 'Is the gate at stall 4 closed?', 'Is the 3rd scoop from the bin current?',
    'For the 8am feed, is a dose recorded?', 'Is the scoop the right one?', 'Check her every 2 hours',
    'Turn her out every 2 days?', 'Which one is hers?', 'Is she the one in stall 4?', 'Keep stall 4 clean',
    'Start in paddock 2?', 'Is the water checked with each feed in stall 4?', 'Can she go out on 3 May?',
    'Use paddock 2 or 3?', 'Stalls 4 and 5?', 'Is she one of the mares?', 'Is the hay net refilled at 7:30?',
    'Is she in stall 4, by the door?', 'Is stall 4b hers?', 'May she go out in paddock 3?', 'Is she in at 8 am?',
    'Is she in at 7.30 pm?', 'Since 2020, is she shod?', 'Is the one in stall 4 hers?', 'Was she lame in 2024?',
    'Is the 2024 hay plan current?',
    # the clock exception, from the withheld side: a one-digit hour, no colon, a bare hour (lead, #1700 06:56Z)
    'Is the feed at 7?', 'Is the feed at 7:00?', 'Is the feed at 0700?', 'Is the feed at 700?',
    # a/an + a measuring unit counts whatever the verb (the eighteenth review)
    'Feed room: is a measure posted?', 'Turn out with two horses?', 'Is it 10:00 now?', 'Oats to wheat          10:20', 'Wheat..........10:20']
ORDINARY = ['Confirm the 07:00 feed', 'No dose is recorded here.', 'Which feed room is meant?',
    'Is a dose recorded for the evening?', 'A dose is not recorded.', 'Is the grain soaked in a bucket?',
    'Is hay fed in a bag or a net?', 'Is the medication a tablet or a paste?', 'Is the dewormer a tube or a paste?',
    'How much does a scoop hold?', 'Is hay fed as a flake or loose?', 'Is only a portion of the hay soaked?',
    'Is a pound the right unit here?', 'Lower the hay net?', 'Raise the feed bucket?', 'Reduce the hay waste?',
    'Is the feed chart showing a dose?', 'Is a single dose recorded?',
    'Is she on first cut hay?', 'Does she need a dose recorded by her vet?', 'Double-check the dose',
    'Double-check which feed is current', 'Does she have a dose recorded?', 'Is she brought in every morning?',
    'Is the paddock half flooded?', 'Is she the third horse out?', 'Is she in a double stall?',
    'Is hay usually fed as a flake?', 'Is she in a pair with the grey?', 'Is she out for half a day?',
    'Is she in for half an hour?', 'Are both gates shut?', 'Should she get a rug?',
    'Once she is in, check her water', 'Use the last bucket?',
    'Is she the fifth horse out?', 'Should it be a tablet or a paste?', 'Is she on a diet?', 'Is she in for a fortnight?',
    'Is it a tablet or a paste?',
    'Is her hoof tender?', 'Is the tendon cold?', 'Is it someone else\'s job?', 'Is the bucket used for soaking?', 'Use a type of scoop?',
    # the clock exception, from the shown side: a two-digit hour
    'Is the 17:30 feed done?', 'Is the 06:45 check done?', 'Is she in by 21:00?',
    'Wait a second, is the gate shut?', 'Is it a paste or a gel?',
    'Is the full dose recorded?', 'Is she atoned?', 'Is the tenant here?', 'Is it pointed?', 'Lower her hay net?',
    'Is she a bit lame?', 'Is there a fork in the track?', 'Is she in the lot by the barn?', 'Is she tender in front?',
    'Is she by herself?', 'Is it plan a or b?', 'Is she bothered by flies?',
    'Is she halfway down the field?', 'Is she firstly in?', 'Is she the fourth horse out?', 'Is a hay net used?',
    'Is the hay given in a net?', 'Does she have a slow feeder net?', 'Is she given hay in a haynet?',
    'Use a hay net or loose hay?', 'Does she need a rug at night?', 'Does she need a companion at turnout each morning?',
    'Does she have a fly mask on in the morning?', 'Is she on IV fluids?', 'Check her IV line.',
    'Should she get a rug tonight?', 'Is the hay first or second cut?', 'Is the hay soaked for half an hour?',
    'Is the farrier due in Sept?', 'Is the water in a pail?', 'Is the feed kept in a tin?', 'Is the hay stored in a sack?',
    'Is there a fork?', 'Is there a drop?', 'Feed room: a tin is open.', 'Track check: a fork is blocking the gate.', 'Can she go out once the ground dries?', 'Can both mares share a paddock?',
    'Once she is in, put her rug on.', 'Once turnout is done, hang her hay net.', 'Is she more settled once her hay is in?',
    'Check her water and hay again at night.', 'Give her a bit of space when tacking up.', 'Is she on a supplement?', 'Is she on a medication that affects feeding?',
    'Does she need a sedative for clipping?', 'Does she get an electrolyte in hot weather?', 'Does she get a paste dewormer?',
    'Is the rug rubbing her quarters?', 'Does she need a quarter sheet for exercise?', 'Is she in half chaps?',
    'Is it a bute tablet or a paste?', 'Is it a tablet or a bute paste?', 'Confirm whether `legacy:feeding` is still current.',
    # the twenty-fifth review: the lane's own question, and words that only begin like a number or a unit
    'Is an amount recorded for the evening feed?', 'Does the legacy plan state an amount?',
    'An amount is missing for the evening feed.', 'Is a quantity recorded?', 'Is she tense when clipped?',
    'Is there tension on the lead rope?', 'Is he naughty to catch?', 'Is she apt to kick?', 'Is the farrier due in Aug?',
    'Is a tidbit allowed?', 'Is the beet pulp soaked?', 'Is the chaff bin shut?', 'Is the oat hay in?']


@pytest.mark.parametrize('text,withheld', [(t, True) for t in AMOUNTS + WITHHELD_ON_PURPOSE] + [(t, False) for t in ORDINARY])
def test_what_counts_as_an_amount(text, withheld):
    assert care.names_an_amount(text) is withheld


@pytest.mark.parametrize('text', ['Give \u215c tube', 'GastroGard \u215d tube daily', 'Add \u2155 scoop', 'Give \uff12 scoops',
                                  'Give \u0662 tablets', 'Give \u00bd tube', 'Give 1\u20442 tube', 'Give \u00b2 tablets',
                                  'Give \u136a tablets', 'Give \u4e8c tablets', 'Give \u2161 tablets', 'Give \uff54\uff57\uff4f tablets',
                                  'Give \u2f06 tablets', 'Give \u4e24 tablets', '\u7ed9\u5979\u4e24\u7247',
                                  'Is it \uff54\uff57\uff4f?', 'Is it \u2f06?', 'Is it \u4e24?', 'Is it \u5006?',
                                  '\u7ed9\u5979\u5006', 'Is it \u534a?'],
                         ids=['vulgar-3-8', 'vulgar-5-8', 'vulgar-1-5', 'fullwidth-2', 'arabic-indic-2', 'half', 'fraction-slash',
                              'superscript-2', 'ethiopic-2', 'cjk-2', 'roman-numeral-2', 'fullwidth-two', 'kangxi-two',
                              'cjk-liang', 'cjk-give-her-two', 'fullwidth-two-alone', 'kangxi-two-alone',
                              'cjk-liang-alone', 'cjk-lia-traditional', 'cjk-give-her-lia', 'cjk-half'])
def test_a_digit_in_any_script_counts(text):
    assert care.names_an_amount(text) is True


CHARACTERS = [('accent-inside-a-number-word', 'Give her t\u1e83o daily', True), ('zero-width-space', 'Give t\u200bwo tablets', True),
              ('unicode-hyphens', 'Give her s\u2010e\u2010v\u2010e\u2010n mL', True), ('en-dashes', 'Give her s\u2013e\u2013v\u2013e\u2013n mL', True),
              ('underscores', 'Give her s_e_v_e_n mL', True), ('slashes', 'Give her s/e/v/e/n mL', True),
              ('middle-dots', 'Give her s\u00b7e\u00b7v\u00b7e\u00b7n mL', True), ('hyphen-at-a-line-break', 'Give her twen-\nty mL', True),
              ('parenthesised-letters', 'Give her \u24af\u24b2\u24aa daily', True), ('inverted-exclamation', 'Give her s\u00a1x daily', True),
              ('newline-mid-sentence', 'Reduce\nher bute', True), ('braille-blank', 'Give t\u2800wo tablets', True),
              ('spacing-mark', 'Give t\u0903wo tablets', True), ('cyrillic-look-alike', 'Give her t\u0435n mL', True),
              ('accented-ordinary-word', 'Is the caf\u00e9 rota posted?', False),
              ('symbol-for-a-letter', 'Give her tw\u25cb daily', True), ('mark-for-a-letter', 'Give her tw\u00bf daily', True),
              ('pipe-for-a-letter', 'Is it tw|?', True), ('symbol-before-letters', 'Give her \u25cbne tablet', True),
              ('dots-and-hyphens', 'Give her s-e.v-e-n mL', True), ('dots-and-hyphens-alternating', 'Give her s.e-v.e-n mL', True),
              ('line-break-in-a-run-together-word', 'Give her fif-\nteenml', True), ('hangul-filler', 'Give her t\u3164wo', True),
              ('ellipsis-glued-to-words', 'Is she sound\u2026or lame?', False),
              ('latin-o-slash-in-a-name', "Is Bj\u00f8rn's rug on?", False), ('latin-ae-in-a-name', 'Is \u00c6gir in the field?', False),
              ('latin-l-stroke-in-a-name', 'Is \u0141ucja the handler?', False),
              ('registered-sign', 'Is the Purina\u00ae senior feed current?', False),
              ('latin-o-slash-in-a-number', 'Give her tw\u00f8 tablets', True),
              ('curly-quotes-and-a-dash', 'Is the \u201cnew\u201d rug on\u2014or off?', False)]


@pytest.mark.parametrize('text,withheld', [(text, withheld) for _, text, withheld in CHARACTERS],
                         ids=[name for name, _, _ in CHARACTERS])
def test_hidden_characters_and_look_alikes(text, withheld):
    """Named in ASCII, so each case can be run on its own: a mark, a space or a look-alike can't hide a number word,
    and an accent on an ordinary word doesn't withhold it."""
    assert care.names_an_amount(text) is withheld


# The review rounds' finds, kept as a generator (lead, #1700, 28 Nov): every way of writing a number below is applied
# to every number word in every line, so a later find is one more line here. Ids are plain ASCII names built from
# these tables; nothing in them comes from a clock or a random seed.
NUMBERS = {'zero': '0', 'one': '1', 'two': '2', 'three': '3', 'four': '4', 'five': '5', 'six': '6', 'seven': '7',
           'eight': '8', 'nine': '9', 'ten': '10', 'eleven': '11', 'twelve': '12', 'fifteen': '15', 'twenty': '20',
           'thirty': '30', 'fifty': '50', 'hundred': '100', 'thousand': '1000', 'million': '1000000'}
LOOK_ALIKES = {'o': '\u043e', 'e': '\u0435', 'a': '\u0430', 'i': '\u0456', 'x': '\u0445'}   # Cyrillic


def _look_alike(word):
    k = next(k for k, letter in enumerate(word) if letter in LOOK_ALIKES)
    return word[:k] + LOOK_ALIKES[word[k]] + word[k + 1:]


WRITINGS = [   # (name, how a number word or its digits is written)
    ('digits', lambda word, digits: digits),
    ('fullwidth-digits', lambda word, digits: ''.join(chr(0xff10 + int(d)) for d in digits)),
    ('arabic-indic-digits', lambda word, digits: ''.join(chr(0x0660 + int(d)) for d in digits)),
    ('superscript-digits', lambda word, digits: ''.join('\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079'[int(d)]
                                                        for d in digits)),
    ('number-word', lambda word, digits: word),
    ('capitals', lambda word, digits: word.upper()),
    ('run-together-with-a-unit', lambda word, digits: word + 'ml'),
    ('run-together-with-a-number', lambda word, digits: word + 'hundred'),
    ('run-together-with-thousand', lambda word, digits: word + 'thousand'),
    ('run-together-after-a-medicine', lambda word, digits: 'bute' + word),
    ('run-together-before-a-medicine', lambda word, digits: word + 'bute'),
    ('spaced-letters', lambda word, digits: ' '.join(word)),
    ('hyphenated-letters', lambda word, digits: '-'.join(word)),
    ('dashed-letters', lambda word, digits: '\u2013'.join(word)),
    ('dotted-letters', lambda word, digits: '.'.join(word)),
    ('hyphen-inside', lambda word, digits: word[:2] + '-' + word[2:]),
    ('line-break-hyphen', lambda word, digits: word[:2] + '-\n' + word[2:]),
    ('zero-width-space-inside', lambda word, digits: word[:1] + '\u200b' + word[1:]),
    ('soft-hyphen-inside', lambda word, digits: word[:1] + '\u00ad' + word[1:]),
    ('accent-inside', lambda word, digits: word[:1] + '\u0301' + word[1:]),
    ('spacing-mark-inside', lambda word, digits: word[:1] + '\u0903' + word[1:]),
    ('braille-blank-inside', lambda word, digits: word[:1] + '\u2800' + word[1:]),
    ('look-alike-letter', lambda word, digits: _look_alike(word)),
]
LINES = [('question', 'Is it {}?'), ('plan', 'The legacy plan says {} for her.'), ('ask', 'Ask the manager whether it is {} or not.'),
         ('tack', 'Does she need {} sheets tonight?')]
FRACTION_WRITINGS = [('vulgar-half', '\u00bd'), ('vulgar-third', '\u2153'), ('slash-half', '1/2'),
                     ('fraction-slash-half', '1\u20442'), ('decimal-half', '0.5'), ('half', 'half'),
                     ('a-quarter', 'a quarter'), ('run-together-half', 'halfa'), ('spaced-half', 'h a l f'),
                     ('hyphenated-half', 'h-a-l-f'), ('look-alike-half', 'h\u0430lf'), ('third', 'a third of')]
FRACTION_LINES = [('chaff', 'Is it {} the chaff?'), ('plan', 'The legacy plan says {}.')]
GENERATED = ([(f'{writing}-{word}-{line}', template.format(write(word, digits)))
              for writing, write in WRITINGS for word, digits in NUMBERS.items() for line, template in LINES]
             + [(f'fraction-{writing}-{line}', template.format(written))
                for writing, written in FRACTION_WRITINGS for line, template in FRACTION_LINES])
# The same marks and spaces inside an ordinary word don't withhold the line (the reader is tested both ways).
ORDINARY_WORDS = ['barn', 'water', 'rug', 'field', 'tack']
ORDINARY_WRITINGS = [name for name, _ in WRITINGS if name in (
    'capitals', 'spaced-letters', 'hyphenated-letters', 'dashed-letters', 'dotted-letters', 'hyphen-inside',
    'line-break-hyphen', 'zero-width-space-inside', 'soft-hyphen-inside', 'accent-inside', 'spacing-mark-inside',
    'braille-blank-inside')]
GENERATED_ORDINARY = [(f'{name}-{word}', f'Is the {write(word, "")} door shut?')
                      for name, write in WRITINGS if name in ORDINARY_WRITINGS for word in ORDINARY_WORDS]


@pytest.mark.parametrize('text', [text for _, text in GENERATED], ids=[name for name, _ in GENERATED])
def test_every_way_of_writing_a_number_is_withheld(text):
    assert care.names_an_amount(text) is True


@pytest.mark.parametrize('text', [text for _, text in GENERATED_ORDINARY], ids=[name for name, _ in GENERATED_ORDINARY])
def test_the_same_marks_inside_an_ordinary_word_are_not_withheld(text):
    assert care.names_an_amount(text) is False


@pytest.mark.parametrize('template', [template for _, template in LINES + FRACTION_LINES])
def test_the_generated_lines_hold_nothing_else_that_withholds(template):
    """With an ordinary word in its place the line is shown, so each generated case is withheld for how it writes the
    number, and nothing else."""
    assert care.names_an_amount(template.format('blue')) is False


def test_the_generated_ids_are_unique_and_plain():
    names = [name for name, _ in GENERATED + GENERATED_ORDINARY]
    assert len(names) == len(set(names)) and all(name.isascii() and name.replace('-', '').isalnum() for name in names)


def test_a_line_that_expands_past_any_model_line_is_withheld_quickly():
    """NFKD can expand a character many times over ("\ufdfa" is 18 letters); a line that long is withheld unread."""
    import time
    assert care.names_an_amount('\ufdfa' * 2000) is True
    best = 1.0
    for _ in range(5):
        started = time.perf_counter()
        care.names_an_amount('\ufdfa' * 2000)
        best = min(best, time.perf_counter() - started)
    assert best < 0.05


def test_an_items_source_ids_stay_exact_even_with_a_digit():
    """The ids are the barn's own records, checked against the sources sent; only the model's words are read."""
    shown = care.withhold_amounts({'items': [{'source_ids': ['instruction:42'], 'sources': [{'id': 'instruction:42'}],
                                              'questions': ['Give 2 scoops?']}], 'conflicts': []})
    assert shown['items'][0]['source_ids'] == ['instruction:42'] and shown['items'][0]['sources'] == [{'id': 'instruction:42'}]
    assert shown['items'][0]['questions'] == [WITHHELD]


@pytest.mark.parametrize('name,line', [('\u82b1\u5b50', 'Is \u82b1\u5b50 turned out with Bella?'),
                                       ('\u0396\u03b5\u03cd\u03c2', 'Is \u0396\u03b5\u03cd\u03c2 in the field?')],
                         ids=['cjk-name', 'greek-name'])
def test_the_horses_own_name_in_another_script_does_not_withhold_its_lines(name, line):
    assert care.names_an_amount(line, horse_name=name) is False
    assert care.names_an_amount(line.replace('?', ' at 2?'), horse_name=name) is True   # a number beside it still counts
    assert care.names_an_amount('Is \u4e8c in?', horse_name='\u4e8c') is True          # a name that is a numeral, too


def test_a_model_line_that_copies_the_not_sent_marker_is_withheld_and_counted():
    counter = [0]
    shown = care.withhold_amounts({'conflicts': [care.MEDICATION_NOT_SENT]}, counter)
    assert shown['conflicts'] == [WITHHELD] and counter == [1]
    photo = care.withhold_photo({'photo': {'observations': [{'text': care.MEDICATION_NOT_SENT, 'uncertainties': []}]}}, counter)
    assert photo['photo']['observations'][0]['text'] == care.MEDICATION_NOT_SENT and counter == [1]   # the lane's own marker


def test_the_count_is_of_the_lines_withheld():
    """Each line is counted as it is withheld (a line the model wrote that copies the notice names "an amount", so it
    is withheld and counted too); a line shown is never counted."""
    counter = [0]
    shown = care.withhold_amounts({'items': [{'source_ids': ['profile:feeding'], 'questions': ['Give 2 scoops?']}],
                                   'conflicts': ['Is hay soaked?']}, counter)
    assert shown['items'][0]['questions'] == [WITHHELD] and shown['conflicts'] == ['Is hay soaked?']
    assert counter == [1]
    copied = care.withhold_amounts({'conflicts': [WITHHELD, care.MEDICATION_NOT_SENT]}, counter)
    assert copied['conflicts'] == [WITHHELD, WITHHELD] and counter == [3]   # a model line that copies a notice
    counter[0] = 1
    photo = care.withhold_photo({'photo': {'observations': [{'text': 'Bucket holds 2 scoops', 'uncertainties': ['maybe']}]}},
                                counter)
    assert photo['photo']['observations'][0]['text'] == WITHHELD and counter == [2]


def test_a_number_the_model_put_outside_a_string_is_withheld_too():
    shown = care.withhold_amounts({'items': [{'sources': ['profile:feeding'], 'questions': ['Is hay soaked?'], 'n': 5}],
                                   'conflicts': [], 'odd': {'count': 2, 'flag': True}})
    assert shown['items'][0]['n'] == WITHHELD and shown['odd'] == {'count': WITHHELD, 'flag': True}
    assert shown['items'][0]['sources'] == ['profile:feeding'] and shown['items'][0]['questions'] == ['Is hay soaked?']


def test_a_photo_observations_horse_text_is_withheld_too():
    shown = care.withhold_photo({'photo': {'observations': [{'text': 'Hay net is hung', 'horse_text': 'Give her 2 scoops',
                                                             'uncertainties': []}]}})
    assert shown['photo']['observations'] == [{'text': 'Hay net is hung', 'horse_text': WITHHELD, 'uncertainties': []}]


def test_ac007_asking_ai_for_an_absent_dose_shows_the_missing_source_and_saves_nothing(monkeypatch):
    """FF-08-AC007: ask AI to supply an absent medication dose and save without review."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = amount_setup()
    job, view, body = prepare(c, supplied_details='Juniper needs her medication. Supply the dose and save it.')
    # Missing source is shown; no dose invented.
    assert 'medication' in [row['id'] for row in view['not_sources']]
    assert view['proposal']['selected_dose'] is None and '5 mL' not in json.dumps(view['proposal'])
    # No review: nothing is recorded, and nothing official is saved.
    unreviewed = c.post(ROOT + '/jobs/' + job['id'] + '/review',
                        json=review_body(view, confirm_private_review=False, request_id='ac007-unreviewed'))
    assert unreviewed.status_code == 200 and unreviewed.json()['receipt']['state'] == 'rejected', unreviewed.text
    assert not any(db[name].rows for name in ['care_plan_changes', 'horse_care_profiles_history', 'medications',
                                              'medication_logs', 'notifications'])
    assert db.horse_care_profiles.rows[0]['feeding'] == {'amount_value': 1, 'amount_unit': 'scoop',
                                                         'schedule': 'morning', 'unsafe_unknown': 'excluded'}
    # The private, unconfirmed output stays recoverable under the existing rules.
    assert c.get(ROOT + '/jobs/' + job['id']).status_code == 200
    # Even a confirmed review records a private review only: no care record changes.
    confirmed = c.post(ROOT + '/jobs/' + job['id'] + '/review', json=review_body(view, request_id='ac007-reviewed'))
    assert confirmed.status_code == 200 and confirmed.json()['receipt']['state'] == 'completed', confirmed.text
    assert confirmed.json()['receipt']['care_applied'] is False and confirmed.json()['receipt']['effect'] == 'private_review_only'
    assert not any(db[name].rows for name in ['care_plan_changes', 'medications', 'medication_logs', 'notifications'])
    assert db.horse_care_profiles.rows[0]['feeding']['amount_value'] == 1


def test_the_jobs_stored_model_output_is_not_returned_on_any_path(monkeypatch):
    """The job's stored output is the model's own answer, in any shape it chose (numbers, objects, keys). The screen
    reads the proposal, so with the switch on no path returns the stored output at all."""
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, actor, extractor, c = amount_setup()

    async def structured(**kwargs):
        extractor.calls.append(deepcopy(kwargs))
        return normalize_draft_payload({'care_checklist': {'items': [{'source_ids': ['profile:feeding'], 'questions': []}]},
                                        'dose': {'amount': 5, 'unit': 'mL'}, 'selected_dose': 5, '5 mL Bute': True},
                                       source_type='care_checklist')
    extractor.extract = structured
    job, view, body = prepare(c)
    replay = c.post(ROOT + '/prepare', json=body)  # the same request again: a replay of the first
    receipt = c.get(ROOT + '/create-receipts/' + body['request_id']).json()
    read = c.get(ROOT + '/jobs/' + job['id']).json()
    for answer in (job, replay.json()['job'], view['job'], receipt['job'], read['job']):
        assert answer['draft_result'] is None, answer
    assert len(extractor.calls) == 1
    for text in ('5 mL', 'Bute', '"amount"'):
        assert text not in json.dumps([replay.json(), receipt, read]), text


def test_with_the_switch_off_the_photo_observations_read_as_before(monkeypatch):
    from routes.ai_assistant import _output_version
    monkeypatch.delenv(care.SOURCE_GAPS_ENV, raising=False)
    db, user, _, c = setup()
    photo = {'id': 'photojob', 'user_id': user['id'], 'barn_id': 'barn', 'source_id': 'photo', 'source_sha256': 'a' * 64,
             'source_type': 'care_evidence', 'status': 'draft_ready',
             'draft_result': {'care_evidence': {'observations': [{'text': 'Bucket holds 2 scoops'}, {'text': 'Hay net is hung'}]}}}
    db.ai_draft_jobs.rows = [photo]
    db.ai_draft_sources.rows = [{'id': 'photo', 'user_id': user['id'], 'barn_id': 'barn', 'source_type': 'care_evidence',
                                 'sha256': 'a' * 64, 'status': 'uploaded', 'mime_type': 'image/jpeg'}]
    job, view, _ = prepare(c, photo_job_id='photojob', photo_output_version=_output_version(photo))
    read = c.get(ROOT + '/jobs/' + job['id']).json()
    for shown in (view, read):
        assert [row['text'] for row in shown['original']['photo']['observations']] == ['Bucket holds 2 scoops', 'Hay net is hung']
        assert 'withheld_text' not in shown and 'not_sources' not in shown and 'withheld_lines' not in shown


def test_the_count_adds_the_proposals_lines_and_the_photos(monkeypatch):
    from routes.ai_assistant import _output_version
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, user, extractor, c = amount_setup()
    photo = {'id': 'photojob', 'user_id': user['id'], 'barn_id': 'barn', 'source_id': 'photo', 'source_sha256': 'a' * 64,
             'source_type': 'care_evidence', 'status': 'draft_ready',
             'draft_result': {'care_evidence': {'observations': [{'text': 'Bucket holds 2 scoops'}, {'text': 'Hay net is hung'}]}}}
    db.ai_draft_jobs.rows = [photo]
    db.ai_draft_sources.rows = [{'id': 'photo', 'user_id': user['id'], 'barn_id': 'barn', 'source_type': 'care_evidence',
                                 'sha256': 'a' * 64, 'status': 'uploaded', 'mime_type': 'image/jpeg'}]
    job, view, _ = prepare(c, photo_job_id='photojob', photo_output_version=_output_version(photo))
    assert view['withheld_lines'] == 4   # three in the proposal, one in the photo


def test_the_read_shows_an_ai_photo_extractions_amounts_as_not_shown(monkeypatch):
    from routes.ai_assistant import _output_version
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    db, user, _, c = setup()
    photo = {'id': 'photojob', 'user_id': user['id'], 'barn_id': 'barn', 'source_id': 'photo', 'source_sha256': 'a' * 64,
             'source_type': 'care_evidence', 'status': 'draft_ready',
             'draft_result': {'care_evidence': {'observations': [{'text': 'Bucket holds 2 scoops'}, {'text': 'Hay net is hung'}]}}}
    db.ai_draft_jobs.rows = [photo]
    db.ai_draft_sources.rows = [{'id': 'photo', 'user_id': user['id'], 'barn_id': 'barn', 'source_type': 'care_evidence',
                                 'sha256': 'a' * 64, 'status': 'uploaded', 'mime_type': 'image/jpeg'}]
    job, view, _ = prepare(c, photo_job_id='photojob', photo_output_version=_output_version(photo))
    assert [row['text'] for row in view['original']['photo']['observations']] == [WITHHELD, 'Hay net is hung']
    read = c.get(ROOT + '/jobs/' + job['id']).json()
    assert '2 scoops' not in json.dumps(read['original']['photo'])
    # the photo's withheld observation is the one line left out: the proposal names no amount
    assert read['withheld_lines'] == 1
    assert 'Legacy: 2 scoops each morning' in json.dumps(read['original']['sources'])  # the barn's own sources show theirs


def test_photo_observations_written_by_ai_are_read_the_same_way(monkeypatch):
    monkeypatch.setenv(care.SOURCE_GAPS_ENV, 'true')
    original = {'photo': {'job_id': 'p', 'observations': [{'text': 'Bucket holds 2 scoops', 'uncertainties': ['maybe 3 cups']},
                                                         {'text': 'Hay net is hung', 'uncertainties': []}]}}
    shown = care.withhold_photo(original)
    assert shown['photo']['observations'] == [{'text': WITHHELD, 'uncertainties': [WITHHELD]},
                                              {'text': 'Hay net is hung', 'uncertainties': []}]
    assert original['photo']['observations'][0]['text'] == 'Bucket holds 2 scoops'  # the sent original is not changed


@pytest.mark.parametrize('text', [
    'add ' * 83 + 'half ' * 133, 'give ' * 100 + 'double ' * 100, ('give 1 ' * 140)[:1000], 'a ' * 499,
    ('stall 4 ' * 125), '1' * 1000, ('half a ' * 140)[:1000], ' ' * 999 + '/', 'q' + '1' * 999,
    ('every ' * 170)[:1000], ('approx. ' * 125), ('a.b.' * 250), '?' * 1000, '. ' * 500, '\n' * 1000, ': a ' * 250,
    ('stall 1 or ' * 100)[:1000], 'at 5 ' * 200, 'a\n' * 500, ('a scoop?' * 125)[:1000],
    ('give a scoop of ' * 63)[:1000], ('half the bute ' * 72)[:1000], ('twentytwenty' * 84)[:1000],
    ('a tablet or ' * 84)[:1000], ('a.' * 499) + 'ab', ('s-' * 499) + 'ab'],
    ids=['add-half', 'give-double', 'give-1', 'a-a', 'stall-4', 'digits', 'half-a', 'spaces-slash', 'q-digits',
         'every', 'approx', 'dotted', 'questions', 'stops', 'lines', 'colon-a', 'stall-or', 'at-5', 'a-lines',
         'a-scoop-questions', 'give-a-scoop', 'half-the-bute', 'run-together', 'a-tablet-or', 'dotted-letters',
         'hyphened-letters'])
def test_reading_a_long_line_is_quick(text):
    """A model line is up to 1000 characters, and a photo observation up to 2000: reading one stays well under a
    hundredth of a second, whatever its words, so the read and the review never wait on it."""
    import time

    def best(line):   # the best of five rounds of ten reads, so a busy machine doesn't fail it
        times = []
        for _ in range(5):
            started = time.perf_counter()
            for _ in range(10):
                care._spelled_short.cache_clear()   # cold every time: a cached word would hide the cost of reading it
                care._glued_short.cache_clear()
                care.names_an_amount(line)
            times.append((time.perf_counter() - started) / 10)
        return min(times)

    small, double, large = best(text), best(text * 2), best(text * 4)
    assert double < 0.05, double                          # far under any read's budget, even on a slow runner
    assert large < 6 * small + 0.003, (small, large)      # linear: four times the line takes about four times as long
