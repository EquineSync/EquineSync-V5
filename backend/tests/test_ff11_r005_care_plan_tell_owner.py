"""FF-11-R005 (#1615; lead CQ10 on #1700, 24 Nov 2026): a care-plan change tells the owner only when the person
saving it chose to, and only with the exact owner-facing text and readers they were shown.

"Tell the owner" is off by default in the form (frontend). Telling the owner now needs the copy, the version and
the audience from the owner preview; a change to any of them between the preview and the save is refused, and the
care plan, its change record and the owner update are all left unwritten. The update published carries the same
receipt as one published from the owner-update routes. A retry of the same editor command replays the first save;
one with changed data is refused.

Real Mongo, private database, the care-editor routes in process (the harness of test_care_editor_recovery).
"""
import hashlib

import httpx
import pytest

from core import recovery_care_editors as registry
from test_care_editor_recovery import make_app, run_db, seed
from test_input_recovery import config  # noqa: F401  (autouse: input recovery on, test keys)

MANAGER = {"id": "manager", "barn_id": "barn", "role": "barn_manager"}
CHANGE = {"sections": {"feeding": {"grain_feed_type": "Senior"}}, "reason": "Switched to senior feed",
          "effective_date": "2026-12-10"}
COPY = "Care plan updated (feeding) from 2026-12-10: Switched to senior feed"


def _client(db, user=None):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app(db, dict(user or MANAGER))), base_url="http://test")


async def _preview(client, change=None):
    shown = await client.post("/horse-ledger/horse/care-plan-changes/owner-preview", json=change or CHANGE)
    assert shown.status_code == 200, shown.text
    return shown.json()


def _told(preview, base=None, **changed):
    return {**(base or CHANGE), "notify_owner": True, "owner_copy": preview["body"], "owner_reviewed_version": preview["reviewed_version"],
            "owner_audience_user_ids": preview["audience_user_ids"], **changed}


async def _nothing_written(db):
    assert await db.care_plan_changes.count_documents({}) == 0
    assert await db.owner_updates.count_documents({}) == 0
    profile = await db.horse_care_profiles.find_one({"horse_id": "horse"}) or {}
    assert (profile.get("feeding") or {}).get("grain_feed_type") != "Senior"


@pytest.mark.requires_mongo
def test_the_owner_preview_shows_the_exact_copy_its_version_and_who_reads_it(_require_mongo):
    async def check(db):
        await seed(db)
        async with _client(db) as client:
            shown = await _preview(client)
        assert shown["body"] == COPY
        assert shown["audience_user_ids"] == ["owner"] and shown["audience"] == [{"id": "owner", "name": "Owner"}]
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


# ---------------- From the review of 82973178 ----------------

@pytest.mark.requires_mongo
def test_a_later_owner_reads_no_reason_told_only_to_the_owner_before_them(_require_mongo):
    # A field owners never see: its reason reaches an owner only because they were told (the review of 82973178).
    unseen = {"sections": {"stall_bedding": {"stall_safety_notes": "kicks the wall"}}, "reason": "Kicks the wall at night",
              "effective_date": "2026-12-10"}

    async def check(db):
        await seed(db)
        async with _client(db) as client:
            told = await client.post("/horse-ledger/horse/care-plan-changes", json=_told(await _preview(client, unseen), unseen))
            assert told.status_code == 200, told.text
        await db.horses.update_one({"id": "horse"}, {"$set": {"secondary_owner_ids": ["owner2"]}})

        async def reason(uid):
            async with _client(db, {"id": uid, "barn_id": "barn", "role": "horse_owner"}) as client:
                listed = await client.get("/horse-ledger/horse/care-plan-changes")
            assert listed.status_code == 200, listed.text
            return listed.json()["changes"][0]["reason"]
        assert await reason("owner") == "Kicks the wall at night"
        assert await reason("owner2") is None   # told to the owner before them only
        await db.owner_updates.update_many({}, {"$unset": {"audience_user_ids": ""}})
        assert await reason("owner2") == "Kicks the wall at night"   # an update sent before audiences were recorded: as before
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
