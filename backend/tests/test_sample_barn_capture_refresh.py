"""An ordinary capture must leave the kept barn refreshable."""
import datetime as dt
import os
from uuid import uuid4

import pytest

from core import paywall_gate
from scripts.sample_barn import cast as casting
from scripts.sample_barn import clock, kept, locks, run, screens, sends, settings, tags
from scripts.sample_barn.driver import Driver
from scripts.sample_barn.packs import people

from . import test_sample_barn_gate as gate

#: The suite's own test database, and the prefix of one a local runner dedicates to a single run (a disposable
#: ``codex_test_…`` database, ``docs/AGENT_WORKING_RULES.md``).
SUITE_DATABASE = "equinesync_test"
DEDICATED_PREFIX = "codex_test_"
#: CI's one binding: the ordinary backend shard starts its own replica on this loopback endpoint.
CI_DATABASE = "equinesync_ci"
CI_MONGO_URL = "mongodb://localhost:27017"


def _disposable(name, env) -> bool:
    """A database this test may empty: the suite's own, or one a local runner dedicated to the run, on a MongoDB
    every host of the URL places on this machine (lock two's own rule: for any database but staging's, it passes
    only there); or CI's exact binding."""
    local_name = name == SUITE_DATABASE or name.startswith((f"{SUITE_DATABASE}_", DEDICATED_PREFIX))
    on_this_machine = name != locks.STAGING_DATABASE and locks.second_lock_refusal(
        {"DB_NAME": name, locks.SECOND_SETTING: name, "MONGO_URL": env.get("MONGO_URL", "")}) is None
    in_ci = name == CI_DATABASE and env.get("GITHUB_ACTIONS") == "true" and env.get("MONGO_URL") == CI_MONGO_URL
    return (local_name and on_this_machine) or in_ci


LOCAL = "mongodb://localhost:27117"
ELSEWHERE = "mongodb://203.0.113.7:27017"
TARGETS = {
    "the suite's database on this machine": (SUITE_DATABASE, {"MONGO_URL": LOCAL}, True),
    "a suite database of its own on this machine": (f"{SUITE_DATABASE}_shard", {"MONGO_URL": LOCAL}, True),
    "a dedicated local database": (f"{DEDICATED_PREFIX}run", {"MONGO_URL": LOCAL}, True),
    "a dedicated name on another host": (f"{DEDICATED_PREFIX}run", {"MONGO_URL": ELSEWHERE}, False),
    "a dedicated name on this machine and another host": (
        f"{DEDICATED_PREFIX}run", {"MONGO_URL": f"mongodb://localhost:27117,{ELSEWHERE[len('mongodb://'):]}"},
        False),
    "the suite's database on another host": (SUITE_DATABASE, {"MONGO_URL": ELSEWHERE}, False),
    "a runner's prefix without the test part": ("codex_run", {"MONGO_URL": LOCAL}, False),
    "any other local database": ("equinesync_local", {"MONGO_URL": LOCAL}, False),
    "the staging database": (locks.STAGING_DATABASE, {"MONGO_URL": LOCAL}, False),
    "CI's binding in CI": (CI_DATABASE, {"MONGO_URL": CI_MONGO_URL, "GITHUB_ACTIONS": "true"}, True),
    "CI's database outside CI": (CI_DATABASE, {"MONGO_URL": CI_MONGO_URL}, False),
    "CI's database on another endpoint": (CI_DATABASE, {"MONGO_URL": LOCAL, "GITHUB_ACTIONS": "true"}, False),
    "a dedicated name in CI": (f"{DEDICATED_PREFIX}run", {"MONGO_URL": CI_MONGO_URL, "GITHUB_ACTIONS": "true"},
                               True),
}


@pytest.mark.parametrize("name, env, allowed", list(TARGETS.values()), ids=list(TARGETS))
def test_the_capture_test_empties_only_a_disposable_database_on_this_machine_or_cis_own(name, env, allowed):
    assert _disposable(name, env) is allowed


def _on_the_seeded_day(seeded_for, seed, capture, now=clock.anchor_now):
    """Run ``capture`` on the day the barn was seeded for, and return what it returns.

    The reads of today's board and of the group date follow the app's clock, and the seed dated their rows for its
    anchor. Midnight at the barn between the seed and the reads, or while they run, would have them ask about
    another day than the one seeded. So where the barn's day is not the one seeded (``seeded_for``), ``seed`` seeds
    it again for that day first, the ordinary refresh; and where the day turns while ``capture`` runs, both are done
    once more, wholly on the new day. Every read is made each time: none is turned off or loosened."""
    for _ in range(2):
        day = now()
        if seeded_for() != day.today:
            seed(day)
        captured = capture()
        if now().today == day.today:
            return captured
    raise AssertionError("midnight at the barn fell twice while the capture ran")


class _Barn:
    """A stand-in for the seed and the capture: the day it was last seeded for, the days seeded, the captures."""

    def __init__(self, seeded, days):
        self.seeded, self.days, self.seeds, self.captures = seeded, iter(days), [], 0

    def now(self):
        return clock.Anchor(next(self.days))

    def seed(self, day):
        self.seeds.append(day.today)
        self.seeded = day.today

    def capture(self):
        self.captures += 1
        return f"capture {self.captures}"


#: Two days at the barn, the second after the midnight that ends the first.
BEFORE_MIDNIGHT, AFTER_MIDNIGHT = dt.date(2027, 3, 13), dt.date(2027, 3, 14)
SEEDED_DAYS = {
    "on the day seeded": (BEFORE_MIDNIGHT, [BEFORE_MIDNIGHT] * 2, [], "capture 1"),
    "after midnight since the seed": (BEFORE_MIDNIGHT, [AFTER_MIDNIGHT] * 2, [AFTER_MIDNIGHT], "capture 1"),
    "midnight while the reads run": (BEFORE_MIDNIGHT, [BEFORE_MIDNIGHT] + [AFTER_MIDNIGHT] * 3, [AFTER_MIDNIGHT],
                                     "capture 2"),
}


@pytest.mark.parametrize("seeded, days, seeds, kept_capture", list(SEEDED_DAYS.values()), ids=list(SEEDED_DAYS))
def test_the_capture_runs_wholly_on_the_day_the_barn_was_seeded_for(seeded, days, seeds, kept_capture):
    barn = _Barn(seeded, days)
    assert _on_the_seeded_day(lambda: barn.seeded, barn.seed, barn.capture, now=barn.now) == kept_capture
    assert barn.seeds == seeds and barn.seeded == days[-1]
    assert next(barn.days, None) is None, "the day is asked before and after each capture, and no more"


def test_capture_then_refresh_preserves_other_barns_progress(
    request, app_client, app_database, monkeypatch
):
    # Check the actual app target before asking the shared fixture to clear it.
    from core.db import db as bound_db

    assert app_database.name == bound_db.name
    assert _disposable(app_database.name, os.environ)
    monkeypatch.setenv(locks.SECOND_SETTING, app_database.name)
    run.require_locks(os.environ, app_database)
    db = request.getfixturevalue("isolated_app_database")

    monkeypatch.delenv(paywall_gate.DISABLE_ENV, raising=False)
    monkeypatch.setenv(gate.GATE_SETTING, ",".join(gate.GATED_ROLES))
    monkeypatch.setenv("FACILITY_FEATURES", "locations")
    monkeypatch.setenv(gate.TRAINING_SETTING, gate.TRAINING_ON)
    monkeypatch.setenv(screens.PASSPORT_SWITCH.setting, screens.PASSPORT_SWITCH.feature)
    env = {**os.environ, settings.PASSWORD_SETTING: gate.PASSWORD,
           settings.ADDRESS_DOMAINS_SETTING: gate.FIXTURE_DOMAINS}
    cast = casting.load(gate.FIXTURE)
    anchor = clock.anchor_now()

    def seed(day=None):
        return run.seed(app_client, db, env, cast, day or anchor)

    assert len(seed().waiting) == 2
    comp = gate._administrator(app_client)
    for maker in kept.makers(db).values():
        user = db.users.find_one({"id": maker.user_id})
        assert comp(plan_tier_code=paywall_gate.DEFAULT_OWNER_PLAN, user_id=maker.user_id) == (200, "")
        assert comp(plan_tier_code=paywall_gate.DEFAULT_PLANS["barn_owner"], barn_id=user["barn_id"]) == (200, "")

    first = seed()
    assert first.built and not first.waiting
    makers = kept.makers(db)
    maker = makers["first"]
    person = cast.arriving(dict(people.MAKERS)["first"])[0]
    key = {"user_id": maker.user_id, "barn_id": maker.barn_id}

    def capture():
        previous = db.onboarding_progress.find_one(key)
        with sends.nothing_leaves():
            hands = Driver(app_client, cast.private_words())
            session = hands.sign_in(person.key, person.email, gate.PASSWORD)
            assert session.get("/auth/me")["barn_id"] == maker.barn_id
            progress = session.get("/onboarding/progress")
            assert (progress["user_id"], progress["barn_id"]) == (maker.user_id, maker.barn_id)
            reads = screens.row_reads(range(1, 7))
            return previous, screens.problems(hands, cast, lambda _: gate.PASSWORD, reads, env)

    def seed_again(day):
        again = seed(day)
        assert again.built == first.built and not again.waiting and kept.makers(db) == makers

    previous, found = _on_the_seeded_day(lambda: run.seeded_for(db), seed_again, capture)
    assert found == []

    captured = db.onboarding_progress.find_one(key)
    assert captured is not None
    if previous is None:
        assert not tags.is_tagged(captured)
    else:
        assert captured["_id"] == previous["_id"]

    other_barn = "other-" + uuid4().hex
    db.barns.insert_one({"id": other_barn, "name": "Unrelated synthetic barn"})
    other = {**key, "barn_id": other_barn, "steps": {"review": "pending"}}
    other_id = db.onboarding_progress.insert_one(other).inserted_id
    other_before = db.onboarding_progress.find_one({"_id": other_id})
    plan_collections = ("subscriptions", "account_subscriptions", "account_usage_limits")
    plans_before = gate._untagged_in(db, plan_collections)

    refreshed = seed()
    assert not refreshed.waiting and refreshed.built == first.built
    assert kept.makers(db) == makers
    assert gate._untagged_in(db, plan_collections) == plans_before
    if not tags.is_tagged(captured):
        assert refreshed.swept_first.get("onboarding_progress", 0) >= 1
    assert db.onboarding_progress.find_one({"_id": captured["_id"]}) is None
    assert db.onboarding_progress.find_one({"_id": other_id}) == other_before
    assert db.barns.count_documents({"id": other_barn}) == 1
