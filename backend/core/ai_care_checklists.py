"""Private checklist proposals in the owning horse Care context.

All model work uses the existing draft-job pipeline. Human review records only
a private review, never a care-plan edit, assignment, dose or performed action.
"""
from copy import deepcopy
from datetime import datetime, timezone
import functools
import hashlib
import json
import logging
import os
import re
import unicodedata

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core import care_editor_commands, recovery_care_editors
from core.ai_minor_names import _is_reference, barn_minor_names, redactor, withheld_fields
from core.ai_workflows import current_actor
from core.tenancy import resolve_barn_id

logger = logging.getLogger(__name__)

SCHEMA = 'care-checklist:v1'
REVIEWS = 'ai_care_checklist_reviews'
SECTIONS = {'feeding': 'Feeding', 'hay_access': 'Hay', 'turnout': 'Turnout and apparel', 'handling_behavior': 'Handling and grooming'}
PRIVATE = {'Cache-Control': 'private, no-store', 'Vary': 'Authorization, X-Active-Barn'}

# FF-08-R007 (#1700), off unless CARE_CHECKLIST_SOURCE_GAPS_ENABLED. With the switch on (the lead's ruling (c), #1700,
# 28 Nov 16:40Z):
# - the read names what this lane never reads, so a request for a dose meets "not read here";
# - the model may point, and may not say. It returns only which selected sources group into an item, and findings: a
#   kind from KINDS, the ids of the sources it concerns, and optionally a span of character offsets in one source's
#   recorded text. The server checks that answer (checked_answer below) and writes nothing of the model's into any
#   response but ids, kinds and offsets; the job's stored model output is not returned at all. The screen shows the
#   app's own fixed sentence for each kind beside the barn's own words. No character the model writes reaches a person;
# - an AI photo extraction's observations, another model's text, are shown by reference only;
# - before sending, a note that names a listed medication is replaced whole (the name list below). That is a
#   best-effort way of sending less, known to be a list, and not a safety claim: a medication it doesn't know is sent.
# The barn's recorded instructions are still shown exactly, amounts included. (The original-source route still serves
# the text exactly as it was sent to the model, as the record of what was sent.)
SOURCE_GAPS_ENV = 'CARE_CHECKLIST_SOURCE_GAPS_ENABLED'
NOT_A_SOURCE_NOTE = "This checklist doesn't read these and chose nothing for them. Record them from their own source."
NOT_SOURCES = (('medication', 'Medication orders and doses'), ('supplements', 'Supplements'),
               ('rehabilitation', 'Rehabilitation and exercise restrictions'))
PHOTO_NOTE = ('Its observations, written by the photo extraction, were sent with this selection but are not shown here. '
              'Review them in AI Assistant.')
POINT_PROMPT = ('Point only, at the separately identified sources. Group the selected source IDs into preparation '
                'checklist items, and mark any source that may conflict with another, may be unclear, or may be missing '
                'a detail: give the kind, the source IDs and, if you can, the character offsets of the part of one '
                "source's recorded field you mean (start counted from 0, end not included). Write no words of your own: "
                'no sentence, question, note or amount. Do not choose a horse, dose, feed amount or authoritative '
                'instruction. Preparation is not feeding, administration or performed care. Do not diagnose, prescribe, '
                'modify plans, assign people or send anything.')


def source_gaps_enabled(env=None):
    return ((os.environ if env is None else env).get(SOURCE_GAPS_ENV) or '').strip().lower() in ('1', 'true', 'yes', 'on')


def _words(*names):
    return frozenset(word for name in names for word in name.split())


# ---- The input-side name list (lead, #1700, 28 Nov 16:40Z: kept exactly as built, and frozen; no name or stem is added
# in this PR and no review reads it for completeness). With the switch on, a note, a feeding record's note or a photo
# observation that names a listed medication is not sent: it is replaced whole by MEDICATION_NOT_SENT, and a record
# that names one keeps no numbers either. Names are matched with common endings, with a unit glued on ("2gbute") and
# with a number word glued on ("butetwo"), which is why the run-together number parser below stays: it is read only as
# part of a name. The horse's own name is never read as one (a horse may be called Ace or Legend).
_UNITS = _words(
    'ml mls millilitre millilitres milliliter milliliters cc ccs mg mgs milligram milligrams mcg mcgs microgram '
    'micrograms µg ug gm gms gram grams kg kgs kilo kilos kilogram kilograms lb lbs pound pounds oz ounce ounces '
    'iu ius tab tabs tablet tablets cap caps capsule capsules pill pills dose doses drop drops quart quarts qt qts pint '
    'pints gallon gallons gal ltr ltrs litre litres liter liters tsp tsps tbsp tbsps tbs pump pumps bale bales sachet '
    'sachets squirt squirts slice slices biscuit biscuits wedge wedges measure measures serving servings vial vials '
    'flake flakes handful handfuls portion portions ration rations scoop scoops scoopful scoopfuls cup cups cupful '
    'cupfuls teaspoon teaspoons teaspoonful teaspoonfuls tablespoon tablespoons tablespoonful tablespoonfuls capful '
    'capfuls syringeful syringefuls puff puffs bolus boluses bag bags bucket buckets net nets bottle bottles can cans '
    'packet packets pack packs tub tubs bin bins tube tubes syringe syringes unit units percent cent haynet haynets spoon '
    'spoons spoonful spoonfuls gramme grammes kilogramme kilogrammes slab slabs pt pts gals pail pails meq mmol tbl '
    'tbls pinch pinches splash splashes dash dashes dollop dollops mug mugs mugful mugfuls jug jugs ladle ladles '
    'ladleful ladlefuls shot shots bucketful bucketfuls forkful forkfuls armful armfuls dessertspoon dessertspoons '
    'dessertspoonful dessertspoonfuls wafer wafers dropperful dropperfuls fistful fistfuls ribbon ribbons dropper '
    'droppers jugful jugfuls bowl bowls bowlful bowlfuls caplet caplets pouch pouches softgel softgels glug glugs dab '
    'dabs inch inches sprinkle sprinkles smidgen smidgens drizzle drizzles squeeze squeezes blob blobs mouthful '
    'mouthfuls helping helpings heap heaps pile piles lump lumps cube cubes smear smears sliver slivers palmful '
    'palmfuls bit bits touch fork forks sack sacks tin tins stick sticks amount amounts quantity quantities ton tons '
    'tonne tonnes wheelbarrow wheelbarrows wheelbarrowful dram drams lozenge lozenges sprinkling sprinklings dusting '
    'dustings hint hints')
_NUMBER_WORDS = _words('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen '
                       'sixteen seventeen eighteen nineteen twenty thirty forty fourty fifty sixty seventy eighty ninety '
                       'ninty hundred thousand million dozen tens twos sixes nil ninteen tweleve hundered nintey twelth '
                       'forteen eigth fith sevan tweny fifity sixtey hunderd thousend milion thirtey eigthy teens '
                       'twenties thirties forties fifties sixties seventies eighties nineties')
_MEDICINES = _words('bute banamine equioxx previcox omeprazole gastrogard ulcergard dex dexamethasone pergolide prascend '
                     'medication medications meds medicine medicines supplement supplements dewormer dewormers wormer '
                     'wormers phenylbutazone meloxicam metacam prednisolone prednisone pred firocoxib flunixin '
                     'altrenogest regumate ace acepromazine steroid steroids thyroxine levothyroxine thyro insulin '
                     'ivermectin penicillin antibiotic antibiotics betadine iodine chlorhexidine vitamin vitamins '
                     'electrolyte electrolytes paste ointment drench aspirin adequan robaxin methocarbamol dormosedan '
                     'detomidine xylazine sedivet romifidine butorphanol torbugesic smz uniprim trimethoprim doxycycline '
                     'minocycline isoxsuprine pentosan ketoprofen ketofen diclofenac naquasone gabapentin tramadol '
                     'cimetidine ranitidine sucralfate misoprostol triamcinolone cortisone hydrocortisone antihistamine '
                     'antihistamines hydroxyzine cetirizine ventipulmin clenbuterol panacur fenbendazole strongid pyrantel '
                     'moxidectin zimecterin praziquantel equimax eqvalan oxibendazole gentamicin ceftiofur naxcel '
                     'metronidazole rifampin oxytocin lasix furosemide sedative sedatives tranquilizer tranquiliser '
                     'vaccine vaccines painkiller painkillers danilon equipalazone finadyne domosedan sedalin equest '
                     'metformin buscopan baytril enrofloxacin acetazolamide dantrolene famotidine methylprednisolone '
                     'excede gastroguard ulcerguard bannamine doxy benadryl azium rompun tranq tranqs kenalog draxxin '
                     'ppg carafate zantac butazolidin abx dmso sedate sedated sedation chloramphenicol depomedrol medrol '
                     'albuterol domperidone equidone pentoxifylline lidocaine oxytetracycline terramycin diphenhydramine '
                     'osphos tildren cyproheptadine tribrissen lutalyse hcg ponazuril protazil ivomec bimectin dipyrone '
                     'zimeta pbz acp ketamine diazepam reserpine fluphenazine ampicillin amikacin tetracycline erythromycin '
                     'excenel atropine zyrtec loratadine hylartin polyglycan estrumate anthelcide equiox banamin omeprazol '
                     'gastrogaurd previcoxx flunixine dexa isox cartrophen gentocin equell cydectin dectomax butequine '
                     'suxibuzone bactrim noromectin eraquell chorulon provera depoprovera cosequin banaming')
_CLASS_WORDS = _words('medication medications meds medicine medicines supplement supplements dewormer dewormers wormer '
                      'wormers sedative sedatives electrolyte electrolytes paste ointment drench vitamin vitamins '
                      'antibiotic antibiotics steroid steroids painkiller painkillers vaccine vaccines tranquilizer '
                      'tranquiliser antihistamine antihistamines')
_NOTE_MEDICINES = _MEDICINES | _words('legend quest drug drugs nsaid nsaids vit tms dorm metro salix torb surpass '
                                       'safeguard marquis bose')
_MEDICINE_CODES = re.compile(r'\bb[ -]?12s?\b|\bpen[ -]?g\b')   # vitamin B12, penicillin G   # "reduce
_FEEDS = _words('chaff pulp beet oats oat pellets pellet alfalfa lucerne haylage mash mashes bran concentrate concentrates '
                'balancer balancers sweetfeed cereal barley corn linseed flax muesli nuts molasses salt garlic')   # "half the chaff"
_CHANGED = _words('dose doses dosage dosages ration rations amount portion grain') | _MEDICINES | _FEEDS
_CHANGED_BROAD = _CHANGED | _words('feed hay')
_WEAK_NUMBERS = _words('second eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth '
                        'nineteenth twentieth hundredth '
                        'half quarter third few couple once twice thrice pair pairs both several fourth fifth sixth '
                        'seventh eighth ninth tenth fourths fifths sixths sevenths eighths ninths tenths halves quarters '
                        'thirds bid tid qid sid qd bd tds qds od single seconds')   # with a unit,
_NUMBER_WORDS = _NUMBER_WORDS | _WEAK_NUMBERS | _words('billion trillion nought naught twelfths thirtieth fortieth '
                                                        'fiftieth sixtieth seventieth eightieth ninetieth hundredths '
                                                        'thousandth millionth billionth')   # rare enough to count alone
_JOINERS = _words('and a point')   # "onehundredandfive", "twopointfive"
_LETTERS = re.compile(r'[a-z]+')
_SPELLED = (_NUMBER_WORDS - _words('bid tid qid sid qd bd tds qds od')) | _words('first') | _JOINERS   # not "tid" + "bit"
_PARTS_BY_LETTER = {letter: sorted(part for part in _SPELLED if part[0] == letter) for letter in {p[0] for p in _SPELLED}}
_LONG_NUMBERS = sorted(word for word in _NUMBER_WORDS - _words('tens naught nought')   # not "tense", "naughty"
                       if len(word) >= 4 and word not in _WEAK_NUMBERS)
_GLUED = _words('fold ish x times')   # "twofold", "twox", "twotimes"
_REST_LONGEST = max(len(word) for word in _UNITS | _GLUED | _CHANGED_BROAD)
_HYPHEN_BREAK = re.compile(r'(?<=[a-z])-[ \t]*\n[ \t]*(?=[a-z])')
_MARK_IN_WORD = re.compile(r'(?<=[a-z])[^\sa-z0-9.!?]+(?=[a-z])')   # "twen,ty", "se'ven", "s;e;v;e;n"
_SPACED_LETTERS = re.compile(r'\b[a-z](?: [a-z]\b)+')



MEDICATION_NOT_SENT = '[Not sent to this checklist: a line that names a medication. Record medication from its own source.]'
NUMBER_NOT_SENT = '[Not sent to this checklist: a number, from a record where a medication is named. The recorded source has it.]'
_NOTE_LONGEST = 16000   # the selection's own limit: a longer note is refused as too large before anything is sent
_SHORT_UNITS = _words('g gm gms mg mcg ml mls cc l iu kg tab tabs x')   # "2gbute", "10mlbanamine"


def names_a_medication(text, ignore=frozenset()):
    if not isinstance(text, str) or not text:
        return False
    if len(text) > _NOTE_LONGEST:
        return False   # refused as too large before anything is sent; never read
    if _MEDICINE_CODES.search(text.lower()):
        return True
    text = unicodedata.normalize('NFKD', text.replace('\u2122', ' ').replace('\u2120', ' ')).lower()   # "Banamine\u2122",
    # which NFKD would glue to the name as "tm"; "Pr\u00e9vicox", a mark inside a name squeezed out below
    squeezed = _SPACED_LETTERS.sub(lambda match: match.group(0).replace(' ', ''),
                                   _MARK_IN_WORD.sub('', _HYPHEN_BREAK.sub('', text)))
    letters = _LETTERS.findall(text)
    words = set(letters) | set(_LETTERS.findall(squeezed)) | {a + b for a, b in zip(letters, letters[1:])}
    words -= ignore
    return any(word in _NOTE_MEDICINES or any(stem in _NOTE_MEDICINES and stem not in _CLASS_WORDS for stem in _stems(word))
               or _glued_to_medicine(word)
               or any(word.startswith(unit) and word[len(unit):] in _MEDICINES for unit in _SHORT_UNITS)
               for word in words)


def _spelled(word):
    return _spelled_short(word) if len(word) <= 64 else _spelled_word(word)   # a cache of short words only


@functools.lru_cache(maxsize=8192)
def _spelled_short(word):
    return _spelled_word(word)


def _spelled_word(word):
    """Number words run together, alone or before a word: "twentyfive", "eighthundred", "twoml", "twentysomething";
    not "tender" or "oneself" (a three-letter number word needs a unit or a dose word after it). Every way of
    splitting the word into number words is tried, in one pass over its positions: "eighth" doesn't hide "eight"."""
    reached = {0: 0}   # where a run of number words can end -> how many words got there (1, or 2 for two or more)
    for k in range(len(word)):
        if k in reached:
            for part in _PARTS_BY_LETTER.get(word[k], ()):
                if word.startswith(part, k) and (k or part not in _JOINERS):   # a run starts with a number: not "apt"
                    end = k + len(part)
                    reached[end] = max(reached.get(end, 0), min(reached[k] + 1, 2))
    rests = [word[k:] for k in reached if k and len(word) - k <= _REST_LONGEST]   # "two" + "aspirin"; linear: a
    long_number = any(word.startswith(number) and len(word) > len(number) for number in _LONG_NUMBERS)   # unit is short
    return len(reached) > 1 and (reached.get(len(word), 0) > 1 or long_number
                            or any(rest in _UNITS or rest in _GLUED or rest in _CHANGED_BROAD for rest in rests))


def _glued_to_medicine(word):
    return _glued_short(word) if len(word) <= 64 else _glued_word(word)


@functools.lru_cache(maxsize=8192)
def _glued_short(word):
    return _glued_word(word)


def _glued_word(word):
    """A medicine with a number word after it: "butetwo"."""
    return any(word.startswith(name) and len(word) > len(name)
               and (word[len(name):] in _NUMBER_WORDS or _spelled(word[len(name):])) for name in _MEDICINES)


def _stems(word):
    """What is left without a common ending: "butes", "banamined", "tranqed", "equioxxing", "buting" (a dropped e),
    "butex". A class word's ending is not read: "supplemented" and "drenched" are ordinary."""
    for ending in ('s', 'es', 'd', 'ed', 'ing', 'x'):
        if word.endswith(ending) and len(word) > len(ending) + 2:
            yield word[:-len(ending)]
            if ending == 'ing':
                yield word[:-3] + 'e'


def _texts(value):
    """Every string in a parsed value, but a reference (an id, a version, a hash)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for row in value:
            yield from _texts(row)
    elif isinstance(value, dict):
        for key, row in value.items():
            if not _is_reference(key):
                yield from _texts(row)


def _replaced(value, pick, numbers=False):
    if isinstance(value, str):
        return pick(value) or value
    if numbers and isinstance(value, (int, float)) and not isinstance(value, bool):
        return NUMBER_NOT_SENT
    if isinstance(value, list):
        return [_replaced(row, pick, numbers) for row in value]
    if isinstance(value, dict):
        return {key: row if _is_reference(key) else _replaced(row, pick, numbers) for key, row in value.items()}
    return value


def without_medication(text, ignore=frozenset()):
    """The marker in place of a note that names a medication; any other note as written. A note longer than the
    selection allows is left for that check to refuse, unread."""
    if len(text) > _NOTE_LONGEST:
        return text
    return MEDICATION_NOT_SENT if names_a_medication(text, ignore) else text


def medication_free_source(row, ignore=frozenset()):
    """A note in this source that names a medication is not sent, nor is a number in a source that names one
    ("Bute powder", 2, "g"). Its other notes are sent as written."""
    if not any(names_a_medication(text, ignore) for text in _texts(row.get('values'))):
        return row
    return {**row, 'values': _replaced(row.get('values'), lambda text: MEDICATION_NOT_SENT if
                                       names_a_medication(text, ignore) else None, numbers=True)}


def medication_free_photo(photo, ignore=frozenset()):
    """A photo observation that names a medication is not sent at all, uncertainties included: one short marker in its
    place keeps no other fields."""
    if not isinstance(photo, dict) or not isinstance(photo.get('observations'), list):
        return photo
    return {**photo, 'observations': [{'text': MEDICATION_NOT_SENT, 'uncertainties': []}
                                      if any(names_a_medication(text, ignore) for text in _texts(row)) else row
                                      for row in photo['observations']]}


def horse_words(horse_name):
    """The words of the horse's own name, never read as a medication; a name that isn't text has none."""
    name = horse_name if isinstance(horse_name, str) else ''
    return frozenset(_LETTERS.findall(unicodedata.normalize('NFKD', name).lower()))


# ---- What the model may return, and the server's check of it (the lead's ruling (c)) ----
# The answer is the object the model wrote, kept by the parser as written (services/ai_draft_extractor). The whole
# answer is dropped when it is not an object, has a key other than "items" and "findings", has either one that is not
# a list, or has more than MOST_ENTRIES of either. Otherwise each entry is checked on its own, and one that fails is
# dropped and counted (a finding whose span only points at the wrong place costs just its highlight, below):
# - an item is exactly {"source_ids": [...]}: one to MOST_IDS distinct ids, each a source selected for this run;
# - a finding is {"kind", "source_ids"} and optionally "span" (or null): the kind exactly one of KINDS; two distinct
#   selected ids for a conflict, one for the others; a span is exactly {"source_id", "field", "start", "end"}, its
#   source one of the finding's, its field a text field of that source as sent to the model, and 0 <= start < end <=
#   the text's length, end - start <= SPAN_LONGEST, both whole numbers (a string, a fraction or a boolean is refused).
#   Offsets count characters (code points), as the screen does.
# What is kept is built from the server's own values: a selected source's id, a kind from KINDS, whole numbers. A span
# that checks out against the text sent but not against the text shown (a young rider's name withheld, a note replaced
# by the marker) keeps its finding, without the highlight. So does a span that names nothing but what the server sent
# (a selected source, a field recorded on that source, whole-number offsets) and only points at the wrong place
# (G-171): a source the finding does not cite, a field that is not text, or offsets that are empty, backwards, outside
# the text or longer than SPAN_LONGEST. A span that names anything else still drops its finding: a source_id that is
# not a selected source's id, a field of any type not recorded on the source it names, or offsets that are not whole
# numbers; so does a span of the wrong shape. Each drop has a rule's name (answer_keys, item_ids, finding_kind,
# span_bounds and the rest, below), and each run logs one line with how many were dropped and by which rule, each
# highlight dropped from a kept finding counted under its rule too, and no text from the answer (lead, #1700, 28 Nov
# 17:40Z). The screen labels a span's field from its own table.
KINDS = ('conflict', 'unclear', 'missing_detail')
_IDS_FOR_KIND = {'conflict': 2, 'unclear': 1, 'missing_detail': 1}
_ANSWER_KEYS = frozenset({'items', 'findings'})
_ITEM_KEYS = frozenset({'source_ids'})
_FINDING_KEYS = frozenset({'kind', 'source_ids', 'span'})
_SPAN_KEYS = frozenset({'source_id', 'field', 'start', 'end'})
# A span that fails one of these while naming only what the server sent points at the wrong place (G-171).
_POINTED_WRONG = frozenset({'span_source', 'span_field', 'span_bounds'})
MOST_ENTRIES = 30
MOST_IDS = 8   # as many as a selection holds
SPAN_LONGEST = 200


def _whole(value):
    return type(value) is int   # not a boolean, a fraction or a number written as text


def _names_only_what_was_sent(span, sent):
    """Whether a span names nothing but what the server sent: a selected source, a field recorded on that source and
    whole-number offsets. Such a span says nothing of its own, so when it fails a check it only points at the wrong
    place (G-171)."""
    source_id, field = span['source_id'], span['field']
    values = sent[source_id].get('values') if isinstance(source_id, str) and source_id in sent else None
    return (isinstance(values, dict) and isinstance(field, str) and field in values
            and _whole(span['start']) and _whole(span['end']))


def _selected(ids, sent, count=None):
    """The selected sources' own ids, in the model's order; None unless every one is a distinct selected id."""
    if not isinstance(ids, list) or not 1 <= len(ids) <= MOST_IDS or (count is not None and len(ids) != count):
        return None
    if not all(isinstance(key, str) and key in sent for key in ids) or len(set(ids)) != len(ids):
        return None
    return [sent[key]['id'] for key in ids]


def _span(span, ids, sent, shown):
    """(the span as the server's own values, None): None for the span when it is kept without its highlight. (None,
    the rule's name) when it is wrong."""
    if not isinstance(span, dict) or set(span) != _SPAN_KEYS:
        return None, 'span_shape'
    source_id, field, start, end = span['source_id'], span['field'], span['start'], span['end']
    if not isinstance(source_id, str) or source_id not in ids:
        return None, 'span_source'
    values = sent[source_id].get('values')
    text = values.get(field) if isinstance(field, str) and isinstance(values, dict) else None
    if not isinstance(text, str):
        return None, 'span_field'
    if not (_whole(start) and _whole(end)):
        return None, 'span_offsets'
    if not (0 <= start < end <= len(text) and end - start <= SPAN_LONGEST):
        return None, 'span_bounds'
    showing = shown.get(source_id, sent[source_id]).get('values')
    if not isinstance(showing, dict) or showing.get(field) != text:
        return None, None
    return {'source_id': sent[source_id]['id'], 'field': next(key for key in values if key == field),
            'start': int(start), 'end': int(end)}, None


def _finding(row, sent, shown):
    """(the finding as the server's own values, None) when it checks out; (None, the rule's name) when it is dropped;
    (the finding without its highlight, the rule's name) when only its span points at the wrong place (G-171)."""
    if not isinstance(row, dict) or not set(row) <= _FINDING_KEYS or not {'kind', 'source_ids'} <= set(row):
        return None, 'finding_shape'
    if not isinstance(row['kind'], str) or row['kind'] not in KINDS:
        return None, 'finding_kind'
    kind = KINDS[KINDS.index(row['kind'])]
    ids = _selected(row['source_ids'], sent, _IDS_FOR_KIND[kind])
    if ids is None:
        return None, 'finding_ids'
    span, rule = (None, None) if row.get('span') is None else _span(row['span'], ids, sent, shown)
    if rule and not (rule in _POINTED_WRONG and _names_only_what_was_sent(row['span'], sent)):
        return None, rule
    # With a rule here the span only pointed at the wrong place: it costs the highlight alone, and the rule is counted.
    return {'kind': kind, 'source_ids': ids, 'sources': [shown.get(key, sent[key]) for key in ids], 'span': span}, rule


def _item(row, sent, shown):
    if not isinstance(row, dict) or set(row) != _ITEM_KEYS:
        return None, 'item_shape'
    ids = _selected(row['source_ids'], sent)
    if ids is None:
        return None, 'item_ids'
    return {'source_ids': ids, 'stage': 'preparation', 'sources': [shown.get(key, sent[key]) for key in ids]}, None


def answer_problem(answer):
    """Why the whole answer is dropped, as the rule's name; None when its shape is right."""
    if answer is None:
        return 'answer_missing'   # none kept: the model wrote none, or one too large to keep
    if not isinstance(answer, dict):
        return 'answer_not_an_object'
    if not set(answer) <= _ANSWER_KEYS:
        return 'answer_keys'
    items, findings = answer.get('items', []), answer.get('findings', [])
    if not isinstance(items, list) or not isinstance(findings, list):
        return 'answer_lists'
    if max(len(items), len(findings)) > MOST_ENTRIES:
        return 'answer_size'
    return None


def checked_answer(answer, sent, shown):
    """The model's answer, checked: its items and findings as the server's own values, how many of each were dropped,
    and how many by each rule (each highlight dropped from a kept finding is counted under its rule too); None when its
    shape is wrong as a whole. ``sent`` and ``shown`` map a selected source's id to the source as sent to the model and
    as the screen shows it."""
    if answer_problem(answer):
        return None
    dropped = {}

    def kept(rows, check):
        out = []
        for row in rows:
            value, rule = check(row, sent, shown)
            if rule:
                dropped[rule] = dropped.get(rule, 0) + 1
            if value is not None:
                out.append(value)
        return out

    items, findings = answer.get('items', []), answer.get('findings', [])
    kept_items, kept_findings = kept(items, _item), kept(findings, _finding)
    return {'items': kept_items, 'findings': kept_findings, 'items_dropped': len(items) - len(kept_items),
            'findings_dropped': len(findings) - len(kept_findings), 'dropped': dropped}


def log_check(job_view, sources):
    """One log line per run (lead, #1700, 28 Nov 17:40Z): how many items and findings were dropped, and by which rule
    (each highlight dropped from a kept finding is counted under its rule too, so the rules' counts can add up to more
    than the entries dropped), with no text from the answer, so a model that starts answering in prose shows from
    outside."""
    result = job_view.get('draft_result') if isinstance(job_view, dict) else None
    raw = result.get('care_checklist') if isinstance(result, dict) else None
    if not isinstance(raw, dict) or 'answer' not in raw:
        return   # no answer kept for the check: the run failed, or was parsed with the switch off
    sent = {row['id']: row for row in sources}
    problem = answer_problem(raw['answer'])
    if problem:
        logger.info('care checklist answer dropped whole: job=%s rule=%s', job_view.get('id'), problem)
        return
    checked = checked_answer(raw['answer'], sent, sent)
    logger.info('care checklist answer checked: job=%s items_kept=%d items_dropped=%d findings_kept=%d '
                'findings_dropped=%d dropped_by_rule=%s', job_view.get('id'), len(checked['items']),
                checked['items_dropped'], len(checked['findings']), checked['findings_dropped'],
                json.dumps(checked['dropped'], sort_keys=True))


def pointed(answer, sent, shown):
    """The proposal the screen reads with the switch on: the checked answer beside the barn's own sources."""
    checked = checked_answer(answer, sent, shown)
    return {'items': checked['items'] if checked else [], 'findings': checked['findings'] if checked else [],
            'answer_checked': checked is not None, 'findings_not_shown': bool(checked and checked['findings_dropped']),
            'source_references_valid': checked is not None and checked['items_dropped'] == 0,
            'selected_horse': None, 'selected_dose': None, 'care_applied': False, 'care_performed': False}


def photo_reference(photo):
    """An AI photo extraction, as the read shows it with the switch on: which one, never what its model wrote."""
    if not isinstance(photo, dict):
        return photo
    return {**{key: photo.get(key) for key in ('job_id', 'output_version', 'source_id', 'source_sha256', 'label', 'as_of')},
            'note': PHOTO_NOTE}


def withhold_job(job_view):
    """The job's stored output is the model's own answer, in whatever shape it chose; the screen reads the proposal."""
    if not isinstance(job_view, dict) or 'draft_result' not in job_view:
        return job_view
    return {**job_view, 'draft_result': None}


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
        fail('Select a retained photo extraction from AI Assistant.', 404)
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
    kinds = {row.get('kind') for row in draft.get('findings') or [] if isinstance(row, dict)}   # with the switch on
    result = []
    if original.get('photo'):
        result.append({'id': 'horse_identity', 'message': 'Verify the horse in the photo. The workspace horse is not a photo identification.'})
    groups = {}
    for row in original['sources']:
        groups.setdefault(row['section'], []).append(row)
    if any(len(rows) > 1 for rows in groups.values()) or draft.get('conflicts') or 'conflict' in kinds:
        result.append({'id': 'instruction_conflict', 'message': 'Reconcile the separate care instructions with their authorized owner. No amount or instruction has been selected.'})
    if any(not row.get('as_of') for row in original['sources']):
        result.append({'id': 'source_currentness', 'message': 'Confirm which undated instructions are current and record how you verified them.'})
    if draft.get('missing_information') or draft.get('ambiguities') or kinds & {'unclear', 'missing_detail'}:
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
        sources = withheld_fields([available[key] for key in body.source_ids], clean)
        photo, supplied = withheld_fields(photo, clean), clean(body.supplied_details, None)
        gaps = source_gaps_enabled()
        if gaps:   # the name list: send less (a best-effort list, not a safety claim)
            ignore = horse_words(current['horse_name'])
            sources = [medication_free_source(row, ignore) for row in sources]
            photo = medication_free_photo(photo, ignore)
            supplied = without_medication(supplied, ignore) if isinstance(supplied, str) else supplied
        original = {'schema': SCHEMA, 'horse_context': {'id': horse_id, 'name': clean(current['horse_name'], None), 'is_photo_identification': False},
            'source_version': current['source_version'], 'sources': sources,
            'photo': photo, 'supplied_details': supplied,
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
            prompt=POINT_PROMPT if gaps else 'Propose a private preparation checklist from the separately identified sources. Preserve conflicts, uncertainty and missing schedules. Do not choose a horse, dose, feed amount or authoritative instruction. Preparation is not feeding, administration or performed care. Do not diagnose, prescribe, modify plans, assign people or send anything.'),
            request, actor, care_context=metadata)
        await current_care_actor(self.db, user, horse_id)
        if gaps and isinstance(response, dict) and 'job' in response:
            if not response.get('create_replayed'):   # one log line per run, not per replay
                log_check(response['job'], sources)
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
        gaps = source_gaps_enabled()
        if gaps:   # the model may point; nothing it wrote is shown
            draft = pointed(raw.get('answer') if isinstance(raw, dict) else None, allowed, exact)
        else:
            draft = self.as_before(raw, allowed, exact)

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
            view['original'] = {**original, 'photo': photo_reference(original.get('photo'))}
            view['not_sources'] = not_sources()
            view['model_text_shown'] = False
        return view

    @staticmethod
    def as_before(raw, allowed, exact):
        """The proposal with the switch off, as on main."""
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
        return draft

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
