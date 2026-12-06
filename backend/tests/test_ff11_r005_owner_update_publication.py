"""FF-11-R005, the rest of the row (#1615; lead CQ10 on #1700, 24 Nov 2026; founder FF11-1 and FF11-2, 15 Nov 2026).

FF11-2, "own trainers and management": only the horse's own trainers and barn management publish an update about
it. FF11-1, "frozen at publish": "The owners and lessees at the time it was sent, as training updates work; a later
owner doesn't read earlier ones." And the update is published exactly as reviewed: the publisher is shown the exact
owner-facing copy, its version and who will read it, publishing carries those three, and the publication's receipt
is bound to them. A change between the preview and the first publication, or a retry that changes the copy or the
audience, needs a fresh review and sends nothing.

Real Mongo, private database, the owner-update and notification routers in process, with a synthetic reporter
(``tr_own``, the horse's trainer, who writes the update), reviewer (``mgr``) and owner (``own``), and the
repository's test delivery adapter (``notifications._deliver_email`` replaced, as in test_owner_update_email).
"""
import asyncio
import hashlib
import os
import uuid

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI

BARN = "barn-ff11"
PEOPLE = {
    "mgr": {"role": "barn_manager"},     # barn management: the reviewer
    "tr_own": {"role": "trainer"},       # the horse's own trainer: the reporter
    "tr_other": {"role": "trainer"},     # a trainer in the barn, not this horse's
    "own": {"role": "horse_owner", "birthdate": "1980-01-01", "minor_status": "adult"},
    "own2": {"role": "horse_owner", "birthdate": "1981-01-01", "minor_status": "adult"},   # an owner added later
    "les": {"role": "horse_owner", "birthdate": "1982-01-01", "minor_status": "adult"},    # the horse's lessee
    "other_own": {"role": "horse_owner", "birthdate": "1983-01-01", "minor_status": "adult"},   # another horse's owner
}
EMAIL_ON = "dispatch_ledger,owner_update_email"
WALK = "Mercury finished the evening hand-walk."


def _scenario(callback, *, email=False):
    async def run():
        import notifications as N
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_ff11_{uuid.uuid4().hex[:8]}"]
        for uid, extra in PEOPLE.items():
            await db.users.insert_one({"id": uid, "barn_id": BARN, "email": f"{uid}@example.test", "account_status": "active",
                                       "role_status": "active", "full_name": uid.title(), **extra})
        await db.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Mercury", "owner_id": "own", "trainer_id": "tr_own"},
                                     {"id": "h2", "barn_id": BARN, "name": "Comet", "owner_id": "other_own", "trainer_id": "tr_own"}])
        acting = {"user": None}
        sent = []

        async def test_adapter(_db, uid, event, _mailer, to_email=None):   # the test delivery adapter
            sent.append((uid, event["payload_snapshot"].get("owner_update_id")))
            return "accepted"
        real = N._deliver_email
        N._deliver_email = test_adapter

        async def list_collection(coll, query=None, sort_field=None, limit=500):
            return await db[coll].find(query or {}, {"_id": 0}).sort(sort_field or "created_at", -1).to_list(limit)
        from routes.owner_updates import build_router
        app = FastAPI()
        app.include_router(build_router(db=db, get_current_user=lambda: acting["user"], list_collection=list_collection,
                                        clean=lambda d: {k: v for k, v in d.items() if k != "_id"},
                                        new_id=lambda: uuid.uuid4().hex), prefix="/api")
        app.include_router(N.build_router(db, lambda: acting["user"], include_sms_webhooks=False), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                def as_(uid):
                    acting["user"] = {"id": uid, "barn_id": BARN, **PEOPLE[uid]}
                    return api
                as_.sent = sent
                as_.drain = lambda: N.drain_once(db)
                await callback(db, as_)
        finally:
            N._deliver_email = real
            await client.drop_database(db.name)
            client.close()
    old = os.environ.get("COMMS_FEATURES")
    os.environ["COMMS_FEATURES"] = EMAIL_ON if email else ""
    try:
        asyncio.run(run())
    finally:
        if old is None:
            os.environ.pop("COMMS_FEATURES", None)
        else:
            os.environ["COMMS_FEATURES"] = old


async def _draft(as_, author="tr_own", body=WALK, horse="h1", **extra):
    created = await as_(author).post("/api/owner-updates", json={"horse_id": horse, "body": body, **extra})
    assert created.status_code == 200, created.text
    return created.json()


async def _preview(as_, who, update_id):
    shown = await as_(who).get(f"/api/owner-updates/{update_id}/publication-preview")
    assert shown.status_code == 200, shown.text
    return shown.json()


def _reviewed(preview, request_id=None, **changed):
    return {"request_id": request_id or uuid.uuid4().hex, "reviewed_version": preview["reviewed_version"],
            "body": preview["body"], "audience_user_ids": preview["audience_user_ids"], **changed}


async def _publish(as_, who, update_id, request_id=None, **changed):
    preview = await _preview(as_, who, update_id)
    return await as_(who).post(f"/api/owner-updates/{update_id}/publish", json=_reviewed(preview, request_id, **changed))


async def _published(as_, publisher="mgr", body=WALK):
    draft = await _draft(as_, body=body)
    out = await _publish(as_, publisher, draft["id"])
    assert out.status_code == 200, out.text
    return out.json()


async def _submitted(as_, author="tr_own", body=WALK):
    draft = await _draft(as_, author=author, body=body)
    assert (await as_(author).post(f"/api/owner-updates/{draft['id']}/submit")).status_code == 200
    return draft


async def _approve(as_, who, update_id, request_id=None, **changed):
    preview = await _preview(as_, who, update_id)
    return await as_(who).post(f"/api/owner-updates/{update_id}/approve", json=_reviewed(preview, request_id, **changed))


async def _choose_each(as_, who="own"):
    chosen = await as_(who).put("/api/notifications/owner-update-email", json={"cadence": "each"})
    assert chosen.status_code == 200, chosen.text


# ---------------- FF11-2: who may publish ----------------

def test_a_trainer_who_is_not_the_horses_own_may_not_publish_its_update():
    async def check(db, as_):
        draft = await _draft(as_)
        assert (await as_("tr_other").get(f"/api/owner-updates/{draft['id']}/publication-preview")).status_code == 403
        shown = await _preview(as_, "mgr", draft["id"])
        refused = await as_("tr_other").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown))
        assert refused.status_code == 403, refused.text
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["status"] == "draft"
    _scenario(check)


def test_a_trainer_who_is_not_the_horses_own_may_not_approve_its_update():
    async def check(db, as_):
        draft = await _submitted(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        refused = await as_("tr_other").post(f"/api/owner-updates/{draft['id']}/approve", json=_reviewed(shown))
        assert refused.status_code == 403, refused.text
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["status"] == "pending_review"
    _scenario(check)


@pytest.mark.parametrize("publisher", ["tr_own", "mgr"])
def test_the_horses_own_trainer_and_barn_management_publish_as_before(publisher):
    async def check(db, as_):
        draft = await _draft(as_)
        published = await _publish(as_, publisher, draft["id"])
        assert published.status_code == 200, published.text
        assert published.json()["status"] == "published" and published.json()["published_by"] == publisher
    _scenario(check)


@pytest.mark.parametrize("reviewer", ["tr_own", "mgr"])
def test_the_horses_own_trainer_and_barn_management_approve_as_before(reviewer):
    async def check(db, as_):
        draft = await _submitted(as_, author="tr_own" if reviewer == "mgr" else "mgr")
        approved = await _approve(as_, reviewer, draft["id"])
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "published" and approved.json()["reviewed_by"] == reviewer
    _scenario(check)


# ---------------- FF11-1: the audience is the owners and lessees at publish ----------------

async def _lease(db, uid, horse="h1"):
    from datetime import datetime, timedelta, timezone
    await db.horses.update_one({"id": horse}, {"$addToSet": {"lessee_user_ids": uid}})
    await db.horse_access_grants.insert_one({
        "id": f"lease-{uid}", "horse_id": horse, "barn_id": BARN, "grant_type": "lessee", "status": "active",
        "grantee_user_id": uid, "ends_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()})


def test_a_published_update_records_the_owners_and_lessees_of_that_moment():
    async def check(db, as_):
        await _lease(db, "les")
        update = await _published(as_)
        assert (await db.owner_updates.find_one({"id": update["id"]}))["audience_user_ids"] == ["les", "own"]
    _scenario(check)


def test_an_approved_update_records_its_audience_too():
    async def check(db, as_):
        draft = await _submitted(as_)
        assert (await _approve(as_, "mgr", draft["id"])).status_code == 200
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["audience_user_ids"] == ["own"]
    _scenario(check)


def test_a_later_owner_doesnt_read_an_update_published_before_them():
    async def check(db, as_):
        earlier = await _published(as_)
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        later = await _published(as_, body="Mercury had his feet trimmed.")
        listed = [row["id"] for row in (await as_("own2").get("/api/owner-updates")).json()]
        assert listed == [later["id"]]
        assert (await as_("own2").get(f"/api/owner-updates/{earlier['id']}")).status_code == 404
        assert (await as_("own2").get(f"/api/owner-updates/{later['id']}")).status_code == 200
        # The owner it was sent to still reads both, as before.
        assert sorted(row["id"] for row in (await as_("own").get("/api/owner-updates")).json()) == sorted([earlier["id"], later["id"]])
        assert (await as_("own").get(f"/api/owner-updates/{earlier['id']}")).status_code == 200
    _scenario(check)


def test_an_update_published_before_audiences_were_recorded_reads_as_before():
    async def check(db, as_):
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        await db.owner_updates.insert_one({
            "id": "legacy", "horse_id": "h1", "barn_id": BARN, "body": "An older update.", "kind": "routine",
            "visibility": "owner_facing", "status": "published", "author_user_id": "mgr", "published_by": "mgr",
            "published_at": "2026-11-01T10:00:00+00:00", "created_at": "2026-11-01T10:00:00+00:00"})
        for reader in ("own", "own2"):
            assert [row["id"] for row in (await as_(reader).get("/api/owner-updates")).json()] == ["legacy"], reader
            assert (await as_(reader).get("/api/owner-updates/legacy")).status_code == 200, reader
    _scenario(check)


def test_the_email_audience_is_the_audience_recorded_at_publish():
    async def check(db, as_):
        from core import owner_update_email as oue
        update = await _published(as_)
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        doc = await db.owner_updates.find_one({"id": update["id"]}, {"_id": 0})
        assert await oue.care_update_audience(db, doc) == ["own"]   # never the later owner
        legacy = {k: v for k, v in doc.items() if k != "audience_user_ids"}
        assert await oue.care_update_audience(db, legacy) == ["own", "own2"]   # an older row: as before
    _scenario(check)


def test_the_daily_digest_carries_only_updates_published_to_its_reader():
    async def check(db, as_):
        from datetime import datetime, timedelta, timezone
        from core import owner_update_email as oue
        for who in ("own", "own2"):
            chosen = await as_(who).put("/api/notifications/owner-update-email", json={"cadence": "daily"})
            assert chosen.status_code == 200, chosen.text
        earlier = await _published(as_)
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        later = await _published(as_, body="Mercury had his feet trimmed.")
        since = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        until = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()

        async def digest(uid):
            prefs = await db.notification_preferences.find_one({"user_id": uid}, {"_id": 0})
            return [row["owner_update_id"] for row in await oue.digest_updates(db, uid, prefs, since, until)]
        assert await digest("own2") == [later["id"]]   # never the update published before them
        assert await digest("own") == [earlier["id"], later["id"]]
    _scenario(check, email=True)


# ---------------- Published exactly as reviewed ----------------

def test_the_preview_shows_the_exact_copy_its_version_and_who_will_read_it():
    async def check(db, as_):
        await _lease(db, "les")
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        stored = await db.owner_updates.find_one({"id": draft["id"]})
        assert shown == {"update_id": draft["id"], "horse_id": "h1", "body": WALK, "reviewed_version": stored["updated_at"],
                         "visibility": "owner_facing", "audience_user_ids": ["les", "own"],
                         "audience": [{"id": "les", "name": "Les"}, {"id": "own", "name": "Own"}]}
    _scenario(check)


def test_publishing_and_approving_need_the_reviewed_copy_version_and_audience():
    async def check(db, as_):
        draft = await _draft(as_)
        assert (await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish")).status_code == 422
        pending = await _submitted(as_, body="Mercury had his feet trimmed.")
        assert (await as_("mgr").post(f"/api/owner-updates/{pending['id']}/approve")).status_code == 422
        for update_id, status in ((draft["id"], "draft"), (pending["id"], "pending_review")):
            assert (await db.owner_updates.find_one({"id": update_id}))["status"] == status
    _scenario(check)


def test_an_edit_after_the_preview_is_refused_until_it_is_reviewed_again():
    async def check(db, as_):
        await _choose_each(as_)
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        edited = await as_("tr_own").patch(f"/api/owner-updates/{draft['id']}", json={"body": "Mercury was lame on the walk."})
        assert edited.status_code == 200, edited.text
        stale = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown))
        assert stale.status_code == 409, stale.text
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["status"] == "draft"
        await as_.drain()
        assert as_.sent == []   # nothing sent
        fresh = await _publish(as_, "mgr", draft["id"])   # reviewed again: the edited copy goes out
        assert fresh.status_code == 200 and fresh.json()["body"] == "Mercury was lame on the walk."
    _scenario(check, email=True)


def test_an_owner_added_after_the_preview_is_refused_until_it_is_reviewed_again():
    async def check(db, as_):
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        stale = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown))
        assert stale.status_code == 409, stale.text
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["status"] == "draft"
        again = await _preview(as_, "mgr", draft["id"])
        assert again["audience_user_ids"] == ["own", "own2"]
        published = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(again))
        assert published.status_code == 200
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["audience_user_ids"] == ["own", "own2"]
    _scenario(check)


def test_a_copy_other_than_the_one_shown_is_refused():
    async def check(db, as_):
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        refused = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish",
                                        json=_reviewed(shown, body="Mercury is ready to be sold."))
        assert refused.status_code == 409, refused.text
        stored = await db.owner_updates.find_one({"id": draft["id"]})
        assert stored["status"] == "draft" and stored["body"] == WALK
    _scenario(check)


def test_the_receipt_binds_the_copy_its_reviewed_version_and_the_audience():
    async def check(db, as_):
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        published = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-0001"))
        assert published.status_code == 200, published.text
        receipt = (await db.owner_updates.find_one({"id": draft["id"]}))["publication"]
        assert receipt["action"] == "publish" and receipt["published_by"] == "mgr"
        assert receipt["body_sha256"] == hashlib.sha256(WALK.encode()).hexdigest()
        assert receipt["reviewed_version"] == shown["reviewed_version"]
        assert receipt["audience_shown"] == ["own"] and receipt["audience_user_ids"] == ["own"]
        assert receipt["request_key"] and "pub-0001" not in str(receipt)   # keyed, not the raw request id
    _scenario(check)


def test_a_matching_retry_delivers_once():
    async def check(db, as_):
        await _choose_each(as_)
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        first = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-0001"))
        assert first.status_code == 200, first.text
        await as_.drain()
        again = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-0001"))
        assert again.status_code == 200, again.text
        assert again.json()["publication"] == first.json()["publication"]
        await as_.drain()
        assert as_.sent == [("own", draft["id"])]   # delivered once
    _scenario(check, email=True)


def test_a_matching_retry_after_the_email_failed_to_queue_delivers_it_once():
    async def check(db, as_):
        from core import owner_update_email as oue
        await _choose_each(as_)
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        real, failures = oue.emit_care_update, []

        async def fails_once(*args, **kwargs):
            if not failures:
                failures.append(1)
                raise RuntimeError("the email event could not be queued")
            return await real(*args, **kwargs)
        oue.emit_care_update = fails_once
        try:
            first = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-0001"))
            assert first.status_code == 200, first.text   # published; the email never blocks it
            await as_.drain()
            assert as_.sent == []
            for _ in range(2):   # the client retries the same request
                again = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-0001"))
                assert again.status_code == 200, again.text
                await as_.drain()
        finally:
            oue.emit_care_update = real
        assert as_.sent == [("own", draft["id"])]   # queued by the retry, delivered once
    _scenario(check, email=True)


def test_a_retry_with_changed_copy_needs_a_fresh_review_and_sends_nothing_new():
    async def check(db, as_):
        await _choose_each(as_)
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        assert (await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-0001"))).status_code == 200
        await as_.drain()
        changed = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish",
                                        json=_reviewed(shown, "pub-0001", body="Mercury is ready to be sold."))
        assert changed.status_code == 409, changed.text
        stored = await db.owner_updates.find_one({"id": draft["id"]})
        assert stored["body"] == WALK and stored["publication"]["body_sha256"] == hashlib.sha256(WALK.encode()).hexdigest()
        await as_.drain()
        assert as_.sent == [("own", draft["id"])]   # the reviewed copy, once; no changed content sent
    _scenario(check, email=True)


def test_a_retry_with_a_changed_audience_needs_a_fresh_review_and_adds_no_one():
    async def check(db, as_):
        await _choose_each(as_)
        await _choose_each(as_, "own2")
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        assert (await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-0001"))).status_code == 200
        await as_.drain()
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        widened = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish",
                                        json=_reviewed(shown, "pub-0001", audience_user_ids=["own", "own2"]))
        assert widened.status_code == 409, widened.text
        stored = await db.owner_updates.find_one({"id": draft["id"]})
        assert stored["audience_user_ids"] == ["own"] and stored["publication"]["audience_user_ids"] == ["own"]
        await as_.drain()
        assert as_.sent == [("own", draft["id"])]   # no recipient added
        assert (await as_("own2").get(f"/api/owner-updates/{draft['id']}")).status_code == 404
    _scenario(check, email=True)


def test_approval_publishes_exactly_as_reviewed_and_a_resubmission_needs_a_fresh_review():
    async def check(db, as_):
        await _choose_each(as_)
        draft = await _submitted(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        sent_back = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/request-changes", json={"review_note": "Say which leg."})
        assert sent_back.status_code == 200, sent_back.text
        assert (await as_("tr_own").patch(f"/api/owner-updates/{draft['id']}", json={"body": "Mercury walked sound on the left fore."})).status_code == 200
        assert (await as_("tr_own").post(f"/api/owner-updates/{draft['id']}/submit")).status_code == 200
        stale = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/approve", json=_reviewed(shown))
        assert stale.status_code == 409, stale.text
        approved = await _approve(as_, "mgr", draft["id"], "apr-0001")
        assert approved.status_code == 200, approved.text
        receipt = approved.json()["publication"]
        assert receipt["action"] == "approve" and receipt["audience_user_ids"] == ["own"]
        assert receipt["body_sha256"] == hashlib.sha256(b"Mercury walked sound on the left fore.").hexdigest()
        await as_.drain()
        assert as_.sent == [("own", draft["id"])]
    _scenario(check, email=True)


def test_the_staff_note_other_horses_and_unsaved_ai_text_never_reach_the_owner():
    async def check(db, as_):
        await _choose_each(as_)
        draft = await _draft(as_, ai_draft="RAW MODEL OUTPUT: owner seems difficult", staff_note="Owner owes three months.")
        stored = await db.owner_updates.find_one({"id": draft["id"]})
        assert "ai_draft" not in stored and "staff_note" not in stored   # never stored on the update
        assert (await as_("tr_own").post(f"/api/owner-updates/{draft['id']}/submit")).status_code == 200
        note = "Private: check the bill dispute before this goes out."
        assert (await as_("mgr").post(f"/api/owner-updates/{draft['id']}/request-changes", json={"review_note": note})).status_code == 200
        assert (await as_("tr_own").post(f"/api/owner-updates/{draft['id']}/submit")).status_code == 200
        shown = await _preview(as_, "mgr", draft["id"])
        assert note not in str(shown) and "RAW MODEL OUTPUT" not in str(shown)
        comet = await _draft(as_, horse="h2", body="Comet's hoof abscess is draining.")
        assert (await _publish(as_, "mgr", comet["id"])).status_code == 200
        assert (await _approve(as_, "mgr", draft["id"])).status_code == 200
        await as_.drain()
        read = (await as_("own").get("/api/owner-updates")).json()
        single = (await as_("own").get(f"/api/owner-updates/{draft['id']}")).json()
        for text in (str(read), str(single)):
            for private in (note, "RAW MODEL OUTPUT", "Owner owes", "abscess", "review_note", "reviewed_by", "publication",
                            "audience_user_ids"):
                assert private not in text, private
        assert [row["id"] for row in read] == [draft["id"]]
        assert (await as_("own").get(f"/api/owner-updates/{comet['id']}")).status_code == 404
        assert as_.sent == [("own", draft["id"])]   # the reviewed update, to its owner only (other_own chose no email)
        events = await db.task_events.find({"payload_snapshot.owner_update_id": draft["id"]}, {"_id": 0}).to_list(None)
        assert events and note not in str(events) and "RAW MODEL OUTPUT" not in str(events)
    _scenario(check, email=True)


# ---------------- From the review of 82973178 ----------------

def test_the_ai_week_summary_reads_only_updates_published_to_its_reader():
    async def check(db, as_):
        from core import ai_horse_week
        earlier = await _published(as_)
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        later = await _published(as_, body="Mercury had his feet trimmed.")

        async def read(uid):
            found = await ai_horse_week.sources(db, {"id": uid, "barn_id": BARN, **PEOPLE[uid]}, "h1")
            return sorted(row["id"] for row in found["sources"] if row["kind"] == "owner_update")
        assert await read("own2") == [f"update:{later['id']}"]   # never the update sent before they owned the horse
        assert await read("own") == sorted([f"update:{earlier['id']}", f"update:{later['id']}"])
    _scenario(check)


def test_a_retry_racing_the_first_request_replays_it_and_delivers_once():
    async def check(db, as_):
        await _choose_each(as_)
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        api = as_("mgr")
        both = await asyncio.gather(*(api.post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-race-01"))
                                      for _ in range(2)))
        assert [r.status_code for r in both] == [200, 200], [r.text for r in both]
        assert both[0].json()["publication"] == both[1].json()["publication"]
        await as_.drain()
        assert as_.sent == [("own", draft["id"])]
    _scenario(check, email=True)


def test_a_different_request_after_publication_is_refused_and_sends_nothing_new():
    async def check(db, as_):
        await _choose_each(as_)
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        assert (await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-0001"))).status_code == 200
        again = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-0002"))
        assert again.status_code == 409, again.text
        await as_.drain()
        assert as_.sent == [("own", draft["id"])]
    _scenario(check, email=True)


def test_a_matching_approval_retry_replays_it():
    async def check(db, as_):
        draft = await _submitted(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        first = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/approve", json=_reviewed(shown, "apr-0001"))
        again = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/approve", json=_reviewed(shown, "apr-0001"))
        assert first.status_code == again.status_code == 200, again.text
        assert again.json()["publication"] == first.json()["publication"]
    _scenario(check)


def test_an_internal_note_is_previewed_and_published_to_no_one():
    async def check(db, as_):
        draft = await _draft(as_, visibility="internal")
        shown = await _preview(as_, "mgr", draft["id"])
        assert shown["visibility"] == "internal" and shown["audience_user_ids"] == [] and shown["audience"] == []
        assert (await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown))).status_code == 200
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["audience_user_ids"] == []
    _scenario(check)


def test_someone_no_longer_on_the_horse_reads_its_update_no_longer():
    async def check(db, as_):
        update = await _published(as_)
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "own2"}})   # sold after it was sent
        assert (await as_("own").get(f"/api/owner-updates/{update['id']}")).status_code == 404
        assert (await as_("own").get("/api/owner-updates")).json() == []
    _scenario(check)


def test_an_edit_that_keeps_the_copy_still_needs_a_fresh_review():
    async def check(db, as_):
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        assert (await as_("tr_own").patch(f"/api/owner-updates/{draft['id']}", json={"kind": "wellness"})).status_code == 200
        stale = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown))
        assert stale.status_code == 409, stale.text   # same words, a different version: reviewed again first
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["status"] == "draft"
    _scenario(check)
