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
# a request for a dose meets "not read here" rather than a model's answer. A line the model wrote that names a number
# or an amount (see the plain rule below) is not shown, in the proposal or in the AI photo
# extraction's observations as the read shows them, and the job's stored model output is not returned at all. The
# barn's recorded instructions are still shown exactly, amounts included. (The original-source route still serves the
# text exactly as it was sent to the model, as the record of what was sent.)
SOURCE_GAPS_ENV = 'CARE_CHECKLIST_SOURCE_GAPS_ENABLED'
NOT_A_SOURCE_NOTE = "This checklist doesn't read these and chose nothing for them. Record them from their own source."
NOT_SOURCES = (('medication', 'Medication orders and doses'), ('supplements', 'Supplements'),
               ('rehabilitation', 'Rehabilitation and exercise restrictions'))
WITHHELD = 'An AI line that named a number or an amount is not shown. Amounts come only from a recorded source.'
def _words(*names):
    return frozenset(word for name in names for word in name.split())


# The plain rule, read sentence by sentence and word by word (one pass, nothing backtracks). A sentence names a number
# or an amount when it holds:
# - a number the model wrote, digits or a word ("2", "1,250", "two"), unless it is one of these, each narrow:
#   - a clock time (a two-digit hour, a time word before it or am/pm after it, in a line that doesn't mix or dilute;
#     "dilute 1:10" is two numbers);
#   - an hour before am/pm: 1 to 12, or a quarter hour ("8 am", "7.30 pm"; not "25 am" or "0.5 am"). "At 5" and "at
#     7.30" are counts, never hours ("keep her bute at 2");
#   - a date, an ordinal, or a year: after "in", "since" and the like ("in 2024"), or after "the" before a word that
#     names no dose ("the 2024 plan"), and never with a giving verb, a frequency or a change ("from 2000?", "the 2000
#     now", "2000 daily");
#   - a place number, right after the place ("stall 4", "paddock 2 or 3", "stall 4L"; not "in the paddock 2
#     Equioxx").
#   No skip applies across punctuation ("in her stall, 1 bute", "in her stall, 2g") or before a frequency, and a unit
#   right after the number always counts ("2000 IU"). So any count counts, with or without a drug name or a suffix;
# - "half", "a few", "a couple", "a pair", "both" and the like: "half a"/"half an" anything but a length of time
#   ("half a bute", not "half an hour"); after "in", "by", "to" or "on", or before "of" ("cut in half", "a couple of
#   bute"); or with a unit, a giving verb, a frequency or a change in the sentence;
# - "one" after "the", "which" and the like, or before "of", unless it stands for a thing ("the right one", "the one
#   in stall 4", "one of the mares") with no unit in the next few words, giving verb or frequency;
# - "a"/"an"/"another" before a measuring unit, with a giving verb, a dose word, "of"/"per"/"each", a time or a
#   frequency anywhere in the sentence ("a tablet with each meal"), punctuation before it ("grain: a scoop", "bute - a
#   sachet") or a hedge ("typically a scoop"); and "a"/"an" before anything with a giving verb and a frequency ("give
#   her a bute tonight");
# - a percentage of something; or
# - "the whole", "the remaining", "the last" and the like before a dose unit, with a giving verb or a frequency ("give
#   her the whole syringe");
# - a change to a dose or ration, in either order ("taper the dose", "should the grain be reduced?"); halving,
#   doubling or tripling anything ("halve the Equioxx"); or more, less or extra of one after a giving verb.
# Many ordinary questions are hidden by this ("turn out with 2 horses?"), on purpose: a missed dose costs more than a
# hidden question, and every recorded source is shown exactly. Short frequencies are read as "daily" first ("1/day",
# "q12h", "every 12 hours", "t.i.d."), and a period after a known abbreviation ("a tsp. daily", "approx. 2") doesn't
# end the sentence. Not caught: a dose with no number and no measuring unit and no frequency ("a little more
# Equioxx", "give her a bute"), a count written as an hour ("1 AM, 1 PM"), and Roman numerals ("tabs ii").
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
    'ladleful ladlefuls shot shots')
_SINGLE_LETTERS = _words('g l u')   # a unit only right after a number, and not joined on by a hyphen ("4 L-wing")
_A_UNITS = _words('scoop flake cup handful teaspoon tablespoon tsp tbsp sachet slice biscuit wedge measure serving cap '
                  'capful scoopful cupful pound quart ounce pint gallon kilo litre liter bale gram tablet pill capsule '
                  'tube syringe pinch splash dash dollop mug mugful jug ladle ladleful shot')
_FILLERS = _words('full level heaping heaped rounded large small big extra more half quarter of single double triple '
                  'generous good whole second the international coffee')
_NUMBER_WORDS = _words('one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen '
                       'seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred '
                       'thousand million half quarter third dozen couple few once twice pair pairs both several')
_GIVING = _words('give gives giving given gave add adds added offer offers offered soak soaks fill fills put puts use '
                 'uses hang hangs administer administers administered mix mixes top get gets getting receive receives '
                 'receiving need needs have has take takes provide provides provided providing serve serves served serving supply '
                 'supplies supplied apply applies applied pour pours poured sprinkle sprinkles sprinkled taking took '
                 'taken having had got received needed used using mixed mixing hung hanging adding offering eat eats '
                 'eating ate prescribe prescribes prescribed prescribing dispense dispenses dispensed dispensing inject '
                 'injects injected injecting administering')
_FEED = _words('feed feeds fed')    # giving only as a verb: "feed her 2 flakes", never "the 8am feed" or "fed as a flake"
_FEED_OBJECTS = _words('a an another her him them each every the this that his')
_PLACES = _words('stall stalls paddock paddocks pasture pastures barn barns field fields box aisle shelf row wing group '
                 'block room bay pen lot area zone run section gate trailer door')
_MONTHS = _words('jan january feb february mar march apr april may jun june jul july aug august sep sept september oct '
                 'october nov november dec december')
# Doubling, halving, tripling, increasing or decreasing changes any of the broad things; raising, lowering and
# reducing only a dose, ration or grain ("raise the feed bucket", "reduce the hay waste" aren't changes to either).
_CHANGES_BROAD = _words('double doubles doubled doubling halve halves halved halving triple triples tripled tripling '
                        'increase increases increased increasing decrease decreases decreased decreasing')
_CHANGES_NARROW = _words('reduce reduces reduced reducing raise raises raised raising lower lowers lowered lowering '
                         'cut cuts cutting taper tapers tapered tapering drop drops dropped dropping up ups upped bump '
                         'bumps bumped adjust adjusts adjusted adjusting change changes changed changing titrate '
                         'titrates titrated wean weans weaned weaning bring brings')
_CHANGED = _words('dose doses dosage dosages ration rations amount portion grain')
_CHANGED_BROAD = _CHANGED | _words('feed hay bute medication medications meds supplement supplements')
_OF = _words('of per each')
_VAGUE = _words('portion portions percent')   # "a portion of the hay" names no amount
_ORDINALS = _words('st nd rd th')
_CLOCK = re.compile(r'\b(\d{1,2}):(\d{2})(?::\d{2})?\b')
_CLOCK_LEAD = re.compile(r'\b(?:at|by|from|until|till|before|after)\s*$')
_TIME_WORDS = _words('at by from until till before after')   # "at 7.30" is a time when no unit follows
_FREQUENCY = _words('daily twice thrice nightly tonight bid sid tid qid qd qod bd tds qds prn')
_PERIODS = _words('day night morning evening noon')   # a frequency after a, at, per, each or every
_PERIOD_LEADS = _words('a at per each every')
_MEALS = _words('feed feeds feeding feedings meal meals')   # a frequency after each, every or per ("with each feed")
_MEAL_LEADS = _words('each every per')
_NAMED_MEALS = _words('breakfast breakfasts lunch lunches dinner dinners supper suppers')   # "with breakfast", "at dinner"
_NAMED_MEAL_LEADS = _words('with at after before')
_DOSE_WORDS = _words('dose doses dosage dosages ration rations amount amounts')
_WEAK_NUMBERS = _words('half quarter third few couple dozen once twice pair pairs both several')   # with a unit, giving,
# a frequency or a change; "half a"/"a couple of" anything but a length of time ("half a bute", not "half an hour")
_FRACTIONS = _words('half quarter third')
_DURATIONS = _words('hour hours minute minutes second seconds day days night nights week weeks month months year years '
                    'mile miles moment')
_PLACE_ARTICLES = _words('the her his their this that these those each every a an its my your our')   # "in the paddock 2
# Equioxx" names no paddock number
_WEAK_LEADS = _words('in by to on into')   # "cut in half", "on half a bute": a weak number here is a dose
_CUTS = _words('split splits splitting drop drops dropped dropping bring brings bringing cut cuts cutting')
_MULTIPLIED = _words('halve halves halved halving doubled doubling tripled tripling')   # a change to anything
_DETERMINERS = _words('the her his their this that its')   # "double the Equioxx": "double" as a verb
_MODALS = _words('should to we please can could would will i')
_HEDGES = _words('typically usually probably likely normally generally roughly approximately approx about around '
                 'maybe perhaps')   # "typically a scoop"
_YEAR_LEADS = _words('in since from until till by before after') | _MONTHS   # "in 2024", "since 2020"
_YEAR_ARTICLES = _words('the this last next')   # "the 2024 plan": only before a word that names no dose
_YEAR_NOUNS = _words('plan plans season seasons record records vaccination vaccinations schedule schedules show shows '
                     'calendar list rota report reports hay crop intake entry entries foal foals vet visit visits')
_WHOLE = _words('whole full entire remaining last rest other')   # "give her the whole syringe"
_RATIO_WORDS = re.compile(r'\b(?:dilute|diluted|dilution|mix|mixed|mixing|ratio|solution)\b')   # "dilute at 1:10"
_ONE_PRONOUN = _words('of that which who is was are were in on at for or and with to from by she he it they we you has '
                      'had have should will would can could does do did')   # "the one in stall 4", not "the one bute"
# "a"/"an" before any unit with a giving verb or a frequency ("give a bolus", "a packet daily"), except a container or a
# word that names no amount ("does she have a dose recorded?", "use a bucket").
_A_GIVEN = _A_UNITS | (_UNITS - _VAGUE - _words('dose doses unit units measure measures cent percent bag bags bucket '
                                               'buckets bin bins can cans tub tubs bottle bottles'))
_DATE_FOLLOWERS = _words('and or to at for in on until till from next this last when if then before after by')
_MORE = _words('more less extra additional')
_DOTTED = re.compile(r'\b([a-z])\.([a-z])(?:\.([a-z]))?\.?(?![a-z])')   # i.u., m.l., t.i.d. read as iu, ml, tid
_ABBREVIATED = re.compile(r'\b(approx|appx|min|max|est|ca|tsp|tsps|tbsp|tbsps|tbs|lb|lbs|oz|kg|kgs|mg|mgs|mcg|mcgs|ml|mls|'
                          r'qt|qts|pt|pts|gal|cc|ccs|iu|ius|tab|tabs|cap|caps|gm|gms|ltr|ltrs|no|vs|etc)\.(?=\s)')
_PER_DAY = re.compile(r'/\s*(?:day|d|dy)\b')                                  # 1/day, 2x/d
_EVERY = re.compile(r'\bq\s*\d+\s*(?:h|hr|hrs|hour|hours)\b'                 # q12h, q 24 h
                    r'|\bevery\s+(?:other|\d+(?:st|nd|rd|th)?)\s*(?:h|hr|hrs|hours?|days?|nights?|mornings?|evenings?)\b')
_NOT_ONE = _words('the this that which each every right other same new old last first next another any no wrong '
                  'current correct a')   # "the right one" is not a count
_SENTENCE = re.compile(r'[?!\n]|\.(?=\s|$)')
_TOKEN = re.compile(r'(\d+(?:[.,/]\d+)*[½¼¾⅓⅔⅛]?|\.\d+|[½¼¾⅓⅔⅛])([a-zµ%#]*)|([a-zµ]+)|([%#])')


def _sentence_has_amount(sentence):
    tokens = []   # (number?, word, suffix, joined to what follows by a hyphen)
    apart, previous_end = set(), 0   # apart: punctuation between this token and the one before
    for match in _TOKEN.finditer(sentence):
        gap = sentence[previous_end:match.start()]
        if gap.strip():
            apart.add(len(tokens))
        previous_end = match.end()
        joined = match.end() < len(sentence) and sentence[match.end()] == '-'
        if match.group(1):
            tokens.append((True, match.group(1), match.group(2), joined))
        elif match.group(3):
            word = match.group(3)
            tokens.append((word in _NUMBER_WORDS, word, '', joined))
        else:
            tokens.append((False, match.group(4), '', joined))
    words = [token[1] for token in tokens]
    if len(tokens) < 2 and not any(token[0] for token in tokens):
        return False                                                              # one word that isn't a number
    at = lambda k: words[k] if 0 <= k < len(words) else ''
    ordinal = lambda k: 0 <= k < len(tokens) and tokens[k][0] and tokens[k][2] in ('st', 'nd', 'rd', 'th')

    def unit_after(k):
        """The word at k, right after a number (and its filler words), is a unit."""
        word = at(k)
        if word in _SINGLE_LETTERS:
            return not tokens[k][3]
        return word in _UNITS or word in ('%', '#')

    def past_fillers(k, limit=3):
        start = k
        while k < len(tokens) and k < start + limit and (words[k] in _FILLERS or ordinal(k)):
            k += 1
        return k

    def period_at(k):
        """A frequency starts at k: daily, a day, each morning, every feed."""
        return (at(k) in _FREQUENCY or (at(k) in _PERIOD_LEADS and at(k + 1) in _PERIODS)
                or (at(k) in _MEAL_LEADS and at(k + 1) in _MEALS)
                or (at(k) == 'in' and at(k + 1) == 'the' and at(k + 2) in _PERIODS)
                or (at(k) in _NAMED_MEAL_LEADS and at(k + 1) in _NAMED_MEALS)
                or (at(k) == 'with' and any(at(k + d) in _MEALS or at(k + d) in _NAMED_MEALS for d in (1, 2, 3))))

    def hour_shaped(word):
        if word.isdigit():
            return len(word) <= 2 and 1 <= int(word) <= 12
        hour, _, minute = word.partition('.')
        return (len(hour) <= 2 and hour.isdigit() and len(minute) == 2 and minute.isdigit()
                and 1 <= int(hour) <= 23 and minute in ('00', '15', '30', '45'))

    def place_number(k):
        """The number at k numbers a place ("stall 4"), not a count after one ("in the paddock 2 Equioxx")."""
        return at(k - 1) in _PLACES and k not in apart and at(k - 2) not in _PLACE_ARTICLES and not period_at(k + 1)

    giving = any(word in _GIVING or (word in _FEED and (at(i + 1) in _FEED_OBJECTS or (i + 1 < len(tokens) and tokens[i + 1][0])))
                 for i, word in enumerate(words))
    frequency = any(period_at(i) for i in range(len(words)))
    dose_word = any(word in _DOSE_WORDS for word in words)
    changes = [word for i, word in enumerate(words) if not (word == 'double' and tokens[i][3] and at(i + 1) == 'check')]
    if any(word in _CHANGES_BROAD for word in changes) and any(word in _CHANGED_BROAD for word in words):
        return True                                                               # double the feed; should her bute be increased
    if any(word in _CHANGES_NARROW for word in changes) and any(word in _CHANGED for word in words):
        return True                                                               # reduce her grain; lower the dose
    if giving and any(word in _MORE for word in words) and any(word in _CHANGED_BROAD for word in words):
        return True                                                               # give her more grain; get extra feed
    if any(word in _MULTIPLIED for word in changes) or any(
            word in ('double', 'triple') and (i == 0 or at(i - 1) in _MODALS) and at(i + 1) in _DETERMINERS
            and not tokens[i][3] for i, word in enumerate(words)):
        return True                                                               # halve the Equioxx; double the Equioxx
    changing = any(word in _CHANGES_BROAD or word in _CHANGES_NARROW or word in _CUTS for word in changes)
    counted, measure = False, False
    for i, (is_number, word, suffix, joined) in enumerate(tokens):
        measure = measure or word in _UNITS or word in ('%', '#')
        if is_number:
            if word == 'one' and not joined and (at(i - 1) in _NOT_ONE or at(i + 1) == 'of'):
                pronoun = i + 1 >= len(tokens) or i + 1 in apart or at(i + 1) in _ONE_PRONOUN
                if (not pronoun or giving or frequency
                        or any(unit_after(k) for k in range(i + 1, min(i + 5, len(tokens))))):
                    return True                                                   # the one bute; one of her tablets
                continue                                                          # the right one; one of the mares
            if suffix in _ORDINALS:
                continue                                                          # 2nd
            if suffix in ('am', 'pm') or at(i + 1) in ('am', 'pm'):
                if hour_shaped(word):
                    continue                                                      # 8am, 5 pm, 7.30 am
                suffix = ''                                                       # "25 am", "0.5 am" is a count
            if suffix in ('%', '#') or suffix in _UNITS or suffix in _SINGLE_LETTERS:
                if not (suffix in _SINGLE_LETTERS and place_number(i)):            # "stall 4L" is a stall
                    return True                                                   # 5mL, 2g, 10U, 2%, 3#
                continue
            # any other suffix ("1x tube", "1bid", "2bute") is read as the bare number
            if unit_after(i + 1) or unit_after(past_fillers(i + 1)):
                return True                                                       # 5 mL, 2000 IU, 2 big flakes
            rate = period_at(i + 1)                                               # 1 daily, 2 a day, 2000 per day
            if (word.isdigit() and len(word) == 4 and word[:2] in ('19', '20') and at(i + 1) not in _OF
                    and not (giving or frequency or changing)
                    and (at(i - 1) in _YEAR_LEADS or (at(i - 1) in _YEAR_ARTICLES and at(i + 1) in _YEAR_NOUNS))):
                continue                                                          # in 2024, the 2024 plan; not "from 2000"
            # "at 5" and "at 7.30" are counts: only a clock time ("07:00", "at 7:30") or am/pm ("8 am") is an hour
            day = len(word) <= 2 and word.isdigit()
            month_after = (at(i + 1) in _MONTHS and i + 1 not in apart
                           and not (at(i + 1) == 'may' and not (at(i + 2) in _DATE_FOLLOWERS or i + 2 >= len(tokens)
                                                                 or tokens[i + 2][0])))
            if (place_number(i)
                    or (day and ((at(i - 1) in _MONTHS and i not in apart) or month_after))):
                continue                                                          # stall 4, May 3, 24 November
            if at(i - 1) in ('or', 'and', 'to') and i >= 3 and tokens[i - 2][0] and place_number(i - 2) and not rate:
                continue                                                          # paddock 2 or 3, stalls 4 and 5
            if word in _WEAK_NUMBERS:
                if word in _FRACTIONS and at(i + 1) in ('a', 'an'):
                    if at(i + 2) in _DURATIONS:
                        continue                                                  # half an hour, half a day
                    return True                                                   # half a bute
                if at(i - 1) in _WEAK_LEADS or at(i + 1) == 'of':
                    return True                                                   # cut in half; a couple of bute
                counted = True                                                    # half a flake; a couple
                continue
            return True                                                           # 2 Equioxx; on 1 bute; two of them
        if (word in _DETERMINERS and at(i + 1) in _WHOLE and (giving or frequency)
                and at(past_fillers(i + 2)) in _A_GIVEN):
            return True                                                           # give her the whole syringe
        if word in ('a', 'an', 'another'):
            j = past_fillers(i + 1)
            if at(j) in _A_UNITS and (dose_word or i in apart or at(i - 1) in _HEDGES or at(j + 1) in _TIME_WORDS
                                      or at(j + 1) in _PERIODS):
                return True                                                       # grain: a scoop; bute - a sachet; typically a flake
            if at(j) in _A_GIVEN and (giving or frequency):
                return True                                                       # give a scoop; give a bolus; a packet daily
            if giving and frequency and at(j) not in _DURATIONS:
                return True                                                       # give her a bute tonight; an Equioxx daily
            if (at(j) in _A_UNITS or at(j) in _UNITS) and at(j) not in _VAGUE and at(j + 1) in _OF:
                return True                                                       # a pound of pulp, a dose of bute
    return counted and (measure or giving or frequency or changing)             # half a flake; give a couple; cut it by a third


def source_gaps_enabled(env=None):
    return ((os.environ if env is None else env).get(SOURCE_GAPS_ENV) or '').strip().lower() in ('1', 'true', 'yes', 'on')


def _clock(match, ratio=False):
    """A clock time is dropped; a ratio ("dilute 1:10") is kept as two numbers. A time has a two-digit hour, a time
    word before it ("at 7:30") or am/pm after it, in a line that doesn't mix or dilute anything."""
    hour, minute = match.group(1), match.group(2)
    lead = _CLOCK_LEAD.search(match.string, max(0, match.start() - 8), match.start())
    trail = match.string[match.end():match.end() + 4].lstrip()[:2]
    if not ratio and int(hour) <= 23 and int(minute) <= 59 and (len(hour) == 2 or lead or trail in ('am', 'pm')):
        return ' '
    return match.group(0).replace(':', ' : ')


def names_an_amount(text):
    """Whether a line the model wrote names an amount (see the word lists above)."""
    if not isinstance(text, str) or not text:
        return False
    text = _ABBREVIATED.sub(r'\1', _DOTTED.sub(r'\1\2\3', text.lower()))
    ratio = bool(_RATIO_WORDS.search(text))
    text = _CLOCK.sub(lambda match: _clock(match, ratio), _EVERY.sub(' daily', _PER_DAY.sub(' daily', text)))
    return any(_sentence_has_amount(part) for part in _SENTENCE.split(text) if part.strip())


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
