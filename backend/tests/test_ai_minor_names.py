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


# Scripts written without spaces: a name is followed directly by a particle, so it matches without a
# word boundary (lead, 31 Oct). A one-character name keeps the boundary, and Latin names keep theirs.
NO_SPACE_RIDERS = [{"full_name": "山田 花子"}, {"full_name": "김지수"}, {"full_name": "王小明"},
                   {"full_name": "สมชาย ใจดี"}, {"preferred_name": "花"}, {"full_name": "Mia Lowe"}]


@pytest.mark.parametrize("words,expected", [
    ("花子さんのレッスン", f"{THE_RIDER}さんのレッスン"),            # Japanese given name + honorific
    ("山田さんが来た", f"{THE_RIDER}さんが来た"),                    # family name + particle
    ("지수가 탔다", f"{THE_RIDER}가 탔다"),                          # Korean given name from an unspaced full name
    ("김지수 왔어요", f"{THE_RIDER} 왔어요"),
    ("小明的课", f"{THE_RIDER}的课"),                                # Chinese given name from an unspaced full name
    ("สมชายขี่ม้า", f"{THE_RIDER}ขี่ม้า"),                          # Thai
    ("Mia and 花子 rode", f"{THE_RIDER} and {THE_RIDER} rode"),     # mixed scripts
])
def test_names_in_no_space_scripts_are_withheld_against_particles(words, expected):
    assert redactor(NO_SPACE_RIDERS)(words, None) == expected


@pytest.mark.parametrize("words", ["花火大会", "今日は晴れです", "지난주에 탔다", "Miami and Lowell", "明天见"])
def test_ordinary_text_without_the_name_is_left_alone(words):
    """A one-character name (花) keeps the word boundary, so 花火 is not touched; Latin names keep theirs."""
    assert redactor(NO_SPACE_RIDERS)(words, None) == words


def test_a_one_character_name_standing_alone_is_still_withheld():
    assert redactor(NO_SPACE_RIDERS)("花 rode today", None) == f"{THE_RIDER} rode today"


# Review of the first version (31 Oct): every case below leaked or over-redacted then.
@pytest.mark.parametrize("riders,words,expected", [
    # Overlapping names: every match at every position is withheld, so one name never shields another.
    ([{"full_name": "王 明"}, {"full_name": "李 明华"}], "王 明华 came", f"{THE_RIDER} came"),
    ([{"full_name": "山田 花"}, {"full_name": "鈴木 花子"}], "山田 花子 came", f"{THE_RIDER} came"),
    ([{"full_name": "李 Anna"}, {"full_name": "Annabel Smith"}], "李 Annabel Smith", THE_RIDER),
    # A spaced-script name against text in a no-space script.
    ([{"full_name": "Mia Lowe"}], "Miaさん Mia가 Lowe先生 和Mia一起", f"{THE_RIDER}さん {THE_RIDER}가 {THE_RIDER}先生 和{THE_RIDER}一起"),
    # Halfwidth katakana, long unspaced names, 々, interpuncts and mixed scripts without a separator.
    ([{"full_name": "ﾊﾅｺ"}], "ハナコさん ﾊﾅｺさん", f"{THE_RIDER}さん {THE_RIDER}さん"),
    ([{"full_name": "長谷川花子"}], "花子さん", f"{THE_RIDER}さん"),
    ([{"full_name": "林菜々子"}], "菜々子さん", f"{THE_RIDER}さん"),
    ([{"full_name": "マリア・ロペス"}], "マリアさん", f"{THE_RIDER}さん"),
    ([{"full_name": "玛丽·史密斯"}], "玛丽的课", f"{THE_RIDER}的课"),
    ([{"full_name": "花子Smith"}], "花子さん Smith先生", f"{THE_RIDER}さん {THE_RIDER}先生"),
    # A one-letter no-space name is a whole word only.
    ([{"preferred_name": "花"}], "花火大会 花 came 花、来た", f"花火大会 {THE_RIDER} came {THE_RIDER}、来た"),
])
def test_review_cases_are_withheld_exactly(riders, words, expected):
    assert redactor(riders)(words, None) == expected


@pytest.mark.parametrize("riders,words", [
    ([{"preferred_name": "ฟ้า"}], "ม้ามาที่บ้านแล้ว"),     # Thai is never split into marks
    ([{"preferred_name": "ปุ๊ก"}], "ไก่กินข้าว"),
    ([{"full_name": "ปิติ"}, {"full_name": "ติมา"}], "พวกเขามาแล้ว"),
    ([{"full_name": unicodedata.normalize("NFD", "김지수")}], "수요일 수업"),  # a decomposed name is split by syllable
])
def test_names_are_never_split_into_marks_or_jamo(riders, words):
    assert redactor(riders)(words, None) == words
