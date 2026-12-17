"""The office (screen rows 13, 15, 19 and 20), seeded whole and read back: the vet's order, the conversations, the
horse that has just arrived and the horse the second barn took.

Two seed runs against the app's test database:

1. the fixture with the transfer played (``parts.transfer_horse``, which the fixture leaves null, given the first
   horse the cast's own check takes whose owner signs in), anchored at a month end, with the arrival checklist,
   the vet's recommendations and the broadcast page on. The app's own clock for the arrival checklist is put at
   the run's anchor, since it refuses an arrival later than its clock: the vet's order is accepted by both sides
   and put on the horse's medication list in the vet's words; every owner who signs in and has a horse, and every
   groom, has a thread with the barn's manager; the arriving horse has its arrival recorded, its checklist part
   done and its medications imported; and the second barn has accepted the transfer horse's move, with its
   history carried over;
2. the fixture as it is, anchored at a clock-change day, with those three switches off: the vet's order and the
   arrival are not built, the report names their switches, the transfer is left out by the cast and the report
   says so, and nothing of the first run's office is left.

What each run stored is read back before the next. People are named by role or key and horses by their part,
never by name. Nothing here counts the cast.
"""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.sample_barn import cast as casting
from scripts.sample_barn import clock, locks, screens, sends, settings, tags, teardown
from scripts.sample_barn import run as running
from scripts.sample_barn.driver import Driver
from scripts.sample_barn.packs import intake, messages, orders, sale, transfer

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_barn_cast.json"
#: The domains of the fixture's own addresses, as the run's setting names them.
FIXTURE_DOMAINS = ",".join(sorted({row["email"].rpartition("@")[2]
                                   for row in json.loads(FIXTURE.read_text(encoding="utf-8"))["people"]
                                   if row.get("email")}))
PASSWORD = "not-a-real-password-" + uuid.uuid4().hex[:6]
MONTH_END = dt.date(2027, 4, 30)
#: The first run is anchored at this instant: the afternoon of the month end at the barn.
FIRST_RUN_AT = clock.local_instant(MONTH_END, 15, 0)
CLOCK_CHANGE_DAY = dt.date(2027, 11, 7)      # clocks go back at the barn

OFFICE_PACKS = (messages, orders, intake, transfer)
#: The settings each office switch is in, on for the first run (with the passport's, which row 4 reads behind).
ON = {screens.ARRIVALS_SWITCH.setting: f"{screens.PASSPORT_SWITCH.feature},{screens.ARRIVALS_SWITCH.feature}",
      screens.RECOMMENDATIONS_SWITCH.setting: screens.RECOMMENDATIONS_SWITCH.feature,
      screens.BROADCASTS_SWITCH.setting: screens.BROADCASTS_SWITCH.feature}
OFF = {screens.ARRIVALS_SWITCH.setting: screens.PASSPORT_SWITCH.feature,
       screens.RECOMMENDATIONS_SWITCH.setting: "", screens.BROADCASTS_SWITCH.setting: ""}
#: The collections the office writes, read back by tag.
STAYS, RECOMMENDATIONS, MOVES = "horse_stays", "provider_recommendations", "horse_move_requests"
#: The health records a move carries to the barn it arrives at (``core/horse_moves.CARRIED_FIELDS``) that the
#: seed writes for every horse.
HISTORY = ("vet_records", "farrier_history")


def _emptied(database) -> None:
    """The app's database with no row in it, the way the suite's own ``isolated_app_database`` leaves it: the
    session's app keeps its background jobs running, and a comparison of every collection needs a database nobody
    else has work in. Only on this machine: the seed's own two locks must pass for the database, and it must not be
    the one remote database they let the seed write to."""
    env = {**os.environ, "DB_NAME": database.name, locks.SECOND_SETTING: database.name}
    assert locks.refusal(env) is None and database.name != locks.STAGING_DATABASE, (
        "this module empties the app's database, so it runs only against a MongoDB on this machine")
    # And of the server itself, before any row is deleted: a port on this machine can lead to a server elsewhere.
    locks.require_server_unlocked(env, database.client.list_database_names())
    for name in database.list_collection_names():
        if not name.startswith("system."):
            database[name].delete_many({})


def _tagged(database, collection, **where):
    return list(database[collection].find({**tags.TAG_FILTER, **where}, {"_id": 0}))


def _transfer_played(sheet):
    """The fixture with the transfer played by the first horse the cast's check takes for it whose owner is a horse
    owner who signs in: the owner's agreement is asked for and given in the app, and their own screens stay at the
    first barn with their other horses."""
    people = {row["key"]: row for row in sheet["people"]}
    for row in sheet["horses"]:
        owner = people[row["owner"]]
        if not (owner["role"] == "horse_owner" and owner.get("signs_in")):
            continue
        trial = copy.deepcopy(sheet)
        trial["parts"][casting.TRANSFER_HORSE] = row["name"]
        if not [problem for problem in casting.check(trial) if problem.startswith("parts.")]:
            return trial
    raise AssertionError("the fixture has a horse the transfer can take whose owner signs in")


@contextlib.contextmanager
def _sends_by_pack(seen):
    """What the app tried to send while each office pack built: mail by template, and outbound paths refused."""
    def wrapped(pack):
        build = pack.build

        def build_and_count(run):
            holding = sends._holding
            before, tried = dict(holding.mail), len(holding.attempts)
            try:
                return build(run)
            finally:
                seen[pack.NAME] = ({name: count - before.get(name, 0) for name, count in holding.mail.items()
                                    if count != before.get(name, 0)}, list(holding.attempts[tried:]))
        return build_and_count

    with pytest.MonkeyPatch.context() as patch:
        for pack in OFFICE_PACKS:
            patch.setattr(pack, "build", wrapped(pack))
        yield


#: What a read stamps with the time it was made (the passport's ``generated_at``): left out where two reads are
#: compared.
READ_AT = ("generated_at",)


def _sale_reads(session, sale_id):
    """The first barn's reads of the horse being sold, as its manager makes them (row 4's): its ledger, its
    passport, its row on the horse list and its moves. Each as the app answers: the status, and what it held, but
    the time the read was made (``READ_AT``)."""
    def answer(path):
        got = session.request("GET", path, expect=())
        held = got.json() if got.status_code == 200 else None
        if isinstance(held, dict):
            held = {key: value for key, value in held.items() if key not in READ_AT}
        return got.status_code, held
    listed, moves = answer("/horses"), answer("/horse-moves")
    return {"ledger": answer(f"/horse-ledger/{sale_id}"), "passport": answer(f"/horses/{sale_id}/passport"),
            "listed": [row for row in listed[1] or [] if row.get("id") == sale_id],
            "moves": [row for row in moves[1] or [] if row.get("horse_id") == sale_id]}


@contextlib.contextmanager
def _sale_read_before_the_transfer(seen):
    """The sale horse's reads at the first barn, made just before the transfer pack builds."""
    build = transfer.build

    def read_then_build(run):
        keeper = run.driver.as_(run.made["keeper"])
        sold = run.cast.part_horse(screens.SALE_HORSE)
        sale_id = next(row["id"] for row in keeper.get("/horses") if row["name"] == sold.name)
        seen["sale"] = _sale_reads(keeper, sale_id)
        return build(run)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(transfer, "build", read_then_build)
        yield


def _by_role(cast, role):
    return next(person for person in cast.sign_ins() if person.role == role)


def _first_run(app_client, database, env, cast):
    sent, before_transfer = {}, {}
    with _sale_read_before_the_transfer(before_transfer), _sends_by_pack(sent):
        report = running.seed(app_client, database, env, cast, clock.anchor_at(FIRST_RUN_AT))
    hands = Driver(app_client, cast.private_words())
    manager, receiving = _by_role(cast, "barn_manager"), _by_role(cast, transfer.RECEIVING_ROLE)
    horses = {row["name"]: row["id"] for row in _tagged(database, "horses")}
    moved, sold = cast.part_horse(casting.TRANSFER_HORSE), cast.part_horse(screens.SALE_HORSE)
    seen = SimpleNamespace(report=report, cast=cast, sent=sent, horses=horses, moved=moved, sold=sold,
                           messages=_tagged(database, "messages"), stays=_tagged(database, STAYS),
                           recommendations=_tagged(database, RECOMMENDATIONS),
                           medications=_tagged(database, "medications"),
                           moves=_tagged(database, MOVES),
                           barns={row["id"]: row for row in _tagged(database, "barns")},
                           history={name: _tagged(database, name, horse_id=horses[moved.name])
                                    for name in HISTORY})
    with tags.tagging(database.name):            # sign-ins store session rows: tagged, so removed
        for person in cast.sign_ins():
            hands.sign_in(person.key, person.email, PASSWORD)
        keeper, other = hands.as_(manager.key), hands.as_(receiving.key)
        seen.first_barn = keeper.user["barn_id"]
        seen.second_barn = other.user["barn_id"]
        seen.first_lists = [row["name"] for row in keeper.get("/horses")]
        seen.second_lists = [row["name"] for row in other.get("/horses")]
        seen.first_ledger = keeper.request("GET", f"/horse-ledger/{horses[moved.name]}", expect=()).status_code
        seen.second_ledger = other.get(f"/horse-ledger/{horses[moved.name]}")
        seen.second_history = {name: other.get(f"/{name.replace('_', '-')}?horse_id={horses[moved.name]}")
                               for name in HISTORY}
        seen.sold_ledger = keeper.get(f"/horse-ledger/{horses[sold.name]}")
        seen.sale_before, seen.sale_after = before_transfer["sale"], _sale_reads(keeper, horses[sold.name])
        seen.first_moves = keeper.get("/horse-moves")
        seen.second_moves = other.get("/horse-moves")
        seen.threads = {person.key: hands.as_(person.key).get("/messages")
                        for person in messages.owners(cast) + messages.staff(cast)}
        seen.manager_messages = keeper.get("/messages")
        seen.audience = keeper.post("/broadcasts/audience-review", {"criteria": {"kind": "facility_clients"}})
        seen.after_review = {name: len(_tagged(database, name)) for name in ("messages", "broadcasts",
                                                                            "broadcast_audiences")}
        vet = orders.vet(cast)
        seen.vet_list = hands.as_(vet.key).get("/service-provider/recommendations")["items"]
        seen.problems = screens.problems(hands, cast, lambda key: PASSWORD,
                                         screens.row_reads([2, 4, 13, 15, 19, 20]), env, today=False)
        seen.outdoors = screens.outdoor_problems(hands, cast, lambda key: PASSWORD, env)
    return seen


def _second_run(app_client, database, env, cast):
    report = running.seed(app_client, database, env, cast, clock.Anchor(CLOCK_CHANGE_DAY))
    hands = Driver(app_client, cast.private_words())
    with tags.tagging(database.name):
        problems = screens.problems(hands, cast, lambda key: PASSWORD, screens.row_reads([13, 15, 19, 20]), env,
                                    today=False)
    return SimpleNamespace(
        report=report, cast=cast, problems=problems, messages=_tagged(database, "messages"),
        stays=_tagged(database, STAYS), recommendations=_tagged(database, RECOMMENDATIONS),
        moves=_tagged(database, MOVES),
        carried={name: _tagged(database, name, carried_from_move_id={"$exists": True}) for name in HISTORY},
        reads_off=screens.reads_off(screens.row_reads([13, 15, 19, 20]), env),
        reads_left_out=screens.reads_left_out(screens.row_reads([20]), cast))


@pytest.fixture(scope="module")
def seeded(app_client, mongo_client):
    from core import horse_stays
    from core.db import db as app_db

    database = mongo_client[app_db.name]
    sheet = json.loads(FIXTURE.read_text(encoding="utf-8"))
    played = _transfer_played(sheet)

    with pytest.MonkeyPatch.context() as patch:
        for name, value in ON.items():
            patch.setenv(name, value)
        # The arrival checklist reads the app's own clock: put it at the first run's anchor.
        patch.setattr(horse_stays, "_now", lambda: FIRST_RUN_AT)
        _emptied(database)
        before = teardown.snapshot(database)
        env = {**os.environ, locks.SECOND_SETTING: database.name, settings.PASSWORD_SETTING: PASSWORD,
               settings.ADDRESS_DOMAINS_SETTING: FIXTURE_DOMAINS}
        try:
            first = _first_run(app_client, database, env, casting.build(played))
            first.untagged = teardown.snapshot(database, where={tags.TAG_FIELD: {"$ne": True}})

            for name, value in OFF.items():
                patch.setenv(name, value)
            env_off = {**env, **OFF}
            second = _second_run(app_client, database, env_off, casting.build(sheet))
            yield SimpleNamespace(database=database, before=before, first=first, second=second, env=env,
                                  env_off=env_off)
        finally:
            running.remove(database, env, everything=True)
            after = teardown.snapshot(database)
            _emptied(database)
            assert after == before, "the removal left rows behind"


# ---- the whole run ------------------------------------------------------------------------------------------

def test_every_office_pack_is_built_and_every_row_it_stored_is_tagged(seeded):
    report = seeded.first.report
    assert [pack.NAME for pack in OFFICE_PACKS if pack.NAME in report.built] == [pack.NAME for pack in OFFICE_PACKS]
    assert not set(report.off) & {pack.NAME for pack in OFFICE_PACKS}
    assert seeded.first.untagged == seeded.before
    assert report.foreign == {}
    assert report.held["refused"] == []


def test_the_office_packs_mail_nobody_and_try_no_other_way_out(seeded):
    assert seeded.first.sent == {pack.NAME: ({}, []) for pack in OFFICE_PACKS}


def test_each_read_behind_the_office_screens_and_the_sale_answers_as_its_screen_needs(seeded):
    """With the move accepted: the office's rows, the sale's, and each owner's feed at the first barn (row 2), which
    the moved horse's updates left with it; and the first barn's outdoor horses shown where the cast puts them."""
    assert seeded.first.problems == []
    assert seeded.first.outdoors == []


# ---- row 13: the vet's order ------------------------------------------------------------------------------

def test_the_vets_recommendation_is_accepted_by_both_sides_and_ordered_in_the_vets_words(seeded):
    first = seeded.first
    horse = first.cast.part_horse(screens.VET_ORDER_HORSE)
    vet = orders.vet(first.cast)
    words = orders.VET_WORDS.format(name=horse.barn_name or horse.name)
    assert len(first.recommendations) == 1
    row = first.recommendations[0]
    assert row["horse_id"] == first.horses[horse.name] and row["text"] == words
    assert row["status"] == orders.ACCEPTED
    assert [item["text"] for item in first.vet_list] == [words]
    assert first.report.held["refused"] == [] and vet.signs_in


def test_the_order_is_on_the_horses_medication_list_from_tomorrow_for_ten_days(seeded):
    first = seeded.first
    horse = first.cast.part_horse(screens.VET_ORDER_HORSE)
    ordered = [row for row in first.medications if row.get("horse_id") == first.horses[horse.name]
               and (row.get("source") or {}).get("kind") == "provider_recommendation"]
    assert len(ordered) == 1
    row, anchor = ordered[0], clock.Anchor(MONTH_END)
    assert row["name"] == orders.MEDICATION["name"] and row["dosage"] == orders.MEDICATION["dosage"]
    assert row["notes"] == orders.VET_WORDS.format(name=horse.barn_name or horse.name)
    assert str(row["start_date"])[:10] == anchor.date_iso(orders.STARTS_IN)
    assert str(row["end_date"])[:10] == anchor.date_iso(orders.STARTS_IN + orders.DAYS - 1)


# ---- row 15: the conversations ----------------------------------------------------------------------------

def test_each_owner_who_signs_in_and_each_groom_has_one_thread_with_the_manager(seeded):
    first = seeded.first
    cast = first.cast
    expected = {person.key: len(messages.OWNER_THREAD) for person in messages.owners(cast)}
    expected.update({person.key: len(messages.STAFF_THREAD) for person in messages.staff(cast)})
    assert expected, "the fixture has an owner who signs in, or a groom"
    assert first.report and len(first.messages) == sum(expected.values())
    index = {person.key: place for place, person in enumerate(cast.people)}
    for key, count in expected.items():
        assert len(first.threads[key]) == count, f"people[{index[key]}]"
    assert len(first.manager_messages) == sum(expected.values())


def test_an_owners_thread_names_the_next_farrier_visit_of_each_horse_but_the_one_the_second_barn_took(seeded):
    first = seeded.first
    cast = first.cast
    owner = first.moved.owner
    assert owner in {person.key for person in messages.owners(cast)}, "the transfer horse's owner has a thread"
    opening = next(row["body"] for row in first.threads[owner]
                   if row.get("subject") == messages.OWNER_THREAD[0][1])
    staying = [horse for horse in cast.horses_of(owner) if horse != first.moved]
    assert staying
    for horse in staying:
        assert (horse.barn_name or horse.name) in opening
    assert (first.moved.barn_name or first.moved.name) not in opening


def test_the_broadcast_review_lists_who_would_receive_it_and_writes_nothing(seeded):
    """Opening the review is a capture step; the seed sends no broadcast."""
    first = seeded.first
    assert first.audience.get("recipients") and first.audience["delivery"] == "not_sent"
    assert first.after_review == {"messages": len(first.messages), "broadcasts": 0, "broadcast_audiences": 0}


# ---- row 19: the horse that has just arrived ---------------------------------------------------------------

def test_row_19s_read_of_the_medications_looks_for_each_course_the_import_brings_in():
    assert tuple(name for name, *_ in intake.IMPORTED) == screens.IMPORTED_COURSES
    read = next(read for _, read in screens.row_reads([19]) if read.path.startswith("/medications"))
    assert {fields for _, fields, _ in read.matching} == {(("name", name),) for name in screens.IMPORTED_COURSES}


def test_row_20s_read_of_the_moves_looks_for_the_completed_move_and_not_the_sales_waiting_one(seeded):
    """The second barn's list of moves holds the sale's move, still waiting for it, as well as the transfer's: row
    20's read asks for a completed one, so the waiting move alone would not pass it."""
    read = next(read for _, read in screens.row_reads([20]) if read.path == "/horse-moves")
    assert read.matching == (("", (("status", transfer.COMPLETED),), 1),)
    statuses = [row["status"] for row in seeded.first.second_moves]
    assert transfer.COMPLETED in statuses and sale.AWAITING_DESTINATION in statuses


def test_the_arriving_horses_arrival_is_recorded_two_days_ago_where_it_lives(seeded):
    first = seeded.first
    horse = first.cast.part_horse(screens.INTAKE_HORSE)
    assert len(first.stays) == 1
    stay = first.stays[0]
    assert stay["horse_id"] == first.horses[horse.name] and stay["kind"] == intake.ARRIVAL
    arrived = stay["arrival"]
    assert dt.datetime.fromisoformat(arrived["actual_at"]) == clock.local_instant(
        MONTH_END - dt.timedelta(days=intake.ARRIVED_DAYS_AGO), intake.ARRIVAL_HOUR)
    assert arrived["location"] == intake.where(horse)
    assert arrived["belongings_received"] == intake.BELONGINGS


def test_the_checklist_is_done_up_to_yesterday_and_the_agreement_and_todays_review_stay_open(seeded):
    stay = seeded.first.stays[0]
    status = {item["key"]: item["status"] for item in stay["items"]}
    stage = {item["key"]: item["stage"] for item in stay["items"]}
    before = [key for key in status if stage[key] == intake.BEFORE_ARRIVAL]
    assert before and set(intake.LEFT_OPEN) <= set(before)
    for key in before:
        assert status[key] == ("open" if key in intake.LEFT_OPEN else intake.DONE), key
    for key in (key for key in status if stage[key] == intake.AT_ARRIVAL):
        assert status[key] == intake.DONE, key
    reviewed = intake.DAY_KEYS[:intake.ARRIVED_DAYS_AGO]
    for key in intake.DAY_KEYS:
        assert status[key] == (intake.DONE if key in reviewed else "open"), key


def test_the_arriving_horses_medications_came_in_through_the_import_and_none_puts_a_dose_on_today(seeded):
    first = seeded.first
    horse = first.cast.part_horse(screens.INTAKE_HORSE)
    imported = [row for row in first.medications if row.get("horse_id") == first.horses[horse.name]]
    anchor = clock.Anchor(MONTH_END)
    assert sorted((row["name"], row["dosage"], str(row["start_date"])[:10], str(row["end_date"])[:10])
                  for row in imported) == sorted(
        (name, dosage, anchor.date_iso(start), anchor.date_iso(end))
        for name, dosage, _, start, end, _ in intake.IMPORTED)
    assert all(str(row["end_date"])[:10] < MONTH_END.isoformat() for row in imported)


# ---- row 20: the horse the second barn took ---------------------------------------------------------------

def test_the_transfer_horses_move_is_accepted_by_the_second_barn_and_the_sales_move_still_waits(seeded):
    first = seeded.first
    by_horse = {row["horse_id"]: row for row in first.moves}
    done = by_horse[first.horses[first.moved.name]]
    assert done["status"] == transfer.COMPLETED and done["destination_barn_id"] == first.second_barn
    assert done["source_barn_id"] == first.first_barn and done["owner_approved"] is True
    assert done["owner_account_outcome"] == "stays_other_horses"
    waiting = by_horse[first.horses[first.sold.name]]
    assert waiting["status"] == sale.AWAITING_DESTINATION
    assert first.report.held["refused"] == []


def test_after_the_move_the_first_barn_no_longer_finds_the_transfer_horse_and_the_second_barn_does(seeded):
    first = seeded.first
    assert first.moved.name not in first.first_lists
    assert first.sold.name in first.first_lists
    assert sorted(first.first_lists) == sorted(horse.name for horse in first.cast.horses if horse != first.moved)
    assert first.first_ledger != 200
    assert first.second_lists == [first.moved.name]
    assert first.second_ledger["identity"]["name"] == first.moved.name


def test_the_second_barn_holds_a_copy_of_each_history_record_and_the_first_barn_keeps_its_own(seeded):
    first = seeded.first
    move = next(row for row in first.moves if row["horse_id"] == first.horses[first.moved.name])
    for name in HISTORY:
        rows = first.history[name]
        kept = [row for row in rows if row["barn_id"] == first.first_barn]
        copies = [row for row in rows if row["barn_id"] == first.second_barn]
        assert kept, name
        assert len(copies) == len(kept) == move["carried_counts"][name], name
        assert all(row.get("carried_from_move_id") == move["id"] for row in copies), name
        assert sorted(row["carried_origin_id"] for row in copies) == sorted(row["id"] for row in kept), name
        assert len(first.second_history[name]) == len(copies), name


def test_the_horse_being_sold_is_still_listed_for_sale_at_the_first_barn(seeded):
    first = seeded.first
    assert first.sale_before["ledger"][0] == 200 and first.sale_before["listed"] and first.sale_before["moves"]
    assert first.sale_after == first.sale_before, "the transfer changed none of the sale horse's reads"
    assert first.sold_ledger["listing"] == sale.LISTING
    sold_moves = [row for row in first.first_moves if row.get("horse_id") == first.horses[first.sold.name]]
    assert [row["status"] for row in sold_moves] == [sale.AWAITING_DESTINATION]
    assert [row["horse_id"] for row in first.second_moves if row["status"] == transfer.COMPLETED] == [
        first.horses[first.moved.name]]


# ---- the second run: the office switches off, the transfer left out -----------------------------------------

def test_with_the_office_switches_off_the_order_and_the_arrival_are_not_built_and_the_report_names_each(seeded):
    second = seeded.second
    report = second.report
    assert report.off[orders.NAME] == [str(screens.RECOMMENDATIONS_SWITCH)]
    assert report.off[intake.NAME] == [str(screens.ARRIVALS_SWITCH)]
    assert {orders.NAME, intake.NAME}.isdisjoint(report.built)
    assert second.stays == [] and second.recommendations == []
    assert second.reads_off and all(screens.RECOMMENDATIONS_SWITCH.setting in line
                                    or screens.ARRIVALS_SWITCH.setting in line
                                    or screens.BROADCASTS_SWITCH.setting in line for line in second.reads_off)


def test_with_the_transfer_left_out_no_move_is_made_and_the_report_says_so(seeded):
    second = seeded.second
    part = casting.PARTS[casting.TRANSFER_HORSE]
    assert f"parts.{casting.TRANSFER_HORSE} (the {part.pack} pack): {part.what}" in second.report.left_out
    assert transfer.NAME in second.report.built
    assert [row for row in second.moves if row["status"] == transfer.COMPLETED] == []
    assert second.carried == {name: [] for name in HISTORY}
    assert second.reads_left_out and all(line.endswith(f"left out by the cast: parts.{casting.TRANSFER_HORSE}")
                                         for line in second.reads_left_out)


def test_the_conversations_are_built_again_in_the_second_run_and_its_reads_answer(seeded):
    second = seeded.second
    cast = second.cast
    assert messages.NAME in second.report.built
    expected = (len(messages.owners(cast)) * len(messages.OWNER_THREAD)
                + len(messages.staff(cast)) * len(messages.STAFF_THREAD))
    assert len(second.messages) == expected
    assert second.problems == []
