"""A run that stops after the app made a barn and before the seed recorded it, measured against the app.

Where payment comes before access (``PAYWALL_GATE_ROLES`` names ``barn_owner``), one fixture, against the app's own
test database:

1. The first run signs the two barn makers up and stops cleanly at the barns' creation (402).
2. The test's administrator gives each a plan, between runs and outside the seed's tagging, as on a real target
   (``test_sample_barn_gate.py`` measures this flow whole).
3. The next run's creation of the first barn commits in the app and its reply is lost: the run stops there, with
   the seed's record of the first barn's maker still holding no barn.
4. The next run, with the same cast and settings: its refresh finds the barn the app made for that maker, records
   it and keeps it with the maker's membership and the barn's plan; the run makes the second barn only and builds
   everything else.
5. The record is put back as it was after step 3, and a second tagged barn naming the same maker as its creator is
   added: the rows no longer say which barn the maker made. A run, and a refresh on its own, each stop before
   anything is removed or written.
6. ``teardown --all`` then removes every tagged row.

The seed never changes a setting, writes a plan or a comp, or signs in as a platform administrator; every comp is
the test's. Expectations about people are read from the cast fixture. No person, horse or barn is named in a test
id.
"""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from scripts.sample_barn import cast as casting
from scripts.sample_barn import clock, kept, locks, settings, tags, teardown
from scripts.sample_barn import run as running
from scripts.sample_barn.driver import StepFailed
from scripts.sample_barn.packs import all_packs, intake, orders, people, quirks
from tests.test_sample_barn_gate import (ANCHOR, FIXTURE, FIXTURE_DOMAINS, GATE_SETTING, GATED_ROLES, LEFT_OFF,
                                         PASSWORD, TRAINING_ON, TRAINING_SETTING, _administrator, _creations, _emptied,
                                         _run, _untagged)


class LostReply(ConnectionError):
    """The creation's reply, lost on its way back to the seed."""


def _the_barn_made_for(database, user_id):
    return [row for row in database.barns.find({**tags.TAG_FILTER, kept.CREATED_BY: user_id}, {"_id": 0})]


def _rows_of(database, barn_id, user_id):
    """What the app wrote for the barn and its maker: the barn, the maker's membership of it, the barn's plan rows
    and the audit rows of how it was made, each as stored."""
    return {
        "barns": list(database.barns.find({"id": barn_id})),
        kept.MEMBERSHIPS: list(database[kept.MEMBERSHIPS].find({"barn_id": barn_id, "user_id": user_id})),
        **{name: list(database[name].find({field: barn_id})) for name, field in kept.PLAN_ROWS.items()},
        kept.AUDIT: list(database[kept.AUDIT].find({"barn_id": barn_id, "action": {"$in": list(kept.MADE_AUDIT)}})),
    }


@pytest.fixture(scope="module")
def interrupted(app_client, mongo_client):
    from core import paywall_gate
    from core.db import db as app_db

    database = mongo_client[app_db.name]
    cast = casting.load(FIXTURE)
    _emptied(database)
    comp = _administrator(app_client)
    barn_plan = paywall_gate.DEFAULT_PLANS["barn_owner"]
    seen = SimpleNamespace(database=database, cast=cast)

    with pytest.MonkeyPatch.context() as patch:
        patch.delenv(paywall_gate.DISABLE_ENV, raising=False)
        patch.setenv(GATE_SETTING, ",".join(GATED_ROLES))
        patch.setenv("FACILITY_FEATURES", "locations")
        patch.setenv(TRAINING_SETTING, TRAINING_ON)
        patch.delenv(quirks.SETTING, raising=False)
        for switch in (*orders.SWITCHES, *intake.SWITCHES):  # the office's two packs, off whatever the shell says
            patch.delenv(switch.setting, raising=False)
        env = {**os.environ, locks.SECOND_SETTING: database.name, settings.PASSWORD_SETTING: PASSWORD,
               settings.ADDRESS_DOMAINS_SETTING: FIXTURE_DOMAINS}
        seen.before = teardown.snapshot(database)
        try:
            # 1. The first run waits at the barns' creation.
            seen.waits = _run(app_client, database, env, cast)

            # 2. The test's administrator gives each barn maker a plan.
            for slot in kept.SLOTS:
                row = database.users.find_one({"id": kept.makers(database)[slot].user_id})
                comp(plan_tier_code=paywall_gate.DEFAULT_OWNER_PLAN, user_id=row["id"])
                comp(plan_tier_code=barn_plan, barn_id=row["barn_id"])

            # 3. The first barn's creation commits; its reply is lost.
            made = []
            real = people.open_barn

            def lost_reply(run, session, barn_name):
                barn_id = real(run, session, barn_name)
                if not made:
                    made.append(barn_id)
                    raise LostReply("the reply to the barn's creation was lost")
                return barn_id

            patch.setattr(people, "open_barn", lost_reply)
            with pytest.raises(LostReply):
                running.seed(app_client, database, env, cast, clock.Anchor(ANCHOR))
            patch.setattr(people, "open_barn", real)
            first = kept.makers(database)["first"]
            seen.lost = SimpleNamespace(
                barn_id=made[0], maker=first, user=database.users.find_one({"id": first.user_id}, {"_id": 0}),
                made_for=_the_barn_made_for(database, first.user_id), rows=_rows_of(database, made[0], first.user_id),
                untagged=_untagged(database))

            # 4. The next run.
            try:
                seen.next = _run(app_client, database, env, cast)
                seen.next_failed = None
            except StepFailed as failed:
                seen.next, seen.next_failed = None, failed
            seen.after = SimpleNamespace(
                makers=kept.makers(database), rows=_rows_of(database, made[0], first.user_id),
                made_for=_the_barn_made_for(database, first.user_id), untagged=_untagged(database))

            # 5. The rows no longer agree which barn the first maker made.
            database[kept.COLLECTION].update_one({**tags.TAG_FILTER, "slot": "first"}, {"$set": {"barn_id": None}})
            database.barns.insert_one({"id": "barn_also_named", kept.CREATED_BY: first.user_id,
                                       **tags.tag_fields()})
            seen.ambiguous_before = teardown.snapshot(database)
            seen.ambiguous = {}
            for what, attempt in (
                    ("seed", lambda: running.seed(app_client, database, env, cast, clock.Anchor(ANCHOR))),
                    ("refresh", lambda: running.remove(database, env)),
                    ("dry run", lambda: running.remove(database, env, dry_run=True))):
                try:
                    attempt()
                    seen.ambiguous[what] = None
                except kept.Unverified as stopped:
                    seen.ambiguous[what] = stopped
                except Exception as other:          # any other end is a failure of the test below
                    seen.ambiguous[what] = other
                seen.ambiguous[f"{what} left"] = teardown.snapshot(database)

            # 6. Everything the seed tagged is removed.
            running.remove(database, env, everything=True)
            seen.left_tagged = teardown.count_tagged(database)
            seen.env = env
            yield seen
        finally:
            running.remove(database, env, everything=True)
            _emptied(database)


def test_the_first_run_waits_for_both_plans_and_records_neither_barn(interrupted):
    assert [slot for slot, _ in interrupted.waits.report.waiting] == list(kept.SLOTS)
    assert {maker.barn_id for maker in interrupted.waits.makers.values()} == {None}


def test_the_lost_reply_leaves_a_barn_the_app_made_and_a_record_without_it(interrupted):
    lost = interrupted.lost
    assert lost.maker.barn_id is None
    assert lost.user["workspace"] == kept.IN_A_BARN and lost.user["barn_id"] == lost.barn_id
    assert [row["id"] for row in lost.made_for] == [lost.barn_id]
    assert all(lost.rows[name] for name in ("barns", kept.MEMBERSHIPS, *kept.PLAN_ROWS)), (
        "the barn, the maker's membership and the barn's plan were written")


def test_the_next_run_carries_on_in_that_barn_and_makes_only_the_second(interrupted):
    assert interrupted.next_failed is None, f"the next run failed: {interrupted.next_failed}"
    following = interrupted.next
    assert following.report.waiting == []
    assert _creations(following) == [(201, "")], "the first barn is not made again"
    assert following.report.built == [pack.NAME for pack in all_packs() if pack not in LEFT_OFF]
    assert interrupted.after.makers["first"].barn_id == interrupted.lost.barn_id
    assert [row["id"] for row in interrupted.after.made_for] == [interrupted.lost.barn_id]


def test_the_barn_its_membership_and_its_plan_are_kept_as_the_app_wrote_them(interrupted):
    before, after = interrupted.lost.rows, interrupted.after.rows
    for name in (kept.MEMBERSHIPS, *kept.PLAN_ROWS, kept.AUDIT):
        assert after[name] == before[name], name
    assert [row["_id"] for row in after["barns"]] == [row["_id"] for row in before["barns"]]
    assert after["barns"][0][kept.CREATED_BY] == interrupted.lost.maker.user_id


def _naming(rows, values):
    return [row for row in rows
            if any(row.get(field) in values for field in ("barn_id", "account_id", "user_id", "owner_user_id"))]


def test_no_untagged_row_of_the_first_barns_plan_or_comp_was_touched(interrupted):
    """The refresh that recorded the first barn changed none of the untagged rows of its plan or of its maker's
    comp: those naming the barn, and those naming the maker (by ``owner_user_id`` too, on the maker's own
    workspace). (The next run then made the second barn the ordinary way, and the app moved that maker's plan onto
    it, as at any creation, so the second maker's rows are not compared.)"""
    first = {interrupted.lost.barn_id, interrupted.lost.maker.user_id}
    before, after = interrupted.lost.untagged, interrupted.after.untagged
    compared = ("subscriptions", "account_subscriptions", "account_usage_limits", "billing_actions")
    assert _naming(before.get("subscriptions", []), first), "the first barn's comp is there to compare"
    assert [name for name in compared for row in before.get(name, [])
            if row.get("owner_user_id") == interrupted.lost.maker.user_id
            and row.get("barn_id") != interrupted.lost.barn_id], "and the maker's own comp rows"
    for name in compared:
        assert _naming(after.get(name, []), first) == _naming(before.get(name, []), first), name


@pytest.mark.parametrize("what", ["seed", "refresh", "dry run"])
def test_where_the_rows_do_not_agree_which_barn_was_made_nothing_is_removed_or_written(interrupted, what):
    stopped = interrupted.ambiguous[what]
    assert isinstance(stopped, kept.Unverified), f"ended with {type(stopped).__name__}: {stopped}"
    assert (stopped.slot, stopped.count) == ("first", 2)
    assert interrupted.ambiguous[f"{what} left"] == interrupted.ambiguous_before


def test_what_the_stop_says_names_the_slot_and_what_to_do_and_no_value(interrupted):
    stopped = interrupted.ambiguous["seed"]
    said = "\n".join(stopped.lines())
    assert "first" in said and "teardown --all" in said and "barns that name the account as their creator: 2" in said
    database = interrupted.database
    values = {interrupted.lost.barn_id, interrupted.lost.maker.user_id, "barn_also_named",
              *(person.email for person in interrupted.cast.sign_ins())}
    assert not [value for value in values if value and value in said]
    assert database.name not in said


def test_teardown_all_then_removes_every_tagged_row(interrupted):
    assert interrupted.left_tagged == {}
