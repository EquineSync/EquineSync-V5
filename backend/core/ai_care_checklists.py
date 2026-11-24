"""Private checklist proposals in the owning horse Care context.

All model work uses the existing draft-job pipeline. Human review records only
a private review, never a care-plan edit, assignment, dose or performed action.
"""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
import re

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core import care_editor_commands, recovery_care_editors
from core.ai_minor_names import barn_minor_names, redactor, withheld_fields
from core.ai_workflows import current_actor
from core.tenancy import resolve_barn_id

SCHEMA = 'care-checklist:v1'
REVIEWS = 'ai_care_checklist_reviews'
SECTIONS = {'feeding': 'Feeding', 'hay_access': 'Hay', 'turnout': 'Turnout and apparel', 'handling_behavior': 'Handling and grooming'}
PRIVATE = {'Cache-Control': 'private, no-store', 'Vary': 'Authorization, X-Active-Barn'}

# FF-08-R007 (#1700), off unless CARE_CHECKLIST_SOURCE_GAPS_ENABLED. The proposal names what this lane never reads, so
# a request for a dose meets "not read here" rather than a model's answer. A line the model wrote that names an amount
# (a measure with a number, or "a"/"an" before a measuring unit) is not shown, in the proposal or in the AI photo
# extraction's observations as the read shows them, and the job's stored model output is not returned at all. The
# barn's recorded instructions are still shown exactly, amounts included. (The original-source route still serves the
# text exactly as it was sent to the model, as the record of what was sent.)
SOURCE_GAPS_ENV = 'CARE_CHECKLIST_SOURCE_GAPS_ENABLED'
NOT_A_SOURCE_NOTE = "This checklist doesn't read these and chose nothing for them. Record them from their own source."
NOT_SOURCES = (('medication', 'Medication orders and doses'), ('supplements', 'Supplements'),
               ('rehabilitation', 'Rehabilitation and exercise restrictions'))
WITHHELD = 'An AI line that named an amount is not shown. Amounts come only from a recorded source.'
_MONTHS = (r'(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|'
           r'oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?![a-z])')
# Numbers that aren't quantities: clock times, dates, years, ordinals, and the number of a place.
_NOT_QUANTITIES = re.compile(
    r'\b\d{1,2}:\d{2}(?::\d{2})?(?:\s*[ap]\.?m\.?)?\b|\b\d{1,2}\s*[ap]\.?m\b\.?|\b\d{4}-\d{2}-\d{2}\b|\b(?:19|20)\d{2}\b'
    r'|\b\d+(?:st|nd|rd|th)\b' + rf'|\b\d{{1,2}}\s+{_MONTHS}\b|\b{_MONTHS}\s+\d{{1,2}}\b'
    r'|\b(?:stall|paddock|pasture|barn|field|box|aisle|shelf|row|wing|group|block|room|bay|pen|lot|area|zone|run'
    r'|turnout|section|horse)s?\s*#?\s*[\w-]*\d[\w-]*', re.IGNORECASE)
_NUM = (r'(?:\d+(?:[.,/]\d+)?[½¼¾⅓⅔⅛]?(?:\s+(?:hundred|thousand|million))?|[½¼¾⅓⅔⅛]|half(?:\s+an?)?|(?:one|two|three|'
        r'four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|'
        r'nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|quarter|third|'
        r'dozen|couple|few|single|double|triple)\b)')
_FILL = r'(?:\s+(?:full|level|heaping|heaped|rounded|large|small|big|extra|more|half|quarter|of|single|double|triple|generous|good|whole))*'
_FUL = r'(?:fuls?)?'
# Units that are always an amount after a number.
_UNITS = (r'(?:ml|mls|millilit(?:re|er)s?|cc|ccs|mg|mgs|milligrams?|mcg|mcgs|micrograms?|µg|ug|gm|gms|grams?|kg|kgs|'
          r'kilos?|kilograms?|lbs?|pounds?|oz|ounces?|ius?|international\s+units?|tabs?|tablets?|caps?|capsules?|pills?|'
          r'doses?|drops?|quarts?|qts?|pints?|gallons?|gal|ltrs?|lit(?:re|er)s?|tsps?|tbsps?|tbs|pumps?|bales?|sachets?|'
          r'squirts?|slices?|biscuits?|wedges?|measures?|servings?|vials?|flakes?|handfuls?|portions?|rations?|'
          rf'scoop{_FUL}s?|cup{_FUL}s?|teaspoon{_FUL}s?|tablespoon{_FUL}s?|cap{_FUL}s?|syringe{_FUL}s?)')
# Containers count only as a measure of something ("2 bags of grain") or after a feeding verb ("hang 1 net").
_CONTAINERS = r'(?:bags?|buckets?|nets?|bottles?|(?:coffee\s+)?cans?|packets?|packs?|tubs?|bins?|tubes?|syringes?|units?)'
_A_UNITS = (r'(?:scoop|flake|cup|handful|teaspoon|tablespoon|tsp|tbsp|sachet|slice|biscuit|wedge|measure|serving|cap|'
            rf'pound|quart|ounce|pint|gallon|kilo|litre|liter|bale|portion){_FUL}s?')
_GAP = rf'(?:\s*|\s*-\s*|{_FILL}\s+)'
_START = r'(?<![\w½¼¾⅓⅔⅛.,/])(?<!\d:)'
_AMOUNT_PATTERNS = tuple(re.compile(p, re.IGNORECASE) for p in (
    rf'{_START}{_NUM}{_GAP}{_UNITS}(?![a-z])',                                   # 5 mL, two full scoops, a 10-mL dose
    rf'{_START}(?:{_NUM}|an?){_GAP}{_CONTAINERS}\s+of\b',                          # 2 bags of grain, a packet of salts
    rf'\b(?:give|feed|add|offer|soak|fill|put|use|hang|administer)\b.*?{_START}{_NUM}{_GAP}{_CONTAINERS}(?![a-z])',
    rf'\ban?{_FILL}\s+{_A_UNITS}\b',                                               # a scoop, a pound, a single scoop
    r'\d\s*(?:g|l)\b(?!-)',                                                        # 2g, 2 L
    r'\d\s*%',                                                                     # 2% of body weight
    r'\b(?:double|halve|halved|triple|increase|decrease|reduce|cut|raise|lower)\s+(?:the\s+)?(?:\w+\s+)?'
    r'(?:dose|doses|ration|rations|amount|feed|grain|hay|portion)\b'))


def source_gaps_enabled(env=None):
    return ((os.environ if env is None else env).get(SOURCE_GAPS_ENV) or '').strip().lower() in ('1', 'true', 'yes', 'on')


def names_an_amount(text):
    """A line naming an amount: a number right before a unit, a container of something, "a"/"an" before a measuring
    unit, a percentage, or a change to a dose or ration. Times, dates and the number of a place are read first."""
    if not isinstance(text, str):
        return False
    text = _NOT_QUANTITIES.sub(' ', text)
    return any(pattern.search(text) for pattern in _AMOUNT_PATTERNS)


def _withhold_strings(value):
    """Every string a model wrote, wherever it sits: lists and objects are walked, other values kept."""
    if isinstance(value, str):
        return WITHHELD if names_an_amount(value) else value
    if isinstance(value, list):
        return [_withhold_strings(row) for row in value]
    if isinstance(value, dict):
        return {key: _withhold_strings(row) for key, row in value.items()}
    return value


def withhold_amounts(draft):
    """The proposal: the model's own words are read; an item's sources are the barn's record, left exact."""
    out = {key: (_withhold_strings(value) if key != 'items' else value) for key, value in draft.items()}
    out['items'] = [{**item, **{key: _withhold_strings(value) for key, value in item.items() if key != 'sources'}}
                    for item in draft.get('items', [])]
    return out


def withhold_job(job_view):
    """The job's stored output is the model's own answer, in whatever shape it chose; the screen reads the proposal."""
    if not isinstance(job_view, dict) or 'draft_result' not in job_view:
        return job_view
    return {**job_view, 'draft_result': None}


def withhold_photo(original):
    """An AI photo extraction's observations, as shown; the original sent to the model is not changed."""
    photo = original.get('photo')
    if not isinstance(photo, dict) or not isinstance(photo.get('observations'), list):
        return original
    return {**original, 'photo': {**photo, 'observations': _withhold_strings(photo['observations'])}}


def not_sources():
    return [{'id': key, 'label': label, 'note': NOT_A_SOURCE_NOTE} for key, label in NOT_SOURCES]


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, default=str).encode()).hexdigest()


def fail(message, status=409):
    raise HTTPException(status, {'code': 'care_checklist_unavailable', 'message': message}, headers=PRIVATE)


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Prepare(Strict):
    request_id: str = Field(min_length=8, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    source_version: str = Field(pattern=r'^[a-f0-9]{64}$')
    source_ids: list[str] = Field(min_length=1, max_length=8)
    photo_job_id: str | None = Field(default=None, max_length=100)
    photo_output_version: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    supplied_details: str = Field(default='', max_length=3000)


class Review(Strict):
    request_id: str = Field(min_length=8, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    expected_output_version: str = Field(pattern=r'^[a-f0-9]{64}$')
    source_version: str = Field(pattern=r'^[a-f0-9]{64}$')
    clarifications: dict[str, str] = Field(default_factory=dict)
    confirm_private_review: bool


async def current_care_actor(db, user, horse_id):
    actor = await current_actor(db, user)
    await recovery_care_editors.authorize(db, actor, {'adapter': 'care_editor_profile', 'subject_id': horse_id,
        'record_id': 'feeding', 'source_version': recovery_care_editors.SOURCE_VERSION})
    return actor


def source_projection(snapshot):
    horse, profile = snapshot.get('horse') or {}, snapshot.get('source') or {}
    sources = []
    for section, label in SECTIONS.items():
        raw = profile.get(section)
        if not isinstance(raw, dict):
            continue
        fields = {key: deepcopy(raw[key]) for key in sorted(recovery_care_editors.PROFILE_FIELDS[section]) if key in raw}
        if fields:
            sources.append({'id': 'profile:' + section, 'label': label + ' — recorded care profile',
                'section': section, 'kind': 'recorded_instruction', 'values': fields,
                'as_of': str(profile.get('updated_at')) if profile.get('updated_at') else None})
    if isinstance(horse.get('feed_plan'), str) and horse['feed_plan'].strip():
        sources.append({'id': 'legacy:feeding', 'label': 'Feeding — legacy instruction', 'section': 'feeding',
            'kind': 'legacy_instruction', 'values': {'text': horse['feed_plan']},
            'as_of': None})  # A general horse update is not the instruction's date.
    for row in sources:
        row['sha256'] = digest(row)
    return {'horse_id': horse.get('id'), 'horse_name': horse.get('name') or 'Horse', 'sources': sources}


async def context(db, user, horse_id):
    actor = await current_care_actor(db, user, horse_id)
    descriptor = {'adapter': 'care_editor_plan_change', 'subject_id': horse_id,
        'record_id': None, 'source_version': recovery_care_editors.SOURCE_VERSION}
    before = await care_editor_commands.source_snapshot(db, actor, descriptor)
    after = await care_editor_commands.source_snapshot(db, actor, descriptor)
    result = source_projection(before)
    if result != source_projection(after):
        fail('Care instructions changed. Refresh before preparing.')
    await current_care_actor(db, user, horse_id)
    return {**result, 'source_version': digest(result)}


async def photo_evidence(db, actor, job_id, expected=None):
    from routes.ai_assistant import _output_version
    query = {'id': job_id, 'barn_id': resolve_barn_id(actor), 'user_id': actor['id'], 'source_type': 'care_evidence'}
    job = await db.ai_draft_jobs.find_one(query, {'_id': 0})
    if not job or job.get('deleted_at') or job.get('status') not in {'draft_ready', 'draft_needs_manual_review'}:
        fail('The selected private photo evidence is unavailable.', 404)
    source = await db.ai_draft_sources.find_one({'id': job.get('source_id'), 'user_id': actor['id'], 'barn_id': resolve_barn_id(actor)}, {'_id': 0})
    if (not source or source.get('source_type') != 'care_evidence' or source.get('status') != 'uploaded' or source.get('deleted_at')
            or source.get('mime_type') not in {'image/jpeg', 'image/png', 'image/webp'}
            or source.get('sha256') != job.get('source_sha256')):
        fail('Select a retained photo extraction from AI Review.', 404)
    version = _output_version(job)
    if expected and expected != version:
        fail('The photo extraction changed. Review its current version.')
    observations = (job.get('draft_result') or {}).get('care_evidence', {}).get('observations')
    if not isinstance(observations, list) or not observations:
        fail('The photo has no usable extracted observations. Review the original source manually.')
    # The parser has already bounded this shape; copy only the named evidence.
    evidence = {'job_id': job['id'], 'output_version': version, 'source_id': source['id'], 'source_sha256': source['sha256'],
        'label': 'Private photo extraction', 'as_of': job.get('completed_at'), 'observations': deepcopy(observations)}
    latest_job = await db.ai_draft_jobs.find_one(query, {'_id': 0})
    latest_source = await db.ai_draft_sources.find_one({'id': source['id'], 'user_id': actor['id'], 'barn_id': resolve_barn_id(actor)}, {'_id': 0})
    if latest_job != job or latest_source != source:
        fail('The photo evidence changed while opening it.')
    return evidence


def issues(original, draft):
    result = []
    if original.get('photo'):
        result.append({'id': 'horse_identity', 'message': 'Verify the horse in the photo. The workspace horse is not a photo identification.'})
    groups = {}
    for row in original['sources']:
        groups.setdefault(row['section'], []).append(row)
    if any(len(rows) > 1 for rows in groups.values()) or draft.get('conflicts'):
        result.append({'id': 'instruction_conflict', 'message': 'Reconcile the separate care instructions with their authorized owner. No amount or instruction has been selected.'})
    if any(not row.get('as_of') for row in original['sources']):
        result.append({'id': 'source_currentness', 'message': 'Confirm which undated instructions are current and record how you verified them.'})
    if draft.get('missing_information') or draft.get('ambiguities'):
        result.append({'id': 'missing_evidence', 'message': 'Clarify the missing or ambiguous information listed in this proposal.'})
    return result


class Checklists:
    def __init__(self, db, create_job=None):
        self.db, self.create_job = db, create_job

    async def prepare(self, user, horse_id, body, request):
        from routes.ai_assistant import DraftJobCreateIn
        actor = await current_care_actor(self.db, user, horse_id)
        current = await context(self.db, actor, horse_id)
        if body.source_version != current['source_version']:
            fail('Care instructions changed. Refresh before preparing.')
        available = {row['id']: row for row in current['sources']}
        if len(set(body.source_ids)) != len(body.source_ids) or any(key not in available for key in body.source_ids):
            fail('Select current authorized care instructions.', 422)
        photo = None
        if bool(body.photo_job_id) != bool(body.photo_output_version):
            fail('Select an exact photo extraction version.', 422)
        if body.photo_job_id:
            photo = await photo_evidence(self.db, actor, body.photo_job_id, body.photo_output_version)
        clean = redactor(await barn_minor_names(self.db, actor))
        original = {'schema': SCHEMA, 'horse_context': {'id': horse_id, 'name': clean(current['horse_name'], None), 'is_photo_identification': False},
            'source_version': current['source_version'], 'sources': withheld_fields([available[key] for key in body.source_ids], clean),
            'photo': withheld_fields(photo, clean), 'supplied_details': clean(body.supplied_details, None),
            'supplied_details_author': 'Current reviewer; unverified additional source'}
        text = json.dumps(original, sort_keys=True, ensure_ascii=False)
        if len(text) > 16000:
            fail('Selected material is too large for one private proposal. Select fewer sources.', 422)
        if (await context(self.db, actor, horse_id))['source_version'] != body.source_version:
            fail('Care instructions changed before preparation.')
        metadata = {'horse_id': horse_id, 'source_version': body.source_version, 'request_id': body.request_id,
            'photo_job_id': body.photo_job_id, 'photo_output_version': body.photo_output_version,
            'selected_source_ids': body.source_ids, 'schema': SCHEMA}
        response = await self.create_job(DraftJobCreateIn(idempotency_key=body.request_id, source_type='care_checklist',
            requested_output='private_care_checklist', source_text=text,
            prompt='Propose a private preparation checklist from the separately identified sources. Preserve conflicts, uncertainty and missing schedules. Do not choose a horse, dose, feed amount or authoritative instruction. Preparation is not feeding, administration or performed care. Do not diagnose, prescribe, modify plans, assign people or send anything.'),
            request, actor, care_context=metadata)
        await current_care_actor(self.db, user, horse_id)
        if source_gaps_enabled() and isinstance(response, dict) and 'job' in response:
            response = {**response, 'job': withhold_job(response['job'])}
        return {**response, 'request_id': body.request_id}

    async def load(self, user, horse_id, job_id):
        actor = await current_care_actor(self.db, user, horse_id)
        job = await self.db.ai_draft_jobs.find_one({'id': job_id, 'user_id': actor['id'], 'barn_id': resolve_barn_id(actor), 'source_type': 'care_checklist'}, {'_id': 0})
        if not job or job.get('deleted_at') or (job.get('care_checklist_context') or {}).get('horse_id') != horse_id:
            fail('Private checklist not found.', 404)
        return actor, job

    async def read(self, user, horse_id, job_id):
        from core.ai_original_sources import original_source
        from routes.ai_assistant import _job_projection
        actor, job = await self.load(user, horse_id, job_id)
        original = json.loads((await original_source(self.db, actor, job_id))['source']['text'])
        if original.get('schema') != SCHEMA or original.get('horse_context', {}).get('id') != horse_id:
            fail('Private checklist source could not be verified.')
        current = await context(self.db, actor, horse_id)
        source_current = current['source_version'] == original['source_version']
        photo = original.get('photo')
        if photo:
            latest = await photo_evidence(self.db, actor, photo['job_id'])
            source_current = source_current and latest['output_version'] == photo['output_version']
        raw = (job.get('draft_result') or {}).get('care_checklist') or {}
        allowed = {row['id']: row for row in original['sources']}
        # The source as sent has young riders' names withheld; staff read the record, while it is still the record.
        exact = {row['id']: row for row in current['sources']} if source_current else allowed
        draft = {**raw, 'items': []}
        invalid_refs = False
        for item in raw.get('items', []):
            ids = item.get('source_ids') or []
            if not ids or any(key not in allowed for key in ids):
                invalid_refs = True
                continue
            # The model groups sources; actionable text/amounts remain exact source
            # quotations, never invented or selected by model-generated prose.
            draft['items'].append({'source_ids': ids, 'stage': 'preparation',
                'sources': [exact.get(key, allowed[key]) for key in ids], 'questions': item.get('questions') or []})
        draft['source_references_valid'] = not invalid_refs
        draft['selected_horse'] = None
        draft['selected_dose'] = None
        draft['care_applied'] = False
        draft['care_performed'] = False
        gaps = source_gaps_enabled()
        if gaps:
            draft = withhold_amounts(draft)
        reviewed_input = None
        if job.get('care_review_input'):
            from core.ai_original_sources import _open
            retained = job['care_review_input']
            if retained.get('user_id') != actor['id'] or retained.get('barn_id') != resolve_barn_id(actor) or retained.get('source_type') != 'care_private_review':
                fail('Private review input is unavailable.')
            reviewed_input = json.loads(_open(retained, job_id))
        await current_care_actor(self.db, user, horse_id)
        view = {'job': _job_projection(job), 'request_id': (job.get('care_checklist_context') or {}).get('request_id'), 'original': original, 'source_current': source_current,
            'proposal': draft, 'required_clarifications': issues(original, draft),
            'review_receipt': job.get('care_review_receipt'), 'reviewed_clarifications': reviewed_input,
            'effect': 'private_review_only', 'care_applied': False, 'care_performed': False}
        if gaps:
            view['job'] = withhold_job(view['job'])
            view['original'] = withhold_photo(view['original'])
            view['not_sources'] = not_sources()
            view['withheld_text'] = WITHHELD
        return view

    async def receipt(self, user, horse_id, request_id):
        actor = await current_care_actor(self.db, user, horse_id)
        identity = 'ai_create_' + hashlib.sha256(json.dumps([resolve_barn_id(actor), actor['id'], request_id], separators=(',', ':')).encode()).hexdigest()
        job = await self.db.ai_draft_jobs.find_one({'_id': identity, 'user_id': actor['id'], 'barn_id': resolve_barn_id(actor)}, {'_id': 0})
        if not job:
            fail('The original extraction receipt is unavailable. Keep this request; do not submit again.', 404)
        return await self.read(actor, horse_id, job['id'])

    async def review_receipt(self, user, horse_id, job_id, request_id):
        actor, _ = await self.load(user, horse_id, job_id)
        row = await self.db[REVIEWS].find_one({'_id': job_id + ':' + request_id, 'user_id': actor['id'], 'barn_id': resolve_barn_id(actor)}, {'_id': 0})
        if not row:
            fail('The private review receipt is unavailable. Keep the original request.', 404)
        return {'receipt': row}

    async def review(self, user, horse_id, job_id, body):
        from routes.ai_assistant import _review_transaction, _output_version
        actor, _ = await self.load(user, horse_id, job_id)
        if len(body.clarifications) > 5:
            fail('Too many clarification fields.', 422)
        request_hash = digest(body.model_dump())
        key = job_id + ':' + body.request_id
        async def commit(session):
            previous = await self.db[REVIEWS].find_one({'_id': key}, session=session)
            if previous:
                if previous.get('request_sha256') != request_hash:
                    fail('This review request belongs to different input.')
                return {k: v for k, v in previous.items() if k != '_id'}
            view = await self.read(actor, horse_id, job_id)
            _, job = await self.load(actor, horse_id, job_id)
            valid = (body.confirm_private_review is True and body.source_version == view['original']['source_version']
                and view['source_current'] and body.expected_output_version == _output_version(job)
                and job.get('status') in {'draft_ready', 'draft_needs_manual_review'}
                and bool(view['proposal'].get('items')) and view['proposal'].get('source_references_valid') is True and job.get('review_status') not in {'approved', 'rejected', 'official_saved'})
            required = {item['id'] for item in view['required_clarifications']}
            valid = valid and set(body.clarifications) == required and all(isinstance(v, str) and 10 <= len(v.strip()) <= 2000 for v in body.clarifications.values())
            stamp = datetime.now(timezone.utc).isoformat()
            receipt = {'request_id': body.request_id, 'job_id': job_id, 'user_id': actor['id'], 'barn_id': resolve_barn_id(actor),
                'request_sha256': request_hash, 'output_version': body.expected_output_version, 'created_at': stamp,
                'state': 'completed' if valid else 'rejected', 'effect': 'private_review_only',
                'care_applied': False, 'care_performed': False,
                'message': 'Private checklist reviewed. No care plan or care action was changed.' if valid else 'Review the current sources and resolve every required clarification before confirming.'}
            if valid:
                from core.ai_original_sources import seal
                text = json.dumps(body.clarifications, sort_keys=True, ensure_ascii=False)
                retained = {'id': key, 'user_id': actor['id'], 'barn_id': resolve_barn_id(actor),
                    'source_type': 'care_private_review', 'mime_type': 'text/plain', 'status': 'inline_ready',
                    'sha256': hashlib.sha256(text.encode()).hexdigest(), 'byte_size': len(text.encode())}
                retained['inline_original'] = seal(retained, job_id, text)
                result = await self.db.ai_draft_jobs.update_one({'id': job_id, 'user_id': actor['id'], 'barn_id': resolve_barn_id(actor),
                    'draft_result': job.get('draft_result'), 'review_status': job.get('review_status')},
                    {'$set': {'review_status': 'approved', 'care_review_receipt': receipt, 'care_review_input': retained, 'updated_at': stamp}}, session=session)
                if result.matched_count != 1:
                    fail('This private proposal changed. Check its review receipt.')
            await self.db[REVIEWS].insert_one({'_id': key, **receipt}, session=session)
            return receipt
        return {'receipt': await _review_transaction(self.db, commit, collections=(REVIEWS,))}
