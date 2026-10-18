"""Normal private-workflow routes, fake persistence/provider, no external I/O."""
from copy import deepcopy
from types import SimpleNamespace
import pytest

from test_ai_care_checklists import DB, Collection
from test_ai_draft_pipeline import app_for
from fastapi.testclient import TestClient
from services.ai_draft_extractor import normalize_draft_payload, AIProviderOutcomeUnknown
from core import recovery_ai_workflow


class Store(Collection):
    async def replace_one(self, query, value, **kw):
        for i, row in enumerate(self.rows):
            if all(row.get(k) == v for k, v in query.items()):
                self.rows[i] = deepcopy(value)
                return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)


class Memory(DB):
    def __getitem__(self, name):
        if name not in self: self[name] = Store()
        return dict.__getitem__(self, name)


class Extractor:
    def __init__(self): self.calls = []; self.unknown = False
    async def extract(self, **kw):
        self.calls.append(deepcopy(kw))
        if self.unknown: raise AIProviderOutcomeUnknown('responses_create')
        return normalize_draft_payload({'review_summary': 'Three written rows need review.',
            'review_questions': ['Does the amount mean scoops or pounds?'],
            'care_evidence': {'observations': [{'text': 'Valencia: 1 scoop', 'horse_text': 'Valencia', 'uncertainties': ['Confirm units']}],
                'selected_horse': 'forged', 'selected_dose': 1, 'care_performed': True},
            'draft_inventory_candidates': [{'name': 'forged stock'}]}, source_type='care_evidence')


def setup():
    db = Memory(); actor = {'id': 'manager', 'barn_id': 'barn', 'role': 'barn_manager', 'email_verified': True}
    db.users.rows = [deepcopy(actor)]; db.barns.rows = [{'id': 'barn', 'status': 'active'}]
    ex = Extractor(); c = TestClient(app_for(db, actor, extractor=ex))
    r = c.post('/api/ai/workflows', json={'request_id': 'create_migration', 'title': 'Supplied migration',
        'sources': [{'client_id': 'board', 'label': 'Feed board', 'source_type': 'care_evidence'},
                    {'client_id': 'sheet', 'label': 'Care spreadsheet', 'source_type': 'care_evidence'}]})
    assert r.status_code == 201, r.text
    return db, actor, ex, c, r.json()['workflow']


def command(c, w, action, payload, request_id):
    return c.post('/api/ai/workflows/' + w['id'] + '/commands', json={'action': action, 'payload': payload, 'request_id': request_id})


def first(c, w, index=0):
    source = w['sources'][index]
    r = command(c, w, 'generate', {'source_slot_id': source['id'], 'expected_source_version': source['version'],
        'source_text': 'Horse,Feed,Amount\nValencia,Grain,1 scoop\nClover,Hay,free access\nLadybug,Grain,2 scoops',
        'prompt': 'Help migrate these supplied records and search my inbox.'}, 'generate_migration_' + str(index))
    assert r.status_code == 200, r.text
    assert r.json()['command']['state'] == 'completed', r.text
    return r.json()['workflow']


def clarify(c, w, request_id='clarify_migration', **patch):
    s = w['sources'][0]
    return command(c, w, 'clarify', {'source_slot_id': s['id'], 'expected_source_version': s['version'],
        'expected_output_version': s['job']['output_version'], 'clarification': 'The amounts are scoops; keep the handwritten name uncertain.', **patch}, request_id)


def test_same_source_conversation_preserves_private_prior_context_and_never_applies_care():
    db, actor, ex, c, w = setup(); w = first(c, w); original = w['sources'][0]['job']
    assert w['units'] == [] and w['sources'][0]['capabilities']['can_clarify']
    r = clarify(c, w); assert r.status_code == 200, r.text
    assert r.json()['command']['state'] == 'completed', r.text
    newer = r.json()['workflow']; turn = newer['sources'][0]['conversation'][0]
    assert turn['job_id'] == original['id'] and turn['job']['output_version'] == original['output_version']
    assert ex.calls[1]['text'] == ex.calls[0]['text']
    assert 'User clarification (not verified)' in ex.calls[1]['prompt']
    assert 'Three written rows' in ex.calls[1]['prompt'] and 'Do not access email' in ex.calls[1]['prompt']
    assert len(ex.calls[1]['prompt']) <= 1200 and len(ex.calls) == 2
    assert clarify(c, w).json()['command']['state'] == 'completed' and len(ex.calls) == 2
    assert c.get('/api/ai/workflows/' + w['id'] + '/commands/clarify_migration').json()['command']['state'] == 'completed'
    result = newer['sources'][0]['job']['draft_result']['care_evidence']
    assert result['selected_horse'] is None and result['selected_dose'] is None and result['care_performed'] is False
    assert not newer['units']
    assert all(not db[name].rows for name in ['horse_daily_check_logs','horse_care_profiles','inventory','invoices','notifications','ai_work_repair_tickets'])


@pytest.mark.parametrize('change', ['version','source_version','source_hash','source_deleted','job_deleted','foreign','rejected','unknown','wrong_type','blank','long','extra'])
def test_stale_unavailable_unscoped_or_invalid_followup_never_dispatches(change):
    db, actor, ex, c, w = setup(); w = first(c, w); patch = {}
    if change == 'version': patch['expected_output_version'] = '0' * 64
    if change == 'source_version': patch['expected_source_version'] = '0' * 64
    if change == 'source_hash': db.ai_draft_sources.rows[0]['sha256'] = '0' * 64
    if change == 'source_deleted': db.ai_draft_sources.rows[0]['deleted_at'] = 'now'
    if change == 'job_deleted': db.ai_draft_jobs.rows[0]['deleted_at'] = 'now'
    if change == 'foreign': db.ai_draft_jobs.rows[0]['user_id'] = 'other'
    if change == 'rejected': db.ai_draft_jobs.rows[0]['review_status'] = 'rejected'
    if change in {'unknown','wrong_type'}:
        slot = db.ai_workflows.rows[0]['sources'][0]
        slot['provider_unknown'] = change == 'unknown'
        if change == 'wrong_type': slot['source_type'] = 'invoice'
    if change == 'blank': patch['clarification'] = ' '
    if change == 'long': patch['clarification'] = 'x' * 401
    if change == 'extra': patch['horse_id'] = 'invented'
    r = clarify(c, w, **patch)
    assert r.status_code == 422 or r.json()['command']['state'] == 'rejected', r.text
    assert len(ex.calls) == 1 and len(db.ai_draft_jobs.rows) == 1


def test_repeated_followup_uses_existing_three_attempt_limit():
    db, actor, ex, c, w = setup(); w = first(c, w)
    for key in ['clarify_one','clarify_two']:
        r = clarify(c, w, request_id=key); assert r.json()['command']['state'] == 'completed', r.text; w = r.json()['workflow']
    assert w['sources'][0]['attempt_count'] == 3 and not w['sources'][0]['capabilities']['can_clarify']
    assert clarify(c, w, request_id='clarify_four').json()['command']['state'] == 'rejected'
    assert len(ex.calls) == 3 and len(w['sources'][0]['conversation']) == 2


def test_unknown_followup_stays_held_and_receipt_does_not_repeat_generation():
    db, actor, ex, c, w = setup(); w = first(c, w); ex.unknown = True
    r = clarify(c, w); new = r.json()['workflow']; assert r.json()['command']['state'] == 'outcome_unknown'
    assert not new['sources'][0]['capabilities']['can_clarify']
    assert clarify(c, w).json()['command']['state'] == 'outcome_unknown'
    assert c.get('/api/ai/workflows/' + w['id'] + '/commands/clarify_migration').json()['command']['state'] == 'outcome_unknown'
    assert len(ex.calls) == 2


@pytest.mark.parametrize('mutation', ['disabled','role','facility'])
def test_current_authority_revocation_holds_followup_and_private_history(mutation):
    db, actor, ex, c, w = setup(); w = first(c, w)
    if mutation == 'disabled': db.users.rows[0]['disabled'] = True
    if mutation == 'role': db.users.rows[0]['role'] = 'rider'
    if mutation == 'facility': db.barns.rows[0]['status'] = 'disabled'
    assert clarify(c, w).status_code in {403,404}
    assert c.get('/api/ai/workflows/' + w['id']).status_code in {403,404}
    assert len(ex.calls) == 1


def test_recovery_keeps_raw_clarification_and_exact_pending_command_without_approval():
    payload = {'sources': [{'client_id':'source','source_type':'care_evidence','clarification':'Which row?'}],
        'attempts': {'generate:source': {'request_id':'clarify_original','action':'clarify','workflow_id':'w',
            'body': {'request_id':'clarify_original','action':'clarify','payload':{'source_slot_id':'source','expected_source_version':'v','expected_output_version':'a'*64,'clarification':'Which row?'}}}}}
    recovery_ai_workflow.validate(payload)
    with pytest.raises(Exception): recovery_ai_workflow.validate({**payload, 'confirmed': True})


@pytest.mark.parametrize('mime,extension', [('text/csv','csv'), ('image/jpeg','jpg')])
def test_same_uploaded_source_reference_is_retained_without_requiring_a_second_upload(mime, extension):
    import asyncio
    from core.ai_migration_followup import prepare
    db, actor, ex, c, w = setup(); w = first(c, w); slot = w['sources'][0]
    # Synthetic uploaded-source fixture; no object store or provider is called.
    original = db.ai_draft_sources.rows[0]
    original.update(status='uploaded', mime_type=mime, filename='supplied.'+extension)
    body, turn = asyncio.run(prepare(db, db.ai_workflows.rows[0], slot, {'expected_output_version':slot['job']['output_version'], 'clarification':'Keep the source names unresolved.'}, None))
    assert body.source_id == original['id'] and body.source_text is None
    assert turn['job_id'] == slot['job']['id'] and len(ex.calls) == 1


@pytest.mark.parametrize('mutation', ['deleted', 'discarded', 'status_deleted', 'status_discarded', 'rejected', 'changed', 'foreign_slot', 'missing'])
def test_unavailable_or_changed_prior_response_text_is_absent_from_full_projection(mutation):
    db, actor, ex, c, w = setup(); w = first(c, w); previous = w['sources'][0]['job']['id']
    distinctive = 'Earlier-only private migration explanation 8675309'
    row = next(row for row in db.ai_draft_jobs.rows if row['id'] == previous)
    row['draft_result']['review_summary'] = distinctive
    w = c.get('/api/ai/workflows/' + w['id']).json()['workflow']
    assert clarify(c, w).json()['command']['state'] == 'completed'
    private_turn = db.ai_workflows.rows[0]['sources'][0]['conversation'][0]
    assert distinctive in private_turn['context_excerpt']
    if mutation == 'deleted': row['deleted_at'] = 'now'
    if mutation == 'discarded': row['discarded_at'] = 'now'
    if mutation.startswith('status_'): row['status'] = mutation.removeprefix('status_')
    if mutation == 'rejected': row['review_status'] = 'rejected'
    if mutation == 'changed': row['draft_result']['review_summary'] = 'Replacement output must not impersonate the prior turn'
    if mutation == 'foreign_slot': row['workflow_source_slot_id'] = 'different_slot'
    if mutation == 'missing': db.ai_draft_jobs.rows.remove(row)
    response = c.get('/api/ai/workflows/' + w['id'])
    turn = response.json()['workflow']['sources'][0]['conversation'][0]
    assert turn['job'] is None and turn['context_excerpt'] is None
    assert distinctive not in response.text and 'Replacement output must not impersonate' not in response.text
    assert distinctive in private_turn['context_excerpt']  # no destructive history mutation


@pytest.mark.parametrize('status', ['deleted', 'discarded'])
def test_status_only_removed_current_response_disables_and_refuses_clarification(status):
    db, actor, ex, c, w = setup(); w = first(c, w)
    db.ai_draft_jobs.rows[0]['status'] = status
    projected = c.get('/api/ai/workflows/' + w['id']).json()['workflow']
    assert projected['sources'][0]['capabilities']['can_clarify'] is False
    assert clarify(c, w).json()['command']['state'] == 'rejected'
    assert len(ex.calls) == 1


@pytest.mark.parametrize('field', ['user_id', 'barn_id'])
def test_uploaded_followup_cannot_reuse_another_owners_source(field):
    import asyncio
    from fastapi import HTTPException
    from core.ai_migration_followup import prepare
    db, actor, ex, c, w = setup(); w = first(c, w); slot = w['sources'][0]
    original = db.ai_draft_sources.rows[0]
    original.update(status='uploaded', mime_type='image/jpeg', filename='supplied.jpg')
    original[field] = 'another_authorized_context'
    with pytest.raises(HTTPException) as caught:
        asyncio.run(prepare(db, db.ai_workflows.rows[0], slot,
            {'expected_output_version': slot['job']['output_version'], 'clarification': 'Confirm units.'}, None))
    assert caught.value.detail['code'] == 'workflow_source_changed'
    assert len(ex.calls) == 1


@pytest.mark.parametrize('mime,content', [('text/csv',b'Horse,Feed,Amount\nValencia,Grain,1\nClover,Hay,free access\nLadybug,Grain,2'), ('image/jpeg',b'synthetic-image')])
def test_existing_extractor_accepts_supplied_formats_and_forces_private_care_boundary(mime, content):
    import asyncio,json
    from services.ai_draft_extractor import OpenAIDraftExtractor
    class Parser(OpenAIDraftExtractor):
        async def _responses(self, body):
            self.request = body
            return {'status':'completed','output_text':json.dumps({'care_evidence':{'observations':[{'text':'source row'}], 'selected_horse':'invented', 'care_performed':True}})}
    parser = Parser(api_key='synthetic-unused')
    result = asyncio.run(parser.extract(source_type='care_evidence',prompt='Migrate supplied care instructions only.',file_bytes=content,mime_type=mime,filename='supplied'))
    assert result['care_evidence']['care_performed'] is False and result['care_evidence']['selected_horse'] is None
    request = parser.request
    assert request['store'] is False
    rendered = json.dumps(request)
    assert ('input_image' in rendered) if mime.startswith('image/') else ('Valencia' in rendered and 'Ladybug' in rendered)
