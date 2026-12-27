"""What the packs and the screen checks work out for themselves, before the app is asked anything.

Nothing here writes to a database. Where a check talks to the app it is handed a stand-in that answers from a
table, so each case is one answer and what the check makes of it. Expectations about people and horses are read
from the cast fixture; no person, horse or barn is named in a test id.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import uuid
from pathlib import Path

import pytest

from scripts.sample_barn import cast as casting
from scripts.sample_barn import clock, layout, screens
from scripts.sample_barn.packs import Switch, all_packs, herd, lessons, outdoors, people, show, updates

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_barn_cast.json"

ANCHORS = {
    "month-end": dt.date(2027, 1, 31),
    "leap-day": dt.date(2028, 2, 29),
    "clocks-go-forward": dt.date(2027, 3, 14),
    "clocks-go-back": dt.date(2027, 11, 7),
}


@pytest.fixture
def sheet():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def cast(sheet):
    return casting.build(sheet)


# ---- the packs, as a list --------------------------------------------------------------------------------

def test_every_pack_says_what_a_pack_must_say():
    names = []
    for pack in all_packs():
        assert isinstance(pack.NAME, str) and pack.NAME not in names
        assert pack.ROWS and all(screens.screen(row).row == row for row in pack.ROWS)
        assert all(isinstance(switch, Switch) for switch in pack.SWITCHES)
        assert all(isinstance(line, str) and line for line in pack.PRODUCTION_BRANCHES)
        assert all(part in casting.PARTS for part in pack.PARTS), "a pack needs only parts of the table"
        assert set(getattr(pack, "NEEDS", ())) <= set(names), "a pack needs only packs built before it"
        assert callable(pack.build)
        names.append(pack.NAME)


def test_the_pack_that_places_outdoor_horses_names_its_switch_and_what_it_needs():
    assert [str(switch) for switch in outdoors.SWITCHES] == ["FACILITY_FEATURES=locations"]
    assert {"places", "herd"} <= set(outdoors.NEEDS)


# ---- the building's outdoor places -----------------------------------------------------------------------

def test_the_outdoor_places_are_apart_from_the_turnout_paddocks():
    names = [place.name for place in layout.OUTDOOR_PLACES]
    assert len(set(names)) == len(names) and not set(names) & set(layout.PADDOCKS)
    assert {place.kind for place in layout.OUTDOOR_PLACES} == {layout.PASTURE, layout.DRY_LOT}
    for place in layout.OUTDOOR_PLACES:
        assert layout.outdoor_kind(place.name) == place.kind
    assert layout.outdoor_kind(layout.PADDOCKS[0]) is None and layout.outdoor_kind(None) is None
    assert layout.LIVES_IN == (layout.STALL, layout.PASTURE, layout.DRY_LOT)


def test_the_app_has_a_pasture_and_no_dry_lot_so_the_dry_lot_is_a_paddock():
    """The one mapping from the building's kinds to the app's. If the app gains a dry lot this fails, and the
    mapping and the gap list change together."""
    from core import facility_locations

    assert set(layout.OUTDOOR_APP_KIND) == {layout.PASTURE, layout.DRY_LOT}
    assert set(layout.OUTDOOR_APP_KIND.values()) <= set(facility_locations.KINDS)
    assert layout.OUTDOOR_APP_KIND[layout.PASTURE] == "pasture"
    assert not [kind for kind in facility_locations.KINDS if "dry" in kind or "lot" in kind]
    assert layout.OUTDOOR_APP_KIND[layout.DRY_LOT] == "paddock"


# ---- who goes out together -------------------------------------------------------------------------------

def test_only_horses_that_live_in_a_stall_are_dealt_into_turnout_groups(cast):
    """The horses the cast says nothing about are dealt across the turnout paddocks. A horse that carries a
    turnout of its own is not dealt, and neither is a horse that lives outdoors."""
    groups = herd.turnout_groups(cast.horses)
    out_together = [name for names in groups.values() for name in names]
    assert sorted(out_together) == sorted(horse.name for horse in cast.stalled() if horse.turnout is None)
    assert not set(out_together) & {horse.name for horse in cast.outdoors()}
    assert set(groups) <= set(layout.PADDOCKS) and all(groups.values())


def test_a_horse_with_a_turnout_of_its_own_goes_out_with_the_horses_it_names(cast):
    """The cast's own groups replace the filler for those horses: the group is the horse and the horses it
    names, at the outdoor place it names, by day or by night."""
    groups = herd.own_groups(cast.horses)
    carrying = [horse for horse in cast.horses if horse.turnout is not None]
    assert carrying and sorted(name for group in groups for name in group.names) == sorted(h.name for h in carrying)
    for horse in carrying:
        group = next(group for group in groups if horse.name in group.names)
        assert set(group.names) == {horse.name, *horse.turnout.companions}
        assert (group.place, group.when) == (horse.turnout.place, horse.turnout.when)
        assert layout.outdoor_kind(group.place) is not None and group.place not in layout.PADDOCKS
    # One group for each set of horses the file puts together, at each place and time of day.
    assert sorted((group.names, group.place, group.when) for group in groups) == sorted({
        (tuple(h.name for h in cast.horses if h.name in {horse.name, *horse.turnout.companions}),
         horse.turnout.place, horse.turnout.when) for horse in carrying})
    labels = [group.label for group in groups]
    assert len(set(labels)) == len(labels)
    assert not set(labels) & {herd.group_name(paddock) for paddock in layout.PADDOCKS}


def test_every_stalled_horse_is_in_exactly_one_turnout_group(cast):
    dealt = [name for names in herd.turnout_groups(cast.horses).values() for name in names]
    given = [name for group in herd.own_groups(cast.horses) for name in group.names]
    assert sorted(dealt + given) == sorted(horse.name for horse in cast.stalled())


def test_two_groups_at_one_place_and_time_of_day_are_told_apart(sheet):
    carrying = [row for row in sheet["horses"] if "turnout" in row]
    solo = next(row for row in carrying if not row["turnout"]["with"])
    pair = next(row for row in carrying if row["turnout"]["with"] and row["turnout"]["when"] == solo["turnout"]["when"])
    solo["turnout"]["place"] = pair["turnout"]["place"]
    groups = [group for group in herd.own_groups(casting.build(sheet).horses)
              if (group.place, group.when) == (pair["turnout"]["place"], pair["turnout"]["when"])]
    assert len(groups) == 2 and groups[0].label != groups[1].label


def test_night_turnout_goes_out_after_the_evening_feed_and_comes_in_before_the_morning_one():
    from core import feed_schedule
    from routes import horses as horse_routes

    assert set(herd.HOURS) == set(horse_routes.TURNOUT_SCHEDULES) == set(casting.TURNOUT_WHEN)
    out, back = herd.HOURS["night"]
    assert out > feed_schedule.meal_time("evening") and back < feed_schedule.meal_time("morning")
    out, back = herd.HOURS["day"]
    assert feed_schedule.meal_time("morning") < out < back <= feed_schedule.meal_time("evening")


# ---- age and height, and what a horse is fed -------------------------------------------------------------

def test_a_horses_age_and_height_go_to_the_horse_route_as_the_file_gives_them(cast, sheet):
    """One function says how: whole years to ``age``, and the hands notation's own number to ``height_hands``,
    which the horse's profile prints followed by "hh"."""
    from routes.horses import HorseIn

    for horse, row in zip(cast.horses, sheet["horses"]):
        sent = herd.measures(horse)
        assert sent == {"age": row["age"], "height_hands": row["height_hh"]}
        taken = HorseIn(name="a horse", **sent)
        assert (taken.age, taken.height_hands) == (row["age"], row["height_hh"])


def test_a_horse_with_a_feed_of_its_own_gets_templates_in_the_files_words(cast):
    """Every text of the file's ``feed`` is held by a field of the app's feed template, and the app reads the
    ration out as written."""
    from core import feed_schedule
    from routes.onboarding import FeedTemplateIn

    fed = [horse for horse in cast.horses if horse.feed is not None]
    assert fed
    for horse in fed:
        templates = herd.own_templates(horse.feed)
        assert sorted(templates) == sorted(herd.MEALS)
        for meal, template in templates.items():
            assert set(template) <= set(FeedTemplateIn.model_fields)
            taken = FeedTemplateIn(**template)
            assert (taken.meal, taken.hay_type, taken.grain_type) == (meal, horse.feed.hay, getattr(horse.feed, meal))
            read_out = feed_schedule.ration_text(taken.model_dump())
            for text in (horse.feed.hay, getattr(horse.feed, meal), *horse.feed.supplements):
                assert text in read_out
        plan = herd.own_feed_plan_text(horse.feed)
        for text in (horse.feed.hay, horse.feed.morning, horse.feed.evening, *horse.feed.supplements):
            assert text in plan
        # No stop the line adds lands after one the text has: two stops together are one too many (an ellipsis
        # is three, and the text's own), and four are an ellipsis with a stop added.
        assert not re.search(r"(?<!\.)\.\.(?!\.)|\.{4}|\. \.", plan)


def test_a_horse_without_a_feed_of_its_own_is_on_the_ration_its_place_in_the_file_lands_on(cast):
    """The rations are dealt in turn down the file, so a horse's ration does not change when another horse
    gains or loses a feed of its own, and the rations read differently from each other."""
    plain = [horse for horse in cast.horses if horse.feed is None]
    assert plain
    in_turn = [herd.ration_index(cast.horses, horse.name) for horse in cast.horses]
    assert in_turn == [place % len(herd.RATIONS) for place in range(len(cast.horses))]
    plans = [herd.feed_plan_text(ration) for ration in herd.RATIONS]
    assert len(set(plans)) == len(plans)
    assert {in_turn[cast.horses.index(horse)] for horse in plain} == set(range(len(herd.RATIONS))), (
        "the fixture has a horse on each of the barn's rations")


@pytest.mark.parametrize("ending", [".", "?", "!", "...", "\u2026", '."', "!\u201d"],
                         ids=["a stop", "a question", "an exclamation", "three stops", "an ellipsis",
                              "a stop in quotes", "an exclamation in curly quotes"])
def test_a_feed_text_that_ends_its_own_sentence_is_left_as_written(cast, ending):
    """The words are the file's. A full stop is added only where a text does not end a sentence itself."""
    import dataclasses

    horse = next(horse for horse in cast.horses if horse.feed is not None)
    feed = dataclasses.replace(horse.feed, hay=f"{horse.feed.hay}{ending}", morning=f"{horse.feed.morning}{ending}")
    plan = herd.own_feed_plan_text(feed)
    assert f"{feed.hay} Morning: {feed.morning} Evening: {horse.feed.evening}." in plan
    assert f"{ending}." not in plan
    assert herd.own_feed_plan_text(dataclasses.replace(horse.feed, hay=f"{horse.feed.hay} (soaked)")).startswith(
        f"{horse.feed.hay} (soaked). Morning:"), "a bracket that closes no sentence gets its full stop"
    plain = herd.own_feed_plan_text(horse.feed)
    assert plain.startswith(f"{horse.feed.hay}. Morning: {horse.feed.morning}. Evening: {horse.feed.evening}.")


def test_a_stop_inside_brackets_ends_the_text_only_where_the_brackets_hold_all_of_it(cast):
    """"(Soaked overnight.)" is a sentence in brackets and is left as written. "Hay (approx.)" is a sentence that
    ends in a bracket: the stop inside belongs to the bracket, and the sentence gets its own."""
    import dataclasses

    horse = next(horse for horse in cast.horses if horse.feed is not None)
    feed = horse.feed
    whole = herd.own_feed_plan_text(dataclasses.replace(feed, hay=f"({feed.hay}.)", morning=f"[{feed.morning}.]"))
    assert whole.startswith(f"({feed.hay}.) Morning: [{feed.morning}.] Evening: {feed.evening}.")
    for aside in (" (approx.)", " (or haylage?)", " [etc.]"):
        plan = herd.own_feed_plan_text(dataclasses.replace(feed, hay=feed.hay + aside, morning=feed.morning + aside))
        assert plan.startswith(f"{feed.hay}{aside}. Morning: {feed.morning}{aside}. Evening:"), aside


def test_a_cast_with_nobody_in_a_stall_has_no_turnout_group(cast):
    assert herd.turnout_groups(cast.outdoors()) == {}


# ---- where an outdoor horse is placed, and for how long --------------------------------------------------

@pytest.mark.parametrize("name", sorted(ANCHORS))
def test_an_outdoor_placement_runs_from_the_start_of_the_history_to_a_year_past_the_anchor(name):
    anchor = clock.Anchor(ANCHORS[name])
    start, end = (dt.datetime.fromisoformat(text) for text in outdoors.interval(anchor))
    assert start.utcoffset() is not None and end.utcoffset() is not None, "the app takes a dated interval with an offset"
    assert end > start
    local_start, local_end = start.astimezone(clock.BARN_ZONE), end.astimezone(clock.BARN_ZONE)
    assert (local_start.date(), local_start.hour, local_start.minute) == (anchor.history_start(), 0, 0)
    assert (local_end.date(), local_end.hour, local_end.minute) == (anchor.day(outdoors.PLACED_UNTIL_DAYS), 0, 0)
    assert start < anchor.at(0) < end, "the horse is placed on the anchor's day"


# ---- whose country and state a person gives --------------------------------------------------------------

def test_a_person_gives_the_first_barns_country_and_state_and_the_second_barns_creator_the_seconds(cast):
    seconds = cast.arriving(casting.CREATES_SECOND_BARN)
    assert seconds
    for person in cast.people:
        if person in seconds:
            assert people.where(cast, person) == (cast.second_country, cast.second_state)
        else:
            assert people.where(cast, person) == (cast.country, cast.state)


# ---- a read behind a switch that is off ------------------------------------------------------------------

class _Untouched:
    """A driver that must not be used."""

    def __getattr__(self, name):
        raise AssertionError(f"the driver was used ({name})")


class _Answer:
    def __init__(self, status_code, body=None):
        self.status_code, self._body = status_code, body

    def json(self):
        return self._body


class _Session:
    """Answers GETs from a table of path -> (status, body), and remembers what was asked."""

    def __init__(self, table):
        self.table, self.asked = table, []

    def request(self, method, path, expect=()):
        assert method == "GET"
        self.asked.append(path)
        status, body = self.table.get(path, (404, None))
        return _Answer(status, body)


class _Driver:
    def __init__(self, session):
        self.session, self.signed = session, []

    def signed_in(self, key):
        return key in self.signed

    def sign_in(self, key, email, password):
        self.signed.append(key)
        return self.session

    def as_(self, key):
        return self.session


class _Keeper:
    """The manager's session for the updates pack: answers the publication preview with ``shown``, and remembers each
    call it is sent."""

    def __init__(self, shown):
        self.shown, self.calls = shown, []

    def get(self, path, **kwargs):
        self.calls.append(("GET", path, None))
        return self.shown

    def post(self, path, body=None, **kwargs):
        self.calls.append(("POST", path, body))
        return {"id": path.split("/")[2], "status": "published"}


def test_an_update_is_published_with_what_the_publishing_screen_sends_back():
    """#1888 (the lead's comment 7687755364): the publish carries what the app's publishing screen sends back
    (components/OwnerUpdatePublication.jsx): the version and the words the update was written with, the readers its
    publication preview shows, and a request id of the update's own, the same each time it is sent."""
    written = {"id": "update-one", "updated_at": "2028-02-29T09:00:00+00:00", "body": "The words the barn wrote."}
    keeper = _Keeper({"update_id": "update-one", "body": written["body"], "reviewed_version": written["updated_at"],
                      "audience_user_ids": ["owner-b", "owner-a"], "audience": []})
    updates.publish(keeper, written)
    updates.publish(keeper, written)
    first, again = keeper.calls[:2], keeper.calls[2:]
    assert first == [("GET", "/owner-updates/update-one/publication-preview", None),
                     ("POST", "/owner-updates/update-one/publish", {
                         "request_id": updates.publish_request_id("update-one"),
                         "reviewed_version": "2028-02-29T09:00:00+00:00", "body": "The words the barn wrote.",
                         "audience_user_ids": ["owner-b", "owner-a"]})]
    assert again == first, "the same update is published again with the same request"
    assert updates.publish_request_id("update-one") != updates.publish_request_id("update-two")


def test_a_publish_request_id_is_one_the_app_accepts_for_every_update_id_it_makes():
    """The app's ids are uuid4 text (core.helpers.new_id); a publish's request id must be 6 to 128 letters, digits,
    hyphens or underscores (core/communication_commands.request_key)."""
    for _ in range(50):
        assert re.fullmatch(r"[A-Za-z0-9_-]{6,128}", updates.publish_request_id(str(uuid.uuid4())))


ON = {"FACILITY_FEATURES": "locations"}
OFF = {"FACILITY_FEATURES": "maintenance"}


def test_the_facility_maps_reads_name_the_switch_they_sit_behind():
    reads = screens.row_reads([12])
    assert reads and all(read.needs == (screens.LOCATIONS_SWITCH,) for _, read in reads)
    assert screens.reads_off(reads, ON) == []
    listed = screens.reads_off(reads, OFF)
    assert len(listed) == len(reads)
    for line, (label, read) in zip(listed, reads):
        assert line.startswith(f"{label}: {read.role} GET {read.path}") and "FACILITY_FEATURES=locations" in line
    assert screens.reads_off(screens.row_reads([1]), {}) == [], "a read behind no switch is never off"


def test_a_read_behind_a_switch_that_is_off_is_not_made(cast):
    assert screens.problems(_Untouched(), cast, lambda key: "unused", screens.row_reads([12]), OFF) == []


def test_a_read_behind_a_switch_that_is_on_is_made_and_checked(cast):
    reads = screens.row_reads([12])
    held = _Session({"/facility-locations": (200, [{"id": "a"}]),
                     "/barn-location-share": (200, {"planned_occupancy": {"places": [{"id": "a"}]}})})
    assert screens.problems(_Driver(held), cast, lambda key: "unused", reads, ON) == []
    empty = _Session({"/facility-locations": (200, []), "/barn-location-share": (500, None)})
    found = screens.problems(_Driver(empty), cast, lambda key: "unused", reads, ON)
    assert found == ["row 12: barn_manager GET /facility-locations: the answer is empty",
                     "row 12: barn_manager GET /barn-location-share answered 500"]


# ---- where the horses that live outdoors are shown -------------------------------------------------------

def _board(cast, *, stall_for=None, leave_out=None, state_of=None):
    """The horse list and the location board as the app would answer for this cast."""
    ids = {horse.name: f"id-{index}" for index, horse in enumerate(cast.horses)}
    places = {place.name: f"loc-{index}" for index, place in enumerate(layout.OUTDOOR_PLACES)}
    horses = [{"id": ids[horse.name], "name": horse.name,
               "stall": "A1" if horse.name == stall_for else horse.stall} for horse in cast.horses]
    placements = [{"horse_id": ids[horse.name], "location_id": places[horse.place],
                   "state": (state_of or {}).get(horse.name, "approved")}
                  for horse in cast.outdoors() if horse.name != leave_out]
    board = {"planned_occupancy": {"places": [{"id": value, "name": key} for key, value in places.items()],
                                   "placements": placements}}
    return {"/horses": (200, horses), "/barn-location-share": (200, board)}


def test_outdoor_horses_shown_with_no_stall_and_placed_where_the_cast_says_are_in_order(cast):
    assert cast.outdoors(), "the fixture has horses that live outdoors"
    session = _Session(_board(cast))
    assert screens.outdoor_problems(_Driver(session), cast, lambda key: "unused", ON) == []
    assert session.asked == ["/horses", "/barn-location-share"]


def test_with_the_switch_off_the_location_board_is_not_asked(cast):
    session = _Session(_board(cast))
    assert screens.outdoor_problems(_Driver(session), cast, lambda key: "unused", OFF) == []
    assert session.asked == ["/horses"]


def test_a_cast_with_no_outdoor_horse_asks_nothing(cast):
    import dataclasses
    indoors = dataclasses.replace(cast, horses=tuple(cast.stalled()))
    assert screens.outdoor_problems(_Untouched(), indoors, lambda key: "unused", ON) == []


def test_each_way_an_outdoor_horse_can_be_shown_wrongly_is_a_problem_that_names_no_horse(cast):
    first = cast.outdoors()[0]
    index = cast.horses.index(first)
    cases = {
        "in a stall": (_board(cast, stall_for=first.name),
                       f"outdoors: barn_manager GET /horses: horses[{index}] lives outdoors and is shown in a stall"),
        "not placed": (_board(cast, leave_out=first.name),
                       f"outdoors: barn_manager GET /barn-location-share: horses[{index}] is not shown at {first.place}"),
        "waiting": (_board(cast, state_of={first.name: "pending"}),
                    f"outdoors: barn_manager GET /barn-location-share: the placement of horses[{index}] at "
                    f"{first.place} is pending"),
    }
    for table, expected in cases.values():
        found = screens.outdoor_problems(_Driver(_Session(table)), cast, lambda key: "unused", ON)
        assert found == [expected]
        assert not [horse.name for horse in cast.horses if horse.name in " ".join(found)]

    refused = _board(cast)
    refused["/barn-location-share"] = (403, None)
    assert screens.outdoor_problems(_Driver(_Session(refused)), cast, lambda key: "unused", ON) == [
        "outdoors: barn_manager GET /barn-location-share answered 403"]


# ---- today's board: the seeded jobs are looked for among everything due --------------------------------------

def _board_reads():
    return [read for read in screens.screen(3).reads if read.path == "/tasks/today"]


def _job(**fields):
    return {"category": screens.JOB_CATEGORY, "status": "due", "priority": "standard", **fields}


def _feed(count):
    return [{"category": "feeding", "status": "overdue", "priority": "critical"} for _ in range(count)]


def test_the_board_is_read_by_the_barns_manager_and_its_staff_for_the_seeded_jobs():
    reads = _board_reads()
    assert sorted(read.role for read in reads) == ["barn_manager", "barn_staff"]
    assert all(read.matching and read.at_today for read in reads)


def test_a_board_with_the_two_overdue_jobs_and_the_urgent_one_among_feed_tasks_is_whole():
    due = _feed(6) + [_job(status="overdue") for _ in range(screens.OVERDUE_JOBS)] + [_job(priority="critical")]
    for read in _board_reads():
        assert screens.answer_problems({"groups": {"due_now": due}}, read, "here") == []


@pytest.mark.parametrize("lacking", ["an overdue job", "the urgent job"])
def test_feed_tasks_do_not_stand_in_for_a_seeded_job(lacking):
    overdue = [_job(status="overdue") for _ in range(screens.OVERDUE_JOBS - (lacking == "an overdue job"))]
    urgent = [] if lacking == "the urgent job" else [_job(priority="critical")]
    due = _feed(screens.PENDING_MINIMUM * 4) + overdue + urgent
    for read in _board_reads():
        found = screens.answer_problems({"groups": {"due_now": due}}, read, "here")
        assert len(found) == 1 and found[0].startswith("here: groups.due_now holds fewer than")


# ---- the lesson rows' reads, where the cast or a switch does not let a piece be built ------------------------------

TRAINING = {"TRAINING_FEATURES": ",".join(sorted({switch.feature for pack in all_packs() for switch in pack.SWITCHES
                                                  if switch.setting == "TRAINING_FEATURES"}))}
#: What each row-5 read depends on that the training packs build.
TRAINERS_WORK = (screens.LESSONS_GIVEN, screens.GROUP_OPENING, screens.GROUP_DATE, screens.SHOW_EVENT,
                 screens.SHOW_FULL)


def test_every_row_5_read_depends_on_a_piece_the_training_packs_build():
    assert all(read.built in TRAINERS_WORK for read in screens.screen(5).reads)


def test_with_the_trainer_left_out_no_row_5_read_is_made_and_each_is_named_once(sheet):
    sheet["parts"][casting.LESSON_TRAINER] = None
    loaded = casting.build(sheet)
    reads = screens.row_reads([5])
    assert screens.problems(_Untouched(), loaded, lambda key: "unused", reads, TRAINING) == []
    left = screens.reads_left_out(reads, loaded)
    not_built = screens.reads_not_built(reads, loaded)
    assert len(left) + len(not_built) == len(reads)
    assert all(line.endswith("not built: " + lessons.why_none(loaded)) for line in not_built)


def test_with_no_rider_who_has_lessons_the_reads_of_lessons_are_not_built(sheet):
    for row in sheet["people"]:
        if row.get("rides"):
            row["rides"] = False
            row.pop("age", None)
    loaded = casting.build(sheet)
    assert lessons.why_none(loaded) == "the cast has no rider who has lessons"
    reads = [(label, read) for label, read in screens.row_reads([5]) if read.built == screens.LESSONS_GIVEN]
    assert reads and len(screens.reads_not_built(reads, loaded)) == len(reads)
    assert screens.problems(_Untouched(), loaded, lambda key: "unused", reads, TRAINING) == []


def test_a_cast_where_no_owner_who_signs_in_has_a_horse_is_a_problem_the_check_names(sheet):
    """The owner's home, row 2's feed and row 4's summary and passport are read as an owner with a horse. A cast
    that gives none of the owners who sign in a horse cannot show them, and the check says so for each read."""
    signing = {row["key"] for row in sheet["people"] if row["role"] == "horse_owner" and row.get("signs_in")}
    keeper = next(row["key"] for row in sheet["people"] if row["role"] == "horse_owner" and not row.get("signs_in"))
    for horse in sheet["horses"]:
        if horse["owner"] in signing:
            horse["owner"] = keeper
    loaded = casting.build(sheet)
    reads = [(label, read) for label, read in screens.home_reads(loaded) + screens.row_reads(screens.supplied_rows())
             if read.people == screens.WITH_A_HORSE]
    assert {read.path for _, read in reads} >= {"/owner/horses", "/owner-updates"}
    assert all(screens.readers(loaded, read) == [] for _, read in reads)
    found = screens.problems(_Untouched(), loaded, lambda key: "unused", reads)
    assert found == [f"{label}: the cast has nobody who signs in as horse_owner {screens.WITH_A_HORSE}"
                     for label, _ in reads]


def test_the_group_openings_read_sits_behind_the_group_lessons_switch(cast):
    reads = [(label, read) for label, read in screens.row_reads([5]) if read.built == screens.GROUP_OPENING]
    assert len(reads) == 1 and screens.GROUP_SWITCH in reads[0][1].needs
    assert len(screens.reads_off(reads, {"TRAINING_FEATURES": screens.LESSONS_SWITCH.feature})) == 1
    assert screens.reads_off(reads, TRAINING) == []


def test_one_trip_carries_every_horse_the_show_enters():
    """The show takes one entry more than a trip carries, and the copy of the trip's limit is the app's own."""
    from core.training_event_logistics import MAX_LOAD

    assert show.MOST_ON_A_TRIP == MAX_LOAD and show.MOST_ENTRIES == show.MOST_ON_A_TRIP + 1
    rider = type("Rider", (), {"role": "horse_owner", "key": "rider"})()
    many = [f"horse {number}" for number in range(show.MOST_ENTRIES + 3)]
    stand_in = type("Cast", (), {"riders": lambda self: [rider], "horses_of": lambda self, key: list(many)})()
    assert len(show.all_pairs(stand_in)) == len(many)
    assert [horse for _, horse in show.pairs(stand_in)] == many[:show.MOST_ENTRIES]
