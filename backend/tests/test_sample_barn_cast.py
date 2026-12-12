"""The cast is input to the seed: a JSON file named at run time, checked before anything is written.

The one cast in the repository is the fixture beside these tests, with working names only. Nothing here counts
people or horses: every expectation is read from the fixture itself.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from scripts.sample_barn import cast, clock, layout

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_barn_cast.json"
MARKER = "DO-NOT-ECHO-THIS-VALUE"


@pytest.fixture
def sheet():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _index(rows, **where):
    for index, row in enumerate(rows):
        if all(row.get(key) == value for key, value in where.items()):
            return index
    raise AssertionError(f"the fixture has no row with {sorted(where)}")


# ---- the fixture is a cast the seed accepts -----------------------------------------------------------------

def test_the_fixture_is_a_cast_the_seed_accepts(sheet):
    assert cast.check(sheet) == []
    loaded = cast.load(FIXTURE)
    assert [person.key for person in loaded.people] == [row["key"] for row in sheet["people"]]
    assert [horse.name for horse in loaded.horses] == [row["name"] for row in sheet["horses"]]
    assert len(loaded.skit_moments) == len(sheet["skit_moments"])
    assert loaded.barn_name == sheet["barn"]["name"] and loaded.second_barn_name == sheet["barn"]["second_barn"]
    assert loaded.time_zone == clock.BARN_ZONE_NAME


def test_the_people_who_sign_in_are_the_ones_the_file_says(sheet):
    loaded = cast.build(sheet)
    assert [person.key for person in loaded.sign_ins()] == [row["key"] for row in sheet["people"] if row["signs_in"]]
    for person in loaded.people:
        assert person.arrives in (cast.CREATES_FIRST_BARN, cast.CREATES_SECOND_BARN, cast.INVITED,
                                  cast.OWNER_RECORD, cast.GUARDED_RIDER)
        if not person.signs_in:
            assert person.arrives in (cast.OWNER_RECORD, cast.GUARDED_RIDER), "no sign-in means no account"


def test_stalls_filled_held_and_empty_come_from_the_file(sheet):
    loaded = cast.build(sheet)
    filled, held, empty = loaded.stalls_filled(), loaded.stalls_on_hold(), loaded.stalls_empty()
    assert filled == [row["stall"] for row in sheet["horses"]]
    assert held == [row["stall"] for row in sheet["stalls_on_hold"]]
    assert sorted(filled + held + empty) == sorted(layout.stalls())
    assert len(set(filled + held + empty)) == len(filled) + len(held) + len(empty)


def test_a_skit_moment_may_name_several_horses_in_one_string(sheet):
    several = [row for row in sheet["skit_moments"] if cast.SKIT_HORSE_SEPARATOR in row["horse"]]
    assert several, "the fixture carries a moment that names more than one horse"
    loaded = cast.build(sheet)
    names = {horse.name for horse in loaded.horses}
    for moment, row in zip(loaded.skit_moments, sheet["skit_moments"]):
        assert moment.horses == tuple(row["horse"].split(cast.SKIT_HORSE_SEPARATOR))
        assert set(moment.horses) <= names


def test_only_a_typed_phrase_is_promised_word_for_word(sheet):
    loaded = cast.build(sheet)
    typed = [moment for moment in loaded.skit_moments if moment.typed]
    assert [moment.exact_text for moment in typed] == [
        row["exact_text"] for row in sheet["skit_moments"] if row["text_kind"] == "typed"]
    assert typed, "the fixture carries a typed phrase"


# ---- the seed reads only the keys it uses -------------------------------------------------------------------

def test_keys_the_seed_does_not_know_are_ignored(sheet):
    plain = cast.build(sheet)
    extra = copy.deepcopy(sheet)
    extra["a_key_from_a_later_cast"] = {"anything": [1, 2, 3]}
    extra["people"][0]["a_field_from_a_later_cast"] = MARKER
    extra["horses"][0]["a_field_from_a_later_cast"] = {"nested": MARKER}
    extra["barn"]["a_field_from_a_later_cast"] = MARKER
    assert cast.check(extra) == []
    assert cast.build(extra) == plain


def test_the_keys_the_fixture_marks_as_not_for_the_seed_change_nothing(sheet):
    plain = cast.build(sheet)
    stripped = copy.deepcopy(sheet)
    for key in ("about", "consent", "small_print_proposed", "open_questions_for_the_founder", "stall_counts"):
        assert key in stripped, key
        del stripped[key]
    for row in stripped["people"] + stripped["horses"]:
        row.pop("founder_named", None)
        row.pop("name_approved", None)
    assert cast.build(stripped) == plain


def test_optional_fields_may_be_absent_or_to_be_confirmed(sheet):
    loaded = cast.build(sheet)
    unknown_age = [horse for horse, row in zip(loaded.horses, sheet["horses"]) if row["age"] is None]
    assert unknown_age and all(horse.age is None for horse in unknown_age)
    without_email = [person for person, row in zip(loaded.people, sheet["people"]) if "email" not in row]
    assert without_email and all(person.email is None and not person.signs_in for person in without_email)


# ---- a wrong cast stops the run, and says where -------------------------------------------------------------

def _broken(sheet, case):
    people, horses = sheet["people"], sheet["horses"]
    guarded = _index(people, role="minor_rider")
    if case == "unknown role":
        people[1]["role"] = MARKER
        return "people[1].role is not a role the seed knows"
    if case == "owner key does not resolve":
        horses[2]["owner"] = MARKER
        return "horses[2].owner does not name a person"
    if case == "barn creator without a phone":
        creator = _index(people, role="barn_owner")
        del people[creator]["phone"]
        return f"people[{creator}].phone is missing for a person who creates a barn"
    if case == "horse owned by a child rider":
        horses[2]["owner"] = people[guarded]["key"]
        return "horses[2].owner names a person who cannot own a horse of the first barn"
    if case == "horse owned by the second barn's manager":
        horses[2]["owner"] = people[_index(people, role="second_barn_manager")]["key"]
        return "horses[2].owner names a person who cannot own a horse of the first barn"
    if case == "guardian key does not resolve":
        people[guarded]["guardian"] = MARKER
        return f"people[{guarded}].guardian does not name a person"
    if case == "guardian is the rider":
        people[guarded]["guardian"] = people[guarded]["key"]
        return f"people[{guarded}].guardian names the person themselves"
    if case == "guardian does not sign in":
        people[guarded]["guardian"] = people[_index(people, role="horse_owner", signs_in=False)]["key"]
        return f"people[{guarded}].guardian names a person who does not sign in"
    if case == "guarded rider without a guardian":
        del people[guarded]["guardian"]
        return f"people[{guarded}].guardian is missing"
    if case == "skit horse does not exist":
        sheet["skit_moments"][0]["horse"] = MARKER
        return "skit_moments[0].horse names a horse that is not in horses (name 1)"
    if case == "one of several skit horses does not exist":
        index = next(i for i, row in enumerate(sheet["skit_moments"]) if cast.SKIT_HORSE_SEPARATOR in row["horse"])
        sheet["skit_moments"][index]["horse"] += cast.SKIT_HORSE_SEPARATOR + MARKER
        position = len(sheet["skit_moments"][index]["horse"].split(cast.SKIT_HORSE_SEPARATOR))
        return f"skit_moments[{index}].horse names a horse that is not in horses (name {position})"
    if case == "sign-in for a role that has none":
        people[guarded]["signs_in"] = True
        return f"people[{guarded}].signs_in is true for a role that has no sign-in"
    if case == "no sign-in for a role that needs one":
        index = _index(people, role="trainer")
        people[index]["signs_in"] = False
        return f"people[{index}].signs_in is false for a role that needs a sign-in"
    if case == "sign-in without an address":
        index = _index(people, role="barn_staff")
        del people[index]["email"]
        return f"people[{index}].email is missing for a person who signs in"
    if case == "person key repeated":
        people[3]["key"] = people[0]["key"]
        return "people[3].key repeats people[0].key"
    if case == "horse name repeated":
        horses[4]["name"] = horses[1]["name"]
        return "horses[4].name repeats horses[1].name"
    if case == "stall repeated":
        horses[4]["stall"] = horses[1]["stall"]
        return "horses[4].stall repeats horses[1].stall"
    if case == "stall not in the building":
        horses[0]["stall"] = MARKER
        return "horses[0].stall is not a stall of the building"
    if case == "horse in a stall on hold":
        horses[0]["stall"] = sheet["stalls_on_hold"][0]["stall"]
        return "horses[0].stall is on hold"
    if case == "another time zone":
        sheet["barn"]["time_zone"] = "Europe/London"
        return f"barn.time_zone is not {clock.BARN_ZONE_NAME}"
    if case == "nobody creates the first barn":
        index = _index(people, role="barn_owner")
        people[index]["role"] = "barn_manager"
        return "people must hold exactly one person who creates the first barn"
    if case == "age that is not a number":
        horses[1]["age"] = MARKER
        return "horses[1].age is not a number or null"
    raise AssertionError(case)


WRONG = (
    "unknown role", "owner key does not resolve", "guardian key does not resolve", "guardian is the rider",
    "guardian does not sign in", "guarded rider without a guardian", "skit horse does not exist",
    "one of several skit horses does not exist", "sign-in for a role that has none",
    "no sign-in for a role that needs one", "sign-in without an address", "person key repeated",
    "horse name repeated", "stall repeated", "stall not in the building", "horse in a stall on hold",
    "another time zone", "nobody creates the first barn", "age that is not a number",
    "barn creator without a phone", "horse owned by a child rider", "horse owned by the second barn's manager",
)


@pytest.mark.parametrize("case", WRONG)
def test_a_wrong_cast_stops_the_run_and_names_the_place(sheet, case):
    expected = _broken(sheet, case)
    problems = cast.check(sheet)
    assert expected in problems
    with pytest.raises(cast.CastError) as stopped:
        cast.build(sheet)
    assert expected in stopped.value.problems
    assert MARKER not in str(stopped.value), "a problem names the place, never the value found there"


def test_every_problem_is_reported_at_once(sheet):
    first = _broken(sheet, "unknown role")
    second = _broken(sheet, "owner key does not resolve")
    third = _broken(sheet, "skit horse does not exist")
    problems = cast.check(sheet)
    assert {first, second, third} <= set(problems)


def test_no_problem_quotes_a_name_or_an_address_from_the_file(sheet):
    values = {row[field] for row in sheet["people"] for field in ("display_name", "email", "phone") if row.get(field)}
    values |= {row["name"] for row in sheet["horses"]} | {sheet["barn"]["name"], sheet["barn"]["second_barn"]}
    for case in WRONG:
        broken = copy.deepcopy(sheet)
        _broken(broken, case)
        text = " ".join(cast.check(broken))
        assert not [value for value in values if value in text], case


@pytest.mark.parametrize("path, problem", [
    (None, "no cast file was named"), ("", "no cast file was named"), ("   ", "no cast file was named"),
    ("no/such/cast.json", "the cast file could not be read"),
], ids=["not-named", "empty", "blank", "not-there"])
def test_without_a_cast_file_the_run_stops(path, problem):
    with pytest.raises(cast.CastError) as stopped:
        cast.load(path)
    assert stopped.value.problems == [problem]
    assert "no/such" not in str(stopped.value)


def test_a_file_that_is_not_a_cast_stops_the_run(tmp_path):
    not_json = tmp_path / "cast.json"
    not_json.write_text("{ this is not JSON " + MARKER, encoding="utf-8")
    with pytest.raises(cast.CastError) as stopped:
        cast.load(not_json)
    assert stopped.value.problems == ["the cast file is not valid JSON"] and MARKER not in str(stopped.value)

    a_list = tmp_path / "list.json"
    a_list.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(cast.CastError) as stopped:
        cast.load(a_list)
    assert stopped.value.problems == ["the cast is not a JSON object"]


def test_no_cast_is_written_into_the_package():
    """The cast is input, not source: the package holds no JSON, and no person or horse of the fixture is named in
    its code."""
    package = Path(cast.__file__).resolve().parent
    assert [path.name for path in package.rglob("*.json")] == []
    sheet = json.loads(FIXTURE.read_text(encoding="utf-8"))
    names = {row["display_name"] for row in sheet["people"]} | {row["name"] for row in sheet["horses"]}
    names |= {row["email"] for row in sheet["people"] if row.get("email")}
    names |= {sheet["barn"]["name"], sheet["barn"]["second_barn"]}
    script = package.parent / "seed_sample_barn.py"
    for path in sorted(package.rglob("*.py")) + [script]:
        text = path.read_text(encoding="utf-8")
        assert not [name for name in names if name in text], path.name


def test_the_private_words_cover_every_name_address_and_number(sheet):
    """What must never reach a terminal: taken out of the app's words for a refused step (``driver``)."""
    built = cast.build(sheet)
    words = set(built.private_words())
    for row in sheet["people"]:
        for field in ("display_name", "email", "phone"):
            assert not row.get(field) or row[field] in words
        assert all(part in words for part in row["display_name"].split() if len(part) >= 3)
    assert {row["name"] for row in sheet["horses"]} <= words
    assert {sheet["barn"]["name"], sheet["barn"]["second_barn"]} <= words


def test_the_barns_place_is_read_where_the_file_gives_one(sheet):
    assert cast.build(sheet).town == sheet["barn"]["town"]
    assert cast.build(sheet).address is None and cast.build(sheet).state is None and cast.build(sheet).country is None
    sheet["barn"].update({"address": "1 Barn Lane", "state": "NY", "country": "US"})
    built = cast.build(sheet)
    assert (built.address, built.state, built.country) == ("1 Barn Lane", "NY", "US")


@pytest.mark.parametrize("where", ["horses", "stalls_on_hold"])
def test_a_stall_the_building_does_not_have_stops_the_run_and_is_named(sheet, where):
    """The building is the property, kept in code (``layout``). A horse or a hold in a stall it does not have
    stops the run, and the stall is named: a stall is part of the building, not of anyone's details."""
    missing = "C3"
    assert missing not in layout.stalls()
    sheet[where][0]["stall"] = missing
    expected = (f"{where}[0].stall names a stall the building does not have: {missing}")
    assert expected in cast.check(sheet)
    with pytest.raises(cast.CastError) as stopped:
        cast.build(sheet)
    assert expected in stopped.value.problems


def test_only_something_that_reads_as_a_stall_is_quoted(sheet):
    sheet["horses"][0]["stall"] = "a name typed into the wrong field"
    sheet["stalls_on_hold"][0]["stall"] = {"not": "text"}
    problems = cast.check(sheet)
    assert "horses[0].stall is not a stall of the building" in problems
    assert "stalls_on_hold[0].stall is not a stall of the building" in problems
    assert "typed" not in " ".join(problems)


def test_the_second_barns_manager_has_one_spelling(sheet):
    index = _index(sheet["people"], role="second_barn_manager")
    sheet["people"][index]["role"] = "maple_hill_manager"
    assert f"people[{index}].role is not a role the seed knows" in cast.check(sheet)


# ---- parts: which horse plays which part is said by the file, never chosen by position ---------------------

def test_the_fixture_says_which_horse_plays_each_part_it_names(sheet):
    loaded = cast.build(sheet)
    assert sheet["parts"], "the fixture names its parts"
    for part, name in sheet["parts"].items():
        assert part in cast.PARTS
        assert loaded.part_horse(part).name == name
        assert name in [row["name"] for row in sheet["horses"]]


def test_a_cast_without_parts_is_accepted_and_plays_none(sheet):
    del sheet["parts"]
    loaded = cast.build(sheet)
    assert all(loaded.part_horse(part) is None for part in cast.PARTS)


def test_a_part_the_file_leaves_out_is_played_by_nobody(sheet):
    part = sorted(sheet["parts"])[0]
    del sheet["parts"][part]
    assert cast.build(sheet).part_horse(part) is None


def test_asking_for_a_part_the_seed_does_not_know_is_a_mistake_in_the_code(sheet):
    with pytest.raises(KeyError):
        cast.build(sheet).part_horse("not_a_part")


PARTS_WRONG = {
    "parts is not an object": (lambda sheet: sheet.__setitem__("parts", [MARKER]), "parts is not an object"),
    "an unknown part": (lambda sheet: sheet["parts"].__setitem__(MARKER, sheet["horses"][0]["name"]),
                        "parts holds a part the seed does not know"),
    "a part's horse does not exist": (lambda sheet: sheet["parts"].__setitem__(sorted(cast.PARTS)[0], MARKER),
                                      f"parts.{sorted(cast.PARTS)[0]} does not name a horse"),
    "a part's value is not text": (lambda sheet: sheet["parts"].__setitem__(sorted(cast.PARTS)[0], 7),
                                   f"parts.{sorted(cast.PARTS)[0]} does not name a horse"),
}


@pytest.mark.parametrize("case", sorted(PARTS_WRONG))
def test_wrong_parts_stop_the_run_and_name_the_place(sheet, case):
    change, expected = PARTS_WRONG[case]
    change(sheet)
    with pytest.raises(cast.CastError) as stopped:
        cast.build(sheet)
    assert expected in stopped.value.problems
    assert MARKER not in str(stopped.value), "neither an unknown part's name nor a value is echoed"
