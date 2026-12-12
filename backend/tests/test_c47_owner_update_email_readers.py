"""Founder C47 row 13, the email side (lead, 3 Nov 2026): owner-update emails and digests follow the app's reader rule.

With COMMS_FEATURES=minor_sender_policy on, a minor owner is not told by email or digest of an update hidden from them
(its author may not message minors), and their guardians who stand for them with the COMMUNICATION scope are told
instead, as they read it in the app. A minor the update is not hidden from stays in the audience: the delivery rules
already copy their guardians, so nobody is told twice. With the switch off, every audience is as before.
Real Mongo, private database, the audience and digest functions called directly.
"""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import motor.motor_asyncio
import pytest

from core import owner_update_email as oue

BARN = "barn-r13e"
PEOPLE = {
    "mgr": {"role": "barn_manager"},
    "tr": {"role": "trainer"},
    "kid": {"role": "horse_owner", "full_name": "Tia Rider", "birthdate": "2011-05-01", "minor_status": "minor_13_to_17"},
    "adult": {"role": "horse_owner", "birthdate": "1980-01-01", "minor_status": "adult"},
    "mom": {"role": "parent", "birthdate": "1980-01-01", "minor_status": "adult"},
}
NOW = datetime(2026, 11, 3, 18, 0, tzinfo=timezone.utc)


def _iso(dt):
    return dt.isoformat()


def _run(callback, *, c47=True):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_r13e_{uuid.uuid4().hex[:8]}"]
        for uid, extra in PEOPLE.items():
            await db.users.insert_one({"id": uid, "barn_id": BARN, "email": f"{uid}@example.test", "account_status": "active",
                                       "role_status": "active", "full_name": uid.title(), **extra})
        await db.horses.insert_one({"id": "h1", "barn_id": BARN, "name": "Halo", "owner_id": "kid", "secondary_owner_ids": ["adult"]})
        await db.student_profiles.insert_one({"id": "sp-kid", "barn_id": BARN, "user_id": "kid", "birthdate": "2011-05-01",
                                              "minor_status": "minor_13_to_17"})
        await db.guardian_links.insert_one({"id": "gl-mom", "barn_id": BARN, "student_profile_id": "sp-kid",
                                            "guardian_user_id": "mom", "status": "active", "version": 1,
                                            "authority_scopes": ["COMMUNICATION"]})
        try:
            await callback(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    old = os.environ.get("COMMS_FEATURES")
    os.environ["COMMS_FEATURES"] = "minor_sender_policy" if c47 else ""
    try:
        asyncio.run(run())
    finally:
        if old is None:
            os.environ.pop("COMMS_FEATURES", None)
        else:
            os.environ["COMMS_FEATURES"] = old


def _care(uid, author, **extra):
    return {"id": uid, "barn_id": BARN, "horse_id": "h1", "body": "Session.", "kind": "routine", "visibility": "owner_facing",
            "status": "published", "author_user_id": author, "published_at": _iso(NOW - timedelta(hours=1)),
            "audience_user_ids": ["adult", "kid"], **extra}   # FF-11-R005, FF11-1: the owners it was published to


def _training(uid, publisher, **extra):
    return {"id": uid, "barn_id": BARN, "horse_id": "h1", "superseded_by": None, "audience_user_ids": ["kid", "adult"],
            "revision": 1, "date": "2026-11-03", "text": "Worked.", "published_by_user_id": publisher,
            "delivery": {"notice": oue.TRAINING_NOTICE}, "published_at": _iso(NOW - timedelta(hours=1)), **extra}


@pytest.mark.parametrize("stamp", [False, None])     # stamped at publish, or an older update decided now
def test_a_care_update_hidden_from_the_minor_is_told_to_their_guardian_instead(stamp):
    async def check(db):
        extra = {} if stamp is None else {"author_may_reach_minors": stamp}
        assert await oue.care_update_audience(db, _care("u-mgr", "mgr", **extra)) == ["adult", "mom"]
        assert await oue.care_update_audience(db, _care("u-tr", "tr", author_may_reach_minors=True)) == ["adult", "kid"]
    _run(check)


def test_with_c47_off_the_care_audience_is_as_before():
    async def check(db):
        assert await oue.care_update_audience(db, _care("u-mgr", "mgr", author_may_reach_minors=False)) == ["adult", "kid"]
    _run(check, c47=False)


def test_training_audiences_follow_the_same_rule(monkeypatch):
    monkeypatch.setattr(oue, "TRAINING_UPDATES_AVAILABLE", True)
    from core import training_features
    monkeypatch.setattr(training_features, "enabled", lambda *_a, **_k: True)

    async def check(db):
        assert await oue.training_update_audience(db, _training("t-mgr", "mgr", author_may_reach_minors=False)) == ["adult", "mom"]
        assert await oue.training_update_audience(db, _training("t-tr", "tr", author_may_reach_minors=True)) == ["adult", "kid"]
    _run(check)


def test_a_guardian_without_a_standing_communication_link_is_not_told():
    async def check(db):
        await db.guardian_links.update_one({"id": "gl-mom"}, {"$set": {"authority_scopes": ["WAIVER"]}})
        assert await oue.care_update_audience(db, _care("u-mgr", "mgr", author_may_reach_minors=False)) == ["adult"]
    _run(check)


def test_the_guardians_digest_carries_only_the_hidden_update_and_the_minors_carries_neither_twice():
    async def check(db):
        await db.owner_updates.insert_many([_care("u-mgr", "mgr", author_may_reach_minors=False),
                                            _care("u-tr", "tr", author_may_reach_minors=True)])
        since, until = _iso(NOW - timedelta(days=1)), _iso(NOW)
        mom = await oue.digest_updates(db, "mom", {}, since, until)
        kid = await oue.digest_updates(db, "kid", {}, since, until)
        assert [i["owner_update_id"] for i in mom] == ["u-mgr"]          # u-tr reaches mom as the copy of kid's digest
        assert [i["owner_update_id"] for i in kid] == ["u-tr"]
    _run(check)


def test_with_c47_off_a_guardian_has_no_digest_items():
    async def check(db):
        await db.owner_updates.insert_one(_care("u-mgr", "mgr", author_may_reach_minors=False))
        assert await oue.digest_updates(db, "mom", {}, _iso(NOW - timedelta(days=1)), _iso(NOW)) == []
    _run(check, c47=False)


@pytest.mark.parametrize("c47", [True, False])
def test_the_daily_pass_considers_guardians_only_with_c47_on(monkeypatch, c47):
    import owner_digest
    asked = []

    async def fake_send(_db, _mailer, owner_user_id, **kwargs):
        asked.append((owner_user_id, kwargs.get("updates_only", False)))
        return {"sent": False, "reason": "no_updates"}
    monkeypatch.setattr(owner_digest, "send_digest_to_owner", fake_send)
    monkeypatch.setattr(oue, "enabled", lambda: True)

    async def check(db):
        await owner_digest.run_daily_digest_pass(db, mailer=None)
        assert (("mom", True) in asked) is c47
    _run(check, c47=c47)


# ---------------------------------------------------------------- review (3 Nov): exactly where the app shows it

def test_a_guardian_in_another_barn_is_not_told_as_the_app_does_not_show_them_it():
    async def check(db):
        await db.users.update_one({"id": "mom"}, {"$set": {"barn_id": "other-barn"}})
        assert await oue.care_update_audience(db, _care("u-mgr", "mgr", author_may_reach_minors=False)) == ["adult"]
    _run(check)


def test_a_rider_role_wards_care_update_is_not_told_to_the_guardian():
    async def check(db):
        await db.users.update_one({"id": "kid"}, {"$set": {"role": "rider"}})
        await db.account_memberships.insert_one({"id": "am-kid", "user_id": "kid", "barn_id": BARN, "role": "horse_owner",
                                                 "membership_status": "active", "account_type": "facility", "source": "invite"})
        assert await oue.care_update_audience(db, _care("u-mgr", "mgr", author_may_reach_minors=False)) == ["adult"]
    _run(check)


def test_the_guardians_training_digest_carries_the_hidden_update(monkeypatch):
    monkeypatch.setattr(oue, "TRAINING_UPDATES_AVAILABLE", True)
    from core import training_features
    monkeypatch.setattr(training_features, "enabled", lambda *_a, **_k: True)

    async def check(db):
        await db[oue.TRAINING_UPDATES].insert_many([_training("t-mgr", "mgr", author_may_reach_minors=False),
                                                    _training("t-tr", "tr", author_may_reach_minors=True)])
        mom = await oue.digest_updates(db, "mom", {}, _iso(NOW - timedelta(days=1)), _iso(NOW))
        assert [(i["owner_update_id"], i["source"]) for i in mom] == [("t-mgr", "training")]
    _run(check)


def test_a_failed_author_check_hides_the_update_from_the_minor(monkeypatch):
    from core import owner_update_readers as readers

    async def broken(*_a, **_k):
        raise RuntimeError("read failed")
    monkeypatch.setattr(readers, "_eligible", broken)

    async def check(db):
        assert await oue.care_update_audience(db, _care("u-old", "tr")) == ["adult", "mom"]      # unstamped
    _run(check)


def test_an_under_13_ward_is_handled_the_same_way():
    async def check(db):
        await db.users.update_one({"id": "kid"}, {"$set": {"birthdate": "2018-05-01", "minor_status": "under_13"}})
        await db.student_profiles.update_one({"id": "sp-kid"}, {"$set": {"birthdate": "2018-05-01", "minor_status": "under_13"}})
        assert await oue.care_update_audience(db, _care("u-mgr", "mgr", author_may_reach_minors=False)) == ["adult", "mom"]
        assert await oue.care_update_audience(db, _care("u-tr", "tr", author_may_reach_minors=True)) == ["adult", "kid"]
    _run(check)


def test_the_daily_pass_does_not_depend_on_how_a_link_spells_its_scope(monkeypatch):
    import owner_digest
    asked = []

    async def fake_send(_db, _mailer, owner_user_id, **kwargs):
        asked.append(owner_user_id)
        return {"sent": False, "reason": "no_updates"}
    monkeypatch.setattr(owner_digest, "send_digest_to_owner", fake_send)
    monkeypatch.setattr(oue, "enabled", lambda: True)

    async def check(db):
        await db.guardian_links.update_one({"id": "gl-mom"}, {"$set": {"authority_scopes": "communication"}})
        await owner_digest.run_daily_digest_pass(db, mailer=None)
        assert "mom" in asked
    _run(check)


def test_a_guardian_is_told_only_for_a_hidden_minor_they_stand_for(monkeypatch):
    """Re-check: mom's link to the hidden reader does not stand (restricted); her standing ward co-owns the horse but
    is not in this training update's audience, so the app does not show her the update and she is not told."""
    monkeypatch.setattr(oue, "TRAINING_UPDATES_AVAILABLE", True)
    from core import training_features
    monkeypatch.setattr(training_features, "enabled", lambda *_a, **_k: True)

    async def check(db):
        await db.guardian_links.update_one({"id": "gl-mom"}, {"$set": {"restricted_scopes": ["COMMUNICATION"]}})
        await db.users.insert_one({"id": "sib", "barn_id": BARN, "email": "sib@example.test", "account_status": "active",
                                   "role_status": "active", "role": "horse_owner", "full_name": "Sam Rider",
                                   "birthdate": "2012-05-01", "minor_status": "minor_13_to_17"})
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["adult", "sib"]}})
        await db.student_profiles.insert_one({"id": "sp-sib", "barn_id": BARN, "user_id": "sib", "birthdate": "2012-05-01",
                                              "minor_status": "minor_13_to_17"})
        await db.guardian_links.insert_one({"id": "gl-sib", "barn_id": BARN, "student_profile_id": "sp-sib",
                                            "guardian_user_id": "mom", "status": "active", "version": 1,
                                            "authority_scopes": ["COMMUNICATION"]})
        audience = await oue.training_update_audience(db, _training("t-mgr", "mgr", author_may_reach_minors=False))
        assert "mom" not in audience and "kid" not in audience
    _run(check)
