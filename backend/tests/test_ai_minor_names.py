"""core/ai_minor_names.redactor: young riders' names are found accent- and case-insensitively but
replaced in the original text, so everything else is sent exactly as written."""
import unicodedata

import pytest

from core.ai_minor_names import THE_RIDER, day, redactor, scrub, shorten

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
    assert clean("x" * 10 + " Mia", 12) == "x" * 10              # the limit falls in "the rider": it stops before it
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
    ("hello", 3, ""),                                                 # a word that does not fit goes whole
    ("two-point", 5, ""),
    ("  hello", 4, ""),
    ("Supercalifragilistic is", 5, ""),
    ("ab two-point", 7, "ab"),
])
def test_a_limit_never_cuts_a_word_short(riders, words, limit, expected):
    assert redactor(riders)(words, limit) == expected


@pytest.mark.parametrize("riders", [LOWE, []], ids=["names", "no names"])
@pytest.mark.parametrize("words,limit,kept", [
    ("\u3042" * 5, 3, 3),                                              # a script written without spaces has no word to keep
    ("Note: " + "\u3042" * 500, 300, 300),                             # a space far back does not lose the field
    ("\u3042 " + "\u0e01" * 500, 300, 300),
    ("see https://example.com/" + "a" * 400 + " and more", 300, 300),   # longer than any word
    ("x " + "-".join(["word"] * 100), 300, 300),
    ("x" * 41 + " y", 40, 40),
], ids=["kana", "space far back", "thai", "link", "hyphen chain", "past the longest word"])
def test_text_with_no_word_to_keep_is_cut_at_the_limit(riders, words, limit, kept):
    assert redactor(riders)(words, limit) == words[:kept]


def test_a_word_as_long_as_the_longest_goes_whole_and_one_longer_does_not():
    keep = redactor([])
    assert keep("ab " + "x" * 40 + " y", 42) == "ab"
    assert keep("ab " + "x" * 41 + " y", 43) == "ab " + "x" * 40


@pytest.mark.parametrize("words,limit,expected", [
    ("Mia " + "\u3042" * 500, 300, THE_RIDER + " " + "\u3042" * 290),
    ("Mia" + "\u3042" * 500, 300, THE_RIDER + "\u3042" * 291),
    ("Mia\u3000" + "\u3042" * 500, 300, THE_RIDER + "\u3000" + "\u3042" * 290),
], ids=["space", "no space", "ideographic space"])
def test_a_field_survives_a_name_before_a_long_run(words, limit, expected):
    assert redactor(LOWE)(words, limit) == expected


@pytest.mark.parametrize("words,limit,expected", [
    ("Vet asked Mia about the fence", 13, "Vet asked"),               # never half of the placeholder
    ("Vet asked Mia about the fence", 12, "Vet asked"),
    ("Vet asked Mia about the fence", 19, "Vet asked the rider"),
    ("x" * 10 + " Mia", 14, "x" * 10),
    ("Mia", 2, ""),
    ("\u3042" * 8 + "Mia" + "\u3042" * 8, 12, "\u3042" * 8),            # nor where the limit falls in a run
    ("Mia's horse", 9, ""),                                           # nor when what follows it shares its word
    ("Mia's horse", 10, ""),
    ("Mia's horse", 11, "the rider's"),
    ("Coach saw Mia, then left", 19, "Coach saw"),
    ("Coach saw Mia. Next", 19, "Coach saw"),
    ("(Mia) rode", 10, ""),
    ("-" * 45 + "Mia", 48, "-" * 45),                                 # nor in a run longer than any word
    ("Mia-" + "x" * 30, 12, ""),
])
def test_a_limit_keeps_the_placeholder_whole(words, limit, expected):
    assert redactor(LOWE)(words, limit) == expected


@pytest.mark.parametrize("riders,words,limit,expected", [
    (LOWE, "go to Miami today", 9, "go to"),
    (LOWE, "Miami", 3, ""),
    (LOWE, "x-Miami", 5, ""),
    (LOWE, "Lowestoft", 4, ""),
    (LOWE, "\u3042\u3042Miami", 5, "\u3042\u3042"),                       # "Miami" is a word of its own here
    (LOWE, "ab " + "x" * 40 + "-Miami", 47, "ab " + "x" * 40 + "-"),      # longer than a word: the same
    ([{"full_name": "\u82b1"}], "\u82b1\u706b", 1, ""),               # \u82b1 alone is a name; in \u82b1\u706b it is not
    ([{"full_name": "\u82b1"}], "ab \u82b1\u706b", 4, "ab"),
    ([{"full_name": "\u82b1"}, {"full_name": "Mia"}], "\u82b1Miami" + "x" * 50, 4, ""),  # stopping before one leaves another
])
def test_a_cut_never_leaves_a_name_that_was_not_there(riders, words, limit, expected):
    washed = redactor(riders)
    assert washed(words) == words                                     # not a name until something shortens it
    assert washed(words, limit) == expected


@pytest.mark.parametrize("riders,words,limit,expected", [
    ([{"full_name": "Rider Mia"}, {"full_name": "Ann"}], "Ann Miami-" + "x" * 50, 13, THE_RIDER),
    ([{"full_name": "Rider Mia"}], "Coach saw the rider Miami-" + "x" * 50, 23, "Coach saw the rider"),
    ([{"full_name": "Rider M"}], "the rider Miles-" + "x" * 50, 11, THE_RIDER),
    ([{"full_name": "Emma Rider"}], "Coach saw the rider\uff9ea today", 20, "Coach saw the rider"),
    ([{"full_name": "Emma Rider"}], "the rider\u0301" + "x" * 50, 10, THE_RIDER),
])
def test_stopping_before_a_name_at_the_end_keeps_a_placeholder_whole(riders, words, limit, expected):
    assert redactor(riders)(words, limit) == expected


def test_the_no_names_path_keeps_a_placeholder_whole_too():
    assert redactor([])("the rider\u2105 and more", 9) == ""


@pytest.mark.parametrize("riders,words,limit,expected", [
    (LOWE, "Coach\u5148\u751f is here", 3, ""),                         # a Latin word touching a no-space character is a word
    (LOWE, "Thoroughbred\u5148\u751f", 5, ""),
    (LOWE, "Thoroughbred\u5148\u751f", 12, "Thoroughbred"),
    (LOWE, "\u5148\u751fThoroughbred", 2, "\u5148\u751f"),
    (LOWE, "\u5148\u751fThoroughbred", 5, "\u5148\u751f"),
    (LOWE, "\u5148\u751fThoroughbred\u5148\u751f", 9, "\u5148\u751f"),
    (LOWE, "\u5148\u751f" + "x" * 41, 5, "\u5148\u751fxxx"),               # past the longest word
    (LOWE, "x" * 39 + "\u5148" * 10, 5, ""),                           # the no-space run after a word is not part of it
])
def test_a_cut_beside_a_no_space_character_still_keeps_the_word(riders, words, limit, expected):
    assert redactor(riders)(words, limit) == expected


@pytest.mark.parametrize("riders,words,limit,expected", [
    (LOWE, "Mia\uff9emi", 4, ""),                                      # U+FF9E folds to nothing and is not "combining"
    (LOWE, "note Mia\uff9emi ok", 9, "note"),
    (LOWE, "Mia\u0f73mi-" + "x" * 50, 4, ""),
    ([{"full_name": "\u82b1"}], "\u82b1\uff9e\u706b", 2, ""),
])
def test_a_mark_that_folds_to_nothing_stays_with_a_name_at_a_cut(riders, words, limit, expected):
    assert redactor(riders)(words, limit) == expected


def test_a_name_followed_by_a_mark_that_folds_to_nothing_takes_the_mark():
    assert clean("Mia\uff9e rode") == THE_RIDER + " rode"


def test_the_end_alone_is_read_again_so_a_name_earlier_never_costs_the_text():
    washed = redactor([{"full_name": "Mia"}, {"full_name": "Rider J"}])
    assert washed("Mia J rode well today and more words after that", 34) == "the the rider rode well today and"


@pytest.mark.parametrize("riders,words,expected", [
    ([{"full_name": "\u82b1\u5b50"}], "with Coach\u82b1\u5b50 today", "with Coach the rider today"),
    ([{"full_name": "\u82b1\u5b50"}], "\u82b1\u5b50Coach", "the rider Coach"),
    ([{"full_name": "\u82b1\u5b50"}], "\u82b1\u5b50" + "2", "the rider2"),
    ([{"full_name": "\u82b1\u5b50"}, {"full_name": "\u592a\u90ce"}], "\u82b1\u5b50\u592a\u90ce", "the rider the rider"),
    ([{"full_name": "\u82b1\u5b50"}], "\u82b1\u5b50\u3055\u3093", "the rider\u3055\u3093"),    # no space owed in a no-space script
])
def test_the_placeholder_stands_as_its_own_words_beside_a_word(riders, words, expected):
    assert redactor(riders)(words, None) == expected


def test_a_placeholder_beside_a_word_survives_a_second_pass_and_a_cut():
    washed = redactor(FIXTURE + [{"full_name": "\u82b1\u5b50"}])
    once = washed("Lesson with Coach\u82b1\u5b50 today", None)
    assert scrub(once, washed) == once == "Lesson with Coach the rider today"
    assert washed("Coach\u82b1\u5b50 and a long note about the fence and the gate", 30) == "Coach the rider and a long"


def test_rider_as_a_prefix_is_not_the_placeholder():
    assert redactor([{"full_name": "The Ava"}])("the riderless horse", None) == "the rider riderless horse"


def test_a_limit_counts_the_withheld_text():
    assert clean("Mia rode well", 200) == "the rider rode well"
    assert clean("Mia rode well", 19) == "the rider rode well"
    assert clean("Mia rode well", 18) == "the rider rode"
    assert clean("Mia rode well", 9) == THE_RIDER
    assert clean(7, 3) == 7 and clean(None, 3) is None
    assert redactor([])(7, 3) == 7 and redactor([])(None, 3) is None


# ---- names the matcher used to miss (review of the scrub fix, 4 Nov) ----

@pytest.mark.parametrize("riders,words,expected", [
    (LOWE, "Mia2 rode", "the rider2 rode"),                           # a digit or "_" is not part of a word
    (LOWE, "Mia_Lowe rode", "the rider_the rider rode"),
    (LOWE, "M\u200bia rode", "the rider rode"),                        # invisible characters inside a name
    (LOWE, "M\u00adia rode", "the rider rode"),
    (LOWE, "M\u200dia rode", "the rider rode"),
    (LOWE, "M\u2060ia rode", "the rider rode"),
    (LOWE, "M\ufeffia rode", "the rider rode"),
    (LOWE, "Mia\u200bLowe rode", "the rider the rider rode"),             # the same character between two names
    (LOWE, "Coach\u200bMia rode", "Coach\u200bthe rider rode"),
    (LOWE, "Mia\u00adLowe rode", "the rider the rider rode"),
    (LOWE, "Mia2 and Mia12 rode", "the rider2 and the rider12 rode"),
    (LOWE, "Notes: Hay\\nMia rides", "Notes: Hay\\n the rider rides"),        # an escape left in pasted text
    (LOWE, '{"note":"Hay\\tMia"} trailing', '{"note":"Hay\\t the rider"} trailing'),
    ([{"full_name": "Sigurdur"}], "Sigur\u00f0ur rode", "the rider rode"),   # letters with no accent to strip
    ([{"full_name": "Sigur\u00f0ur"}], "Sigurdur rode", "the rider rode"),
    ([{"full_name": "Hanna"}], "\u0126anna rode", "the rider rode"),
    ([{"full_name": "Dan"}], "\u00d0an rode", "the rider rode"),
    ([{"full_name": "Noma"}], "\u014aoma rode", "the rider rode"),
    ([{"full_name": "Strau\u00df"}], "STRAU\u1e9e rode", "the rider rode"),
])
def test_a_name_in_these_forms_is_withheld(riders, words, expected):
    assert redactor(riders)(words, None) == expected


@pytest.mark.parametrize("words", ["Miami rode", "Amia rode", "Mias rode", "Lowest bid", "Dianne"])
def test_a_longer_word_holding_a_name_is_left_alone(words):
    assert redactor(LOWE)(words, None) == words


@pytest.mark.parametrize("riders,words", [
    ([{"full_name": "Ed Lowe"}], "3f1ed4a2-90b1-4c11-8a11-0123456789ab"),     # record ids
    ([{"full_name": "Ed Lowe"}], "ed4a-90b1"),
    ([{"full_name": "Tom St. John"}], "1st ride"),
    ([{"full_name": "Mo Lowe"}], "3mo old"),
    ([{"full_name": "Rider 12"}], "112 lbs"),
    ([{"full_name": "-"}], "2026-03-10"),
], ids=["id", "id at a segment start", "1st", "3mo", "112", "a dash"])
def test_digits_beside_letters_are_not_a_name(riders, words):
    assert redactor(riders)(words, None) == words


@pytest.mark.parametrize("words,expected", [
    ("Will signs and the barn will end it", "the rider signs and the barn will end it"),
    ("The rider will lowe is a minor", "The rider the rider is a minor"),   # the whole name is a name
    ("the barn may end it", "the barn may end it"),
])
def test_an_ordinary_word_stays_only_in_lower_case(words, expected):
    assert redactor([{"full_name": "Will Lowe"}, {"full_name": "May Lowe"}], ordinary=frozenset({"will", "may"}))(words, None) == expected


def test_a_generator_of_riders_masks_like_a_list():
    assert redactor(rider for rider in LOWE)("Mia rode", None) == "the rider rode"


def test_a_rider_whose_whole_name_is_an_ordinary_word_is_still_that_rider():
    assert redactor([{"full_name": "Rose"}], ordinary=frozenset({"rose"}))("minor rose signs", None) == "minor the rider signs"
    assert redactor([{"full_name": "Rose Lowe"}], ordinary=frozenset({"rose"}))("the rose garden", None) == "the rose garden"


def test_lines_are_masked_one_at_a_time_and_kept_as_they_were():
    from core.ai_minor_names import _withheld_text
    calls = []

    def clean(value, limit):
        calls.append(value)
        return value.replace("Mia", THE_RIDER)
    assert _withheld_text("Mia rode\r\nHay first\n\nMia again", clean) == "the rider rode\r\nHay first\n\nthe rider again"
    assert len(calls) == 4


def test_a_name_glued_to_another_name_is_found_once_that_one_has_gone():
    washed = redactor([{"full_name": "Mia"}, {"full_name": "\u82b1\u5b50Smith"}])
    assert washed("\u82b1\u5b50SmithMia", None) == "the rider the rider"


def test_shorten_keeps_whole_words_and_leaves_short_text_and_other_values_alone():
    assert shorten("Hay first and then Katherine", 21) == "Hay first and then"
    assert shorten("Hay", 21) == "Hay"
    assert shorten(7, 2) == 7 and shorten(None, 2) is None


@pytest.mark.parametrize("words,limit,expected", [
    ("Hay," * 20 + "Katherine,Tom", 84, "Hay," * 20),                 # a run past a word stops after a separator
    ("https://example.test/" + "a/" * 30 + "Katherine/x", 85, "https://example.test/" + "a/" * 30),
    ("x" * 300, 200, "x" * 200),                                      # all one run: nothing to stop at
    ("\u3042" * 300, 200, "\u3042" * 200),
])
def test_shorten_in_a_run_longer_than_a_word(words, limit, expected):
    assert shorten(words, limit) == expected


@pytest.mark.parametrize("value,expected", [
    ("2026-03-10T08:00:00+00:00", "2026-03-10"), ("2026-03-10", "2026-03-10"), ("Christopher Lowe", ""), ("2026-03-101", ""), (None, ""), ("", "")])
def test_day_is_the_date_at_the_start_of_a_field_and_nothing_else(value, expected):
    assert day(value) == expected
