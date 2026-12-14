"""An ordinary capture must leave the kept barn refreshable."""
import os
from uuid import uuid4

from core import paywall_gate
from scripts.sample_barn import cast as casting
from scripts.sample_barn import clock, kept, locks, run, screens, sends, settings, tags
from scripts.sample_barn.driver import Driver
from scripts.sample_barn.packs import people

from . import test_sample_barn_gate as gate


def test_capture_then_refresh_preserves_other_barns_progress(
    request, app_client, app_database, monkeypatch
):
    # Check the actual app target before asking the shared fixture to clear it.
    from core.db import db as bound_db

    assert app_database.name == bound_db.name
    local_test_database = app_database.name == "equinesync_test" or app_database.name.startswith("equinesync_test_")
    # The ordinary backend shard starts its own replica on this loopback endpoint.
    github_actions_database = (
        app_database.name == "equinesync_ci"
        and os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("MONGO_URL") == "mongodb://localhost:27017"
    )
    assert local_test_database or github_actions_database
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

    def seed():
        return run.seed(app_client, db, env, cast, anchor)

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
    previous = db.onboarding_progress.find_one(key)

    with sends.nothing_leaves():
        hands = Driver(app_client, cast.private_words())
        session = hands.sign_in(person.key, person.email, gate.PASSWORD)
        assert session.get("/auth/me")["barn_id"] == maker.barn_id
        progress = session.get("/onboarding/progress")
        assert (progress["user_id"], progress["barn_id"]) == (maker.user_id, maker.barn_id)
        reads = screens.row_reads(range(1, 7))
        assert screens.problems(hands, cast, lambda _: gate.PASSWORD, reads, env) == []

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
