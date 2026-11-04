"""core/ai_minor_names.redactor: young riders' names are found accent- and case-insensitively but
replaced in the original text, so everything else is sent exactly as written."""
import unicodedata

import pytest

from core.ai_minor_names import THE_RIDER, redactor, scrub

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
    assert clean("x" * 10 + " Mia", 12) == "x" * 10              # the cut falls in "the rider": it stops before it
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


# Second review (31 Oct): withheld on main and lost in the first redesign, or over-redacted by it.
@pytest.mark.parametrize("riders,words,expected", [
    ([{"full_name": "O´Neil"}], "Neil came", f"{THE_RIDER} came"),                    # ´ folds to a separator
    ([{"full_name": "Mary－Jane Lowe"}], "Mary came, Jane came", f"{THE_RIDER} came, {THE_RIDER} came"),
    ([{"full_name": "O＇Neil"}], "Neil came", f"{THE_RIDER} came"),
    ([{"full_name": "김 지수"}], "김 코치 김 came", f"{THE_RIDER} 코치 {THE_RIDER} came"),  # one-syllable family name
    ([{"full_name": "이 수"}], "수 came", f"{THE_RIDER} came"),
    ([{"full_name": "Lowe, Mia"}], "Lowe came", f"{THE_RIDER} came"),                 # comma, quotes, brackets
    ([{"full_name": 'Mia "Mimi" Lowe'}], "Mimi came", f"{THE_RIDER} came"),
    ([{"full_name": "Mia (Mimi) Lowe"}], "Mimi came", f"{THE_RIDER} came"),
    ([{"full_name": "山田さくら"}], "さくらさん 山田さん", f"{THE_RIDER}さん {THE_RIDER}さん"),  # Han and kana runs
])
def test_second_review_cases_are_withheld(riders, words, expected):
    assert redactor(riders)(words, None) == expected


@pytest.mark.parametrize("riders,words", [
    ([{"full_name": "ひかり"}], "しっかり練習した ばかりです"),   # kana names are never halved
    ([{"full_name": "あおい"}], "おいしいご飯"),
    ([{"full_name": "さくら"}], "いくらですか"),
    ([{"full_name": "エミリー"}], "リーダーが来た"),
    ([{"full_name": "J. Smith"}], "Just a test, J came"),        # a Latin initial is never a piece
])
def test_kana_names_and_initials_do_not_break_ordinary_text(riders, words):
    assert redactor(riders)(words, None) == words


def test_a_halfwidth_voiced_kana_is_one_letter():
    """ﾀﾞ is one letter as matched, so it is a whole-word piece, never a free one-letter piece."""
    assert redactor([{"full_name": "ﾀﾞ"}])("タ ダ came", None) == f"{THE_RIDER} {THE_RIDER} came"


# Third review (31 Oct): a mixed Han and kana given name, and ordinary spaced Korean.
def test_a_given_name_mixing_kana_and_han_is_withheld_whole():
    assert redactor([{"full_name": "山田まり子"}])("まり子さん まり子", None) == f"{THE_RIDER}さん {THE_RIDER}"


@pytest.mark.parametrize("riders,words,expected", [
    ([{"full_name": "김지수"}], "말을 탈 수 있다 지수가", f"말을 탈 수 있다 {THE_RIDER}가"),
    ([{"full_name": "이수진"}], "이 말은 조용하다 수진이", f"이 말은 조용하다 {THE_RIDER}이"),
    ([{"full_name": "한우진"}], "한 시간 탔다 우진아", f"한 시간 탔다 {THE_RIDER}아"),
])
def test_an_unspaced_korean_name_never_makes_one_syllable_everyday_words_pieces(riders, words, expected):
    assert redactor(riders)(words, None) == expected


# Lead, 31 Oct: a one-character name part followed directly by a personal honorific is withheld with it.
@pytest.mark.parametrize("riders,words,expected", [
    ([{"preferred_name": "花"}], "花ちゃんが来た", f"{THE_RIDER}が来た"),
    ([{"preferred_name": "花"}], "昨日花さんと乗った", f"昨日{THE_RIDER}と乗った"),
    ([{"preferred_name": "花"}], "花ﾁｬﾝ", THE_RIDER),                      # halfwidth kana honorific
    ([{"full_name": "김지수"}], "김씨가 왔다", f"{THE_RIDER}가 왔다"),     # family name of an unspaced name
    ([{"full_name": "김지수"}], "김양이 탔다", f"{THE_RIDER}이 탔다"),
    ([{"full_name": "王小明"}], "王先生的课", f"{THE_RIDER}的课"),
    ([{"full_name": "김 수"}], "수님 오셨어요", f"{THE_RIDER} 오셨어요"),  # a whole one-syllable part
    ([{"full_name": "山田花"}], "花ちゃんが来た", f"{THE_RIDER}が来た"),  # one-character given name, unspaced (review)
    ([{"full_name": "王明"}], "王先生的课", f"{THE_RIDER}的课"),          # two-character unspaced name (review)
    ([{"full_name": "(王明)"}], "王先生的课", f"{THE_RIDER}的课"),        # stray punctuation around the name
])
def test_a_one_character_name_part_before_an_honorific_is_withheld_with_it(riders, words, expected):
    assert redactor(riders)(words, None) == expected


@pytest.mark.parametrize("riders,words", [
    ([{"preferred_name": "花"}], "花火大会"),
    ([{"preferred_name": "花"}], "花が来た"),                 # known gap (B21 notes): no honorific, no match
    ([{"full_name": "김지수"}], "김치를 먹었다"),              # 김 alone is not a piece
    ([{"full_name": "김지수"}], "교수님이 오셨다"),            # a given-name syllable is not a titled part
    ([{"full_name": "山田まり子"}], "お子さんのレッスン"),     # a one-character run (子) is not a titled part
    ([{"full_name": "長谷川花子"}], "部長さんが来た"),         # only a two- or three-character name gives its ends
    ([{"full_name": "山田 花子"}], "お子さんのレッスン"),      # 子 ending a given name is never a titled part
    ([{"full_name": "林花子"}], "お子様の馬"),
])
def test_without_an_honorific_or_outside_a_name_part_the_character_is_left_alone(riders, words):
    assert redactor(riders)(words, None) == words


# ---- nothing is lost after a name (FF-16 smoke, 4 Nov: "two-point" reached the draft as "two-p") ----

FIXTURE = [{"full_name": "Smoke Minor R8 10312155 (synthetic)"}, {"full_name": "Smoke Minor Rider 10270231 (synthetic)"}]
LOWE = [{"full_name": "Mia Lowe"}]


def test_two_point_survives_a_second_pass_when_rider_is_a_name_part():
    washed = redactor(FIXTURE)
    once = washed("Smoke works on two-point", 300)
    assert once == "the rider works on two-point"
    assert scrub(once, washed) == once


@pytest.mark.parametrize("words,expected", [
    ("Mia works on two-point", "the rider works on two-point"),       # free text with scrub as its only pass
    ("Anna Lowe", "Anna the rider"),                                  # an adult sharing a family name
    ("Lowe's Star", "the rider's Star"),                              # a horse named with a young rider's name
    ("Mia and Mia worked on two-point with Mia", "the rider and the rider worked on two-point with the rider"),
])
def test_scrub_replaces_a_name_and_keeps_all_the_rest(words, expected):
    washed = redactor(LOWE)
    assert scrub(words, washed) == expected
    assert scrub({"id": "Mia", "values": {"reason": words}, "notes": [words]}, washed) == {
        "id": "Mia", "values": {"reason": expected}, "notes": [expected]}


def test_a_second_pass_changes_nothing():
    washed = redactor(FIXTURE + LOWE)
    for words in ("Smoke Minor Rider rode", "the rider and Mia", "Mia Lowe the rider", "The Rider, the rider, Mia's"):
        once = washed(words, None)
        assert washed(once, None) == once


@pytest.mark.parametrize("riders,words,expected", [
    (FIXTURE, "the rider", "the rider"),                              # reads the same whether replaced or not
    (FIXTURE, "The Rider rode", "The the rider rode"),                # not as the placeholder is written: a name
    (FIXTURE, "RIDER", THE_RIDER),
    (FIXTURE, "bathe rider", "bathe the rider"),                      # not its own words
    (FIXTURE, "the rider\u0301 rode", "the the rider rode"),          # the accent belongs to the name, so it runs past
    ([{"full_name": "Rider Lowe"}], "the rider Lowe", "the the rider"),   # a name running past it is still a name
    ([{"full_name": "Ava The"}], "the rider and The", "the rider and the rider"),
])
def test_only_the_exact_placeholder_is_left_alone(riders, words, expected):
    assert redactor(riders)(words, None) == expected


@pytest.mark.parametrize("riders", [LOWE, []], ids=["names", "no names"])
@pytest.mark.parametrize("words,limit,expected", [
    ("hello world again", 11, "hello world"),                         # a word ending at the limit is whole
    ("hello world again", 12, "hello world"),
    ("hello world again", 13, "hello world"),
    ("hello world again", 16, "hello world"),
    ("hello world again", 17, "hello world again"),
    ("hello   world", 7, "hello"),
    ("hello", 3, "hel"),                                              # no space in reach
    ("  hello", 4, "  he"),
    ("\u3042\u3044\u3046\u3048\u304a", 3, "\u3042\u3044\u3046"),
])
def test_a_limit_ends_at_a_space_where_one_is_in_reach(riders, words, limit, expected):
    assert redactor(riders)(words, limit) == expected


@pytest.mark.parametrize("riders,words,limit,expected", [
    (LOWE, "go to Miami today", 9, "go to"),                          # a cut word would have read "Mia"
    (LOWE, "Miami", 3, ""),
    (LOWE, "x-Miami", 5, "x-"),
    (LOWE, "Lowestoft", 4, ""),
    ([{"full_name": "\u82b1"}], "\u82b1\u706b", 1, ""),               # \u82b1 alone is a name; in \u82b1\u706b it is not
])
def test_a_cut_never_leaves_a_name_that_was_not_there(riders, words, limit, expected):
    washed = redactor(riders)
    assert washed(words) == words                                     # not a name until something shortens it
    assert washed(words, limit) == expected


def test_a_limit_counts_the_withheld_text():
    assert clean("Mia rode well", 200) == "the rider rode well"
    assert clean("Mia rode well", 19) == "the rider rode well"
    assert clean("Mia rode well", 18) == "the rider rode"
    assert clean("Mia rode well", 9) == THE_RIDER
    assert clean(7, 3) == 7 and clean(None, 3) is None
