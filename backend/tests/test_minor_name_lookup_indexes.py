"""The young-rider name lookups (core/ai_minor_names) read rider_profiles and guardian_minor_rider_profiles by owner.
Startup now makes the profile save path's own unique owner index on both, with the same key, options and name, so the
lookups are indexed before any profile is saved and the save path's create_index stays a no-op (lead, 3 Nov 2026)."""
import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core.minor_safety import ensure_guardian_minor_safeguarding_indexes
from core.recovery_profiles import SPECS

PROFILES = (("rider_profiles", "user_id"), ("guardian_minor_rider_profiles", "guardian_user_id"))


@pytest.fixture
def db(isolated_app_database):
    for collection, _ in PROFILES:
        isolated_app_database[collection].drop()  # start from no index at all
    yield isolated_app_database
    for collection, _ in PROFILES:
        # Leave no stray index behind (one on the owner key would break a later test's profile save), and put
        # startup's own back, as the database is shared with later tests.
        isolated_app_database[collection].drop()
    ensure(isolated_app_database)


def ensure(db):
    async def run():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await ensure_guardian_minor_safeguarding_indexes(client[db.name])
        finally:
            client.close()
    asyncio.run(run())


def test_these_are_the_profile_collections_and_owner_keys_the_save_path_uses():
    assert (SPECS["role_profile_rider"]["collection"], SPECS["role_profile_rider"]["owner_key"]) == PROFILES[0]
    assert (SPECS["role_profile_guardian"]["collection"], SPECS["role_profile_guardian"]["owner_key"]) == PROFILES[1]
    source = open(os.path.join(os.path.dirname(__file__), "..", "core", "recovery_profiles.py")).read()
    assert 'create_index([(owner_key, 1)], unique=True, name="recovery_profile_owner")' in source


def test_startup_makes_the_save_paths_unique_owner_index_on_both(db):
    ensure(db)
    for collection, key in PROFILES:
        index = db[collection].index_information()["recovery_profile_owner"]
        assert index["key"] == [(key, 1)] and index["unique"] is True


def test_the_save_paths_own_call_and_a_second_startup_are_no_ops(db):
    ensure(db)
    ensure(db)
    for collection, key in PROFILES:
        db[collection].create_index([(key, 1)], unique=True, name="recovery_profile_owner")  # what a first save does
        assert list(db[collection].index_information()) == ["_id_", "recovery_profile_owner"]


def test_legacy_duplicate_profiles_are_logged_and_startup_carries_on(db, caplog):
    db.rider_profiles.insert_many([{"user_id": "u1", "preferred_name": "A"}, {"user_id": "u1", "preferred_name": "B"}])
    ensure(db)  # does not raise
    assert "recovery_profile_owner" not in db.rider_profiles.index_information()
    assert "duplicate or missing owner keys" in caplog.text
    assert "recovery_profile_owner" in db.guardian_minor_rider_profiles.index_information()  # the next one was still made


def test_our_name_on_another_key_is_reported_as_unindexed(db, caplog):
    db.rider_profiles.create_index("preferred_name", name="recovery_profile_owner")
    ensure(db)  # does not raise
    assert db.rider_profiles.index_information()["recovery_profile_owner"]["key"] == [("preferred_name", 1)]
    assert "this lookup is not indexed" in caplog.text


def test_an_index_already_on_the_owner_key_is_kept_and_startup_carries_on(db):
    db.guardian_minor_rider_profiles.create_index("guardian_user_id", name="advisor_guardian_user_id", unique=True)
    ensure(db)  # same key and options under another name: logged, not raised
    indexes = db.guardian_minor_rider_profiles.index_information()
    assert "advisor_guardian_user_id" in indexes and "recovery_profile_owner" not in indexes
