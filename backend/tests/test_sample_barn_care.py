"""The care history, today's board, the owner update feed and the sale, seeded whole and read back.

Two seed runs against the app's test database, both anchored on a pinned leap day with every switch on:

1. the fixture as it is: every part is played;
2. the same cast with every part given the value null: each piece is left out on purpose.

What the first run stored is read back before the second replaces it. The reads that follow the app's own clock
(today's board, row 3) are not made here, because the anchor is pinned on another day; the script's own test seeds
for today and makes them. In the first run the feed plans start as if switched on the day before, so that some
feed is past its window when the board is read, at any hour (``_plans_started_a_day_before``).

Care quirks are written here with the app's staff-notes routes mounted (``CARE_STAFF_NOTES_ENABLED``). The
session's app is started without them, so this module mounts them the way ``server.py`` does where the setting is on
at start-up, and takes them off again. ``test_sample_barn_seed.py`` runs the seed with them off.

People and horses are named by role or by their place in the cast, never by name.
"""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import hashlib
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
from scripts.sample_barn.packs import all_packs, herd, history, intake, orders, quirks, sale, today, transfer, updates

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_barn_cast.json"
#: The domains of the fixture's own addresses, as the run's setting names them.
FIXTURE_DOMAINS = ",".join(sorted({row["email"].rpartition("@")[2]
                                   for row in json.loads(FIXTURE.read_text(encoding="utf-8"))["people"]
                                   if row.get("email")}))
PASSWORD = "not-a-real-password-" + uuid.uuid4().hex[:6]
LEAP_DAY = dt.date(2028, 2, 29)
#: Every switch the packs name, on: the facility map, the passport, the staff notes, and the training packs'
#: (lessons, the group lesson, the show).
SWITCHES = {"FACILITY_FEATURES": "locations", "HLC_FEATURES": "passport_projection", quirks.SETTING: "true",
            screens.LESSONS_SWITCH.setting: ",".join(sorted(
                {switch.feature for pack in all_packs() for switch in pack.SWITCHES
                 if switch.setting == screens.LESSONS_SWITCH.setting}))}
STAFF_NOTES = "horse_staff_notes"              # where the app keeps staff notes (core/care_staff_notes)
NOTES_ROUTE = "/api/horses/{horse_id}/staff-notes"
ROWS = [2, 4]                                  # row 3 follows the app's clock: see the module's words
MOVES = "horse_move_requests"                  # where the app keeps a horse's move (core/horse_moves)
#: The office's two packs whose switches this module leaves off: the vet's order and the intake. The office's
#: module (``test_sample_barn_office.py``) turns them on.
OFFICE_OFF = (orders, intake)


def _emptied(database) -> None:
    """The app's database with no row in it, the way the suite's own ``isolated_app_database`` leaves it. The
    session's app keeps its background jobs running, and they act on whatever rows earlier tests left behind. A
    comparison of every collection needs a database nobody else has work in.

    Only on this machine: the seed's own two locks must pass for the database, and it must not be the one remote
    database they let the seed write to."""
    env = {**os.environ, "DB_NAME": database.name, locks.SECOND_SETTING: database.name}
    assert locks.refusal(env) is None and database.name != locks.STAGING_DATABASE, (
        "this module empties the app's database, so it runs only against a MongoDB on this machine")
    # And of the server itself, before any row is deleted: a port on this machine can lead to a server elsewhere.
    locks.require_server_unlocked(env, database.client.list_database_names())
    for name in database.list_collection_names():
        if not name.startswith("system."):
            database[name].delete_many({})


@contextlib.contextmanager
def _staff_notes_mounted(app):
    """The app with its staff-notes routes, mounted as ``server.py`` mounts them where the setting is on when the
    app starts. Whatever was added is taken off again, so no other module sees them."""
    import server
    from routes.care_staff_notes import build_router

    routes = app.router.routes
    kept = list(routes)
    if not any(getattr(route, "path", None) == NOTES_ROUTE for route in kept):
        app.include_router(build_router(db=server.db, get_current_user=server.get_current_user), prefix="/api",
                           dependencies=server.PRODUCT_FACILITY_DEPS)
    try:
        yield
    finally:
        routes[:] = kept


@contextlib.contextmanager
def _plans_started_a_day_before():
    """Feed plans switched on as if on the day before. The app starts a plan switched on now at today's meal times
    at the barn (``core.feed_schedule.meal_dtstart``), so until the first window of the day closes no feed of it is
    past. A plan switched on the day before has a feed past its window at any hour: the evening feed before the
    morning window closes, the morning feed after. Only the plan's start moves; the app's own clock does not."""
    from core import feed_schedule
    started = feed_schedule.meal_dtstart

    async def a_day_before(db, barn_id, meal, now=None):
        return await started(db, barn_id, meal, now=(now or feed_schedule.now_utc()) - dt.timedelta(days=1))

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(feed_schedule, "meal_dtstart", a_day_before)
        yield


def _notes_path(horse_id):
    return f"/horses/{horse_id}/staff-notes"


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

    with pytest.MonkeyPatch.context() as patch, _staff_notes_mounted(app_client.app):
        for name, value in SWITCHES.items():
            patch.setenv(name, value)
        for switch in orders.SWITCHES:                  # the vet's order's routes, off whatever the shell says
            patch.delenv(switch.setting, raising=False)
        _emptied(database)
        before = teardown.snapshot(database)
        env = {**os.environ, locks.SECOND_SETTING: database.name, settings.PASSWORD_SETTING: PASSWORD,
               settings.ADDRESS_DOMAINS_SETTING: FIXTURE_DOMAINS}
        try:
            cast = casting.build(sheet)
            with _plans_started_a_day_before():
                first = running.seed(app_client, database, env, cast, anchor)
            finished = dt.datetime.now(dt.timezone.utc)
            hands, problems = _reads(app_client, cast, env, database)
            horse_ids = {row["name"]: row["id"] for row in _tagged(database, "horses")}
            seen = SimpleNamespace(
                report=first, finished=finished, cast=cast, problems=problems, horse_ids=horse_ids,
                vet={name: sorted(row["date"] for row in _tagged(database, "vet_records", horse_id=horse_id))
                     for name, horse_id in horse_ids.items()},
                farrier={name: sorted(str(row["date"])[:10]
                                      for row in _tagged(database, "farrier_history", horse_id=horse_id))
                         for name, horse_id in horse_ids.items()},
                visits={name: sorted(_tagged(database, "farrier_history", horse_id=horse_id),
                                     key=lambda row: str(row["date"]))
                        for name, horse_id in horse_ids.items()},
                updates=_tagged(database, "owner_updates"), moves=_tagged(database, MOVES),
                horses=_tagged(database, "horses"), tasks=_tagged(database, "tasks"),
                templates=_tagged(database, "feed_templates"), turnout=_turnout(hands, cast),
                feeds={}, owns={}, held=None, untagged=teardown.snapshot(database, where={tags.TAG_FIELD: {"$ne": True}}))
            for person in cast.sign_ins():
                if person.role == "horse_owner":
                    if not hands.signed_in(person.key):      # an owner with no horse has no read in these rows
                        with tags.tagging(database.name):
                            hands.sign_in(person.key, person.email, PASSWORD)
                    seen.feeds[person.key] = hands.as_(person.key).get("/owner-updates")
                    seen.owns[person.key] = bool(cast.horses_of(person.key))
            manager = next(person for person in cast.sign_ins() if person.role == "barn_manager")
            seen.held = hands.as_(manager.key).get("/owner-updates?status=pending_review")
            seen.notes = _staff_notes(hands, cast, manager, horse_ids, database)
            seen.published_again = _published_again(hands, cast, manager, horse_ids, database)
            seen.everything = {name: list(database[name].find(tags.TAG_FILTER, {"_id": 0}))
                               for name in database.list_collection_names() if name != STAFF_NOTES}

            bare_cast = casting.build(bare)
            second = running.seed(app_client, database, env, bare_cast, anchor)
            bare_hands, bare_problems = _reads(app_client, bare_cast, env, database)
            left = SimpleNamespace(
                report=second, cast=bare_cast, problems=bare_problems, updates=_tagged(database, "owner_updates"),
                moves=_tagged(database, MOVES), horses=_tagged(database, "horses"),
                templates=_tagged(database, "feed_templates"), turnout=_turnout(bare_hands, bare_cast),
                riders=_tagged(database, "riders"), lessons=_tagged(database, "lessons"),
                openings=_tagged(database, "lesson_openings"), events=_tagged(database, "training_events"))
            yield SimpleNamespace(database=database, before=before, env=env, anchor=anchor, first=seen, bare=left)
        finally:
            running.remove(database, env, everything=True)
            after = teardown.snapshot(database)
            _emptied(database)
            assert after == before, "the removal left rows behind"


def _staff_notes(hands, cast, manager, horse_ids, database):
    """What the staff-notes routes hold after a seed, read as the manager and as an owner; then the pack built a
    second time on the same barn and one of its writes sent again, and what is stored after that."""
    keeper = hands.as_(manager.key)
    carrying = [horse for horse in cast.horses if horse.care_quirk]
    read = {horse.name: keeper.get(_notes_path(horse_ids[horse.name]))["items"] for horse in cast.horses}
    stored = _tagged(database, STAFF_NOTES)
    owners = {person.key: hands.as_(person.key).request(
                  "GET", _notes_path(horse_ids[carrying[0].name]), expect=(200, 403, 404)).status_code
              for person in cast.sign_ins() if person.role == "horse_owner" and hands.signed_in(person.key)}
    with tags.tagging(database.name):
        again = running.Run(driver=hands, cast=cast, anchor=None, env={}, database=database,
                            made={"keeper": manager.key, "horses": dict(horse_ids)})
        quirks.build(again)
        sent = carrying[0]
        resent = keeper.post(_notes_path(horse_ids[sent.name]), {
            "request_id": quirks.request_id(horse_ids[sent.name], sent.care_quirk), "text": sent.care_quirk})
    return SimpleNamespace(read=read, stored=stored, owners=owners, again=again.made["quirks"], resent=resent,
                           stored_after=_tagged(database, STAFF_NOTES),
                           untagged=database[STAFF_NOTES].count_documents({tags.TAG_FIELD: {"$ne": True}}),
                           keeper_id=keeper.user_id)


def _published_again(hands, cast, manager, horse_ids, database):
    """#1888 (the lead's comment 7687755364): one of the seed's publish requests sent again as it was first sent (the
    update's own request id, and the version, the words and the readers its receipt records), and the stored updates
    before and after. The update is about a horse that stays in the barn: not the one for sale or the one moving."""
    keeper = hands.as_(manager.key)
    stored = _tagged(database, "owner_updates")
    leaving = {horse_ids[horse.name] for horse in (cast.part_horse(screens.SALE_HORSE), cast.part_horse(screens.TRANSFER_HORSE))
               if horse is not None}
    row = next((row for row in stored if row["status"] == "published" and row["horse_id"] not in leaving), None)
    if row is None:                         # nothing was published: the tests that read this say so
        return SimpleNamespace(row=None, answer=None, stored=stored, stored_after=stored)
    receipt = row["publication"]
    with tags.tagging(database.name):
        answer = keeper.post(f"/owner-updates/{row['id']}/publish", {
            "request_id": updates.publish_request_id(row["id"]), "reviewed_version": receipt["reviewed_version"],
            "body": row["body"], "audience_user_ids": receipt["audience_shown"]})
    return SimpleNamespace(row=row, answer=answer, stored=stored, stored_after=_tagged(database, "owner_updates"))


def _index(cast, name):
    return next(index for index, horse in enumerate(cast.horses) if horse.name == name)


# ---- every part played -------------------------------------------------------------------------------------

def _fixtures_own_null_parts(cast) -> set:
    return {part for part in casting.PARTS if cast.left_out(part)}


def _parts_named(lines) -> set:
    return {line.split(" ", 1)[0].removeprefix("parts.") for line in lines}


def test_every_pack_whose_switch_is_on_is_built_and_only_the_fixtures_null_parts_are_left_out(seeded):
    """Every pack but the office's two whose switches this module leaves off. The fixture gives one part as null
    (the horse whose move the seed completes, which the office's module plays): that part alone is left out."""
    report = seeded.first.report
    assert report.built == [pack.NAME for pack in all_packs() if pack not in OFFICE_OFF]
    assert report.off == {pack.NAME: [str(switch) for switch in pack.SWITCHES] for pack in OFFICE_OFF}
    assert _parts_named(report.left_out) == _fixtures_own_null_parts(seeded.first.cast)
    assert report.held["refused"] == [] and report.notices_waiting == 0
    assert seeded.first.untagged == seeded.before, "every row the run stored is tagged"


def test_the_reads_behind_the_feed_and_the_passport_hold_what_they_show(seeded):
    assert seeded.first.problems == []


def test_every_horse_has_its_vet_work_on_the_anchors_days_back_to_the_start_of_the_history(seeded):
    """What the app stored: the whole calendar for every horse, every day in the past, the oldest within a week
    of eighteen months back, the first horse's on that day itself."""
    cast, anchor = seeded.first.cast, seeded.anchor
    start = anchor.months_ago(clock.HISTORY_MONTHS)
    for index, horse in enumerate(cast.horses):
        stored = [dt.date.fromisoformat(day) for day in seeded.first.vet[horse.name]]
        assert len(stored) == len(history.VET_CALENDAR) >= screens.CARE_ENTRIES_MINIMUM, f"horses[{index}]"
        assert stored == sorted(stored) and all(day < anchor.day() for day in stored), f"horses[{index}]"
        assert 0 <= (start - stored[0]).days < history.VET_DAYS, f"horses[{index}]"
    assert seeded.first.vet[cast.horses[0].name][0] == start.isoformat() == anchor.history_start().isoformat()


def test_every_horse_has_its_farrier_visits_on_the_anchors_days(seeded):
    """As often as the cast says for a horse with ``hooves``, every eight weeks for any other."""
    cast, anchor = seeded.first.cast, seeded.anchor
    start = anchor.months_ago(clock.HISTORY_MONTHS)
    weeks = [horse.hooves.farrier_weeks if horse.hooves else 8 for horse in cast.horses]
    assert len(set(weeks)) > 1, "the fixture has more than one interval"
    for index, horse in enumerate(cast.horses):
        cycle = dt.timedelta(weeks=weeks[index])
        stored = [dt.date.fromisoformat(day) for day in seeded.first.farrier[horse.name]]
        assert stored and {later - earlier for earlier, later in zip(stored, stored[1:])} <= {cycle}, f"horses[{index}]"
        assert stored[0] <= start < stored[0] + cycle, f"horses[{index}]: the history reaches eighteen months back"
        assert anchor.day() - cycle < stored[-1] < anchor.day(), f"horses[{index}]"
        latest = seeded.first.visits[horse.name][-1]
        assert latest["next_visit_due"] == (stored[-1] + cycle).isoformat(), f"horses[{index}]"
        assert latest["next_visit_due"] > anchor.day().isoformat(), "the next visit is still to come"
        assert all(not row.get("next_visit_due") for row in seeded.first.visits[horse.name][:-1])


def test_a_horse_with_hooves_has_the_feet_the_cast_names_and_the_casts_wording_in_every_visit(seeded):
    cast = seeded.first.cast
    carrying = [(index, horse) for index, horse in enumerate(cast.horses) if horse.hooves]
    assert {horse.hooves.shod for _, horse in carrying} >= {"none", "front", "all"}
    for index, horse in carrying:
        rows = seeded.first.visits[horse.name]
        assert rows, f"horses[{index}]"
        assert [row["shoes_on"] for row in rows] == [list(history.SHOES_ON[horse.hooves.shod])] * len(rows)
        assert all(row["trim_notes"] == horse.hooves.shoes for row in rows[:-1]), f"horses[{index}]"
        latest = rows[-1]["trim_notes"]
        assert latest.startswith(horse.hooves.shoes)
        assert latest.endswith(horse.hooves.note) if horse.hooves.note else latest == horse.hooves.shoes
        tasks = [row for row in seeded.first.tasks if row.get("category") == "farrier"
                 and seeded.first.horse_ids[horse.name] in (row.get("linked_horse_ids") or [])
                 and row.get("status") == "completed"]
        assert len(tasks) == len(rows) and {row["title"] for row in tasks} == {history.OWN_TITLE}


def test_a_horse_without_hooves_keeps_one_of_the_seeds_services(seeded):
    cast = seeded.first.cast
    for index, horse in enumerate(cast.horses):
        if horse.hooves:
            continue
        service = history.FARRIER_SERVICES[index % len(history.FARRIER_SERVICES)]
        rows = seeded.first.visits[horse.name]
        assert [row["shoes_on"] for row in rows] == [list(service.shoes_on)] * len(rows), f"horses[{index}]"
        assert {row["trim_notes"] for row in rows} <= set(service.notes)


# ---- care quirks, with the staff-notes routes mounted -----------------------------------------------------

def test_each_care_quirk_is_one_staff_note_in_the_casts_words_written_by_the_manager(seeded):
    cast, notes = seeded.first.cast, seeded.first.notes
    carrying = [horse for horse in cast.horses if horse.care_quirk]
    assert carrying and len(carrying) < len(cast.horses)
    for index, horse in enumerate(cast.horses):
        read = notes.read[horse.name]
        if not horse.care_quirk:
            assert read == [], f"horses[{index}]"
            continue
        assert [note["text"] for note in read] == [horse.care_quirk], f"horses[{index}]"
        assert read[0]["written_by"]["user_id"] == notes.keeper_id and not read[0]["archived"]
    assert len(notes.stored) == len(carrying) and notes.untagged == 0, "every note carries the seed's tag"
    assert not [line for line in seeded.first.report.lines() if line.startswith("Care quirks not recorded")]


def test_a_second_build_and_a_write_sent_again_add_no_second_note(seeded):
    notes = seeded.first.notes
    assert notes.again == {"written": 0, "kept": len(notes.stored)}
    assert notes.resent["replayed"] is True
    assert sorted(row["id"] for row in notes.stored_after) == sorted(row["id"] for row in notes.stored)


def test_no_owner_who_signs_in_can_read_a_care_quirk(seeded):
    """The app keeps staff notes from the owner side. The fixture's horses with a quirk belong to owners the barn
    keeps on record, who have no account, so the read is made by each owner who does sign in."""
    notes = seeded.first.notes
    assert notes.owners, "the fixture has an owner who signs in"
    assert set(notes.owners.values()) == {404}


def test_a_care_quirk_is_written_to_no_care_profile_no_care_item_and_nothing_else(seeded):
    """Outside the staff notes themselves, no row the seed stored holds a quirk's words."""
    quirk_words = [horse.care_quirk for horse in seeded.first.cast.horses if horse.care_quirk]
    assert quirk_words and len(seeded.first.everything) > 10
    for name, rows in seeded.first.everything.items():
        dumped = json.dumps(rows, default=str)
        assert not [words for words in quirk_words if words in dumped], name


def test_each_owner_who_signs_in_reads_a_full_feed_of_published_updates(seeded):
    """An owner with a horse reads a full feed. An owner who owns no horse (one who only rides in lessons) reads
    an empty one: the barn has nothing to tell them about a horse."""
    owns = seeded.first.owns
    assert True in owns.values() and False in owns.values(), "the fixture has owners with and without a horse"
    held = {row["id"] for row in seeded.first.held}
    for key, feed in seeded.first.feeds.items():
        if not owns[key]:
            assert feed == []
            continue
        assert len(feed) >= screens.FEED_MINIMUM
        assert {row["status"] for row in feed} == {"published"}
        assert not held & {row["id"] for row in feed}, "the held update is not in an owner's feed"


def test_each_update_is_published_as_the_publishing_screen_sends_it(seeded):
    """#1888 (the lead's comments 7687755364 and 7689588588): the seed publishes an update with what the app's
    publishing screen sends back (components/OwnerUpdatePublication.jsx): the version and the words the barn wrote,
    and the readers its publication preview shows. The app records them on the update's publication receipt."""
    published = [row for row in seeded.first.updates if row["status"] == "published"]
    assert published
    for row in published:
        receipt = row["publication"]
        assert receipt["action"] == "publish" and receipt["published_by"] == row["author_user_id"]
        assert receipt["reviewed_version"] == row["created_at"]
        assert receipt["body_sha256"] == hashlib.sha256(row["body"].encode("utf-8")).hexdigest()
        assert receipt["audience_shown"] == receipt["audience_user_ids"]
    assert any(row["publication"]["audience_shown"] for row in published), "some update is published to a reader"


def test_a_publication_sent_again_is_answered_as_the_first_and_publishes_nothing_more(seeded):
    """The publish's request id is the update's own (``updates.publish_request_id``): the same publish request sent
    again gets the stored publication back, and nothing stored changes."""
    again = seeded.first.published_again
    assert again.row is not None, "the seed published an update"
    assert again.answer["id"] == again.row["id"] and again.answer["status"] == "published"
    assert again.answer["published_at"] == again.row["published_at"]
    assert again.stored_after == again.stored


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


def test_a_horse_turned_out_at_night_is_written_about_as_one(seeded):
    """An update says only what the barn's own records say: a horse stored with night turnout is not said to go
    out in the morning or to be out in the sun, and a horse out by day is not said to go out after the evening
    feed."""
    by_day = ("this morning and came back", "after breakfast", "every day", "in the sun")
    by_night = ("after the evening feed", "every night")
    when = {row["id"]: row.get("turnout_schedule") for row in seeded.first.horses}
    assert "night" in when.values() and "day" in when.values(), "the fixture has horses out by day and by night"
    told = set()
    for row in seeded.first.updates:
        if when.get(row["horse_id"]) == "night":
            assert not [words for words in by_day if words in row["body"]]
            if any(words in row["body"] for words in by_night):
                told.add(row["horse_id"])
        elif when.get(row["horse_id"]) == "day":
            assert not [words for words in by_night if words in row["body"]]
    night = {horse_id for horse_id, schedule in when.items() if schedule == "night"}
    written_about = {row["horse_id"] for row in seeded.first.updates} & night
    assert written_about and told == written_about, "each horse out at night that is written about is told so"


def test_the_horse_being_sold_is_listed_and_its_move_waits_for_the_second_barn(seeded):
    cast = seeded.first.cast
    horse = cast.part_horse(sale.PART)
    moves = seeded.first.moves
    assert [row["horse_id"] for row in moves] == [seeded.first.horse_ids[horse.name]]
    # The fixture's horse being sold belongs to an owner on the barn's records, who has no account: the app asks
    # nobody to agree and the move goes straight to the second barn. The branch where the owner signs in and
    # agrees as themselves is the stand-in test below.
    assert horse.owner not in {person.key for person in cast.sign_ins()}
    assert moves[0]["status"] == sale.AWAITING_DESTINATION
    # The sale's move is the last write about its horse; only the transfer, which moves a different horse,
    # comes after it.
    assert seeded.first.report.built[-2:] == [sale.NAME, transfer.NAME]


@pytest.mark.parametrize("signs_in", [True, False],
                         ids=["an owner who signs in", "an owner with an account the seed does not sign in as"])
def test_where_the_app_asks_the_owner_first_the_sale_has_them_agree_as_themselves(signs_in):
    """The pack's own steps, with a stand-in for the app: where the move waits for the owner, an owner who signs
    in agrees as themselves and the move goes on to the second barn; one who has an account but whom the seed does
    not sign in as leaves it waiting, and the run says so. The app never asks an owner who is only on the barn's
    records (``core/horse_moves.py`` sends that move straight to the second barn): the test above."""
    loaded = casting.build(json.loads(FIXTURE.read_text(encoding="utf-8")))
    horse = loaded.part_horse(sale.PART)
    calls, notes = [], []
    answers = {"/horse-moves/facility": {"id": "move-1", "status": sale.AWAITING_OWNER},
               "/horse-moves/move-1/approve": {"id": "move-1", "status": sale.AWAITING_DESTINATION}}

    class Session:
        def __init__(self, who):
            self.who = who

        def put(self, path, body):
            calls.append((self.who, path))
            return {}

        def post(self, path, body=None):
            calls.append((self.who, path))
            return answers[path]

    class StandIn:
        def as_(self, who):
            return Session(who)

        def signed_in(self, who):
            return signs_in and who == horse.owner

    run = SimpleNamespace(cast=loaded, driver=StandIn(), note=notes.append,
                          made={"keeper": "the manager", "horses": {horse.name: "horse-1"},
                                "barns": {"second": "barn-2"}})
    sale.build(run)
    assert calls[:2] == [("the manager", "/horses/horse-1/listing"), ("the manager", "/horse-moves/facility")]
    if signs_in:
        assert calls[2:] == [(horse.owner, "/horse-moves/move-1/approve")] and notes == []
        assert run.made["sale"]["status"] == sale.AWAITING_DESTINATION
    else:
        assert calls[2:] == [] and run.made["sale"]["status"] == sale.AWAITING_OWNER
        assert notes == ["The move of the horse being sold waits for its owner, who does not sign in here."]


def test_the_feeds_past_their_window_are_ticked_off_by_their_shift_at_their_meals_time_and_no_other(seeded):
    """The app calls a feed overdue once its window has ended, by its own clock. The plans here started as if
    switched on the day before, so at any hour some feed's window had ended before the barn was made: each such
    feed was overdue when the board was read, so it has a completion. No feed whose window had not ended when the
    seed finished has one. Every completion of a feed is by the groom on that meal's shift, at the feed's time
    moved by its meal's minutes, and no feed has two."""
    everything = seeded.first.everything

    def when(value):
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))

    made = min(when(row["created_at"]) for row in everything["barns"])
    users = {str(row.get("email") or "").lower(): row["id"] for row in everything["users"]}
    groom = {person.shift: users[person.email]
             for person in seeded.first.cast.sign_ins() if person.role == "barn_staff" and person.shift}
    assert set(today.MEAL_SHIFT.values()) <= set(groom), "the fixture has a groom on each shift"

    feeds = {row["id"]: row for row in seeded.first.tasks if row.get("category") == "feed"}
    assert feeds, "the app lays out the feeds of the plans the seed switched on"
    done = [row for row in everything.get("task_completions", []) if row["task_id"] in feeds]
    assert len({row["task_id"] for row in done}) == len(done), "no feed is ticked off twice"
    by_task = {row["task_id"]: row for row in done}
    past = [task for task in feeds.values() if task.get("window_end") and when(task["window_end"]) < made]
    assert past, "a plan switched on the day before has a feed past its window at any hour"
    assert all(task["id"] in by_task for task in past), "every feed past its window is ticked off"
    assert all(when(feeds[task_id]["window_end"]) < seeded.first.finished for task_id in by_task), (
        "no feed is ticked off before its window has ended")
    for task_id, completion in by_task.items():
        task = feeds[task_id]
        meal = (task.get("payload") or {}).get("meal")
        moved = today.FEED_DONE_MINUTES.get(meal, today.DEFAULT_FEED_DONE_MINUTES)
        assert when(completion["completed_at"]) == when(task["scheduled_at"]) + dt.timedelta(minutes=moved), meal
        assert completion["completed_by_user_id"] == groom[today.MEAL_SHIFT[meal]], meal
        assert completion["outcome"] == "done"


def test_the_day_the_barn_was_seeded_for_is_read_from_the_barn(seeded):
    """The check does not assume the barn was seeded today: it reads the day from the urgent job, whose window is
    the anchor's whole day, and holds back the reads that follow the app's clock on any other day."""
    assert running.seeded_for(seeded.database) == LEAP_DAY
    assert running.seeded_today(seeded.database, LEAP_DAY) is True
    assert running.seeded_today(seeded.database, LEAP_DAY + dt.timedelta(days=1)) is False
    assert running.seeded_today(seeded.database, LEAP_DAY - dt.timedelta(days=1)) is False


def test_where_no_urgent_job_was_built_no_read_is_held_back():
    nothing = SimpleNamespace(tasks=SimpleNamespace(find_one=lambda *args, **kwargs: None))
    assert running.seeded_for(nothing) is None
    assert running.seeded_today(nothing, LEAP_DAY) is True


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
    assert report.built == [pack.NAME for pack in all_packs() if pack not in OFFICE_OFF]
    # A part is listed once, by the first built pack that reads it; the parts only the office's two packs read
    # are not asked for, since neither pack was built.
    asked = {part for pack in all_packs() if pack not in OFFICE_OFF for part in pack.PARTS}
    assert len(report.left_out) == len(asked)
    assert _parts_named(report.left_out) == asked
    lines = "\n".join(report.lines())
    for part in asked:
        assert f"parts.{part}" in lines
    assert "Left out by the cast" in lines


def test_with_every_part_null_no_update_is_held_and_no_horse_is_for_sale(seeded):
    assert {row["status"] for row in seeded.bare.updates} == {"published"}
    assert seeded.bare.moves == []
    assert not [row for row in seeded.bare.horses if (row.get("listing") or {}).get("state") == sale.LISTING]


def test_with_every_part_null_each_rider_has_a_record_and_no_lesson_opening_or_show_is_made(seeded):
    """The trainer who teaches is a part. Left out, the lessons pack books no lesson, the group pack publishes no
    opening and the show pack builds no event; every person who rides still has a rider record."""
    assert seeded.bare.cast.part_person(casting.LESSON_TRAINER) is None
    assert len(seeded.bare.riders) == len(seeded.bare.cast.riders()) > 0
    assert seeded.bare.lessons == [] and seeded.bare.openings == [] and seeded.bare.events == []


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
