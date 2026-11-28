"""Private checklist proposals in the owning horse Care context.

All model work uses the existing draft-job pipeline. Human review records only
a private review, never a care-plan edit, assignment, dose or performed action.
"""
from copy import deepcopy
from datetime import datetime, timezone
import functools
import hashlib
import json
import os
import re
import unicodedata

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core import care_editor_commands, recovery_care_editors
from core.ai_minor_names import _is_reference, barn_minor_names, redactor, withheld_fields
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


# The plain rule, read sentence by sentence and word by word (one pass, nothing backtracks). A line names a number or
# an amount when it holds any of these (lead, #1700, 24 Nov 06:56Z: any numeral or number word withholds the line):
# - a digit, fraction or numeral the model wrote, in any script ("2", "10mg", "1/4th", "\u215c", "\uff12", "\u4e8c"), or a
#   number word from "zero" or "nought" to "trillions", plural or commonly misspelt ("sevens", "ninteen"), a Roman
#   numeral of two letters or more but "iv" ("ii", "xvii", "iij"), run
#   together, glued to a unit or a suffix ("twentyfive", "fivehundred", "twoml", "twofold", "twobute", "butetwo"),
#   a long one glued to any word ("twentysomething"), spelled a letter at a time ("s-e-v-e-n", "t w o", "(t)(w)(o)")
#   or broken by marks, accents or a line-break hyphen ("twen-ty", "t\u200bwo", "tw\u00f3"): the line is read again
#   with those marks and spaces squeezed out, which can only withhold more. A letter outside a-z after normalising (a
#   Cyrillic or Greek look-alike, a small capital, another script), or a symbol glued to a letter ("f|ve"),
#   withholds the line too; a Latin letter that doesn't decompose ("\u00f8", "\u00e6", "\u0142") is read as its plain
#   letter. The only exception is a clock time with a two-digit hour right after a whole time word ("the 07:00
#   feed", "in by 21:00") in a quiet line: no unit, no giving verb, no medicine and nothing mixed, diluted or in
#   water in it. A stall number, a date, a year, an ordinal, "at 5" and "8 am" all count, so many ordinary questions
#   are hidden ("is the hay net in stall 4?"), on purpose: a missed dose costs more than a hidden question, and
#   every recorded source is shown. A number the model put outside a string is withheld too;
# - "a"/"an"/"another" before a measuring unit, within five words ("a small to medium scoop"), whatever the verb
#   ("toss her a flake", "is a scoop appropriate?"), unless the line asks which form ("a tablet or a paste", "as a
#   flake"; "a scoop or so" and "a flake or a bit more" are amounts), what a measure holds ("how much does a scoop
#   hold?") or which unit is right ("is a pound the right unit?"); and, but for those, "a"/"an"/"another" before a
#   medicine ("give her a bute", "another Equioxx"), a giving verb with a loading or maximum dose, "make it a
#   double" and "give her the lot";
# - "a"/"an" before a dose unit (mL, tab, bolus, packet) at the start of a sentence, after a linking word or a change,
#   in a question about enough, or with a giving or recommending verb ("should it be a mL?", "we recommend a bolus");
#   and before anything with a giving verb and a frequency ("give her a bute tonight");
# - a dose unit with a frequency, after a colon or after a giving verb, describing words between allowed
#   ("Equioxx: tablet daily", "Dewormer: whole tube", "give scoop of grain"); "the whole", "the remaining", "all of"
#   before a dose unit with a giving verb or a frequency ("give her the whole syringe");
# - "half", "a few", "a couple", "both", "once", "a second", "an eighth" and the like: any of them with a medicine ("a
#   second bute"), a fraction with a ration or hay ("half the hay"); "half a" anything but a length of time ("half a
#   bute", not "half an hour"); after "in", "by", "to" or "on", before "of", or after punctuation ("cut in half", "a
#   couple of bute", "bute: half"); or with a unit, a giving or recommending verb, a frequency or a change;
# - a change to a dose, ration or medicine, in either order ("taper the dose", "reduce her bute"); halving,
#   doubling or tripling anything, a pronoun included or after a giving verb ("halve the Equioxx", "double it",
#   "give her double"); or more, less, extra, higher or larger of one ("more grain at night?", "should her dose be
#   higher?").
# Short frequencies are read as "daily" first ("/day", "every other day", "t.i.d."). Only ". ? !" end a sentence, not a
# newline or a period after a known abbreviation ("a tsp. daily"), and a sentence after one starts after punctuation
# ("How much Equioxx? Half."); a medicine or ration anywhere in the line counts for every sentence in it. Not caught,
# and owed before the switch goes on: a one-letter Roman numeral and "iv", also intravenous ("she gets i tab", "give v
# mL", "she gets iv tabs"), pinned in the tests as known limits. ("Give her a bute" and "she gets ii tabs" are caught
# since the twenty-fourth and twenty-fifth reviews.) A count word at the end of a clause counts ("is it a quarter?",
# "is it a couple?", "half or whole"), and a feed counts as a ration ("half the chaff").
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
# A soft measure counts only of a feed or a medicine: "a bit of hay", not "a bit of space"
_SOFT_UNITS = _words('bit bits touch hint hints dusting dustings sprinkling sprinklings')
_A_UNITS = _words('scoop flake cup handful teaspoon tablespoon tsp tbsp sachet slice biscuit wedge measure serving cap '
                  'capful scoopful cupful pound quart ounce pint gallon kilo litre liter bale gram tablet pill capsule '
                  'tube syringe pinch splash dash dollop mug mugful jug ladle ladleful shot bucketful forkful armful '
                  'dessertspoon dessertspoonful wafer dropperful fistful ribbon dropper jugful bowl bowlful caplet '
                  'pouch softgel glug dab inch sprinkle smidgen drizzle squeeze blob mouthful helping '
                  'heap pile lump cube smear sliver palmful kilogram millilitre milliliter packet spoonful syringeful '
                  'vial pump')
_FILLERS = _words('full level heaping heaped rounded large small big extra more half quarter of single double triple '
                  'generous good whole second the international coffee usual normal regular same standard typical')
# Number words that count on their own; the weak ones below count only with context, and both are number words.
_NUMBER_WORDS = _words('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen '
                       'sixteen seventeen eighteen nineteen twenty thirty forty fourty fifty sixty seventy eighty ninety '
                       'ninty hundred thousand million dozen tens twos sixes nil ninteen tweleve hundered nintey twelth '
                       'forteen eigth fith sevan tweny fifity sixtey hunderd thousend milion thirtey eigthy teens '
                       'twenties thirties forties fifties sixties seventies eighties nineties')
# (a plural or ordinal of a longer one, "thousands", "sevens", "zeroth", is read by _spelled below)
_HANDING = _words('give gives giving given gave administer administers administered')   # "give her a bute tonight"
_GIVING = _words('give gives giving given gave add adds added offer offers offered soak soaks fill fills filled filling '
                 'put puts use '
                 'uses hang hangs administer administers administered mix mixes top get gets getting receive receives '
                 'receiving need needs have has take takes provide provides provided providing serve serves served serving supply '
                 'supplies supplied apply applies applied pour pours poured sprinkle sprinkles sprinkled taking took '
                 'taken having had got received needed used using mixed mixing hung hanging adding offering eat eats '
                 'eating ate prescribe prescribes prescribed prescribing dispense dispenses dispensed dispensing inject '
                 'injects injected injecting administering deworm deworms dewormed deworming squeeze squeezes squeezed '
                 'squeezing')
_FEED = _words('feed feeds fed')    # giving only as a verb: "feed her 2 flakes", never "the 8am feed" or "fed as a flake"
_FEED_OBJECTS = _words('a an another her him them each every the this that his')
# Doubling, halving, tripling, increasing or decreasing changes any of the broad things; the narrow changes
# change only a dose, ration or grain ("raise the feed bucket", "reduce the hay waste" aren't changes to either).
_CHANGES_BROAD = _words('double doubles doubled doubling halve halves halved halving triple triples tripled tripling '
                        'treble trebles trebled trebling quadruple quadruples quadrupled quadrupling '
                        'increase increases increased increasing decrease decreases decreased decreasing')
_CHANGES_NARROW = _words('reduce reduces reduced reducing raise raises raised raising lower lowers lowered lowering '
                         'cut cuts cutting taper tapers tapered tapering drop drops dropped dropping up ups upped bump '
                         'bumps bumped adjust adjusts adjusted adjusting change changes changed changing titrate '
                         'titrates titrated wean weans weaned weaning bring brings boost boosts boosted boosting lessen '
                         'lessens lessened lessening step steps scale scales repeat repeats repeated repeating again')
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
# A class of medication after "a" names none ("is she on a supplement?"); a named one does ("a little bute")
_CLASS_WORDS = _words('medication medications meds medicine medicines supplement supplements dewormer dewormers wormer '
                      'wormers sedative sedatives electrolyte electrolytes paste ointment drench vitamin vitamins '
                      'antibiotic antibiotics steroid steroids painkiller painkillers vaccine vaccines tranquilizer '
                      'tranquiliser antihistamine antihistamines')
# A note sent to the model is read for these as well; a model line is not ("is she a legend?", "the quest for hay")
_NOTE_MEDICINES = _MEDICINES | _words('legend quest drug drugs nsaid nsaids vit tms dorm metro salix torb surpass '
                                       'safeguard marquis bose')
_MEDICINE_CODES = re.compile(r'\bb[ -]?12s?\b|\bpen[ -]?g\b')   # vitamin B12, penicillin G   # "reduce
# her bute", "lower her Equioxx"
_FEEDS = _words('chaff pulp beet oats oat pellets pellet alfalfa lucerne haylage mash mashes bran concentrate concentrates '
                'balancer balancers sweetfeed cereal barley corn linseed flax muesli nuts molasses salt garlic')   # "half the chaff"
_CHANGED = _words('dose doses dosage dosages ration rations amount portion grain') | _MEDICINES | _FEEDS
_CHANGED_BROAD = _CHANGED | _words('feed hay')
_OF = _words('of per each')
_VAGUE = _words('portion portions percent')   # "a portion of the hay" names no amount
_FREQUENCY = _words('daily twice thrice nightly tonight weekly monthly fortnightly am pm bid sid tid qid qd qod bd tds '
                     'qds prn')
_PERIODS = _words('day night morning evening noon week month fortnight')   # a frequency after a, at, per, each or every
_PERIOD_LEADS = _words('a at per each every')
_MEALS = _words('feed feeds feeding feedings meal meals')   # a frequency after each, every or per ("with each feed")
_MEAL_LEADS = _words('each every per')
_NAMED_MEALS = _words('breakfast breakfasts lunch lunches dinner dinners supper suppers')   # "with breakfast", "at dinner"
_NAMED_MEAL_LEADS = _words('with at after before')
_WEAK_NUMBERS = _words('second eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth '
                        'nineteenth twentieth hundredth '
                        'half quarter third few couple once twice thrice pair pairs both several fourth fifth sixth '
                        'seventh eighth ninth tenth fourths fifths sixths sevenths eighths ninths tenths halves quarters '
                        'thirds bid tid qid sid qd bd tds qds od single seconds')   # with a unit,
_NUMBER_WORDS = _NUMBER_WORDS | _WEAK_NUMBERS | _words('billion trillion nought naught twelfths thirtieth fortieth '
                                                        'fiftieth sixtieth seventieth eightieth ninetieth hundredths '
                                                        'thousandth millionth billionth')   # rare enough to count alone
_OTHER_LANGUAGES = _words('uno una dos tres cuatro cinco seis siete ocho nueve diez doce veinte cien mil une deux trois '
                          'quatre cinq huit neuf dix onze douze vingt mille eine eins zwei drei vier funf sechs sieben '
                          'acht neun zehn zwolf zwanzig hundert tausend')   # "dar dos tazas"; not "sept", a month
_ROMAN = re.compile(r'(?=[ivxj]{2})x{0,3}(?:ix|iv|v?i{0,3}j?)')   # "ii", "xvii", "iij"; not "i", "v" or "iv"
_FRACTIONS = _words('half quarter third fourth fifth sixth seventh eighth ninth tenth halves quarters thirds fourths '
                    'fifths sixths sevenths eighths ninths tenths twelfths')
_DURATIONS = _words('hour hours minute minutes second seconds day days night nights week weeks month months year years '
                    'mile miles moment')
_WEAK_LEADS = _words('in by to on into at says say said reads')   # "stay at half", "the plan says a quarter"   # "cut in half", "on half a bute": a weak number here is a dose
_CUTS = _words('split splits splitting drop drops dropped dropping bring brings bringing cut cuts cutting')
_MULTIPLIED = _words('halve halves halved halving doubles doubled doubling triples tripled tripling trebles trebled '
                     'trebling quadruples quadrupled '
                     'quadrupling')   # a change to anything
_DETERMINERS = _words('the her his their this that its it them him')   # "double the Equioxx": "double" as a verb
_MODALS = _words('should to we please can could would will i')
_WHOLE = _words('whole full entire remaining last rest other remainder leftover max maximum minimum loading')   # "give her the whole syringe"
_RATIO_WORDS = re.compile(r'\b(?:dilut\w*|mix\w*|ratios?|solutions?|water|saline|to|blend\w*|split\w*)\b')   # "betadine 10:20 in warm water"
# Number words run together, alone or before a unit ("twentyfive", "fivehundred", "twoml"), longest first.
_JOINERS = _words('and a point')   # "onehundredandfive", "twopointfive"
_LINKS = _words('is was are were be been being on to')   # "bute is a sachet", "keep her on a tablet"
_QUESTION_LEADS = _words('is was are were would could should will can')   # "is a pound the right unit?" asks
_ENOUGH = _words('enough sufficient plenty too ok okay fine safe')   # "is a gram enough?" names one
_RECOMMEND = _words('suggest suggests suggested recommend recommends recommended try tries trying start starts starting '
                    'begin begins aim limit limits consider considering')   # "we recommend a tablet"
_SMALL = _words('bit little touch slightly over tad smidge')   # "a flake or a bit (more)" adds to the amount
_PHRASE_BREAKS = _words('or and of the a an to in on with for at by from is are was were be')
_LONGEST = 8000   # longer than any model line, even after NFKD: withheld unread
_A_GIVEN = _A_UNITS | (_UNITS - _VAGUE - _words('dose doses unit units measure measures cent percent bag bags bucket '
                                               'buckets bin bins can cans tub tubs bottle bottles amount amounts net nets '
                                               'haynet haynets bit bits touch hint hints dusting dustings sprinkling '
                                               'sprinklings '
                                               'quantity quantities'))   # "an amount of grain" still counts
_MORE = _words('more less extra additional higher larger bigger greater heavier stronger smaller')   # a change
# A word spelled out a letter at a time ("i.u.", "t.i.d.", "s-e-v-e-n") is read joined. Each letter must stand alone,
# so a run that ends in a longer word stops before it; nothing backtracks.
_DOTTED = re.compile(r'\b[a-z](?![a-z])(?:[.\-][a-z](?![a-z]))+\.?')
_ABBREVIATED = re.compile(r'\b(approx|appx|min|max|est|ca|tsp|tsps|tbsp|tbsps|tbs|lb|lbs|oz|kg|kgs|mg|mgs|mcg|mcgs|ml|mls|'
                          r'qt|qts|pt|pts|gal|cc|ccs|iu|ius|tab|tabs|cap|caps|gm|gms|ltr|ltrs|no|vs|etc)\.(?=\s)')
_PER_DAY = re.compile(r'/\s*(?:day|d|dy)\b')                                  # 1/day, 2x/d
_EVERY = re.compile(r'\bq\s*\d+\s*(?:h|hr|hrs|hour|hours)\b'                 # q12h, q 24 h
                    r'|\bevery\s+(?:other|\d+(?:st|nd|rd|th)?)\s*(?:h|hr|hrs|hours?|days?|nights?|mornings?|evenings?)\b')
_EVERY_ORDINAL = re.compile(r'\bevery\s+(?:second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\s+'
                            r'(?:h|hr|hrs|hours?|days?|nights?|mornings?|evenings?|weeks?|months?|feeds?|meals?)\b')
_SENTENCE = re.compile(r'[?!]|\.(?=\s|$)')   # a newline is a space: "give her a\nscoop" is one sentence
_CLOCK = re.compile(r'(?<!\d)(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?!\d)')   # 07:00, 17:30:00
_LETTERS = re.compile(r'[a-z]+')
_DIGIT = re.compile(r'\d')   # any script: NFKD first turns fractions, fullwidth and superscript digits into digits
_TOKEN = re.compile(r'([a-z]+)|([%#])')

# A two-digit clock time is a time only in a line with none of these ("confirm the 07:00 feed", not "give 10:00 g").
_LOUD = _UNITS | _A_UNITS | _GIVING | _MEDICINES | _words('g l u mcg dosing dosed medicate medicated treat treated')
_TIME_LEADS = _words('the at by until till before after from')   # "the 07:00 feed", "in by 21:00"
_SPELLED = (_NUMBER_WORDS - _words('bid tid qid sid qd bd tds qds od')) | _words('first') | _JOINERS   # not "tid" + "bit"
_PARTS_BY_LETTER = {letter: sorted(part for part in _SPELLED if part[0] == letter) for letter in {p[0] for p in _SPELLED}}
_LONG_NUMBERS = sorted(word for word in _NUMBER_WORDS - _words('tens naught nought')   # not "tense", "naughty"
                       if len(word) >= 4 and word not in _WEAK_NUMBERS)
# Invisible characters that aren't marks: Hangul fillers, the braille blank, and other default-ignorable code points.
_FILLER_CHARS = frozenset('\u115f\u1160\u3164\uffa0\u2800\u034f\u17b4\u17b5\u180e')
# The dose units "a" names on its own ("If colicky: a cc IV", "is the dose a cc?"); not a container or an object
_DOSE_UNITS = _words('ml mls cc ccs mg mgs mcg g gm gms gram grams kg tab tabs tablet tablets cap caps capsule capsules pill '
                     'pills caplet caplets softgel softgels bolus boluses sachet sachets packet packets tube tubes syringe '
                     'syringes syringeful iu ius scoop scoops scoopful flake flakes cup cups cupful tsp tbsp teaspoon '
                     'tablespoon teaspoonful tablespoonful pump pumps puff puffs vial vials dropperful squirt squirts')
_SUBJECTS = _words('she he it they we you the her his its turnout feeding everyone')   # "once she is in"
_TACK = _words('sheet sheets chaps pad pads cheek cheeks')   # "a quarter sheet", "half chaps", "a half cheek snaffle"
_HAY_LIKE = _words('hay')
_WHOLE_DOSES = _words('dose doses ration rations')   # "give the full dose"
_MEDICINE_ONLY = _words('single')   # a count only beside a medicine: "a single bute", not "a single dose recorded"
_OBJECT_WORDS = _words('her him them it each every the horse mare gelding pony')   # "give her scoop of grain"
_GLUED = _words('fold ish x times')   # "twofold", "twox", "twotimes"
_REST_LONGEST = max(len(word) for word in _UNITS | _GLUED | _CHANGED_BROAD)
# The squeezed copy joins a word written with marks or spaces inside it ("twen-ty", "t w o", "s\u2013e\u2013v\u2013e\u2013n",
# "(t)(w)(o)"); it is read as well as the line, so it can only withhold more.
_HYPHEN_BREAK = re.compile(r'(?<=[a-z])-[ \t]*\n[ \t]*(?=[a-z])')
_MARK_IN_WORD = re.compile(r'(?<=[a-z])[^\sa-z0-9.!?]+(?=[a-z])')   # "twen,ty", "se'ven", "s;e;v;e;n"
_SPACED_LETTERS = re.compile(r'\b[a-z](?: [a-z]\b)+')
_LATIN = str.maketrans({'\u00f8': 'o', '\u00e6': 'ae', '\u0153': 'oe', '\u0142': 'l', '\u00df': 'ss', '\u0111': 'd',
                        '\u00f0': 'd', '\u00fe': 'th', '\u0131': 'i', '\u0127': 'h', '\u0167': 't', '\u0140': 'l', '\u014b': 'n'})
_FOREIGN_LETTER = re.compile(r'[^\W\d_a-z]')   # after normalising, a letter outside a-z: a look-alike or another script
_HAY_THINGS = _words('net nets waste bucket buckets feeder feeders rack racks bag bags')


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


def _sentence_has_amount(sentence, after_break=False, line_medicine=False, line_ration=False):
    """Whether a sentence with no digit in it names an amount (see the plain rule above)."""
    tokens = []   # (number word?, word, joined to what follows by a hyphen)
    apart, previous_end = set(), 0   # apart: punctuation between this token and the one before
    for match in _TOKEN.finditer(sentence):
        if sentence[previous_end:match.start()].strip() or (after_break and not tokens):
            apart.add(len(tokens))   # punctuation before it, or the sentence before ("How much Equioxx? Half.")
        previous_end = match.end()
        joined = match.end() < len(sentence) and sentence[match.end()] == '-'
        word = match.group(1) or match.group(2)
        tokens.append((word in _NUMBER_WORDS or word in _OTHER_LANGUAGES or (word != 'iv' and _ROMAN.fullmatch(word)) or _spelled(word) or _glued_to_medicine(word), word, joined))
    words = [token[1] for token in tokens]
    if len(tokens) < 2 and not any(token[0] or token[1] in _MULTIPLIED for token in tokens):
        return False                                                              # one word that isn't a number
    at = lambda k: words[k] if 0 <= k < len(words) else ''

    def past_fillers(k, limit=3):
        start = k
        while k < len(tokens) and k < start + limit and words[k] in _FILLERS:
            k += 1
        return k

    def period_at(k):
        """A frequency starts at k: daily, a day, each morning, every feed, with breakfast."""
        return (at(k) in _FREQUENCY or (at(k) in _PERIOD_LEADS and at(k + 1) in _PERIODS)
                or (at(k) in _MEAL_LEADS and at(k + 1) in _MEALS)
                or (at(k) == 'in' and at(k + 1) == 'the' and at(k + 2) in _PERIODS)
                or (at(k) in _NAMED_MEAL_LEADS and at(k + 1) in _NAMED_MEALS)
                or (at(k) == 'with' and any(at(k + d) in _MEALS or at(k + d) in _NAMED_MEALS for d in (1, 2, 3))))

    handing = any(word in _HANDING for word in words)
    giving = any(word in _GIVING or (word in _FEED and (at(i + 1) in _FEED_OBJECTS or (i + 1 < len(tokens) and tokens[i + 1][0])))
                 for i, word in enumerate(words))
    frequency = any(period_at(i) for i in range(len(words)))
    changes = [word for i, word in enumerate(words) if not (word == 'double' and tokens[i][2] and at(i + 1) == 'check')]
    if any(word in _CHANGES_BROAD for word in changes) and any(word in _CHANGED_BROAD for word in words):
        return True                                                               # double the feed; should her bute be increased
    if any(word in _CHANGES_NARROW for word in changes) and (any(word in _CHANGED for word in words) or (
            any(word in _HAY_LIKE for word in words) and any(word in ('her', 'his') for word in words)
            and any(word in _CHANGES_NARROW and word != 'again' for word in changes)   # "her hay again" is a routine
            and not any(word in _HAY_THINGS for word in words))):
        return True                                                               # reduce her grain; taper the dose
    if any(word in _MORE and any(at(k) in _CHANGED_BROAD for k in range(i - 2, i + 3)) for i, word in enumerate(words)):
        return True                                                               # more grain at night?; less bute
    if any(word in _MULTIPLIED for word in changes) or any(
            word in ('double', 'triple', 'treble', 'quadruple') and (giving or at(i + 1) in ('it', 'them', 'that', 'this')
                                                                     or ((i == 0 or at(i - 1) in _MODALS)
                                                                         and at(i + 1) in _DETERMINERS))
            and not tokens[i][2] for i, word in enumerate(words)):
        return True                                                               # halve the Equioxx; double the Equioxx
    changing = any(word in _CHANGES_BROAD or word in _CHANGES_NARROW or word in _CUTS for word in changes)
    recommending = any(word in _RECOMMEND for word in words)
    medicine = line_medicine or any(word in _MEDICINES for word in words)
    medicine_or_ration = medicine or line_ration or any(word in _CHANGED_BROAD for word in words)

    def after_fillers(k):
        """Where the describing words before k start ("whole tube", "full sachet"), at most three back."""
        start = k
        while k > 0 and start - k < 4 and (words[k - 1] in _FILLERS or words[k - 1] in _OBJECT_WORDS):
            k -= 1
        return k

    def past_owners(k):
        while at(k) in ('of', 'the', 'her', 'his') or at(k) in _FILLERS:
            k += 1
        return k   # "all of her bute", "all the Equioxx"

    def after_fillers_apart(k):
        return after_fillers(k) in apart   # "Dewormer: whole tube", "Bute: full sachet"

    def unit_ahead(k):
        """The unit "a"/"an" names: the first within five words ("a medium scoop", "a small to medium scoop", "a
        level or heaped scoop"), stopping where another phrase starts ("a bag or a net"); otherwise the word after any
        fillers."""
        for d in range(8):
            word = at(k + d)
            if word in _UNITS or word in _A_UNITS:
                return k + d
            if word == '' or (word in _PHRASE_BREAKS
                              and not (word in ('to', 'or') and at(k + d + 1) not in ('a', 'an', 'another', ''))):
                break
        return past_fillers(k)
    counted, measure = False, False
    for i, (is_number, word, joined) in enumerate(tokens):
        measure = measure or (word in _UNITS and (word not in ('can', 'cans') or at(i + 1) == 'of'
                                                   or at(i - 1) in ('a', 'an', 'the', 'per', 'each'))) or word in ('%', '#')
        if word == 'once' and i == 0 and at(1) in _SUBJECTS:
            continue                                                              # once she is in, ...
        if word in ('single', 'double', 'triple', 'treble') and at(i + 1) in _A_GIVEN:
            return True                                                           # single scoop?; double flake
        if word == 'halfway' and giving:
            return True                                                           # fill the haynet halfway
        if is_number and word in _WEAK_NUMBERS and not medicine and at(i + 1) != 'of' and (
                at(i + 1) in _TACK or (word == 'quarters' and at(i - 1) in ('her', 'his', 'its', 'hind'))):
            continue                                                              # a quarter sheet; half chaps; her quarters
        if is_number:
            if word not in _WEAK_NUMBERS:
                return True                                                       # one bute; two Equioxx; a dozen
            if word in _MEDICINE_ONLY:
                if medicine:
                    return True                                                   # a single bute; Bute: nil
                continue
            if at(i + 1) == 'cut' and at(i - 1) in ('or', 'a', 'the', 'is', 'on'):
                continue                                                          # second cut hay
            if (word in _FRACTIONS and at(i + 1) in ('a', 'an') and at(i + 2) in _DURATIONS
                    and at(i + 3) not in ('s', 'worth', 'supply', 'of', 'dose', 'ration')):
                continue                                                          # half an hour, half a day
            if (word in _FRACTIONS and medicine_or_ration) or medicine:
                return True                                                       # half the Equioxx; a third of her ration
            if word in _FRACTIONS and at(i + 1) in ('a', 'an'):
                return True                                                       # half a bute
            if word != 'second' and (at(i + 1) == '' or i + 1 in apart or (word in _FRACTIONS and at(i + 1) == 'or')):
                return True                                                       # is it a quarter?; a couple?; half or whole
            if (at(i - 1) in _WEAK_LEADS or at(i + 1) == 'of' or i in apart
                    or (at(i - 1) in ('a', 'an') and (i == 1 or i - 1 in apart
                                                      or (at(i - 2) in _WEAK_LEADS and word not in ('pair', 'pairs'))))
                    or any(at(i + d) in _ENOUGH or at(i + d) in ('right', 'correct') for d in (1, 2))):
                return True                                                       # cut in half; a couple of bute; bute: half
            counted = True                                                        # half a flake; a couple
            continue
        if (word in _DETERMINERS and at(i + 1) in _WHOLE and (giving or frequency or i in apart or i == 0)
                and (at(past_fillers(i + 2)) in _A_GIVEN or at(past_fillers(i + 2)) in _WHOLE_DOSES
                     or at(past_fillers(i + 2)) in _MEDICINES)):
            return True                                                           # give her the whole syringe
        if word in _DETERMINERS and at(i + 1) in ('whole', 'full', 'entire') and at(past_fillers(i + 2)) in _A_GIVEN:
            return True                                                           # is it the whole tube?
        if word == 'the' and at(past_fillers(i + 1)) == 'lot' and giving:
            return True                                                           # give her the lot
        if (word == 'all' and at(i + 1) in ('of', 'the', 'her', 'his') and (giving or frequency)
                and (at(past_owners(i + 1)) in _A_GIVEN or at(past_owners(i + 1)) in _MEDICINES)):
            return True                                                           # give all of the tube
        if word in _A_GIVEN and (frequency or after_fillers_apart(i) or at(after_fillers(i) - 1) in _GIVING):
            return True                                                           # Equioxx: tablet daily; Dewormer: tube.
        if word in ('a', 'an', 'another'):
            j = unit_ahead(i + 1)
            # A measuring unit after "a" is an amount, whatever the verb ("toss her a flake", "is a scoop appropriate?"),
            # except where the line asks which form or what a measure holds.
            choice = (at(j + 1) == 'or' and at(j + 2) in ('a', 'an')   # "a tablet or a paste", not "a scoop or so"
                      and not any(at(j + d) in _SMALL for d in (3, 4, 5)))   # or "or a bit (more)"; "more" is a change
            form = (choice or at(i - 1) == 'as' or at(j + 1) in ('hold', 'holds')
                    or (at(j + 1) == 'the' and at(j + 2) in ('right', 'correct') and at(j + 3) == 'unit'))
            if at(j) in _A_UNITS and not form:
                return True                                                       # toss her a flake; measure out a scoop
            if not form and at(i - 1) != 'or' and (
                    any(at(i + d) in _MEDICINES and (at(i + d) not in _CLASS_WORDS or at(i + d - 1) == 'of') for d in (1, 2, 3, 4)) or (giving and j > i + 1 and at(j) in _WHOLE_DOSES)
                    or (at(i + 1) in ('double', 'triple', 'treble') and at(i + 2) == '')):
                return True                                                       # another bute; a loading dose; make it a double
            question = at(i - 1) in _QUESTION_LEADS and (i == 1 or i - 1 in apart)
            linked = (any(at(j + d) in _ENOUGH for d in (1, 2, 3)) if question
                      else i == 0 or i in apart   # "If colicky: a cc IV"
                      or at(i - 1) in _LINKS or at(i - 1) in _CHANGES_NARROW or at(i - 1) in _CUTS)
            if at(j) in _DOSE_UNITS and at(j + 1) == '' and not form:
                return True                                                       # is the dose a cc?; Bute: a tab
            if (at(j) in _A_UNITS or at(j) in _A_GIVEN) and not choice and linked and (at(j) in _DOSE_UNITS or i not in apart):
                return True                                                       # a sachet is usual; bute is a sachet; is a gram enough?
            if at(j) in _A_GIVEN and (giving or recommending):
                return True                                                       # give a scoop; give a bolus; we recommend a tablet
            if frequency and (at(j) in _UNITS or at(j) in _A_UNITS):
                return True                                                       # a bucket a day; a full net at night
            if handing and frequency and at(j) not in _DURATIONS:
                return True                                                       # give her a bute tonight; an Equioxx daily
            if word == 'another' and (at(j) in _WHOLE_DOSES or at(i + 1) in _WHOLE_DOSES):
                return True                                                       # another dose
            if (at(j) in _A_UNITS or at(j) in _UNITS) and at(j) not in _VAGUE and (
                    at(j + 1) in _OF or (at(j + 1) == 'full' and at(j + 2) in _OF)) and (
                    at(j) not in _SOFT_UNITS or any(at(j + d) in _CHANGED_BROAD or at(j + d) in _MEDICINES for d in (2, 3))):
                return True                                                       # a pound of pulp, a dose of bute
    return counted and (measure or giving or frequency or changing or recommending)   # half a flake; try half


def source_gaps_enabled(env=None):
    return ((os.environ if env is None else env).get(SOURCE_GAPS_ENV) or '').strip().lower() in ('1', 'true', 'yes', 'on')


def _quiet(text):
    """A line where a two-digit clock time can be a time: no unit, single-letter unit or micro sign, no giving verb
    ("feed her" included), no medicine, and nothing mixed or diluted anywhere in it ("confirm the 07:00 feed", not "give
    10:00 g")."""
    words = _LETTERS.findall(text)
    fed = any(word in _FEED and k + 1 < len(words) and words[k + 1] in _FEED_OBJECTS for k, word in enumerate(words))
    return not (set(words) & _LOUD or fed or '\u03bc' in text or _RATIO_WORDS.search(text))


def _clock_time(match):
    """A two-digit clock time right after a time word is a time ("the 07:00 feed", "at 07:30"); any other is numbers."""
    text, k = match.string, match.start()
    while k > 0 and not text[k - 1].isalnum():   # the spaces or marks between: each run is passed once
        k -= 1
    j = k
    while j > 0 and text[j - 1].isalpha() and k - j <= 6:   # up to seven letters, longer than any time word: "wheat"
        j -= 1                                              # stays "wheat", never just its "at"
    return ' ' if text[j:k] in _TIME_LEADS else match.group(0)


def names_an_amount(text, horse_name=None):
    """Whether a line the model wrote names a number or an amount (see the plain rule above)."""
    if not isinstance(text, str) or not text:
        return False
    if any(ord(ch) > 127 and unicodedata.numeric(ch, None) is not None for ch in text):
        return True                                                               # a numeral in any script: \u215c, \u4e8c, \u2161
    text = unicodedata.normalize('NFKD', text)                                    # letters apart from their marks
    if len(text) > _LONGEST:
        return True
    # invisible and combining marks go after lower(), which can add one (\u0130): "tw\u00f3", "t\u200bwo" read as "two",
    # and "r\u200bug" as "rug", not "r" and the unit "ug"
    text = ''.join(ch for ch in text.lower()
                   if unicodedata.category(ch) not in ('Cf', 'Mn', 'Mc', 'Me') and ch not in _FILLER_CHARS)
    text = text.translate(_LATIN)                                                 # "Bj\u00f8rn", "\u00c6gir", "\u0141ucja"
    name = _plain(horse_name)
    if name and _FOREIGN_LETTER.search(name):
        text = text.replace(name, ' ')   # the horse's own name in another script ("\u82b1\u5b50") is not a look-alike
    if _FOREIGN_LETTER.search(text) or _symbol_in_a_word(text):
        return True                                                               # a look-alike, another script, "f|ve"
    squeezed = _SPACED_LETTERS.sub(lambda match: match.group(0).replace(' ', ''),
                                   _MARK_IN_WORD.sub('', _HYPHEN_BREAK.sub('', text)))
    letters = _LETTERS.findall(squeezed)
    if any(a + b in _NUMBER_WORDS for a, b in zip(letters, letters[1:])):
        return True                                                               # a number word split by a space: "twen ty"
    return _reads_as_amount(text) or (squeezed != text and _reads_as_amount(squeezed))


def _plain(text):
    """Text read the way names_an_amount reads a line: NFKD, lower case, no marks, plain Latin letters."""
    if not isinstance(text, str) or not text.strip():
        return ''
    text = ''.join(ch for ch in unicodedata.normalize('NFKD', text).lower()
                   if unicodedata.category(ch) not in ('Cf', 'Mn', 'Mc', 'Me') and ch not in _FILLER_CHARS)
    return text.translate(_LATIN).strip()


def _symbol_in_a_word(text):
    """A symbol glued to a letter ("f|ve", "tw\u25cb", "tw\u00bf"): letters don't need one, so the line is withheld. Quotes,
    dashes and brackets are ordinary; NFKD has already turned an ellipsis into dots."""
    for k, ch in enumerate(text):
        if ch in '|~^\\' or (ord(ch) > 127 and ch not in '\u00ae\u00a9'   # "Purina\u00ae" is ordinary
                                 and unicodedata.category(ch) in ('Sm', 'Sc', 'Sk', 'So', 'Po')):
            if (k and text[k - 1].isalpha()) or (k + 1 < len(text) and text[k + 1].isalpha()):
                return True
    return False


def _reads_as_amount(text):
    """The rest of the reading, once the line is normalised; it runs on the line and on its squeezed copy."""
    text = _ABBREVIATED.sub(r'\1', _DOTTED.sub(lambda match: re.sub(r'[.\-]', '', match.group(0)), text))
    if _CLOCK.search(text) and _quiet(text):
        text = _CLOCK.sub(_clock_time, text)                                      # the 07:00 feed
    if _DIGIT.search(text) or _EVERY_ORDINAL.search(text):
        return True                                                               # any digit; "every second day"
    text = _EVERY.sub(' daily', _PER_DAY.sub(' daily', text))
    line = set(_LETTERS.findall(text))
    line_medicine, line_ration = bool(line & _MEDICINES), bool(line & _CHANGED_BROAD)
    parts = _SENTENCE.split(text)
    return any(_sentence_has_amount(part, n > 0, line_medicine, line_ration)
               for n, part in enumerate(parts) if part.strip())


def _withhold_strings(value, counter=None, own=(), horse_name=None):
    """Every string value a model wrote, wherever it sits: lists and objects are walked, other values kept (keys are the
    lane's own field names, which the normaliser fixes). Each line
    withheld adds one to counter[0], so the reader is told how many, never the lines."""
    if isinstance(value, str) or (isinstance(value, (int, float)) and not isinstance(value, bool)):
        if isinstance(value, str) and (value in own   # the lane's own not-sent marker in what it sent, as it is
                                       or (not names_an_amount(value, horse_name) and not _copies_a_notice(value))):
            return value
        if counter is not None:
            counter[0] += 1
        return WITHHELD                                                           # a number outside a string counts too
    if isinstance(value, list):
        return [_withhold_strings(row, counter, own, horse_name) for row in value]
    if isinstance(value, dict):
        return {key: _withhold_strings(row, counter, own, horse_name) for key, row in value.items()}
    return value


def _copies_a_notice(text):
    """A model line that copies this lane's own notice would read as one, without the AI label; it is withheld too."""
    return WITHHELD in text or MEDICATION_NOT_SENT in text or AMOUNT_NOT_SENT in text


# The first guard, for free text (the twenty-fifth to twenty-eighth reviews): with the switch on, nothing that names a
# medication is sent, and its dose may sit anywhere near the name: in the same note, the next note, the next source,
# or the next photo observation ("Banamine if colicky" in one, "If colicky: 10 mL IV" in another). So when anything
# selected names one, no note or observation anywhere in the selection that names a medication or an amount is sent,
# an observation goes whole, and a source that names one keeps no numbers. The horse's own name is never read as one
# (a horse may be called Ace). The medication list is a word list, so a name it doesn't know is still sent.
MEDICATION_NOT_SENT = '[Not sent to this checklist: a line that names a medication. Record medication from its own source.]'
AMOUNT_NOT_SENT = ('[Not sent to this checklist: an amount, left out because a medication is named elsewhere in this '
                   'selection. The recorded source has it.]')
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
    if words & ignore & _NOTE_MEDICINES and names_an_amount(text):
        return True   # the horse's name is a medication's, and the note names an amount: "Legend 4 mL IV monthly"
    words -= ignore
    return any(word in _NOTE_MEDICINES or any(stem in _NOTE_MEDICINES and stem not in _CLASS_WORDS for stem in _stems(word))
               or _glued_to_medicine(word)
               or any(word.startswith(unit) and word[len(unit):] in _MEDICINES for unit in _SHORT_UNITS)
               for word in words)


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
        return AMOUNT_NOT_SENT
    if isinstance(value, list):
        return [_replaced(row, pick, numbers) for row in value]
    if isinstance(value, dict):
        return {key: row if _is_reference(key) else _replaced(row, pick, numbers) for key, row in value.items()}
    return value


def _left_out(text, ignore):
    """The marker for a note left out when the selection names a medication, saying why; None when it is sent."""
    if len(text) > _NOTE_LONGEST:
        return None   # refused as too large before anything is sent
    if names_a_medication(text, ignore):
        return MEDICATION_NOT_SENT
    return AMOUNT_NOT_SENT if names_an_amount(text) else None


def medication_free_source(row, ignore=frozenset(), any_medication=False):
    """When anything sent names a medication, no note in this source that names a medication or an amount is sent
    ("Banamine if colicky" in one, "If colicky: 10 mL IV" in the next, or in the next source). A source that names one
    itself keeps no numbers either ("Bute powder", 2, "g"). Its other notes are sent as written."""
    own = any(names_a_medication(text, ignore) for text in _texts(row.get('values')))
    if not (own or any_medication):
        return row
    return {**row, 'values': _replaced(row.get('values'), lambda text: _left_out(text, ignore), numbers=own)}


def medication_free_photo(photo, ignore=frozenset(), any_medication=False):
    """A photo observation that names a medication is not sent at all, uncertainties included; when anything sent names
    one, neither is an observation that names an amount (the bottle in one observation, its label in the next)."""
    if not isinstance(photo, dict) or not isinstance(photo.get('observations'), list):
        return photo
    named = any_medication or any(names_a_medication(text, ignore) for text in _texts(photo['observations']))
    return {**photo, 'observations': [_observation_sent(row, ignore, named) for row in photo['observations']]}


def _observation_sent(row, ignore, named):
    """An observation as sent: whole, or one short marker saying why (its other fields are not sent)."""
    texts = [text for text in _texts(row) if len(text) <= _NOTE_LONGEST]
    if any(names_a_medication(text, ignore) for text in texts):
        return {'text': MEDICATION_NOT_SENT, 'uncertainties': []}
    if named and any(names_an_amount(text) for text in texts):
        return {'text': AMOUNT_NOT_SENT, 'uncertainties': []}
    return row


def _stems(word):
    """What is left without a common ending: "butes", "banamined", "tranqed", "equioxxing", "buting" (a dropped e),
    "butex". A class word's ending is not read: "supplemented" and "drenched" are ordinary."""
    for ending in ('s', 'es', 'd', 'ed', 'ing', 'x'):
        if word.endswith(ending) and len(word) > len(ending) + 2:
            yield word[:-len(ending)]
            if ending == 'ing':
                yield word[:-3] + 'e'


def without_medication(text, ignore=frozenset()):
    """The marker in place of a note that names a medication; any other note as written. A note longer than the
    selection allows is left for that check to refuse, unread."""
    if len(text) > _NOTE_LONGEST:
        return text
    return MEDICATION_NOT_SENT if names_a_medication(text, ignore) else text


def horse_words(horse_name):
    """The words of the horse's own name, never read as a medication; a name that isn't text has none."""
    name = horse_name if isinstance(horse_name, str) else ''
    return frozenset(_LETTERS.findall(unicodedata.normalize('NFKD', name).lower()))


def withhold_amounts(draft, counter=None, horse_name=None):
    """The proposal: the model's own words are read; an item's sources and their ids are the barn's record, left
    exact."""
    out = {key: (_withhold_strings(value, counter, horse_name=horse_name) if key != 'items' else value)
           for key, value in draft.items()}
    out['items'] = [{**item, **{key: _withhold_strings(value, counter, horse_name=horse_name) for key, value in item.items()
                                if key not in ('sources', 'source_ids')}}
                    for item in draft.get('items', [])]
    return out


def withhold_job(job_view):
    """The job's stored output is the model's own answer, in whatever shape it chose; the screen reads the proposal."""
    if not isinstance(job_view, dict) or 'draft_result' not in job_view:
        return job_view
    return {**job_view, 'draft_result': None}


def withhold_photo(original, counter=None):
    """An AI photo extraction's observations, as shown; the original sent to the model is not changed. The not-sent
    marker there is the lane's own, put in before sending, so it is shown as it is."""
    photo = original.get('photo')
    if not isinstance(photo, dict) or not isinstance(photo.get('observations'), list):
        return original
    name = (original.get('horse_context') or {}).get('name')
    return {**original, 'photo': {**photo, 'observations': _withhold_strings(photo['observations'], counter,
                                                                            (MEDICATION_NOT_SENT, AMOUNT_NOT_SENT), name)}}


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
        sources = withheld_fields([available[key] for key in body.source_ids], clean)
        photo, supplied = withheld_fields(photo, clean), clean(body.supplied_details, None)
        if source_gaps_enabled():   # the first guard, for free text: a record or note that names a medication
            ignore = horse_words(current['horse_name'])
            named = any(names_a_medication(text) for text in _texts([sources, photo, supplied]))   # a horse called
            # Ace still means a dose in another note is not sent
            sources = [medication_free_source(row, ignore, named) for row in sources]
            photo = medication_free_photo(photo, ignore, named)
            supplied = (_left_out(supplied, ignore) or supplied) if isinstance(supplied, str) and named else supplied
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
        withheld = [0]
        if gaps:
            draft = withhold_amounts(draft, withheld, (original.get('horse_context') or {}).get('name'))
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
            view['original'] = withhold_photo(view['original'], withheld)
            view['not_sources'] = not_sources()
            view['withheld_text'] = WITHHELD
            view['withheld_lines'] = withheld[0]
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
