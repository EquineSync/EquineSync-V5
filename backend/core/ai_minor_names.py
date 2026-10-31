"""Withholding young riders' names from AI summaries (founder B21, FF-38-R011).

No name of any rider in the barn who is not known to be an adult
(``training_event_guardians.adult_rider_ids``) is sent to the AI provider: whole
names and their parts become "the rider", matched case- and accent-insensitively,
before any text is shortened. The names are found in an accent-folded copy but replaced in
the original, so the rest of the text keeps its accents and scripts. Used by every summary and
draft that may read text naming riders.
"""
from __future__ import annotations

import re
import unicodedata

from core.ai_cited_summaries import fail, text

THE_RIDER = "the rider"
MAX_RIDERS = 5000

# Letters that do not decompose into a base letter plus an accent.
_FOLD = str.maketrans({"ł": "l", "Ł": "L", "ø": "o", "Ø": "O", "đ": "d", "Đ": "D", "ß": "ss", "æ": "ae", "Æ": "AE",
                       "œ": "oe", "Œ": "OE", "þ": "th", "Þ": "Th", "ı": "i"})


def plain(value: str) -> str:
    """Accents removed, so "José" or "Søren" in a note matches a stored "Jose" or "Soren" and the reverse."""
    return "".join(c for c in unicodedata.normalize("NFKD", value.translate(_FOLD)) if not unicodedata.combining(c))


# Scripts written without spaces between words (Thai, Lao, Myanmar, Hangul jamo and syllables, Khmer,
# Kana, Han): a name there is followed directly by a particle ("花子さん", "지수가"), so it has no word
# boundary to match on.
NO_SPACE = re.compile("[\u0e00-\u0eff\u1000-\u109f\u1100-\u11ff\u1780-\u17ff\u3040-\u30ff\u3130-\u318f"
                      "\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")


def _name_pieces(name: str):
    """The whole name, its parts of two or more characters, and, for a name written in a no-space script
    with no separator (김지수, 王小明), its given name after a one- or two-character family name."""
    pieces = {name}
    pieces.update(p for p in re.split(r"[\s\-'\u2019.]+", name) if len(p) >= 2)
    if 3 <= len(name) <= 4 and all(NO_SPACE.match(c) for c in name):
        pieces.update(name[k:] for k in (1, 2) if len(name) - k >= 2)
    return pieces


def _folded(value: str):
    """``plain(value)`` and, for each of its characters, the index of the original character it came from.

    Folding is per character (a letter's own accents and compatibility forms), so a match found in the
    folded text maps back to an exact span of the original."""
    chars, owners = [], []
    for i, c in enumerate(value):
        for ch in unicodedata.normalize("NFKD", c.translate(_FOLD)):
            if not unicodedata.combining(ch):
                chars.append(ch)
                owners.append(i)
    return "".join(chars), owners


def redactor(riders):
    """Replaces the names of riders not known to be adults in free text.

    Whole names and each part (split on spaces, hyphens, apostrophes and dots)
    are matched case- and accent-insensitively; text is redacted before it is
    shortened, so a cut name cannot leave a fragment behind."""
    bounded, free = set(), set()
    for rider in riders:
        for name in (rider.get("full_name"), rider.get("preferred_name"), rider.get("name")):
            if isinstance(name, str) and name.strip():
                for piece in _name_pieces(name.strip()):
                    # A no-space-script piece of two or more characters matches inside a word; a single
                    # character (a given name like 花) keeps the word boundary, or it would take every 花.
                    (free if len(piece) >= 2 and NO_SPACE.search(piece) else bounded).add(plain(piece))
    bounded -= free
    if not bounded and not free:
        return lambda value, limit=1000: text(value, limit)
    alternatives = sorted([(p, True) for p in bounded] + [(p, False) for p in free], key=lambda item: -len(item[0]))
    pattern = re.compile("|".join(r"(?<!\w)" + re.escape(p) + r"(?!\w)" if edged else re.escape(p)
                                  for p, edged in alternatives), re.IGNORECASE)

    def clean(value, limit=1000):
        """Names are found in the folded text but replaced in the original, so everything else keeps its
        accents and scripts (an owner's "leçon" is sent as written, not "lecon")."""
        if not isinstance(value, str):
            return text(value, limit)
        folded, owners = _folded(value)
        out, at = [], 0
        for match in pattern.finditer(folded):
            start, end = owners[match.start()], owners[match.end() - 1] + 1
            while end < len(value) and unicodedata.combining(value[end]):
                end += 1  # an accent written as its own character belongs to the name it follows
            if start < at:
                # This match begins inside a character the previous one already replaced (℅ folds to
                # "c/o", ㏟ to "A∕m"): widen that replacement over this match too, so nothing of it survives.
                at = max(at, end)
                continue
            out.append(value[at:start])
            out.append(THE_RIDER)
            at = end
        out.append(value[at:])
        return text("".join(out), limit)
    return clean


async def barn_minor_names(db, reader, max_riders=None):
    """Every rider in the barn not known to be an adult. Their names are withheld
    from everything sent, wherever they appear (founder B21, applied barn-wide so a
    name in any note, reason or title cannot slip through)."""
    from core.tenancy import barn_filter
    from core.training_event_guardians import adult_rider_ids
    everyone = barn_filter(reader, {})
    if await db.riders.count_documents(everyone) > (max_riders or MAX_RIDERS):
        # Never a partial list: a name the check could not cover must not be sent.
        fail("This barn has too many riders to check names safely. Use the lesson records directly.", 422)
    riders = await db.riders.find(everyone, {"_id": 0, "id": 1, "full_name": 1, "preferred_name": 1, "name": 1,
                                             "barn_id": 1, "student_profile_id": 1, "minor_status": 1,
                                             "age": 1, "birthdate": 1}).to_list((max_riders or MAX_RIDERS))
    adults = await adult_rider_ids(db, reader, [r["id"] for r in riders if r.get("id")])
    return [r for r in riders if r.get("id") not in adults]


def scrub(value, clean, key=None):
    """Every string except record ids and kinds goes through clean."""
    if key in ("id", "kind", "lesson_id"):
        return value
    if isinstance(value, dict):
        return {k: scrub(v, clean, k) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, clean) for v in value]
    if isinstance(value, str):
        return clean(value, max(len(value), 1))
    return value
