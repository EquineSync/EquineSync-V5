"""FF-11-R005 (#1615; the lead's ruling of 6 Dec 2026 on #1700 and #1864): a care-plan change that tells the owner
publishes an owner update.

Part A: only barn management publishes it, in the current barn and never someone the owner removed from the horse
(FD-27); it records the owners and lessees of that moment (FF11-1), and the change's reason reaches only them. A
reason told before audiences were recorded reaches a reader only with reliable evidence that they were told.

Part B: the owner is told only when the person saving chose to ("Tell the owner" is off by default), and only with
the exact owner-facing text, version and readers their own owner preview showed. A change to any of them between the
preview and the save is refused, and the care plan, its change record and the owner update are all left unwritten.
The update published carries the same receipt as one published from the owner-update routes. A retry of the same
editor command by someone still allowed to save it replays the first save; one with changed data is refused.

Real Mongo, private database, the care-editor routes in process (the harness of test_care_editor_recovery).
"""
import hashlib
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from core import recovery_care_editors as registry
from test_care_editor_recovery import make_app, run_db, seed as _seed_care_editors
from test_input_recovery import config  # noqa: F401  (autouse: input recovery on, test keys)

MANAGER = {"id": "manager", "barn_id": "barn", "role": "barn_manager"}
CHANGE = {"sections": {"feeding": {"grain_feed_type": "Senior"}}, "reason": "Switched to senior feed",
          "effective_date": "2026-12-10"}
COPY = "Care plan updated (feeding) from 2026-12-10: Switched to senior feed"
# A field owners never see: its reason reaches an owner only because they were told.
# The owner's account (_owner_chooses_email), named as who can read an update published to them.
OWNER_READS = [{"id": "owner", "name": "Synthetic owner"}]
UNSEEN = {"sections": {"stall_bedding": {"stall_safety_notes": "kicks the wall"}}, "reason": "Kicks the wall at night",
          "effective_date": "2026-12-10"}


async def seed(db):
    """The care editors' horse and barn, and the manager's own account: telling the owner is committed only while the
    account still holds a role that tells the owner, in this barn (the lead's B12 ruling on 71095e46, #1864)."""
    await _seed_care_editors(db)
    await db.users.insert_one({**MANAGER, "full_name": "Synthetic manager", "account_status": "active",
                               "role_status": "active"})


def _client(db, user=None):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app(db, dict(user or MANAGER))), base_url="http://test")


async def _preview(client, change=None):
    shown = await client.post("/horse-ledger/horse/care-plan-changes/owner-preview", json=change or CHANGE)
    assert shown.status_code == 200, shown.text
    return shown.json()


def _told(preview, base=None, **changed):
    return {**(base or CHANGE), "notify_owner": True, "owner_copy": preview["body"], "owner_reviewed_version": preview["reviewed_version"],
            "owner_audience_user_ids": preview["audience_user_ids"], **changed}


async def _tell(client, change=None):
    """Tell the owner as the saver's own owner preview showed it."""
    return _told(await _preview(client, change), change)


def _at_the_saves_final_read(monkeypatch):
    """The direct save route reads the readers once more after its checks, right after its change-of-hands check,
    before it writes; the owner preview and the copy check read them without that check. Returns a list that holds the
    time checked once that read has begun, so a patched read can act there alone. Only for the direct route: the
    editor command also checks the change of hands before it is claimed, ahead of the copy check."""
    from core import owner_update_publication
    real, armed = owner_update_publication.changed_hands_after, []

    def checked(horse, at):
        armed.append(at)
        return real(horse, at)
    monkeypatch.setattr(owner_update_publication, "changed_hands_after", checked)
    return armed


async def _nothing_written(db):
    assert await db.care_plan_changes.count_documents({}) == 0
    assert await db.owner_updates.count_documents({}) == 0
    profile = await db.horse_care_profiles.find_one({"horse_id": "horse"}) or {}
    assert (profile.get("feeding") or {}).get("grain_feed_type") != "Senior"


async def _reason(db, uid):
    async with _client(db, {"id": uid, "barn_id": "barn", "role": "horse_owner"}) as client:
        listed = await client.get("/horse-ledger/horse/care-plan-changes")
    assert listed.status_code == 200, listed.text
    return listed.json()["changes"][0]["reason"]


@pytest.mark.requires_mongo
def test_telling_the_owner_records_who_it_was_published_to(_require_mongo):
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            saved = await client.post("/horse-ledger/horse/care-plan-changes", json=await _tell(client))
        assert saved.status_code == 200, saved.text
        update = await db.owner_updates.find_one({"id": saved.json()["owner_update_id"]}, {"_id": 0})
        assert update["body"] == COPY and update["status"] == "published" and update["published_by"] == "manager"
        assert update["audience_user_ids"] == ["owner"]
    run_db(check)


@pytest.mark.requires_mongo
def test_without_telling_the_owner_nothing_is_published_as_before(_require_mongo):
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            saved = await client.post("/horse-ledger/horse/care-plan-changes", json={**CHANGE, "notify_owner": False})
        assert saved.status_code == 200, saved.text
        assert await db.care_plan_changes.count_documents({}) == 1
        assert await db.owner_updates.count_documents({}) == 0
    run_db(check)


@pytest.mark.requires_mongo
def test_a_later_owner_reads_no_reason_told_only_to_the_owner_before_them(_require_mongo):
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            told = await client.post("/horse-ledger/horse/care-plan-changes", json=await _tell(client, UNSEEN))
            assert told.status_code == 200, told.text
        await db.horses.update_one({"id": "horse"}, {"$set": {"secondary_owner_ids": ["owner2"]}})
        assert await _reason(db, "owner") == "Kicks the wall at night"
        assert await _reason(db, "owner2") is None   # told to the owner before them only
    run_db(check)


@pytest.mark.requires_mongo
def test_an_older_told_reason_reaches_only_a_reader_shown_to_have_been_told(_require_mongo):
    """Told before audiences were recorded, on a horse never transferred: with no record of who was told, the reason
    is withheld from everyone, its owner included. The update's delivery record naming the owner, or a co-owner added
    since, proves nothing on its own (the B12 ruling, 8 Dec 2026). A recorded change of hands naming the owner as its new
    owner, dated before the update, proves it for them, never for the co-owner it does not name; once the update itself
    is gone, nothing does."""
    async def check(db):
        from core import owner_update_email as oue
        await seed(db)
        async with _client(db) as client:
            told = await client.post("/horse-ledger/horse/care-plan-changes", json=await _tell(client, UNSEEN))
            assert told.status_code == 200, told.text
        update_id = told.json()["owner_update_id"]
        await db.owner_updates.update_one({"id": update_id}, {"$unset": {"audience_user_ids": ""}})   # as told before 6 Dec
        await db.horses.update_one({"id": "horse"}, {"$set": {"secondary_owner_ids": ["owner2"]}})
        assert await _reason(db, "owner") is None and await _reason(db, "owner2") is None
        update = await db.owner_updates.find_one({"id": update_id}, {"_id": 0})
        await db.task_events.insert_one({   # the update's delivery record, as emit_care_update wrote it
            "id": oue.event_id(update_id), "tenant_id": oue.TENANT, "barn_id": "barn", "event_type": oue.EVENT_TYPE,
            "category": oue.CATEGORY, "occurred_at": update["published_at"], "recipient_user_ids": ["owner", "owner2"],
            "payload_snapshot": {"owner_update_id": update_id, "priority": "routine"}, "dispatched_at": update["published_at"]})
        assert await _reason(db, "owner") is None and await _reason(db, "owner2") is None   # the record alone proves no one
        bought = (datetime.fromisoformat(update["published_at"]) - timedelta(days=1)).isoformat()
        await db.horse_transfer_requests.insert_one({"id": "tr-dated", "horse_id": "horse", "status": "accepted",
                                                     "accepted_at": bought, "from_owner_people": ["earlier-owner"],
                                                     "to_owner_user_id": "owner"})
        await db.horses.update_one({"id": "horse"}, {"$set": {"ownership_transfer_last_id": "tr-dated",
                                                              "ownership_transfer_last_at": bought}})
        assert await _reason(db, "owner") == "Kicks the wall at night"
        assert await _reason(db, "owner2") is None   # on the horse with no dated record: the change names only its buyer
        await db.owner_updates.delete_one({"id": update_id})   # the update itself gone: nothing shows who was told
        assert await _reason(db, "owner") is None
    run_db(check)


@pytest.mark.requires_mongo
def test_a_plan_only_editor_cannot_tell_the_owner(_require_mongo, monkeypatch):
    """A trainer with plan authority for this horse (QR-094) may change its turnout location but not publish an owner
    update about it: the preview, the save and the editor command each refuse with plan_fields_only, before anything
    is claimed or written. The change is one the trainer may save, so only the refusal to tell the owner applies."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")   # turnout plans on; trainer approvals (C72) off
    trainer = {"id": "trainer", "barn_id": "barn", "role": "trainer"}

    async def check(db):
        from core import care_plan_authority
        await seed(db)
        await db.horses.update_one({"id": "horse"}, {"$set": {"trainer_id": "trainer"}})   # on the trainer's roster
        assert await care_plan_authority.plan_editor(db, trainer, await db.horses.find_one({"id": "horse"}))
        moved = {"sections": {"turnout": {"pasture_paddock_assignment": "North paddock"}}, "reason": "Moved for the winter",
                 "effective_date": "2026-12-10"}
        async with _client(db) as manager:
            shown = await _preview(manager, moved)
            source = await manager.get("/editor-sources/care_editor_plan_change", params={"subject_id": "horse"})
        async with _client(db, trainer) as client:
            previewed = await client.post("/horse-ledger/horse/care-plan-changes/owner-preview", json=moved)
            saved = await client.post("/horse-ledger/horse/care-plan-changes", json=_told(shown, moved))
            commanded = await client.post("/editor-commands/care_editor_plan_change/save", json={
                "request_id": "care-tell-plan-only", "base_version": source.json()["source_version"],
                "data": _told(shown, moved),
                "context": {"subject_id": "horse", "record_id": None, "source_version": registry.SOURCE_VERSION}})
        refusal = "Ask a barn manager to tell the owner about this change."
        for refused in (previewed, saved):
            assert refused.status_code == 403, refused.text
            assert refused.json()["detail"] == {"code": "plan_fields_only", "message": refusal}, refused.text
        # The editor framework reports its validator's refusal as editor_command_rejected, with the validator's words.
        assert commanded.status_code == 403, commanded.text
        assert commanded.json()["detail"] == {"code": "editor_command_rejected", "message": refusal}
        assert await db.registered_editor_command_receipts.count_documents({}) == 0   # never claimed
        assert await db.care_plan_changes.count_documents({}) == 0
        assert await db.owner_updates.count_documents({}) == 0
        profile = await db.horse_care_profiles.find_one({"horse_id": "horse"}) or {}
        assert (profile.get("turnout") or {}).get("pasture_paddock_assignment") != "North paddock"
        # Without telling the owner, the same change is the trainer's to save.
        async with _client(db, trainer) as client:
            plain = await client.post("/horse-ledger/horse/care-plan-changes", json={**moved, "notify_owner": False})
        assert plain.status_code == 200, plain.text
        assert await db.owner_updates.count_documents({}) == 0
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("who", ["removed_manager", "other_barn_manager"])
def test_a_manager_the_owner_removed_or_of_another_barn_cannot_tell_the_owner(_require_mongo, who):
    """FD-27 and the current barn on the care-plan publication: the horse's own 404, and nothing written."""
    async def check(db):
        await seed(db)
        user = dict(MANAGER)
        async with _client(db) as client:
            shown = await _preview(client)   # shown to a manager allowed to tell the owner
        if who == "removed_manager":
            await db.horses.update_one({"id": "horse"}, {"$set": {"removed_custodian_user_ids": ["manager"]}})
        else:
            user["barn_id"] = "barn-other"
        async with _client(db, user) as client:
            previewed = await client.post("/horse-ledger/horse/care-plan-changes/owner-preview", json=CHANGE)
            refused = await client.post("/horse-ledger/horse/care-plan-changes", json=_told(shown))
        for answer in (previewed, refused):
            assert answer.status_code == 404, answer.text
        await _nothing_written(db)
    run_db(check)


@pytest.mark.requires_mongo
def test_an_owner_through_an_owner_record_reads_the_reason_they_were_told(_require_mongo):
    """The horse names an owner record (FF-07-R001), whose own people are its owners. They are recorded as the people
    behind it at publication, so the person told reads the reason; someone added to the record later does not. The
    record's own id is no reader and is not recorded (#1888, r4841719349)."""
    async def check(db):
        await seed(db)
        await db.users.insert_many([{"id": "rec_person", "barn_id": "barn", "role": "horse_owner"},
                                    {"id": "rec_later", "barn_id": "barn", "role": "horse_owner"}])
        await db.owners.insert_one({"id": "rec_1", "barn_id": "barn", "user_id": "rec_person", "user_ids": ["rec_person"]})
        await db.horses.update_one({"id": "horse"}, {"$set": {"owner_id": "rec_1"}})
        async with _client(db) as client:
            told = await client.post("/horse-ledger/horse/care-plan-changes", json=await _tell(client, UNSEEN))
        assert told.status_code == 200, told.text
        update = await db.owner_updates.find_one({"id": told.json()["owner_update_id"]}, {"_id": 0})
        assert update["audience_user_ids"] == ["rec_person"]
        await db.owners.update_one({"id": "rec_1"}, {"$push": {"user_ids": "rec_later"}})
        assert await _reason(db, "rec_person") == "Kicks the wall at night"
        assert await _reason(db, "rec_later") is None   # behind the record now, not when it was told
    run_db(check)


# ---------------- From CodeRabbit's first review of A (d4ea9ecf, 7 Dec 2026) ----------------

@pytest.mark.requires_mongo
def test_a_sale_during_the_save_is_refused_and_nothing_is_written(_require_mongo, monkeypatch):
    """The horse is read again after the save's checks, before anything is written. A change of hands that lands while
    the save is checked gives the update readers other than those the owner preview showed (part B): the save is
    refused, and the care plan, its change record and the owner update are all left unwritten. (Part A alone published
    it to the owner at publication.)"""
    from core import care_ledger_turnout

    async def check(db):
        await seed(db)
        real = care_ledger_turnout.gate_save

        async def sold_meanwhile(*args, **kwargs):
            await db.horses.update_one({"id": "horse"}, {"$set": {"owner_id": "owner2"}})
            return await real(*args, **kwargs)
        async with _client(db) as client:
            told = await _tell(client, UNSEEN)
            monkeypatch.setattr(care_ledger_turnout, "gate_save", sold_meanwhile)
            saved = await client.post("/horse-ledger/horse/care-plan-changes", json=told)
        assert saved.status_code == 409, saved.text
        assert saved.json()["detail"] == "Who reads this update changed since you reviewed it. Review it again before saving."
        await _nothing_written(db)
        profile = await db.horse_care_profiles.find_one({"horse_id": "horse"}, {"_id": 0}) or {}
        assert (profile.get("stall_bedding") or {}).get("stall_safety_notes") != "kicks the wall"
    run_db(check)


@pytest.mark.requires_mongo
def test_a_failed_read_of_the_readers_saves_nothing(_require_mongo, monkeypatch):
    """Who the update goes to is read before anything is written: if that read fails, the change is not saved without
    its owner update, and the care plan stays as it was."""
    from core import owner_update_publication
    real = owner_update_publication.audience_at_publish

    async def check(db):
        await seed(db)
        armed = _at_the_saves_final_read(monkeypatch)

        async def unreadable(*args, **kwargs):
            if armed:
                raise RuntimeError("the horse's readers could not be read")
            return await real(*args, **kwargs)
        monkeypatch.setattr(owner_update_publication, "audience_at_publish", unreadable)
        transport = httpx.ASGITransport(app=make_app(db, dict(MANAGER)), raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            saved = await client.post("/horse-ledger/horse/care-plan-changes", json=await _tell(client, UNSEEN))
        assert saved.status_code == 500
        await _nothing_written(db)
        profile = await db.horse_care_profiles.find_one({"horse_id": "horse"}, {"_id": 0}) or {}
        assert (profile.get("stall_bedding") or {}).get("stall_safety_notes") != "kicks the wall"
    run_db(check)


@pytest.mark.requires_mongo
def test_a_horse_that_left_the_barn_during_the_save_saves_nothing(_require_mongo, monkeypatch):
    """The readers are read from the horse as it is in this barn. If it is no longer here by then, the save is refused
    before anything is written, rather than published to the owners it had when the save began."""
    from core import care_ledger_turnout

    async def check(db):
        await seed(db)
        real = care_ledger_turnout.gate_save

        async def moved_meanwhile(*args, **kwargs):
            result = await real(*args, **kwargs)
            await db.horses.update_one({"id": "horse"}, {"$set": {"barn_id": "barn-elsewhere"}})
            return result
        monkeypatch.setattr(care_ledger_turnout, "gate_save", moved_meanwhile)
        async with _client(db) as client:
            saved = await client.post("/horse-ledger/horse/care-plan-changes", json=await _tell(client, UNSEEN))
        assert saved.status_code == 409, saved.text
        assert saved.json()["detail"] == "The horse changed while this was being saved. Open it again before saving."
        await _nothing_written(db)
        profile = await db.horse_care_profiles.find_one({"horse_id": "horse"}, {"_id": 0}) or {}
        assert (profile.get("stall_bedding") or {}).get("stall_safety_notes") != "kicks the wall"
    run_db(check)


# ---------------- From CodeRabbit's second review of A (ca6b5f72, 8 Dec 2026) ----------------

@pytest.mark.requires_mongo
def test_a_sale_after_the_readers_are_read_leaves_the_update_published_before_it(_require_mongo, monkeypatch):
    """The publication time is taken before the readers are read. A change of hands that lands after they are read is
    dated after the update, so the update stays one published before it, to the owner of that moment, and the buyer
    does not read its reason."""
    from core import owner_update_publication
    real = owner_update_publication.audience_at_publish
    sold = {}

    async def check(db):
        await seed(db)
        armed = _at_the_saves_final_read(monkeypatch)

        async def sold_after_the_read(db, horse, *at):
            readers = await real(db, horse, *at)   # the horse as the save read it, at its publication time
            if armed and not sold:
                sold["at"] = datetime.now(timezone.utc).isoformat()
                await db.horses.update_one({"id": "horse"}, {"$set": {
                    "owner_id": "owner2", "ownership_transfer_last_id": "tr-sale", "ownership_transfer_last_at": sold["at"]}})
            return readers
        monkeypatch.setattr(owner_update_publication, "audience_at_publish", sold_after_the_read)
        async with _client(db) as client:
            saved = await client.post("/horse-ledger/horse/care-plan-changes", json=await _tell(client, UNSEEN))
        assert saved.status_code == 200, saved.text
        assert sold, "the save's own read of the readers never ran"
        update = await db.owner_updates.find_one({"id": saved.json()["owner_update_id"]}, {"_id": 0})
        assert update["audience_user_ids"] == ["owner"]
        assert datetime.fromisoformat(update["published_at"]) < datetime.fromisoformat(sold["at"]), (update, sold)
        assert await _reason(db, "owner2") is None
    run_db(check)


@pytest.mark.requires_mongo
def test_a_horse_whose_change_of_hands_is_dated_after_the_save_is_not_told_about(_require_mongo):
    """A horse whose last change of hands is dated after the save's publication time has owners who were not its owners
    then: telling them is refused before anything is written. The same change saved without telling the owner is
    unaffected, and a change of hands whose date cannot be read shows no later change, so it refuses nothing."""
    async def check(db):
        await seed(db)
        later = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        await db.horses.update_one({"id": "horse"}, {"$set": {
            "owner_id": "owner2", "ownership_transfer_last_id": "tr-later", "ownership_transfer_last_at": later}})
        async with _client(db) as client:
            told = await client.post("/horse-ledger/horse/care-plan-changes", json=await _tell(client, UNSEEN))
            assert told.status_code == 409, told.text
            assert told.json()["detail"] == ("The horse's last change of hands is dated after this save. Check who owns "
                                             "it before telling the owner.")
            await _nothing_written(db)
            profile = await db.horse_care_profiles.find_one({"horse_id": "horse"}, {"_id": 0}) or {}
            assert (profile.get("stall_bedding") or {}).get("stall_safety_notes") != "kicks the wall"
            untold = await client.post("/horse-ledger/horse/care-plan-changes", json={**UNSEEN, "notify_owner": False})
            assert untold.status_code == 200, untold.text
            assert await db.owner_updates.count_documents({}) == 0
            await db.horses.update_one({"id": "horse"}, {"$set": {"ownership_transfer_last_at": "not a date"}})
            told = await client.post("/horse-ledger/horse/care-plan-changes", json=await _tell(client))
        assert told.status_code == 200, told.text
        update = await db.owner_updates.find_one({"id": told.json()["owner_update_id"]}, {"_id": 0})
        assert update["audience_user_ids"] == ["owner2"]
    run_db(check)


@pytest.mark.requires_mongo
def test_a_buyer_through_an_owner_record_reads_no_reason_told_before_they_bought(_require_mongo):
    """Told before audiences were recorded, then the horse was sold to an owner record (FF-07-R001) whose person the
    update's delivery record names. The recorded change of hands dates that person's ownership after the update, so
    the record proves nothing for them and they do not read the reason."""
    async def check(db):
        from core import owner_update_email as oue
        await seed(db)
        async with _client(db) as client:
            told = await client.post("/horse-ledger/horse/care-plan-changes", json=await _tell(client, UNSEEN))
        assert told.status_code == 200, told.text
        update_id = told.json()["owner_update_id"]
        await db.owner_updates.update_one({"id": update_id}, {"$unset": {"audience_user_ids": ""}})   # as told before 6 Dec
        update = await db.owner_updates.find_one({"id": update_id}, {"_id": 0})
        sold_at = (datetime.fromisoformat(update["published_at"]) + timedelta(seconds=1)).isoformat()
        await db.users.insert_one({"id": "buyer", "barn_id": "barn", "role": "horse_owner"})
        await db.owners.insert_one({"id": "rec_buyer", "barn_id": "barn", "user_id": "buyer", "user_ids": ["buyer"]})
        await db.horse_transfer_requests.insert_one({"id": "tr-sale", "horse_id": "horse", "status": "accepted",
                                                     "accepted_at": sold_at, "from_owner_people": ["owner"],
                                                     "from_owner_user_id": "owner"})
        await db.horses.update_one({"id": "horse"}, {"$set": {
            "owner_id": "rec_buyer", "ownership_transfer_last_id": "tr-sale", "ownership_transfer_last_at": sold_at}})
        await db.task_events.insert_one({   # the update's delivery record, naming the buyer
            "id": oue.event_id(update_id), "tenant_id": oue.TENANT, "barn_id": "barn", "event_type": oue.EVENT_TYPE,
            "category": oue.CATEGORY, "occurred_at": update["published_at"], "recipient_user_ids": ["buyer"],
            "payload_snapshot": {"owner_update_id": update_id, "priority": "routine"}, "dispatched_at": update["published_at"]})
        assert await _reason(db, "buyer") is None
    run_db(check)


# ---------------- From CodeRabbit's incremental review of A (ca6b5f72, 8 Dec 2026) ----------------

class _UpdatesUnreadable:
    """The database, except that reading owner updates fails."""
    def __init__(self, db):
        self._db = db

    def _updates(self):
        class Failing:
            def find(self, *_a, **_k):
                raise RuntimeError("owner updates unreadable")
            find_one = find
        return Failing()

    def __getattr__(self, name):
        return self._updates() if name == "owner_updates" else getattr(self._db, name)

    def __getitem__(self, name):
        return self._updates() if name == "owner_updates" else self._db[name]


@pytest.mark.requires_mongo
def test_an_unreadable_told_update_withholds_only_the_reasons_it_would_prove(_require_mongo):
    """The care history never fails because the updates that told the owner cannot be read. Without them nothing shows
    that the reader was told, so a reason released only by telling them is withheld; a reason owners saw anyway shows."""
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            for change in (CHANGE, UNSEEN):
                saved = await client.post("/horse-ledger/horse/care-plan-changes", json=await _tell(client, change))
                assert saved.status_code == 200, saved.text
        assert await _reason(db, "owner") == "Kicks the wall at night"   # readable: told, so shown
        app = make_app(_UpdatesUnreadable(db), {"id": "owner", "barn_id": "barn", "role": "horse_owner"})
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            listed = await client.get("/horse-ledger/horse/care-plan-changes")
        assert listed.status_code == 200, listed.text
        reasons = {tuple(row["fields"]): row["reason"] for row in listed.json()["changes"]}
        assert reasons == {("stall_bedding",): None, ("feeding",): "Switched to senior feed"}
    run_db(check)


# ---------------- From the independent review of 5b0064ea (8 Dec 2026) ----------------

@pytest.mark.requires_mongo
def test_the_editor_command_refuses_a_horse_changed_hands_after_now_before_it_is_claimed(_require_mongo):
    """The editor command checks the change of hands with its other checks, before the command is claimed. A horse
    whose last change of hands is dated after now is refused there, so the editor can show the refusal and release the
    draft, rather than a claimed command being left pending. Nothing is written."""
    async def check(db):
        await seed(db)
        later = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        await db.horses.update_one({"id": "horse"}, {"$set": {
            "owner_id": "owner2", "ownership_transfer_last_id": "tr-later", "ownership_transfer_last_at": later}})
        async with _client(db) as client:
            source = await client.get("/editor-sources/care_editor_plan_change", params={"subject_id": "horse"})
            assert source.status_code == 200, source.text
            commanded = await client.post("/editor-commands/care_editor_plan_change/save", json={
                "request_id": "care-tell-changed-hands", "base_version": source.json()["source_version"],
                "data": await _tell(client, UNSEEN),
                "context": {"subject_id": "horse", "record_id": None, "source_version": registry.SOURCE_VERSION}})
        assert commanded.status_code == 409, commanded.text
        assert commanded.json()["detail"] == {"code": "editor_command_rejected", "message":
                                              "The horse's last change of hands is dated after now. Check who owns it "
                                              "before telling the owner."}
        assert await db.registered_editor_command_receipts.count_documents({}) == 0   # never claimed
        await _nothing_written(db)
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("module, name", [("core.owner_update_readers", "guardian_horses"),
                                          ("core.care_item_instructions", "guarded_minor_owner_ids")],
                         ids=["c47_wards", "verified_wards"])
def test_a_failed_ward_lookup_does_not_withhold_the_owners_own_told_reason(_require_mongo, monkeypatch, module, name):
    """Each way a reader may have been told is found on its own. If finding the wards a guardian reads for fails, an
    owner who was told directly still reads the reason; only what a ward would prove is withheld."""
    import importlib
    calls = []

    async def broken(*_a, **_k):
        calls.append(name)
        raise RuntimeError("wards unreadable")

    async def check(db):
        await seed(db)
        async with _client(db) as client:
            told = await client.post("/horse-ledger/horse/care-plan-changes", json=await _tell(client, UNSEEN))
        assert told.status_code == 200, told.text
        monkeypatch.setattr(importlib.import_module(module), name, broken)
        assert await _reason(db, "owner") == "Kicks the wall at night"
        assert calls == [name]   # the ward lookup was made, and failed, while the owner read the reason
    run_db(check)


# ---------------- Part B: told exactly as previewed ----------------

@pytest.mark.requires_mongo
def test_the_owner_preview_shows_the_exact_copy_its_version_and_who_reads_it(_require_mongo):
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            shown = await _preview(client)
        assert shown["body"] == COPY
        # The update is published to the horse's owner, and the preview binds that (audience_user_ids). The owner has no
        # account here, so no one can read it now, and the preview names no one (the B12 recheck of 93696836, item 3).
        assert shown["audience_user_ids"] == ["owner"] and shown["audience"] == []
        assert shown["reviewed_version"] == ""   # no care profile yet
        await _nothing_written(db)   # a preview writes nothing
    run_db(check)


@pytest.mark.requires_mongo
def test_telling_the_owner_needs_the_copy_and_readers_shown(_require_mongo):
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            refused = await client.post("/horse-ledger/horse/care-plan-changes", json={**CHANGE, "notify_owner": True})
        assert refused.status_code == 422, refused.text
        await _nothing_written(db)
    run_db(check)


@pytest.mark.requires_mongo
def test_saving_with_the_copy_shown_publishes_exactly_it_with_its_receipt(_require_mongo):
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            shown = await _preview(client)
            saved = await client.post("/horse-ledger/horse/care-plan-changes", json=_told(shown))
        assert saved.status_code == 200, saved.text
        update = await db.owner_updates.find_one({"id": saved.json()["owner_update_id"]}, {"_id": 0})
        assert update["body"] == COPY and update["status"] == "published" and update["audience_user_ids"] == ["owner"]
        receipt = update["publication"]
        assert receipt["action"] == "care_plan_change" and receipt["published_by"] == "manager"
        assert receipt["body_sha256"] == hashlib.sha256(COPY.encode()).hexdigest()
        assert receipt["reviewed_version"] == "" and receipt["audience_shown"] == ["owner"] and receipt["audience_user_ids"] == ["owner"]
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("what", ["copy", "readers", "version"])
def test_a_change_between_the_preview_and_the_save_is_refused_and_nothing_is_written(_require_mongo, what):
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            shown = await _preview(client)
            body = _told(shown)
            if what == "copy":       # the reason, and so the owner's text, edited after the preview
                body["reason"] = "Switched to senior feed; owner to pay the difference"
            elif what == "readers":  # a second owner added after the preview
                await db.horses.update_one({"id": "horse"}, {"$set": {"secondary_owner_ids": ["owner2"]}})
            else:                    # the care profile changed by someone else after the preview
                await db.horse_care_profiles.insert_one({"id": "hcp", "horse_id": "horse", "barn_id": "barn",
                                                         "updated_at": "2026-12-05T09:00:00+00:00"})
            refused = await client.post("/horse-ledger/horse/care-plan-changes", json=body)
        assert refused.status_code == 409, refused.text
        assert await db.care_plan_changes.count_documents({}) == 0
        assert await db.owner_updates.count_documents({}) == 0
    run_db(check)


@pytest.mark.requires_mongo
def test_a_matching_retry_tells_the_owner_once_and_a_changed_retry_is_refused(_require_mongo):
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            adapter = "care_editor_plan_change"
            source = await client.get("/editor-sources/" + adapter, params={"subject_id": "horse"})
            assert source.status_code == 200, source.text
            shown = await _preview(client)
            body = {"request_id": "care-tell-1", "base_version": source.json()["source_version"], "data": _told(shown),
                    "context": {"subject_id": "horse", "record_id": None, "source_version": registry.SOURCE_VERSION}}
            first = await client.post(f"/editor-commands/{adapter}/save", json=body)
            assert first.status_code == 200 and first.json()["state"] == "completed", first.text
            again = await client.post(f"/editor-commands/{adapter}/save", json=body)
            assert again.json() == first.json()
            changed = await client.post(f"/editor-commands/{adapter}/save",
                                        json={**body, "data": _told(shown, owner_copy="Care plan updated: owner to pay more")})
            assert changed.status_code == 409, changed.text   # the same request with a changed copy: refused, nothing sent
            assert changed.json()["detail"]["code"] == "editor_command_mismatch"
        assert await db.owner_updates.count_documents({}) == 1   # told once
        assert await db.care_plan_changes.count_documents({}) == 1
        assert (await db.owner_updates.find_one({}))["body"] == COPY
    run_db(check)


@pytest.mark.requires_mongo
def test_the_editor_refuses_a_stale_owner_copy_before_claiming_the_command(_require_mongo):
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            adapter = "care_editor_plan_change"
            source = await client.get("/editor-sources/" + adapter, params={"subject_id": "horse"})
            shown = await _preview(client)
            await db.horses.update_one({"id": "horse"}, {"$set": {"secondary_owner_ids": ["owner2"]}})
            stale = await client.post(f"/editor-commands/{adapter}/save", json={
                "request_id": "care-tell-stale", "base_version": source.json()["source_version"], "data": _told(shown),
                "context": {"subject_id": "horse", "record_id": None, "source_version": registry.SOURCE_VERSION}})
        assert stale.status_code == 409, stale.text
        assert await db.registered_editor_command_receipts.count_documents({}) == 0   # never claimed
        await _nothing_written(db)
    run_db(check)


@pytest.mark.requires_mongo
def test_the_editor_refuses_a_reason_edited_after_the_owner_preview_before_claiming_the_command(_require_mongo):
    # The care record is unchanged, so the editor's own source check passes; only the owner copy no longer matches.
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            adapter = "care_editor_plan_change"
            source = await client.get("/editor-sources/" + adapter, params={"subject_id": "horse"})
            shown = await _preview(client)
            edited = _told(shown, reason="Switched to senior feed; owner to pay the difference")
            refused = await client.post(f"/editor-commands/{adapter}/save", json={
                "request_id": "care-tell-edited", "base_version": source.json()["source_version"], "data": edited,
                "context": {"subject_id": "horse", "record_id": None, "source_version": registry.SOURCE_VERSION}})
        assert refused.status_code == 409, refused.text
        assert await db.registered_editor_command_receipts.count_documents({}) == 0   # refused before it was claimed
        await _nothing_written(db)
    run_db(check)


@pytest.mark.requires_mongo
def test_the_editor_refuses_readers_changed_after_the_owner_preview_before_claiming_the_command(_require_mongo):
    """The readers change while the horse's record and care plan do not: a lease runs out between the owner preview and
    the save, so the editor's own source check passes and only the owner-copy check sees it. The save is refused before
    its command is claimed, so no receipt is left pending, and nothing is written."""
    async def check(db):
        await seed(db)
        ends = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        began = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        await db.users.insert_one({"id": "lessee", "barn_id": "barn", "role": "rider", "full_name": "Synthetic lessee"})
        await db.horses.update_one({"id": "horse"}, {"$set": {"lessee_user_ids": ["lessee"]}})
        await db.horse_access_grants.insert_one({
            "id": "lease", "horse_id": "horse", "barn_id": "barn", "grant_type": "lessee", "status": "active",
            "grantee_user_id": "lessee", "starts_at": began, "activated_at": began, "revoked_at": None, "ends_at": ends,
            "history": [{"at": began, "event": "granted", "actor_user_id": "owner", "status": "active"}]})
        async with _client(db) as client:
            adapter = "care_editor_plan_change"
            source = await client.get("/editor-sources/" + adapter, params={"subject_id": "horse"})
            shown = await _preview(client)
            assert shown["audience_user_ids"] == ["lessee", "owner"]
            # The lease runs out before the expiry pass has run: the horse still lists the lessee, so its record is
            # unchanged, but they are no longer a reader.
            await db.horse_access_grants.update_one(
                {"id": "lease"}, {"$set": {"ends_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}})
            again = await client.get("/editor-sources/" + adapter, params={"subject_id": "horse"})
            assert again.json()["source_version"] == source.json()["source_version"]   # the editor's own check passes
            assert (await _preview(client))["audience_user_ids"] == ["owner"]
            refused = await client.post(f"/editor-commands/{adapter}/save", json={
                "request_id": "care-tell-readers", "base_version": source.json()["source_version"], "data": _told(shown),
                "context": {"subject_id": "horse", "record_id": None, "source_version": registry.SOURCE_VERSION}})
        assert refused.status_code == 409, refused.text
        assert "Who reads this update changed" in refused.text
        assert await db.registered_editor_command_receipts.count_documents({}) == 0   # refused before it was claimed
        await _nothing_written(db)
    run_db(check)


# ---------------- Part B: the lead's ruling of 6 Dec 2026 ----------------

@pytest.mark.requires_mongo
@pytest.mark.parametrize("sent", ["omitted", "copy_without_choosing"])
def test_the_owner_is_told_only_when_the_saver_chose_to(_require_mongo, sent):
    """"Default 'Tell the owner' off": a save that does not choose it publishes nothing, even one carrying a previewed
    copy, and the change is recorded as not told."""
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            body = dict(CHANGE)
            if sent == "copy_without_choosing":
                body = {k: v for k, v in (await _tell(client)).items() if k != "notify_owner"}
            saved = await client.post("/horse-ledger/horse/care-plan-changes", json=body)
        assert saved.status_code == 200, saved.text
        assert saved.json()["notify_owner"] is False and not saved.json().get("owner_update_id")
        assert await db.care_plan_changes.count_documents({}) == 1
        assert await db.owner_updates.count_documents({}) == 0
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("who", ["removed_manager", "other_barn_manager"])
def test_an_identical_editor_retry_from_a_manager_no_longer_allowed_gets_no_receipt(_require_mongo, who):
    """"Return the original receipt on an authorized identical retry": the manager who told the owner is then removed
    from the horse by its owner (FD-27), or is acting in another barn. The same editor command again is refused, with
    no receipt, and the owner is not told again."""
    async def check(db):
        await seed(db)
        adapter = "care_editor_plan_change"
        async with _client(db) as client:
            source = await client.get("/editor-sources/" + adapter, params={"subject_id": "horse"})
            body = {"request_id": "care-tell-1", "base_version": source.json()["source_version"], "data": await _tell(client),
                    "context": {"subject_id": "horse", "record_id": None, "source_version": registry.SOURCE_VERSION}}
            first = await client.post(f"/editor-commands/{adapter}/save", json=body)
        assert first.status_code == 200 and first.json()["state"] == "completed", first.text
        user = dict(MANAGER)
        if who == "removed_manager":
            await db.horses.update_one({"id": "horse"}, {"$set": {"removed_custodian_user_ids": ["manager"]}})
        else:
            user["barn_id"] = "barn-other"
        async with _client(db, user) as client:
            again = await client.post(f"/editor-commands/{adapter}/save", json=body)
            receipt = await client.get(f"/editor-commands/{adapter}/save/care-tell-1")
        for refused in (again, receipt):
            assert refused.status_code in (403, 404), refused.text
            assert "owner_update_id" not in refused.text and "completed" not in refused.text
        assert await db.owner_updates.count_documents({}) == 1   # told once, by the first save
    run_db(check)


@pytest.mark.requires_mongo
def test_an_owner_is_refused_the_owner_preview(_require_mongo):
    """The owner preview names the readers and the version reviewed: staff's, never an owner's."""
    async def check(db):
        await seed(db)
        async with _client(db, {"id": "owner", "barn_id": "barn", "role": "horse_owner"}) as client:
            refused = await client.post("/horse-ledger/horse/care-plan-changes/owner-preview", json=CHANGE)
        assert refused.status_code == 403, refused.text
        assert "audience" not in refused.text and "reviewed_version" not in refused.text
        await _nothing_written(db)
    run_db(check)


# ---------------- Part B: from the independent review of 796430ce ----------------

@pytest.mark.requires_mongo
def test_an_identical_direct_retry_returns_the_original_change_and_tells_the_owner_once(_require_mongo):
    """The save route itself (no editor command, so no request id): its response is lost and the same save is sent
    again. The care profile version it was reviewed against is told about once, so the retry by the same manager, for
    exactly that change, is answered with the original change and its owner update; nothing is written or sent again."""
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            body = await _tell(client)
            first = await client.post("/horse-ledger/horse/care-plan-changes", json=body)
            assert first.status_code == 200, first.text
            profile, audits = await db.horse_care_profiles.find_one({"horse_id": "horse"}, {"_id": 0}), \
                await db.horse_ledger_audit.count_documents({})
            again = await client.post("/horse-ledger/horse/care-plan-changes", json=body)
        assert again.status_code == 200, again.text
        assert again.json()["id"] == first.json()["id"] and again.json()["owner_update_id"] == first.json()["owner_update_id"]
        assert await db.care_plan_changes.count_documents({}) == 1
        assert await db.owner_updates.count_documents({}) == 1
        assert await db.horse_care_profiles.find_one({"horse_id": "horse"}, {"_id": 0}) == profile   # nothing written
        assert await db.horse_ledger_audit.count_documents({}) == audits
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("who", ["same_manager", "another_manager", "changed_copy", "changed_readers"])
def test_a_changed_or_someone_elses_retry_of_a_told_version_is_refused(_require_mongo, who):
    """A save against a care profile version the owner was already told about, with a changed value (the copy is the
    same: its labels, date and reason), a changed copy or changed readers, or by another manager, is refused for a
    fresh review; nothing more is written."""
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            body = await _tell(client)
            first = await client.post("/horse-ledger/horse/care-plan-changes", json=body)
        assert first.status_code == 200, first.text
        user, retry = dict(MANAGER), dict(body)
        if who == "same_manager":
            retry["sections"] = {"feeding": {"grain_feed_type": "Junior"}}
        elif who == "changed_copy":
            retry["owner_copy"] = body["owner_copy"] + " (edited)"
        elif who == "changed_readers":
            retry["owner_audience_user_ids"] = body["owner_audience_user_ids"] + ["someone"]
        else:
            user["id"] = "manager2"
        async with _client(db, user) as client:
            refused = await client.post("/horse-ledger/horse/care-plan-changes", json=retry)
        assert refused.status_code == 409, refused.text
        assert first.json()["id"] not in refused.text
        assert await db.care_plan_changes.count_documents({}) == 1
        assert await db.owner_updates.count_documents({}) == 1
        assert (await db.horse_care_profiles.find_one({"horse_id": "horse"}))["feeding"]["grain_feed_type"] == "Senior"
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("profile", ["none_yet", "existing"])
def test_two_concurrent_identical_direct_saves_tell_the_owner_once(_require_mongo, monkeypatch, profile):
    """Two identical saves through the save route, both past the owner-copy check before either writes. The first
    writes the care profile; only then does the second reach its write (the review's sequence). The write is bound to
    the version reviewed, so the second is refused: one change, and the owner told once."""
    import asyncio
    from core import care_editor_commands as cec
    real, arrived, second_in, first_done = cec.update_one, [], None, None

    async def held(db_, collection, *args, **kwargs):
        if collection != "horse_care_profiles":
            return await real(db_, collection, *args, **kwargs)
        arrived.append(collection)
        if len(arrived) == 1:   # the first: past its check, waits for the second to be past its check too
            await asyncio.wait_for(second_in.wait(), 5)
            try:
                return await real(db_, collection, *args, **kwargs)
            finally:
                first_done.set()
        second_in.set()         # the second: writes only once the first has written
        await asyncio.wait_for(first_done.wait(), 5)
        return await real(db_, collection, *args, **kwargs)

    async def check(db):
        nonlocal second_in, first_done
        second_in, first_done = asyncio.Event(), asyncio.Event()
        await seed(db)
        if profile == "existing":
            await db.horse_care_profiles.insert_one({"id": "hcp", "horse_id": "horse", "barn_id": "barn",
                                                     "updated_at": "2026-12-05T09:00:00+00:00"})
        async with _client(db) as client:
            body = await _tell(client)
            monkeypatch.setattr(cec, "update_one", held)
            answers = await asyncio.gather(*(client.post("/horse-ledger/horse/care-plan-changes", json=body) for _ in range(2)))
        assert sorted(a.status_code for a in answers) in ([200, 200], [200, 409]), [a.text for a in answers]
        for answer in answers:   # the save that lost is told the first is still being recorded, or gets its answer
            assert answer.status_code == 200 or _unfinished(answer), answer.text
        assert len({a.json()["id"] for a in answers if a.status_code == 200}) == 1
        assert await db.care_plan_changes.count_documents({}) == 1
        assert await db.owner_updates.count_documents({}) == 1
    run_db(check)


# ---------------- Part B: from the independent review of 56108ebf ----------------

UNFINISHED = "care_plan_change_unfinished"


def _unfinished(answer):
    """Told the earlier save is still being recorded or did not finish; never asked to review the copy again."""
    detail = answer.json().get("detail")
    return isinstance(detail, dict) and detail.get("code") == UNFINISHED and "changed" not in answer.text


@pytest.mark.requires_mongo
def test_an_identical_direct_retry_while_the_first_is_still_saving_is_told_to_wait_not_to_review_again(_require_mongo, monkeypatch):
    """The first save has moved the care profile and is still recording the change and telling the owner when the same
    save arrives again. That retry is told the first is still being recorded, never that the owner's copy changed (which
    would lead to a second review and telling the owner twice). Once the first is done, the same save gets its answer."""
    import asyncio
    from core import care_editor_commands as cec
    real = cec.update_one
    written, release = asyncio.Event(), asyncio.Event()

    async def held(db_, collection, *args, **kwargs):
        result = await real(db_, collection, *args, **kwargs)
        if collection == "horse_care_profiles" and not written.is_set():
            written.set()            # the first save's profile write is done; it waits here before the rest
            await asyncio.wait_for(release.wait(), 5)
        return result

    async def check(db):
        await seed(db)
        async with _client(db) as client:
            body = await _tell(client)
            monkeypatch.setattr(cec, "update_one", held)
            first = asyncio.ensure_future(client.post("/horse-ledger/horse/care-plan-changes", json=body))
            await asyncio.wait_for(written.wait(), 5)
            during = await client.post("/horse-ledger/horse/care-plan-changes", json=body)
            release.set()
            first = await first
            after = await client.post("/horse-ledger/horse/care-plan-changes", json=body)
        assert during.status_code == 409, during.text
        assert _unfinished(during), during.text
        assert first.status_code == 200, first.text
        assert after.status_code == 200 and after.json()["id"] == first.json()["id"], after.text
        assert await db.care_plan_changes.count_documents({}) == 1
        assert await db.owner_updates.count_documents({}) == 1
    run_db(check)


@pytest.mark.requires_mongo
def test_an_identical_direct_retry_after_the_first_stopped_before_telling_the_owner_says_so(_require_mongo, monkeypatch):
    """The first save wrote the care profile and its change, then stopped before the owner update was written. The same
    save again is told it did not finish, so the history is checked first; it is not asked to review the copy again, and
    nothing more is written or sent."""
    from core import owner_update_readers

    async def boom(*args, **kwargs):
        raise RuntimeError("stopped before the owner update was written")

    async def check(db):
        await seed(db)
        async with _client(db) as client:
            body = await _tell(client)
            monkeypatch.setattr(owner_update_readers, "stamp", boom)
            with pytest.raises(RuntimeError):
                await client.post("/horse-ledger/horse/care-plan-changes", json=body)
            monkeypatch.undo()
            again = await client.post("/horse-ledger/horse/care-plan-changes", json=body)
        assert again.status_code == 409, again.text
        assert _unfinished(again), again.text
        assert await db.care_plan_changes.count_documents({}) == 1
        assert await db.owner_updates.count_documents({}) == 0
    run_db(check)


@pytest.mark.requires_mongo
def test_an_identical_direct_retry_after_a_later_told_save_still_returns_the_original_change(_require_mongo):
    """The owner is told about one change, then about a later one. The first save, sent again late, is still answered
    with its own change and owner update (its receipt names the version it was reviewed against), and nothing more is
    written or sent."""
    later = {"sections": {"feeding": {"grain_feed_type": "Junior"}}, "reason": "Back to junior feed",
             "effective_date": "2026-12-11"}

    async def check(db):
        await seed(db)
        async with _client(db) as client:
            body = await _tell(client)
            first = await client.post("/horse-ledger/horse/care-plan-changes", json=body)
            assert first.status_code == 200, first.text
            second = await client.post("/horse-ledger/horse/care-plan-changes", json=await _tell(client, later))
            assert second.status_code == 200, second.text
            again = await client.post("/horse-ledger/horse/care-plan-changes", json=body)
        assert again.status_code == 200, again.text
        assert again.json()["id"] == first.json()["id"] and again.json()["owner_update_id"] == first.json()["owner_update_id"]
        assert await db.care_plan_changes.count_documents({}) == 2
        assert await db.owner_updates.count_documents({}) == 2
        assert (await db.horse_care_profiles.find_one({"horse_id": "horse"}))["feeding"]["grain_feed_type"] == "Junior"
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("who", ["removed_manager", "other_barn_manager", "no_longer_a_manager"])
def test_an_identical_direct_retry_from_a_manager_no_longer_allowed_gets_no_change(_require_mongo, who):
    """"Return the original receipt on an authorized identical retry": the manager who told the owner through the save
    route is then removed from the horse (FD-27), acting in another barn, or no longer barn management. The same save
    again is refused, without the change or its owner update."""
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            body = await _tell(client)
            first = await client.post("/horse-ledger/horse/care-plan-changes", json=body)
        assert first.status_code == 200, first.text
        user = dict(MANAGER)
        if who == "removed_manager":
            await db.horses.update_one({"id": "horse"}, {"$set": {"removed_custodian_user_ids": ["manager"]}})
        elif who == "other_barn_manager":
            user["barn_id"] = "barn-other"
        else:
            user["role"] = "groom"
        async with _client(db, user) as client:
            again = await client.post("/horse-ledger/horse/care-plan-changes", json=body)
        assert again.status_code in (403, 404), again.text
        assert first.json()["id"] not in again.text and "owner_update_id" not in again.text
        assert await db.care_plan_changes.count_documents({}) == 1
        assert await db.owner_updates.count_documents({}) == 1
    run_db(check)


# ---------------- The lead's B12 ruling on 71095e46 (#1864, 8 Dec 2026): the saved editor ----------------

def _window(monkeypatch, window, act):
    """Run ``act(db)`` once in the save: after its authority checks, at the sender stamp (core/owner_update_readers.stamp),
    or inside the transaction that commits the owner update, after it has read who is publishing and before it holds
    what it read (core/owner_update_publication._hold)."""
    from core import owner_update_publication as publication, owner_update_readers
    module, name = (owner_update_readers, "stamp") if window == "after_the_authority_check" else (publication, "_hold")
    real, done = getattr(module, name), []

    async def hooked(db, *args, **kwargs):
        if not done:
            done.append(await act(db))
        return await real(db, *args, **kwargs)
    monkeypatch.setattr(module, name, hooked)
    return done


@pytest.mark.requires_mongo
@pytest.mark.parametrize("window", ["after_the_authority_check", "inside_the_commit"])
@pytest.mark.parametrize("loss", [None, "demoted", "withdrawn"])
def test_the_saved_editor_tells_the_owner_only_while_the_manager_still_may(_require_mongo, monkeypatch, loss, window):
    """The lead's B12 ruling on 71095e46 (#1864): "Tell the owner" from the saved editor is committed only while the
    manager still holds a role that tells the owner, in this barn. After the editor's checks their role changes to one
    that does not (a groom), or the barn ends their membership (their account moves to a workspace of its own): before
    the commit reads who they are now, or after. No owner update is published and nothing is sent; the change itself is
    saved, recorded as not told. What the editor's command receipt then says is the separate post-claim recovery
    question, and is not asserted here. The control: nothing changes, and the owner is told once, as shown."""
    from core import owner_update_email as oue
    sent = []

    async def test_delivery(db, doc, actor_user_id):   # the test delivery: nothing leaves the process
        sent.append(doc["id"])
    monkeypatch.setattr(oue, "enabled", lambda: True)
    monkeypatch.setattr(oue, "emit_care_update", test_delivery)

    async def lose(db):
        if loss == "demoted":
            await db.users.update_one({"id": "manager"}, {"$set": {"role": "groom"}})
        elif loss == "withdrawn":
            await db.users.update_one({"id": "manager"}, {"$set": {"barn_id": "ws-manager", "workspace": "private",
                                                                   "previous_workspace_id": "barn"},
                                                          "$inc": {"session_version": 1}})

    async def check(db):
        await seed(db)
        adapter = "care_editor_plan_change"
        async with _client(db) as client:
            source = await client.get("/editor-sources/" + adapter, params={"subject_id": "horse"})
            shown = await _preview(client)
            done = _window(monkeypatch, window, lose)
            saved = await client.post(f"/editor-commands/{adapter}/save", json={
                "request_id": "care-tell-role", "base_version": source.json()["source_version"], "data": _told(shown),
                "context": {"subject_id": "horse", "record_id": None, "source_version": registry.SOURCE_VERSION}})
        assert len(done) == 1, "the window was never entered"
        change = await db.care_plan_changes.find_one({}, {"_id": 0})
        if loss is None:
            assert saved.status_code == 200 and saved.json()["state"] == "completed", saved.text
            told = await db.owner_updates.find_one({}, {"_id": 0})
            assert told["body"] == COPY and told["published_by"] == "manager" and told["audience_user_ids"] == ["owner"]
            assert change["owner_update_id"] == told["id"] and sent == [told["id"]]
            return
        assert saved.status_code == 403, saved.text
        assert saved.json()["detail"] == ({"code": "plan_fields_only", "message": "Ask a barn manager to tell the owner about this change."}
                                          if loss == "demoted" else "You are not a member of that barn"), saved.text
        assert await db.owner_updates.count_documents({}) == 0 and sent == []
        assert change is not None and not change.get("owner_update_id"), change
    run_db(check)


# ---------------- The repair packet on #1888 (comment 7519428258, 8 Dec 2026): the saved editor after its claim ----------------
# "After an editor command is claimed, a refusal or lost response can leave it pending. Reconcile exact durable effects
# when available. A saved care change can legitimately have no owner update. Preserve that distinction and ensure retry
# cannot repeat a change or delivery."

ADAPTER = "care_editor_plan_change"


async def _editor_body(client, request_id, data):
    source = await client.get("/editor-sources/" + ADAPTER, params={"subject_id": "horse"})
    assert source.status_code == 200, source.text
    return {"request_id": request_id, "base_version": source.json()["source_version"], "data": data,
            "context": {"subject_id": "horse", "record_id": None, "source_version": registry.SOURCE_VERSION}}


async def _owner_chooses_email(db, monkeypatch):
    """The horse's owner has an account here, and owner-update email is on: a published update queues one delivery
    event (core/owner_update_email.emit_care_update, keyed by the update). Nothing is sent: no dispatcher runs."""
    from core import owner_update_email as oue
    await db.users.insert_one({"id": "owner", "barn_id": "barn", "role": "horse_owner", "full_name": "Synthetic owner",
                               "email": "owner@example.test", "account_status": "active", "role_status": "active",
                               "birthdate": "1980-01-01", "minor_status": "adult"})
    monkeypatch.setattr(oue, "enabled", lambda: True)


def _fails_once(monkeypatch, module, name, *, when=lambda *args, **kwargs: True, error=None):
    from fastapi import HTTPException
    real, failed = getattr(module, name), []

    async def once(*args, **kwargs):
        if not failed and when(*args, **kwargs):
            failed.append(True)
            raise error or HTTPException(503, "The answer was lost.")
        return await real(*args, **kwargs)
    monkeypatch.setattr(module, name, once)
    return failed


async def _effects(db):
    """What the saves wrote: the changes, the owner updates, and the delivery events queued for them."""
    return (await db.care_plan_changes.find({}, {"_id": 0}).to_list(None),
            await db.owner_updates.find({}, {"_id": 0}).to_list(None),
            await db.task_events.count_documents({"payload_snapshot.owner_update_id": {"$exists": True}}))


@pytest.mark.requires_mongo
def test_a_claimed_save_whose_owner_update_was_refused_completes_as_a_change_the_owner_was_not_told(_require_mongo,
                                                                                                    monkeypatch):
    """The editor's command is claimed and the change saved; then telling the owner is refused when it is committed
    (the manager's role changed to one that does not tell the owner). The answer is that refusal, and the command was
    left pending. The same command sent again completes it from what was saved: the change, as one the owner was not
    told about. No second change, no owner update, nothing queued."""
    async def demote(db):
        await db.users.update_one({"id": "manager"}, {"$set": {"role": "groom"}})

    async def check(db):
        await seed(db)
        await _owner_chooses_email(db, monkeypatch)
        async with _client(db) as client:
            body = await _editor_body(client, "care-tell-refused", await _tell(client))
            done = _window(monkeypatch, "after_the_authority_check", demote)
            first = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
            assert len(done) == 1 and first.status_code == 403, first.text
            await db.users.update_one({"id": "manager"}, {"$set": {"role": "barn_manager"}})   # theirs to send again
            again = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
            receipt = await client.get(f"/editor-commands/{ADAPTER}/save/care-tell-refused")
        changes, updates, events = await _effects(db)
        assert len(changes) == 1 and updates == [] and events == 0, (changes, updates, events)
        assert not changes[0].get("owner_update_id"), changes[0]
        assert again.status_code == 200, again.text
        assert again.json()["state"] == "completed", again.text
        assert again.json()["result"] == {"id": changes[0]["id"], "owner_told": False}, again.text
        assert receipt.status_code == 200 and receipt.json() == again.json(), receipt.text
    run_db(check)


@pytest.mark.requires_mongo
def test_a_claimed_save_that_told_the_owner_and_lost_its_link_completes_from_the_publication(_require_mongo, monkeypatch):
    """The editor's command is claimed, the change saved, the owner update published and its email queued; then
    recording the update on the change fails, and the command was left pending. The same command sent again completes
    from what was committed: the change and the update it published, with the change's link restored, so the history
    shows the owner was told. No second change, update or delivery event."""
    async def check(db):
        from core import care_editor_commands
        await seed(db)
        await _owner_chooses_email(db, monkeypatch)
        failed = _fails_once(monkeypatch, care_editor_commands, "update_one",
                             when=lambda _db, collection, *args, **kwargs: collection == "care_plan_changes")
        async with _client(db) as client:
            body = await _editor_body(client, "care-tell-link", await _tell(client))
            first = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
            assert failed and first.status_code == 503, first.text
            again = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
            history = await client.get("/horse-ledger/horse/care-plan-changes")
        changes, updates, events = await _effects(db)
        assert len(changes) == 1 and len(updates) == 1 and events == 1, (changes, updates, events)
        assert again.status_code == 200 and again.json()["state"] == "completed", again.text
        assert again.json()["result"] == {"id": changes[0]["id"], "owner_told": True, "owner_update_id": updates[0]["id"],
                                          "owner_readers": OWNER_READS}
        assert changes[0]["owner_update_id"] == updates[0]["id"]
        assert [(c["id"], c.get("owner_update_id")) for c in history.json()["changes"]] == [(changes[0]["id"], updates[0]["id"])]
    run_db(check)


async def _post_lost(client, body):
    """The editor command sent once, its answer lost: an error answer, or the request failing outright."""
    try:
        sent = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
    except Exception:  # noqa: BLE001 - the step's own error reached the client: the answer was lost
        return None
    assert sent.status_code >= 500, sent.text
    return sent


async def _stored_receipt(db, request_id):
    return await db.registered_editor_command_receipts.find_one({"request_id": request_id}, {"_id": 0})


# ---------------- The consolidated B12 corrections on a4f1cd79 (#1888, comment 7522535876), item 1 ----------------
# "Count an operation as completed only when durable evidence covers its required notification, material-change
# instruction review and section audit. In horse_ledger.py the initial history insert alone cannot establish completion.
# Cover partial execution as well as loss of the final acknowledgement after all required effects. An unfinished outcome
# can remain pending. Recovery must preserve the one original change."

@pytest.mark.requires_mongo
@pytest.mark.parametrize("stopped_at", ["notification", "instruction_review", "section_audit"])
def test_a_plain_save_that_stopped_after_its_history_insert_stays_pending(_require_mongo, monkeypatch, stopped_at):
    """A save that does not tell the owner: the change's history row is written, then the save stops at one of the steps
    that must follow it (the owners' turnout notices, the material-change instruction review, the section's audit row),
    so its command is left pending. The history row alone proves nothing more: the receipt read and the same command sent
    again both answer that it is still pending, and nothing is run again or written twice: one change, no owner update,
    no event, no audit row or review the stopped save did not write. (This reverses the earlier expectation on #1888,
    under which this command completed from the history row alone.)"""
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "true" if stopped_at == "instruction_review" else "false")

    async def check(db):
        from core import care_instruction_reviews as cir, care_ledger_turnout
        await seed(db)
        await _owner_chooses_email(db, monkeypatch)
        if stopped_at == "notification":
            failed = _fails_once(monkeypatch, care_ledger_turnout, "send_notices")
        elif stopped_at == "instruction_review":
            failed = _fails_once(monkeypatch, cir, "after_write")
        else:   # the section's audit row cannot be written: one already holds its place
            await db.horse_ledger_audit.create_index([("horse_id", 1), ("section", 1), ("action", 1)], unique=True)
            await db.horse_ledger_audit.insert_one({"id": "hla_earlier", "horse_id": "horse", "section": "feeding",
                                                    "action": "care_plan_changed"})
            failed = [True]
        async with _client(db) as client:
            body = await _editor_body(client, "care-quiet-partial", dict(CHANGE))
            await _post_lost(client, body)
            assert failed
            audits_before = await db.horse_ledger_audit.count_documents({})
            receipt = await client.get(f"/editor-commands/{ADAPTER}/save/care-quiet-partial")
            again = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
        changes, updates, events = await _effects(db)
        assert len(changes) == 1 and updates == [] and events == 0, (changes, updates, events)
        assert receipt.status_code == 200 and receipt.json()["state"] == "pending", receipt.text
        assert again.status_code == 200 and again.json()["state"] == "pending", again.text
        for answer in (receipt, again):
            assert changes[0]["id"] not in answer.text and "owner_told" not in answer.text, answer.text
        assert (await _stored_receipt(db, "care-quiet-partial"))["state"] == "pending"
        assert await db.horse_ledger_audit.count_documents({}) == audits_before   # nothing run again
    run_db(check)


@pytest.mark.requires_mongo
def test_a_plain_save_whose_answer_was_lost_after_every_follow_up_completes_as_saved(_require_mongo, monkeypatch):
    """The other side of item 1: the save writes its history row and every step that must follow it, and only its final
    acknowledgement is lost. The receipt read answers with what the save durably did (the change, the owner not told)
    and writes nothing; the same command sent again completes it with that answer. One change, one audit row, no owner
    update and nothing queued."""
    async def check(db):
        from core import editor_commands
        await seed(db)
        await _owner_chooses_email(db, monkeypatch)
        real, failed = editor_commands.validate_projection, []

        def lost(value):   # the acknowledgement of the save that ran to its end
            if not failed:
                failed.append(True)
                raise RuntimeError("The acknowledgement was lost.")
            return real(value)
        monkeypatch.setattr(editor_commands, "validate_projection", lost)
        async with _client(db) as client:
            body = await _editor_body(client, "care-quiet-acked", dict(CHANGE))
            await _post_lost(client, body)
            assert failed
            stored = await _stored_receipt(db, "care-quiet-acked")
            receipt = await client.get(f"/editor-commands/{ADAPTER}/save/care-quiet-acked")
            assert await _stored_receipt(db, "care-quiet-acked") == stored   # the read wrote nothing
            again = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
        changes, updates, events = await _effects(db)
        assert len(changes) == 1 and updates == [] and events == 0, (changes, updates, events)
        expected = {"id": changes[0]["id"], "owner_told": False}
        assert receipt.status_code == 200 and receipt.json()["state"] == "completed", receipt.text
        assert receipt.json()["result"] == expected == again.json()["result"], (receipt.text, again.text)
        assert again.json()["state"] == "completed" and (await _stored_receipt(db, "care-quiet-acked"))["state"] == "completed"
        assert await db.horse_ledger_audit.count_documents({"action": "care_plan_changed"}) == 1
    run_db(check)


@pytest.mark.requires_mongo
def test_a_claimed_save_with_no_proof_whether_the_owner_was_told_stays_pending(_require_mongo, monkeypatch):
    """The control: the change is saved, and committing the owner update fails in a way that proves nothing either way
    (the connection was lost, not a refusal). Nothing durable shows whether the owner was told, so the command is not
    completed from it: sent again, it is still pending, and nothing is written or sent again."""
    async def check(db):
        from core import owner_update_publication as publication
        await seed(db)
        await _owner_chooses_email(db, monkeypatch)
        failed = _fails_once(monkeypatch, publication, "commit_as_publisher", error=RuntimeError("The connection was lost."))
        async with _client(db) as client:
            body = await _editor_body(client, "care-tell-unknown", await _tell(client))
            with pytest.raises(RuntimeError):
                await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
            assert failed
            again = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
        changes, updates, events = await _effects(db)
        assert len(changes) == 1 and updates == [] and events == 0, (changes, updates, events)
        assert again.status_code == 200 and again.json()["state"] == "pending", again.text
    run_db(check)


# ---------------- Replay authority on the same frozen revision: the saved editor (#1888, the packet's added section) ----
# "The generic receipt GET and identical command POST can return a completed acknowledgment using the broader
# plan-editor check. They can bypass the Tell-the-owner validation applied to new commands. Use the original
# operation's stored identity when authorizing recovery. Verify both methods refuse owner-publication recovery for a
# former manager who now holds only turnout-plan authority. Preserve that person's permitted plan-only work and an
# eligible manager's receipt recovery."

MOVED = {"sections": {"turnout": {"pasture_paddock_assignment": "North paddock"}}, "reason": "Moved for the winter",
         "effective_date": "2026-12-10"}
PLAN_ONLY_REFUSAL = {"code": "plan_fields_only", "message": "Ask a barn manager to tell the owner about this change."}


async def _now_only_a_turnout_plan_editor(db, person):
    """The manager's role here changes to trainer, and the horse is on their roster: turnout-plan authority for it
    (QR-094, turnout plans on), and nothing that tells the owner."""
    from core import care_plan_authority
    await db.users.update_one({"id": person["id"]}, {"$set": {"role": person["role"]}})
    await db.horses.update_one({"id": "horse"}, {"$set": {"trainer_id": person["id"]}})
    assert await care_plan_authority.plan_editor(db, person, await db.horses.find_one({"id": "horse"}))


@pytest.mark.requires_mongo
@pytest.mark.parametrize("state", ["completed", "pending_after_a_lost_link"])
@pytest.mark.parametrize("method", ["receipt", "identical_command"])
def test_a_former_manager_now_only_a_turnout_plan_editor_recovers_no_owner_publication(_require_mongo, monkeypatch,
                                                                                      method, state):
    """The manager saved a care-plan change that told the owner, through the editor's command: completed, or left
    pending when recording the update on the change failed (its recovery would complete it from the publication). An
    eligible manager recovers the receipt (the control, before anything changes). Then the manager is made a trainer
    with turnout-plan authority for the horse only. Recovering the same command, by the receipt read or the identical
    command, is refused as telling the owner is refused to them now (plan_fields_only), with no acknowledgment, no
    change id and no owner update id; and nothing more is written or queued. Their own plan-only work still stands: a
    turnout change saved through the editor, not telling the owner, completes, and its receipt reads back."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")   # turnout plans on; trainer approvals (C72) off
    planner = {**MANAGER, "role": "trainer"}

    async def check(db):
        from core import care_editor_commands
        await seed(db)
        await _owner_chooses_email(db, monkeypatch)
        receipt_url = f"/editor-commands/{ADAPTER}/save/care-tell-former"
        failed = _fails_once(monkeypatch, care_editor_commands, "update_one",
                             when=lambda _db, collection, *a, **k: collection == "care_plan_changes"
                             and state == "pending_after_a_lost_link")
        async with _client(db) as client:
            body = await _editor_body(client, "care-tell-former", await _tell(client))
            first = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
            if state == "completed":
                assert first.status_code == 200 and first.json()["state"] == "completed", first.text
            else:
                assert failed and first.status_code == 503, first.text
                stored = await db.registered_editor_command_receipts.find_one({"request_id": "care-tell-former"})
                assert stored["state"] == "pending", stored
        before = await _effects(db)
        assert len(before[0]) == 1 and len(before[1]) == 1 and before[2] == 1, before
        if state == "completed":
            async with _client(db) as client:
                eligible = await client.get(receipt_url)
            assert eligible.status_code == 200 and eligible.json() == first.json(), eligible.text   # the control
        await _now_only_a_turnout_plan_editor(db, planner)
        async with _client(db, planner) as client:
            refused = await (client.get(receipt_url) if method == "receipt"
                             else client.post(f"/editor-commands/{ADAPTER}/save", json=body))
            plan_body = await _editor_body(client, "care-plan-only", dict(MOVED))
            plan_only = await client.post(f"/editor-commands/{ADAPTER}/save", json=plan_body)
            plan_receipt = await client.get(f"/editor-commands/{ADAPTER}/save/care-plan-only")
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"] == PLAN_ONLY_REFUSAL, refused.text
        for private in ("completed", "owner_update_id", "owner_told", before[0][0]["id"], before[1][0]["id"]):
            assert private not in refused.text, (private, refused.text)
        stored = await db.registered_editor_command_receipts.find_one({"request_id": "care-tell-former"})
        assert stored["state"] == ("completed" if state == "completed" else "pending"), stored   # nothing recovered
        assert plan_only.status_code == 200 and plan_only.json()["state"] == "completed", plan_only.text
        assert plan_only.json()["result"]["owner_told"] is False, plan_only.text
        assert plan_receipt.status_code == 200 and plan_receipt.json() == plan_only.json(), plan_receipt.text
        changes, updates, events = await _effects(db)
        assert len(changes) == 2 and updates == before[1] and events == 1, (changes, updates, events)
        assert [c.get("owner_update_id") for c in changes if c["id"] == before[0][0]["id"]] == \
            [before[0][0].get("owner_update_id")]   # the lost link is not restored for them
    run_db(check)


@pytest.mark.requires_mongo
def test_an_eligible_manager_recovers_the_pending_tell_the_owner_command_the_former_one_could_not(_require_mongo,
                                                                                                 monkeypatch):
    """The other control: the command left pending above, recovered by the manager while still a manager, completes from
    the publication, with the lost link restored, and its receipt reads back the same."""
    async def check(db):
        from core import care_editor_commands
        await seed(db)
        await _owner_chooses_email(db, monkeypatch)
        failed = _fails_once(monkeypatch, care_editor_commands, "update_one",
                             when=lambda _db, collection, *a, **k: collection == "care_plan_changes")
        async with _client(db) as client:
            body = await _editor_body(client, "care-tell-eligible", await _tell(client))
            first = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
            assert failed and first.status_code == 503, first.text
            receipt = await client.get(f"/editor-commands/{ADAPTER}/save/care-tell-eligible")
            again = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
        changes, updates, events = await _effects(db)
        assert len(changes) == 1 and len(updates) == 1 and events == 1, (changes, updates, events)
        expected = {"id": changes[0]["id"], "owner_told": True, "owner_update_id": updates[0]["id"],
                    "owner_readers": OWNER_READS}
        assert receipt.status_code == 200 and receipt.json()["state"] == "completed", receipt.text
        assert receipt.json()["result"] == expected and again.json() == receipt.json(), (receipt.text, again.text)
        assert changes[0]["owner_update_id"] == updates[0]["id"]
    run_db(check)


# ---------------- The independent review of the #1888 successor (8 Dec 2026) ----------------

class _Clock(datetime):
    """``datetime`` as routes/horse_ledger reads it, with a clock the test sets: ``now`` is ``_Clock.at``."""
    at = None

    @classmethod
    def now(cls, tz=None):
        return cls.at if tz is None else cls.at.astimezone(tz)


@pytest.mark.requires_mongo
def test_a_saved_editor_command_that_passes_midnight_saves_the_day_its_checked_copy_named(_require_mongo, monkeypatch):
    """The effective date on the saved editor (#1888, r4841719280; the independent review of the successor): with no
    effective date given, the command's copy is checked before it is claimed, just before midnight (UTC), and the save
    it then runs passes midnight. One reading of the clock, taken before the claim, names the day: the copy checked,
    the copy published and the change saved agree, and the command completes, rather than being refused after its
    claim with nothing saved and left pending."""
    from datetime import time as dt_time
    from core import care_editor_commands
    from routes import horse_ledger
    undated = {k: v for k, v in CHANGE.items() if k != "effective_date"}
    eve = datetime.combine(datetime.now(timezone.utc).date() - timedelta(days=1), dt_time(23, 59, 59, 900000),
                           tzinfo=timezone.utc)
    after, day = eve + timedelta(milliseconds=200), eve.date().isoformat()

    async def check(db):
        await seed(db)
        monkeypatch.setattr(_Clock, "at", eve)
        monkeypatch.setattr(horse_ledger, "datetime", _Clock)
        async with _client(db) as client:
            data = await _tell(client, undated)
            assert f" from {day}: " in data["owner_copy"], data["owner_copy"]
            body = await _editor_body(client, "care-midnight", data)
            real, reads = care_editor_commands.source_snapshot, []

            async def snapshot(*args, **kwargs):   # the second read is the claimed command's own, as it executes
                reads.append(True)
                if len(reads) == 2:
                    _Clock.at = after
                return await real(*args, **kwargs)
            monkeypatch.setattr(care_editor_commands, "source_snapshot", snapshot)
            saved = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
        assert len(reads) >= 2 and _Clock.at == after, "the command never passed midnight"
        assert saved.status_code == 200 and saved.json()["state"] == "completed", saved.text
        [change] = await db.care_plan_changes.find({}, {"_id": 0}).to_list(None)
        [update] = await db.owner_updates.find({}, {"_id": 0}).to_list(None)
        assert change["effective_date"] == day, change
        assert update["body"] == data["owner_copy"], update["body"]
        # The owner has no account here: told (published to them), with no one able to read it now.
        assert saved.json()["result"] == {"id": change["id"], "owner_told": True, "owner_update_id": update["id"],
                                          "owner_readers": []}
    run_db(check)


@pytest.mark.requires_mongo
def test_the_staff_history_carries_no_editor_command_reference(_require_mongo):
    """The independent review of the successor: the change a saved editor command made is stamped with that command,
    for its recovery to find (#1888, carried), but the staff history does not carry that internal reference."""
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            body = await _editor_body(client, "care-history", dict(CHANGE))
            saved = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
            history = await client.get("/horse-ledger/horse/care-plan-changes")
        assert saved.status_code == 200 and saved.json()["state"] == "completed", saved.text
        [stored] = await db.care_plan_changes.find({}, {"_id": 0}).to_list(None)
        assert stored.get("editor_command_id"), stored   # kept, for recovery
        assert history.status_code == 200 and history.json()["changes"], history.text
        assert all("editor_command_id" not in row for row in history.json()["changes"]), history.json()
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("method", ["receipt", "identical_command"])
def test_a_former_manager_is_refused_a_pending_tell_the_owner_command_that_saved_nothing(_require_mongo, monkeypatch,
                                                                                         method):
    """Replay authority on the saved editor's stored operation (#1888): the manager's command telling the owner is
    claimed, then stops before it saves anything (its answer lost), so no change and no result say what it was; only the
    operation stored on its claim does. The control: the manager, still a manager, reads its receipt as not yet
    confirmed. Once they are only a turnout-plan editor, recovering it, by the receipt read or the identical command, is
    refused as telling the owner is refused to them now (plan_fields_only); it stays pending and nothing is written."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")   # turnout plans on; trainer approvals (C72) off
    planner = {**MANAGER, "role": "trainer"}

    async def check(db):
        from fastapi import HTTPException
        from core import care_editor_commands
        await seed(db)
        receipt_url = f"/editor-commands/{ADAPTER}/save/care-tell-nothing"
        async with _client(db) as client:
            body = await _editor_body(client, "care-tell-nothing", await _tell(client))
            real, reads = care_editor_commands.source_snapshot, []

            async def snapshot(*args, **kwargs):   # the claimed command's own read, as it executes: the answer is lost
                reads.append(True)
                if len(reads) == 2:
                    raise HTTPException(503, "The answer was lost.")
                return await real(*args, **kwargs)
            monkeypatch.setattr(care_editor_commands, "source_snapshot", snapshot)
            first = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
            monkeypatch.setattr(care_editor_commands, "source_snapshot", real)
            eligible = await client.get(receipt_url)
        assert first.status_code == 503, first.text
        await _nothing_written(db)
        assert eligible.status_code == 200 and eligible.json()["state"] == "pending", eligible.text   # the control
        await _now_only_a_turnout_plan_editor(db, planner)
        async with _client(db, planner) as client:
            refused = await (client.get(receipt_url) if method == "receipt"
                             else client.post(f"/editor-commands/{ADAPTER}/save", json=body))
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"] == PLAN_ONLY_REFUSAL, refused.text
        stored = await db.registered_editor_command_receipts.find_one({"request_id": "care-tell-nothing"})
        assert stored["state"] == "pending", stored
        await _nothing_written(db)
    run_db(check)


# ---------------- The consolidated B12 corrections on a4f1cd79 (#1888, comment 7522535876), item 2 ----------------
# "Cover transient delivery enqueue failure even when the command already has a completed acknowledgement. Receipt GET
# must be truthful and side-effect-free. Provide idempotent repair on the proper authorized retry path. Verify archive
# and loss-of-authority controls and count at most one publication, eligible event and delivery."

async def _delivered(db, monkeypatch):
    """Runs the dispatcher once, with owner-update email on and the horse's owner choosing an email for each update, and
    returns what the test delivery adapter was handed: (reader, owner update id). Nothing leaves the process."""
    import notifications as N
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger,owner_update_email")
    await db.notification_preferences.update_one(
        {"user_id": "owner"}, {"$set": {"owner_update_email": "each",
                                        "owner_update_email_changed_at": "2026-01-01T00:00:00+00:00"}}, upsert=True)
    sent = []

    async def test_adapter(_db, uid, event, _mailer, to_email=None):
        sent.append((uid, event["payload_snapshot"].get("owner_update_id")))
        return "accepted"
    monkeypatch.setattr(N, "_deliver_email", test_adapter)
    await N.drain_once(db)
    return sent


async def _told_with_its_email_failing(db, monkeypatch, client, request_id, *, link_lost=False):
    """The manager tells the owner through the saved editor; queuing the update's email event fails once (a transient
    queue failure, logged; the save stands), so the command is left pending, its first answer saying the publication is
    committed and its delivery pending (the B12 recheck of 93696836, item 1); with ``link_lost`` recording the update on
    the change fails too, and the answer is lost. Returns the command body, the first answer and the change and
    update."""
    from core import care_editor_commands, owner_update_email as oue
    failed = _fails_once(monkeypatch, oue, "emit_care_update", error=RuntimeError("The queue is unavailable."))
    lost = _fails_once(monkeypatch, care_editor_commands, "update_one",
                       when=lambda _db, collection, *a, **k: link_lost and collection == "care_plan_changes")
    body = await _editor_body(client, request_id, await _tell(client))
    first = await (_post_lost(client, body) if link_lost else client.post(f"/editor-commands/{ADAPTER}/save", json=body))
    assert failed and bool(lost) == link_lost
    if not link_lost:
        assert first.status_code == 503 and first.json()["detail"]["code"] == "owner_update_email_not_queued", first.text
    changes, updates, events = await _effects(db)
    assert len(changes) == 1 and len(updates) == 1 and events == 0, (changes, updates, events)
    return body, first, changes[0], updates[0]


@pytest.mark.requires_mongo
@pytest.mark.parametrize("state", ["completed", "pending", "pending_after_a_lost_link"])
def test_a_tell_the_owner_command_whose_email_failed_to_queue_is_repaired_by_its_identical_retry_alone(_require_mongo,
                                                                                                      monkeypatch, state):
    """The manager's command told the owner, and the update's email event failed to queue: the command was left pending
    (the B12 recheck of 93696836, item 1), with or without the update recorded on the change; or (``completed``) its
    receipt was completed as one stored before that recheck, when such a save completed anyway. The
    receipt read answers truthfully with what was committed (the change and the update it published) and writes nothing:
    no event, no restored link, no change to the stored receipt. The same command sent again, by the manager still
    allowed to tell the owner, repairs what is missing: the change's link (only where none is recorded) and the update's
    one email event, keyed by the update. Sent a third time it adds nothing. One change, one publication, one event, and
    the owner is sent the update once through the test delivery adapter."""
    async def check(db):
        await seed(db)
        await _owner_chooses_email(db, monkeypatch)
        url = f"/editor-commands/{ADAPTER}/save/care-tell-queue"
        async with _client(db) as client:
            body, first, change, update = await _told_with_its_email_failing(
                db, monkeypatch, client, "care-tell-queue", link_lost=state == "pending_after_a_lost_link")
            expected = {"id": change["id"], "owner_told": True, "owner_update_id": update["id"],
                        "owner_readers": OWNER_READS}
            if state == "pending_after_a_lost_link":
                assert not change.get("owner_update_id"), change
            else:
                assert change["owner_update_id"] == update["id"], change
            if state == "completed":   # as an earlier save stored it: completed, its answer without the readers
                expected = {k: v for k, v in expected.items() if k != "owner_readers"}
                await db.registered_editor_command_receipts.update_one(
                    {"request_id": "care-tell-queue"}, {"$set": {"state": "completed", "result": expected}})
            stored = await _stored_receipt(db, "care-tell-queue")
            receipt = await client.get(url)
            assert receipt.status_code == 200 and receipt.json()["state"] == "completed", receipt.text
            assert receipt.json()["result"] == expected, receipt.text
            assert await _effects(db) == ([change], [update], 0)            # the read queued and restored nothing
            assert await _stored_receipt(db, "care-tell-queue") == stored    # and recorded nothing
            again = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
            assert again.status_code == 200 and again.json() == receipt.json(), again.text
            third = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
            assert third.status_code == 200 and third.json() == receipt.json(), third.text
        changes, updates, events = await _effects(db)
        assert len(changes) == 1 and len(updates) == 1 and events == 1, (changes, updates, events)
        assert changes[0]["owner_update_id"] == update["id"]
        assert (await _stored_receipt(db, "care-tell-queue"))["state"] == "completed"
        assert await _delivered(db, monkeypatch) == [("owner", update["id"])]
    run_db(check)


@pytest.mark.requires_mongo
def test_a_repair_that_cannot_queue_the_email_again_says_so_and_a_later_retry_queues_it_once(_require_mongo,
                                                                                            monkeypatch):
    """Idempotent repair: the identical retry finds the queue still unavailable. It answers so (503, send the same
    command again) rather than with a receipt that hides it, writes no second change or update and queues nothing; sent
    again once the queue is back, it queues the one event."""
    async def check(db):
        from core import owner_update_email as oue
        await seed(db)
        await _owner_chooses_email(db, monkeypatch)
        async with _client(db) as client:
            body, first, change, update = await _told_with_its_email_failing(db, monkeypatch, client, "care-tell-twice")
            again_failed = _fails_once(monkeypatch, oue, "emit_care_update", error=RuntimeError("Still unavailable."))
            again = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
            assert again_failed and again.status_code == 503, again.text
            assert change["id"] not in again.text and update["id"] not in again.text, again.text
            # The review's finding 7: shown through Check saved action, which says to check again and not to submit
            # again, the answer does not also say to send the save again.
            assert again.json()["detail"] == {"code": "owner_update_email_not_queued", "message":
                                              "The owner update is published, but its email is still not queued."}, again.text
            assert await _effects(db) == ([change], [update], 0)
            later = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
        assert later.status_code == 200 and later.json()["state"] == "completed", later.text
        assert later.json()["result"] == {"id": change["id"], "owner_told": True, "owner_update_id": update["id"],
                                          "owner_readers": OWNER_READS}, later.text
        assert await _effects(db) == ([change], [update], 1)
        assert await _delivered(db, monkeypatch) == [("owner", update["id"])]
    run_db(check)


async def _lose_tell_authority(db, loss):
    if loss == "demoted":
        await db.users.update_one({"id": "manager"}, {"$set": {"role": "groom"}})
    elif loss == "withdrawn":
        await db.users.update_one({"id": "manager"}, {"$set": {"barn_id": "ws-manager", "workspace": "private",
                                                               "previous_workspace_id": "barn"},
                                                      "$inc": {"session_version": 1}})
    elif loss == "account_suspended":
        await db.users.update_one({"id": "manager"}, {"$set": {"account_status": "suspended"}})


@pytest.mark.requires_mongo
@pytest.mark.parametrize("control", ["archived_since", "demoted", "withdrawn", "account_suspended"])
def test_the_repair_queues_nothing_for_an_archived_update_or_a_manager_who_may_no_longer_tell_the_owner(_require_mongo,
                                                                                                       monkeypatch,
                                                                                                       control):
    """The controls of item 2: the command completed with its email event unqueued, and then the update was archived,
    or the manager lost the authority to tell the owner (a groom now, their staff membership ended, or their account
    suspended). Archived: the identical retry answers with the publication's receipt and queues nothing, so nothing is
    delivered. Lost authority: the receipt read and the identical retry are refused as telling the owner is refused to
    them now, with no acknowledgment, and nothing is queued or delivered. One change and one publication throughout."""
    async def check(db):
        await seed(db)
        await _owner_chooses_email(db, monkeypatch)
        async with _client(db) as client:
            body, first, change, update = await _told_with_its_email_failing(db, monkeypatch, client, "care-tell-control")
            if control == "archived_since":
                await db.owner_updates.update_one({"id": update["id"]}, {"$set": {
                    "status": "archived", "archived_at": "2026-12-08T12:00:00+00:00", "archived_by": "manager"}})
            else:
                await _lose_tell_authority(db, control)
            receipt = await client.get(f"/editor-commands/{ADAPTER}/save/care-tell-control")
            again = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
        changes, updates, events = await _effects(db)
        assert len(changes) == 1 and len(updates) == 1 and events == 0, (changes, updates, events)
        if control == "archived_since":
            assert receipt.status_code == 200 and again.status_code == 200, (receipt.text, again.text)
            assert again.json() == receipt.json() and receipt.json()["state"] == "completed", again.text
            # Told when it was published; archived since, no one reads it now, so the answer names no one (the
            # independent review of this successor, finding 1, as the owner-update replay answers).
            assert receipt.json()["result"] == {"id": change["id"], "owner_told": True,
                                                "owner_update_id": update["id"]}, receipt.text
        else:
            for refused in (receipt, again):
                assert refused.status_code == 403, refused.text
                for private in ("completed", "owner_update_id", change["id"], update["id"]):
                    assert private not in refused.text, (private, refused.text)
        assert await _delivered(db, monkeypatch) == []
    run_db(check)


# ---------------- The consolidated B12 corrections on a4f1cd79 (#1888, comment 7522535876), item 3 ----------------
# "Where neither the claim, stored result nor durable evidence classifies the operation, require Tell authority or
# withhold the receipt on both GET and identical POST. Preserve verifiably plain historical receipts and authorized
# recovery. The reviewed evidence established exposure of status and possibly an identifier."

async def _as_a_legacy_claim(db, request_id, **result):
    """The claim as one stored before the operation was recorded on claims: no ``operation``, and its change (if any)
    carries no stamp of the command; with ``result``, the stored result replaced by that one (an older projection)."""
    change = {"$unset": {"operation": ""}}
    if result:
        change["$set"] = {"result": result}
    await db.registered_editor_command_receipts.update_one({"request_id": request_id}, change)
    # Changes saved then carried no stamp of their command either.
    await db.care_plan_changes.update_many({}, {"$unset": {"editor_command_id": ""}})
    stored = await _stored_receipt(db, request_id)
    assert "operation" not in stored, stored
    return stored


@pytest.mark.requires_mongo
@pytest.mark.parametrize("legacy", ["pending_with_nothing_saved", "completed_naming_no_change_found"])
@pytest.mark.parametrize("method", ["receipt", "identical_command"])
def test_a_legacy_claim_nothing_classifies_is_recovered_only_with_tell_authority(_require_mongo, monkeypatch, method,
                                                                                 legacy):
    """A claim stored before the operation was recorded on it, whose operation nothing durable shows: still pending with
    nothing saved (no change carries the command), or completed with an older result naming only a change id that no
    change of this barn has. It may have told the owner, so it is recovered only by someone who may tell the owner now.
    The control: the manager, still a manager, reads it. Once they are only a turnout-plan editor, the receipt read and
    the identical command are refused (plan_fields_only), with neither its state nor any id, and nothing is written."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    planner = {**MANAGER, "role": "trainer"}
    request_id = f"care-legacy-{legacy}"

    async def check(db):
        from fastapi import HTTPException
        from core import care_editor_commands
        await seed(db)
        async with _client(db) as client:
            body = await _editor_body(client, request_id, await _tell(client))
            if legacy == "pending_with_nothing_saved":
                real, reads = care_editor_commands.source_snapshot, []

                async def snapshot(*args, **kwargs):
                    reads.append(True)
                    if len(reads) == 2:
                        raise HTTPException(503, "The answer was lost.")
                    return await real(*args, **kwargs)
                monkeypatch.setattr(care_editor_commands, "source_snapshot", snapshot)
                first = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
                monkeypatch.setattr(care_editor_commands, "source_snapshot", real)
                assert first.status_code == 503, first.text
                stored = await _as_a_legacy_claim(db, request_id)
            else:
                first = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
                assert first.status_code == 200 and first.json()["state"] == "completed", first.text
                stored = await _as_a_legacy_claim(db, request_id, id="cpc_not_of_this_barn")
            eligible = await client.get(f"/editor-commands/{ADAPTER}/save/{request_id}")
        assert eligible.status_code == 200, eligible.text   # the control: authorized recovery
        before = await _effects(db)
        await _now_only_a_turnout_plan_editor(db, planner)
        async with _client(db, planner) as client:
            refused = await (client.get(f"/editor-commands/{ADAPTER}/save/{request_id}") if method == "receipt"
                             else client.post(f"/editor-commands/{ADAPTER}/save", json=body))
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"] == PLAN_ONLY_REFUSAL, refused.text
        for private in ("pending", "completed", "cpc_", "owner_update_id", "owner_told"):
            assert private not in refused.text, (private, refused.text)
        assert await _stored_receipt(db, request_id) == stored and await _effects(db) == before
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("method", ["receipt", "identical_command"])
def test_a_verifiably_plain_legacy_receipt_still_reads_back_for_its_plan_only_editor(_require_mongo, monkeypatch,
                                                                                     method):
    """The control of item 3: a legacy claim whose older result names a change of this barn that did not tell the owner
    and has no owner update is verifiably plain. Its saver, now only a turnout-plan editor, still reads it back and gets
    it from the identical command, as before."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    planner = {**MANAGER, "role": "trainer"}

    async def check(db):
        await seed(db)
        async with _client(db) as client:
            body = await _editor_body(client, "care-legacy-plain", dict(CHANGE))
            first = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
        assert first.status_code == 200 and first.json()["state"] == "completed", first.text
        change_id = first.json()["result"]["id"]
        await _as_a_legacy_claim(db, "care-legacy-plain", id=change_id)
        await _now_only_a_turnout_plan_editor(db, planner)
        async with _client(db, planner) as client:
            out = await (client.get(f"/editor-commands/{ADAPTER}/save/care-legacy-plain") if method == "receipt"
                         else client.post(f"/editor-commands/{ADAPTER}/save", json=body))
        assert out.status_code == 200 and out.json()["state"] == "completed", out.text
        assert out.json()["result"] == {"id": change_id}, out.text
    run_db(check)


# ---------------- The independent review of this successor (#1888 packet 7522535876) ----------------

@pytest.mark.requires_mongo
@pytest.mark.parametrize("told", [False, True])
def test_a_save_whose_instruction_review_was_not_recorded_is_never_completed(_require_mongo, monkeypatch, told):
    """Item 1, the review of the successor: the material-change instruction review fails to record inside the save
    (core/care_instruction_reviews.after_write logs it and reports ``recorded: False``; the change stands). Nothing
    durable covers that review, so the saved editor's command is not completed: its answer is not an acknowledgment,
    and the receipt read and the identical command both answer pending, whether or not the save told the owner. The
    save ran to its end otherwise: one change, its audit row, and (told) one publication."""
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "true")

    async def check(db):
        from core import care_instruction_reviews as cir
        await seed(db)
        await _owner_chooses_email(db, monkeypatch)
        failed = _fails_once(monkeypatch, cir, "record_change")
        async with _client(db) as client:
            body = await _editor_body(client, "care-review-gap", await _tell(client) if told else dict(CHANGE))
            first = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
            assert failed
            receipt = await client.get(f"/editor-commands/{ADAPTER}/save/care-review-gap")
            again = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
        assert first.status_code == 503 and "completed" not in first.text, first.text
        changes, updates, _events = await _effects(db)
        assert len(changes) == 1 and len(updates) == (1 if told else 0), (changes, updates)
        for answer in (receipt, again):
            assert answer.status_code == 200 and answer.json()["state"] == "pending", answer.text
            assert changes[0]["id"] not in answer.text and "owner_told" not in answer.text, answer.text
        assert (await _stored_receipt(db, "care-review-gap"))["state"] == "pending"
        assert await db.horse_ledger_audit.count_documents({"action": "care_plan_changed"}) == 1
    run_db(check)


@pytest.mark.requires_mongo
def test_the_receipt_read_of_a_tell_the_owner_command_checks_authority_by_reading_alone(_require_mongo, monkeypatch):
    """Item 2, the review of the successor: the receipt read writes nothing, not even the set-and-unset hold the commit
    puts on the rows its authority is read from (core/owner_update_publication._hold): the read checks Tell authority by
    reading them. The control: the identical command, which may repair, still holds them as the commit does."""
    async def check(db):
        from core import owner_update_publication as publication
        await seed(db)
        async with _client(db) as client:
            body = await _editor_body(client, "care-tell-read", await _tell(client))
            first = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
            assert first.status_code == 200 and first.json()["state"] == "completed", first.text
            real, held = publication._hold, []

            async def recording(*args, **kwargs):
                held.append(args[1])
                return await real(*args, **kwargs)
            monkeypatch.setattr(publication, "_hold", recording)
            receipt = await client.get(f"/editor-commands/{ADAPTER}/save/care-tell-read")
            assert receipt.status_code == 200 and receipt.json() == first.json(), receipt.text
            assert held == []
            again = await client.post(f"/editor-commands/{ADAPTER}/save", json=body)
        assert again.status_code == 200 and again.json() == first.json(), again.text
        assert "users" in held and "horses" in held, held   # the control
    run_db(check)
