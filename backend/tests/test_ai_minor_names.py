"""core/ai_minor_names.redactor: young riders' names are found accent- and case-insensitively but
replaced in the original text, so everything else is sent exactly as written."""
import unicodedata

import pytest

from core.ai_minor_names import THE_RIDER, redactor

RIDERS = [{"full_name": "José Ñúñez"}, {"full_name": "Søren Ålund", "preferred_name": "Sø"}, {"full_name": "Mia Lowe"}]


def clean(value, limit=None):
    return redactor(RIDERS)(value, limit)


@pytest.mark.parametrize("words,expected", [
    ("Pourriez-vous déplacer la leçon de Mia ?", f"Pourriez-vous déplacer la leçon de {THE_RIDER} ?"),
    ("Jose and josé rode; NUNEZ fell", f"{THE_RIDER} and {THE_RIDER} rode; {THE_RIDER} fell"),
    ("Soren met Søren Ålund", f"{THE_RIDER} met {THE_RIDER}"),
    ("ジューンのレッスンをずらせますか", "ジューンのレッスンをずらせますか"),  # no name: kana voicing marks kept
    ("Größe: Mia's café", f"Größe: {THE_RIDER}'s café"),
    ("Miami and Lowell are places", "Miami and Lowell are places"),  # whole words only
])
def test_names_are_replaced_and_everything_else_is_kept_as_written(words, expected):
    assert clean(words) == expected


def test_a_name_written_with_separate_accent_marks_leaves_no_stray_mark():
    decomposed = unicodedata.normalize("NFD", "Josè went")  # "e" followed by its own grave accent
    assert clean(decomposed) == f"{THE_RIDER} went"


def test_a_cut_happens_after_replacement_and_no_limit_keeps_everything():
    assert clean("x" * 10 + " Mia", 12) == ("x" * 10 + " " + THE_RIDER)[:12]
    long = "é" * 50 + " Mia " + "ü" * 50
    assert clean(long) == "é" * 50 + f" {THE_RIDER} " + "ü" * 50


def test_no_riders_leaves_text_untouched():
    assert redactor([])("Déplacer la leçon", None) == "Déplacer la leçon"



@pytest.mark.parametrize("riders,words,kept", [
    ([{"full_name": "Rosa"}, {"full_name": "Mary Smith"}], "Ros㏟ary Smith rode", " rode"),
    ([{"full_name": "Marc"}, {"full_name": "Olivia Brown"}], "Mar℅livia Brown rode", " rode"),
    ([{"full_name": "Tom"}, {"full_name": "Sarah Jones"}], "To㎧arah Jones", ""),
    ([{"full_name": "Sam"}], "SA㎧am", ""),
])
def test_matches_sharing_one_original_character_leave_no_fragment(riders, words, kept):
    """A compatibility character can fold to letters on both sides of a separator, so one match can end
    and the next begin inside it; the second must widen the replacement, never be dropped."""
    out = redactor(riders)(words, None)
    assert out == THE_RIDER + kept
    for fragment in ("ary", "Smith", "livia", "Brown", "arah", "Jones", "am"):
        assert fragment not in out.replace(THE_RIDER, "")
