"""Which horse or person each piece of the story is about is said by the cast's ``parts``, never chosen by position.

The table of parts is fixed in code (``cast.PARTS``), each with its kind, the pack that uses it and one line on
what it is. A part a pack of the run needs and the file lacks stops the run before any write. A part given the
value null is left out on purpose: its pack leaves that piece out and the report says so. Where a part says
otherwise than the seed's own filler, the part wins.

Every expectation is read from the fixture. Horses and people are named by their place in the file.
"""
from __future__ import annotations

import copy
import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.sample_barn import cast, layout, screens
from scripts.sample_barn import run as running
from scripts.sample_barn.packs import Switch, all_packs, herd, to_build, updates

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_barn_cast.json"
MARKER = "DO-NOT-ECHO-THIS-VALUE"


def _every_switch_on():
    """The settings that turn on every switch a pack names: each family's features, comma-joined, and each
    setting of its own on."""
    families = {}
    for pack in all_packs():
        for switch in pack.SWITCHES:
            families.setdefault(switch.setting, set())
            if switch.feature:
                families[switch.setting].add(switch.feature)
    return {setting: ",".join(sorted(features)) if features else "true" for setting, features in families.items()}


EVERY_SWITCH_ON = _every_switch_on()


@pytest.fixture
def sheet():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def played(sheet):
    """The fixture with every part played: the transfer, which the fixture leaves null, is given the first horse
    the cast check takes for it."""
    sheet["parts"][TRANSFER] = _accepted(sheet)[0]
    return sheet


def _stalled(sheet):
    return [row for row in sheet["horses"] if row["lives_in"] == layout.STALL]


def _dealt(sheet):
    """The horses the seed deals into the turnout paddocks: stalled, with no turnout of their own."""
    return [row for row in _stalled(sheet) if "turnout" not in row]


def _outdoors(sheet):
    return [row for row in sheet["horses"] if row["lives_in"] != layout.STALL]


# ---- the table ---------------------------------------------------------------------------------------------

def test_every_part_has_a_kind_a_pack_that_names_it_and_a_line_on_what_it_is():
    packs = {pack.NAME: pack for pack in all_packs()}
    for name, kind, pack, what in cast.parts_table():
        assert kind in (cast.ONE_HORSE, cast.SEVERAL_HORSES, cast.ONE_PERSON)
        assert name in packs[pack].PARTS, "the pack the table names for a part is the pack that needs it"
        assert what and what == what.strip()
    assert [name for name, *_ in cast.parts_table()] == list(cast.PARTS)


def test_every_part_is_needed_first_by_its_own_pack_and_any_later_pack_needing_it_needs_that_pack():
    """A part may be read by more than one pack (the lesson trainer teaches the lessons, the group lesson and the
    show). The first pack in build order to read it is the one the table names, and each later one is not built
    without it, so the report names the part once and never for a pack that could be built alone."""
    packs = {pack.NAME: pack for pack in all_packs()}

    def needs(name, other):
        within = getattr(packs[name], "NEEDS", ())
        return other in within or any(needs(inner, other) for inner in within)

    first = {}
    for pack in all_packs():
        assert len(set(pack.PARTS)) == len(pack.PARTS), pack.NAME
        for part in pack.PARTS:
            first.setdefault(part, pack.NAME)
            assert needs(pack.NAME, first[part]) or pack.NAME == first[part], (pack.NAME, part)
    assert first == {part: entry.pack for part, entry in cast.PARTS.items()}


def test_the_fixture_gives_every_part_but_the_transfer_a_value_of_its_kind(sheet):
    """The fixture names every part. The one it leaves null is the horse whose move the seed completes
    (``parts.transfer_horse``): every other module that seeds from the fixture reads every horse at the first barn,
    and the module that seeds the transfer plays the part in a copy of the fixture."""
    loaded = cast.build(sheet)
    names = [row["name"] for row in sheet["horses"]]
    assert sorted(sheet["parts"]) == sorted(cast.PARTS), "the fixture names every part"
    assert sheet["parts"][TRANSFER] is None and loaded.left_out(TRANSFER)
    for name, part in cast.PARTS.items():
        if name == TRANSFER:
            continue
        value = sheet["parts"][name]
        if part.kind == cast.ONE_HORSE:
            assert value in names and loaded.part_horse(name).name == value
            assert [horse.name for horse in loaded.part_horses(name)] == [value]
        elif part.kind == cast.SEVERAL_HORSES:
            assert len(value) >= 2 and set(value) <= set(names)
            assert [horse.name for horse in loaded.part_horses(name)] == value
        assert loaded.has_part(name) and not loaded.left_out(name)


def test_asking_for_a_part_as_another_kind_is_a_mistake_in_the_code(sheet):
    loaded = cast.build(sheet)
    with pytest.raises(KeyError):
        loaded.part_horse("not_a_part")
    with pytest.raises(KeyError):
        loaded.part_horse(cast.KEPT_APART)          # several horses, asked for as one
    with pytest.raises(KeyError):
        loaded.part_person(herd.SPECIAL_FEED)       # a horse, asked for as a person


# ---- a part the file lacks, and a part left out on purpose ---------------------------------------------------

@pytest.mark.parametrize("part", sorted(cast.PARTS))
def test_a_part_a_pack_needs_and_the_file_lacks_stops_the_run_and_is_named(sheet, part):
    del sheet["parts"][part]
    loaded = cast.build(sheet)                      # the file itself is in order: the part is simply not there
    with pytest.raises(cast.CastError) as stopped:
        running.require_parts(loaded, EVERY_SWITCH_ON)
    pack = cast.PARTS[part].pack
    assert stopped.value.problems == [
        f"parts.{part} is missing: the {pack} pack needs it (to leave it out on purpose, give it the value null)"]


def test_a_cast_with_no_parts_at_all_names_every_part_a_pack_needs(sheet):
    del sheet["parts"]
    with pytest.raises(cast.CastError) as stopped:
        running.require_parts(cast.build(sheet), EVERY_SWITCH_ON)
    assert len(stopped.value.problems) == 1 + len(cast.PARTS)
    assert {problem.split(" ", 1)[0] for problem in stopped.value.problems[1:]} == {
        f"parts.{part}" for part in cast.PARTS}


#: The placeholder the example gives a part of each kind.
_PLACEHOLDER_KIND = {str: (cast.ONE_HORSE, cast.ONE_PERSON), list: (cast.SEVERAL_HORSES,)}


@pytest.mark.parametrize("given", ["absent", "empty"])
def test_a_cast_with_no_parts_at_all_is_told_the_key_and_given_a_one_line_example(sheet, given):
    if given == "absent":
        del sheet["parts"]
    else:
        sheet["parts"] = {}
    loaded = cast.build(sheet)
    with pytest.raises(cast.CastError) as stopped:
        running.require_parts(loaded, EVERY_SWITCH_ON)
    first = stopped.value.problems[0]
    assert '"parts"' in first and "\n" not in first
    example = json.loads("{" + first.split("For example: ", 1)[1] + "}")["parts"]
    # The example holds every part the run needs, each a placeholder of its kind, and nothing from the file.
    assert sorted(example) == sorted(cast.PARTS)
    for name, value in example.items():
        assert cast.PARTS[name].kind in _PLACEHOLDER_KIND[type(value)], name
        assert all(placeholder.startswith("<") for placeholder in ([value] if isinstance(value, str) else value))
    assert not any(word and word in first for word in loaded.private_words())


@pytest.mark.parametrize("given", ["absent", "empty"])
def test_a_moment_that_names_a_part_in_a_cast_with_no_parts_is_told_the_key_and_given_a_one_line_example(
        sheet, given):
    """The cast's own check meets the missing key first where a moment names a part: it says the same, once."""
    named = sorted(name for name, part in cast.PARTS.items() if part.kind == cast.ONE_HORSE)[:2]
    for moment, part in zip(sheet["skit_moments"], named):
        moment["part"] = part
    if given == "absent":
        del sheet["parts"]
    else:
        sheet["parts"] = {}
    with pytest.raises(cast.CastError) as stopped:
        cast.build(sheet)
    told = [problem for problem in stopped.value.problems if '"parts"' in problem]
    assert len(told) == 1 and "\n" not in told[0]
    example = json.loads("{" + told[0].split("For example: ", 1)[1] + "}")["parts"]
    assert sorted(example) == named and all(value.startswith("<") for value in example.values())
    words = {row["name"] for row in sheet["horses"]} | {row["display_name"] for row in sheet["people"]}
    assert not any(word in told[0] for word in words)


def test_a_cast_that_has_parts_and_lacks_one_is_given_no_example(sheet):
    del sheet["parts"][cast.LESSON_TRAINER]
    with pytest.raises(cast.CastError) as stopped:
        running.require_parts(cast.build(sheet), EVERY_SWITCH_ON)
    assert len(stopped.value.problems) == 1 and "For example" not in stopped.value.problems[0]


class _Untouchable:
    """Stands where the app's client would: any use of it fails the test."""

    def __getattr__(self, name):
        raise AssertionError(f"used before the cast's parts were checked: {name}")


def _asked_for(sheet, env):
    """The parts a run in ``env`` stops for when the file has no ``parts`` at all."""
    del sheet["parts"]
    try:
        running.require_parts(cast.build(sheet), env)
        return set()
    except cast.CastError as stopped:
        return {part for part in cast.PARTS if any(problem.startswith(f"parts.{part} is missing")
                                                   for problem in stopped.problems)}


def test_with_every_pack_that_uses_a_part_built_every_part_is_asked_for(sheet):
    assert _asked_for(sheet, EVERY_SWITCH_ON) == set(cast.PARTS)


@pytest.mark.parametrize("owner", sorted({entry.pack for entry in cast.PARTS.values()}))
def test_a_part_is_asked_for_only_by_a_pack_that_will_be_built(sheet, monkeypatch, owner):
    """A pack that is not built (its switch is off, or a pack it needs is) asks for nothing; a pack still built
    still asks. Here the pack's switch is made one that is off in the run's settings."""
    pack = next(entry for entry in all_packs() if entry.NAME == owner)
    monkeypatch.setattr(pack, "SWITCHES", (Switch("SAMPLE_BARN_TEST_FAMILY", "off_in_this_run"),))
    built = {entry.NAME for entry in to_build({})}
    assert owner not in built
    assert _asked_for(sheet, {}) == {part for part, entry in cast.PARTS.items() if entry.pack in built}


@pytest.mark.parametrize("part", sorted(cast.PARTS))
def test_a_part_given_null_is_left_out_on_purpose_and_the_report_says_so(played, part):
    played["parts"][part] = None
    loaded = cast.build(played)
    running.require_parts(loaded, EVERY_SWITCH_ON)                  # present, so nothing is missing
    assert loaded.has_part(part) and loaded.left_out(part)
    entry = cast.PARTS[part]
    if entry.kind == cast.ONE_PERSON:
        assert loaded.part_person(part) is None
    else:
        assert loaded.part_horses(part) == ()
    assert running.left_out(loaded, [pack.NAME for pack in all_packs()]) == [
        f"parts.{part} (the {entry.pack} pack): {entry.what}"]
    assert running.left_out(loaded, []) == [], "a pack that was not built leaves nothing out"


def test_a_read_whose_part_is_left_out_is_not_made_and_is_listed(sheet):
    sheet["parts"][screens.SALE_HORSE] = None
    loaded = cast.build(sheet)
    reads = screens.row_reads([4])
    depend = [(label, read) for label, read in reads if screens.needed_part(read) == screens.SALE_HORSE]
    assert depend, "row 4 has reads about the horse being sold"
    listed = screens.reads_left_out(reads, loaded)
    assert len(listed) == len(depend)
    assert all(line.endswith(f"left out by the cast: parts.{screens.SALE_HORSE}") for line in listed)
    assert screens.problems(_Untouchable(), loaded, lambda key: "unused", depend) == [], "none of them is made"
    assert screens.reads_left_out(reads, cast.build(json.loads(FIXTURE.read_text(encoding="utf-8")))) == []


def test_a_read_that_follows_the_apps_clock_is_made_only_on_the_seeded_day(sheet):
    loaded = cast.build(sheet)
    clocked = [(label, read) for label, read in screens.row_reads(screens.supplied_rows()) if read.at_today]
    # Row 3's board, and row 5's group date, which is the app's next date by its own clock.
    assert clocked and {label for label, _ in clocked} == {"row 3", "row 5"}
    assert screens.problems(_Untouchable(), loaded, lambda key: "unused", clocked, today=False) == []
    assert len(screens.reads_another_day(clocked)) == len(clocked)


# ---- a wrong value stops the run and names the place --------------------------------------------------------

TRANSFER = cast.TRANSFER_HORSE


def _one_horse_part():
    return next(name for name, part in cast.PARTS.items() if part.kind == cast.ONE_HORSE)


def _set(part, value):
    return lambda sheet: sheet["parts"].__setitem__(part, value(sheet) if callable(value) else value)


def _names(sheet, rows):
    return [row["name"] for row in rows]


ONE = _one_horse_part()
APART = cast.KEPT_APART
WRONG = {
    "parts is not an object": (lambda sheet: sheet.__setitem__("parts", [MARKER]), "parts is not an object"),
    "a part the seed does not know": (lambda sheet: sheet["parts"].__setitem__(MARKER, sheet["horses"][0]["name"]),
                                      f"parts holds a part the seed does not know (entry {len(cast.PARTS) + 1})"),
    "one horse's part names no horse": (_set(ONE, MARKER), f"parts.{ONE} does not name a horse"),
    "one horse's part is a number": (_set(ONE, 7), f"parts.{ONE} is not one horse's name or null"),
    "one horse's part is a list": (_set(ONE, lambda sheet: [sheet["horses"][0]["name"]]),
                                   f"parts.{ONE} is not one horse's name or null"),
    "several horses' part is one name": (_set(APART, lambda sheet: sheet["horses"][0]["name"]),
                                         f"parts.{APART} is not a list of horses' names or null"),
    "several horses' part holds a number": (_set(APART, lambda sheet: [sheet["horses"][0]["name"], 7]),
                                            f"parts.{APART} is not a list of horses' names or null"),
    "several horses' part names one horse": (_set(APART, lambda sheet: [sheet["horses"][0]["name"]]),
                                             f"parts.{APART} names fewer than two horses"),
    "several horses' part names no horse": (_set(APART, lambda sheet: [sheet["horses"][0]["name"], MARKER]),
                                            f"parts.{APART}[1] does not name a horse"),
    "several horses' part repeats a horse": (_set(APART, lambda sheet: [sheet["horses"][0]["name"]] * 2),
                                             f"parts.{APART}[1] repeats parts.{APART}[0]"),
    "more dealt horses kept apart than paddocks": (
        _set(APART, lambda sheet: _names(sheet, _dealt(sheet))[:len(layout.PADDOCKS) + 1]),
        f"parts.{APART} names more stalled horses with no turnout of their own than the building has turnout "
        f"paddocks"),
}


@pytest.mark.parametrize("case", sorted(WRONG))
def test_a_wrong_part_stops_the_run_and_names_the_place_not_the_value(sheet, case):
    change, expected = WRONG[case]
    change(sheet)
    with pytest.raises(cast.CastError) as stopped:
        cast.build(sheet)
    assert expected in stopped.value.problems
    assert MARKER not in str(stopped.value), "neither an unknown part's name nor a value is echoed"


def test_the_fixture_has_enough_stalled_horses_for_the_paddock_case(sheet):
    assert len(_stalled(sheet)) > len(layout.PADDOCKS)


def test_two_horses_kept_apart_may_not_live_in_one_outdoor_place(sheet):
    by_place = {}
    for row in _outdoors(sheet):
        by_place.setdefault(row["place"], []).append(row["name"])
    together = next(names for names in by_place.values() if len(names) >= 2)
    sheet["parts"][APART] = together[:2]
    assert f"parts.{APART}[1] lives in the same outdoor place as parts.{APART}[0]" in cast.check(sheet)


# ---- a skit moment's part ----------------------------------------------------------------------------------

def _moment(sheet, **more):
    """The first skit moment that names one horse, as a copy with ``more``."""
    row = next(entry for entry in sheet["skit_moments"] if cast.SKIT_HORSE_SEPARATOR not in entry["horse"])
    return {**copy.deepcopy(row), **more}


def test_a_moment_reaches_a_pack_only_through_its_part_and_only_its_typed_words(sheet):
    horse = sheet["parts"][ONE]
    plain = _moment(sheet, horse=horse, exact_text=MARKER)
    assert "part" not in plain, "the fixture's moments carry no part of their own"

    sheet["skit_moments"] = [{**plain, "part": ONE, "text_kind": cast.TYPED}]
    assert cast.build(sheet).typed_text(ONE) == MARKER

    sheet["skit_moments"] = [{**plain, "part": ONE, "text_kind": "app-composed"}]
    assert cast.build(sheet).typed_text(ONE) is None, "words the app composes are the screen's own"

    sheet["skit_moments"] = [{**plain, "text_kind": cast.TYPED}]
    assert cast.build(sheet).typed_text(ONE) is None, "a moment that carries no part reaches no pack"


MOMENTS_WRONG = {
    "a part the seed does not know": (
        lambda sheet: [_moment(sheet, part=MARKER)], "skit_moments[0].part is not a part the seed knows"),
    "the same part on two moments": (
        lambda sheet: [_moment(sheet, horse=sheet["parts"][ONE], part=ONE)] * 2,
        "skit_moments[1].part repeats skit_moments[0].part"),
    "a part the file gives the value null": (
        lambda sheet: (sheet["parts"].__setitem__(ONE, None), [_moment(sheet, part=ONE)])[1],
        "skit_moments[0].part is a part the file's parts leaves out"),
    "a part the file does not have": (
        lambda sheet: (sheet["parts"].pop(ONE), [_moment(sheet, part=ONE)])[1],
        "skit_moments[0].part is a part the file's parts leaves out"),
    "a horse the part does not name": (
        lambda sheet: [_moment(sheet, part=ONE, horse=next(
            row["name"] for row in sheet["horses"] if row["name"] != sheet["parts"][ONE]))],
        f"skit_moments[0].horse names a horse that parts.{ONE} does not (name 1)"),
}


@pytest.mark.parametrize("case", sorted(MOMENTS_WRONG))
def test_a_wrong_part_on_a_skit_moment_stops_the_run_and_names_the_place(sheet, case):
    change, expected = MOMENTS_WRONG[case]
    sheet["skit_moments"] = change(sheet)
    with pytest.raises(cast.CastError) as stopped:
        cast.build(sheet)
    assert expected in stopped.value.problems
    assert MARKER not in str(stopped.value)


# ---- where a part says otherwise than the filler, the part wins ---------------------------------------------

def test_the_horses_kept_apart_are_never_in_one_turnout_group(sheet):
    """The fixture keeps apart horses that plain dealing in turn would put together, so the part decides it."""
    loaded = cast.build(sheet)
    apart = loaded.part_horses(cast.KEPT_APART)
    stalled = [horse.name for horse in apart if horse.lives_in == layout.STALL]
    assert len(stalled) >= 2

    plain = herd.turnout_groups(loaded.horses)
    assert any(len(set(names) & set(stalled)) >= 2 for names in plain.values()), (
        "the fixture's kept-apart horses would share a group without the part")

    groups = herd.turnout_groups(loaded.horses, apart)
    assert all(len(set(names) & set(stalled)) <= 1 for names in groups.values())
    dealt = sorted(name for names in groups.values() for name in names)
    assert dealt == sorted(horse.name for horse in loaded.stalled() if horse.turnout is None), (
        "every stalled horse the cast gives no turnout of its own is in exactly one group")
    sizes = [len(names) for names in groups.values()]
    assert max(sizes) - min(sizes) <= 1, "the groups stay even"


def test_with_nobody_kept_apart_the_groups_are_plain_dealing_in_turn(sheet):
    loaded = cast.build(sheet)
    order = {stall: index for index, stall in enumerate(layout.stalls())}
    stalled = sorted((horse for horse in loaded.stalled() if horse.turnout is None),
                     key=lambda horse: order[horse.stall])
    in_turn = {}
    for index, horse in enumerate(stalled):
        in_turn.setdefault(layout.PADDOCKS[index % len(layout.PADDOCKS)], []).append(horse.name)
    assert herd.turnout_groups(loaded.horses) == in_turn
    assert herd.turnout_groups(loaded.horses, ()) == in_turn


def test_a_horse_that_lives_outdoors_is_in_no_group_even_when_it_is_kept_apart(sheet):
    stalled, outdoors = _stalled(sheet), _outdoors(sheet)
    sheet["parts"][cast.KEPT_APART] = [stalled[0]["name"], outdoors[0]["name"]]
    loaded = cast.build(sheet)
    groups = herd.turnout_groups(loaded.horses, loaded.part_horses(cast.KEPT_APART))
    assert not any(outdoors[0]["name"] in names for names in groups.values())


def test_more_stalled_horses_kept_apart_than_paddocks_is_never_dealt(sheet):
    loaded = cast.build(sheet)
    with pytest.raises(ValueError):
        herd.turnout_groups(loaded.horses,
                            [horse for horse in loaded.stalled() if horse.turnout is None][:len(layout.PADDOCKS) + 1])


def test_the_horse_on_the_special_feed_gets_that_feed_and_no_other_horse_does(sheet):
    loaded = cast.build(sheet)
    special = loaded.part_horse(herd.SPECIAL_FEED)
    fed = herd.rations(True)
    on = herd.ration_of(loaded.horses, special)
    assert fed[on[special.name]] is herd.SPECIAL_RATION
    assert [name for name, ration in on.items() if fed[ration] is herd.SPECIAL_RATION] == [special.name]
    assert herd.SPECIAL_RATION not in herd.RATIONS
    assert herd.feed_plan_text(herd.SPECIAL_RATION) not in [herd.feed_plan_text(ration) for ration in herd.RATIONS]


@pytest.mark.parametrize("place", ["first in the file", "last in the file", "lives outdoors", "lives in a stall"])
def test_the_special_feed_follows_the_part_wherever_the_horse_is(sheet, place):
    horses = sheet["horses"]
    row = {"first in the file": horses[0], "last in the file": horses[-1], "lives outdoors": _outdoors(sheet)[0],
           "lives in a stall": _stalled(sheet)[0]}[place]
    sheet["parts"][herd.SPECIAL_FEED] = row["name"]
    loaded = cast.build(sheet)
    on = herd.ration_of(loaded.horses, loaded.part_horse(herd.SPECIAL_FEED))
    assert on[row["name"]] == len(herd.RATIONS)
    assert sorted(set(on.values()) - {len(herd.RATIONS)}) == list(range(len(herd.RATIONS)))


def test_a_feed_of_the_horses_own_is_its_special_feed(sheet):
    """The file's own ``feed`` is not filler. Where the horse the cast names for the special feed has one, it is
    fed that, in the file's words, and the seed's own special ration is not fed to anyone."""
    row = next(row for row in sheet["horses"] if "feed" in row)
    sheet["parts"][herd.SPECIAL_FEED] = row["name"]
    loaded = cast.build(sheet)
    special = loaded.part_horse(herd.SPECIAL_FEED)
    assert special.feed is not None and not herd.on_special_ration(special)
    assert herd.rations(herd.on_special_ration(special)) == herd.RATIONS
    assert all(ration < len(herd.RATIONS) for ration in herd.ration_of(loaded.horses, special).values())
    for text in (row["feed"]["hay"], row["feed"]["morning"], row["feed"]["evening"]):
        assert text in herd.own_feed_plan_text(special.feed)


def _turned_out(sheet, size, when):
    """A horse of the file that carries a turnout, by the size of its group and the time of day."""
    return next(row for row in sheet["horses"]
                if "turnout" in row and len(row["turnout"]["with"]) + 1 == size and row["turnout"]["when"] == when)


def test_two_kept_apart_that_the_file_turns_out_together_stop_the_run(sheet):
    """The file's own turnout is not filler either, so the part does not quietly override it."""
    first = _turned_out(sheet, 2, "day")
    sheet["parts"][cast.KEPT_APART] = [first["name"], first["turnout"]["with"][0]]
    assert cast.check(sheet) == [f"parts.{cast.KEPT_APART}[1] is at the same outdoor place as "
                                 f"parts.{cast.KEPT_APART}[0] at the same time of day"]


def test_one_kept_apart_turned_out_where_the_other_lives_stops_the_run(sheet):
    lives_there = _outdoors(sheet)[0]
    goes_there = _turned_out(sheet, 1, "day")
    goes_there["turnout"]["place"] = lives_there["place"]
    sheet["parts"][cast.KEPT_APART] = [lives_there["name"], goes_there["name"]]
    assert cast.check(sheet) == [f"parts.{cast.KEPT_APART}[1] is at the same outdoor place as "
                                 f"parts.{cast.KEPT_APART}[0] at the same time of day"]


def test_two_kept_apart_at_one_place_by_day_and_by_night_never_meet(sheet):
    by_day, by_night = _turned_out(sheet, 2, "day"), _turned_out(sheet, 2, "night")
    assert by_day["turnout"]["place"] == by_night["turnout"]["place"], "the fixture uses one pasture for both"
    sheet["parts"][cast.KEPT_APART] = [by_day["name"], by_night["name"]]
    assert cast.check(sheet) == []
    loaded = cast.build(sheet)
    groups = herd.turnout_groups(loaded.horses, loaded.part_horses(cast.KEPT_APART))
    assert not {by_day["name"], by_night["name"]} & {name for names in groups.values() for name in names}
    own = herd.own_groups(loaded.horses)
    assert not any({by_day["name"], by_night["name"]} <= set(group.names) for group in own)


def test_one_kept_apart_with_a_turnout_of_its_own_and_one_the_seed_deals_are_apart(sheet):
    own, dealt = _turned_out(sheet, 1, "day"), next(row for row in _stalled(sheet) if "turnout" not in row)
    sheet["parts"][cast.KEPT_APART] = [own["name"], dealt["name"]]
    assert cast.check(sheet) == []
    loaded = cast.build(sheet)
    groups = herd.turnout_groups(loaded.horses, loaded.part_horses(cast.KEPT_APART))
    assert [names for names in groups.values() if dealt["name"] in names]
    assert not any(own["name"] in names for names in groups.values())


def test_with_the_special_feed_left_out_every_horse_is_on_one_of_the_barns_rations(sheet):
    sheet["parts"][herd.SPECIAL_FEED] = None
    loaded = cast.build(sheet)
    on = herd.ration_of(loaded.horses, loaded.part_horse(herd.SPECIAL_FEED))
    assert herd.rations(False) == herd.RATIONS
    assert all(ration < len(herd.RATIONS) for ration in on.values())
    assert [on[horse.name] for horse in loaded.horses] == [
        index % len(herd.RATIONS) for index in range(len(loaded.horses))]


# ---- what the barn writes about a horse that lives outdoors -------------------------------------------------

STALL_WORDS = ("stall", "paddock", "{group}", "turnout", "bringing-in")


def test_an_update_about_a_horse_that_lives_outdoors_names_its_place_and_no_stall_or_group(sheet):
    loaded = cast.build(sheet)
    outdoor = next(horse for horse in loaded.horses if horse.lives_in != layout.STALL)
    stalled = loaded.stalled()[0]
    assert updates.texts(outdoor) is updates.OUTDOOR_UPDATES and updates.texts(stalled) is updates.UPDATES
    assert len(updates.OUTDOOR_UPDATES) == len(updates.UPDATES)
    assert [kind for kind, _ in updates.OUTDOOR_UPDATES] == [kind for kind, _ in updates.UPDATES]
    for _, body in updates.OUTDOOR_UPDATES + (("", updates.held_text(outdoor)),):
        assert not [word for word in STALL_WORDS if word in body.lower()]
    assert any("{place}" in body for _, body in updates.OUTDOOR_UPDATES)
    assert updates.held_text(stalled) == updates.HELD_BODY


def test_a_stalled_horse_out_at_night_gets_the_same_updates_said_for_the_night(sheet):
    loaded = cast.build(sheet)
    stalled = loaded.stalled()[0]
    night = updates.texts(stalled, "night")
    assert night is updates.NIGHT_UPDATES and updates.texts(stalled, "day") is updates.UPDATES
    assert [kind for kind, _ in night] == [kind for kind, _ in updates.UPDATES]
    for _, body in night:
        assert not [words for words in ("this morning and came back", "after breakfast", "every day", "in the sun")
                    if words in body]
    said = [body for (_, body), (_, by_day) in zip(night, updates.UPDATES) if body != by_day]
    assert said and all("{group}" in body or "night" in body or "stall" in body for body in said)


def test_a_horse_gets_as_many_updates_wherever_it_lives(sheet):
    """The same horse, moved between a stall and the outdoor places, gets the same number of updates."""
    loaded = cast.build(sheet)
    lead = next(person.key for person in loaded.people if person.arrives == cast.CREATES_FIRST_BARN)
    places = {kind: next(place.name for place in layout.OUTDOOR_PLACES if place.kind == kind)
              for kind in (layout.PASTURE, layout.DRY_LOT)}
    stall = next(horse.stall for horse in loaded.horses if horse.lives_in == layout.STALL)
    checked = 0
    for horse in loaded.horses:
        count = updates.how_many(loaded, horse, lead)
        if horse.owner == lead:
            assert count == 0
            continue
        assert updates.HORSE_MINIMUM <= count <= len(updates.texts(horse))
        elsewhere = [dataclasses.replace(horse, lives_in=layout.STALL, stall=stall, place=None)] + [
            dataclasses.replace(horse, lives_in=kind, stall=None, place=place) for kind, place in places.items()]
        assert [updates.how_many(loaded, moved, lead) for moved in elsewhere] == [count] * 3, horse.lives_in
        checked += 1
    assert checked


# ---- the horse whose move to the second barn the seed completes (row 20) -------------------------------------

def _other_horse_parts(sheet):
    """Each part but the transfer that names horses in the fixture, with the first horse it names."""
    out = {}
    for name, part in cast.PARTS.items():
        value = sheet["parts"].get(name)
        if name != TRANSFER and value and part.kind in (cast.ONE_HORSE, cast.SEVERAL_HORSES):
            out[name] = value if part.kind == cast.ONE_HORSE else value[0]
    return out


def _people(sheet):
    return {row["key"]: row for row in sheet["people"]}


def _in_no_part(sheet):
    taken = {name for value in sheet["parts"].values() if value
             for name in ([value] if isinstance(value, str) else value)}
    return [row for row in sheet["horses"] if row["name"] not in taken]


def _accepted(sheet):
    """The horses the cast check takes for the transfer, in file order."""
    found = []
    for row in sheet["horses"]:
        trial = copy.deepcopy(sheet)
        trial["parts"][TRANSFER] = row["name"]
        if not [problem for problem in cast.check(trial) if problem.startswith(f"parts.{TRANSFER}")]:
            found.append(row["name"])
    return found


@pytest.mark.parametrize("other", sorted(_other_horse_parts(json.loads(FIXTURE.read_text(encoding="utf-8")))))
def test_the_transfer_horse_may_not_be_a_horse_another_part_uses(sheet, other):
    sheet["parts"][TRANSFER] = _other_horse_parts(sheet)[other]
    with pytest.raises(cast.CastError) as stopped:
        cast.build(sheet)
    assert f"parts.{TRANSFER} names a horse another part uses: parts.{other}" in stopped.value.problems


def test_the_transfer_horse_may_not_be_a_horse_of_someone_who_rides(sheet):
    """A rider rides the first horse of their own in the lessons, and an adult rider's horses are the show's
    entries: the first barn's lessons and show would lose a horse that moved."""
    people = _people(sheet)
    ridden = [row for row in _in_no_part(sheet) if people[row["owner"]].get("rides")]
    assert ridden, "the fixture has a horse in no part whose owner rides"
    for row in ridden:
        trial = copy.deepcopy(sheet)
        trial["parts"][TRANSFER] = row["name"]
        with pytest.raises(cast.CastError) as stopped:
            cast.build(trial)
        assert stopped.value.problems == [
            f"parts.{TRANSFER} names a horse whose owner rides: the lessons and the show at the first barn use it"]


def test_the_transfer_horse_may_not_be_the_only_horse_of_an_owner_who_signs_in(sheet):
    """The app moves an owner's account with their horse where it was their only horse at the barn they left and
    they do not work there (``core/horse_moves._settle_owner``): the owner's own screens would then be the second
    barn's. The fixture's owner who signs in is given only one horse here, the rest going to an owner who does
    not sign in."""
    people = _people(sheet)
    owner = next(row for row in sheet["people"] if row["role"] == "horse_owner" and row.get("signs_in")
                 and not row.get("rides") and any(horse["owner"] == row["key"] for horse in _in_no_part(sheet)))
    other = next(row for row in sheet["people"] if row["role"] == "horse_owner" and not row.get("signs_in")
                 and not row.get("rides"))
    kept = next(horse for horse in _in_no_part(sheet) if horse["owner"] == owner["key"])
    trial = copy.deepcopy(sheet)
    trial["parts"][TRANSFER] = kept["name"]
    cast.build(trial)                                       # with the owner's other horses, it is taken
    for horse in sheet["horses"]:
        if horse["owner"] == owner["key"] and horse["name"] != kept["name"]:
            horse["owner"] = other["key"]
    assert people[owner["key"]]["signs_in"] and [horse["name"] for horse in sheet["horses"]
                                                  if horse["owner"] == owner["key"]] == [kept["name"]]
    sheet["parts"][TRANSFER] = kept["name"]
    with pytest.raises(cast.CastError) as stopped:
        cast.build(sheet)
    assert stopped.value.problems == [
        f"parts.{TRANSFER} names the only horse of an owner who signs in: their account would follow it to the "
        f"second barn"]


def test_a_horse_in_no_other_part_whose_owner_does_not_ride_is_taken_for_the_transfer(sheet):
    people = _people(sheet)
    accepted = _accepted(sheet)
    expected = [row["name"] for row in _in_no_part(sheet) if not people[row["owner"]].get("rides")
                and cast.LESSONS_WORD not in (row.get("discipline") or "").lower()
                and not (people[row["owner"]]["role"] == "horse_owner" and people[row["owner"]].get("signs_in")
                         and sum(horse["owner"] == row["owner"] for horse in sheet["horses"]) == 1)]
    assert accepted and accepted == expected
    for name in accepted:
        trial = copy.deepcopy(sheet)
        trial["parts"][TRANSFER] = name
        assert cast.build(trial).part_horse(TRANSFER).name == name


def test_the_transfer_horse_may_not_be_a_horse_the_file_calls_a_lesson_horse(sheet):
    """The barn's lesson programme uses a horse the file calls a lesson horse (its discipline names lessons),
    whichever horses the seed's own lessons take: the fixture's own, and an accepted horse made one."""
    line = (f"parts.{TRANSFER} names a horse the file calls a lesson horse: the lesson programme at the first barn "
            f"uses it")
    own = [row for row in _in_no_part(sheet) if cast.LESSONS_WORD in (row.get("discipline") or "").lower()]
    assert own, "the fixture calls a horse in no part a lesson horse"
    for row in own:
        trial = copy.deepcopy(sheet)
        trial["parts"][TRANSFER] = row["name"]
        assert line in cast.check(trial)
    name = _accepted(sheet)[0]
    next(row for row in sheet["horses"] if row["name"] == name)["discipline"] = "Lesson horse, a schoolmaster"
    sheet["parts"][TRANSFER] = name
    with pytest.raises(cast.CastError) as stopped:
        cast.build(sheet)
    assert stopped.value.problems == [line]


def test_every_owner_who_signs_in_keeps_a_full_feed_at_the_first_barn_whichever_horse_moves(sheet):
    """Row 2: an owner's feed counts the updates of their horses at the first barn. The horse that moves leaves its
    updates behind it, so the owner's other horses carry the minimum (``updates.how_many``)."""
    for index, row in enumerate(sheet["horses"]):
        if row["name"] not in _accepted(sheet):
            continue
        trial = copy.deepcopy(sheet)
        trial["parts"][TRANSFER] = row["name"]
        loaded = cast.build(trial)
        lead = loaded.arriving(cast.CREATES_FIRST_BARN)[0].key
        moved = loaded.part_horse(TRANSFER)
        for person in loaded.sign_ins():
            staying = [horse for horse in loaded.horses_of(person.key) if horse != moved]
            if person.role == "horse_owner" and staying:
                assert sum(updates.how_many(loaded, horse, lead) for horse in staying) >= screens.FEED_MINIMUM, (
                    f"horses[{index}] moves")


def test_the_packs_that_leave_the_transfer_horse_out_are_never_built_without_the_transfer():
    """``updates`` and ``messages`` read the transfer part without asking for it, only to leave out the horse the
    second barn takes. That is right only where the transfer pack is built whenever they are: it has no switch, and
    needs nothing they do not."""
    from scripts.sample_barn.packs import messages, transfer

    assert transfer.SWITCHES == ()
    for pack in (updates, messages):
        assert set(transfer.NEEDS) <= set(pack.NEEDS), pack.NAME
        assert screens.TRANSFER_HORSE not in pack.PARTS, pack.NAME


def test_the_first_barns_outdoor_horses_are_looked_for_but_the_transferred_one(sheet):
    """Once its move is accepted, a horse that lives outdoors is the second barn's: the first barn's check of where
    its outdoor horses are shown (``screens.outdoor_problems``) does not look for it."""
    every = screens.outdoor_horses(cast.build(sheet))
    outdoor = [name for name in _accepted(sheet)
               if next(row for row in sheet["horses"] if row["name"] == name).get("lives_in", layout.STALL)
               != layout.STALL]
    assert every and outdoor, "the fixture has outdoor horses, one of which the transfer can take"
    sheet["parts"][TRANSFER] = outdoor[0]
    staying = screens.outdoor_horses(cast.build(sheet))
    assert [index for index, _ in staying] == [index for index, horse in every if horse.name != outdoor[0]]


class _Listing:
    """A signed-in person whose ``GET /horses`` lists ``rows``."""

    def __init__(self, rows):
        self.rows = rows

    def request(self, method, path, expect=()):
        assert (method, path) == ("GET", "/horses")
        return SimpleNamespace(status_code=200, json=lambda: self.rows)


def test_the_first_barns_read_of_the_horses_with_a_care_quirk_does_not_look_for_the_transferred_horse(sheet):
    """Once its move is accepted, the transferred horse is the second barn's, and the first barn lists it no more.
    Where it carries a care quirk, the first barn's read of the quirk horses' notes is made for the others."""
    quirky = next(name for name in _accepted(sheet)
                  if next(row for row in sheet["horses"] if row["name"] == name).get("care_quirk"))
    sheet["parts"][TRANSFER] = quirky
    loaded = cast.build(sheet)
    read = next(read for _, read in screens.row_reads([4]) if read.horses == screens.QUIRK_HORSES)
    staying = [{"id": f"id-{index}", "name": horse.name} for index, horse in enumerate(loaded.horses)
               if horse.name != quirky]
    ids, problem = screens._horse_ids(_Listing(staying), loaded, read)
    assert problem is None
    assert sorted(ids) == sorted(row["id"] for row in staying
                                 if next(horse for horse in loaded.horses if horse.name == row["name"]).care_quirk)
    with_it = staying + [{"id": "id-moved", "name": quirky}]
    assert "id-moved" not in screens._horse_ids(_Listing(with_it), loaded, read)[0]
