"""The cast is input to the seed: a JSON file named at run time, checked before anything is written.

The one cast in the repository is the fixture beside these tests, with working names only. Nothing here counts
people or horses: every expectation is read from the fixture itself.
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

from scripts.sample_barn import cast, clock, layout
from scripts.sample_barn.packs import herd

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_barn_cast.json"
MARKER = "DO-NOT-ECHO-THIS-VALUE"
AGE_PROBLEM = f"is not a whole number of years from 0 to {cast.OLDEST}"
HEIGHT_PROBLEM = "is not a height in hands (a number: whole hands, a point, then inches from 0 to 3)"
#: A whole number too long for a float to hold.
VAST = int("9" * 400)
#: A whole number written with more digits than Python reads as one: JSON read without the loader's own
#: reading of whole numbers refuses the whole file that holds it.
UNREADABLE = "1" + "0" * (sys.get_int_max_str_digits() or 4300)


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
    """Counted from the horses that live in a stall only: a horse that lives outdoors fills none."""
    loaded = cast.build(sheet)
    filled, held, empty = loaded.stalls_filled(), loaded.stalls_on_hold(), loaded.stalls_empty()
    assert filled == [row["stall"] for row in sheet["horses"] if row["lives_in"] == layout.STALL]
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
    for key in ("about", "consent", "small_print", "open_questions_for_the_founder", "stall_counts"):
        assert key in stripped, key
        del stripped[key]
    for row in stripped["people"] + stripped["horses"]:
        row.pop("founder_named", None)
        row.pop("name_approved", None)
    assert cast.build(stripped) == plain


def test_optional_fields_may_be_absent_or_to_be_confirmed(sheet):
    loaded = cast.build(sheet)
    open_sex = [horse for horse in loaded.horses if horse.sex == "(to confirm)"]
    assert open_sex, "the fixture leaves one horse's sex to be confirmed"
    without_email = [person for person, row in zip(loaded.people, sheet["people"]) if "email" not in row]
    assert without_email and all(person.email is None and not person.signs_in for person in without_email)


def test_each_person_who_signs_in_has_the_look_the_file_names_and_lilac_where_it_names_none(sheet):
    """The app's colours (frontend/src/lib/looks.js), one per person who signs in. The fixture names lilac for everyone
    but one boarder in blue-gray and one staff member in lagoon, so both other looks can be seen."""
    loaded = cast.build(sheet)
    named = {row["key"]: row["look"] for row in sheet["people"] if "look" in row}
    assert set(cast.LOOKS) == {"lilac", "blue-grey", "lagoon"} and cast.DEFAULT_LOOK == "lilac"
    looks = {person.key: person.look for person in loaded.sign_ins()}
    assert looks == {key: named.get(key, cast.DEFAULT_LOOK) for key in looks}
    others = {person.role: look for person in loaded.sign_ins() if (look := person.look) != cast.DEFAULT_LOOK}
    assert others == {"horse_owner": "blue-grey", "barn_staff": "lagoon"}
    without = copy.deepcopy(sheet)
    for row in without["people"]:
        row.pop("look", None)
    assert {person.look for person in cast.build(without).sign_ins()} == {cast.DEFAULT_LOOK}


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
        return f"horses[1].age {AGE_PROBLEM}"
    if case == "age that is not a finite number":
        horses[1]["age"] = float("nan")
        return f"horses[1].age {AGE_PROBLEM}"
    if case == "height that is not a finite number":
        horses[1]["height_hh"] = float("inf")
        return f"horses[1].height_hh {HEIGHT_PROBLEM}"
    if case == "guardian is of the second barn":
        people[guarded]["guardian"] = people[_index(people, role="second_barn_manager")]["key"]
        return f"people[{guarded}].guardian names a person who is not of the first barn"
    if case in GUARDIAN_ROLES_THE_APP_REFUSES:
        people[guarded]["guardian"] = people[_index(people, role=GUARDIAN_ROLES_THE_APP_REFUSES[case], signs_in=True)]["key"]
        return f"people[{guarded}].guardian names a person whose role the app does not take as a guardian"
    if case == "owner that is not text":
        horses[2]["owner"] = [MARKER]
        return "horses[2].owner does not name a person"
    if case == "guardian that is not text":
        people[guarded]["guardian"] = {MARKER: MARKER}
        return f"people[{guarded}].guardian does not name a person"
    if case == "an address the app does not take":
        index = _index(people, role="trainer")
        people[index]["email"] = f"someone@{MARKER.lower()}.test"
        return f"people[{index}].email is not an address the app takes"
    if case == "an address that is not text":
        index = _index(people, role="trainer")
        people[index]["email"] = [MARKER]
        return f"people[{index}].email is not an address the app takes"
    if case == "an owner on record with an address the app does not take":
        index = _index(people, role="horse_owner", signs_in=False)
        people[index]["email"] = f"{MARKER} at nowhere"
        return f"people[{index}].email is not an address the app takes"
    if case == "a look the app does not have":
        index = _index(people, role="trainer")
        people[index]["look"] = MARKER
        return f"people[{index}].look is not a look the app has"
    if case == "a look that is not text":
        index = _index(people, role="trainer")
        people[index]["look"] = [MARKER]
        return f"people[{index}].look is not a look the app has"
    if case == "a look for a person who does not sign in":
        index = _index(people, role="horse_owner", signs_in=False)
        people[index]["look"] = "lagoon"
        return f"people[{index}].look is given for a person who does not sign in"
    if case == "two sign-ins with one address":
        first, second = _index(people, role="barn_owner"), _index(people, role="trainer")
        people[second]["email"] = people[first]["email"].upper()
        return f"people[{second}].email repeats people[{first}].email"
    raise AssertionError(case)


#: The app links a guardian only where their place in the barn is an owner's or a parent's.
GUARDIAN_ROLES_THE_APP_REFUSES = {
    "guardian is the barn's owner": "barn_owner", "guardian is the barn's manager": "barn_manager",
    "guardian is a trainer": "trainer", "guardian is barn staff": "barn_staff", "guardian is a vet": "provider_vet",
}

WRONG = (
    "unknown role", "owner key does not resolve", "guardian key does not resolve", "guardian is the rider",
    "guardian does not sign in", "guarded rider without a guardian", "skit horse does not exist",
    "one of several skit horses does not exist", "sign-in for a role that has none",
    "no sign-in for a role that needs one", "sign-in without an address", "person key repeated",
    "horse name repeated", "stall repeated", "stall not in the building", "horse in a stall on hold",
    "another time zone", "nobody creates the first barn", "age that is not a number",
    "barn creator without a phone", "horse owned by a child rider", "horse owned by the second barn's manager",
    "age that is not a finite number", "height that is not a finite number", "guardian is of the second barn",
    "owner that is not text", "guardian that is not text", "an address the app does not take",
    "an address that is not text", "an owner on record with an address the app does not take",
    "two sign-ins with one address", "a look the app does not have", "a look that is not text",
    "a look for a person who does not sign in", *GUARDIAN_ROLES_THE_APP_REFUSES,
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


def test_a_file_nested_too_deeply_to_read_stops_the_run_with_a_problem_not_an_error(tmp_path):
    deep = tmp_path / "cast.json"
    deep.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    with pytest.raises(cast.CastError) as stopped:
        cast.load(deep)
    assert stopped.value.problems == ["the cast file nests too deeply to read"]


@pytest.mark.parametrize("who", ["a child rider", "a person who is not a rider"])
def test_a_guardian_given_as_null_names_nobody_once(sheet, who):
    """A key that is there has its shape, whoever carries it: a guardian of null names nobody, and is named
    once."""
    people = sheet["people"]
    index = _index(people, role="minor_rider") if who == "a child rider" else _index(people, role="horse_owner")
    people[index]["guardian"] = None
    assert cast.check(sheet) == [f"people[{index}].guardian does not name a person"]


def test_a_file_that_is_not_text_stops_the_run(tmp_path):
    not_text = tmp_path / "cast.json"
    not_text.write_bytes(b'{"barn": "\xff\xfe' + MARKER.encode() + b'"}')
    with pytest.raises(cast.CastError) as stopped:
        cast.load(not_text)
    assert stopped.value.problems == ["the cast file is not UTF-8 text"] and MARKER not in str(stopped.value)


def test_the_addresses_the_seed_accepts_are_the_ones_the_apps_sign_up_takes(sheet):
    """The file's addresses are judged by the validator the app's own sign-up, invitation and owner-record
    forms use, so an address is refused before any write and not by the app part way."""
    import email_validator
    from pydantic import EmailStr, TypeAdapter, ValidationError

    from routes.auth import UserCreate

    assert UserCreate.model_fields["email"].annotation is EmailStr
    takes = TypeAdapter(EmailStr)
    for address in [row["email"] for row in sheet["people"] if row.get("email")] + [
            "someone@example.test", "no-at-sign.example.com", "two@@example.com", "spaced out@example.com"]:
        try:
            takes.validate_python(address)
            app_takes = True
        except ValidationError:
            app_takes = False
        try:
            email_validator.validate_email(address, check_deliverability=False)
            seed_takes = True
        except email_validator.EmailNotValidError:
            seed_takes = False
        assert seed_takes is app_takes


def test_the_seed_keeps_each_address_as_the_app_stores_it(sheet):
    """The app's forms strip the spaces around an address and the app stores it in lower case. The seed keeps
    that form, so it finds a person by the address the app holds for them."""
    from pydantic import EmailStr, TypeAdapter

    index = _index(sheet["people"], role="trainer")
    plain = sheet["people"][index]["email"]
    sheet["people"][index]["email"] = f"  {plain.upper()} "
    assert cast.check(sheet) == []
    assert TypeAdapter(EmailStr).validate_python(sheet["people"][index]["email"]).lower() == plain
    assert cast.build(sheet).people[index].email == plain


def test_a_blank_address_on_a_person_who_does_not_sign_in_reads_as_none(sheet):
    index = _index(sheet["people"], role="horse_owner", signs_in=False)
    sheet["people"][index]["email"] = "  "
    assert cast.check(sheet) == []
    assert cast.build(sheet).people[index].email is None


def test_the_guardian_the_fixture_names_is_one_the_app_takes(sheet):
    """Read from the app: a guardian is linked only where their role in the barn is one of these."""
    from routes import student_guardians

    assert set(cast.GUARDIAN_APP_ROLES) <= student_guardians.GUARDIAN_USER_ROLES
    built = cast.build(sheet)
    guardians = [built.person(person.guardian) for person in built.people if person.guardian]
    assert guardians and all(cast.ROLES[person.role].app_role in cast.GUARDIAN_APP_ROLES for person in guardians)


def test_a_horse_that_lives_outdoors_may_leave_the_stall_key_out(sheet):
    """An optional key is absent, not null: a horse that lives outdoors need not say it has no stall."""
    index = next(i for i, row in enumerate(sheet["horses"]) if row["lives_in"] != layout.STALL)
    del sheet["horses"][index]["stall"]
    assert cast.check(sheet) == []
    assert cast.build(sheet).horses[index].stall is None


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
    for key in ("address", "second_barn_address"):
        assert sheet["barn"][key] in words
        assert all(part in words for part in sheet["barn"][key].replace(",", " ").split() if len(part) >= 3)


BARN_PLACE_KEYS = ("address", "state", "country", "second_barn_address", "second_barn_state", "second_barn_country")


def test_each_barns_address_state_and_country_come_from_the_file(sheet):
    built = cast.build(sheet)
    barn = sheet["barn"]
    assert (built.address, built.state, built.country) == (barn["address"], barn["state"], barn["country"])
    assert (built.second_address, built.second_state, built.second_country) == (
        barn["second_barn_address"], barn["second_barn_state"], barn["second_barn_country"])


@pytest.mark.parametrize("key", BARN_PLACE_KEYS)
@pytest.mark.parametrize("how", ["absent", "blank", "not text"])
def test_a_barn_place_the_file_lacks_stops_the_run_and_names_the_key(sheet, key, how):
    """Every value the sign-up requires comes from the file. Nothing is borrowed from another key (the town is
    still there, and is not an address or a state) and no country is assumed."""
    assert sheet["barn"].get("town"), "the fixture still carries a town, which must not stand in for anything"
    if how == "absent":
        del sheet["barn"][key]
    else:
        sheet["barn"][key] = "   " if how == "blank" else 7
    assert f"barn.{key} is missing" in cast.check(sheet)
    with pytest.raises(cast.CastError):
        cast.build(sheet)


def test_the_town_is_not_read(sheet):
    plain = cast.build(sheet)
    sheet["barn"]["town"] = MARKER
    assert cast.build(sheet) == plain
    del sheet["barn"]["town"]
    assert cast.build(sheet) == plain


# ---- where a horse lives ------------------------------------------------------------------------------------

def _living(sheet, lives_in):
    """The place in ``horses`` of the fixture's first horse that lives in ``lives_in``."""
    return _index(sheet["horses"], lives_in=lives_in)


def test_where_each_horse_lives_comes_from_the_file(sheet):
    loaded = cast.build(sheet)
    for horse, row in zip(loaded.horses, sheet["horses"]):
        assert horse.lives_in == row["lives_in"]
        assert horse.stall == row["stall"] and horse.place == row.get("place")
        if row["lives_in"] == layout.STALL:
            assert horse.stall in layout.stalls() and "place" not in row
        else:
            assert horse.stall is None and layout.outdoor_kind(horse.place) == horse.lives_in
    assert [horse.name for horse in loaded.stalled()] == [
        row["name"] for row in sheet["horses"] if row["lives_in"] == layout.STALL]
    assert [horse.name for horse in loaded.outdoors()] == [
        row["name"] for row in sheet["horses"] if row["lives_in"] != layout.STALL]
    lived_in = {row["lives_in"] for row in sheet["horses"]}
    assert lived_in == {layout.STALL, layout.PASTURE, layout.DRY_LOT}, "the fixture has a horse of each kind"


def test_the_files_outdoor_places_are_the_buildings(sheet):
    listed = {row["name"]: row["kind"] for row in sheet["outdoor_places"]}
    assert listed == {place.name: place.kind for place in layout.OUTDOOR_PLACES}
    used = {row["place"] for row in sheet["horses"] if row["lives_in"] != layout.STALL}
    assert used < set(listed), "the fixture has an outdoor place with no horse in it"


def test_a_cast_without_the_list_of_outdoor_places_is_accepted(sheet):
    plain = cast.build(sheet)
    del sheet["outdoor_places"]
    assert cast.check(sheet) == [] and cast.build(sheet) == plain


def _lives_wrong(sheet, case):
    horses = sheet["horses"]
    stalled, pastured = _living(sheet, layout.STALL), _living(sheet, layout.PASTURE)
    dry_lot = next(place.name for place in layout.OUTDOOR_PLACES if place.kind == layout.DRY_LOT)
    if case == "lives_in absent":
        del horses[stalled]["lives_in"]
        return f"horses[{stalled}].lives_in is not stall, pasture or dry_lot"
    if case == "lives_in unknown":
        horses[pastured]["lives_in"] = MARKER
        return f"horses[{pastured}].lives_in is not stall, pasture or dry_lot"
    if case == "lives_in not text":
        horses[pastured]["lives_in"] = ["pasture"]
        return f"horses[{pastured}].lives_in is not stall, pasture or dry_lot"
    if case == "stalled horse with no stall":
        horses[stalled]["stall"] = None
        return f"horses[{stalled}].stall is not a stall of the building"
    if case == "stalled horse with a place":
        horses[stalled]["place"] = layout.OUTDOOR_PLACES[0].name
        return f"horses[{stalled}].place is given for a horse that lives in a stall"
    if case == "outdoor horse with a stall":
        horses[pastured]["stall"] = cast.build(copy.deepcopy(sheet)).stalls_empty()[0]
        return f"horses[{pastured}].stall is not null for a horse that does not live in a stall"
    if case == "outdoor horse with no place":
        del horses[pastured]["place"]
        return f"horses[{pastured}].place is missing for a horse that does not live in a stall"
    if case == "outdoor horse in a place the building does not have":
        horses[pastured]["place"] = MARKER
        return f"horses[{pastured}].place is not an outdoor place of the building"
    if case == "outdoor horse in a place of another kind":
        horses[pastured]["place"] = dry_lot
        return f"horses[{pastured}].place names {dry_lot}, which is not a pasture"
    if case == "listed place the building does not have":
        sheet["outdoor_places"][0]["name"] = MARKER
        return "outdoor_places[0].name is not an outdoor place of the building"
    if case == "listed place of another kind":
        name = sheet["outdoor_places"][0]["name"]
        sheet["outdoor_places"][0]["kind"] = (layout.DRY_LOT if sheet["outdoor_places"][0]["kind"] == layout.PASTURE
                                              else layout.PASTURE)
        return f"outdoor_places[0].kind is not the building's kind for {name}"
    if case == "outdoor places not a list":
        sheet["outdoor_places"] = {"name": MARKER}
        return "outdoor_places is not a list"
    raise AssertionError(case)


LIVES_WRONG = (
    "lives_in absent", "lives_in unknown", "lives_in not text", "stalled horse with no stall",
    "stalled horse with a place", "outdoor horse with a stall", "outdoor horse with no place",
    "outdoor horse in a place the building does not have", "outdoor horse in a place of another kind",
    "listed place the building does not have", "listed place of another kind", "outdoor places not a list",
)


@pytest.mark.parametrize("case", LIVES_WRONG)
def test_a_horse_that_lives_where_it_cannot_stops_the_run_and_names_the_place(sheet, case):
    expected = _lives_wrong(sheet, case)
    problems = cast.check(sheet)
    assert expected in problems
    with pytest.raises(cast.CastError) as stopped:
        cast.build(sheet)
    assert expected in stopped.value.problems
    assert MARKER not in str(stopped.value), "a problem names the place, never the value found there"


def test_a_turnout_on_a_horse_whose_home_is_wrong_is_not_said_to_be_on_a_horse_outdoors(sheet):
    """Where ``lives_in`` is wrong, where the horse lives is not known: that is named, and its turnout is not said
    to belong to a horse that lives outdoors. The turnout's own shape is still checked."""
    horses = sheet["horses"]
    index = next(place for place, row in enumerate(horses) if "turnout" in row)
    del horses[index]["lives_in"]
    lives_in = f"horses[{index}].lives_in is not stall, pasture or dry_lot"
    assert cast.check(sheet) == [lives_in]
    horses[index]["turnout"]["when"] = MARKER
    assert cast.check(sheet) == [lives_in, f"horses[{index}].turnout.when is not day or night"]


def test_an_outdoor_place_the_building_does_not_have_is_named_when_it_reads_as_one(sheet):
    """An outdoor place is part of the building, so one the building lacks is named, as a stall is. Anything that
    does not read as a place is not quoted."""
    pastured = _living(sheet, layout.PASTURE)
    missing = "West Pasture"
    assert layout.outdoor_kind(missing) is None
    sheet["horses"][pastured]["place"] = missing
    assert f"horses[{pastured}].place names an outdoor place the building does not have: {missing}" in cast.check(sheet)


def test_a_place_that_holds_a_name_from_the_file_is_not_quoted(sheet):
    """A person's or a horse's name typed into the wrong field can end in a word a place ends in. It is the
    file's, so it is not echoed."""
    pastured = _living(sheet, layout.PASTURE)
    for name in (sheet["people"][0]["display_name"].split()[-1], sheet["horses"][0]["name"]):
        sheet["horses"][pastured]["place"] = f"{name} Field"
        problems = cast.check(sheet)
        assert f"horses[{pastured}].place is not an outdoor place of the building" in problems
        assert name not in " ".join(problems)


@pytest.mark.parametrize("where", ["a hyphenated surname", "a practice", "a business", "a barn's address", "the town"])
def test_a_word_of_any_name_in_the_file_keeps_a_place_from_being_quoted(sheet, where):
    """Half of a hyphenated name is a word of it, and a practice, a business, an address and the town are names
    of the file's too."""
    word = "Zzyzx"
    people = sheet["people"]
    if where == "a hyphenated surname":
        people[0]["display_name"] = f"Someone Other-{word}"
    elif where == "a practice":
        people[_index(people, role="provider_vet")]["practice"] = f"{word} Equine"
    elif where == "a business":
        people[_index(people, role="provider_farrier")]["business"] = f"{word} Forge"
    elif where == "a barn's address":
        sheet["barn"]["second_barn_address"] = f"12 {word} Road"
    else:
        sheet["barn"]["town"] = word
    pastured = _living(sheet, layout.PASTURE)
    sheet["horses"][pastured]["place"] = f"{word} Field"
    problems = cast.check(sheet)
    assert f"horses[{pastured}].place is not an outdoor place of the building" in problems
    assert word not in " ".join(problems)


def test_a_horse_that_lives_outdoors_is_not_in_a_stall_on_hold_or_counted_as_one(sheet):
    loaded = cast.build(sheet)
    outdoors = loaded.outdoors()
    assert outdoors
    assert not {horse.stall for horse in outdoors} & set(layout.stalls())
    assert len(loaded.stalls_filled()) == len(loaded.horses) - len(outdoors)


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


# ---- what every horse carries, and what only some do --------------------------------------------------------

def _turned_out(sheet, when, alone):
    """The place in the file of the first horse that carries a turnout at that time of day, alone or in company."""
    for index, row in enumerate(sheet["horses"]):
        if "turnout" in row and row["turnout"]["when"] == when and (not row["turnout"]["with"]) == alone:
            return index
    raise AssertionError(f"the fixture has no horse turned out by {when}, {'alone' if alone else 'in company'}")


def _companion(sheet, index):
    """The place in the file of the first horse that horse goes out with."""
    return _index(sheet["horses"], name=sheet["horses"][index]["turnout"]["with"][0])


def test_every_horse_of_the_fixture_has_a_whole_age_and_a_height_in_hands(sheet):
    built = cast.build(sheet)
    for horse, row in zip(built.horses, sheet["horses"]):
        assert isinstance(horse.age, int) and horse.age == row["age"]
        assert horse.height_hh == row["height_hh"] and round(horse.height_hh * 10) % 10 <= 3


@pytest.mark.parametrize("height", [15, 15.0, 15.1, 15.2, 15.3, 10.2, 17.3])
def test_a_height_in_hands_is_whole_hands_and_inches_from_nought_to_three(sheet, height):
    sheet["horses"][0]["height_hh"] = height
    assert cast.check(sheet) == [] and cast.build(sheet).horses[0].height_hh == height


@pytest.mark.parametrize("height", [
    15.4, 15.9, 15.25, 15.05, 0, 0.2, -15.2, None, "15.2", True, float("nan"), float("inf"),
    14.999999999, 15.30000001, 15.20000005, 1e308, 152, 100.1, VAST,
], ids=["four inches", "nine inches", "a quarter", "half an inch", "nought", "no whole hands", "below nought",
        "null", "text", "true", "not a number", "not finite",
        "a hair under fifteen hands", "a hair over three inches", "a hair over two inches", "too large for a horse",
        "the point left out", "three digits of hands", "a number too long to hold"])
def test_any_other_height_stops_the_run(sheet, height):
    """The number is read as it is written: nothing is rounded to the nearest height, and a number of any size
    is refused by the check, not by an error part way through."""
    sheet["horses"][0]["height_hh"] = height
    assert f"horses[0].height_hh {HEIGHT_PROBLEM}" in cast.check(sheet)
    with pytest.raises(cast.CastError):
        cast.build(sheet)


def _written(sheet, tmp_path, field, text):
    """The fixture as a file whose first horse's ``field`` is written as ``text``."""
    marker = 987654321
    sheet["horses"][0][field] = marker
    path = tmp_path / "cast.json"
    path.write_text(json.dumps(sheet).replace(str(marker), text, 1), encoding="utf-8")
    return path


@pytest.mark.parametrize("text", ["15.2", "15", "15.0", "10.3", "9.1", "17"])
def test_a_height_written_in_hands_is_read_as_written(sheet, tmp_path, text):
    assert cast.load(_written(sheet, tmp_path, "height_hh", text)).horses[0].height_hh == float(text)


@pytest.mark.parametrize("text", ["15.2000000000000001", "15.29999999999999999", "15.20", "1.52e1", "152e-1", "1e1",
                                  "15.2E0", "-15.2", "0.3", "152", UNREADABLE],
                         ids=["a hair over two inches", "a hair under three inches", "two digits after the point",
                              "an exponent", "a negative exponent", "a power of ten", "a capital exponent",
                              "below nought", "no whole hands", "the point left out", "a number too long to hold"])
def test_a_height_is_judged_as_the_file_writes_it_not_as_json_rounds_it(sheet, tmp_path, text):
    """JSON reads 15.2000000000000001 as 15.2. The check sees what the file wrote, so it is refused, as is any
    height not written as whole hands, then at most a point and the inches."""
    with pytest.raises(cast.CastError) as stopped:
        cast.load(_written(sheet, tmp_path, "height_hh", text))
    assert stopped.value.problems == [f"horses[0].height_hh {HEIGHT_PROBLEM}"]


@pytest.mark.parametrize("text", ["7.0", "7.0000000000000001", "9.9e1", "7e0", UNREADABLE],
                         ids=["a point and a nought", "a hair over seven", "an exponent", "an exponent of nought",
                              "a number too long to hold"])
def test_an_age_is_judged_as_the_file_writes_it(sheet, tmp_path, text):
    """A whole number of years is written without a point or an exponent. A number too long to hold is a
    problem at its place, not a file that is said not to be JSON."""
    with pytest.raises(cast.CastError) as stopped:
        cast.load(_written(sheet, tmp_path, "age", text))
    assert stopped.value.problems == [f"horses[0].age {AGE_PROBLEM}"]


def test_a_number_too_long_to_print_is_refused_by_the_check_not_by_an_error(sheet):
    sheet["horses"][0]["height_hh"] = 10 ** 5000
    sheet["horses"][0]["age"] = 10 ** 5000
    assert cast.check(sheet) == [f"horses[0].age {AGE_PROBLEM}", f"horses[0].height_hh {HEIGHT_PROBLEM}"]


def test_a_number_too_long_to_hold_is_ignored_where_the_seed_does_not_read_it(sheet, tmp_path):
    path = tmp_path / "cast.json"
    sheet["a_key_the_seed_does_not_know"] = 987654321
    path.write_text(json.dumps(sheet).replace("987654321", UNREADABLE), encoding="utf-8")
    assert cast.load(path) == cast.build(json.loads(FIXTURE.read_text(encoding="utf-8")))


@pytest.mark.parametrize("age", [0, 1, cast.OLDEST], ids=["a foal", "a yearling", "the oldest"])
def test_an_age_is_a_whole_number_of_years_up_to_the_oldest(sheet, age):
    sheet["horses"][0]["age"] = age
    assert cast.check(sheet) == [] and cast.build(sheet).horses[0].age == age


@pytest.mark.parametrize("age", [None, 7.5, 7.0, -1, "7", True, float("inf"), float("nan"), cast.OLDEST + 1, 1e308,
                                 VAST],
                         ids=["null", "a half year", "a point and a nought", "below nought", "text", "true",
                              "not finite", "not a number", "a year past the oldest", "too large for a horse",
                              "a number too long to hold"])
def test_an_age_that_is_not_a_whole_number_of_years_stops_the_run(sheet, age):
    sheet["horses"][0]["age"] = age
    assert f"horses[0].age {AGE_PROBLEM}" in cast.check(sheet)
    with pytest.raises(cast.CastError):
        cast.build(sheet)


@pytest.mark.parametrize("field", ["age", "height_hh"])
def test_a_horse_without_an_age_or_a_height_stops_the_run(sheet, field):
    del sheet["horses"][3][field]
    assert [problem for problem in cast.check(sheet) if problem.startswith(f"horses[3].{field} ")]


def test_the_fixture_gives_some_stalled_horses_the_keys_only_some_horses_carry(sheet):
    """Between them: horses that turn out together by day, one alone by day, and horses together at night. Every
    horse that carries one of the keys carries them all, and some stalled horse carries none."""
    carrying = [row for row in sheet["horses"] if "turnout" in row]
    assert carrying and all(row["lives_in"] == layout.STALL for row in carrying)
    assert {(row["turnout"]["when"], not row["turnout"]["with"]) for row in carrying} >= {
        ("day", False), ("day", True), ("night", False)}
    assert any(row["lives_in"] == layout.STALL and "turnout" not in row for row in sheet["horses"])
    for row in carrying:
        assert {"personality", "nicknames", "feed", "hooves", "care_quirk"} <= set(row)
    built = cast.build(sheet)
    for horse, row in zip(built.horses, sheet["horses"]):
        if "turnout" not in row:
            assert (horse.personality, horse.nicknames, horse.feed, horse.turnout, horse.hooves, horse.care_quirk) == (
                (), (), None, None, None, None)
            continue
        assert horse.personality == tuple(row["personality"]) and horse.nicknames == tuple(row["nicknames"])
        assert (horse.feed.hay, horse.feed.morning, horse.feed.evening, list(horse.feed.supplements)) == (
            row["feed"]["hay"], row["feed"]["morning"], row["feed"]["evening"], row["feed"]["supplements"])
        assert (horse.turnout.when, horse.turnout.place, list(horse.turnout.companions)) == (
            row["turnout"]["when"], row["turnout"]["place"], row["turnout"]["with"])
        assert (horse.hooves.shod, horse.hooves.shoes, horse.hooves.farrier_weeks, horse.hooves.note) == (
            row["hooves"]["shod"], row["hooves"]["shoes"], row["hooves"]["farrier_weeks"], row["hooves"].get("note"))
        assert horse.care_quirk == row["care_quirk"]
    assert {"none", "front", "all"} <= {row["hooves"]["shod"] for row in carrying}
    assert any(isinstance(row["hooves"].get("farrier_weeks_made_up"), bool) for row in carrying)


def test_an_album_name_and_the_made_up_marks_are_not_read(sheet):
    """``photos`` and any key ending ``_made_up``, on a horse or inside one of its objects, are record-keeping."""
    plain = cast.build(copy.deepcopy(sheet))
    found = set()
    for row in sheet["horses"]:
        for depth, holder in [("on a horse", row)] + [
                ("inside an object", value) for value in row.values() if isinstance(value, dict)]:
            for key in [key for key in holder if key == "photos" or key.endswith("_made_up")]:
                del holder[key]
                found.add("an album name" if key == "photos" else f"a made-up mark {depth}")
    assert found == {"an album name", "a made-up mark on a horse", "a made-up mark inside an object"}
    assert cast.build(sheet) == plain


def test_a_nickname_is_one_of_the_words_that_are_never_printed(sheet):
    built = cast.build(sheet)
    nicknames = [name for horse in built.horses for name in horse.nicknames]
    assert nicknames and set(nicknames) <= set(built.private_words())


def _details_wrong(sheet, case):
    horses = sheet["horses"]
    pair, solo, night = _turned_out(sheet, "day", False), _turned_out(sheet, "day", True), _turned_out(sheet, "night", False)
    partner = _companion(sheet, pair)
    plain = next(index for index, row in enumerate(horses) if row["lives_in"] == layout.STALL and "turnout" not in row)
    outdoors = _living(sheet, layout.PASTURE)
    if case == "personality that is not a list":
        horses[pair]["personality"] = MARKER
        return f"horses[{pair}].personality is not a list of text"
    if case == "a nickname that is blank":
        horses[pair]["nicknames"] = [MARKER, " "]
        return f"horses[{pair}].nicknames is not a list of text"
    if case == "a care quirk that is not text":
        horses[pair]["care_quirk"] = [MARKER]
        return f"horses[{pair}].care_quirk is not text"
    if case == "a key given as null":
        horses[pair]["feed"] = None
        return f"horses[{pair}].feed is not an object"
    if case == "feed without its hay":
        del horses[pair]["feed"]["hay"]
        return f"horses[{pair}].feed.hay is not text"
    if case == "feed with a meal that is not text":
        horses[pair]["feed"]["evening"] = 2
        return f"horses[{pair}].feed.evening is not text"
    if case == "supplements that are not a list":
        horses[pair]["feed"]["supplements"] = MARKER
        return f"horses[{pair}].feed.supplements is not a list of text"
    if case == "feed without its supplements":
        del horses[pair]["feed"]["supplements"]
        return f"horses[{pair}].feed.supplements is not a list of text"
    if case == "supplements under a misspelt key":
        horses[pair]["feed"]["suplements"] = horses[pair]["feed"].pop("supplements")
        return f"horses[{pair}].feed.supplements is not a list of text"
    if case == "hooves that are not an object":
        horses[pair]["hooves"] = MARKER
        return f"horses[{pair}].hooves is not an object"
    if case == "hooves without shoes":
        del horses[pair]["hooves"]["shoes"]
        return f"horses[{pair}].hooves.shoes is not text"
    weeks = f"horses[{pair}].hooves.farrier_weeks is not a whole number of weeks from 1 to {cast.MAX_FARRIER_WEEKS}"
    if case == "farrier weeks that are not whole":
        horses[pair]["hooves"]["farrier_weeks"] = 6.5
        return weeks
    if case == "no farrier weeks at all":
        horses[pair]["hooves"]["farrier_weeks"] = 0
        return weeks
    if case == "farrier weeks that are missing":
        del horses[pair]["hooves"]["farrier_weeks"]
        return weeks
    if case == "farrier weeks given as true":
        horses[pair]["hooves"]["farrier_weeks"] = True
        return weeks
    if case == "more farrier weeks than the longest interval":
        horses[pair]["hooves"]["farrier_weeks"] = cast.MAX_FARRIER_WEEKS + 1
        return weeks
    shod = f"horses[{pair}].hooves.shod is not one of {', '.join(cast.SHOD)}"
    if case == "hooves that do not say which feet are shod":
        del horses[pair]["hooves"]["shod"]
        return shod
    if case == "feet shod in a way the seed has no word for":
        horses[pair]["hooves"]["shod"] = MARKER
        return shod
    if case == "shod feet given as a list":
        horses[pair]["hooves"]["shod"] = [cast.SHOD[-1]]
        return shod
    if case == "shod feet in capitals":
        horses[pair]["hooves"]["shod"] = cast.SHOD[-1].upper()
        return shod
    if case == "a key under hooves that the seed does not read":
        horses[pair]["hooves"]["pads"] = MARKER
        return f"horses[{pair}].hooves.pads is not a key the seed reads under hooves"
    if case == "a made-up mark under hooves that is not true or false":
        horses[pair]["hooves"]["farrier_weeks_made_up"] = MARKER
        return f"horses[{pair}].hooves.farrier_weeks_made_up is not true or false"
    if case == "a hoof note that is blank":
        horses[pair]["hooves"]["note"] = ""
        return f"horses[{pair}].hooves.note is not text"
    if case == "turnout on a horse that lives outdoors":
        horses[outdoors]["turnout"] = {"when": "day", "place": horses[outdoors]["place"], "with": []}
        return f"horses[{outdoors}].turnout is given for a horse that does not live in a stall"
    if case == "turnout that is not an object":
        horses[solo]["turnout"] = MARKER
        return f"horses[{solo}].turnout is not an object"
    if case == "turnout at dusk":
        horses[solo]["turnout"]["when"] = MARKER
        return f"horses[{solo}].turnout.when is not day or night"
    if case == "turnout at a place that is not an outdoor place":
        horses[solo]["turnout"]["place"] = MARKER
        return f"horses[{solo}].turnout.place is not an outdoor place of the building"
    if case == "turnout in a turnout paddock":
        horses[solo]["turnout"]["place"] = layout.PADDOCKS[0]
        return f"horses[{solo}].turnout.place names one of the turnout paddocks, which is not a pasture or a dry lot"
    if case == "a pair's turnout in a turnout paddock":
        horses[pair]["turnout"]["place"] = layout.PADDOCKS[0]
        return f"horses[{pair}].turnout.place names one of the turnout paddocks, which is not a pasture or a dry lot"
    if case == "turnout without its companions":
        del horses[solo]["turnout"]["with"]
        return f"horses[{solo}].turnout.with is not a list of horses' names"
    if case == "companions under a misspelt key":
        horses[pair]["turnout"]["With"] = horses[pair]["turnout"].pop("with")
        return f"horses[{pair}].turnout.with is not a list of horses' names"
    if case == "companions that are not a list":
        horses[solo]["turnout"]["with"] = MARKER
        return f"horses[{solo}].turnout.with is not a list of horses' names"
    if case == "a companion that is not a horse":
        horses[solo]["turnout"]["with"] = [MARKER]
        return f"horses[{solo}].turnout.with names a horse that is not in horses (name 1)"
    if case == "a horse that goes out with itself":
        horses[solo]["turnout"]["with"] = [horses[solo]["name"]]
        return f"horses[{solo}].turnout.with names the horse itself (name 1)"
    if case == "a companion named twice":
        horses[pair]["turnout"]["with"] = horses[pair]["turnout"]["with"] * 2
        return f"horses[{pair}].turnout.with names a horse twice (name 2)"
    if case == "a companion with no turnout of its own":
        horses[solo]["turnout"]["with"] = [horses[plain]["name"]]
        return f"horses[{solo}].turnout.with names a horse that has no turnout of its own (name 1)"
    if case == "a companion that goes out at another time of day":
        horses[solo]["turnout"]["with"] = [horses[night]["name"]]
        horses[solo]["turnout"]["place"] = horses[night]["turnout"]["place"]
        return f"horses[{solo}].turnout.with names a horse that is turned out at another place or time of day (name 1)"
    if case == "a companion that goes out at another place":
        horses[solo]["turnout"]["with"] = [horses[pair]["name"]]
        return f"horses[{solo}].turnout.with names a horse that is turned out at another place or time of day (name 1)"
    if case == "a companion that does not name the horse back":
        horses[solo]["turnout"] = {**horses[pair]["turnout"], "with": [horses[pair]["name"]]}
        return f"horses[{solo}].turnout.with names a horse that does not name this horse back (name 1)"
    if case == "a companion whose group is other horses":
        # Three horses at one place and time: the first and second name each other and the third, the third names
        # only the first.
        third = horses[solo]
        third["turnout"] = {**horses[pair]["turnout"], "with": [horses[pair]["name"]]}
        horses[pair]["turnout"]["with"] = [horses[partner]["name"], third["name"]]
        horses[partner]["turnout"]["with"] = [horses[pair]["name"], third["name"]]
        return f"horses[{solo}].turnout.with names a horse whose own group is not the same horses (name 1)"
    raise AssertionError(case)


DETAILS_WRONG = (
    "personality that is not a list", "a nickname that is blank", "a care quirk that is not text",
    "a key given as null", "feed without its hay", "feed with a meal that is not text",
    "supplements that are not a list", "feed without its supplements", "supplements under a misspelt key",
    "hooves that are not an object", "hooves without shoes",
    "farrier weeks that are not whole", "no farrier weeks at all", "farrier weeks that are missing",
    "farrier weeks given as true", "more farrier weeks than the longest interval",
    "hooves that do not say which feet are shod", "feet shod in a way the seed has no word for",
    "shod feet given as a list", "shod feet in capitals", "a key under hooves that the seed does not read",
    "a made-up mark under hooves that is not true or false", "a hoof note that is blank",
    "turnout on a horse that lives outdoors", "turnout that is not an object", "turnout at dusk",
    "turnout at a place that is not an outdoor place", "turnout in a turnout paddock",
    "turnout without its companions", "companions under a misspelt key", "a pair's turnout in a turnout paddock",
    "companions that are not a list", "a companion that is not a horse", "a horse that goes out with itself",
    "a companion named twice", "a companion with no turnout of its own",
    "a companion that goes out at another time of day", "a companion that goes out at another place",
    "a companion that does not name the horse back", "a companion whose group is other horses",
)


@pytest.mark.parametrize("case", DETAILS_WRONG)
def test_a_detail_of_the_wrong_shape_stops_the_run_and_names_the_place(sheet, case):
    """The problem is named once, at its own place: a horse that names a horse whose turnout is wrong is not
    told something untrue about it."""
    expected = _details_wrong(sheet, case)
    problems = cast.check(sheet)
    if case == "a companion whose group is other horses":
        # Three horses that disagree about who goes out together: each horse's own account of it is wrong.
        assert expected in problems and all(".turnout.with names a horse" in problem for problem in problems)
    else:
        assert problems == [expected]
    with pytest.raises(cast.CastError) as stopped:
        cast.build(sheet)
    assert MARKER not in str(stopped.value), "a problem names the place, never the value found there"
    for row in sheet["horses"]:
        assert row["name"] not in str(stopped.value)


def test_a_key_under_hooves_that_holds_one_of_the_files_names_is_not_echoed(sheet):
    """The key is part of the place only when it holds no word of a name in the file."""
    index = next(index for index, row in enumerate(sheet["horses"]) if "hooves" in row)
    word = sheet["horses"][0]["name"].split()[0].lower()
    sheet["horses"][index]["hooves"][f"{word}_shoes"] = "set"
    sheet["horses"][index]["hooves"][f"{word}_made_up"] = "yes"
    problems = cast.check(sheet)
    assert f"a key of horses[{index}].hooves is not a key the seed reads under hooves" in problems
    assert f"a key of horses[{index}].hooves is not true or false" in problems
    assert not [problem for problem in problems if word in problem.lower()]


def test_the_longest_and_the_shortest_farrier_interval_are_taken(sheet):
    index = next(index for index, row in enumerate(sheet["horses"]) if "hooves" in row)
    for weeks in (1, cast.MAX_FARRIER_WEEKS):
        sheet["horses"][index]["hooves"]["farrier_weeks"] = weeks
        assert cast.build(sheet).horses[index].hooves.farrier_weeks == weeks


def test_a_made_up_mark_under_hooves_is_checked_and_kept_nowhere(sheet):
    """True or false, on any of the keys there. The built cast is the same with it and without it."""
    index = next(index for index, row in enumerate(sheet["horses"]) if "hooves" in row)
    plain = copy.deepcopy(sheet)
    for key in [key for key in plain["horses"][index]["hooves"] if key.endswith("_made_up")]:
        del plain["horses"][index]["hooves"][key]
    for value in (True, False):
        sheet["horses"][index]["hooves"]["farrier_weeks_made_up"] = value
        assert cast.check(sheet) == [] and cast.build(sheet) == cast.build(plain)


def _shod(sheet):
    return next(index for index, row in enumerate(sheet["horses"])
                if "hooves" in row and "feed" in row and "turnout" in row)


def test_an_unknown_key_beside_hooves_on_the_same_horse_is_ignored(sheet):
    """The file is read by the keys the seed uses. Beside ``hooves``, and inside ``feed`` and ``turnout``, a key
    the seed does not read changes nothing."""
    index = _shod(sheet)
    plain = cast.build(copy.deepcopy(sheet))
    sheet["horses"][index]["extra"] = 1
    sheet["horses"][index]["feed"]["extra"] = 1
    sheet["horses"][index]["turnout"]["extra"] = 1
    assert cast.check(sheet) == [] and cast.build(sheet) == plain


def test_an_unknown_key_under_hooves_stops_the_run(sheet):
    """Under ``hooves`` every key is one the seed reads or a made-up mark: each changes the farrier history the
    app is given, so a misspelt one would seed a different history with no sign of it."""
    index = _shod(sheet)
    sheet["horses"][index]["hooves"]["extra"] = 1
    assert cast.check(sheet) == [f"horses[{index}].hooves.extra is not a key the seed reads under hooves"]
    with pytest.raises(cast.CastError):
        cast.build(sheet)


def test_three_horses_that_all_name_each_other_are_one_group(sheet):
    horses = sheet["horses"]
    pair, solo = _turned_out(sheet, "day", False), _turned_out(sheet, "day", True)
    partner = _companion(sheet, pair)
    three = sorted((pair, partner, solo))
    names = [horses[index]["name"] for index in three]
    place = horses[pair]["turnout"]["place"]
    for index in three:
        horses[index]["turnout"] = {"when": "day", "place": place,
                                    "with": [name for name in names if name != horses[index]["name"]]}
    assert cast.check(sheet) == []
    built = cast.build(sheet)
    for index in three:
        assert set(built.horses[index].turnout.companions) == set(names) - {horses[index]["name"]}
    groups = [group for group in herd.own_groups(built.horses) if set(group.names) & set(names)]
    assert [(group.names, group.place, group.when) for group in groups] == [(tuple(names), place, "day")]


@pytest.mark.parametrize("padded", ["the horse's own name", "the name its companion gives"])
def test_a_name_with_a_space_at_either_end_is_the_same_name(sheet, padded):
    """A name is read without the spaces around it everywhere else, so it is here: a pair is still a pair."""
    horses = sheet["horses"]
    pair = _turned_out(sheet, "day", False)
    partner = _companion(sheet, pair)
    name = horses[pair]["name"]
    members = sorted(index for index, row in enumerate(horses)
                     if row["name"] in {name, *horses[pair]["turnout"]["with"]})
    if padded == "the horse's own name":
        horses[pair]["name"] = f"  {name} "
    else:
        horses[partner]["turnout"]["with"] = [f" {entry}  " if entry == name else entry
                                              for entry in horses[partner]["turnout"]["with"]]
    assert cast.check(sheet) == []
    built = cast.build(sheet)
    assert built.horses[pair].name == name and name in built.horses[partner].turnout.companions
    groups = [group for group in herd.own_groups(built.horses) if name in group.names]
    assert [group.names for group in groups] == [tuple(horses[index]["name"].strip() for index in members)]


@pytest.mark.parametrize("where", ["a horse's owner", "a rider's guardian", "a skit moment's horse"])
def test_a_reference_with_a_space_at_either_end_names_the_same_person_or_horse(sheet, where):
    """A key or a name is read without the spaces around it wherever it is given, and wherever it is named."""
    plain = cast.build(copy.deepcopy(sheet))
    if where == "a horse's owner":
        sheet["horses"][0]["owner"] = f" {sheet['horses'][0]['owner']}  "
    elif where == "a rider's guardian":
        guarded = _index(sheet["people"], role="minor_rider")
        sheet["people"][guarded]["guardian"] = f"  {sheet['people'][guarded]['guardian']} "
    else:
        moment = next(row for row in sheet["skit_moments"] if cast.SKIT_HORSE_SEPARATOR in row["horse"])
        moment["horse"] = cast.SKIT_HORSE_SEPARATOR.join(f" {name} " for name in moment["horse"].split(
            cast.SKIT_HORSE_SEPARATOR))
    assert cast.check(sheet) == [] and cast.build(sheet) == plain


@pytest.mark.parametrize("where", ["a horse's own place", "an outdoor place of the file"])
def test_a_turnout_paddock_is_named_for_what_it_is(sheet, where):
    """The building has six turnout paddocks. Named where a pasture or a dry lot belongs, the problem says it is
    one of them, not that the building lacks it."""
    paddock = layout.PADDOCKS[0]
    if where == "a horse's own place":
        at = f"horses[{_living(sheet, layout.PASTURE)}].place"
        sheet["horses"][_living(sheet, layout.PASTURE)]["place"] = paddock
    else:
        at = "outdoor_places[0].name"
        sheet["outdoor_places"][0]["name"] = paddock
    assert cast.check(sheet) == [f"{at} names one of the turnout paddocks, which is not a pasture or a dry lot"]


def test_a_place_that_holds_a_nickname_is_not_quoted(sheet):
    """A nickname is one of the file's names: typed where a place belongs, it is not echoed, on a horse's own
    place or on its turnout's."""
    nickname = next(row["nicknames"][0] for row in sheet["horses"] if row.get("nicknames"))
    assert all(nickname.lower() not in (row["name"].lower(), row["barn_name"].lower()) for row in sheet["horses"])
    pastured, solo = _living(sheet, layout.PASTURE), _turned_out(sheet, "day", True)
    sheet["horses"][pastured]["place"] = f"{nickname} Field"
    sheet["horses"][solo]["turnout"]["place"] = f"{nickname} Paddock"
    problems = cast.check(sheet)
    assert f"horses[{pastured}].place is not an outdoor place of the building" in problems
    assert f"horses[{solo}].turnout.place is not an outdoor place of the building" in problems
    assert nickname not in " ".join(problems)


def test_the_second_barns_manager_has_one_spelling(sheet):
    """The role is named for what it does. A role named after a barn (the second barn's own name, as the file
    gives it) is not one the seed knows."""
    index = _index(sheet["people"], role="second_barn_manager")
    sheet["people"][index]["role"] = "_".join(sheet["barn"]["second_barn"].lower().split()[:2] + ["manager"])
    assert f"people[{index}].role is not a role the seed knows" in cast.check(sheet)


def test_the_longest_farrier_interval_is_accepted(sheet):
    row = next(row for row in sheet["horses"] if "hooves" in row)
    row["hooves"]["farrier_weeks"] = cast.MAX_FARRIER_WEEKS
    assert cast.check(sheet) == []


# ---- every text in the file: no address outside the named domains, no number outside the reserved range ------

DOMAINS = cast.settings.ADDRESS_DOMAINS_SETTING
OUTSIDE_DOMAIN = "never-printed.example.org"


def _fixture_domains(sheet):
    return ",".join(sorted({row["email"].rpartition("@")[2] for row in sheet["people"] if row.get("email")}))


def test_the_fixtures_addresses_pass_where_the_setting_names_their_domains(sheet):
    assert cast.check(sheet, {DOMAINS: _fixture_domains(sheet)}) == []
    assert cast.build(sheet, {DOMAINS: _fixture_domains(sheet)}).addresses


@pytest.mark.parametrize("written", ["{domains}", " {DOMAINS} ", "other.example.net, @{domains}"],
                         ids=["as written", "in capitals with spaces", "among others, after an at-sign"])
def test_the_setting_is_read_without_case_or_spaces_or_a_leading_at_sign(sheet, written):
    domains = _fixture_domains(sheet)
    assert cast.check(sheet, {DOMAINS: written.format(domains=domains, DOMAINS=domains.upper())}) == []


@pytest.mark.parametrize("value", [None, "", " , "], ids=["not set", "empty", "only commas"])
def test_with_no_domain_named_a_cast_that_holds_an_address_stops_and_names_the_setting_never_an_address(sheet, value):
    env = {} if value is None else {DOMAINS: value}
    problems = cast.check(sheet, env)
    assert len(problems) == 1 and problems[0].startswith(f"{DOMAINS} is not set, and the cast holds addresses: ")
    assert "@" not in problems[0] and _fixture_domains(sheet) not in problems[0]
    with pytest.raises(cast.CastError):
        cast.build(sheet, env)


def test_a_cast_with_no_address_needs_no_domain_named(sheet):
    for row in sheet["people"]:
        row.pop("email", None)
        row["signs_in"] = False
    assert not any(problem.startswith(DOMAINS) for problem in cast.check(sheet, {}))


def _plant(sheet, where, text):
    """Put ``text`` at one kind of place in the file; return the place the problem names."""
    person = _index(sheet["people"], role="horse_owner")
    if where == "a person's own email":
        sheet["people"][person]["email"] = text
        return f"people[{person}].email"
    if where == "a person's own phone":
        sheet["people"][person]["phone"] = text
        return f"people[{person}].phone"
    if where == "a person's note":
        sheet["people"][person]["note"] = f"reach them on {text} after six"
        return f"people[{person}]"
    if where == "a key the seed does not read, on a horse":
        sheet["horses"][0]["contact_for_the_vet"] = {"who": [text]}
        return "horses[0]"
    if where == "a key the seed does not read, at the top":
        sheet["contacts_kept_aside"] = [{"one": text}]
        return "a top-level key the seed does not read"
    if where == "a skit moment's typed words":
        sheet["skit_moments"][0]["exact_text"] = f"Text me at {text}"
        return "skit_moments[0]"
    raise AssertionError(where)


PLACES = ("a person's note", "a key the seed does not read, on a horse", "a key the seed does not read, at the top",
          "a skit moment's typed words")


@pytest.mark.parametrize("where", ("a person's own email",) + PLACES)
def test_an_address_at_a_domain_not_named_stops_the_run_and_names_the_place_never_the_address(sheet, where):
    env = {DOMAINS: _fixture_domains(sheet)}
    place = _plant(sheet, where, f"someone@{OUTSIDE_DOMAIN}")
    problems = cast.check(sheet, env)
    said = (f"{place} is at a domain {DOMAINS} does not name" if place.endswith(".email")
            else f"{place} holds an address at a domain {DOMAINS} does not name")
    assert problems == [said]
    assert OUTSIDE_DOMAIN not in " ".join(problems) and "someone" not in " ".join(problems)
    with pytest.raises(cast.CastError):
        cast.build(sheet, env)


@pytest.mark.parametrize("where", ("a person's own phone",) + PLACES)
@pytest.mark.parametrize("number", ["212-555-1234", "+1 (415) 867 5309", "+44 20 7946 0958", "5550199 ext 2"],
                         ids=["a working exchange", "a number with its country code", "a number abroad",
                              "a reserved number with more after it"])
def test_a_phone_number_outside_the_reserved_range_stops_the_run_wherever_it_is(sheet, where, number):
    """No setting is needed for this: a number is judged by the range alone, with or without the run's settings."""
    place = _plant(sheet, where, number)
    problems = cast.check(sheet)
    said = (f"{place} is not a number from {cast.RESERVED_PHONES}" if place.endswith(".phone")
            else f"{place} holds a number written as a phone number that is not one of {cast.RESERVED_PHONES}")
    if number == "5550199 ext 2" and not place.endswith(".phone"):
        # In running text the number itself is the reserved one; only a person's own phone must be a number alone.
        assert problems == []
        return
    assert problems == [said]
    assert number not in " ".join(problems)


@pytest.mark.parametrize("number", ["555-0100", "555-0199", "+1 555 0142", "(212) 555-0101", "1-212-555-0150",
                                    "2125550177", "+1.212.555.0101"])
@pytest.mark.parametrize("where", ("a person's own phone",) + PLACES)
def test_a_reserved_number_passes_in_the_usual_ways_of_writing_one(sheet, where, number):
    _plant(sheet, where, number)
    assert cast.check(sheet) == []


@pytest.mark.parametrize("text", ["2026-12-13", "2026-12-13 07:30", "2026-12-13T07:30:00", "10 12 14 16",
                                  "4500 dollars", "15.2 hands", "stalls A1 to A12"])
def test_a_date_a_time_or_a_few_numbers_in_a_row_are_not_taken_for_a_phone_number(sheet, text):
    _plant(sheet, "a person's note", text)
    assert cast.check(sheet) == []


@pytest.mark.parametrize("where", ["a person's name", "a horse's name", "a key the seed does not read, on a horse",
                                   "a key the seed does not read, at the top", "a key itself"])
def test_text_that_cannot_be_written_as_utf8_stops_the_run_and_names_the_place(sheet, where):
    """A lone surrogate escape reads as text, and would fail part way through a run when the app is sent it."""
    lone = "\ud800"
    if where == "a person's name":
        sheet["people"][0]["display_name"] += lone
        place = "people[0]"
    elif where == "a horse's name":
        sheet["horses"][1]["name"] += lone
        place = "horses[1]"
    elif where == "a key the seed does not read, on a horse":
        sheet["horses"][1]["kept_aside"] = "a" + lone
        place = "horses[1]"
    elif where == "a key the seed does not read, at the top":
        sheet["kept_aside"] = {"words": ["a" + lone]}
        place = "a top-level key the seed does not read"
    else:
        sheet["horses"][1]["a" + lone] = "words"
        place = "horses[1]"
    problems = cast.check(sheet)
    assert f"{place} holds text that cannot be written as UTF-8" in problems
    with pytest.raises(cast.CastError):
        cast.build(sheet)


def test_a_file_read_with_the_runs_settings_judges_its_addresses(sheet, tmp_path):
    env = {DOMAINS: _fixture_domains(sheet)}
    sheet["people"][0]["note"] = f"also someone@{OUTSIDE_DOMAIN}"
    path = tmp_path / "cast.json"
    path.write_text(json.dumps(sheet), encoding="utf-8")
    assert cast.load(path).addresses, "read without the settings, the file's shape alone is judged"
    with pytest.raises(cast.CastError) as stopped:
        cast.load(path, env)
    assert stopped.value.problems == [f"people[0] holds an address at a domain {DOMAINS} does not name"]
