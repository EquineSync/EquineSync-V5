"""Withholding young riders' names from AI summaries (founder B21, FF-38-R011).

No name of any rider in the barn who is not known to be an adult
(``training_event_guardians.adult_rider_ids``) is sent to the AI provider: whole
names and their parts become "the rider", matched case- and accent-insensitively,
before any text is shortened. The names are found in an accent-folded copy but replaced in
the original, so the rest of the text keeps its accents and scripts. Every draft passes the one
route that reaches the provider (founder B21; lead, 4 Nov 2026), which withholds names from everything typed or
uploaded as text, so a new lane is covered without asking. Only the lanes in ``LANE_MASKED`` are let through:
each masks its own fields, because it knows which are ids and which it reads back. A photo or PDF is sent as it is.
"""
from __future__ import annotations

import asyncio
import codecs
import json
import re
import unicodedata
from bisect import bisect_right

from core.ai_cited_summaries import fail, text

THE_RIDER = "the rider"
THE_HORSE = "the horse"
MAX_RIDERS = 5000
# Draft sources whose free text is redacted at intake, before it is hashed, stored or sent: barn walk notes
# (FF-38-R011 B2) and voice transcripts (Care's review, 31 Oct 2026). Typed or dictated text only: an uploaded
# file reaches private storage before the server could withhold anything, so these sources take no file.
INTAKE_REDACTED = frozenset({"barn_walk", "voice_transcript"})
# The route refuses these source types without their lane's own context, so nothing typed can claim one.
LANE_MASKED = frozenset({"agreement_explanation", "billing_context", "care_checklist", "cited_summary", "equipment_comparison",
                         "incident_report", "owner_message", "shift_briefing", "training_log"})
INTAKE_MAX = 16000  # DraftJobCreateIn.source_text: the redacted text must still fit
INTAKE_PROMPT_MAX = 1200  # DraftJobCreateIn.prompt: the redacted instructions must still fit

# Letters that do not decompose into a base letter plus an accent.
_FOLD = str.maketrans({"ł": "l", "Ł": "L", "ø": "o", "Ø": "O", "đ": "d", "Đ": "D", "ß": "ss", "ẞ": "SS", "æ": "ae", "Æ": "AE",
                       "œ": "oe", "Œ": "OE", "þ": "th", "Þ": "Th", "ı": "i", "ð": "d", "Ð": "D", "ħ": "h", "Ħ": "H",
                       "ŋ": "n", "Ŋ": "N", "ŧ": "t", "Ŧ": "T"})


def _kept(char: str) -> bool:
    return not unicodedata.combining(char) and unicodedata.category(char) != "Cf"


def plain(value: str) -> str:
    """Accents and invisible characters removed, so "José", "Søren" or "M\u200bia" in a note matches a stored "Jose",
    "Soren" or "Mia" and the reverse."""
    return "".join(c for c in unicodedata.normalize("NFKD", value.translate(_FOLD)) if _kept(c))


# Scripts written without spaces between words (Thai, Lao, Myanmar, Hangul, Khmer, Kana and halfwidth
# Kana, Han with 々〆〇 and the supplementary planes): a name there runs straight into a particle
# ("花子さん", "지수가"), so it has no word boundary to match on.
_NO_SPACE_RANGES = ("\u0e00-\u0eff\u1000-\u109f\u1100-\u11ff\u1780-\u17ff\u3005-\u3007\u3040-\u30ff"
                    "\u3130-\u318f\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff"
                    "\uff66-\uff9f\U00020000-\U0002fa1f")
NO_SPACE = re.compile(f"[{_NO_SPACE_RANGES}]")
# Han and Hangul syllables: a family name and a given name written together are split by character.
# Kana is not (most kana names are a given name alone, and their halves are ordinary words).
_SYLLABIC = re.compile("[\u3005-\u3007\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U0002fa1f]")
# Han alone (with 々〆〇), for the honorific rule below.
_HAN = re.compile("[\u3005-\u3007\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f]")
# Runs of one kind inside a part: Han (with 々〆〇), kana, other no-space scripts, and spaced scripts.
_RUNS = re.compile("[\u3005-\u3007\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f]+"
                   "|[\u3040-\u30ff\u31f0-\u31ff\uff66-\uff9f]+"
                   f"|[{_NO_SPACE_RANGES}]+|[^{_NO_SPACE_RANGES}]+")
# Between the parts of a name: spaces, hyphens, apostrophes, dots, commas, brackets, quotes and the
# interpuncts (・ ･ · ‧ 、 「」『』). Split before and after folding, so a look-alike (´, ＇, －) separates too.
_SEPARATORS = r"[\s\-'\u2019.,()\[\]\"\u201c\u201d\u00b7\u2027\u30fb\uff65\u3001\u300c-\u300f]+"
# The edges a spaced-script name needs. Text in a no-space script is neither, so "Miaさん" or "Lowe先生" still
# withholds the name. After a name a letter is an edge, and so are digits running into one: "Mia2" and "Mia_Lowe"
# are names and "ed4a" is not. Before a name a digit is one too, so "3f1ed4a2", "1st" and "3mo" are left alone.
_EDGE = f"[^\\W\\d_{_NO_SPACE_RANGES}]"
_BEFORE = f"[^\\W_{_NO_SPACE_RANGES}]"
# The placeholder standing as its own words, exactly as written here: "the rider" says nothing a replacement would
# not, while "The Rider" or "bathe rider" may be a young rider's name and is read like any other text.
_PLACEHOLDER = re.compile(f"(?<!{_EDGE}){re.escape(THE_RIDER)}(?!{_EDGE})")
_ONE_WORD = THE_RIDER.replace(" ", "_")
_ESCAPE = re.compile(r"\\[nrt]")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}(?!\d)")
_EDGE_CHAR = re.compile(_EDGE)
# A word of a spaced script runs between spaces, or to a character of a script written without them.
_LAST_STOP = re.compile(f"[\\s{_NO_SPACE_RANGES}][^\\s{_NO_SPACE_RANGES}]*\\Z")
_WORD_END = re.compile(f"[^\\s{_NO_SPACE_RANGES}]*")
_LETTERS_AT_END = re.compile(r"(?<![^\W\d_])[^\W\d_]{1,40}\Z")
LONGEST_WORD = 40  # past this a run with no space is a link or a list, not a word a limit should drop whole
# Personal honorifics written straight after a name (lead, 31 Oct). They attach only to people, so a
# one-character name part followed by one is withheld together with it (花ちゃん, 김씨, 王先生), while the same
# character anywhere else keeps its whole-word rule (花火 and 花が来た are left alone).
HONORIFICS = ("ちゃん", "さん", "くん", "さま", "チャン", "サン", "クン", "サマ", "君", "様", "先生", "씨", "님", "양", "군")


def _letters(piece: str) -> int:
    """Letters as matched: folded (a halfwidth ﾀﾞ is one letter) and recomposed (a Hangul syllable is one
    letter, not its jamo), without combining marks (a Thai vowel or tone mark does not lengthen a name)."""
    return sum(1 for c in unicodedata.normalize("NFC", plain(piece)) if not unicodedata.combining(c))


def _name_pieces(name: str):
    """The whole name; its parts (between separators, and each run of one script within a part, as in
    "花子Smith"); and, for a part of three to six Han, Kana or Hangul syllables with no separator
    (김지수, 王小明, 長谷川花子), each split into a family and a given name of one to three syllables.
    Only pieces of two or more letters, besides the whole name.

    Also returns the one-character parts that an honorific may follow: a whole part of one letter in a
    no-space script (花, or 김 in "김 수"); the first and last characters of a whole two- or three-character
    Han name written without a space (王 of 王明, 花 of 山田花); and the family name of a three-syllable Hangul
    name written without a space (김 of 김지수, though 김 alone is not a piece)."""
    name = unicodedata.normalize("NFC", name)
    pieces, titled = {name}, set()
    for whole in (name, unicodedata.normalize("NFC", plain(name))):
        parts = re.split(_SEPARATORS, whole)
        alone = sum(1 for p in parts if p) == 1  # the name is one part, whatever stray punctuation surrounds it
        for part in parts:
            pieces.add(part)
            if _letters(part) == 1 and NO_SPACE.search(plain(part)):
                titled.add(part)
            elif alone and 2 <= len(part) <= 3 and all(_HAN.match(c) for c in part):
                # A whole Han name written without a space: the family name first (王 of 王明 or 王小明) and
                # a one-character given name last (花 of 山田花). Not 子, which ends many given names (花子)
                # and is also the 子 of お子さん; and not the ends of a part split off at a space (山田).
                titled.update(c for c in (part[0], part[-1]) if c != "子")
            elif len(part) == 3 and all(_SYLLABIC.match(c) for c in part):
                titled.add(part[0])
            runs = [m.group(0) for m in _RUNS.finditer(part)]
            # Each run, and the runs joined from each end (山田まり子: まり子 as well as 山田, まり, 子).
            pieces.update("".join(runs[i:j]) for i in range(len(runs)) for j in range(i + 1, len(runs) + 1)
                          if i == 0 or j == len(runs) or j == i + 1)
    for part in list(pieces):
        if 3 <= len(part) <= 6 and all(_SYLLABIC.match(c) for c in part):
            for k in (1, 2, 3):
                if k < len(part):
                    # A one-syllable Hangul half (김, 수 from 김지수) is an everyday word in spaced Korean
                    # text ("할 수 있다"), so it is not a piece; a one-character Han half stays.
                    pieces.update(h for h in (part[:k], part[k:]) if len(h) >= 2 or not "\uac00" <= h <= "\ud7af")
    # A one-letter part is kept only in a no-space script, where it is a whole-word piece (김, 花);
    # a one-letter part in a spaced script (an initial) would take every such letter.
    return {p for p in pieces if p and (p == name or _letters(p) >= 2 or NO_SPACE.search(plain(p)))}, titled


def _folded(value: str, keep_invisible=False):
    """``plain(value)`` and, for each of its characters, the index of the original character it came from.

    Folding is per character (a letter's own accents and compatibility forms), so a match found in the
    folded text maps back to an exact span of the original. An invisible character may hide a name ("M\u200bia") or
    separate two ("Mia\u200bLowe"), so a text holding one is read both ways: ``keep_invisible`` is the second."""
    chars, owners = [], []
    for i, c in enumerate(value):
        for ch in unicodedata.normalize("NFKD", c.translate(_FOLD)):
            if _kept(ch) or (keep_invisible and unicodedata.category(ch) == "Cf"):
                chars.append(ch)
                owners.append(i)
    return "".join(chars), owners


def _alternatives(pieces):
    """The pieces, longest first, behind a check of their first letters: a position that cannot start
    any of them fails at once instead of trying thousands of names (a large barn's text in another script)."""
    firsts = {c for p in pieces for c in (p[0], p[0].lower(), p[0].upper(), p[0].casefold())}
    head = "[" + "".join(re.escape(c) for c in sorted(firsts)) + "]"
    return f"(?={head})(?:" + "|".join(re.escape(p) for p in sorted(pieces, key=len, reverse=True)) + ")"


def _shortened(value, limit, names=lambda _: ()):
    """``value``, its names already replaced, in at most ``limit`` characters. A word that does not fit goes whole,
    and so does "the rider". Only text with no word to keep whole is cut where the limit falls: a script written
    without spaces, or a run longer than any word. A cut can only change how the text ends, so that end is read
    again: a shortened word can spell a name that was never in the text ("Miami" to "Mia"), and it stops before it."""
    if not isinstance(value, str) or limit is None or len(value) <= limit:
        return text(value, limit)
    for match in _PLACEHOLDER.finditer(value, max(limit - len(THE_RIDER), 0), limit + len(THE_RIDER)):
        if match.start() < limit < match.end():
            limit = match.start()
    words = _PLACEHOLDER.sub(_ONE_WORD, value)  # the same length, with no space inside it to stop at
    stop = _LAST_STOP.search(words[:limit + 1])  # one more character: a word ending at the limit is whole
    start = stop.start() + 1 if stop else 0
    word = words[start:_WORD_END.match(words, limit).end()]  # all of it, not only what fits
    cut = value[:limit if len(word) > LONGEST_WORD else min(start, limit)].rstrip()
    while True:
        ending = [left for left, right in names(cut) if right == len(cut)]
        if not ending:
            return cut
        at = min(ending)
        held = next((match for match in _PLACEHOLDER.finditer(cut) if match.start() < at < match.end()), None)
        cut = cut[:held.end() if held else at].rstrip()


def shorten(value, limit):
    """A cap for text that is not masked yet, such as a field a staff screen also shows: no word is cut, so whatever
    masking finds later is still whole. In a run longer than a word it stops after the last separator instead."""
    cut = _shortened(value, limit)
    if isinstance(value, str) and isinstance(cut, str) and len(cut) < len(value) and value[len(cut)].isalpha():
        return _LETTERS_AT_END.sub("", cut).rstrip() or cut
    return cut


def day(value) -> str:
    """The date at the start of a stored date or time, for a label. Nothing else from the field: cutting free text
    to ten characters would leave part of a name that masking could not find."""
    found = _DAY.match(str(value or ""))
    return found.group(0) if found else ""


def _written(out, words):
    """Adds ``words`` to ``out``, keeping "the rider" apart from any letter or digit beside it ("Coach花子"), since
    a second pass can only tell the placeholder when it stands as its own words."""
    if not words:
        return
    if out and THE_RIDER in (out[-1], words) and _EDGE_CHAR.match(out[-1][-1]) and _EDGE_CHAR.match(words[0]):
        out.append(" ")
    out.append(words)


def redactor(riders, *, ordinary=frozenset()):
    """Replaces the names of riders not known to be adults in free text. ``ordinary`` is for a formal document: these
    words are left alone in lower case, where "will" or "may" is the word and not the rider.

    Whole names and their parts are matched case- and accent-insensitively. A piece in a script written
    without spaces matches inside a word (its particle follows directly); any other piece, and a
    one-letter piece (a given name like 花 would otherwise take every 花), needs a word edge. Every
    match at every position is withheld, so an overlapping name never shields another. A one-character part
    followed directly by a personal honorific is withheld with it (花ちゃん). Text is redacted
    before it is shortened, so a cut name cannot leave a fragment behind. The placeholder is left alone, so
    a name part such as "Rider" cannot catch it on a second pass; it reads the same either way."""
    riders = list(riders)
    bounded, single, free, titled = set(), set(), set(), set()
    # A rider whose whole stored name is one of these words is still that rider.
    ordinary = ordinary - {plain(name.strip()).lower() for rider in riders for name in (rider.get("full_name"), rider.get("preferred_name"),
                                                                                        rider.get("name")) if isinstance(name, str)}
    for rider in riders:
        for name in (rider.get("full_name"), rider.get("preferred_name"), rider.get("name"), *rider.get("other_names", ())):
            if isinstance(name, str) and name.strip():
                pieces, parts = _name_pieces(name.strip())
                titled.update(f for f in map(plain, parts) if f)
                for piece in pieces:
                    folded = plain(piece)
                    if not folded:
                        continue
                    if not NO_SPACE.search(folded):
                        bounded.add(folded)
                    elif _letters(piece) >= 2:
                        free.add(folded)
                    else:
                        single.add(folded)  # one letter of a no-space script: a whole word only (花, not 花火)
    bounded -= free
    single -= free
    titled -= free
    if not bounded and not single and not free and not titled:
        return lambda value, limit=1000: _shortened(value, limit)
    # Each a zero-width lookahead, so every start position is tried and overlapping matches all count.
    patterns = []
    if bounded:
        patterns.append(re.compile(f"(?<!{_BEFORE})(?=((?:{_alternatives(bounded)})(?!{_EDGE})(?!\\d+{_EDGE})))", re.IGNORECASE))
    if single:
        patterns.append(re.compile(f"(?<!\\w)(?=((?:{_alternatives(single)})(?!\\w)))", re.IGNORECASE))
    if free:
        patterns.append(re.compile(f"(?=({_alternatives(free)}))", re.IGNORECASE))
    if titled:
        # A one-character part straight before an honorific, withheld with the honorific (花ちゃん, 김씨).
        honorifics = "|".join(re.escape(plain(h)) for h in sorted(HONORIFICS, key=len, reverse=True))
        patterns.append(re.compile(f"(?=((?:{_alternatives(titled)})(?:{honorifics})))", re.IGNORECASE))

    def names(value):
        """The (start, end) of each name in ``value``, in order, in the original text."""
        placeholders = [match.span() for match in _PLACEHOLDER.finditer(value)]
        starts = [left for left, _ in placeholders]
        forms = [_folded(value)]
        if any(unicodedata.category(c) == "Cf" for c in value):
            forms.append(_folded(value, keep_invisible=True))
        if "\\" in value:  # an escape left in pasted text ("Hay\\nMia"): its letter is no part of the name after it
            forms.append((_ESCAPE.sub("  ", forms[0][0]), forms[0][1]))
        spans = set()
        for folded, owners in forms:
            for pattern in patterns:
                for match in pattern.finditer(folded):
                    if match.end(1) > match.start(1):
                        start, end = owners[match.start(1)], owners[match.end(1) - 1] + 1
                        while end < len(value) and not plain(value[end]):
                            end += 1  # a mark written as its own character belongs to the name it follows
                        inside = bisect_right(starts, start) - 1
                        if (inside < 0 or end > placeholders[inside][1]) and value[start:end] not in ordinary:
                            spans.add((start, end))
        return sorted(spans)

    def clean(value, limit=1000):
        """Names are found in the folded text but replaced in the original, so everything else keeps its
        accents and scripts (an owner's "leçon" is sent as written, not "lecon")."""
        if not isinstance(value, str):
            return text(value, limit)
        words = replaced(value)
        if words != value:
            words = replaced(words)  # a name glued to another one has an edge only once that one has gone
        return _shortened(words, limit, names)

    def replaced(value):
        out, at = [], 0
        for start, end in names(value):
            if start < at:
                # Overlapping matches (two names sharing letters, or one character folding to letters of
                # both, as ℅ to "c/o"): the replacement widens over both, so nothing of either survives.
                at = max(at, end)
                continue
            _written(out, value[at:start])
            _written(out, THE_RIDER)
            at = end
        _written(out, value[at:])
        return "".join(out)
    return clean


_RIDER_FIELDS = {"_id": 0, "id": 1, "full_name": 1, "preferred_name": 1, "name": 1, "barn_id": 1,
                 "student_profile_id": 1, "minor_status": 1, "age": 1, "birthdate": 1}


async def _not_known_adults(db, reader, riders):
    from core.rider_access import adult_on_every_record
    from core.training_event_guardians import adult_rider_ids
    adults = await adult_rider_ids(db, reader, [r["id"] for r in riders if r.get("id")])
    return [r for r in riders if r.get("id") not in adults or not await adult_on_every_record(db, r)]


async def barn_minor_names(db, reader, max_riders=None):
    """Every rider in the barn not known to be an adult. Their names are withheld
    from everything sent, wherever they appear (founder B21, applied barn-wide so a
    name in any note, reason or title cannot slip through). Adult means on every
    record: a stale typed age under 18 keeps the name withheld (FF-16-R003 review)."""
    from core.tenancy import barn_filter
    everyone = barn_filter(reader, {})
    if await db.riders.count_documents(everyone) > (max_riders or MAX_RIDERS):
        # Never a partial list: a name the check could not cover must not be sent.
        fail("This barn has too many riders to check names safely. Enter the details by hand.", 422)
    riders = await db.riders.find(everyone, _RIDER_FIELDS).to_list((max_riders or MAX_RIDERS))
    minors = await _not_known_adults(db, reader, riders)
    known = await _other_names(db, reader, minors)
    for rider in minors:
        rider["other_names"] = sorted(known.get(rider.get("student_profile_id"), ()))
    return minors


# Every other record that names a rider (lead, 3 Nov 2026): the student profile, the rider's own account and its
# rider profile, and the name a guardian typed on their minor-rider intake. Riders and guardians type some of these,
# so each value is split at anything that is not a letter or a mark, in its own and its folded form, and only its
# name parts are kept: no lone letter outside scripts written without spaces, no ordinary word ("the", "kid", "age",
# "beginner", "Jr") and no word of the barn's horse names. "Emma (age 13)" keeps "Emma", "Ava13" keeps "Ava", "the
# kid" keeps nothing, "pip" stays (case is not a test), and a nickname that is also a horse's name is left alone.
# What is kept then goes through the redactor exactly like the rider's own names.
_NAME_FIELDS = ("display_name", "full_name", "preferred_name", "name", "first_name", "nickname")
_ACCOUNT_LINKS = ("linked_user_id", "user_id", "rider_user_id", "minor_user_id", "student_user_id")
_NOT_NAMES = frozenset("""the a an and or of to in on at for with by from my our his her their your its this that
age aged yrs years year old kid kids child children son daughter boy girl junior senior jr sr ii iii iv rider riders
student horse pony beginner novice intermediate advanced level lesson lessons group class team mr mrs ms miss dr sir
madam mum mom dad mother father parent guardian family""".split())


def _parts(value):
    """The runs of letters and marks in a typed value, in its own form and its folded form (as the redactor
    reads names): a digit, "_", "/", "!", an emoji or a fullwidth bracket ends a part ("Ava13", "Pip/Pippa",
    "Ava（13）"), while vowel signs and accents stay with their letters."""
    parts = []
    for form in (unicodedata.normalize("NFC", value), unicodedata.normalize("NFC", plain(value))):
        run = []
        for char in form + " ":
            if unicodedata.category(char)[0] in "LM":
                run.append(char)
            elif run:
                parts.append("".join(run))
                run = []
    return list(dict.fromkeys(parts))


def _typed_name(value, blocked):
    """The name parts of a typed value, as one name for the redactor, or None."""
    if not isinstance(value, str):
        return None
    kept = []
    for part in _parts(value):
        word = plain(part).lower()
        if _letters(part) < 2 and not NO_SPACE.search(plain(part)):
            continue  # a lone Latin initial: "G", the "s" of "Tommy's"
        if word not in _NOT_NAMES and word not in blocked:
            kept.append(part)
    return " ".join(kept) or None


def _values(row, fields=_NAME_FIELDS):
    return {row[f] for f in fields if isinstance(row.get(f), str) and row[f].strip()}


async def _horse_words(db, reader):
    """Every word of the barn's horse names, folded."""
    from core.tenancy import barn_filter
    horses = await db.horses.find(barn_filter(reader, {}), {"_id": 0, "name": 1, "barn_name": 1}).to_list(None)
    return frozenset(plain(part).lower() for horse in horses for field in ("name", "barn_name")
                     if isinstance(horse.get(field), str) for part in _parts(horse[field]))


async def _other_names(db, reader, minors):
    """{student profile id: names} for the young riders' linked records, all read through this barn's student
    profiles. Nothing is read when no rider links one."""
    from core.account_lifecycle import DELETED_NAME
    from core.tenancy import barn_filter
    wanted = sorted({r["student_profile_id"] for r in minors if r.get("student_profile_id")})
    if not wanted:
        return {}
    students = await db.student_profiles.find(
        barn_filter(reader, {"id": {"$in": wanted}}),
        {"_id": 0, "id": 1, **{f: 1 for f in (*_NAME_FIELDS, *_ACCOUNT_LINKS)}}).to_list(None)
    raw = {s["id"]: _values(s) for s in students}
    sids = sorted(raw)
    if not sids:
        return {}
    accounts = {}  # account id -> the student profiles it is
    for student in students:
        for link in _ACCOUNT_LINKS:
            if isinstance(student.get(link), str) and student[link]:
                accounts.setdefault(student[link], set()).add(student["id"])
    user_fields = {"_id": 0, "id": 1, "student_profile_id": 1, **{f: 1 for f in _NAME_FIELDS}}
    for user in await db.users.find({"student_profile_id": {"$in": sids}}, user_fields).to_list(None):
        accounts.setdefault(user["id"], set()).add(user["student_profile_id"])  # the account's own link back
    if accounts:
        for user in await db.users.find({"id": {"$in": sorted(accounts)}},
                                        {**user_fields, "account_status": 1, "deleted_at": 1}).to_list(None):
            # A deleted account's name is what the deletion wrote there. It is nobody's name, and taking it as one
            # would withhold the words "deleted" and "user" from all of the barn's text. The date is read too: until
            # #2058 an admin could suspend a deleted account, which changed its status only.
            deleted = user.get("account_status") == "deleted" or user.get("deleted_at")
            placeholder = {DELETED_NAME} if deleted else set()
            for sid in accounts[user["id"]]:
                raw[sid] |= _values(user) - placeholder
        for profile in await db.rider_profiles.find({"user_id": {"$in": sorted(accounts)}},
                                                    {"_id": 0, "user_id": 1, "preferred_name": 1, "full_name": 1}).to_list(None):
            for sid in accounts[profile["user_id"]]:
                raw[sid] |= _values(profile, ("preferred_name", "full_name"))
    # A link that has ended counts too: the child is the same child, and what was written about them is still there. A
    # guardian who deletes their account ends their links, and the name they typed must stay withheld.
    guardians = {}
    links = await db.guardian_links.find(barn_filter(reader, {"student_profile_id": {"$in": sids}}),
                                         {"_id": 0, "guardian_user_id": 1, "student_profile_id": 1}).to_list(None)
    for link in links:
        if link.get("guardian_user_id"):
            guardians.setdefault(link["guardian_user_id"], set()).add(link["student_profile_id"])
    if guardians:
        for intake in await db.guardian_minor_rider_profiles.find({"guardian_user_id": {"$in": sorted(guardians)}},
                                                                  {"_id": 0, "guardian_user_id": 1,
                                                                   "minor_display_name": 1}).to_list(None):
            for sid in guardians[intake["guardian_user_id"]]:
                raw[sid] |= _values(intake, ("minor_display_name",))
    blocked = await _horse_words(db, reader) if any(raw.values()) else frozenset()
    names = {}
    for sid, values in raw.items():
        names[sid] = {name for name in (_typed_name(v, blocked) for v in values) if name}
    return names


async def only_record_of_a_name(db, account, *, guardian=False):
    """Which names on a deleted account's profile must outlive it (founder, 16 Dec 2026): a function that says, for one
    typed value, whether clearing it would let a young rider's name through to the AI provider.

    It would when, in some barn, a rider this account is linked to is not known to be an adult, and that barn's own
    records of the riders it is linked to there who might be minors (the rider records and their student profiles) would
    not withhold all that the value does. ``account`` is the rider's own, or with ``guardian`` a guardian's, linked as
    _other_names reads them. Where there is doubt the name stays, because one that is cleared can't be brought back:
    - a student profile that no rider record names counts by its own age, since the barn can link it again. Its names
      are not withheld until then, so they never count for another child;
    - the horses' names are left out as _other_names leaves them out, and then not, since a horse can leave;
    - a guardian's form doesn't say which child it means, so a grown-up child's records don't speak for a younger
      one."""
    from core.minor_safety import MINOR_STATUS_ADULT, minor_status_for_student
    if guardian:
        links = await db.guardian_links.find({"guardian_user_id": account},
                                             {"_id": 0, "barn_id": 1, "student_profile_id": 1}).to_list(None)
        linked = {(link.get("barn_id"), link.get("student_profile_id")) for link in links}
        sids = [sid for _barn, sid in linked if sid]
        students = [s for s in await db.student_profiles.find({"id": {"$in": sids}}, {"_id": 0}).to_list(None)
                    if (s.get("barn_id"), s["id"]) in linked]
    else:
        own = await db.users.find_one({"id": account}, {"_id": 0, "student_profile_id": 1}) or {}
        ways = [{link: account} for link in _ACCOUNT_LINKS]
        if own.get("student_profile_id"):
            ways.append({"id": own["student_profile_id"]})   # the account's own link back
        students = await db.student_profiles.find({"$or": ways}, {"_id": 0}).to_list(None)
    barns = {}
    for student in students:
        if student.get("barn_id"):
            barns.setdefault(student["barn_id"], {})[student["id"]] = student
    checks = []   # (the words that don't count as a name, what is withheld without the value)
    for barn, profiles in barns.items():
        riders = await db.riders.find({"barn_id": barn, "student_profile_id": {"$in": sorted(profiles)}},
                                      _RIDER_FIELDS).to_list(None)
        young = await _not_known_adults(db, {"barn_id": barn}, riders)
        alone = set(profiles) - {rider["student_profile_id"] for rider in riders}
        groups = [young] if young else [[{"student_profile_id": sid}] for sid in sorted(alone)
                                        if minor_status_for_student(profiles[sid]) != MINOR_STATUS_ADULT]
        if not groups:
            continue
        for blocked in {frozenset(), await _horse_words(db, {"barn_id": barn})}:
            typed = {sid: [name for name in (_typed_name(v, blocked) for v in _values(row)) if name]
                     for sid, row in profiles.items()}
            checks += [(blocked, redactor([{**rider, "other_names": typed[rider["student_profile_id"]]}
                                           for rider in group])) for group in groups]

    def needed(value):
        return any(_lets_through(clean, _typed_name(value, blocked)) for blocked, clean in checks)
    return needed


def _lets_through(clean, name):
    """Whether ``clean`` leaves any letter of what the redactor withholds because of ``name``. Each piece is asked
    about as it would stand inside a sentence: between underscores a name of one character is no longer a word (翔 in
    "佐藤 翔が来た"), as it isn't before a particle. A lone character is asked about as the word it has to be."""
    if not name:
        return False
    pieces, titled = _name_pieces(name)
    asked = [*(piece if _letters(piece) < 2 else f"_{piece}_" for piece in pieces),
             *(one + honorific for one in titled for honorific in HONORIFICS)]
    return any(unicodedata.category(char)[0] in "LM"
               for words in asked for char in clean(words, None).replace(THE_RIDER, ""))


async def redact_intake(db, reader, value, limit=INTAKE_MAX):
    """``value`` with every young rider's name in ``reader``'s barn withheld, in full: never cut, so nothing
    after a name is lost. Refused, not shortened, if "the rider" makes it longer than ``limit`` (the field's own
    limit: the validated model is copied without being checked again)."""
    from fastapi import HTTPException
    words = redactor(await barn_minor_names(db, reader))(value, None)
    if len(words) > limit:
        raise HTTPException(422, {"code": "intake_too_long", "message": "This text is too long once young riders' names are withheld. Shorten it."})
    return words


def _is_reference(key):
    return isinstance(key, str) and (key in ("id", "ids", "kind", "subject") or key.endswith(("_id", "_ids", "_key", "sha256", "_version")))


def _leaves(value, clean, *, references=False, key=None):
    """Every string in a parsed value, keys too. ``references`` leaves alone a lane's server-built keys and what it cites
    back; nothing typed gets that, since a typed key can say anything."""
    if references and _is_reference(key):
        return value
    if isinstance(value, dict):  # a lane's keys are its own field names, and it reads them back
        return {(k if references else clean(k, None)): _leaves(v, clean, references=references, key=k) for k, v in value.items()}
    if isinstance(value, list):
        return [_leaves(v, clean, references=references, key=key) for v in value]
    return clean(value, None) if isinstance(value, str) else value


def withheld_fields(value, clean):
    """A lane's own source, ids and hashes left alone. Mask before dumping: in dumped text an escaped newline hides the
    name after it ("\\nMia")."""
    return _leaves(value, clean, references=True)


def _dumped(value):
    text = json.dumps(value, sort_keys=True, ensure_ascii=False)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate from an escape in typed JSON
        return json.dumps(value, sort_keys=True)
    return text


def _withheld_text(text, clean):
    """Typed or uploaded text, read as JSON too in case it is: the plain reading cannot see past an escape, the parsed
    one cannot see a key the parser dropped. Text with nothing to withhold is kept byte for byte."""
    words = "".join(clean(line, None) for line in text.splitlines(keepends=True))
    try:
        parsed = json.loads(text)
        masked = _leaves(parsed, clean) if isinstance(parsed, (dict, list, str)) else parsed
    except (ValueError, RecursionError):
        return words
    if not isinstance(parsed, (dict, list, str)):
        return words
    return text if masked == parsed and words == text else _dumped(masked)


async def withheld_draft(db, reader, source_text, prompt, requested_output):
    """(source_text, prompt, requested_output) as they may reach the provider, before anything is hashed. Refused, not
    shortened, if "the rider" pushes the text past its field's limit."""
    from fastapi import HTTPException
    clean = redactor(await barn_minor_names(db, reader))
    words = _withheld_text(source_text, clean) if source_text else source_text
    instructions = clean(prompt, None) if prompt else prompt
    if (words and len(words) > INTAKE_MAX) or (instructions and len(instructions) > INTAKE_PROMPT_MAX):
        raise HTTPException(422, {"code": "intake_too_long", "message": "This text is too long once young riders' names are withheld. Shorten it."})
    return words, instructions, clean(requested_output, None) if requested_output else requested_output


def _cp1252_byte(error):
    return error.object[error.start:error.end].decode("cp1252", errors="replace"), error.end


codecs.register_error("ai_minor_names_cp1252", _cp1252_byte)


def _read_text(data):
    """Text as it was written, since a name can only be found in the letters: a spreadsheet's "Unicode Text" is UTF-16,
    with a NUL between them, and an older export is often cp1252. A stray byte is read alone, so it costs a mixed file
    nothing: read as a whole, one bad byte would turn every "José" in the file into "JosÃ©"."""
    for mark, codec in ((b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(mark):
            return data.decode(codec, errors="replace")
    data = data[3:] if data.startswith(b"\xef\xbb\xbf") else data
    return data.replace(b"\x00", b"").decode("utf-8", errors="ai_minor_names_cp1252")


async def withheld_upload(db, reader, file_bytes):
    """An uploaded text file as it may reach the provider, as UTF-8. The stored file and its hash stay as uploaded. It is
    not capped: the upload's own size limit has already run. In a thread, line by line in _withheld_text: a regex holds
    the GIL for the whole of a call, so one call over a large file would stall every other request."""
    clean = redactor(await barn_minor_names(db, reader))
    words = await asyncio.to_thread(_withheld_text, _read_text(file_bytes), clean)
    return words.encode("utf-8", errors="replace")


def horse_name_sent(name, clean, limit=None):
    """A horse's name, from the field that holds it, as it may be sent. If any word of it is withheld the whole name goes
    as "the horse": "Lucky the rider Star" would put a person inside a horse's name, and a summary would repeat it. Typed
    text that mentions a horse goes through ``clean``, which cannot tell the horse from a rider of the same name."""
    if isinstance(name, str) and clean(name, None) != name:
        return THE_HORSE
    return clean(name, limit)


FEED_TASK = " feed · "  # core/feed_schedule.task_template_doc titles a meal's task "<meal> feed · <the horse's name>"


def task_title_sent(title, category, clean, limit=None):
    """A task's title as it may be sent. The app writes a feed task's title from the horse's record, so the name in it
    follows horse_name_sent. Any other title is typed text."""
    if category == "feed" and isinstance(title, str) and FEED_TASK in title:
        meal, name = title.split(FEED_TASK, 1)
        if horse_name_sent(name, clean) == THE_HORSE:
            title = meal + FEED_TASK + THE_HORSE
    return clean(title, limit)


def scrub(value, clean, key=None):
    """Every string except record ids and kinds goes through clean; a ``horse_name`` field holds a horse's name, so it
    goes through horse_name_sent. Nothing is cut here: "the rider" is longer than most names, and a field's own cap has
    already run on its withheld text (the whole is held to MAX_TEXT)."""
    if _is_reference(key):
        return value
    if key == "horse_name" and isinstance(value, str):
        return horse_name_sent(value, clean)
    if isinstance(value, dict):
        return {k: scrub(v, clean, k) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, clean) for v in value]
    if isinstance(value, str):
        return clean(value, None)
    return value
