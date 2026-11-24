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
def _words(*names):
    return frozenset(word for name in names for word in name.split())


# A line is read as sentences, then as words, once each: no pattern backtracks, so a long line costs little more than
# its length. A number is a quantity only when a unit follows it (after at most a few filler words, or one more word
# after a giving verb), or a container and then "of", or a container after a giving verb in the same sentence. A unit
# followed by a container or another unit is a size ("a 5 gallon bucket"), and grams in a sentence about a rug are its
# fill weight. "A"/"an"/"another" before a measuring unit counts with a giving verb earlier in the sentence, or "of",
# "per" or "each" right after. A percentage counts only "of" something. So the number of a place, a year, a date or a
# time ("stall 4", "2024", "24 November", "8am") is never read as a quantity unless a unit follows it all the same.
_UNITS = _words(
    'ml mls millilitre millilitres milliliter milliliters cc ccs mg mgs milligram milligrams mcg mcgs microgram '
    'micrograms µg ug gm gms gram grams g kg kgs kilo kilos kilogram kilograms lb lbs pound pounds oz ounce ounces '
    'iu ius tab tabs tablet tablets cap caps capsule capsules pill pills dose doses drop drops quart quarts qt qts pint '
    'pints gallon gallons gal ltr ltrs litre litres liter liters l tsp tsps tbsp tbsps tbs pump pumps bale bales sachet '
    'sachets squirt squirts slice slices biscuit biscuits wedge wedges measure measures serving servings vial vials '
    'flake flakes handful handfuls portion portions ration rations scoop scoops scoopful scoopfuls cup cups cupful '
    'cupfuls teaspoon teaspoons teaspoonful teaspoonfuls tablespoon tablespoons tablespoonful tablespoonfuls capful '
    'capfuls syringeful syringefuls puff puffs bolus boluses u')
_SINGLE_LETTERS = _words('g l u')   # only as a unit when nothing joins them to a following word ("4 L-wing")
_CONTAINERS = _words('bag bags bucket buckets net nets bottle bottles can cans packet packets pack packs tub tubs '
                     'bin bins tube tubes syringe syringes unit units')
_A_UNITS = _words('scoop flake cup handful teaspoon tablespoon tsp tbsp sachet slice biscuit wedge measure serving cap '
                  'capful scoopful cupful pound quart ounce pint gallon kilo litre liter bale gram tablet pill capsule '
                  'dose scoops')
_FILLERS = _words('full level heaping heaped rounded large small big extra more half quarter of single double triple '
                  'generous good whole international coffee a an second')
_NUMBER_WORDS = _words('one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen '
                       'seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred '
                       'thousand million half quarter third dozen couple few')
_GIVING = _words('give gives giving given gave add adds added offer offers offered soak soaks fill fills put puts use '
                 'uses hang hangs administer administers administered mix mixes top get gets getting receive receives '
                 'receiving need needs')
_FEED = _words('feed feeds')   # giving only as a verb: "feed her 2 flakes", never "the 8am feed"
_FEED_OBJECTS = _words('a an another her him them each every the this that his')
_APPAREL = _words('rug rugs blanket blankets sheet sheets fill cooler coolers lightweight mediumweight heavyweight')
_GRAMS = _words('g gm gms gram grams')
_PLACES = _words('stall stalls paddock paddocks pasture pastures barn barns field fields box aisle shelf row wing group '
                 'block room bay pen lot area zone run turnout section gate trailer door')
_CHANGES = _words('double doubled halve halved triple tripled increase increased decrease decreased reduce reduced cut '
                  'raise raised lower lowered')
_CHANGED = _words('dose doses ration rations amount feed grain hay portion')
_AFTER_CHANGE = _words('by to for at in on of from and or per each a')
_OF = _words('of per each')
_CLOCK = re.compile(r'\b\d{1,2}:\d{2}(?::\d{2})?\b')
_SENTENCE = re.compile(r'[?!;\n]|\.(?=\s|$)')
_TOKEN = re.compile(r'(\d+(?:[.,/]\d+)*[½¼¾⅓⅔⅛]?|\.\d+|[½¼¾⅓⅔⅛])([a-zµ%]*)|([a-zµ]+)|(%)')


def _sentence_has_amount(sentence):
    tokens = []   # (kind, word, suffix, joined to the next word by a hyphen)
    for match in _TOKEN.finditer(sentence):
        joined = match.end() < len(sentence) and sentence[match.end()] == '-'
        if match.group(1):
            tokens.append(('number', match.group(1), match.group(2), joined))
        elif match.group(3):
            word = match.group(3)
            tokens.append(('number' if word in _NUMBER_WORDS else 'word', word, '', joined))
        else:
            tokens.append(('word', '%', '', joined))
    words = [token[1] for token in tokens]
    apparel = any(word in _APPAREL for word in words)
    at = lambda k: words[k] if 0 <= k < len(words) else ''

    def counts_as_unit(unit, k, joined=False, before=''):
        if unit not in _UNITS:
            return False
        if unit in _SINGLE_LETTERS and (joined or before in _PLACES):
            return False                                    # "4 L-wing", "stall 4L"
        if unit in _GRAMS and apparel:
            return False                                    # a rug's fill weight
        if at(k + 1) in _CONTAINERS:
            return False                                    # a size: "a 5 gallon bucket"
        if at(k + 1) in _UNITS:
            return before in ('a', 'an')                    # one of that size, "a 1-gram sachet"; not "the 1 lb scoop"
        return True

    giving = False
    for i, (kind, word, suffix, joined) in enumerate(tokens):
        if word in _GIVING or (word in _FEED and (at(i + 1) in _FEED_OBJECTS or (i + 1 < len(tokens) and tokens[i + 1][0] == 'number'))):
            giving = True
        before = at(i - 1)
        if word in _CHANGES:
            j = i + 1 + (at(i + 1) == 'the')
            for k in (j, j + 1):                            # "double the ration", "reduce the hay ration"
                if at(k) in _CHANGED and (not at(k + 1) or at(k + 1) in _AFTER_CHANGE or at(k + 1) in _CHANGED):
                    return True
        if kind == 'number':
            if suffix == '%':
                if at(i + 1) == 'of':
                    return True                             # 2% of body weight
                continue
            if suffix:                                      # 5mL, 2g, 10U; 2nd, 8am and stall 4L are not
                if counts_as_unit(suffix, i, before=before):
                    return True
                continue
            j = i + 1
            while j < len(tokens) and j <= i + 3 and words[j] in _FILLERS:
                j += 1
            candidates = (j, j + 1) if giving else (j,)     # after a giving verb, one more word: "hang 2 hay nets"
            for k in candidates:
                if k >= len(tokens):
                    break
                if words[k] == '%' and at(k + 1) == 'of':
                    return True
                if counts_as_unit(words[k], k, tokens[k][3], before):
                    return True
                if words[k] in _CONTAINERS and (at(k + 1) == 'of' or giving):
                    return True                             # 2 bags of grain; hang 1 net
                if words[k] in _UNITS:
                    break                                   # a size, or a unit that doesn't count: look no further
            continue
        if word in ('a', 'an', 'another'):
            j = i + 1
            while j < len(tokens) and j <= i + 3 and words[j] in _FILLERS:
                j += 1
            if at(j) in _A_UNITS and (giving or at(j + 1) in _OF):
                return True                                 # give a scoop; a pound of beet pulp
            if at(j) in _CONTAINERS and at(j + 1) == 'of':
                return True                                 # a packet of electrolytes
    return False


def source_gaps_enabled(env=None):
    return ((os.environ if env is None else env).get(SOURCE_GAPS_ENV) or '').strip().lower() in ('1', 'true', 'yes', 'on')


def names_an_amount(text):
    """Whether a line the model wrote names an amount (see the word lists above)."""
    if not isinstance(text, str) or not text:
        return False
    text = _CLOCK.sub(' ', text.lower())
    return any(_sentence_has_amount(part) for part in _SENTENCE.split(text))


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
