"""A whole seed run, through the app, against the app's own test database.

One fixture runs the seed twice and leaves the second run's barn in place for the tests to read:

1. anchored at a month end, every switch the packs name on. What only this run can show (the facility map, and
   where the horses that live outdoors are placed) is read before the second run replaces it;
2. anchored at a clock-change day, from a cast with extra unknown keys, with the facility map's switch off.

Between the two, a capture: each sample person signs in again, outside the seed's tagging, and opens the screens on
the list. The second run's refresh must take what that leaves in the barns it keeps before it fills them.

The training switches the lesson, group lesson and show packs name are on in both runs.

Then each test looks at one thing: every row is tagged, no row the seed did not make was written to, nothing was
sent, each sample person signs in and their screens hold what the cast says, a second run replaces the first but
the barn makers' accounts and barns, which its refresh keeps, and the full teardown (``everything``) puts every
collection back as it was while look-alike rows survive.

Expectations are read from the cast fixture (``tests/fixtures/sample_barn_cast.json``); nothing about it is counted
here. No person, horse or barn is named in a test id.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.sample_barn import cast as casting
from scripts.sample_barn import clock, gaps, kept, layout, locks, screens, sends, settings, tags, teardown
from scripts.sample_barn import run as running
from scripts.sample_barn.driver import Driver
from scripts.sample_barn.packs import all_packs, grounds, herd, outdoors, people, places, quirks

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_barn_cast.json"

#: The domains of the fixture's own addresses, as the run's setting names them.
FIXTURE_DOMAINS = ",".join(sorted({row["email"].rpartition("@")[2]
                                   for row in json.loads(FIXTURE.read_text(encoding="utf-8"))["people"]
                                   if row.get("email")}))
PASSWORD = "not-a-real-password-" + uuid.uuid4().hex[:6]

#: The one setting the training packs' switches share, and the value that turns every one of them on, with the
#: app's own in-app lesson notices (``core/training_features``), so that a run that books lessons is seen to send
#: nothing with them on.
TRAINING_SETTING = screens.LESSONS_SWITCH.setting
LESSON_NOTICES = "lesson_notices"
TRAINING_ON = ",".join(sorted({switch.feature for pack in all_packs() for switch in pack.SWITCHES
                               if switch.setting == TRAINING_SETTING} | {LESSON_NOTICES}))

HOLD_POLICY = "minor_sender_policy"           # COMMS_FEATURES: invitations are mailed after the route answers

SERVER_ROWS = "rows_a_server_stored_by_itself"   # a collection of this test's own (see the fixture)
SERVER_TASK = "a-task-a-server-stored-by-itself"

#: What the barn dashboard asks for as it opens (``frontend/src/pages/Dashboard.jsx``), besides the reads the check
#: makes: its summary, its setup card's progress and steps, the plan it shows, and its task list.
DASHBOARD_PAGE = ("/dashboard/summary", "/onboarding/progress", "/onboarding/steps", "/subscriptions/me", "/tasks")

MONTH_END = dt.date(2027, 1, 31)
CLOCK_CHANGE_DAY = dt.date(2027, 3, 14)      # clocks go forward at the barn

# Rows that look like sample rows and are not. They are in the database before the seed and must be there, unchanged,
# after the teardown.
LOOK_ALIKES = {
    "barns": [{"id": "barn_lookalike", "name": "named like the sample barn"}],
    "users": [{"id": "user_lookalike", "full_name": "named like a sample person", "demo_seed": True,
               "demo_seed_key": "an-older-seed"}],
    "horses": [{"id": "horse_lookalike", "name": "named like a sample horse", "barn_id": "barn_lookalike"}],
    "task_events": [{"id": "event_lookalike", "barn_id": "barn_lookalike", "event_type": "task.created",
                     "dispatched_at": "2026-01-01T00:00:00+00:00"}],
}


def _untagged(database):
    return teardown.snapshot(database, where={tags.TAG_FIELD: {"$ne": True}})

def _emptied(database) -> None:
    """The app's database with no row in it, the way the suite's own ``isolated_app_database`` leaves it. The
    session's app keeps its background jobs running (the notice dispatcher every few seconds, the task
    materializer), and they act on whatever rows earlier tests left behind. A comparison of every collection
    needs a database nobody else has work in.

    Only on this machine: the seed's own two locks must pass for the database, asked of the environment and then
    of the server, and it must not be the one remote database they let the seed write to."""
    env = {**os.environ, "DB_NAME": database.name, locks.SECOND_SETTING: database.name}
    assert locks.refusal(env) is None and database.name != locks.STAGING_DATABASE, (
        "this module empties the app's database, so it runs only against a MongoDB on this machine")
    # And of the server itself: a port on this machine can lead to a server somewhere else.
    locks.require_server_unlocked(env, database.client.list_database_names())
    for name in database.list_collection_names():
        if not name.startswith("system."):
            database[name].delete_many({})


@pytest.fixture(scope="module")
def seeded(app_client, mongo_client):
    """Two seed runs (see the module's words), then the barn left in place."""
    from core.db import db as app_db

    database = mongo_client[app_db.name]
    sheet = json.loads(FIXTURE.read_text())
    second_sheet = copy.deepcopy(sheet)
    second_sheet["a_key_the_seed_does_not_know"] = {"anything": [1, 2, 3]}
    second_sheet["people"][0]["a_field_the_seed_does_not_know"] = "ignored"
    second_sheet["horses"][0]["a_field_the_seed_does_not_know"] = ["ignored"]
    # Beside a horse's hooves, and inside its feed and turnout, an unknown key is ignored too. Only under hooves is
    # every key accounted for.
    shod = next(row for row in second_sheet["horses"] if "hooves" in row and "feed" in row and "turnout" in row)
    shod["a_field_beside_its_hooves"] = True
    shod["feed"]["a_field_the_seed_does_not_know"] = "ignored"
    shod["turnout"]["a_field_the_seed_does_not_know"] = "ignored"

    with pytest.MonkeyPatch.context() as patch:
        # The switch the places pack names, on in the app for the whole module; each run is told separately
        # whether it is on in "the target".
        patch.setenv("FACILITY_FEATURES", "locations")
        # The switch the sale horse's and the owners' passport reads sit behind, on in both runs.
        patch.setenv(screens.PASSPORT_SWITCH.setting, screens.PASSPORT_SWITCH.feature)
        # The training packs' switches: lessons, the group lesson and the show, on in both runs.
        patch.setenv(TRAINING_SETTING, TRAINING_ON)
        # The app's staff-notes routes are off in both runs, whatever the shell says: care quirks are not recorded.
        patch.delenv(quirks.SETTING, raising=False)
        _emptied(database)                               # rows earlier tests left, a barn of an interrupted run
        for name, rows in LOOK_ALIKES.items():
            database[name].insert_many([dict(row) for row in rows])
        before = teardown.snapshot(database)

        env = {**os.environ, locks.SECOND_SETTING: database.name, settings.PASSWORD_SETTING: PASSWORD,
               settings.ADDRESS_DOMAINS_SETTING: FIXTURE_DOMAINS}
        first_cast = casting.build(sheet)
        first = running.seed(app_client, database, env, first_cast, clock.Anchor(MONTH_END))
        after_first = SimpleNamespace(untagged=_untagged(database), rows=dict(first.rows))
        after_first.lesson_notices = list(database.notifications.find({"event_type": {"$regex": "^lesson\\."}},
                                                                      {"_id": 0}))
        after_first.user_ids = {row["id"] for row in database.users.find(tags.TAG_FILTER, {"id": 1})}
        # Read now what the second run (the switch off) will not have.
        first_hands = Driver(app_client, first_cast.private_words())
        with tags.tagging(database.name):                # each sign-in stores a session row: tagged, so removed
            # The anchor is pinned on another day than the one the app's clock is on, so the reads that follow
            # the app's clock are not made (``today=False``).
            after_first.problems = screens.problems(first_hands, first_cast, lambda key: PASSWORD,
                                                    screens.row_reads(screens.supplied_rows()), env, today=False)
            after_first.outdoor_problems = screens.outdoor_problems(first_hands, first_cast, lambda key: PASSWORD, env)
        after_first.reads_off = list(first.reads_off)
        after_first.horse_ids = {row["name"]: row["id"] for row in database.horses.find(tags.TAG_FILTER)}
        after_first.locations = {row["id"]: row for row in database.facility_locations.find(tags.TAG_FILTER, {"_id": 0})}
        after_first.placements = list(database.facility_placements.find(tags.TAG_FILTER, {"_id": 0}))
        # Taken again: the reads above signed in, which must add tagged rows only, and the second run removes
        # those along with the seed's.
        after_first.untagged = _untagged(database)
        after_first.rows = teardown.count_tagged(database)
        after_first.barns = sorted(row["id"] for row in database.barns.find(tags.TAG_FILTER, {"id": 1}))
        after_first.makers = sorted(kept.kept_accounts(database))

        # A capture, as the screenshots are taken: each sample person signs in again, outside the seed's tagging,
        # and opens the screens on the list (the reads the check makes for each supplied row and each home) and the
        # barn dashboard, with what that page asks for besides. Nothing it stores carries the tag.
        capture = Driver(app_client, first_cast.private_words())
        with sends.nothing_leaves():
            after_first.capture_problems = screens.problems(
                capture, first_cast, lambda key: PASSWORD,
                screens.home_reads(first_cast) + screens.row_reads(screens.supplied_rows()), env, today=False)
            after_first.dashboard = {}
            for person in first_cast.sign_ins():
                session = (capture.as_(person.key) if capture.signed_in(person.key)
                           else capture.sign_in(person.key, person.email, PASSWORD))
                after_first.dashboard[person.key] = [session.request("GET", path, expect=()).status_code
                                                     for path in DASHBOARD_PAGE]
        after_first.captured = {name: [row for row in rows if row not in after_first.untagged.get(name, [])]
                                for name, rows in _untagged(database).items()}
        after_first.captured = {name: rows for name, rows in after_first.captured.items() if rows}
        after_first.progress = [(row["user_id"], tags.is_tagged(row))
                                for row in database.onboarding_progress.find({"barn_id": {"$in": after_first.barns}})]

        # A server that ran against the first barn would have stored rows of its own for it. Three rows stand in
        # for them, with no tag. A task in the first barn, which a refresh keeps: the sweep takes it, and the
        # second run then finds the barn empty. In a collection of this test's own, outside the sweep: one row
        # that names one of the barn's accounts and one that names another barn. They are taken away again once
        # the second run has counted them.
        first_barn = kept.makers(database)["first"].barn_id
        database.tasks.insert_one({"id": SERVER_TASK, "barn_id": first_barn, "title": "A server's own task"})
        database[SERVER_ROWS].insert_many([{"user_id": database.users.find_one(tags.TAG_FILTER)["id"]},
                                           {"barn_id": "barn_lookalike"}])

        env_off = {key: value for key, value in env.items() if key != "FACILITY_FEATURES"}
        # The second run also has the app's invitation hold policy on. An invitation's letter is then composed
        # after the route has answered, and the seed must still find the link in it.
        patch.setenv("COMMS_FEATURES", HOLD_POLICY)
        cast = casting.build(second_sheet)
        # What the run's check before the fill (``run.require_kept_empty``) finds in each kept barn.
        held, checked = teardown.holds, []

        def holds(database_, barn_id):
            found = held(database_, barn_id)
            checked.append((barn_id, found))
            return found
        patch.setattr(teardown, "holds", holds)
        second = running.seed(app_client, database, env_off, cast, clock.Anchor(CLOCK_CHANGE_DAY))
        patch.setattr(teardown, "holds", held)
        after_first.checked = checked
        assert database[SERVER_ROWS].count_documents({}) == 2, "the seed removed none of them"
        assert database.tasks.count_documents({"id": SERVER_TASK}) == 0, "the sweep took the server's task"
        database[SERVER_ROWS].drop()
        # What the capture stored and the refresh did not take: no refresh takes the audit trail, and a kept barn
        # maker's session is left to expire. Counted as the run counts what it leaves, then taken away like the
        # server's rows, so that every collection can be compared below.
        sample = {"barn_id": set(after_first.barns), "user_id": after_first.user_ids}
        after_first.capture_left = {name: [row for row in rows if database[name].count_documents({"_id": row["_id"]})]
                                    for name, rows in after_first.captured.items()}
        after_first.capture_left = {name: rows for name, rows in after_first.capture_left.items() if rows}
        after_first.capture_counted = {
            name: count for name, count in (
                (name, sum(1 for row in rows if any(isinstance(row.get(field), str) and row[field] in ids
                                                    for field, ids in sample.items())))
                for name, rows in after_first.capture_left.items()) if count}
        for name, rows in after_first.capture_left.items():
            database[name].delete_many({"_id": {"$in": [row["_id"] for row in rows]}})

        state = SimpleNamespace(database=database, before=before, first=first, after_first=after_first,
                                second=second, cast=cast, env=env_off, client=app_client, removed=None)

        def remove():
            if state.removed is None:
                state.removed = running.remove(database, env_off, everything=True)
            return state.removed
        state.remove = remove
        try:
            yield state
        finally:
            remove()
            _emptied(database)


@pytest.fixture(scope="module")
def hands(seeded):
    return Driver(seeded.client, seeded.cast.private_words())


def _as(hands, seeded, role):
    """A session for the first person of the cast who signs in with ``role``."""
    person = next(entry for entry in seeded.cast.sign_ins() if entry.role == role)
    if not hands.signed_in(person.key):
        with tags.tagging(seeded.database.name):         # a sign-in stores a session row: tagged, so it is removed
            hands.sign_in(person.key, person.email, PASSWORD)
    return hands.as_(person.key)


# ---- the tag ---------------------------------------------------------------------------------------------

def test_every_pack_was_built_by_the_first_run(seeded):
    """Every pack but the one behind the app's staff-notes routes, which are off in this module."""
    assert seeded.first.built == [pack.NAME for pack in all_packs() if pack is not quirks]
    assert seeded.first.off == {quirks.NAME: [quirks.SETTING]} and seeded.first.rows_off == []


def test_every_row_the_seed_stored_carries_the_tag(seeded):
    """Whatever was untagged before the seed is what is untagged after it, row for row: the seed added no row
    without the tag and changed none that lacked it."""
    assert seeded.after_first.untagged == seeded.before
    assert _untagged(seeded.database) == seeded.before
    assert sum(seeded.after_first.rows.values()) > 0


def test_the_seed_wrote_to_no_row_it_did_not_make(seeded):
    assert seeded.first.foreign == {} and seeded.second.foreign == {}


def test_every_tagged_row_carries_the_version_and_the_older_seeds_exclusion_field(seeded):
    for name in seeded.second.rows:
        wrong = seeded.database[name].count_documents({
            tags.TAG_FIELD: True, "$or": [{tags.VERSION_FIELD: {"$ne": tags.tag_fields()[tags.VERSION_FIELD]}},
                                          {tags.EXCLUSION_FIELD: {"$ne": True}}]})
        assert wrong == 0, name


# ---- nothing is sent -------------------------------------------------------------------------------------

def test_the_seed_sent_nothing(seeded):
    """No outbound path was tried, and every letter the app composed was held, not sent."""
    for report in (seeded.first, seeded.second):
        assert report.held["refused"] == []
        assert sum(report.held["mail_not_sent"].values()) > 0       # the invitations, composed and held
        assert report.notices_waiting == 0


def test_no_notice_of_the_seeds_is_left_for_a_server_to_deliver(seeded):
    events = seeded.database[sends.NOTICE_COLLECTION]
    assert events.count_documents(tags.TAG_FILTER) > 0
    assert events.count_documents({**tags.TAG_FILTER, "dispatched_at": {"$exists": False}}) == 0
    assert events.count_documents({**tags.TAG_FILTER, "dispatch_claim": {"$exists": True}}) == 0
    channels = {channel for row in events.find(tags.TAG_FILTER, {"dispatched_channels": 1})
                for channel in row.get("dispatched_channels") or []}
    assert channels <= {"inbox"}
    assert seeded.second.notices_settled == events.count_documents(tags.TAG_FILTER)


def test_with_lesson_notices_on_the_app_writes_in_app_lesson_notices_to_sample_people_only(seeded):
    """``lesson_notices`` is on in this run: the app wrote its in-app notices for the lessons the seed booked, each
    to a sample person, each tagged, and the seed sent nothing with them (``test_the_seed_sent_nothing``)."""
    assert LESSON_NOTICES in TRAINING_ON.split(",")
    written = seeded.after_first.lesson_notices
    assert written, "no lesson notice was written with lesson_notices on"
    assert {row.get("user_id") for row in written} <= seeded.after_first.user_ids
    assert all(row.get(tags.TAG_FIELD) is True for row in written)


def test_every_sample_person_has_mail_push_and_text_notices_off(seeded):
    users = {row["id"] for row in seeded.database.users.find(tags.TAG_FILTER, {"id": 1})}
    assert len(users) == len(seeded.cast.sign_ins())
    preferences = {row["user_id"]: row for row in seeded.database.notification_preferences.find(tags.TAG_FILTER)}
    assert set(preferences) == users
    for row in preferences.values():
        assert row["email_enabled"] is False and row["push_enabled"] is False and row["digest_enabled"] is False
        assert row.get("sms_enabled") is False and row.get("sms_consent_status") == "not_opted_in"
        assert row.get("inbox_enabled") is True


def test_the_owner_digests_have_something_to_say_and_mail_no_sample_person(seeded, monkeypatch):
    """A server on the target runs the owner daily digest and the weekly recap on its own schedule, over the barn the
    seed left. With the app's owner-update email on, the daily digest has something for a sample owner (the owner
    updates the seed published among it) and so does the weekly recap, and every pass, daily and weekly, holds each
    of them by that person's own Email and digest switches, which the seed turned off. Nothing is mailed and no row
    is added. The report names both jobs."""
    import owner_digest
    from core.db import db as app_db
    from core.minor_communication import HELD_SWITCHED_OFF

    features = {part.strip() for part in os.environ.get("COMMS_FEATURES", "").split(",") if part.strip()}
    monkeypatch.setenv("COMMS_FEATURES", ",".join(sorted(features | {"owner_update_email", "dispatch_ledger"})))
    letters = []

    async def send(**letter):
        letters.append(letter)
        return {"status": "sent"}

    owners = [row["id"] for row in seeded.database.users.find({**tags.TAG_FILTER, "role": "horse_owner"}, {"id": 1})]
    assert owners

    async def passes():
        mailer = {"send": send}
        said = {owner: await owner_digest.send_digest_to_owner(app_db, mailer, owner, dry_run=True) for owner in owners}
        recap = {owner: await owner_digest.send_weekly_recap_to_owner(app_db, mailer, owner, dry_run=True)
                 for owner in owners}
        daily = await owner_digest.run_daily_digest_pass(app_db, mailer)
        weekly = await owner_digest.run_weekly_recap_pass(app_db, mailer)
        held = {owner: await owner_digest.send_digest_to_owner(app_db, mailer, owner, recurring=True)
                for owner in owners}
        held_weekly = {owner: await owner_digest.send_weekly_recap_to_owner(app_db, mailer, owner, recurring=True)
                       for owner in owners}
        return said, recap, daily, weekly, held, held_weekly

    # Counts every row the passes insert and every write that reaches a row the seed did not tag. A write to one of
    # the seed's own rows is not counted; a pass that mailed would log the send, and ``letters`` shows none was sent.
    with tags.tagging(seeded.database.name) as tally:
        said, recap, daily, weekly, held, held_weekly = seeded.client.portal.call(passes)
    assert letters == [] and daily["sent"] == 0 and weekly["sent"] == 0
    assert tally.tagged == {} and tally.foreign == {}
    with_something = [owner for owner, answer in said.items() if answer["reason"] == "dry_run"]
    assert any(said[owner]["preview"]["payload"].get("owner_updates") for owner in with_something), (
        "the daily digest had no owner update for any sample owner, so this shows nothing")
    for owner in with_something:
        assert held[owner]["sent"] is False and held[owner]["reason"] == HELD_SWITCHED_OFF
    weekly_something = [owner for owner, answer in recap.items() if answer["reason"] == "dry_run"]
    assert weekly_something, "the weekly recap had nothing for any sample owner, so this shows nothing"
    for owner in weekly_something:
        assert held_weekly[owner]["sent"] is False and held_weekly[owner]["reason"] == HELD_SWITCHED_OFF
    for report in (seeded.first, seeded.second):
        assert sends.SCHEDULED_JOBS in report.lines()


def test_the_auto_nudge_would_mail_each_invited_barn_manager_and_no_switch_of_theirs_holds_it(seeded):
    """A server on the target runs the auto-nudge every day (``core/lifespan``, off with DISABLE_AUTO_NUDGES). It
    mails each person whose setup record is not complete once it has been untouched for three days, and the app
    starts such a record for a barn manager who accepts an invitation (``routes/invites.py``). For an adult the
    nudge goes to their own address whatever their Email switch says (``minor_communication.notice_addresses``).
    Read only: this takes ``send_nudges``' own steps without calling it, since a send writes. The candidates are asked
    for as if three days had passed, none is in a cooldown, and nobody is mailed."""
    import server
    from core.db import db as app_db
    from core.minor_communication import notice_addresses

    candidates = server._reports_router._reports_helpers["nudge_candidates"]
    sample = {row["id"]: row for row in seeded.database.users.find(tags.TAG_FILTER, {"_id": 0, "id": 1, "email": 1})}

    async def read():
        found = [row for row in await candidates(0, None, 24) if row["user_id"] in sample]
        routed = {row["user_id"]: await notice_addresses(
                      app_db, user_id=row["user_id"], address=row["email"], template="onboarding_nudge",
                      source={"kind": "onboarding_nudge", "id": row["user_id"]})
                  for row in found}
        return found, routed

    with tags.tagging(seeded.database.name) as tally:
        found, routed = seeded.client.portal.call(read)
    assert tally.tagged == {} and tally.foreign == {}
    managers = {person.email.lower() for person in seeded.cast.sign_ins() if person.role == "barn_manager"}
    assert managers and {row["email"].lower() for row in found} == managers
    assert [row["will_skip_reason"] for row in found] == [None] * len(found)
    for row in found:
        preferences = seeded.database.notification_preferences.find_one({"user_id": row["user_id"]}, {"_id": 0})
        assert preferences["email_enabled"] is False
        assert [delivery["address"] for delivery in routed[row["user_id"]]["deliveries"]] == [row["email"]]
    for report in (seeded.first, seeded.second):
        assert sends.SCHEDULED_JOBS in report.lines() and "DISABLE_AUTO_NUDGES" in sends.SCHEDULED_JOBS


def test_the_look_alike_notice_was_left_alone(seeded):
    row = seeded.database.task_events.find_one({"id": "event_lookalike"})
    assert row["dispatched_at"] == "2026-01-01T00:00:00+00:00" and "dispatch_claim" not in row


# ---- the sign-ins ----------------------------------------------------------------------------------------

def test_each_person_who_signs_in_reaches_their_home(seeded, hands):
    with tags.tagging(seeded.database.name):
        found = screens.problems(hands, seeded.cast, lambda key: PASSWORD, screens.home_reads(seeded.cast))
    assert found == []


def test_the_reads_behind_each_supplied_screen_hold_what_it_shows(seeded, hands):
    """With the packs' family switches, the training switches and the passport's on (the first run) each read of each supplied row is made
    and holds what it shows. With the facility map's switch off (the second run) its reads are listed as not made, and the rest still
    hold. The app's staff-notes routes are off in both runs, so the one read of a horse's staff notes is listed as
    not made in both."""
    assert screens.supplied_rows() == [1, 2, 3, 4, 5, 12]
    notes_off = [f"row 4: barn_manager GET /horses/{{horse}}/staff-notes: off or missing in this environment: "
                 f"{quirks.SETTING}"]
    assert seeded.after_first.problems == [] and seeded.after_first.reads_off == notes_off
    reads = screens.row_reads(screens.supplied_rows())
    with tags.tagging(seeded.database.name):
        found = screens.problems(hands, seeded.cast, lambda key: PASSWORD, reads, seeded.env, today=False)
    assert found == []
    assert len(screens.reads_off(reads, seeded.env)) == len(screens.screen(12).reads) + len(notes_off)


def test_each_sign_in_holds_the_app_role_its_cast_role_means(seeded, hands):
    made_a_barn = {casting.CREATES_FIRST_BARN, casting.CREATES_SECOND_BARN}
    with tags.tagging(seeded.database.name):
        for person in seeded.cast.sign_ins():
            session = (hands.as_(person.key) if hands.signed_in(person.key)
                       else hands.sign_in(person.key, person.email, PASSWORD))
            me = session.get("/auth/me")
            # The app makes a barn's creator its manager; everyone else holds the role they were invited as.
            assert me["role"] == ("barn_manager" if person.arrives in made_a_barn else person.app_role), person.role


def test_a_person_who_does_not_sign_in_has_no_account(seeded, hands):
    quiet = [person for person in seeded.cast.people if not person.signs_in]
    assert quiet
    for person in quiet:
        assert seeded.database.users.count_documents({"full_name": person.display_name}) == 0
        if person.email:
            assert seeded.database.users.count_documents({"email": person.email.lower()}) == 0
            with tags.tagging(seeded.database.name):     # the app counts a failed sign-in: tagged, so it is removed
                answer = seeded.client.post("/api/auth/login", json={"email": person.email, "password": PASSWORD})
            assert answer.status_code in (400, 401)


def test_a_child_rider_is_a_profile_under_the_guardians_account_and_a_rider_record_tied_to_it(seeded):
    """The profile carries no date of birth. Where the child rides, the lessons pack ties a rider record to it,
    with the file's age and no date of birth either."""
    children = seeded.cast.arriving(casting.GUARDED_RIDER)
    assert children
    for child in children:
        profile = seeded.database.student_profiles.find_one({**tags.TAG_FILTER, "display_name": child.display_name})
        assert profile is not None and profile.get("birthdate") is None
        guardian = seeded.database.users.find_one({"email": seeded.cast.person(child.guardian).email.lower()})
        link = seeded.database.guardian_links.find_one({"student_profile_id": profile["id"]})
        assert link["guardian_user_id"] == guardian["id"] and link["status"] == "active"
        riders = list(seeded.database.riders.find({**tags.TAG_FILTER, "full_name": child.display_name}))
        if child.rides:
            assert [(row["student_profile_id"], row["age"], row.get("birthdate")) for row in riders] == [
                (profile["id"], child.age, None)]
        else:
            assert riders == []
    assert any(child.rides for child in children), "the fixture has a child who rides"


def test_the_two_barns_exist_and_the_second_has_no_horses(seeded, hands):
    names = {row["name"] for row in seeded.database.barns.find(tags.TAG_FILTER)}
    assert names == {seeded.cast.barn_name, seeded.cast.second_barn_name}
    second = _as(hands, seeded, seeded.cast.arriving(casting.CREATES_SECOND_BARN)[0].role)
    assert second.get("/horses") == []


# ---- the barn, against the cast --------------------------------------------------------------------------

def test_the_horses_are_the_casts_with_their_details_and_owners(seeded, hands):
    cast = seeded.cast
    listed = {row["name"]: row for row in _as(hands, seeded, "barn_manager").get("/horses")}
    assert sorted(listed) == sorted(horse.name for horse in cast.horses)
    owner_ids = {}
    for person in cast.people:
        if person.signs_in and person.email:
            owner_ids[person.key] = seeded.database.users.find_one({"email": person.email.lower()})["id"]
        elif person.arrives == casting.OWNER_RECORD:
            owner_ids[person.key] = seeded.database.owners.find_one({"full_name": person.display_name})["id"]
    for horse in cast.horses:
        row = listed[horse.name]
        assert row["owner_id"] == owner_ids[horse.owner]
        assert row["stall"] == horse.stall
        assert row.get("barn_name") == horse.barn_name and row.get("breed") == horse.breed
        assert row.get("color") == horse.colour and row.get("discipline") == horse.discipline
        assert row.get("age") == (None if horse.age is None else int(horse.age))
        assert row.get("height_hands") == horse.height_hh
        assert row.get("feed_plan")
        assert bool(row.get("turnout_group")) == (horse.lives_in == layout.STALL)
        stored = seeded.database.horses.find_one({"id": row["id"]})
        assert stored.get("sex") == (horse.sex if horse.sex not in (None, herd.TO_CONFIRM) else None)


def test_the_stall_board_shows_the_casts_stalls(seeded, hands):
    cast = seeded.cast
    records = [row["data"] for row in _as(hands, seeded, "barn_manager").get("/feature-modules/stall-map")["records"]]
    by_status = {}
    for data in records:
        by_status.setdefault(data["status"], {})[data["stall_id"]] = data
    assert sorted(by_status["occupied"]) == sorted(cast.stalls_filled())
    assert sorted(by_status["hold"]) == sorted(cast.stalls_on_hold())
    assert set(by_status) == {"occupied", "hold"}
    for horse in cast.stalled():
        assert by_status["occupied"][horse.stall]["horse_name"] == horse.name
    # A horse that lives outdoors has no entry on the board, under its own name or its place's.
    assert not {data.get("horse_name") for data in records} & {horse.name for horse in cast.outdoors()}
    assert not {data["stall_id"] for data in records} & {place.name for place in layout.OUTDOOR_PLACES}
    for stall, reason in cast.holds:
        assert by_status["hold"][stall]["notes"] == reason
    # An empty stall has no entry: that is how the board shows it open.
    assert not {data["stall_id"] for data in records} & set(cast.stalls_empty())
    places_on_board = {(data["row"], data["column"]) for data in records}
    assert len(places_on_board) == len(records)
    assert all(1 <= row <= grounds.BOARD_ROWS and 1 <= column <= grounds.BOARD_COLUMNS
               for row, column in places_on_board)


def test_the_building_is_recorded(seeded, hands):
    rows = _as(hands, seeded, "barn_manager").get("/locations")
    by_type = {}
    for row in rows:
        by_type.setdefault(row["type"], []).append(row["name"])
    outdoor = {}
    for place in layout.OUTDOOR_PLACES:
        outdoor.setdefault(layout.OUTDOOR_APP_KIND[place.kind], []).append(place.name)
    assert sorted(by_type["stall"]) == sorted(layout.stalls())
    # The six turnout paddocks, and the dry lot, which the app can only record as a paddock.
    assert sorted(by_type["paddock"]) == sorted(list(layout.PADDOCKS) + outdoor["paddock"])
    assert sorted(by_type["pasture"]) == sorted(outdoor["pasture"])
    assert sorted(by_type["arena"]) == sorted(layout.ARENAS)
    for room, kind in layout.ROOMS:
        assert by_type[kind] == [room]


def test_every_horse_has_an_emergency_contact_a_turnout_group_and_a_feed_plan(seeded, hands):
    cast = seeded.cast
    manager = _as(hands, seeded, "barn_manager")
    contacts = {row["data"]["horse_name"]: row["data"]
                for row in manager.get("/feature-modules/emergency-contacts")["records"]}
    turnout = manager.get("/feature-modules/pasture-schedule")["records"]
    out_together = [name for row in turnout for name in row["data"]["horse_names"].split(", ")]
    # Only horses that live in a stall are turned out in a group; one that lives outdoors is in none.
    assert sorted(out_together) == sorted(horse.name for horse in cast.stalled())
    today = manager.get("/tasks/today")
    fed = {horse_id for group in today["groups"].values() for task in group if task["category"] == "feed"
           for horse_id in task["linked_horse_ids"]}
    ids = {row["name"]: row["id"] for row in manager.get("/horses")}
    for horse in cast.horses:
        owner = cast.person(horse.owner)
        assert contacts[horse.name]["person_name"] == owner.display_name
        assert contacts[horse.name]["phone"] == owner.phone
        assert ids[horse.name] in fed


def test_a_horse_goes_out_where_the_cast_says_and_by_the_seeds_own_deal_where_it_does_not(seeded, hands):
    """The turnout board and the horse list, as the app reads them back. A horse with a turnout of its own is in
    a group with the horses it names, at the outdoor place it names, by day or by night. Every other stalled
    horse is in a day group at one of the turnout paddocks."""
    cast = seeded.cast
    manager = _as(hands, seeded, "barn_manager")
    blocks = [row["data"] for row in manager.get("/feature-modules/pasture-schedule")["records"]]
    block_of = {name: block for block in blocks for name in block["horse_names"].split(", ")}
    listed = {row["name"]: row for row in manager.get("/horses")}
    given = [horse for horse in cast.stalled() if horse.turnout is not None]
    assert given and {horse.turnout.when for horse in given} == set(casting.TURNOUT_WHEN)
    for horse in cast.stalled():
        block, row = block_of[horse.name], listed[horse.name]
        assert row["turnout_group"] == block["group_name"]
        if horse.turnout is None:
            assert block["pasture"] in layout.PADDOCKS
            assert row["turnout_schedule"] == herd.TURNOUT_SCHEDULE
            assert (block["start_time"], block["end_time"]) == herd.TURNOUT_HOURS
            continue
        assert block["pasture"] == horse.turnout.place and block["pasture"] not in layout.PADDOCKS
        assert set(block["horse_names"].split(", ")) == {horse.name, *horse.turnout.companions}
        assert row["turnout_schedule"] == horse.turnout.when
        assert (block["start_time"], block["end_time"]) == herd.HOURS[horse.turnout.when]
    labels = [block["group_name"] for block in blocks]
    assert len(set(labels)) == len(labels)


def test_a_horse_is_fed_what_the_cast_says_and_one_of_the_barns_rations_where_it_does_not(seeded, hands):
    """The horse's own feed page, as the app reads it back: the meals it is on, and each meal's ration. Every
    text of a horse's own feed is on that page in the file's words; nothing is dropped."""
    cast = seeded.cast
    manager = _as(hands, seeded, "barn_manager")
    ids = {row["name"]: row["id"] for row in manager.get("/horses")}
    own = [horse for horse in cast.horses if horse.feed is not None]
    assert own
    special = cast.part_horse(herd.SPECIAL_FEED)
    fed = herd.rations(herd.on_special_ration(special))
    for horse in cast.horses:
        page = manager.get(f"/horses/{ids[horse.name]}/feed")
        on = [meal for meal in page["meals"] if meal["on_schedule"]]
        assert sorted(meal["meal"] for meal in on) == sorted(herd.MEALS)
        # The page lists every meal the barn describes, the other horses' own meals among them (a listed gap).
        assert len(page["meals"]) == (len(fed) + len(own)) * len(herd.MEALS)
        if horse.feed is None:
            # The rations are dealt in turn down the file, but for the horse the cast names for the special
            # feed. The page holds this horse's and no other ration's grain.
            if special is not None and horse.name == special.name:
                ration = herd.SPECIAL_RATION
            else:
                ration = herd.RATIONS[cast.horses.index(horse) % len(herd.RATIONS)]
            others = [other["grain_type"] for other in fed if other is not ration]
            assert page["feed_plan"] == herd.feed_plan_text(ration)
            for meal in on:
                assert ration["hay_type"] in meal["ration"] and ration["grain_type"] in meal["ration"]
                assert not [grain for grain in others if grain in meal["ration"]]
            continue
        for meal in on:
            for text in (horse.feed.hay, getattr(horse.feed, meal["meal"]), *horse.feed.supplements):
                assert text in meal["ration"]
        for text in (horse.feed.hay, horse.feed.morning, horse.feed.evening, *horse.feed.supplements):
            assert text in page["feed_plan"]
    # A horse's own meals are its own: no other horse is on them.
    own_meals = {}
    for horse in own:
        page = manager.get(f"/horses/{ids[horse.name]}/feed")
        own_meals[horse.name] = {meal["feed_template_id"] for meal in page["meals"] if meal["on_schedule"]}
    names = sorted(own_meals)
    for index, name in enumerate(names):
        for other in names[index + 1:]:
            assert not own_meals[name] & own_meals[other]


def test_an_owner_who_signs_in_sees_their_own_horses(seeded, hands):
    cast = seeded.cast
    owners = [person for person in cast.sign_ins() if person.role == "horse_owner"]
    assert owners
    with tags.tagging(seeded.database.name):
        for person in owners:
            session = (hands.as_(person.key) if hands.signed_in(person.key)
                       else hands.sign_in(person.key, person.email, PASSWORD))
            mine = sorted(row["name"] for row in session.get("/owner/horses")["items"] if row.get("owned"))
            assert mine == sorted(horse.name for horse in cast.horses_of(person.key))


def test_every_phone_number_stored_is_one_the_cast_gave(seeded):
    given = {person.phone for person in seeded.cast.people if person.phone}
    stored = {row.get("phone") for name in ("users", "owners") for row in seeded.database[name].find(tags.TAG_FILTER)}
    stored |= {row["data"]["phone"] for row in seeded.database.emergency_contacts.find(tags.TAG_FILTER)}
    assert stored - {None} <= given


def test_each_barns_creator_gave_the_casts_address_state_and_country(seeded):
    """Every value the sign-up requires is the file's: the address, state and country of the barn the person
    creates. Nobody else is asked for one, so nobody else holds one."""
    cast = seeded.cast
    given = {
        cast.arriving(casting.CREATES_FIRST_BARN)[0].key: (cast.address, cast.state, cast.country, cast.barn_name),
        cast.arriving(casting.CREATES_SECOND_BARN)[0].key: (cast.second_address, cast.second_state,
                                                            cast.second_country, cast.second_barn_name),
    }
    for person in cast.sign_ins():
        row = seeded.database.users.find_one({"email": person.email.lower()})
        if person.key in given:
            address, state, country, barn_name = given[person.key]
            assert (row["country"], row["state"]) == (country, state) == people.where(cast, person)
            assert row["profile"]["facility_address"] == address
            assert row["profile"]["facility_name"] == barn_name
        else:
            assert row.get("country") is None and row.get("state") is None
    # The town is in the file and is not read: it is nobody's address, state or country.
    town = json.loads(FIXTURE.read_text())["barn"]["town"]
    assert town not in {row.get(key) for row in seeded.database.users.find(tags.TAG_FILTER)
                        for key in ("country", "state", "location")}


# ---- the horses that live outdoors -----------------------------------------------------------------------

def _instant(value):
    """A stored date as an instant, whichever way the app stored it."""
    moment = value if isinstance(value, dt.datetime) else dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.timezone.utc)


def test_the_outdoor_places_are_locations_of_the_kind_the_app_has(seeded):
    """Seen after the first run, with the switch on. A pasture is a pasture; the dry lot is a paddock, named as
    the building names it."""
    by_name = {row["name"]: row for row in seeded.after_first.locations.values()}
    for place in layout.OUTDOOR_PLACES:
        assert by_name[place.name]["kind"] == layout.OUTDOOR_APP_KIND[place.kind]
    assert not {row["kind"] for row in by_name.values()} & {layout.DRY_LOT}


def test_a_horse_that_lives_outdoors_is_placed_where_the_cast_says_with_both_dates_off_the_anchor(seeded):
    cast, first = seeded.cast, seeded.after_first
    assert cast.outdoors(), "the fixture has horses that live outdoors"
    start, end = (_instant(text) for text in outdoors.interval(clock.Anchor(MONTH_END)))
    by_horse = {}
    for row in first.placements:
        by_horse.setdefault(row["horse_id"], []).append(row)
    for horse in cast.outdoors():
        (row,) = by_horse[first.horse_ids[horse.name]]
        place = first.locations[row["location_id"]]
        assert place["name"] == horse.place
        assert place["kind"] == layout.OUTDOOR_APP_KIND[horse.lives_in]
        assert row["state"] == outdoors.APPROVED
        assert (_instant(row["start"]), _instant(row["end"])) == (start, end)
    # A horse that lives in a stall is placed nowhere by the seed.
    assert set(by_horse) == {first.horse_ids[horse.name] for horse in cast.outdoors()}
    assert not any("waiting for approval" in line for line in seeded.first.lines())


def test_where_the_outdoor_horses_are_shown_is_in_order_with_the_switch_on_and_with_it_off(seeded, hands):
    """On: no stall on the horse list and an approved placement at the cast's place on the location board. Off:
    no stall on the horse list, and the board is not asked."""
    assert seeded.after_first.outdoor_problems == []
    with tags.tagging(seeded.database.name):
        assert screens.outdoor_problems(hands, seeded.cast, lambda key: PASSWORD, seeded.env) == []


def test_with_the_switch_off_an_outdoor_horse_is_placed_nowhere_and_is_never_put_in_a_stall(seeded, hands):
    """The second run. The horse's place is a gap: no placement, no stall, and no outdoor place's name in a
    stall field. It still has its feed plan and its emergency contact (asserted for every horse above)."""
    cast = seeded.cast
    assert seeded.database.facility_placements.count_documents(tags.TAG_FILTER) == 0
    assert outdoors.NAME not in seeded.second.built
    outdoor_names = {place.name for place in layout.OUTDOOR_PLACES}
    listed = {row["name"]: row for row in _as(hands, seeded, "barn_manager").get("/horses")}
    for horse in cast.outdoors():
        assert listed[horse.name]["stall"] is None and not listed[horse.name].get("turnout_group")
        stored = seeded.database.horses.find_one({"id": listed[horse.name]["id"]})
        assert not stored.get("stall") and not stored.get("stall_id")
    assert not {row.get("stall") for row in listed.values()} & outdoor_names


# ---- the second run --------------------------------------------------------------------------------------

def test_a_second_run_sweeps_the_servers_task_from_the_kept_barn_and_counts_the_rows_it_leaves(seeded):
    """Rows a running server stored for the first barn carry no tag. The refresh the second run starts with sweeps
    the server's task from the barn it keeps, and the run then finds that barn holding nothing of its own and fills
    it. Of the rest, it counts those that name a sample barn or account, by collection, and says nothing else of
    them; the row that names another barn is not counted. (The capture's rows are swept and counted with them; see
    the next test.)"""
    assert seeded.first.left_first == {} and seeded.first.swept_first == {}
    # Swept: the server's task; the makers' setup progress the capture stored; and the capture's sessions of every
    # account the refresh removed, one each: everyone who signs in but the two makers.
    makers = len(seeded.after_first.makers)
    others = len(seeded.cast.sign_ins()) - makers
    sessions = [row for row in seeded.after_first.captured[teardown.SESSIONS]
                if row["user_id"] not in seeded.after_first.makers]
    assert len(sessions) == others
    assert seeded.second.swept_first == {"tasks": 1, "onboarding_progress": makers, teardown.SESSIONS: others}
    left = dict(seeded.second.left_first)
    assert left.pop(SERVER_ROWS) == 1
    assert left == seeded.after_first.capture_counted, "nothing else is counted: not the row that names another barn"
    lines = seeded.second.lines()
    said = [line for line in lines if "the previous sample barn or one of its accounts" in line]
    assert len(said) == 2
    assert said[0].endswith(f"removed with it: {1 + makers + others} in 3 collections.")
    assert "  tasks: 1" in lines and f"  onboarding_progress: {makers}" in lines
    assert said[1].endswith(f"not removed: {1 + sum(left.values())} in {1 + len(left)} collections.")
    assert f"  {SERVER_ROWS}: 1" in lines


def test_a_captures_own_reads_leave_the_kept_barns_rows_the_refresh_sweeps_and_the_fill_finds_them_empty(seeded):
    """A capture signs in as each sample person outside the seed's tagging and opens the screens on the list: the
    reads the check makes for each supplied row and each home, and the barn dashboard with what that page asks for
    besides. The rows it stores that name a kept barn are each barn maker's setup progress for their barn. A maker
    made the barn and joined it by no invitation, so their first read of ``GET /onboarding/progress`` stores one,
    without the tag. Every other sample person joined by an invitation, whose acceptance stored their progress for
    the barn through the app's route, with the tag; their reads store none. The refresh the second run starts with
    sweeps the makers' rows, and the check before the fill finds each kept barn holding nothing."""
    first = seeded.after_first
    assert first.capture_problems == [], "the capture made every read the check makes, and each answered"
    # Those whose home is the dashboard opened it, and the app answered every read the page makes.
    homes = {role for role, reads in screens.HOMES.items() if any(read.path == DASHBOARD_PAGE[0] for read in reads)}
    opened = [first.dashboard[person.key] for person in seeded.cast.sign_ins() if person.role in homes]
    assert opened and all(codes == [200] * len(DASHBOARD_PAGE) for codes in opened), opened
    makers = first.makers
    assert len(makers) == len(people.MAKERS)
    barns = set(first.barns)
    held = {name: sum(1 for row in rows if row.get("barn_id") in barns or row.get("account_id") in barns)
            for name, rows in first.captured.items() if name not in teardown.NOT_HELD}
    assert {name: count for name, count in held.items() if count} == {"onboarding_progress": len(makers)}
    assert sorted(user for user, tagged in first.progress if not tagged) == makers
    assert any(user not in makers for user, tagged in first.progress), "the invited people's progress is there"
    assert all(tagged for user, tagged in first.progress if user not in makers)
    # Swept by the refresh, with the sessions of the accounts it removed; the check before the fill found nothing.
    assert seeded.second.swept_first.get("onboarding_progress") == len(makers)
    assert sorted(barn for barn, found in first.checked) == first.barns
    assert all(found == {} for barn, found in first.checked)
    # What no refresh takes: the capture's audit rows and the makers' own sessions, counted with the rows left.
    assert set(first.capture_left) <= {teardown.AUDIT, teardown.SESSIONS}
    assert sorted(row["user_id"] for row in first.capture_left.get(teardown.SESSIONS, [])) == makers


def test_the_run_says_which_of_a_horses_details_it_did_not_record(seeded):
    """Some horses carry a personality, nicknames and a care quirk. None is dropped silently: the app has no field
    for the first two, and with the staff-notes routes off in this target the quirks are counted and not written."""
    carried = [horse for horse in seeded.cast.horses if horse.personality or horse.nicknames]
    quirky = [horse for horse in seeded.cast.horses if horse.care_quirk]
    assert carried and quirky
    not_recorded = quirks.not_built(seeded.cast)
    assert len(not_recorded) == 1 and f": {len(quirky)} of {len(seeded.cast.horses)} horses" in not_recorded[0]
    for run in (seeded.first, seeded.second):
        assert herd.NOT_HELD in run.lines() and not_recorded[0] in run.lines()
        assert run.off[quirks.NAME] == [quirks.SETTING] and quirks.NAME not in run.built
        assert [name for name in run.built if name != quirks.NAME] == [
            pack.NAME for pack in all_packs() if pack.NAME in run.built], "the run went on with the other packs"
    assert seeded.database["horse_staff_notes"].count_documents({}) == 0
    # None of the three is written into some other field, of the horse's row or of any other row. (A horse's
    # hooves are recorded: they head its farrier visits' notes.)
    texts = set()
    for horse in seeded.cast.horses:
        texts.update((*horse.personality, *horse.nicknames))
        if horse.care_quirk:
            texts.add(horse.care_quirk)
    assert texts
    words = re.compile("|".join(rf"(?<!\w){re.escape(text)}(?!\w)" for text in sorted(texts)))
    for name in seeded.database.list_collection_names():
        for row in seeded.database[name].find({}):
            found = words.search(json.dumps(row, default=str))
            assert found is None, f"a detail the seed does not record is in a row of {name}"


def test_a_second_run_removes_the_first_but_the_barn_makers_and_builds_the_barn_again(seeded):
    """The refresh the second run starts with removes every tagged row of the first but what it keeps: each barn
    maker's account, the barn they made, their membership of it, the audit row of its creation (with no plan, none
    moved onto it), and the seed's record of them. The barns are the first run's, and every other row is made
    again."""
    removed, kept_rows = seeded.second.removed_first, seeded.second.kept_first
    assert {name: removed.get(name, 0) + kept_rows.get(name, 0) for name in seeded.after_first.rows} \
        == seeded.after_first.rows
    makers = len(people.MAKERS)
    assert kept_rows == {"account_memberships": makers, "audit_log": makers, "barns": makers, kept.COLLECTION: makers,
                         "users": makers}
    assert seeded.database.audit_log.count_documents({**tags.TAG_FILTER, "action": kept.MADE_AUDIT[0],
                                                      "barn_id": {"$in": seeded.after_first.barns}}) == makers
    assert sorted(row["id"] for row in seeded.database.barns.find(tags.TAG_FILTER, {"id": 1})) \
        == seeded.after_first.barns
    assert any(line.startswith("The barn makers' accounts and barns, kept for the next run") and
               line.endswith(f"{sum(kept_rows.values())} rows in {len(kept_rows)} collections.")
               for line in seeded.second.lines())
    assert seeded.database.horses.count_documents(tags.TAG_FILTER) == len(seeded.cast.horses)
    assert seeded.database.users.count_documents(tags.TAG_FILTER) == len(seeded.cast.sign_ins())


def test_each_run_is_anchored_on_the_day_it_was_given(seeded):
    assert seeded.first.anchor == MONTH_END.isoformat()
    assert seeded.second.anchor == CLOCK_CHANGE_DAY.isoformat()


def test_a_pack_whose_switch_is_off_is_not_built_and_its_rows_are_gaps(seeded):
    assert seeded.first.rows.get("facility_locations", 0) > 0
    switch = [str(switch) for switch in places.SWITCHES]
    assert seeded.second.off == {places.NAME: switch, outdoors.NAME: switch + [f"pack {places.NAME}"],
                                 quirks.NAME: [quirks.SETTING]}
    assert seeded.second.rows_off == list(places.ROWS)
    assert places.NAME not in seeded.second.built and outdoors.NAME not in seeded.second.built
    assert seeded.database.facility_locations.count_documents(tags.TAG_FILTER) == 0
    for name in (places.NAME, outdoors.NAME):
        assert any(name in line and "FACILITY_FEATURES=locations" in line for line in seeded.second.lines())


def test_a_cast_with_keys_the_seed_does_not_know_still_seeds(seeded):
    """The second run's cast carried an unknown top-level key, an unknown field on a person and on a horse, and
    one beside a horse's hooves and inside its feed and turnout."""
    assert seeded.second.built == [pack.NAME for pack in all_packs()
                                   if pack.NAME not in (places.NAME, outdoors.NAME, quirks.NAME)]


def test_the_seed_gets_through_the_invitations_with_the_apps_hold_policy_on(seeded):
    """The second run had the invitation hold policy on in the app. Every invitation's send was opened under it
    (the app marks each such send), every invited person still accepted, and no letter was mailed."""
    from core import invite_holds

    invited = seeded.cast.arriving(casting.INVITED)
    invitations = list(seeded.database.invites.find(tags.TAG_FILTER))
    assert invited and len(invitations) >= len(invited)
    for row in invitations:
        sends = row.get("sends") or []
        assert sends and all(send.get(invite_holds.MARKER) is True for send in sends)
    accepted = seeded.database.users.count_documents({**tags.TAG_FILTER,
                                                      "email": {"$in": [person.email for person in invited]}})
    assert accepted == len(invited)
    assert seeded.second.held["refused"] == []


def test_the_report_names_no_person_horse_or_barn(seeded):
    cast = seeded.cast
    words = "\n".join(seeded.first.lines() + seeded.second.lines() + gaps.lines()).lower()
    names = {cast.barn_name, cast.second_barn_name} | {horse.name for horse in cast.horses}
    for person in cast.people:
        names |= {value for value in (person.display_name, person.email, person.phone) if value}
    for name in names:
        assert not re.search(r"(?<!\w)" + re.escape(name.lower()) + r"(?!\w)", words)
    assert PASSWORD.lower() not in words


# ---- the teardown ----------------------------------------------------------------------------------------

def test_the_teardown_puts_every_collection_back_and_look_alikes_survive(seeded):
    """Every collection, compared before the seed and after the teardown. The look-alike rows were in the database
    before the seed, so they are part of ``before`` and must still be there."""
    removed = seeded.remove()
    assert sum(removed["rows"].values()) >= sum(seeded.second.rows.values())
    after = teardown.snapshot(seeded.database)
    assert after == seeded.before
    assert teardown.count_tagged(seeded.database) == {}
    for name, rows in LOOK_ALIKES.items():
        for row in rows:
            kept = seeded.database[name].find_one({"id": row["id"]}, {"_id": 0})
            assert kept == row, name
