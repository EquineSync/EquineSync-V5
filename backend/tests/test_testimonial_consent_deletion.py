"""FF-43-R005 (e), the lead on #1672 (8131759562): what an account's deletion does to the testimonial consents its
person is the subject of, behind PROVIDER_FEATURES=testimonial_consents (core/testimonial_consents.py).

With the switch on, deleting the account (core/account_lifecycle.anonymize_and_deactivate_user):
- revokes each consent still requested or in force, with the reason "Account ended" and no one named as revoking it;
- stamps every one of the person's consents with ``retention_from``, the deletion time, so the record of what was
  permitted is kept from then on, as the register's legal class keeps a consent record;
- leaves a consent where the deleted person is only the guardian as it was (it already fails closed without them),
  and every other person's;
- names the collection to the legal-hold check, and the hourly pass finishes a step that failed or a consent written
  while the account was being deleted, unless a hold covers it;
- says so in the deletion preview, under what is ended.
With the switch off, deletion leaves them all as before. Real MongoDB; synthetic people only.
"""
from __future__ import annotations

import pytest

from core import account_lifecycle as al
from core import retention
from core import testimonial_consents as tc
from test_care_editor_recovery import run_db

ON = tc.FEATURE
EARLIER = "2026-12-20T00:00:00+00:00"


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    async def quiet(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", quiet)

    async def no_purge(db_, user_id, *, at):
        return {}
    monkeypatch.setattr("core.rider_health.purge_for_account", no_purge)


def _switch(monkeypatch, on):
    monkeypatch.setenv("PROVIDER_FEATURES", ON if on else "")


async def _person(db, uid):
    await db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Synthetic Person",
                               "role": "horse_owner", "barn_id": f"barn-{uid}", "account_status": "active"})
    return await db.users.find_one({"id": uid}, {"_id": 0})


async def _consent(db, cid, subject, status, **extra):
    await db[tc.COLLECTION].insert_one({"id": cid, "subject_user_id": subject, "status": status, "version": 3,
                                        "terms_hash": "h", "created_at": "2026-12-01T00:00:00+00:00", **extra})


async def _row(db, cid):
    return await db[tc.COLLECTION].find_one({"id": cid}, {"_id": 0})


async def _seed(db):
    user = await _person(db, "subject")
    await _person(db, "someone-else")
    await _consent(db, "c-active", "subject", tc.ACTIVE)
    await _consent(db, "c-requested", "subject", tc.REQUESTED)
    await _consent(db, "c-declined", "subject", tc.DECLINED)
    await _consent(db, "c-other", "someone-else", tc.ACTIVE)
    # The deleted person is only the guardian who authorized it.
    await _consent(db, "c-guarded", "someone-else", tc.ACTIVE, guardian_authorization={"by": "subject"})
    return user


def test_the_deletion_ends_the_subjects_consents_and_keeps_their_record(monkeypatch):
    _switch(monkeypatch, True)

    async def check(db):
        user = await _seed(db)
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        deleted_at = (await db.users.find_one({"id": "subject"}))["deleted_at"]
        for cid in ("c-active", "c-requested"):
            row = await _row(db, cid)
            assert (row["status"], row["revocation"], row["retention_from"], row["version"]) == (
                tc.REVOKED, {"by": None, "role": "system", "reason": "Account ended", "at": deleted_at}, deleted_at, 4)
        declined = await _row(db, "c-declined")
        assert (declined["status"], "revocation" in declined, declined["retention_from"]) == (
            tc.DECLINED, False, deleted_at)
        left = (await db.users.find_one({"id": "subject"})).get("deletion_cleanup_incomplete") or []
        assert al.TESTIMONIAL_CONSENTS_STEP not in left
    run_db(check)


def test_a_guardians_deletion_and_other_peoples_consents_are_left_as_they_were(monkeypatch):
    _switch(monkeypatch, True)

    async def check(db):
        user = await _seed(db)
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        for cid in ("c-other", "c-guarded"):
            row = await _row(db, cid)
            assert (row["status"], "retention_from" in row, "revocation" in row, row["version"]) == (
                tc.ACTIVE, False, False, 3), cid
    run_db(check)


def test_with_the_switch_off_the_deletion_leaves_every_consent_as_before(monkeypatch):
    _switch(monkeypatch, False)

    async def check(db):
        user = await _seed(db)
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        for cid, status in (("c-active", tc.ACTIVE), ("c-requested", tc.REQUESTED), ("c-declined", tc.DECLINED)):
            row = await _row(db, cid)
            assert (row["status"], "retention_from" in row, row["version"]) == (status, False, 3), cid
    run_db(check)


def test_ending_again_changes_nothing(monkeypatch):
    _switch(monkeypatch, True)

    async def check(db):
        await _consent(db, "c-1", "subject", tc.ACTIVE)
        assert await tc.end_for_deleted_account(db, "subject", at="2026-12-27T00:00:00+00:00") == 1
        first = await _row(db, "c-1")
        assert await tc.end_for_deleted_account(db, "subject", at="2026-12-28T00:00:00+00:00") == 0
        assert await _row(db, "c-1") == first
    run_db(check)


def test_a_failed_step_and_a_consent_written_during_the_deletion_are_finished_by_the_hourly_pass(monkeypatch):
    _switch(monkeypatch, True)

    async def check(db):
        user = await _seed(db)
        real = tc.end_for_deleted_account

        async def failing(db_, subject_user_id, *, at):
            raise RuntimeError("synthetic: the consent store is down")
        monkeypatch.setattr(tc, "end_for_deleted_account", failing)
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        stamped = await db.users.find_one({"id": "subject"})
        assert al.TESTIMONIAL_CONSENTS_STEP in stamped["deletion_cleanup_incomplete"]
        assert (await _row(db, "c-active"))["status"] == tc.ACTIVE
        # A consent written for another deleted account after its deletion, with no step recorded, is finished too.
        await db.users.insert_one({"id": "raced", "account_status": "deleted", "deleted_at": EARLIER})
        await _consent(db, "c-raced", "raced", tc.REQUESTED)
        monkeypatch.setattr(tc, "end_for_deleted_account", real)

        dry = await al.finish_removals_of_deleted_accounts(db, apply=False)
        assert (dry["consents_open"], dry["consents_ended"]) == (4, 0)
        assert (await _row(db, "c-active"))["status"] == tc.ACTIVE, "a dry run changes nothing"
        done = await al.finish_removals_of_deleted_accounts(db)
        assert (done["consents_open"], done["consents_ended"]) == (4, 4)
        assert (await _row(db, "c-active"))["revocation"]["reason"] == "Account ended"
        assert (await _row(db, "c-raced"))["retention_from"] == EARLIER
        left = (await db.users.find_one({"id": "subject"})).get("deletion_cleanup_incomplete") or []
        assert al.TESTIMONIAL_CONSENTS_STEP not in left
        assert (await _row(db, "c-other"))["status"] == tc.ACTIVE
    run_db(check)


def test_the_hourly_pass_waits_while_a_legal_hold_covers_the_consents(monkeypatch):
    _switch(monkeypatch, True)

    async def check(db):
        await db.users.insert_one({"id": "held", "account_status": "deleted", "deleted_at": EARLIER})
        await _consent(db, "c-held", "held", tc.ACTIVE)
        await db[retention.LEGAL_HOLDS_COLLECTION].insert_one({
            "id": "hold-1", "reference": "Notice synthetic", "reason": "Synthetic reason",
            "status": retention.HOLD_ACTIVE,
            "scope": {"collection": tc.COLLECTION, "record_id": None, "user_id": "held", "barn_id": None}})
        done = await al.finish_removals_of_deleted_accounts(db)
        assert (done["consents_held"], done["consents_ended"]) == (1, 0)
        assert (await _row(db, "c-held"))["status"] == tc.ACTIVE
    run_db(check)


def test_the_legal_hold_check_names_the_consents_only_with_the_switch_on(monkeypatch):
    async def check(db):
        user = await _person(db, "subject")
        _switch(monkeypatch, False)
        assert tc.COLLECTION not in await al.deletion_targets(db, user)
        _switch(monkeypatch, True)
        assert (await al.deletion_targets(db, user))[tc.COLLECTION] == {"$or": [{"subject_user_id": "subject"}]}
    run_db(check)


def test_the_preview_says_the_consents_are_ended_only_with_the_switch_on(client, isolated_app_database, monkeypatch):
    from core.auth import create_token
    line = ("Permission you gave EquineSync to use your words, photos or video on its website, on social media or in "
            "ads.")
    isolated_app_database.users.insert_one({"id": "preview-person", "email": "preview@example.test",
                                            "role": "horse_owner", "barn_id": "barn-preview",
                                            "account_status": "active", "email_verified": True,
                                            "full_name": "Synthetic Person"})
    headers = {"Authorization": "Bearer " + create_token("preview-person", "horse_owner", "barn-preview")}

    def ended():
        got = client.get("/api/account/deletion-preview", headers=headers)
        assert got.status_code == 200, got.text
        return next(s for s in got.json()["sections"] if s["kind"] == "ended")["items"]

    _switch(monkeypatch, False)
    assert line not in ended()
    _switch(monkeypatch, True)
    assert ended()[-1] == line
    constant = next(s for s in al.DELETION_PREVIEW if s["kind"] == "ended")["items"]
    assert line not in constant, "the constant is unchanged"
