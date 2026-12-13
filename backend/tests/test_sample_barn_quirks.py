"""A horse's care quirk becomes one staff note in the cast's words, and never a second.

The pack's own steps, with a stand-in for the manager's session: nothing here touches the app or the database.
``test_sample_barn_care.py`` writes the notes through the app with the route mounted, and
``test_sample_barn_seed.py`` runs the seed with the route's setting off.

Horses are named by their place in the cast, never by name.
"""
from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import care_staff_notes
from scripts.sample_barn import cast, screens
from scripts.sample_barn.packs import all_packs, quirks, switches_off, to_build

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_barn_cast.json"
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
KEEPER = "user-of-the-manager"


class Keeper:
    """The manager's session: it lists a horse's notes and writes one, as the app's two routes do."""
    user_id = KEEPER

    def __init__(self) -> None:
        self.notes = {}
        self.read = []
        self.written = []

    def get(self, path):
        self.read.append(path)
        return {"items": list(self.notes.get(path, []))}

    def post(self, path, body):
        self.written.append((path, dict(body)))
        self.notes.setdefault(path, []).append({"text": body["text"], "written_by": {"user_id": self.user_id}})
        return {"replayed": False}


def _run(horses, keeper):
    made = {"keeper": "the manager", "horses": {horse.name: f"horse-{index}" for index, horse in enumerate(horses)}}
    said = []
    return SimpleNamespace(cast=SimpleNamespace(horses=tuple(horses)), made=made, notes=said, note=said.append,
                           driver=SimpleNamespace(as_=lambda key: keeper))


@pytest.fixture(scope="module")
def horses():
    built = cast.load(FIXTURE).horses
    assert [horse for horse in built if horse.care_quirk] and [horse for horse in built if not horse.care_quirk]
    return built


def _path(horses, horse):
    return f"/horses/horse-{horses.index(horse)}/staff-notes"


# ---- the setting and the app's own limits ------------------------------------------------------------------

def test_the_pack_names_the_apps_own_setting():
    assert quirks.SETTING == care_staff_notes.ENV
    assert [str(switch) for switch in quirks.SWITCHES] == [care_staff_notes.ENV]


@pytest.mark.parametrize("value", ["1", "true", "TRUE", " yes ", "on", "0", "false", "off", "no", "", None])
def test_the_pack_is_built_exactly_where_the_app_mounts_the_route(value):
    env = {} if value is None else {quirks.SETTING: value}
    assert (not switches_off(quirks, env)) is care_staff_notes.enabled(env)
    assert (quirks in to_build(env)) is care_staff_notes.enabled(env)


def test_the_longest_quirk_the_cast_takes_is_the_longest_note_the_app_takes():
    assert cast.LONGEST_CARE_QUIRK == care_staff_notes.MAX_TEXT


def test_the_request_id_is_one_the_app_takes_and_follows_the_horse_and_the_words():
    first = quirks.request_id("horse-1", "Words")
    assert care_staff_notes._REQUEST_ID.match(first)
    assert first == quirks.request_id("horse-1", "Words")
    assert len({first, quirks.request_id("horse-2", "Words"), quirks.request_id("horse-1", "Other words")}) == 3


def test_the_rest_of_the_barn_is_built_whether_or_not_the_quirks_are():
    """No other pack waits on this one."""
    assert all(quirks.NAME not in getattr(pack, "NEEDS", ()) for pack in all_packs())
    assert quirks.PARTS == ()


def test_the_note_is_read_on_the_ledgers_row_behind_the_same_setting():
    """Row 4 is the horse's ledger, where the app shows staff notes to the barn's staff. Its read is made for each
    horse with a quirk, and is listed as a gap where the setting is off."""
    assert quirks.ROWS == (4,)
    reads = [read for read in screens.screen(4).reads if read.path.endswith("/staff-notes")]
    assert len(reads) == 1 and reads[0].horses == screens.QUIRK_HORSES and reads[0].role == "barn_manager"
    assert [str(switch) for switch in reads[0].needs] == [quirks.SETTING]
    assert screens.needed_part(reads[0]) == "", "the horses with a quirk are not a part of the cast's story"
    assert len(screens.reads_off([("row 4", reads[0])], {})) == 1
    assert screens.reads_off([("row 4", reads[0])], {quirks.SETTING: "true"}) == []


# ---- one note, in the cast's words -------------------------------------------------------------------------

def test_each_quirk_is_written_once_on_its_own_horse_as_the_cast_words_it(horses):
    keeper = Keeper()
    run = _run(horses, keeper)
    quirks.build(run)
    carrying = [horse for horse in horses if horse.care_quirk]
    assert [(path, body["text"]) for path, body in keeper.written] == [
        (_path(horses, horse), horse.care_quirk) for horse in carrying]
    assert all(set(body) == {"request_id", "text"} for _, body in keeper.written)
    assert run.made["quirks"] == {"written": len(carrying), "kept": 0} and run.notes == []


def test_a_horse_without_a_quirk_is_neither_read_nor_written(horses):
    keeper = Keeper()
    quirks.build(_run(horses, keeper))
    plain = {_path(horses, horse) for horse in horses if not horse.care_quirk}
    assert not plain & set(keeper.read) and not plain & {path for path, _ in keeper.written}


def test_the_quirk_goes_to_the_staff_notes_route_and_nowhere_else(horses):
    keeper = Keeper()
    quirks.build(_run(horses, keeper))
    assert keeper.read and all(re.fullmatch(r"/horses/[^/]+/staff-notes", path) for path in keeper.read)
    assert all(re.fullmatch(r"/horses/[^/]+/staff-notes", path) for path, _ in keeper.written)


def test_a_second_build_finds_the_seeds_own_note_and_adds_none(horses):
    keeper = Keeper()
    quirks.build(_run(horses, keeper))
    first = list(keeper.written)
    again = _run(horses, keeper)
    quirks.build(again)
    assert keeper.written == first
    assert again.made["quirks"] == {"written": 0, "kept": len(first)}


def test_the_seeds_own_note_is_known_by_its_words_and_its_author(horses):
    """The same words by another person, or other words by the manager, are not the seed's note."""
    carrying = [horse for horse in horses if horse.care_quirk]
    keeper = Keeper()
    keeper.notes[_path(horses, carrying[0])] = [{"text": carrying[0].care_quirk, "written_by": {"user_id": "a groom"}}]
    keeper.notes[_path(horses, carrying[1])] = [{"text": "Other words", "written_by": {"user_id": KEEPER}}]
    run = _run(horses, keeper)
    quirks.build(run)
    assert run.made["quirks"]["written"] == len(carrying) and run.made["quirks"]["kept"] == 0


def test_a_quirk_longer_than_a_note_holds_stops_the_run_before_any_write_and_is_not_echoed():
    """The app would refuse the note part way through a run, and the row-4 read would then look for a note that
    is not there. So the cast's check refuses it first, at its place, and does not print it."""
    sheet = json.loads(FIXTURE.read_text(encoding="utf-8"))
    index = next(index for index, row in enumerate(sheet["horses"]) if row.get("care_quirk"))
    marker = "quirk-words-never-printed "
    long = marker + "a" * (cast.LONGEST_CARE_QUIRK + 1 - len(marker))
    assert len(long) == cast.LONGEST_CARE_QUIRK + 1, "one character more than a note holds"
    sheet["horses"][index]["care_quirk"] = long
    problems = cast.check(sheet)
    assert problems == [f"horses[{index}].care_quirk is longer than the {cast.LONGEST_CARE_QUIRK} characters a "
                        f"staff note holds"]
    assert not any("never-printed" in problem for problem in problems)


def test_a_quirk_of_the_longest_length_passes_the_check_with_the_spaces_around_it_taken_off():
    sheet = json.loads(FIXTURE.read_text(encoding="utf-8"))
    index = next(index for index, row in enumerate(sheet["horses"]) if row.get("care_quirk"))
    sheet["horses"][index]["care_quirk"] = "  " + "a" * cast.LONGEST_CARE_QUIRK + "\n"
    assert cast.check(sheet) == []
    assert cast.build(sheet).horses[index].care_quirk == "a" * cast.LONGEST_CARE_QUIRK


def test_a_quirk_of_exactly_the_longest_length_is_written_whole(horses):
    index = next(index for index, horse in enumerate(horses) if horse.care_quirk)
    longest = "a" * cast.LONGEST_CARE_QUIRK
    changed = list(horses)
    changed[index] = dataclasses.replace(horses[index], care_quirk=longest)
    keeper = Keeper()
    run = _run(changed, keeper)
    quirks.build(run)
    assert longest in [body["text"] for _, body in keeper.written] and run.notes == []


# ---- with the route not mounted ----------------------------------------------------------------------------

def test_with_the_setting_off_the_run_says_how_many_quirks_were_not_recorded(horses):
    loaded = SimpleNamespace(horses=horses)
    carrying = [horse for horse in horses if horse.care_quirk]
    lines = quirks.not_built(loaded)
    assert lines == [f"Care quirks not recorded: staff notes are off on this target ({quirks.SETTING}): "
                     f"{len(carrying)} of {len(horses)} horses carry one."]
    for horse in horses:
        assert horse.name not in lines[0] and (horse.care_quirk or "\0") not in lines[0]


def test_a_cast_with_no_quirk_has_nothing_to_say(horses):
    plain = SimpleNamespace(horses=tuple(horse for horse in horses if not horse.care_quirk))
    assert quirks.not_built(plain) == []
    keeper = Keeper()
    run = _run(plain.horses, keeper)
    quirks.build(run)
    assert keeper.read == [] and keeper.written == [] and run.notes == []


# ---- the app allows no reader of its staff notes but its own routes ----------------------------------------

def test_the_seed_names_the_apps_store_of_staff_notes_nowhere():
    """The app's own guard (``test_care_staff_notes.py``) scans the backend for the store's name and its module's.
    The seed reaches staff notes through the two routes only, so neither name is in it, nor anywhere else under
    the scripts folder, which the guard scans as a whole."""
    pattern = re.compile(rb"horse_staff_notes|care_staff_notes")
    # Every file, whatever it holds, but the interpreter's own compiled copies.
    scanned = sorted(path for path in SCRIPTS.rglob("*") if path.is_file() and "__pycache__" not in path.parts)
    assert SCRIPTS / "seed_sample_barn.py" in scanned and SCRIPTS / "sample_barn" / "packs" / "quirks.py" in scanned
    assert any(path.suffix != ".py" for path in scanned), "files that are not Python are scanned too"
    found = [str(path.relative_to(SCRIPTS)) for path in scanned if pattern.search(path.read_bytes())]
    assert found == []
