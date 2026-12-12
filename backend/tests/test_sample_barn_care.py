"""The care history, today's board, the owner update feed and the sale, seeded whole and read back.

Two seed runs against the app's test database, both anchored on a pinned leap day with every switch on:

1. the fixture as it is: every part is played;
2. the same cast with every part given the value null: each piece is left out on purpose.

What the first run stored is read back before the second replaces it. The reads that follow the app's own clock
(today's board, row 3) are not made here, because the anchor is pinned on another day; the script's own test seeds
for today and makes them.

People and horses are named by role or by their place in the cast, never by name.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.sample_barn import cast as casting
from scripts.sample_barn import clock, locks, screens, settings, tags, teardown
from scripts.sample_barn import run as running
from scripts.sample_barn.driver import Driver
from scripts.sample_barn.packs import all_packs, herd, history, sale, today, updates

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_barn_cast.json"
PASSWORD = "not-a-real-password-" + uuid.uuid4().hex[:6]
LEAP_DAY = dt.date(2028, 2, 29)
SWITCHES = {"FACILITY_FEATURES": "locations", "HLC_FEATURES": "passport_projection"}
ROWS = [2, 4]                                  # row 3 follows the app's clock: see the module's words
MOVES = "horse_move_requests"                  # where the app keeps a horse's move (core/horse_moves)


def _emptied(database) -> None:
    """The app's database with no row in it, the way the suite's own ``isolated_app_database`` leaves it. The
    session's app keeps its background jobs running, and they act on whatever rows earlier tests left behind. A
    comparison of every collection needs a database nobody else has work in.

    Only on this machine: the seed's own two locks must pass for the database, and it must not be the one remote
    database they let the seed write to."""
    env = {**os.environ, "DB_NAME": database.name, locks.SECOND_SETTING: database.name}
    assert locks.refusal(env) is None and database.name != locks.STAGING_DATABASE, (
        "this module empties the app's database, so it runs only against a MongoDB on this machine")
    for name in database.list_collection_names():
        if not name.startswith("system."):
            database[name].delete_many({})


def _tagged(database, collection, **where):
    return list(database[collection].find({**tags.TAG_FILTER, **where}, {"_id": 0}))


def _turnout(hands, cast):
    """The turnout board's rows, as the barn's manager reads them."""
    manager = next(person for person in cast.sign_ins() if person.role == "barn_manager")
    return [row["data"] for row in hands.as_(manager.key).get("/feature-modules/pasture-schedule")["records"]]


def _reads(client, cast, env, database):
    """What the reads behind this change's rows lack, as each sample person. Sign-ins store tagged rows."""
    hands = Driver(client, cast.private_words())
    with tags.tagging(database.name):
        found = screens.problems(hands, cast, lambda key: PASSWORD, screens.row_reads(ROWS), env, today=False)
    return hands, found


@pytest.fixture(scope="module")
def seeded(app_client, mongo_client):
    from core.db import db as app_db

    database = mongo_client[app_db.name]
    sheet = json.loads(FIXTURE.read_text(encoding="utf-8"))
    bare = copy.deepcopy(sheet)
    bare["parts"] = {part: None for part in casting.PARTS}
    bare["skit_moments"] = [row for row in bare["skit_moments"] if "part" not in row]
    anchor = clock.Anchor(LEAP_DAY)

    with pytest.MonkeyPatch.context() as patch:
        for name, value in SWITCHES.items():
            patch.setenv(name, value)
        _emptied(database)
        before = teardown.snapshot(database)
        env = {**os.environ, locks.SECOND_SETTING: database.name, settings.PASSWORD_SETTING: PASSWORD}
        try:
            cast = casting.build(sheet)
            first = running.seed(app_client, database, env, cast, anchor)
            hands, problems = _reads(app_client, cast, env, database)
            horse_ids = {row["name"]: row["id"] for row in _tagged(database, "horses")}
            seen = SimpleNamespace(
                report=first, cast=cast, problems=problems, horse_ids=horse_ids,
                vet={name: sorted(row["date"] for row in _tagged(database, "vet_records", horse_id=horse_id))
                     for name, horse_id in horse_ids.items()},
                farrier={name: sorted(str(row["date"])[:10]
                                      for row in _tagged(database, "farrier_history", horse_id=horse_id))
                         for name, horse_id in horse_ids.items()},
                updates=_tagged(database, "owner_updates"), moves=_tagged(database, MOVES),
                horses=_tagged(database, "horses"), tasks=_tagged(database, "tasks"),
                templates=_tagged(database, "feed_templates"), turnout=_turnout(hands, cast),
                feeds={}, held=None, untagged=teardown.snapshot(database, where={tags.TAG_FIELD: {"$ne": True}}))
            for person in cast.sign_ins():
                if person.role == "horse_owner":
                    seen.feeds[person.key] = hands.as_(person.key).get("/owner-updates")
            manager = next(person for person in cast.sign_ins() if person.role == "barn_manager")
            seen.held = hands.as_(manager.key).get("/owner-updates?status=pending_review")

            bare_cast = casting.build(bare)
            second = running.seed(app_client, database, env, bare_cast, anchor)
            bare_hands, bare_problems = _reads(app_client, bare_cast, env, database)
            left = SimpleNamespace(
                report=second, cast=bare_cast, problems=bare_problems, updates=_tagged(database, "owner_updates"),
                moves=_tagged(database, MOVES), horses=_tagged(database, "horses"),
                templates=_tagged(database, "feed_templates"), turnout=_turnout(bare_hands, bare_cast))
            yield SimpleNamespace(database=database, before=before, env=env, anchor=anchor, first=seen, bare=left)
        finally:
            running.remove(database, env)
            after = teardown.snapshot(database)
            _emptied(database)
            assert after == before, "the removal left rows behind"


def _index(cast, name):
    return next(index for index, horse in enumerate(cast.horses) if horse.name == name)


# ---- every part played -------------------------------------------------------------------------------------

def test_every_pack_is_built_and_nothing_is_left_out(seeded):
    report = seeded.first.report
    assert report.built == [pack.NAME for pack in all_packs()]
    assert report.left_out == [] and report.off == {}
    assert report.held["refused"] == [] and report.notices_waiting == 0
    assert seeded.first.untagged == seeded.before, "every row the run stored is tagged"


def test_the_reads_behind_the_feed_and_the_passport_hold_what_they_show(seeded):
    assert seeded.first.problems == []


def test_every_horse_has_its_vet_work_on_the_anchors_days_back_to_the_start_of_the_history(seeded):
    cast, anchor = seeded.first.cast, seeded.anchor
    for index, horse in enumerate(cast.horses):
        expected = sorted(day.isoformat() for day, _ in history.vet_days(anchor, index))
        assert seeded.first.vet[horse.name] == expected, f"horses[{index}]"
        assert len(expected) >= screens.CARE_ENTRIES_MINIMUM
    first = seeded.first.vet[cast.horses[0].name][0]
    assert first == anchor.history_start().isoformat() == anchor.months_ago(clock.HISTORY_MONTHS).isoformat()


def test_every_horse_has_its_farrier_visits_on_the_anchors_days(seeded):
    cast, anchor = seeded.first.cast, seeded.anchor
    for index, horse in enumerate(cast.horses):
        expected = [anchor.day(offset).isoformat() for offset in history.farrier_offsets(anchor, index)]
        assert seeded.first.farrier[horse.name] == expected, f"horses[{index}]"


def test_each_owner_who_signs_in_reads_a_full_feed_of_published_updates(seeded):
    assert seeded.first.feeds, "the fixture has an owner who signs in"
    held = {row["id"] for row in seeded.first.held}
    for key, feed in seeded.first.feeds.items():
        assert len(feed) >= screens.FEED_MINIMUM
        assert {row["status"] for row in feed} == {"published"}
        assert not held & {row["id"] for row in feed}, "the held update is not in an owner's feed"


def test_one_update_is_held_for_review_and_it_is_about_the_parts_horse(seeded):
    cast = seeded.first.cast
    horse = cast.part_horse(screens.HELD_UPDATE_HORSE)
    assert [row["horse_id"] for row in seeded.first.held] == [seeded.first.horse_ids[horse.name]]
    waiting = [row for row in seeded.first.updates if row["status"] != "published"]
    assert len(waiting) == 1 and waiting[0].get("sensitive") is True


def test_a_horse_that_lives_outdoors_is_written_about_by_its_place(seeded):
    cast = seeded.first.cast
    outdoor = [horse for horse in cast.horses if horse.lives_in != "stall"
               and updates.how_many(cast, horse, cast.arriving(casting.CREATES_FIRST_BARN)[0].key)]
    assert outdoor, "the fixture has an outdoor horse with an owner to tell"
    for horse in outdoor:
        bodies = [row["body"] for row in seeded.first.updates
                  if row["horse_id"] == seeded.first.horse_ids[horse.name]]
        assert bodies and any(horse.place in body for body in bodies)
        assert not [body for body in bodies if "stall" in body.lower() or "paddock" in body.lower()]


def test_the_horse_being_sold_is_listed_and_its_move_waits_for_the_second_barn(seeded):
    cast = seeded.first.cast
    horse = cast.part_horse(sale.PART)
    moves = seeded.first.moves
    assert [row["horse_id"] for row in moves] == [seeded.first.horse_ids[horse.name]]
    # An owner who signs in agrees as themselves; for an owner on the barn's records the barn stands. Either way
    # the move is now the second barn's to answer.
    assert moves[0]["status"] == sale.AWAITING_DESTINATION
    assert seeded.first.report.built[-1] == sale.NAME


def test_the_horses_kept_apart_are_in_different_turnout_groups_as_stored(seeded):
    cast = seeded.first.cast
    apart = {horse.name for horse in cast.part_horses(casting.KEPT_APART) if horse.lives_in == "stall"}
    groups = [set(row["horse_names"].split(", ")) for row in seeded.first.turnout]
    assert groups and all(len(names & apart) <= 1 for names in groups)
    assert apart <= set().union(*groups)


def test_the_horse_on_the_special_feed_is_stored_on_it_and_alone(seeded):
    cast = seeded.first.cast
    special = cast.part_horse(herd.SPECIAL_FEED)
    plan = herd.feed_plan_text(herd.SPECIAL_RATION)
    assert [row["name"] for row in seeded.first.horses if row.get("feed_plan") == plan] == [special.name]
    own = [horse for horse in cast.horses if horse.feed is not None]
    assert len(seeded.first.templates) == (len(herd.RATIONS) + 1 + len(own)) * len(herd.MEALS)


def test_todays_board_has_two_jobs_from_yesterday_left_undone_and_one_urgent_job_for_the_whole_day(seeded):
    anchor = seeded.anchor
    jobs = [row for row in seeded.first.tasks if row.get("category") == "custom"]
    late = sorted(row["scheduled_at"] for row in jobs if row.get("priority") != "critical")
    expected = sorted(dt.datetime.fromisoformat(anchor.iso(-1, job["hour"], job["minute"]))
                      for job in today.overdue_jobs())
    assert [dt.datetime.fromisoformat(value.replace("Z", "+00:00")) for value in late] == expected
    assert not [row for row in jobs if row.get("status") in ("completed", "skipped", "cancelled")]
    urgent = [row for row in jobs if row.get("priority") == "critical"]
    assert len(urgent) == 1
    at = dt.datetime.fromisoformat(urgent[0]["scheduled_at"].replace("Z", "+00:00"))
    assert at == anchor.at(0, today.URGENT_HOUR)
    opens = at - dt.timedelta(minutes=urgent[0]["window_minutes_before"])
    closes = at + dt.timedelta(minutes=urgent[0]["window_minutes_after"])
    assert (opens, closes) == (anchor.at(0), anchor.at(1))


def test_the_report_names_no_person_horse_or_barn(seeded):
    cast = seeded.first.cast
    words = "\n".join(seeded.first.report.lines() + seeded.bare.report.lines()).lower()
    names = {cast.barn_name, cast.second_barn_name} | {horse.name for horse in cast.horses}
    names |= {person.display_name for person in cast.people}
    assert not [name for name in names if name.lower() in words]
    assert PASSWORD.lower() not in words


# ---- every part left out on purpose ------------------------------------------------------------------------

def test_with_every_part_null_every_pack_is_still_built_and_the_report_lists_what_was_left_out(seeded):
    report = seeded.bare.report
    assert report.built == [pack.NAME for pack in all_packs()]
    assert len(report.left_out) == len(casting.PARTS)
    lines = "\n".join(report.lines())
    for part in casting.PARTS:
        assert f"parts.{part}" in lines
    assert "Left out by the cast" in lines


def test_with_every_part_null_no_update_is_held_and_no_horse_is_for_sale(seeded):
    assert {row["status"] for row in seeded.bare.updates} == {"published"}
    assert seeded.bare.moves == []
    assert not [row for row in seeded.bare.horses if (row.get("listing") or {}).get("state") == sale.LISTING]


def test_with_every_part_null_the_turnout_and_the_feeds_are_the_seeds_own_filler(seeded):
    """Where the cast gives a horse no turnout or feed of its own. The cast's own groups and feeds are there as
    well, whatever the parts say."""
    cast = seeded.bare.cast
    stored = {(row["pasture"], row["group_name"]): row["horse_names"] for row in seeded.bare.turnout}
    assert len(stored) == len(seeded.bare.turnout)
    dealt = {(paddock, herd.group_name(paddock)): ", ".join(names)
             for paddock, names in herd.turnout_groups(cast.horses).items()}
    given = {(group.place, group.label): ", ".join(group.names) for group in herd.own_groups(cast.horses)}
    assert stored == {**dealt, **given}
    own = [horse for horse in cast.horses if horse.feed is not None]
    assert len(seeded.bare.templates) == (len(herd.RATIONS) + len(own)) * len(herd.MEALS)
    special = herd.feed_plan_text(herd.SPECIAL_RATION)
    assert not [row for row in seeded.bare.horses if row.get("feed_plan") == special]


def test_with_every_part_null_the_reads_that_depend_on_a_part_are_not_made_and_the_rest_hold(seeded):
    assert seeded.bare.problems == []
    listed = screens.reads_left_out(screens.row_reads(ROWS), seeded.bare.cast)
    assert listed and all("left out by the cast: parts." in line for line in listed)
