"""FF-11-R005: publishing authority and audience (part A), and the preview and receipt (part B) (#1615; lead CQ10 on
#1700, 24 Nov 2026; the lead's ruling of 6 Dec 2026 on #1700 and #1864; founder FF11-1 and FF11-2, 15 Nov 2026).

FF11-2, "own trainers and management": only the horse's own trainers and barn management publish an update about
it, in the current barn, and never someone the owner removed from the horse (FD-27). FF11-1, "frozen at publish":
"The owners and lessees at the time it was sent, as training updates work; a later owner doesn't read earlier
ones." Publishing records them on the update; every read and delivery goes only to them, and only while they can
still read the horse.

An update published before the audience was recorded reads only for someone with reliable, dated evidence that they
qualified when it was published: their ownership began (by the recorded change of hands) at or before it, or their
lease was active then. Without that it is withheld (the lead, 6 Dec 2026: "Do not infer the old audience from today's
membership"). Its delivery record alone proves no one (the acting lead's B12 ruling, 8 Dec 2026).

Part B: the update is published exactly as reviewed. The publisher's own preview shows the exact owner-facing copy,
its version and who will read it; publishing or approving carries those three back, and the publication's receipt is
bound to them. Authority and the reviewed inputs are checked again when publishing, so a change between the preview
and the first publication is refused and sends nothing. An identical retry by someone still allowed to publish gets
the original receipt and delivers nothing again; a retry that changes the version, the copy or the audience is
refused. Owners and guardians read the owner's copy only, never the receipt or the review.

Real Mongo, private database, the owner-update, notification and horse-transfer routers in process, with a
synthetic reporter (``tr_own``, the horse's trainer), reviewer (``mgr``) and owner (``own``), and the repository's
test delivery adapter (``notifications._deliver_email`` replaced, as in test_owner_update_email).
"""
import asyncio
import hashlib
import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI

BARN = "barn-ff11"
PEOPLE = {
    "mgr": {"role": "barn_manager"},     # barn management: the reviewer
    "mgr_b": {"role": "barn_manager", "barn_id": "barn-other"},   # management of another barn
    "tr_own": {"role": "trainer"},       # the horse's own trainer: the reporter
    "tr_other": {"role": "trainer"},     # a trainer in the barn, not this horse's
    "own": {"role": "horse_owner", "birthdate": "1980-01-01", "minor_status": "adult"},
    "own2": {"role": "horse_owner", "birthdate": "1981-01-01", "minor_status": "adult"},   # an owner added later
    "les": {"role": "horse_owner", "birthdate": "1982-01-01", "minor_status": "adult"},    # the horse's lessee
    "other_own": {"role": "horse_owner", "birthdate": "1983-01-01", "minor_status": "adult"},   # another horse's owner
    "own3": {"role": "horse_owner", "birthdate": "1984-01-01", "minor_status": "adult"},   # a co-owner added after publication
    # The barn's owner: barn management in their active barn (#1700, 7506103286, item 2; carried on #1888).
    "bo": {"role": "barn_owner"},
}
EMAIL_ON = "dispatch_ledger,owner_update_email"
WALK = "Mercury finished the evening hand-walk."
NOV_1 = "2026-11-01T10:00:00+00:00"   # before any audience was recorded


def _person(uid):
    return {"id": uid, "barn_id": BARN, "email": f"{uid}@example.test", "full_name": uid.title(), "account_status": "active",
            "role_status": "active", "email_verified": True, **PEOPLE[uid]}


@pytest.fixture(autouse=True, scope="module")
def _mongo_for_this_module(_require_mongo):
    """Every scenario here runs on a real MongoDB: the shared gate skips locally without one and fails in CI."""


def _scenario(callback, *, email=False, ledger=False):
    async def run():
        import notifications as N
        from core import audit
        real, real_audit = N._deliver_email, audit.record
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_ff11_{uuid.uuid4().hex[:8]}"]
        try:
            await db.users.insert_many([_person(uid) for uid in PEOPLE])
            await db.barns.insert_one({"id": BARN, "name": "Alder Farm", "status": "active"})
            await db.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Mercury", "owner_id": "own", "trainer_id": "tr_own"},
                                         {"id": "h2", "barn_id": BARN, "name": "Comet", "owner_id": "other_own", "trainer_id": "tr_own"}])
            acting = {"user": None}
            sent = []

            async def test_adapter(_db, uid, event, _mailer, to_email=None):   # the test delivery adapter
                sent.append((uid, event["payload_snapshot"].get("owner_update_id")))
                return "accepted"

            async def no_audit(**_kwargs):
                return None
            N._deliver_email, audit.record = test_adapter, no_audit

            async def list_collection(coll, query=None, sort_field=None, limit=500):
                return await db[coll].find(query or {}, {"_id": 0}).sort(sort_field or "created_at", -1).to_list(limit)
            from routes import horse_transfers
            from routes.owner_updates import build_router
            app = FastAPI()
            app.include_router(build_router(db=db, get_current_user=lambda: acting["user"], list_collection=list_collection,
                                            clean=lambda d: {k: v for k, v in d.items() if k != "_id"},
                                            new_id=lambda: uuid.uuid4().hex), prefix="/api")
            app.include_router(N.build_router(db, lambda: acting["user"], include_sms_webhooks=False), prefix="/api")
            app.include_router(horse_transfers.build_router(db=db, get_current_user=lambda: acting["user"],
                                                            new_id=lambda: uuid.uuid4().hex), prefix="/api")
            if ledger:   # the care-plan save that tells the owner (routes/horse_ledger)
                from routes import horse_ledger
                app.include_router(horse_ledger.build_router(db=db, get_current_user=lambda: acting["user"]), prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                def as_(uid, **acting_as):   # acting_as: the request's own context, as sign-in sets it (another barn)
                    acting["user"] = {**_person(uid), **acting_as}
                    return api
                as_.sent = sent
                as_.drain = lambda: N.drain_once(db)
                await callback(db, as_)
        finally:
            N._deliver_email, audit.record = real, real_audit
            try:
                await client.drop_database(db.name)
            finally:
                client.close()
    saved = {name: os.environ.get(name) for name in ("COMMS_FEATURES", "HLC_FEATURES")}
    os.environ["COMMS_FEATURES"] = EMAIL_ON if email else ""
    os.environ["HLC_FEATURES"] = ""   # the single-step change of hands
    try:
        asyncio.run(run())
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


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


async def _publish(as_, who, update_id, request_id=None, shown_by=None, **changed):
    """Publish as the preview showed it: the publisher's own preview, or (for a refusal) one shown to ``shown_by``."""
    preview = await _preview(as_, shown_by or who, update_id)
    return await as_(who).post(f"/api/owner-updates/{update_id}/publish", json=_reviewed(preview, request_id, **changed))


async def _published(as_, publisher="mgr", body=WALK, horse="h1"):
    draft = await _draft(as_, body=body, horse=horse)
    out = await _publish(as_, publisher, draft["id"])
    assert out.status_code == 200, out.text
    return out.json()


async def _submitted(as_, author="tr_own", body=WALK):
    draft = await _draft(as_, author=author, body=body)
    assert (await as_(author).post(f"/api/owner-updates/{draft['id']}/submit")).status_code == 200
    return draft


async def _approve(as_, who, update_id, request_id=None, shown_by=None, **changed):
    preview = await _preview(as_, shown_by or who, update_id)
    return await as_(who).post(f"/api/owner-updates/{update_id}/approve", json=_reviewed(preview, request_id, **changed))


async def _choose(as_, who, cadence="each"):
    chosen = await as_(who).put("/api/notifications/owner-update-email", json={"cadence": cadence})
    assert chosen.status_code == 200, chosen.text


def _ago(**delta):
    return (datetime.now(timezone.utc) - timedelta(**delta)).isoformat()


def _after(stamp, **delta):
    return (datetime.fromisoformat(stamp.replace("Z", "+00:00")) + timedelta(**delta)).isoformat()


def _older(update_id, at, horse="h1", body="An older update."):
    """An update published before audiences were recorded, as the routes wrote it then: no ``audience_user_ids``."""
    return {"id": update_id, "horse_id": horse, "barn_id": BARN, "body": body, "kind": "routine",
            "visibility": "owner_facing", "status": "published", "sensitive": False, "author_user_id": "mgr",
            "published_by": "mgr", "published_at": at, "created_at": at, "updated_at": at, "archived_at": None}


async def _delivery_record(db, update_id, recipients, at):
    """The each-update email event as core/owner_update_email.emit_care_update wrote it at publication."""
    from core import owner_update_email as oue
    await db.task_events.insert_one({
        "id": oue.event_id(update_id), "tenant_id": oue.TENANT, "barn_id": BARN, "event_type": oue.EVENT_TYPE,
        "category": oue.CATEGORY, "occurred_at": at, "actor_user_id": "mgr", "subject_horse_ids": ["h1"],
        "recipient_user_ids": list(recipients),
        "payload_snapshot": {"title": "New update about Mercury", "owner_update_id": update_id, "priority": "routine"},
        "dispatched_at": at})   # sent then: the dispatcher does not send it again


async def _bought(db, uid, at, horse="h1"):
    """A change of hands to ``uid`` recorded at ``at`` (an accepted transfer request naming who owned the horse before),
    stamped on the horse with them as its owner: dated evidence that they owned it from then on (core/ownership_period)."""
    tid = f"tr-{horse}-{uid}"
    await db.horse_transfer_requests.insert_one({"id": tid, "horse_id": horse, "status": "accepted", "accepted_at": at,
                                                 "from_owner_people": ["earlier-owner"], "from_owner_user_id": "earlier-owner",
                                                 "to_owner_user_id": uid})
    await db.horses.update_one({"id": horse}, {"$set": {"owner_id": uid, "ownership_transfer_last_id": tid,
                                                        "ownership_transfer_last_at": at}})


async def _lease(db, uid, horse="h1", activated_at=None, history=()):
    """An active lease (FD-08) as core/leasee_grants writes it: the grant row and the horse's lessee list."""
    activated = activated_at if activated_at is not None else _ago(days=90)
    await db.horses.update_one({"id": horse}, {"$addToSet": {"lessee_user_ids": uid}})
    await db.horse_access_grants.insert_one({
        "id": f"lease-{uid}", "horse_id": horse, "barn_id": BARN, "grant_type": "lessee", "status": "active",
        "grantee_user_id": uid, "starts_at": activated, "activated_at": activated, "revoked_at": None,
        "ends_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
        "history": [{"at": activated, "event": "granted", "actor_user_id": "own", "status": "active"}, *history]})


async def _sell(as_, db, to="own2"):
    """A synthetic change of hands through the transfer routes (single-step acceptance), which stamps the horse."""
    created = await as_("own").post("/api/horse-transfers", json={"horse_id": "h1", "new_owner_user_id": to})
    assert created.status_code == 200, created.text
    tid = created.json()["id"]
    if created.json()["status"] == "owner_approved":
        approved = await as_("mgr").post(f"/api/horse-transfers/{tid}/barn-approve", json={})
        assert approved.status_code == 200, approved.text
    accepted = await as_(to).post(f"/api/horse-transfers/{tid}/accept", json={})
    assert accepted.status_code == 200, accepted.text
    horse = await db.horses.find_one({"id": "h1"}, {"_id": 0})
    assert horse["owner_id"] == to and horse["ownership_transfer_last_at"], horse   # the change of hands is stamped
    return horse["ownership_transfer_last_at"]


async def _listed(as_, who):
    out = await as_(who).get("/api/owner-updates")
    assert out.status_code == 200, out.text
    return sorted(row["id"] for row in out.json())


async def _single(as_, who, update_id):
    return (await as_(who).get(f"/api/owner-updates/{update_id}")).status_code


async def _email_audience(db, update_id):
    from core import owner_update_email as oue
    return await oue.care_update_audience(db, await db.owner_updates.find_one({"id": update_id}, {"_id": 0}))


async def _ai_week(db, who):
    from core import ai_horse_week
    found = await ai_horse_week.sources(db, _person(who), "h1")
    return sorted(row["id"] for row in found["sources"] if row["kind"] == "owner_update")


async def _digest(db, who):
    from core import owner_update_email as oue
    prefs = await db.notification_preferences.find_one({"user_id": who}, {"_id": 0})
    since, until = _ago(days=60), (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    return [row["owner_update_id"] for row in await oue.digest_updates(db, who, prefs, since, until)]


# ---------------- FF11-2: who may publish ----------------

def test_a_trainer_who_is_not_the_horses_own_may_not_publish_its_update():
    async def check(db, as_):
        draft = await _draft(as_)
        assert (await as_("tr_other").get(f"/api/owner-updates/{draft['id']}/publication-preview")).status_code == 403
        refused = await _publish(as_, "tr_other", draft["id"], shown_by="mgr")
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"] == "Only the horse's own trainers and barn management publish its updates"
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["status"] == "draft"
    _scenario(check)


def test_a_trainer_who_is_not_the_horses_own_may_not_approve_its_update():
    async def check(db, as_):
        draft = await _submitted(as_)
        refused = await _approve(as_, "tr_other", draft["id"], shown_by="mgr")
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


@pytest.mark.parametrize("removed", ["mgr", "tr_own"])
def test_someone_the_owner_removed_from_the_horse_may_not_publish_or_approve_its_update(removed):
    """FD-27: the owner removed this manager or trainer from the horse. Publishing or approving its update is refused
    with the horse's own 404, as every other horse read refuses them, and nothing is published."""
    async def check(db, as_):
        author = "mgr" if removed == "tr_own" else "tr_own"
        draft = await _draft(as_, author=author)
        pending = await _submitted(as_, author=author, body="Mercury had his feet trimmed.")
        shown, shown_pending = await _preview(as_, author, draft["id"]), await _preview(as_, author, pending["id"])
        await db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": [removed]}})
        previewed = await as_(removed).get(f"/api/owner-updates/{draft['id']}/publication-preview")
        published = await as_(removed).post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown))
        approved = await as_(removed).post(f"/api/owner-updates/{pending['id']}/approve", json=_reviewed(shown_pending))
        for refused in (previewed, published, approved):
            assert refused.status_code == 404, refused.text
            assert refused.json()["detail"] == "Horse not found"
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["status"] == "draft"
        assert (await db.owner_updates.find_one({"id": pending["id"]}))["status"] == "pending_review"
    _scenario(check)


def test_management_of_another_barn_may_not_publish_the_update():
    async def check(db, as_):
        draft = await _draft(as_)
        assert (await as_("mgr_b").get(f"/api/owner-updates/{draft['id']}/publication-preview")).status_code == 404
        refused = await _publish(as_, "mgr_b", draft["id"], shown_by="mgr")
        assert refused.status_code == 404, refused.text
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["status"] == "draft"
    _scenario(check)


@pytest.mark.parametrize("field", ["trainer_id", "trainer_user_id"])
def test_the_horses_own_trainer_is_found_on_either_trainer_field(field):
    """core/leasee_grants.TRAINER_FIELDS: the horse names its trainer on either field; any other trainer is still refused."""
    async def check(db, as_):
        await db.horses.update_one({"id": "h1"}, {"$unset": {"trainer_id": ""}})
        await db.horses.update_one({"id": "h1"}, {"$set": {field: "tr_own"}})
        first, second = await _draft(as_), await _draft(as_, body="Mercury had his feet trimmed.")
        assert (await _publish(as_, "tr_other", first["id"], shown_by="tr_own")).status_code == 403
        published = await _publish(as_, "tr_own", second["id"])
        assert published.status_code == 200, published.text
    _scenario(check)


# ---------------- FF11-1: the audience is the owners and lessees at publication ----------------

def test_a_published_update_records_the_owners_and_lessees_of_that_moment():
    async def check(db, as_):
        await _lease(db, "les")
        update = await _published(as_)
        assert (await db.owner_updates.find_one({"id": update["id"]}))["audience_user_ids"] == ["les", "own"]
    _scenario(check)


def test_an_owner_list_stored_as_one_id_is_read_as_that_owner():
    """Not written by the routes: a co-owner list stored as one id rather than a list. It is that one owner, as
    core/ownership_period reads it, never the letters of the id."""
    async def check(db, as_):
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": "own2"}})
        update = await _published(as_)
        assert (await db.owner_updates.find_one({"id": update["id"]}))["audience_user_ids"] == ["own", "own2"]
    _scenario(check)


def test_an_approved_update_records_its_audience_too():
    async def check(db, as_):
        draft = await _submitted(as_)
        assert (await _approve(as_, "mgr", draft["id"])).status_code == 200
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["audience_user_ids"] == ["own"]
    _scenario(check)


def test_an_internal_note_is_previewed_and_published_to_no_one():
    async def check(db, as_):
        draft = await _draft(as_, visibility="internal")
        shown = await _preview(as_, "mgr", draft["id"])
        assert shown["visibility"] == "internal" and shown["audience_user_ids"] == [] and shown["audience"] == []
        assert (await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown))).status_code == 200
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["audience_user_ids"] == []
    _scenario(check)


def test_a_later_owner_doesnt_read_an_update_published_before_them():
    async def check(db, as_):
        earlier = await _published(as_)
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        later = await _published(as_, body="Mercury had his feet trimmed.")
        assert await _listed(as_, "own2") == [later["id"]]
        assert await _single(as_, "own2", earlier["id"]) == 404
        assert await _single(as_, "own2", later["id"]) == 200
        # The owner it was sent to still reads both, as before.
        assert await _listed(as_, "own") == sorted([earlier["id"], later["id"]])
        assert await _single(as_, "own", earlier["id"]) == 200
    _scenario(check)


def test_someone_no_longer_on_the_horse_reads_its_update_no_longer():
    async def check(db, as_):
        update = await _published(as_)
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "own2"}})   # sold after it was sent
        assert await _single(as_, "own", update["id"]) == 404
        assert await _listed(as_, "own") == []
    _scenario(check)


def test_after_a_transfer_the_later_owner_reads_only_what_was_published_to_them():
    """A synthetic change of hands through the transfer routes. The later owner reads the update published to them
    and an older one published after their ownership began; never one from before it, with or without a recorded
    audience. The seller, no longer on the horse, reads none."""
    async def check(db, as_):
        recorded_before = await _published(as_, body="Before the sale.")
        await db.owner_updates.insert_one(_older("older-before", NOV_1, body="Older, before the sale."))
        stamp = await _sell(as_, db)
        await db.owner_updates.insert_one(_older("older-after", _after(stamp, seconds=1), body="Older, after the sale."))
        recorded_after = await _published(as_, body="After the sale.")
        assert (await db.owner_updates.find_one({"id": recorded_after["id"]}))["audience_user_ids"] == ["own2"]
        mine = sorted(["older-after", recorded_after["id"]])
        assert await _listed(as_, "own2") == mine
        for update_id in (recorded_before["id"], "older-before"):
            assert await _single(as_, "own2", update_id) == 404, update_id
            assert await _email_audience(db, update_id) == [], update_id
        for update_id in mine:
            assert await _single(as_, "own2", update_id) == 200, update_id
            assert await _email_audience(db, update_id) == ["own2"], update_id
        assert await _ai_week(db, "own2") == sorted(f"update:{u}" for u in mine)
        assert await _listed(as_, "own") == []   # the seller: no longer on the horse
    _scenario(check)


# ---------------- Older updates: reliable evidence, or withheld ----------------

def test_an_older_update_with_no_reliable_audience_is_withheld_on_every_path():
    """A horse never transferred, no delivery record, no lease: nothing shows who it was published to. Even its current
    owner, and a co-owner added since, do not read it: in the list, alone, the weekly summary, the email or the digest."""
    async def check(db, as_):
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        for who in ("own", "own2"):
            await _choose(as_, who, "daily")
        await db.owner_updates.insert_one(_older("older", _ago(hours=2)))
        for who in ("own", "own2"):
            assert await _listed(as_, who) == [], who
            assert await _single(as_, who, "older") == 404, who
            assert await _ai_week(db, who) == [], who
            assert await _digest(db, who) == [], who
        assert await _email_audience(db, "older") == []
    _scenario(check, email=True)


def test_an_older_update_does_not_read_for_a_reader_only_its_delivery_record_names():
    """The B12 ruling: on a horse never transferred, the delivery record naming its owner is the only evidence there is,
    and on its own it proves nothing. So the update is withheld on every path from the owner it names, as from a co-owner
    added since whom it does not name."""
    async def check(db, as_):
        await db.owner_updates.insert_one(_older("older", _ago(hours=2)))
        await _delivery_record(db, "older", ["own"], _ago(hours=2))
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})   # added since
        for who in ("own", "own2"):
            await _choose(as_, who, "daily")
        for who in ("own", "own2"):
            assert await _listed(as_, who) == [] and await _single(as_, who, "older") == 404, who
            assert await _ai_week(db, who) == [] and await _digest(db, who) == [], who
        assert await _email_audience(db, "older") == []
    _scenario(check, email=True)


def test_a_delivery_record_for_another_update_proves_nothing():
    async def check(db, as_):
        from core import owner_update_email as oue
        await db.owner_updates.insert_one(_older("older", NOV_1))
        await _delivery_record(db, "other", ["own"], NOV_1)
        await db.task_events.update_one({"id": oue.event_id("other")}, {"$set": {"id": oue.event_id("older")}})
        assert await _listed(as_, "own") == [] and await _single(as_, "own", "older") == 404
    _scenario(check)


def test_an_older_update_reads_for_an_owner_whose_recorded_ownership_began_before_it():
    async def check(db, as_):
        stamp = await _sell(as_, db)
        await db.owner_updates.insert_one(_older("older", _after(stamp, seconds=1)))
        assert await _listed(as_, "own2") == ["older"] and await _single(as_, "own2", "older") == 200
        assert await _email_audience(db, "older") == ["own2"]
        # A horse merged from two profiles: its history cannot speak for both, so nothing is proven.
        await db.horses.update_one({"id": "h1"}, {"$set": {"ownership_fence_from_merge": True}})
        assert await _listed(as_, "own2") == [] and await _single(as_, "own2", "older") == 404
    _scenario(check)


def test_a_co_owner_who_bought_the_other_out_reads_an_older_update_published_since():
    """A co-owner buys the other out through the transfer routes. The transfer records them among the owners before it,
    and they own the horse after it: evidence that they owned it from that change on, as a buyer's is. An older update
    from before the change has no such evidence for them (who owned it before is not recorded), so it stays withheld."""
    async def check(db, as_):
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        await db.owner_updates.insert_one(_older("older-before", NOV_1))
        stamp = await _sell(as_, db, to="own2")
        await db.owner_updates.insert_one(_older("older-after", _after(stamp, seconds=1)))
        assert await _listed(as_, "own2") == ["older-after"]
        assert await _single(as_, "own2", "older-after") == 200 and await _single(as_, "own2", "older-before") == 404
        assert await _email_audience(db, "older-after") == ["own2"] and await _email_audience(db, "older-before") == []
    _scenario(check)


@pytest.mark.parametrize("lease, reads", [
    ("active_before", True),         # active when the update was published: proven
    ("activated_after", False),      # began after it
    ("held_before", False),          # held for a new owner's review before it (kept since): not proven
    ("held_and_kept_before", True),  # held, then kept by the new owner, both before it: active again then
    ("revoked_before", False),       # revoked before it by its history, the grant's own fields not yet marked
    ("unreadable_activation", False),
    ("unreadable_history", False),
])
def test_an_older_update_reads_for_a_lessee_only_when_the_lease_was_active_at_publication(lease, reads):
    async def check(db, as_):
        await db.owner_updates.insert_one(_older("older", NOV_1))
        if lease == "active_before":
            await _lease(db, "les", activated_at="2026-10-01T09:00:00+00:00")
        elif lease == "activated_after":
            await _lease(db, "les", activated_at="2026-11-02T09:00:00+00:00")
        elif lease == "held_before":
            await _lease(db, "les", activated_at="2026-10-01T09:00:00+00:00", history=[
                {"at": "2026-10-20T09:00:00+00:00", "event": "held_for_new_owner_review", "actor_user_id": None},
                {"at": "2026-11-05T09:00:00+00:00", "event": "kept_by_new_owner", "actor_user_id": "own"}])
        elif lease == "held_and_kept_before":
            await _lease(db, "les", activated_at="2026-10-01T09:00:00+00:00", history=[
                {"at": "2026-10-10T09:00:00+00:00", "event": "held_for_new_owner_review", "actor_user_id": None},
                {"at": "2026-10-20T09:00:00+00:00", "event": "kept_by_new_owner", "actor_user_id": "own"}])
        elif lease == "revoked_before":
            await _lease(db, "les", activated_at="2026-10-01T09:00:00+00:00", history=[
                {"at": "2026-10-20T09:00:00+00:00", "event": "revoked", "actor_user_id": "own"}])
        elif lease == "unreadable_activation":
            await _lease(db, "les", activated_at="early October")
        else:
            await _lease(db, "les", activated_at="2026-10-01T09:00:00+00:00", history=[
                {"at": "sometime", "event": "revoked", "actor_user_id": "own"}])
        assert await _listed(as_, "les") == (["older"] if reads else [])
        assert await _single(as_, "les", "older") == (200 if reads else 404)
        assert ("les" in await _email_audience(db, "older")) is reads
        assert await _listed(as_, "own") == []   # the owner has no evidence of their own here
    _scenario(check)


def test_a_delivery_record_from_another_barn_proves_nothing():
    async def check(db, as_):
        from core import owner_update_email as oue
        await db.owner_updates.insert_one(_older("older", NOV_1))
        await _delivery_record(db, "older", ["own"], NOV_1)
        await db.task_events.update_one({"id": oue.event_id("older")}, {"$set": {"barn_id": "barn-other"}})
        assert await _listed(as_, "own") == [] and await _single(as_, "own", "older") == 404
    _scenario(check)


def test_a_lessee_is_never_taken_for_an_owner_on_a_horse_that_changed_hands():
    """The horse changed hands on 1 Oct, recorded. That dates the owner's ownership, not a lessee's: a lessee is no
    owner, and their lease began after the update, so nothing shows they read it."""
    async def check(db, as_):
        await db.horse_transfer_requests.insert_one({
            "id": "tr-oct", "horse_id": "h1", "status": "accepted", "accepted_at": "2026-10-01T09:00:00+00:00",
            "from_owner_people": ["earlier-owner"], "from_owner_user_id": "earlier-owner", "to_owner_user_id": "own"})
        await db.horses.update_one({"id": "h1"}, {"$set": {"ownership_transfer_last_id": "tr-oct",
                                                           "ownership_transfer_last_at": "2026-10-01T09:00:00+00:00"}})
        await db.owner_updates.insert_one(_older("older", NOV_1))
        await _lease(db, "les", activated_at="2026-11-05T09:00:00+00:00")
        assert await _listed(as_, "own") == ["older"]   # the owner's ownership began on 1 Oct
        assert await _listed(as_, "les") == [] and await _single(as_, "les", "older") == 404
        assert await _email_audience(db, "older") == ["own"]
    _scenario(check)


def test_a_lease_issued_in_another_barn_proves_nothing():
    """A lease reads the horse only in the barn it was issued in (leasee_grants.active_lessee_ids). One left from the
    horse's earlier barn, still marked active, gave no reading here when the update was published; the lease that gives
    the lessee the horse now began after it."""
    async def check(db, as_):
        await db.owner_updates.insert_one(_older("older", NOV_1))
        await _lease(db, "les", activated_at="2026-11-05T09:00:00+00:00")
        await db.horse_access_grants.insert_one({
            "id": "lease-les-earlier-barn", "horse_id": "h1", "barn_id": "barn-other", "grant_type": "lessee",
            "status": "active", "grantee_user_id": "les", "starts_at": "2026-10-01T09:00:00+00:00",
            "activated_at": "2026-10-01T09:00:00+00:00", "revoked_at": None, "ends_at": None,
            "history": [{"at": "2026-10-01T09:00:00+00:00", "event": "granted", "actor_user_id": "own", "status": "active"}]})
        assert await _listed(as_, "les") == [] and await _single(as_, "les", "older") == 404
        assert "les" not in await _email_audience(db, "older")
    _scenario(check)


def test_an_unreadable_evidence_record_withholds_the_update_and_never_fails_the_read(monkeypatch):
    """A read of the evidence that fails proves nothing: the update is withheld on every path, never a server error."""
    async def check(db, as_):
        from core import owner_update_publication as publication
        await db.owner_updates.insert_one(_older("older", NOV_1))
        await _lease(db, "les", activated_at="2026-10-01T09:00:00+00:00")
        assert await _listed(as_, "les") == ["older"]   # proven by the lease

        async def unreadable(*_args, **_kwargs):
            raise RuntimeError("the grant read failed")
        monkeypatch.setattr(publication, "_lessee_then", unreadable)
        assert await _listed(as_, "les") == [] and await _single(as_, "les", "older") == 404
        assert "les" not in await _email_audience(db, "older")
    _scenario(check)


def test_a_lease_that_ran_out_before_publication_proves_nothing_even_unmarked():
    """The old lease ran out by its end date before the update (the expiry pass had not yet marked it); the lessee's
    present lease began after it. Neither was active when it was published."""
    async def check(db, as_):
        await db.owner_updates.insert_one(_older("older", NOV_1))
        await _lease(db, "les", activated_at="2026-11-05T09:00:00+00:00")   # the lease that gives them the horse now
        await db.horse_access_grants.insert_one({
            "id": "lease-les-old", "horse_id": "h1", "barn_id": BARN, "grant_type": "lessee", "status": "active",
            "grantee_user_id": "les", "starts_at": "2026-10-01T09:00:00+00:00", "activated_at": "2026-10-01T09:00:00+00:00",
            "revoked_at": None, "ends_at": "2026-10-15T09:00:00+00:00",
            "history": [{"at": "2026-10-01T09:00:00+00:00", "event": "granted", "actor_user_id": "own", "status": "active"}]})
        assert await _listed(as_, "les") == [] and await _single(as_, "les", "older") == 404
        assert "les" not in await _email_audience(db, "older")
    _scenario(check)


@pytest.mark.parametrize("audience", [None, "own", {"own": True}])
def test_an_audience_that_is_not_a_list_is_unreadable_and_withholds_the_update(audience):
    """Not written by any path: an unreadable audience proves nothing, even for a reader whom dated evidence would
    prove, and beside a delivery record naming them."""
    async def check(db, as_):
        await _bought(db, "own", "2026-10-01T10:00:00+00:00")   # own's ownership, dated before NOV_1
        await db.owner_updates.insert_one({**_older("odd", NOV_1), "audience_user_ids": audience})
        await _delivery_record(db, "odd", ["own"], NOV_1)
        expected = ["odd"] if audience is None else []   # a null field is no audience recorded: dated evidence decides
        assert await _listed(as_, "own") == expected
    _scenario(check)


# ---------------- Every delivery path: the same decision ----------------

def test_the_email_audience_is_the_audience_recorded_at_publish():
    async def check(db, as_):
        update = await _published(as_)
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        assert await _email_audience(db, update["id"]) == ["own"]   # never the later owner
    _scenario(check)


def test_the_daily_digest_carries_only_updates_published_to_its_reader():
    async def check(db, as_):
        for who in ("own", "own2"):
            await _choose(as_, who, "daily")
        earlier = await _published(as_)
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        later = await _published(as_, body="Mercury had his feet trimmed.")
        assert await _digest(db, "own2") == [later["id"]]   # never the update published before them
        assert await _digest(db, "own") == [earlier["id"], later["id"]]
    _scenario(check, email=True)


def test_the_ai_week_summary_reads_only_updates_published_to_its_reader():
    async def check(db, as_):
        earlier = await _published(as_)
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        later = await _published(as_, body="Mercury had his feet trimmed.")
        assert await _ai_week(db, "own2") == [f"update:{later['id']}"]   # never the update sent before they owned it
        assert await _ai_week(db, "own") == sorted([f"update:{earlier['id']}", f"update:{later['id']}"])
    _scenario(check)


def test_each_update_email_goes_to_the_recorded_audience_once():
    async def check(db, as_):
        for who in ("own", "own2"):
            await _choose(as_, who)
        update = await _published(as_)
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})   # before it is sent
        await as_.drain()
        await as_.drain()
        assert as_.sent == [("own", update["id"])]
    _scenario(check, email=True)


def test_the_staff_note_other_horses_and_unsaved_ai_text_never_reach_the_owner():
    async def check(db, as_):
        await _choose(as_, "own")
        draft = await _draft(as_, ai_draft="RAW MODEL OUTPUT: owner seems difficult", staff_note="Owner owes three months.")
        stored = await db.owner_updates.find_one({"id": draft["id"]})
        assert "ai_draft" not in stored and "staff_note" not in stored   # never stored on the update
        assert (await as_("tr_own").post(f"/api/owner-updates/{draft['id']}/submit")).status_code == 200
        note = "Private: check the bill dispute before this goes out."
        assert (await as_("mgr").post(f"/api/owner-updates/{draft['id']}/request-changes", json={"review_note": note})).status_code == 200
        assert (await as_("tr_own").post(f"/api/owner-updates/{draft['id']}/submit")).status_code == 200
        comet = await _draft(as_, horse="h2", body="Comet's hoof abscess is draining.")
        assert (await _publish(as_, "mgr", comet["id"])).status_code == 200
        assert (await _approve(as_, "mgr", draft["id"])).status_code == 200
        await as_.drain()
        read = (await as_("own").get("/api/owner-updates")).json()
        single = (await as_("own").get(f"/api/owner-updates/{draft['id']}")).json()
        for text in (str(read), str(single)):
            for private in (note, "RAW MODEL OUTPUT", "Owner owes", "abscess", "review_note", "reviewed_by",
                            "audience_user_ids", "publication", "request_key", "reviewed_version", "audience_shown",
                            "body_sha256", "published_by"):   # the review and the receipt (part B) are staff's
                assert private not in text, private
        assert [row["id"] for row in read] == [draft["id"]]
        assert await _single(as_, "own", comet["id"]) == 404
        # The publication preview (its copy, version and named readers) is staff's: an owner is refused it.
        assert (await as_("own").get(f"/api/owner-updates/{draft['id']}/publication-preview")).status_code == 403
        assert as_.sent == [("own", draft["id"])]   # the reviewed update, to its owner only (other_own chose no email)
        events = await db.task_events.find({"payload_snapshot.owner_update_id": draft["id"]}, {"_id": 0}).to_list(None)
        assert events and note not in str(events) and "RAW MODEL OUTPUT" not in str(events)
    _scenario(check, email=True)


# ---------------- From CodeRabbit's first review of A (d4ea9ecf, 7 Dec 2026) ----------------

def test_a_delivery_record_does_not_prove_a_buyer_whose_recorded_ownership_began_after_the_update():
    """Before audiences were recorded, the email event was written just after the update was saved, from the owners of
    that later moment. A sale that went through in between left the buyer on the event, with the update's earlier
    publication time. The recorded change of hands shows their ownership began after the update, so the event proves
    nothing for them."""
    async def check(db, as_):
        stamp = await _sell(as_, db)
        before = _after(stamp, seconds=-1)
        await db.owner_updates.insert_one(_older("older", before))
        await _delivery_record(db, "older", ["own2"], before)
        assert await _listed(as_, "own2") == [] and await _single(as_, "own2", "older") == 404
        assert await _email_audience(db, "older") == []
    _scenario(check)


def test_a_delivery_record_does_not_prove_a_lessee_whose_lease_began_after_the_update():
    """The same race for a lease: the event names a lessee whose only lease of the horse began after the update. Since
    the B12 ruling the event proves nothing on its own, so the owner it names, with nothing dated to show they owned the
    horse then, does not read it either."""
    async def check(db, as_):
        at = _ago(hours=2)
        await db.owner_updates.insert_one(_older("older", at))
        await _lease(db, "les", activated_at=_after(at, seconds=1))
        await _delivery_record(db, "older", ["own", "les"], at)
        assert await _listed(as_, "les") == [] and await _single(as_, "les", "older") == 404
        assert await _listed(as_, "own") == [] and await _single(as_, "own", "older") == 404
        assert await _email_audience(db, "older") == []
    _scenario(check)



def test_a_delivery_record_does_not_prove_an_owner_whose_horse_changed_hands_at_an_unreadable_time():
    """A change of hands named on the horse without a readable date cannot date anyone's ownership, so it proves nothing
    for its current owner, and the delivery record naming them adds nothing (fail closed, as core/ownership_period)."""
    async def check(db, as_):
        at = _ago(hours=2)
        await _bought(db, "own", _ago(days=30))
        await db.owner_updates.insert_one(_older("older", at))
        await _delivery_record(db, "older", ["own"], at)
        assert await _listed(as_, "own") == ["older"]   # the dated change of hands proves them
        await db.horses.update_one({"id": "h1"}, {"$set": {"ownership_transfer_last_at": None}})   # the same change, undated
        assert await _listed(as_, "own") == [] and await _single(as_, "own", "older") == 404
        assert await _email_audience(db, "older") == []
    _scenario(check)



def test_a_delivery_record_does_not_prove_an_owner_a_later_change_of_hands_does_not_show_continuing():
    """A management "completed" change of hands records no list of the owners before it, so it shows nobody continued
    through it (core/ownership_period, fail closed). The owner's ownership is then dated from that change, after the
    update. Neither their earlier purchase, which proved them until then, nor the delivery record proves them now:
    withheld, as their older fenced rows are."""
    async def check(db, as_):
        await _bought(db, "own2", _ago(days=30))
        at = _ago(hours=3)
        await db.owner_updates.insert_one(_older("older", at))
        await _delivery_record(db, "older", ["own2"], at)
        assert await _listed(as_, "own2") == ["older"]   # their dated purchase proves them
        changed = _ago(hours=1)
        await db.horse_transfers.insert_one({"id": "tr-mgmt", "horse_id": "h1", "barn_id": BARN, "status": "completed",
                                             "from_owner_id": "own2", "to_owner_id": "own2", "completed_at": changed})
        await db.horses.update_one({"id": "h1"}, {"$set": {"ownership_transfer_last_id": "tr-mgmt",
                                                           "ownership_transfer_last_at": changed}})
        assert await _listed(as_, "own2") == [] and await _single(as_, "own2", "older") == 404
        assert await _email_audience(db, "older") == []
    _scenario(check)

def test_an_owner_dated_before_the_update_still_reads_it_while_holding_a_lease_that_began_later():
    """A lease says nothing about when someone's ownership began: for a reader whose recorded change of hands dates
    their ownership before the update, a lease that began later does not count against it."""
    async def check(db, as_):
        await _bought(db, "own2", _ago(days=30))
        at = _ago(hours=2)
        await db.owner_updates.insert_one(_older("older", at))
        await _lease(db, "own2", activated_at=_after(at, seconds=1))
        await _delivery_record(db, "older", ["own2"], at)
        assert await _listed(as_, "own2") == ["older"] and await _single(as_, "own2", "older") == 200
    _scenario(check)

def test_a_failing_ownership_source_does_not_hide_the_lease_that_proves_the_reader(monkeypatch):
    """Each source of evidence is read on its own: when the ownership source fails, it proves nothing, and the lease
    active at publication still proves the lessee. The owner it alone proved no longer reads the update."""
    async def check(db, as_):
        from core import owner_update_publication as publication
        at = _ago(hours=2)
        await _bought(db, "own", _ago(days=30))
        await db.owner_updates.insert_one(_older("older", at))
        await _lease(db, "les", activated_at=_ago(days=90))
        assert await _listed(as_, "own") == ["older"]   # the dated change of hands proves them while it can be read

        async def unreadable(*_args, **_kwargs):
            raise RuntimeError("the ownership read failed")
        monkeypatch.setattr(publication, "_owner_since", unreadable)
        assert await _listed(as_, "les") == ["older"] and await _single(as_, "les", "older") == 200
        assert await _listed(as_, "own") == [] and await _single(as_, "own", "older") == 404
    _scenario(check)


def _comet_rows(count, audience=None):
    """``count`` updates on Comet, each newer than the last, published to its earlier owner (or, with no audience,
    before audiences were recorded, with no evidence for anyone)."""
    base = datetime.now(timezone.utc) + timedelta(minutes=5)
    rows = []
    for n in range(count):
        row = _older(f"comet-{n:03d}", (base + timedelta(seconds=n)).isoformat(), horse="h2", body=f"Comet {n}.")
        if audience is not None:
            row["audience_user_ids"] = list(audience)
        rows.append(row)
    return rows


def test_the_owner_list_is_not_crowded_out_by_updates_published_to_someone_else():
    """The list holds at most 500 updates. Updates on a horse the reader joined later, published to its owner before
    them, are not theirs and never take the place of one that is."""
    async def check(db, as_):
        mine = await _published(as_)
        await db.horses.update_one({"id": "h2"}, {"$set": {"secondary_owner_ids": ["own"]}})   # own joins Comet later
        await db.owner_updates.insert_many(_comet_rows(510, audience=["other_own"]))
        assert await _listed(as_, "own") == [mine["id"]]
    _scenario(check)


def test_the_owner_list_reads_past_more_than_a_page_of_updates_published_at_the_same_moment():
    """Updates can share a publication time (a migration dates every undated row with its own run). More than a page of
    them, none the reader's, does not stop the list before the reader's own update at that moment, read by id on the
    next page, or before their own older update."""
    from routes.owner_updates import _LIST_LIMIT   # a page of the list, and ten more

    async def check(db, as_):
        mine = await _published(as_)
        await db.horses.update_one({"id": "h2"}, {"$set": {"secondary_owner_ids": ["own"]}})
        same = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        await db.owner_updates.insert_many(
            [_older(f"tied-{n:05d}", same, horse="h2", body=f"Comet {n}.") for n in range(_LIST_LIMIT + 10)]
            + [{**_older("mercury-tied", same, body="Mercury at the same moment."), "audience_user_ids": ["own"]}])
        assert await _listed(as_, "own") == sorted([mine["id"], "mercury-tied"])   # below every "tied-…" id: page two
    _scenario(check)


def test_the_owner_list_reads_past_older_updates_nothing_proves_for_the_reader():
    """The same with 510 updates from before audiences were recorded that nothing proves were sent to the reader: the
    list reads on past them to the reader's own."""
    async def check(db, as_):
        mine = await _published(as_)
        await db.horses.update_one({"id": "h2"}, {"$set": {"secondary_owner_ids": ["own"]}})
        await db.owner_updates.insert_many(_comet_rows(510))
        assert await _listed(as_, "own") == [mine["id"]]
    _scenario(check)


# ---------------- From CodeRabbit's second review of A (ca6b5f72, 8 Dec 2026) ----------------

def test_the_owner_list_reads_on_until_it_is_full_or_nothing_is_left():
    """However many newer updates nothing proves were sent to the reader, the list reads on past them: more than ten
    pages of them (5,010) do not hide the reader's own older update on another horse."""
    async def check(db, as_):
        mine = await _published(as_)
        await db.horses.update_one({"id": "h2"}, {"$set": {"secondary_owner_ids": ["own"]}})
        await db.owner_updates.insert_many(_comet_rows(5010))
        assert await _listed(as_, "own") == [mine["id"]]
    _scenario(check)


@pytest.mark.parametrize("path", ["publish", "approve"])
def test_an_update_is_not_published_to_owners_from_after_its_publication_time(path):
    """The readers are read after the publication time is taken. A horse whose last change of hands is dated after that
    time has owners who were not its owners then: nothing is published, and the update is left as it was."""
    async def check(db, as_):
        draft = await (_draft(as_) if path == "publish" else _submitted(as_))
        await db.horses.update_one({"id": "h1"}, {"$set": {
            "owner_id": "own2", "ownership_transfer_last_id": "tr-later",
            "ownership_transfer_last_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}})
        out = await (_publish(as_, "mgr", draft["id"]) if path == "publish" else _approve(as_, "mgr", draft["id"]))
        assert out.status_code == 409, out.text
        assert out.json()["detail"] == ("The horse's last change of hands is dated after this publication. Check who "
                                        "owns it before publishing.")
        stored = await db.owner_updates.find_one({"id": draft["id"]}, {"_id": 0})
        assert stored["status"] == ("draft" if path == "publish" else "pending_review")
        assert stored.get("published_at") is None and "audience_user_ids" not in stored
    _scenario(check)


def test_a_delivery_record_does_not_prove_a_buyer_who_owns_through_an_owner_record():
    """The buyer the event names may own the horse through an owner record (FF-07-R001) rather than in their own name.
    Their ownership is dated by the same recorded change of hands, so an event from before it proves nothing for them.
    Since the B12 ruling, nor does one from after it: the event alone proves no one, and nothing dated shows they stood
    behind the record when the update was published (a record's people carry no such date). A lease that began later
    does not change that."""
    async def check(db, as_):
        from core import owner_update_publication as publication
        stamp = await _sell(as_, db)
        await db.owners.insert_one({"id": "rec_own2", "barn_id": BARN, "user_id": "own2", "user_ids": ["own2"]})
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "rec_own2", "primary_owner_id": "rec_own2",
                                                           "owner_user_id": None, "owner_user_ids": []}})
        before, after = _after(stamp, seconds=-1), _after(stamp, seconds=1)
        await db.owner_updates.insert_many([_older("older", before), _older("since", after)])
        await _delivery_record(db, "older", ["own2"], before)
        await _delivery_record(db, "since", ["own2"], after)
        older = await db.owner_updates.find_one({"id": "older"}, {"_id": 0})
        since = await db.owner_updates.find_one({"id": "since"}, {"_id": 0})
        assert await publication.reaches(db, older, ["own2"], {}) is False
        assert await publication.reaches(db, since, ["own2"], {}) is False
        await _lease(db, "own2", activated_at=_after(stamp, seconds=5))
        assert await publication.reaches(db, older, ["own2"], {}) is False
        assert await publication.reaches(db, since, ["own2"], {}) is False
    _scenario(check)


# ---------------- From CodeRabbit's incremental review of A (ca6b5f72, 8 Dec 2026) ----------------

def test_a_lessee_with_many_ended_leases_is_still_proven_by_the_lease_active_at_publication():
    """Every lease the reader holds of the horse is read, however many ended before it: the one active when the update
    was published proves them, after sixty that did not."""
    ended = {"activated_at": "2026-01-01T09:00:00+00:00", "ends_at": "2026-02-01T09:00:00+00:00"}

    async def check(db, as_):
        await db.owner_updates.insert_one(_older("older", NOV_1))
        await db.horse_access_grants.insert_many([{
            "id": f"ended-{n}", "horse_id": "h1", "barn_id": BARN, "grant_type": "lessee", "status": "expired",
            "grantee_user_id": "les", **ended,
            "history": [{"at": ended["activated_at"], "event": "granted"}, {"at": ended["ends_at"], "event": "expired"}]}
            for n in range(60)])
        await _lease(db, "les", activated_at="2026-10-01T09:00:00+00:00")
        assert await _listed(as_, "les") == ["older"]
        assert await _single(as_, "les", "older") == 200
        assert "les" in await _email_audience(db, "older")
    _scenario(check)


@pytest.mark.parametrize("path", ["publish", "approve"])
def test_an_update_whose_horse_left_the_barn_while_it_was_published_is_not_published(path, monkeypatch):
    """The readers are read from the horse in this barn. If it is no longer here by then, nothing is published to an
    empty audience: 409, and the update is left as it was."""
    from core import owner_update_readers as readers
    real = readers.stamp

    async def check(db, as_):
        draft = await (_draft(as_) if path == "publish" else _submitted(as_))

        async def moved_meanwhile(*args, **kwargs):
            stamped = await real(*args, **kwargs)
            await db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": "barn-elsewhere"}})
            return stamped
        monkeypatch.setattr(readers, "stamp", moved_meanwhile)
        out = await (_publish(as_, "mgr", draft["id"]) if path == "publish" else _approve(as_, "mgr", draft["id"]))
        assert out.status_code == 409, out.text
        assert out.json()["detail"] == "The horse is no longer in this barn. Review the update before publishing."
        stored = await db.owner_updates.find_one({"id": draft["id"]}, {"_id": 0})
        assert stored["status"] == ("draft" if path == "publish" else "pending_review")
        assert stored.get("published_at") is None and "audience_user_ids" not in stored
    _scenario(check)


# ---------------- From the independent review of 5b0064ea (8 Dec 2026) ----------------

@pytest.mark.parametrize("path", ["publish", "approve"])
def test_a_sale_after_the_readers_are_read_leaves_the_update_published_before_it(path, monkeypatch):
    """The publication time is taken before the readers are read. A change of hands that lands after they are read is
    dated after the update, so the update stays one published before it, to the owner of that moment."""
    from core import owner_update_publication
    real, real_after = owner_update_publication.audience_at_publish, owner_update_publication.changed_hands_after
    sold, armed = {}, []

    def checked(horse, at):   # the publish's own read follows its change-of-hands check, at its publication time
        if at is not None:
            armed.append(at)
        return real_after(horse, at)

    async def sold_after_the_read(db, horse, *at):
        readers = await real(db, horse, *at)   # the horse as publishing read it, at its publication time
        if armed and not sold:
            sold["at"] = datetime.now(timezone.utc).isoformat()
            await db.horses.update_one({"id": "h1"}, {"$set": {
                "owner_id": "own2", "ownership_transfer_last_id": "tr-sale", "ownership_transfer_last_at": sold["at"]}})
        return readers

    async def check(db, as_):
        draft = await (_draft(as_) if path == "publish" else _submitted(as_))
        monkeypatch.setattr(owner_update_publication, "changed_hands_after", checked)
        monkeypatch.setattr(owner_update_publication, "audience_at_publish", sold_after_the_read)
        out = await (_publish(as_, "mgr", draft["id"]) if path == "publish" else _approve(as_, "mgr", draft["id"]))
        assert out.status_code == 200, out.text
        assert sold, "the publish's own read of the readers never ran"
        stored = await db.owner_updates.find_one({"id": draft["id"]}, {"_id": 0})
        assert stored["audience_user_ids"] == ["own"]
        assert datetime.fromisoformat(stored["published_at"]) < datetime.fromisoformat(sold["at"]), (stored, sold)
        # The B12 ruling: the buyer is never taken for a reader of it. The seller it names reads the horse no longer, so
        # neither owner reads it.
        for who in ("own2", "own"):
            assert await _listed(as_, who) == [] and await _single(as_, who, draft["id"]) == 404, who
        assert await _email_audience(db, draft["id"]) == []
    _scenario(check)



# ---------------- The acting lead's B12 ruling (#1700, 8 Dec 2026) ----------------

@pytest.mark.parametrize("through", ["owner_field", "owner_record"])
def test_a_delivery_record_alone_does_not_prove_a_reader_an_undated_ownership_edit_could_have_added(through):
    """The B12 ruling: where an ownership edit with no date could have landed between the update's publication and its
    delivery record, the record alone cannot show who owned the horse at publication. The rows here are as such an edit
    inside the publishing request would leave them, after the update is saved and before the record is written: the
    record names the owner it added, and nothing dates them after the update. With no dated evidence (a recorded change of hands at or before the
    update, or a lease active then), the older update is withheld: from the owner the edit added, and, since the record
    cannot tell them apart, from the owner it was published to."""
    async def check(db, as_):
        from core import owner_update_publication as publication
        at = _ago(hours=2)
        if through == "owner_record":
            await db.owners.insert_one({"id": "rec", "barn_id": BARN, "user_ids": ["own"]})
            await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "rec"}})
        await db.owner_updates.insert_one(_older("older", at))
        if through == "owner_record":   # the undated edit: someone added behind the owner record
            await db.owners.update_one({"id": "rec"}, {"$addToSet": {"user_ids": "own2"}})
        else:                           # the undated edit: a co-owner added to the horse
            await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        await _delivery_record(db, "older", ["own", "own2"], at)   # written from the owners of that later moment
        older = await db.owner_updates.find_one({"id": "older"}, {"_id": 0})
        for who in ("own2", "own"):
            assert await publication.reaches(db, older, [who], {}) is False, who
        # The owner list serves no one behind an owner record (as on main), so only the decision itself is asked there.
        if through == "owner_field":    # every path an owner reads it by
            for who in ("own2", "own"):
                await _choose(as_, who, "daily")
            for who in ("own2", "own"):
                assert await _listed(as_, who) == [], who
                assert await _single(as_, who, "older") == 404, who
                assert await _ai_week(db, who) == [], who
                assert await _digest(db, who) == [], who
            assert await _email_audience(db, "older") == []
    _scenario(check, email=True)


def test_dated_evidence_still_proves_the_readers_of_an_older_update_with_or_without_its_delivery_record():
    """The qualifying historical control: a buyer whose recorded change of hands is dated before the update, and a lessee
    whose lease was active when it was published, read it on every path they have. The delivery record adds nothing to that, so
    without it they read it all the same. The seller the record does not name reads the horse no longer."""
    async def check(db, as_):
        from core import owner_update_email as oue
        stamp = await _sell(as_, db)                                 # own2 bought the horse, dated
        await _lease(db, "les", activated_at=_after(stamp, seconds=1))
        at = _after(stamp, seconds=2)
        await db.owner_updates.insert_one(_older("older", at))
        await _delivery_record(db, "older", ["own2", "les"], at)
        for who in ("own2", "les"):
            await _choose(as_, who, "daily")
        for with_record in (True, False):
            if not with_record:
                await db.task_events.delete_one({"id": oue.event_id("older")})
            for who in ("own2", "les"):
                assert await _listed(as_, who) == ["older"], (who, with_record)
                assert await _single(as_, who, "older") == 200, (who, with_record)
                assert await _digest(db, who) == ["older"], (who, with_record)
            assert await _ai_week(db, "own2") == ["update:older"], with_record   # the weekly summary is the owner's
            assert sorted(await _email_audience(db, "older")) == ["les", "own2"], with_record
            assert await _listed(as_, "own") == [] and await _single(as_, "own", "older") == 404
    _scenario(check, email=True)


@pytest.mark.parametrize("added", ["co_owner", "seller"])
def test_an_owner_added_without_a_dated_record_after_the_last_change_of_hands_is_not_dated_from_it(added):
    """The B12 ruling asks for dated evidence for that reader. Every change of hands leaves its new owner the horse's sole
    owner, so the change dates its buyer only. Someone on the owner fields now whom it does not name as its new owner (a
    co-owner added since, or the seller added back) got there by an edit with no date, for all the record shows after
    the update: the change dates nothing for them, and the older update is withheld. The buyer still reads it."""
    async def check(db, as_):
        from core import owner_update_publication as publication
        stamp = await _sell(as_, db)                                     # own2 bought the horse, dated
        await db.owner_updates.insert_one(_older("older", _after(stamp, seconds=1)))
        who = "other_own" if added == "co_owner" else "own"
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": [who]}})   # the edit with no date
        older = await db.owner_updates.find_one({"id": "older"}, {"_id": 0})
        assert await publication.reaches(db, older, [who], {}) is False
        assert await _listed(as_, who) == [] and await _single(as_, who, "older") == 404
        assert await _listed(as_, "own2") == ["older"] and await _single(as_, "own2", "older") == 200
        assert await _email_audience(db, "older") == ["own2"]
    _scenario(check)


@pytest.mark.parametrize("earlier_names_them", [True, False])
def test_an_owner_reads_an_older_update_only_if_the_change_of_hands_then_in_effect_names_them(earlier_names_them):
    """Every change of hands leaves its new owner the horse's sole owner, so the owners when an update was published are
    the new owner of the change then in effect and whoever was added since, with no date. own2 bought own out on 15 Nov.
    The update of 1 Nov reads for own2 only if the change in effect then (1 Sep) names them: if it names someone else,
    own2 was added afterwards with no date. The update of 20 Nov, published after own2 bought own out, reads for them
    either way (the independent review of 397fa65b)."""
    first, second = "2026-09-01T00:00:00+00:00", "2026-11-15T00:00:00+00:00"

    async def check(db, as_):
        from core import owner_update_publication as publication
        await db.horse_transfer_requests.insert_many([
            {"id": "tr-first", "horse_id": "h1", "status": "accepted", "accepted_at": first,
             "from_owner_people": ["earlier-owner"], "to_owner_user_id": "own2" if earlier_names_them else "own"},
            {"id": "tr-second", "horse_id": "h1", "status": "accepted", "accepted_at": second,
             "from_owner_people": ["own", "own2"], "to_owner_user_id": "own2"}])   # own2 bought own out
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "own2", "ownership_transfer_last_id": "tr-second",
                                                           "ownership_transfer_last_at": second}})
        await db.owner_updates.insert_many([_older("older", NOV_1),                          # between the two changes
                                            _older("after", "2026-11-20T10:00:00+00:00")])   # after the buyout
        older = await db.owner_updates.find_one({"id": "older"}, {"_id": 0})
        after = await db.owner_updates.find_one({"id": "after"}, {"_id": 0})
        assert await publication.reaches(db, older, ["own2"], {}) is earlier_names_them
        assert await publication.reaches(db, after, ["own2"], {}) is True
        assert await _listed(as_, "own2") == (["after", "older"] if earlier_names_them else ["after"])
        assert await _single(as_, "own2", "after") == 200
    _scenario(check)


def test_an_owner_who_sold_the_horse_and_bought_it_back_reads_nothing_published_while_another_owned_it():
    """own2 bought the horse on 1 Sep, sold it to own on 1 Oct, was added back with no date, and bought own out on 15 Nov.
    The before-lists show own2 as an owner at every change since 1 Sep, but the sale of 1 Oct left own the sole owner,
    so the update of 15 Oct is withheld from own2. The update of 15 Sep, published while own2 owned the horse, reads for
    them, and so does the one of 20 Nov (the independent review of 397fa65b)."""
    bought, sold, back = "2026-09-01T00:00:00+00:00", "2026-10-01T00:00:00+00:00", "2026-11-15T00:00:00+00:00"

    async def check(db, as_):
        from core import owner_update_publication as publication
        await db.horse_transfer_requests.insert_many([
            {"id": "tr-bought", "horse_id": "h1", "status": "accepted", "accepted_at": bought,
             "from_owner_people": ["earlier-owner"], "to_owner_user_id": "own2"},
            {"id": "tr-sold", "horse_id": "h1", "status": "accepted", "accepted_at": sold,
             "from_owner_people": ["own2"], "to_owner_user_id": "own"},
            {"id": "tr-back", "horse_id": "h1", "status": "accepted", "accepted_at": back,
             "from_owner_people": ["own", "own2"], "to_owner_user_id": "own2"}])
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "own2", "ownership_transfer_last_id": "tr-back",
                                                           "ownership_transfer_last_at": back}})
        await db.owner_updates.insert_many([_older("while-theirs", "2026-09-15T10:00:00+00:00"),
                                            _older("while-another", "2026-10-15T10:00:00+00:00"),
                                            _older("since", "2026-11-20T10:00:00+00:00")])
        while_another = await db.owner_updates.find_one({"id": "while-another"}, {"_id": 0})
        assert await publication.reaches(db, while_another, ["own2"], {}) is False
        assert await _single(as_, "own2", "while-another") == 404
        assert await _listed(as_, "own2") == ["since", "while-theirs"]
    _scenario(check)


class _FlakyOnce:
    """The test database, except that the first read of a change of hands' new owner fails."""

    def __init__(self, db):
        self._db, self.failed = db, False

    def __getattr__(self, name):
        return getattr(self._db, name)

    def __getitem__(self, name):
        collection, outer = self._db[name], self

        class Collection:
            def __getattr__(self, attr):
                return getattr(collection, attr)

            async def find_one(self, query, projection=None, *args, **kwargs):
                if not outer.failed and isinstance(projection, dict) and "to_owner_user_id" in projection:
                    outer.failed = True
                    raise RuntimeError("a brief read failure")
                return await collection.find_one(query, projection, *args, **kwargs)
        return Collection()


def test_a_failed_read_of_the_last_change_is_tried_again_for_the_next_reader():
    """One request decides many readers with one cache. A read of the last change of hands that fails withholds the
    update from the reader it was read for, and is read again for the next reader, not remembered as naming nobody (the
    independent review of 397fa65b)."""
    async def check(db, as_):
        from core import owner_update_publication as publication
        stamp = await _sell(as_, db)
        await db.owner_updates.insert_one(_older("older", _after(stamp, seconds=1)))
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["other_own"]}})
        older = await db.owner_updates.find_one({"id": "older"}, {"_id": 0})
        flaky, cache = _FlakyOnce(db), {}
        assert await publication.reaches(flaky, older, ["other_own"], cache) is False
        assert flaky.failed   # the read for other_own failed
        assert await publication.reaches(flaky, older, ["own2"], cache) is True   # read again: it names own2
    _scenario(check)


def test_a_management_change_of_hands_dates_the_new_owner_it_names():
    """A completed management note names its new owner as ``to_owner_id`` (routes/horses.py), and dates them from it as
    a transfer request dates its buyer: an older update published since reads for them, and not for the earlier owner
    it lists, added back with no date."""
    async def check(db, as_):
        changed = _ago(days=10)
        await db.horse_transfers.insert_one({"id": "tr-mgmt", "horse_id": "h1", "barn_id": BARN, "status": "completed",
                                             "created_at": changed, "from_owner_id": "own", "from_owner_people": ["own"],
                                             "to_owner_id": "own2"})
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "own2", "ownership_transfer_last_id": "tr-mgmt",
                                                           "ownership_transfer_last_at": changed}})
        await db.owner_updates.insert_one(_older("older", _ago(days=1)))
        assert await _listed(as_, "own2") == ["older"] and await _single(as_, "own2", "older") == 200
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own"]}})   # added back, no date
        assert await _listed(as_, "own") == [] and await _single(as_, "own", "older") == 404
        assert await _listed(as_, "own2") == ["older"]
    _scenario(check)


# ---------------- Part B: published exactly as reviewed ----------------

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
        await _choose(as_, "own")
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


def test_an_edit_that_keeps_the_copy_still_needs_a_fresh_review():
    async def check(db, as_):
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        assert (await as_("tr_own").patch(f"/api/owner-updates/{draft['id']}", json={"kind": "wellness"})).status_code == 200
        stale = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown))
        assert stale.status_code == 409, stale.text   # same words, a different version: reviewed again first
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["status"] == "draft"
    _scenario(check)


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
        await _choose(as_, "own")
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
        await _choose(as_, "own")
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


def test_a_retry_racing_the_first_request_replays_it_and_delivers_once():
    async def check(db, as_):
        await _choose(as_, "own")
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


def test_a_retry_with_changed_copy_needs_a_fresh_review_and_sends_nothing_new():
    async def check(db, as_):
        await _choose(as_, "own")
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
        await _choose(as_, "own")
        await _choose(as_, "own2")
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


def test_a_different_request_after_publication_is_refused_and_sends_nothing_new():
    async def check(db, as_):
        await _choose(as_, "own")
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


def test_approval_publishes_exactly_as_reviewed_and_a_resubmission_needs_a_fresh_review():
    async def check(db, as_):
        await _choose(as_, "own")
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


# ---------------- Part B: the lead's ruling of 6 Dec 2026 ----------------

def test_a_retry_with_a_changed_version_is_refused_and_sends_nothing_new():
    """"Refuse a changed version, body or audience without another publication or delivery": the same request with
    another reviewed version, the copy and readers unchanged, is refused and the receipt stays the first one."""
    async def check(db, as_):
        await _choose(as_, "own")
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        first = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-0001"))
        assert first.status_code == 200, first.text
        await as_.drain()
        changed = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish",
                                        json=_reviewed(shown, "pub-0001", reviewed_version=first.json()["updated_at"]))
        assert changed.status_code == 409, changed.text
        assert "publication" not in changed.text   # no receipt for a changed retry
        assert (await db.owner_updates.find_one({"id": draft["id"]}, {"_id": 0}))["publication"] == first.json()["publication"]
        await as_.drain()
        assert as_.sent == [("own", draft["id"])]
    _scenario(check, email=True)


@pytest.mark.parametrize("verb", ["publish", "approve"])
@pytest.mark.parametrize("lost, refusal", [("removed", 404), ("reassigned", 403)])
def test_an_identical_retry_from_someone_no_longer_allowed_to_publish_gets_no_receipt(verb, lost, refusal):
    """"Return the original receipt on an authorized identical retry": the trainer who published or approved is then
    removed from the horse by its owner (FD-27), or is no longer its trainer. The same request again is refused as any
    publication by them would be: no receipt, and nothing delivered again."""
    async def check(db, as_):
        await _choose(as_, "own")
        draft = await _draft(as_, author="mgr") if verb == "publish" else await _submitted(as_, author="mgr")
        shown = await _preview(as_, "tr_own", draft["id"])
        first = await as_("tr_own").post(f"/api/owner-updates/{draft['id']}/{verb}", json=_reviewed(shown, "req-0001"))
        assert first.status_code == 200, first.text
        await as_.drain()
        if lost == "removed":
            await db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["tr_own"]}})
        else:
            await db.horses.update_one({"id": "h1"}, {"$set": {"trainer_id": "tr_other"}})
        again = await as_("tr_own").post(f"/api/owner-updates/{draft['id']}/{verb}", json=_reviewed(shown, "req-0001"))
        assert again.status_code == refusal, again.text
        assert "publication" not in again.text and "request_key" not in again.text
        await as_.drain()
        assert as_.sent == [("own", draft["id"])]   # delivered once, by the first request
    _scenario(check, email=True)


def test_an_identical_retry_after_an_owner_was_added_returns_the_receipt_and_widens_no_one():
    """An identical retry after an owner was added since publication returns the original receipt: the update stays
    published to the readers recorded then, and the owner added since neither reads it nor is sent it."""
    async def check(db, as_):
        await _choose(as_, "own")
        await _choose(as_, "own2")
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        first = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-0001"))
        assert first.status_code == 200, first.text
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        again = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-0001"))
        assert again.status_code == 200, again.text
        assert again.json()["publication"] == first.json()["publication"]
        assert again.json()["audience_user_ids"] == ["own"]
        await as_.drain()
        assert as_.sent == [("own", draft["id"])]
        assert await _single(as_, "own2", draft["id"]) == 404
    _scenario(check, email=True)


# ---------------- Part B: the lead's checklist of 8 Dec 2026 (#1864) ----------------
# "Verify Tell the owner defaults off, exact selected reviewed copy and version, actual authorized recipients on the
# receipt, and no private notes or raw AI text in owner reads or test delivery. Show an identical retry returns one
# publication with at most one delivery per recipient, and run separate changed-copy and changed-audience retries with
# no extra publication or delivery." Each reader below chose an email for each update, so every delivery shows.

READERS = ["les", "own", "own2"]   # the owner, a co-owner and the lessee: everyone allowed to read h1's update
PRIVATE_CARE_NOTE = "PRIVATE: bites when the farrier is late"
CARE_CHANGE = {"sections": {"stall_bedding": {"stall_safety_notes": PRIVATE_CARE_NOTE}},
               "reason": "Changed his bedding routine", "effective_date": "2026-12-10"}


async def _ended_lease(db, uid, horse="h1"):
    """A lease that has ended, before the expiry pass has run: still on the horse's lessee list, its grant still marked
    active, its end in the past. Not a reader (core/leasee_grants.active_lessee_ids)."""
    began = _ago(days=90)
    await db.horses.update_one({"id": horse}, {"$addToSet": {"lessee_user_ids": uid}})
    await db.horse_access_grants.insert_one({
        "id": f"lease-{uid}", "horse_id": horse, "barn_id": BARN, "grant_type": "lessee", "status": "active",
        "grantee_user_id": uid, "starts_at": began, "activated_at": began, "revoked_at": None, "ends_at": _ago(days=1),
        "history": [{"at": began, "event": "granted", "actor_user_id": "own", "status": "active"}]})


async def _everyone_on_the_horse(db, as_):
    """h1 with its owner, a co-owner and an active lessee, who read its updates, and a lessee whose lease has ended, who
    does not. All four chose an email for each update."""
    await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
    await _lease(db, "les")
    await _ended_lease(db, "other_own")
    for uid in ("own", "own2", "les", "other_own"):
        await _choose(as_, uid)


async def _events(db, update_id):
    return await db.task_events.find({"payload_snapshot.owner_update_id": update_id}, {"_id": 0}).to_list(None)


@pytest.mark.parametrize("verb", ["publish", "approve"])
def test_the_receipt_names_exactly_the_readers_allowed_and_only_they_are_sent_it(verb):
    """"Actual authorized recipients on the receipt": the publication's receipt names the owner, the co-owner and the
    lessee, as the preview showed them, and no one else: not the lessee whose lease has ended (still on the horse's list),
    the trainer who wrote it, the manager who published it, or another horse's owner. Exactly those people are sent it,
    once each, and the response carries that receipt."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        draft = await _draft(as_) if verb == "publish" else await _submitted(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        assert shown["audience_user_ids"] == READERS
        assert [person["id"] for person in shown["audience"]] == READERS
        done = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/{verb}", json=_reviewed(shown, "req-0001"))
        assert done.status_code == 200, done.text
        receipt = (await db.owner_updates.find_one({"id": draft["id"]}, {"_id": 0}))["publication"]
        assert done.json()["publication"] == receipt
        assert receipt["audience_user_ids"] == READERS and receipt["audience_shown"] == READERS
        assert receipt["body_sha256"] == hashlib.sha256(WALK.encode()).hexdigest()
        assert receipt["reviewed_version"] == shown["reviewed_version"]
        await as_.drain()
        assert sorted(as_.sent) == [(uid, draft["id"]) for uid in READERS]   # each reader once, no one else
        assert [event["recipient_user_ids"] for event in await _events(db, draft["id"])] == [READERS]
        for uid in READERS:
            assert await _single(as_, uid, draft["id"]) == 200
        assert await _single(as_, "other_own", draft["id"]) == 404
    _scenario(check, email=True)


@pytest.mark.parametrize("how", ["after_the_first", "racing_the_first"])
def test_an_identical_retry_returns_one_publication_and_delivers_at_most_once_to_each_reader(how):
    """An identical retry, after the first answered or racing it, returns the original receipt: one publication, one
    delivery event, and each of the three readers sent it once."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        api, url = as_("mgr"), f"/api/owner-updates/{draft['id']}/publish"
        if how == "after_the_first":
            answers = [await api.post(url, json=_reviewed(shown, "pub-0001"))]
            await as_.drain()
            answers.append(await api.post(url, json=_reviewed(shown, "pub-0001")))
        else:
            answers = list(await asyncio.gather(*(api.post(url, json=_reviewed(shown, "pub-0001")) for _ in range(2))))
        await as_.drain()
        answers.append(await api.post(url, json=_reviewed(shown, "pub-0001")))   # and once more, after delivery
        await as_.drain()
        assert [a.status_code for a in answers] == [200, 200, 200], [a.text for a in answers]
        stored = await db.owner_updates.find_one({"id": draft["id"]}, {"_id": 0})
        assert all(a.json()["publication"] == stored["publication"] for a in answers)
        assert stored["publication"]["audience_user_ids"] == READERS
        assert await db.owner_updates.count_documents({"horse_id": "h1"}) == 1
        assert len(await _events(db, draft["id"])) == 1
        assert sorted(as_.sent) == [(uid, draft["id"]) for uid in READERS]
    _scenario(check, email=True)


@pytest.mark.parametrize("changed", ["copy", "audience"])
def test_a_changed_retry_publishes_nothing_more_and_delivers_nothing_more(changed):
    """Separate changed-copy and changed-audience retries of a publication already made, under its request id: each is
    refused with no receipt; the publication, its delivery event and what each reader was sent stay as the first left
    them, and a co-owner added since reads nothing."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        await _choose(as_, "own3")   # a co-owner only after publication
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        first = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-0001"))
        assert first.status_code == 200, first.text
        await as_.drain()
        before = (await db.owner_updates.find_one({"id": draft["id"]}, {"_id": 0}), await _events(db, draft["id"]),
                  sorted(as_.sent))
        if changed == "copy":
            retry = _reviewed(shown, "pub-0001", body="Mercury is ready to be sold.")
        else:   # someone added to the horse since, and named on the retry
            await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2", "own3"]}})
            retry = _reviewed(shown, "pub-0001", audience_user_ids=[*READERS, "own3"])
        refused = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=retry)
        assert refused.status_code == 409, refused.text
        assert "publication" not in refused.text and "request_key" not in refused.text
        await as_.drain()
        after = (await db.owner_updates.find_one({"id": draft["id"]}, {"_id": 0}), await _events(db, draft["id"]),
                 sorted(as_.sent))
        assert after == before
        assert before[2] == [(uid, draft["id"]) for uid in READERS]
        assert await db.owner_updates.count_documents({"horse_id": "h1"}) == 1
        assert await _single(as_, "own3", draft["id"]) == 404
    _scenario(check, email=True)


async def _care_preview(as_, change=None):
    shown = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes/owner-preview", json=change or CARE_CHANGE)
    assert shown.status_code == 200, shown.text
    return shown.json()


def _care_told(shown, change=None, **changed):
    return {**(change or CARE_CHANGE), "notify_owner": True, "owner_copy": shown["body"],
            "owner_reviewed_version": shown["reviewed_version"], "owner_audience_user_ids": shown["audience_user_ids"],
            **changed}


def test_a_care_plan_change_tells_the_owner_only_when_chosen_and_only_its_reviewed_copy():
    """The care-plan save, through the same harness and test delivery. "Tell the owner" is off unless chosen: a save
    without it publishes and sends nothing. Chosen, the owner's copy is exactly the one previewed (labels, date and
    reason, never the private value saved), its receipt names the three readers, and each is sent it once. No owner
    read of the update (the owner updates, the update itself, the care-plan history) and no delivery event carries the
    private value or what it replaced, the receipt, the reviewed version or the staff's told mark. The care profile's own
    reads (the owner summary and, for an owner, the horse's ledger) show its values, which are the owner's to read
    (FD-2026-09-09-28, revised), but never the staff's told mark or the receipt."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        quiet = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=CARE_CHANGE)
        assert quiet.status_code == 200, quiet.text
        assert quiet.json()["notify_owner"] is False and not quiet.json().get("owner_update_id")
        await as_.drain()
        assert await db.owner_updates.count_documents({}) == 0 and as_.sent == []
        change = {**CARE_CHANGE, "sections": {"stall_bedding": {"stall_safety_notes": PRIVATE_CARE_NOTE + " again"}}}
        shown = await _care_preview(as_, change)
        assert PRIVATE_CARE_NOTE not in shown["body"] and shown["audience_user_ids"] == READERS
        saved = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=_care_told(shown, change))
        assert saved.status_code == 200, saved.text
        update_id = saved.json()["owner_update_id"]
        stored = await db.owner_updates.find_one({"id": update_id}, {"_id": 0})
        assert stored["body"] == shown["body"] and stored["audience_user_ids"] == READERS
        assert stored["publication"]["audience_user_ids"] == READERS and stored["publication"]["audience_shown"] == READERS
        assert stored["publication"]["reviewed_version"] == shown["reviewed_version"]
        await as_.drain()
        assert sorted(as_.sent) == [(uid, update_id) for uid in READERS]
        # The care profile carries the staff's told mark (and the private value): the owner's reads of it count too.
        profile = await db.horse_care_profiles.find_one({"horse_id": "h1"}, {"_id": 0})
        assert profile["_owner_told"] and profile["stall_bedding"]["stall_safety_notes"] == PRIVATE_CARE_NOTE + " again"
        staff = ("publication", "audience_user_ids", "audience_shown", "reviewed_version", "request_sha256", "body_sha256",
                 "_owner_told")
        private = (PRIVATE_CARE_NOTE, "previous", *staff)
        for uid in READERS:
            told = [await as_(uid).get(path) for path in (
                "/api/owner-updates", f"/api/owner-updates/{update_id}", "/api/horse-ledger/h1/care-plan-changes")]
            assert [a.status_code for a in told] == [200] * 3, (uid, [(a.status_code, a.text[:200]) for a in told])
            assert told[1].json()["body"] == shown["body"]
            # The history names each field a change touched (the founder, 31 Oct 2026), never its value.
            for text in private:
                assert text not in str([a.json() for a in told]), (uid, text)
            # The care profile itself: its values are the owner's to read (FD-2026-09-09-28, revised), the staff's told
            # mark and the receipt never. A lessee reads it through the owner summary, an owner also through the ledger.
            paths = ["/api/horse-ledger/h1/owner-summary"] + ([] if uid == "les" else ["/api/horse-ledger/h1"])
            profile_reads = [await as_(uid).get(path) for path in paths]
            assert [a.status_code for a in profile_reads] == [200] * len(paths), (uid, [a.text[:200] for a in profile_reads])
            assert "stall_safety_notes" in str([a.json() for a in profile_reads])   # it does read the care profile
            for text in staff:
                assert text not in str([a.json() for a in profile_reads]), (uid, text)
        events = await _events(db, update_id)
        assert len(events) == 1 and shown["body"] not in str(events)
        for text in private:
            assert text not in str(events), text
    _scenario(check, email=True, ledger=True)


@pytest.mark.parametrize("retry", ["identical", "changed_copy", "changed_audience"])
def test_a_care_plan_save_retried_publishes_once_and_delivers_at_most_once_to_each_reader(retry):
    """The care-plan save sent again after the owner was told. An identical retry returns the first change and its
    update; a changed copy or a changed audience (a co-owner added since, named on the retry) is refused. Either way
    there is one publication, one delivery event, and each reader is sent it once; the co-owner added since reads
    nothing."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        await _choose(as_, "own3")   # a co-owner only after the owner was told
        shown = await _care_preview(as_)
        body = _care_told(shown)
        first = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=body)
        assert first.status_code == 200, first.text
        update_id = first.json()["owner_update_id"]
        await as_.drain()
        if retry == "changed_copy":
            body = {**body, "owner_copy": body["owner_copy"] + " Owner to pay the difference."}
        elif retry == "changed_audience":
            await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2", "own3"]}})
            body = {**body, "owner_audience_user_ids": [*READERS, "own3"]}
        again = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=body)
        if retry == "identical":
            assert again.status_code == 200, again.text
            assert again.json()["id"] == first.json()["id"] and again.json()["owner_update_id"] == update_id
        else:
            assert again.status_code == 409, again.text
            assert update_id not in again.text
        await as_.drain()
        assert await db.owner_updates.count_documents({}) == 1 and await db.care_plan_changes.count_documents({}) == 1
        assert len(await _events(db, update_id)) == 1
        assert sorted(as_.sent) == [(uid, update_id) for uid in READERS]
        assert await _single(as_, "own3", update_id) == 404
    _scenario(check, email=True, ledger=True)


# ---------------- Part C: the B12 correction of 8 Dec 2026 (#1864, comment 7513408431) ----------------
# "Bind publisher authority and lease eligibility to the committed publication on the applicable owner-update and
# care-plan paths. Preserve current-authority refusal and deterministic permitted controls. Filter the staff list and
# direct staff read for a publisher removed from the horse, including receipt visibility; retain eligible staff and
# guardian/owner controls." Each window below is entered deterministically, by a hook on the step that runs there.

def _at_the_readers_read(monkeypatch, act):
    """Run ``act(db, at)`` once, after the publication time ``at`` is taken and before its readers are read: at the
    readers' read itself, which comes after the change-of-hands check of that time on both publishing paths. Returns
    the list ``act``'s results are appended to."""
    from core import owner_update_publication as publication
    real_check, real_read, timed, done = publication.changed_hands_after, publication.audience_at_publish, [], []

    def checked(horse, at):
        timed.append(at)
        return real_check(horse, at)

    async def read(db, horse, *args, **kwargs):
        if timed and not done:
            done.append(await act(db, timed[-1]))
        return await real_read(db, horse, *args, **kwargs)
    monkeypatch.setattr(publication, "changed_hands_after", checked)
    monkeypatch.setattr(publication, "audience_at_publish", read)
    return done


def _after_the_authority_check(monkeypatch, act):
    """Run ``act(db)`` once, after the publisher's authority was checked and before the publication is written: at the
    sender stamp (core/owner_update_readers.stamp), which both publishing paths take after their checks, for an internal
    note too."""
    from core import owner_update_readers
    real, done = owner_update_readers.stamp, []

    async def stamp(db, *args, **kwargs):
        if not done:
            done.append(await act(db))
        return await real(db, *args, **kwargs)
    monkeypatch.setattr(owner_update_readers, "stamp", stamp)
    return done


def _inside_the_commit(monkeypatch, act):
    """Run ``act(db)`` once, inside the transaction that commits the publication, after it has read the horse and before
    it holds it (core/owner_update_publication._hold): the write lands on the horse the transaction has already read,
    as a concurrent request's would. Not run where nothing commits that way."""
    from core import owner_update_publication as publication
    real, done = getattr(publication, "_hold", None), []

    async def hold(db, *args, **kwargs):
        if not done:
            done.append(await act(db))
        return await real(db, *args, **kwargs)
    monkeypatch.setattr(publication, "_hold", hold, raising=False)
    return done


async def _lease_runs_out(db, uid, at):
    """The lessee's lease ends at ``at``, by its own end date, before the expiry pass has run: its grant still reads
    active and the horse still lists them, but it no longer makes them a lessee (core/leasee_grants.effective_status)."""
    await db.horse_access_grants.update_one({"id": f"lease-{uid}"}, {"$set": {"ends_at": at}})


def _before_the_saves_publication_time(monkeypatch, act):
    """Run ``act(db)`` once in the care-plan save after its owner-copy check and before its publication time is taken:
    at the C72 save gate (core/care_ledger_turnout.gate_save), which sits between them."""
    from core import care_ledger_turnout
    real, done = care_ledger_turnout.gate_save, []

    async def gate(db, *args, **kwargs):
        if not done:
            done.append(await act(db))
        return await real(db, *args, **kwargs)
    monkeypatch.setattr(care_ledger_turnout, "gate_save", gate)
    return done


async def _lease_again(db, uid, activated_at, horse="h1"):
    """A new lease for the same person, active from ``activated_at``, as an activation writes it."""
    await db.horses.update_one({"id": horse}, {"$addToSet": {"lessee_user_ids": uid}})
    await db.horse_access_grants.insert_one({
        "id": f"lease-{uid}-again", "horse_id": horse, "barn_id": BARN, "grant_type": "lessee", "status": "active",
        "grantee_user_id": uid, "starts_at": activated_at, "activated_at": activated_at, "revoked_at": None,
        "ends_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
        "history": [{"at": activated_at, "event": "granted", "actor_user_id": "own", "status": "active"}]})


def _horse_unchanged(before, after):
    assert after == before, "the horse document changed: " + str(
        {k: (before.get(k), after.get(k)) for k in set(before) | set(after) if before.get(k) != after.get(k)})


async def _nothing_published(db, as_, update_id, status):
    doc = await db.owner_updates.find_one({"id": update_id}, {"_id": 0})
    assert doc["status"] == status and "publication" not in doc and doc.get("published_at") is None, doc
    await as_.drain()
    assert await _events(db, update_id) == [] and as_.sent == []


@pytest.mark.parametrize("dated", ["after", "at"])
@pytest.mark.parametrize("verb", ["publish", "approve"])
def test_a_lease_begun_after_the_publication_time_does_not_make_a_reader(monkeypatch, verb, dated):
    """CodeRabbit on 2ad8c12f, "Capture lease eligibility at the recorded publication time". The lessee's lease ran out
    after the preview showed them; in the window between the publication time and the read of its readers a new lease of
    theirs begins. Dated after the publication time, it does not make them a reader then: the readers are no longer the
    ones shown, and nothing is published or sent. The permitted control: a lease written in that window but active from
    the publication time ("A lease already active at the chosen publication time should still qualify") still does, and
    the update is published to them as shown."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        draft = await _draft(as_) if verb == "publish" else await _submitted(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        assert shown["audience_user_ids"] == READERS
        await _lease_runs_out(db, "les", _ago(seconds=2))

        async def relet(db_, at):
            began = _after(at, milliseconds=1) if dated == "after" else at
            await _lease_again(db_, "les", began)
            return began
        done = _at_the_readers_read(monkeypatch, relet)
        out = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/{verb}", json=_reviewed(shown, "pub-relet"))
        assert len(done) == 1, "the window was never entered"
        if dated == "after":
            assert out.status_code == 409, out.text
            assert out.json()["detail"] == "Who reads this update changed since you reviewed it. Review it again before publishing."
            await _nothing_published(db, as_, draft["id"], "draft" if verb == "publish" else "pending_review")
            assert await _single(as_, "les", draft["id"]) == 404
        else:
            assert out.status_code == 200, out.text
            assert out.json()["publication"]["audience_user_ids"] == READERS
            await as_.drain()
            assert sorted(as_.sent) == [(uid, draft["id"]) for uid in READERS]
    _scenario(check, email=True)


@pytest.mark.parametrize("dated", ["after", "at"])
def test_a_lease_begun_after_the_care_plan_saves_publication_time_does_not_make_a_reader(monkeypatch, dated):
    """The same window on the care-plan save that tells the owner: the lease that made them a reader when the owner
    preview was shown and the save's copy was checked runs out before the save's publication time, and a new one begins
    after that time is taken and before its readers are read. Dated after that time, the save is refused before it writes anything, and nothing is published or sent; dated
    from that time, the owner is told as the preview showed."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        shown = await _care_preview(as_)
        assert shown["audience_user_ids"] == READERS
        ran_out = _before_the_saves_publication_time(monkeypatch, lambda db_: _lease_runs_out(
            db_, "les", datetime.now(timezone.utc).isoformat()))
        done = _at_the_readers_read(monkeypatch, lambda db_, at: _lease_again(
            db_, "les", _after(at, milliseconds=1) if dated == "after" else at))
        out = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=_care_told(shown))
        assert len(ran_out) == 1, "the lease never ran out between the copy check and the publication time"
        if dated == "after":
            assert out.status_code == 409, out.text
            assert await db.owner_updates.count_documents({}) == 0 and await db.care_plan_changes.count_documents({}) == 0
            await as_.drain()
            assert as_.sent == []
        else:
            assert out.status_code == 200, out.text
            update = await db.owner_updates.find_one({"id": out.json()["owner_update_id"]}, {"_id": 0})
            assert update["audience_user_ids"] == READERS
            await as_.drain()
            assert sorted(as_.sent) == [(uid, update["id"]) for uid in READERS]
        assert len(done) == 1, "the window was never entered"
    _scenario(check, email=True, ledger=True)


async def _published_through(as_, db, path, monkeypatch, act, expect_readers):
    """Show the preview, run ``act(db, at)`` at the readers' read, and publish as shown, on the owner-update publish or
    the care-plan save that tells the owner. ``expect_readers`` None: refused as readers changed since the preview, with
    nothing published, saved or sent. Otherwise published to exactly those readers. Returns the update id or None."""
    if path == "publish":
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
    else:
        shown = await _care_preview(as_)
    done = _at_the_readers_read(monkeypatch, act)
    if path == "publish":
        out = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-window"))
    else:
        out = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=_care_told(shown))
    assert len(done) == 1, "the window was never entered"
    if expect_readers is None:
        assert out.status_code == 409, out.text
        assert out.json()["detail"].startswith("Who reads this update changed since you reviewed it."), out.text
        if path == "publish":
            await _nothing_published(db, as_, draft["id"], "draft")
        else:
            assert await db.owner_updates.count_documents({}) == 0 and await db.care_plan_changes.count_documents({}) == 0
            await as_.drain()
            assert as_.sent == []
        return None
    assert out.status_code == 200, out.text
    update_id = draft["id"] if path == "publish" else out.json()["owner_update_id"]
    stored = await db.owner_updates.find_one({"id": update_id}, {"_id": 0})
    assert stored["audience_user_ids"] == expect_readers == stored["publication"]["audience_user_ids"], stored
    return update_id


@pytest.mark.parametrize("dated", ["after", "at"])
@pytest.mark.parametrize("path", ["publish", "care_plan"])
def test_a_lease_kept_by_a_new_owner_after_the_publication_time_does_not_make_a_reader(monkeypatch, path, dated):
    """The independent review of 9d611d1e, finding 1. A lease held for the horse's new owner's review
    (core/transfer_grant_review) is no lease while it is held: the preview shows the owners only. Kept in the window
    between the publication time and the read of its readers, it is active again with its first activation date, but it
    did not make them a lessee at the publication time: the update is published to the readers shown. The control: kept
    at the publication time, it did, so the readers are not the ones shown and nothing is published, saved or sent."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        await db.horse_access_grants.update_one({"id": "lease-les"}, {"$set": {
            "status": "held_for_new_owner_review", "held_at": _ago(minutes=5), "held_by_transfer_id": "tr-earlier",
            "held_from_status": "active"}})

        async def kept(db_, at):
            when = _after(at, milliseconds=1) if dated == "after" else at
            await db_.horse_access_grants.update_one({"id": "lease-les"}, {
                "$set": {"status": "active", "kept_by_new_owner_at": when, "updated_at": when, "held_at": None,
                         "held_by_transfer_id": None, "held_from_status": None},
                "$push": {"history": {"at": when, "event": "kept_by_new_owner", "actor_user_id": "own",
                                      "restored_status": "active"}}})
            return when
        update_id = await _published_through(as_, db, path, monkeypatch, kept,
                                             ["own", "own2"] if dated == "after" else None)
        if update_id:
            await as_.drain()
            assert sorted(as_.sent) == [(uid, update_id) for uid in ("own", "own2")]
    _scenario(check, email=True, ledger=path == "care_plan")


@pytest.mark.parametrize("dated", ["after", "at"])
@pytest.mark.parametrize("path", ["publish", "care_plan"])
def test_a_lease_that_ends_after_the_publication_time_still_made_a_reader(monkeypatch, path, dated):
    """The independent review of 9d611d1e, finding 2. The lessee the preview showed is a lessee at the publication time;
    their lease ends in the window between that time and the read of its readers, and the read comes after the end.
    They were a lessee when the update was published, so it is published to the readers shown. The control: a lease
    that ends at the publication time made no lessee then, so the readers are not the ones shown and nothing is
    published, saved or sent."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)

        async def ends(db_, at):
            when = _after(at, milliseconds=1) if dated == "after" else at
            await _lease_runs_out(db_, "les", when)
            await asyncio.sleep(0.05)   # the read comes after the end
            return when
        await _published_through(as_, db, path, monkeypatch, ends, READERS if dated == "after" else None)
    _scenario(check, email=True, ledger=path == "care_plan")


@pytest.mark.parametrize("lost, refusal", [("removed", 404), ("reassigned", 403)])
@pytest.mark.parametrize("verb, visibility", [("publish", "owner_facing"), ("approve", "owner_facing"),
                                              ("publish", "internal")])
def test_a_publisher_who_loses_authority_before_the_publication_is_written_publishes_nothing(
        monkeypatch, verb, visibility, lost, refusal):
    """CodeRabbit on 2ad8c12f, "Enforce publisher authority when the update is written". The horse's own trainer is
    checked and may publish; before the publication is written the owner removes them from the horse (FD-27), or they
    are no longer its trainer. The publication is committed only while they may publish it, an internal note's too: the
    refusal any publication by them gets now (the horse's own 404, or 403), nothing published and nothing sent."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        extra = {} if visibility == "owner_facing" else {"visibility": "internal"}
        draft = await _draft(as_, author="mgr", **extra)
        if verb == "approve":
            assert (await as_("mgr").post(f"/api/owner-updates/{draft['id']}/submit")).status_code == 200
        shown = await _preview(as_, "tr_own", draft["id"])

        async def lose(db_):
            change = {"removed_custodian_user_ids": ["tr_own"]} if lost == "removed" else {"trainer_id": "tr_other"}
            await db_.horses.update_one({"id": "h1"}, {"$set": change})
        done = _after_the_authority_check(monkeypatch, lose)
        out = await as_("tr_own").post(f"/api/owner-updates/{draft['id']}/{verb}", json=_reviewed(shown, "pub-lost"))
        assert len(done) == 1, "the window was never entered"
        assert out.status_code == refusal, out.text
        assert "publication" not in out.text
        await _nothing_published(db, as_, draft["id"], "draft" if verb == "publish" else "pending_review")
    _scenario(check, email=True)


@pytest.mark.parametrize("lost, refusal", [("removed", 404), ("reassigned", 403)])
@pytest.mark.parametrize("verb", ["publish", "approve"])
def test_authority_lost_while_the_publication_commits_publishes_nothing(monkeypatch, verb, lost, refusal):
    """The same loss, landing inside the transaction that commits the publication, after it read the horse: the
    publication's hold on the horse conflicts with that write, the transaction runs again on the horse as it is now, and
    the publisher is refused as above. Nothing is published or sent."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        draft = await _draft(as_, author="mgr") if verb == "publish" else await _submitted(as_, author="mgr")
        shown = await _preview(as_, "tr_own", draft["id"])

        async def lose(db_):
            change = {"removed_custodian_user_ids": ["tr_own"]} if lost == "removed" else {"trainer_id": "tr_other"}
            await db_.horses.update_one({"id": "h1"}, {"$set": change})
        done = _inside_the_commit(monkeypatch, lose)
        out = await as_("tr_own").post(f"/api/owner-updates/{draft['id']}/{verb}", json=_reviewed(shown, "pub-commit"))
        assert len(done) == 1, "the commit's hold on the horse was never reached"
        assert out.status_code == refusal, out.text
        await _nothing_published(db, as_, draft["id"], "draft" if verb == "publish" else "pending_review")
    _scenario(check, email=True)


@pytest.mark.parametrize("where", ["after_the_authority_check", "inside_the_commit"])
def test_a_manager_removed_before_the_care_plan_publication_is_committed_tells_no_one(monkeypatch, where):
    """The care-plan save: barn management is checked and may tell the owner; before the owner update is committed the
    owner removes the manager from the horse (FD-27), either before that commit reads the horse or after. The owner
    update is never committed or sent, and the manager gets the horse's own 404. The change the save already recorded
    stays as a change the owner was not told about."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        shown = await _care_preview(as_)

        async def remove(db_):
            await db_.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["mgr"]}})
        done = (_after_the_authority_check if where == "after_the_authority_check" else _inside_the_commit)(monkeypatch, remove)
        out = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=_care_told(shown))
        assert len(done) == 1, "the window was never entered"
        assert out.status_code == 404, out.text
        assert out.json()["detail"] == "Horse not found"
        assert await db.owner_updates.count_documents({}) == 0
        change = await db.care_plan_changes.find_one({}, {"_id": 0})
        assert change is not None and not change.get("owner_update_id")
        await as_.drain()
        assert as_.sent == [] and await db.task_events.count_documents({"payload_snapshot.owner_update_id": {"$exists": True}}) == 0
    _scenario(check, email=True, ledger=True)


@pytest.mark.parametrize("path", ["publish", "approve", "care_plan"])
def test_an_unrelated_change_to_the_horse_while_the_publication_commits_still_publishes_it(monkeypatch, path):
    """The permitted control: a change to the horse that takes no one's authority away (its name) lands inside the
    commit, after it read the horse. The commit runs again and publishes as reviewed, to the readers shown, once each;
    the horse keeps the change and carries nothing of the publication's hold."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)

        async def rename(db_):
            await db_.horses.update_one({"id": "h1"}, {"$set": {"name": "Mercury Rising"}})
        if path == "care_plan":
            shown = await _care_preview(as_)
            done = _inside_the_commit(monkeypatch, rename)
            out = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=_care_told(shown))
            update_id = (out.json() or {}).get("owner_update_id") if out.status_code == 200 else None
        else:
            draft = await _draft(as_) if path == "publish" else await _submitted(as_)
            shown = await _preview(as_, "mgr", draft["id"])
            done = _inside_the_commit(monkeypatch, rename)
            out = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/{path}", json=_reviewed(shown, "pub-rename"))
            update_id = draft["id"]
        assert len(done) == 1, "the commit's hold on the horse was never reached"
        assert out.status_code == 200, out.text
        update = await db.owner_updates.find_one({"id": update_id}, {"_id": 0})
        assert update["status"] == "published" and update["publication"]["audience_user_ids"] == READERS
        await as_.drain()
        assert sorted(as_.sent) == [(uid, update_id) for uid in READERS]
        horse = await db.horses.find_one({"id": "h1"}, {"_id": 0})
        assert horse["name"] == "Mercury Rising" and not [k for k in horse if "guard" in k or "hold" in k], horse
    _scenario(check, email=True, ledger=True)


@pytest.mark.parametrize("path", ["publish", "approve", "care_plan"])
def test_committing_a_publication_leaves_the_horse_as_it_was(path):
    """The commit holds the horse only for its own length: the horse's record afterwards is exactly what it was, so an
    editor open on the horse (whose source includes the horse's record) is not made stale by a publication."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        before = await db.horses.find_one({"id": "h1"}, {"_id": 0})
        if path == "care_plan":
            out = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=_care_told(await _care_preview(as_)))
        else:
            draft = await _draft(as_) if path == "publish" else await _submitted(as_)
            out = await _publish(as_, "mgr", draft["id"]) if path == "publish" else await _approve(as_, "mgr", draft["id"])
        assert out.status_code == 200, out.text
        _horse_unchanged(before, await db.horses.find_one({"id": "h1"}, {"_id": 0}))
    _scenario(check, email=True, ledger=True)


@pytest.mark.parametrize("removed, eligible", [("tr_own", "mgr"), ("mgr", "tr_own")])
def test_a_publisher_the_owner_removed_reads_neither_the_update_nor_its_receipt_as_staff(removed, eligible):
    """FD-27, the independent review's finding 4 on 92176084: someone who published an update and was then removed from
    the horse by its owner is refused it on the staff list (with or without the horse named) and on the update itself,
    with the horse's own 404, so its publication receipt is not shown to them either. Their other horse's updates still
    read. The controls: staff still allowed on the horse read the update and its receipt, and the owner and the lessee
    read it as before, without the receipt."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        published = await _published(as_, publisher=removed)
        elsewhere = await _published(as_, publisher=removed, horse="h2")
        await db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": [removed]}})
        assert await _single(as_, removed, published["id"]) == 404
        assert (await as_(removed).get(f"/api/owner-updates/{published['id']}")).json()["detail"] == "Horse not found"
        listed = await as_(removed).get("/api/owner-updates")
        assert listed.status_code == 200, listed.text
        assert [row["id"] for row in listed.json()] == [elsewhere["id"]]
        named = await as_(removed).get("/api/owner-updates", params={"horse_id": "h1"})
        assert named.status_code == 200 and named.json() == [], named.text
        assert await _single(as_, removed, elsewhere["id"]) == 200
        # The controls.
        staff = await as_(eligible).get(f"/api/owner-updates/{published['id']}")
        assert staff.status_code == 200 and staff.json()["publication"]["published_by"] == removed, staff.text
        assert published["id"] in [row["id"] for row in (await as_(eligible).get("/api/owner-updates")).json()]
        for reader in ("own", "les"):
            read = await as_(reader).get(f"/api/owner-updates/{published['id']}")
            assert read.status_code == 200 and "publication" not in read.json(), (reader, read.text)
    _scenario(check, email=True)


# ---------------- The lead's B12 ruling on 71095e46 (#1864, 8 Dec 2026): current role and barn membership ----------------
# "Recheck current qualifying role and active barn membership alongside horse-specific authority when committing Publish,
# Approve and care-plan Tell the owner, including the saved editor. Cover withdrawal/demotion before commit with no owner
# update, publication receipt or delivery, plus the opposite order and permitted controls." The saved editor's cases are
# in test_ff11_r005_care_plan_tell_owner.py.

NOT_A_MEMBER = "You are not a member of that barn"   # core/active_barn: the refusal a request in a barn not theirs gets
DEMOTED = {"publish": "Insufficient role to publish owner updates", "approve": "Insufficient role to review owner updates",
           "care_plan": {"code": "plan_fields_only", "message": "Ask a barn manager to tell the owner about this change."}}


async def _demote(db, uid, role="groom"):
    """The person's role in the barn changes. A groom holds no owner-update capability and tells no owner."""
    await db.users.update_one({"id": uid}, {"$set": {"role": role}})


async def _withdraw(db, uid):
    """The barn ends the person's staff membership there (core/barn_staff_end): their account moves to a private
    workspace of their own, keeping its role, and its sessions end."""
    await db.users.update_one({"id": uid}, {"$set": {"barn_id": f"ws-{uid}", "workspace": "private",
                                                     "previous_workspace_id": BARN}, "$inc": {"session_version": 1}})


def _after_the_commit(monkeypatch, act):
    """Run ``act(db)`` once, right after the publication is committed (core/owner_update_publication.commit_as_publisher
    returned), before anything is sent."""
    from core import owner_update_publication as publication
    real, done = publication.commit_as_publisher, []

    async def commit(db, *args, **kwargs):
        out = await real(db, *args, **kwargs)
        if not done:
            done.append(await act(db))
        return out
    monkeypatch.setattr(publication, "commit_as_publisher", commit)
    return done


_WINDOWS = {"after_the_authority_check": _after_the_authority_check, "inside_the_commit": _inside_the_commit}


async def _publish_on(as_, path, publisher, arm, **acting_as):
    """Draft (or submit) and preview as the path needs, ``arm()`` a window, then publish, approve or save telling the
    owner as ``publisher``, exactly as previewed. Returns (response, the update's id, the status it had unpublished)."""
    if path == "care_plan":
        shown = (await as_(publisher, **acting_as).post("/api/horse-ledger/h1/care-plan-changes/owner-preview",
                                                         json=CARE_CHANGE)).json()
        arm()
        out = await as_(publisher, **acting_as).post("/api/horse-ledger/h1/care-plan-changes", json=_care_told(shown))
        return out, ((out.json() or {}).get("owner_update_id") if out.status_code == 200 else None), None
    draft = await (_draft(as_) if path == "publish" else _submitted(as_))
    shown = (await as_(publisher, **acting_as).get(f"/api/owner-updates/{draft['id']}/publication-preview")).json()
    arm()
    out = await as_(publisher, **acting_as).post(f"/api/owner-updates/{draft['id']}/{path}", json=_reviewed(shown))
    return out, draft["id"], "draft" if path == "publish" else "pending_review"


async def _told_no_one(db, as_, path, update_id, unpublished):
    """No owner update published, no publication receipt, nothing delivered. A care-plan change the save had already
    recorded stays, as one the owner was not told about."""
    if path == "care_plan":
        assert await db.owner_updates.count_documents({}) == 0
        change = await db.care_plan_changes.find_one({}, {"_id": 0})
        assert change is not None and not change.get("owner_update_id"), change
        await as_.drain()
        assert as_.sent == []
        assert await db.task_events.count_documents({"payload_snapshot.owner_update_id": {"$exists": True}}) == 0
    else:
        await _nothing_published(db, as_, update_id, unpublished)


async def _told_as_shown(db, as_, update_id, publisher="mgr"):
    stored = await db.owner_updates.find_one({"id": update_id}, {"_id": 0})
    assert stored["status"] == "published" and stored["published_by"] == publisher, stored
    assert stored["publication"]["audience_user_ids"] == READERS == stored["audience_user_ids"], stored
    await as_.drain()
    assert sorted(as_.sent) == [(uid, update_id) for uid in READERS]


@pytest.mark.parametrize("window", ["after_the_authority_check", "inside_the_commit"])
@pytest.mark.parametrize("loss", ["demoted", "withdrawn"])
@pytest.mark.parametrize("path, publisher", [("publish", "mgr"), ("publish", "tr_own"), ("approve", "mgr"),
                                             ("care_plan", "mgr")])
def test_a_publisher_demoted_or_withdrawn_before_the_commit_publishes_nothing(monkeypatch, path, publisher, loss, window):
    """The publisher is checked and may publish; before the publication is committed their role in the barn changes to
    one that does not qualify (a groom), or the barn ends their membership (their account moves to a workspace of its
    own), either before the commit reads who they are now or after. The refusal is the one any publication by them gets
    now; no owner update is published, no receipt written and nothing delivered."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)

        async def lose(db_):
            await (_demote(db_, publisher) if loss == "demoted" else _withdraw(db_, publisher))
        armed = []
        out, update_id, unpublished = await _publish_on(
            as_, path, publisher, lambda: armed.append(_WINDOWS[window](monkeypatch, lose)))
        assert len(armed[0]) == 1, "the window was never entered"
        assert out.status_code == 403, out.text
        assert out.json()["detail"] == (NOT_A_MEMBER if loss == "withdrawn" else DEMOTED[path]), out.text
        await _told_no_one(db, as_, path, update_id, unpublished)
    _scenario(check, email=True, ledger=path == "care_plan")


@pytest.mark.parametrize("path", ["publish", "approve"])
def test_a_manager_made_a_trainer_of_other_horses_before_the_commit_publishes_nothing(monkeypatch, path):
    """A demotion that keeps the owner-update capability: the manager becomes a trainer, but not this horse's. The
    horse-specific rule decides, read with the role they hold now, and nothing is published or sent."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        armed = []
        out, update_id, unpublished = await _publish_on(as_, path, "mgr", lambda: armed.append(
            _inside_the_commit(monkeypatch, lambda db_: _demote(db_, "mgr", "trainer"))))
        assert len(armed[0]) == 1, "the window was never entered"
        assert out.status_code == 403, out.text
        assert out.json()["detail"] == "Only the horse's own trainers and barn management publish its updates"
        await _nothing_published(db, as_, update_id, unpublished)
    _scenario(check, email=True)


@pytest.mark.parametrize("loss", ["demoted", "withdrawn"])
@pytest.mark.parametrize("path", ["publish", "approve", "care_plan"])
def test_a_publisher_demoted_or_withdrawn_after_the_commit_leaves_the_publication_standing(monkeypatch, path, loss):
    """The opposite order: the change to the publisher lands right after the publication is committed. It was
    published while they qualified, so it stands as reviewed and its readers are sent it, once each."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)

        async def lose(db_):
            await (_demote(db_, "mgr") if loss == "demoted" else _withdraw(db_, "mgr"))
        armed = []
        out, update_id, _ = await _publish_on(as_, path, "mgr", lambda: armed.append(_after_the_commit(monkeypatch, lose)))
        assert len(armed[0]) == 1, "the commit never returned"
        assert out.status_code == 200, out.text
        await _told_as_shown(db, as_, update_id)
        person = await db.users.find_one({"id": "mgr"}, {"_id": 0})
        assert (person["role"], person["barn_id"]) == (("groom", BARN) if loss == "demoted" else ("barn_manager", "ws-mgr"))
    _scenario(check, email=True, ledger=path == "care_plan")


@pytest.mark.parametrize("change", ["none", "renamed", "made_admin"])
@pytest.mark.parametrize("path", ["publish", "approve", "care_plan"])
def test_a_publisher_who_still_qualifies_while_the_commit_runs_publishes_as_reviewed(monkeypatch, path, change):
    """The permitted controls: inside the commit, after it read who the publisher is, nothing changes, their name
    changes, or they are made the barn's admin. They still qualify, so the update is published as reviewed to the
    readers shown, once each; the publisher's account keeps the change and carries nothing of the commit's hold."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        before = await db.users.find_one({"id": "mgr"}, {"_id": 0})
        changes = {"none": {}, "renamed": {"full_name": "Morgan Reyes"}, "made_admin": {"role": "admin"}}[change]

        async def act(db_):
            if changes:
                await db_.users.update_one({"id": "mgr"}, {"$set": changes})
        armed = []
        out, update_id, _ = await _publish_on(as_, path, "mgr", lambda: armed.append(_inside_the_commit(monkeypatch, act)))
        assert len(armed[0]) == 1, "the window was never entered"
        assert out.status_code == 200, out.text
        await _told_as_shown(db, as_, update_id)
        assert await db.users.find_one({"id": "mgr"}, {"_id": 0}) == {**before, **changes}
    _scenario(check, email=True, ledger=path == "care_plan")


async def _commit_as(db, uid, marker="probe"):
    """``commit_as_publisher`` as the publishing routes call it, for ``uid`` with the publishing capability and no horse
    rule of its own (``may``): it writes ``marker`` to a scratch collection, inside the commit."""
    from core import owner_update_publication as publication

    async def write(session):
        await db.publication_probe.insert_one({"id": marker}, session=session)
        return marker
    return await publication.commit_as_publisher(db, _person(uid), "h1", write, capability="owner_update:publish")


async def _refused_at_the_commit(db, uid):
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as refused:
        await _commit_as(db, uid)
    assert refused.value.status_code == 403 and refused.value.detail == DEMOTED["publish"], refused.value.detail
    assert await db.publication_probe.count_documents({}) == 0


def _windowed(monkeypatch, window, act):
    """``act(db)`` before the commit, or inside it once it has read the rows it decides on (``_inside_the_commit``)."""
    if window == "inside_the_commit":
        return _inside_the_commit(monkeypatch, act)
    return None


@pytest.mark.parametrize("window", [None, "before_the_commit", "inside_the_commit"])
def test_a_delegated_publisher_publishes_only_while_the_delegation_stands(monkeypatch, window):
    """The publishing capability, delegated (core/delegation): a groom holds it only by a delegation from barn
    management. The barn owner now publishes by their own role (#1888), and no one the horse's rule lets publish (FF11-2:
    its own trainers and barn management) needs a delegation for it, so the commit's reading of a delegation is checked
    here on its own, as the publishing routes call it. The delegation is revoked before the commit, or inside it after
    it was read: nothing is written. The control: it stands, and the write commits."""
    monkeypatch.setitem(PEOPLE, "dlg", {"role": "groom"})

    async def check(db, as_):
        await _delegated_by(db, "mgr")

        async def revoke(db_):
            await db_.delegations.update_one({"id": "dlg-dlg"}, {"$set": {"status": "revoked", "revoked_at": _ago()}})
        if window is None:
            assert await _commit_as(db, "dlg") == "probe"
            assert await db.publication_probe.count_documents({}) == 1
            return
        armed = _windowed(monkeypatch, window, revoke)
        if armed is None:
            await revoke(db)
        await _refused_at_the_commit(db, "dlg")
        assert armed is None or len(armed) == 1, "the window was never entered"
    _scenario(check)


@pytest.mark.parametrize("window", [None, "after_the_authority_check", "inside_the_commit"])
def test_a_manager_working_here_by_membership_publishes_only_while_it_stands(monkeypatch, window):
    """A manager whose home barn is another works in this one by an active facility membership (core/active_barn).
    This barn ends that membership before the publication is committed: before the commit reads it, or after. Nothing
    is published or sent. The control: it stands, and the update is published as reviewed."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        await db.account_memberships.insert_one({
            "id": "am-mgr_b", "user_id": "mgr_b", "barn_id": BARN, "account_id": BARN, "account_type": "facility",
            "membership_status": "active", "role": "barn_manager", "role_status": "active"})

        async def end(db_):
            await db_.account_memberships.update_one({"id": "am-mgr_b"}, {"$set": {
                "membership_status": "ended", "ended_at": _ago(), "ended_reason": "staff_membership_ended"}})
        here = {"barn_id": BARN, "home_barn_id": "barn-other", "active_membership_id": "am-mgr_b", "workspace": "barn"}
        armed = []
        out, update_id, unpublished = await _publish_on(as_, "publish", "mgr_b", lambda: armed.append(
            _WINDOWS[window](monkeypatch, end) if window else [None]), **here)
        assert len(armed[0]) == 1, "the window was never entered"
        if window is None:
            assert out.status_code == 200, out.text
            await _told_as_shown(db, as_, update_id, publisher="mgr_b")
        else:
            assert out.status_code == 403, out.text
            assert out.json()["detail"] == NOT_A_MEMBER
            await _nothing_published(db, as_, update_id, unpublished)
    _scenario(check, email=True)


@pytest.mark.parametrize("suspended", ["account", "role"])
@pytest.mark.parametrize("path", ["publish", "approve", "care_plan"])
def test_a_publisher_suspended_before_the_commit_publishes_nothing(monkeypatch, path, suspended):
    """The same rule for an account the barn suspends while the publication commits, or whose role there it
    suspends: no longer a current member, so the refusal is the one any request by them in this barn gets, and nothing
    is published, receipted or sent."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)

        async def suspend(db_):
            await db_.users.update_one({"id": "mgr"}, {"$set": {f"{suspended}_status": "suspended"}})
        armed = []
        out, update_id, unpublished = await _publish_on(as_, path, "mgr", lambda: armed.append(
            _inside_the_commit(monkeypatch, suspend)))
        assert len(armed[0]) == 1, "the window was never entered"
        assert out.status_code == 403, out.text
        assert out.json()["detail"] == NOT_A_MEMBER
        await _told_no_one(db, as_, path, update_id, unpublished)
    _scenario(check, email=True, ledger=path == "care_plan")


class _InOpenTransaction:
    """``db`` whose delivery events are written inside ``session``'s transaction, still open: a concurrent emit cannot
    see what this one wrote until it commits."""

    def __init__(self, db, session):
        self._db, self._session = db, session

    def __getattr__(self, name):
        real = getattr(self._db, name)
        if name != "task_events":
            return real
        session = self._session

        class Events:
            def __getattr__(self, op):
                call = getattr(real, op)

                async def in_session(*args, **kwargs):
                    return await call(*args, session=session, **kwargs)
                return in_session
        return Events()

    def __getitem__(self, name):
        return self.__getattr__(name)


class _SignalsAMissingEvent:
    """``db`` whose delivery-event lookup sets ``missed`` once it has returned no match: the emit using it has read the
    event as not yet queued, and goes on to queue it."""

    def __init__(self, db, missed):
        self._db, self._missed = db, missed

    def __getattr__(self, name):
        real = getattr(self._db, name)
        if name != "task_events":
            return real
        missed = self._missed

        class Events:
            def __getattr__(self, op):
                call = getattr(real, op)
                if op != "find_one":
                    return call

                async def find_one(*args, **kwargs):
                    found = await call(*args, **kwargs)
                    if found is None:
                        missed.set()
                    return found
                return find_one
        return Events()

    def __getitem__(self, name):
        return self.__getattr__(name)


def test_two_emits_of_one_publication_at_once_queue_one_delivery_event():
    """Racing identical publishes each queue the update's delivery event: the one that wins after it commits, and the
    one that lost when it replays the publication written. The event is keyed by the update, so they queue one event,
    and each reader is sent the update once. Made deterministic: the first emit is written inside a transaction that is
    still open while the second looks for the event. The transaction commits only once the second emit's lookup has
    returned no match (the delivery race test, #1888, r4841719363: an observable point, not a fixed wait), and before
    the second writes, which may wait on the open transaction."""
    async def check(db, as_):
        from core import owner_update_email as oue
        await _everyone_on_the_horse(db, as_)
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        out = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-race"))
        assert out.status_code == 200, out.text
        await db.task_events.delete_many({})   # nothing sent yet; its event is queued again below, twice at once
        doc = await db.owner_updates.find_one({"id": draft["id"]}, {"_id": 0})
        missed = asyncio.Event()
        async with await db.client.start_session() as session:
            session.start_transaction()
            await oue.emit_care_update(_InOpenTransaction(db, session), doc, "mgr")
            second = asyncio.ensure_future(oue.emit_care_update(_SignalsAMissingEvent(db, missed), doc, "mgr"))
            await asyncio.wait_for(missed.wait(), timeout=30)   # the second emit has found no event
            assert not second.done()
            await session.commit_transaction()
            await second
        assert len(await _events(db, draft["id"])) == 1
        # r4866141576: keyed by its own id, as the emitter inserts it. An upsert keyed by ``id`` alone that ran after the
        # commit would match the first event and also leave one row, but not under this key.
        stored = await db.task_events.find_one({"payload_snapshot.owner_update_id": draft["id"]})
        assert stored["_id"] == stored["id"] == oue.event_id(draft["id"]), stored
        await as_.drain()
        assert sorted(as_.sent) == [(uid, draft["id"]) for uid in READERS]
    _scenario(check, email=True)


# ---------------- The independent review of round D: the delegator's standing, and an older membership row ----------------

async def _delegated_by(db, delegator, to="dlg"):
    await db.delegations.insert_one({
        "id": f"dlg-{to}", "from_user_id": delegator, "to_user_id": to, "barn_id": BARN, "status": "active",
        "starts_at": _ago(days=1), "ends_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
        "capabilities": ["owner_update:publish"]})


async def _guest_manager(db, uid="mgr_b", *, role="barn_manager", role_status="active", row_id=None):
    """The person works in this barn by a facility membership (core/active_barn); their home barn is another."""
    await db.account_memberships.insert_one({
        "id": row_id or f"am-{uid}", "user_id": uid, "barn_id": BARN, "account_id": BARN, "account_type": "facility",
        "membership_status": "active", "role": role, "role_status": role_status})


@pytest.mark.parametrize("window", ["before_the_commit", "inside_the_commit"])
@pytest.mark.parametrize("loss", ["withdrawn", "suspended", "guest_membership_ended"])
def test_a_delegated_publication_publishes_nothing_once_its_delegator_no_longer_stands(monkeypatch, loss, window):
    """A delegation works only while its delegator is a current member of the barn (core/delegation, FF-04-R009). The
    groom publishes by a capability their manager delegated; before the publication is committed the delegator leaves
    the barn (their account moves to a workspace of its own), their account is suspended, or, for a delegator working
    here by membership, that membership ends: before the commit reads it, or after. Nothing is written. Checked at the
    commit, as the publishing routes call it (the first delegation test says why)."""
    monkeypatch.setitem(PEOPLE, "dlg", {"role": "groom"})

    async def check(db, as_):
        delegator = "mgr_b" if loss == "guest_membership_ended" else "mgr"
        if delegator == "mgr_b":
            await _guest_manager(db)
        await _delegated_by(db, delegator)
        assert await _commit_as(db, "dlg", marker="before") == "before"   # the delegation stands until the loss
        await db.publication_probe.delete_many({})

        async def lose(db_):
            if loss == "withdrawn":
                await _withdraw(db_, "mgr")
            elif loss == "suspended":
                await db_.users.update_one({"id": "mgr"}, {"$set": {"account_status": "suspended"}})
            else:
                await db_.account_memberships.update_one({"id": "am-mgr_b"}, {"$set": {"membership_status": "ended"}})
        armed = _windowed(monkeypatch, window, lose)
        if armed is None:
            await lose(db)
        await _refused_at_the_commit(db, "dlg")
        assert armed is None or len(armed) == 1, "the window was never entered"
    _scenario(check)


@pytest.mark.parametrize("window", [None, "inside_the_commit"])
def test_an_older_membership_row_that_becomes_current_inside_the_commit_decides(monkeypatch, window):
    """The oldest current membership row in a barn decides for the person there (core/active_barn). The guest manager
    has an older row here, as a groom, not yet active, and a later one as a manager, which decides. Inside the commit,
    after it read them, the older row becomes active: it decides now, a groom publishes nothing, and nothing is sent.
    The control: it stays as it was, and the update is published as reviewed."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        await _guest_manager(db, role="groom", role_status="pending", row_id="am-mgr_b-older")
        await _guest_manager(db)

        async def activate(db_):
            await db_.account_memberships.update_one({"id": "am-mgr_b-older"}, {"$set": {"role_status": "active"}})
        here = {"barn_id": BARN, "home_barn_id": "barn-other", "active_membership_id": "am-mgr_b", "workspace": "barn"}
        armed = []
        out, update_id, unpublished = await _publish_on(as_, "publish", "mgr_b", lambda: armed.append(
            _inside_the_commit(monkeypatch, activate) if window else [None]), **here)
        assert len(armed[0]) == 1, "the window was never entered"
        if window is None:
            assert out.status_code == 200, out.text
            await _told_as_shown(db, as_, update_id, publisher="mgr_b")
        else:
            assert out.status_code == 403, out.text
            assert out.json()["detail"] == DEMOTED["publish"]
            await _nothing_published(db, as_, update_id, unpublished)
    _scenario(check, email=True)


def test_an_event_queued_before_events_were_keyed_by_their_id_is_not_queued_again():
    """A publication whose delivery event was queued before the event's id was also its ``_id`` (stored under ``id``
    alone): an identical retry of it queues nothing more, and each reader is sent the update once. A regression guard
    for the change keying the event: before it, the emit matched on ``id`` and this held already."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        url = f"/api/owner-updates/{draft['id']}/publish"
        first = await as_("mgr").post(url, json=_reviewed(shown, "pub-legacy"))
        assert first.status_code == 200, first.text
        [event] = await db.task_events.find({"payload_snapshot.owner_update_id": draft["id"]}).to_list(None)
        await db.task_events.delete_one({"_id": event["_id"]})
        await db.task_events.insert_one({k: v for k, v in event.items() if k != "_id"})   # as queued before: an ObjectId
        again = await as_("mgr").post(url, json=_reviewed(shown, "pub-legacy"))
        assert again.status_code == 200 and again.json()["publication"] == first.json()["publication"], again.text
        assert len(await _events(db, draft["id"])) == 1
        await as_.drain()
        assert sorted(as_.sent) == [(uid, draft["id"]) for uid in READERS]
    _scenario(check, email=True)


# ---------------- Part E: the repair packet on #1888 (comment 7519428258, 8 Dec 2026) ----------------
# One corrected successor of the frozen B12 integration (4fe9b1d0). Each finding has a test that fails before its
# correction, with its controls.

class _Clock(datetime):
    """``datetime`` as routes/horse_ledger reads it, with a clock the test sets: ``now`` is ``_Clock.at``."""
    at = None

    @classmethod
    def now(cls, tz=None):
        return cls.at if tz is None else cls.at.astimezone(tz)


def _just_before_midnight():
    """The last moment of yesterday (UTC), and a moment after the midnight that follows it."""
    from datetime import time as dt_time
    today = datetime.now(timezone.utc).date()
    eve = datetime.combine(today - timedelta(days=1), dt_time(23, 59, 59, 900000), tzinfo=timezone.utc)
    return eve, eve + timedelta(milliseconds=200)


UNDATED_CHANGE = {k: v for k, v in CARE_CHANGE.items() if k != "effective_date"}


def test_a_blank_effective_date_is_read_once_for_the_owners_copy_and_the_saved_change(monkeypatch):
    """The effective date (#1888, r4841719280): with none given, the change takes effect the day it is saved. The owner
    preview and the save start just before midnight (UTC), and the save passes midnight while its checks run. The day
    the owner's copy names and the day the history records come from one reading of the clock: the copy reviewed and
    published, and the change saved, all name the day the save started."""
    async def check(db, as_):
        from core import care_ledger_turnout
        from routes import horse_ledger
        await _everyone_on_the_horse(db, as_)
        eve, after = _just_before_midnight()
        monkeypatch.setattr(_Clock, "at", eve)
        monkeypatch.setattr(horse_ledger, "datetime", _Clock)
        shown = await _care_preview(as_, UNDATED_CHANGE)
        day = eve.date().isoformat()
        assert f" from {day}: " in shown["body"], shown["body"]
        real_gate, crossed = care_ledger_turnout.gate_save, []

        async def gate(*args, **kwargs):   # the save's checks run past midnight
            crossed.append(True)
            _Clock.at = after
            return await real_gate(*args, **kwargs)
        monkeypatch.setattr(care_ledger_turnout, "gate_save", gate)
        saved = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=_care_told(shown, UNDATED_CHANGE))
        assert crossed, "the save never passed midnight"
        assert saved.status_code == 200, saved.text
        update = await db.owner_updates.find_one({"id": saved.json()["owner_update_id"]}, {"_id": 0})
        [stored] = await db.care_plan_changes.find({}, {"_id": 0}).to_list(None)
        history = (await as_("mgr").get("/api/horse-ledger/h1/care-plan-changes")).json()["changes"]
        assert update["body"] == shown["body"]
        assert stored["effective_date"] == saved.json()["effective_date"] == history[0]["effective_date"] == day, stored
    _scenario(check, email=True, ledger=True)


def test_a_copy_previewed_before_midnight_and_saved_after_it_needs_a_fresh_preview(monkeypatch):
    """The control: the whole save comes after midnight. The day it is saved is not the day the copy named, so the save
    is refused for a fresh preview, and nothing is written or sent. The fresh preview names the new day."""
    async def check(db, as_):
        from routes import horse_ledger
        await _everyone_on_the_horse(db, as_)
        eve, after = _just_before_midnight()
        monkeypatch.setattr(_Clock, "at", eve)
        monkeypatch.setattr(horse_ledger, "datetime", _Clock)
        shown = await _care_preview(as_, UNDATED_CHANGE)
        _Clock.at = after
        refused = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=_care_told(shown, UNDATED_CHANGE))
        assert refused.status_code == 409 and "Review it again" in refused.text, refused.text
        assert await db.care_plan_changes.count_documents({}) == 0 and await db.owner_updates.count_documents({}) == 0
        await as_.drain()
        assert as_.sent == []
        assert f" from {after.date().isoformat()}: " in (await _care_preview(as_, UNDATED_CHANGE))["body"]
    _scenario(check, email=True, ledger=True)


async def _care_told_once(as_):
    """Tell the owner about CARE_CHANGE as previewed. Returns (the save's body, its answer)."""
    body = _care_told(await _care_preview(as_))
    return body, await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=body)


async def _history_links(as_):
    """The care-plan history as staff read it now: each change's id and the owner update it links."""
    out = await as_("mgr").get("/api/horse-ledger/h1/care-plan-changes")
    assert out.status_code == 200, out.text
    return [(row["id"], row.get("owner_update_id")) for row in out.json()["changes"]]


def _fails_once(monkeypatch, module, name, *, when=lambda *args, **kwargs: True, error=None):
    """``module.name`` fails the first call ``when`` accepts, with ``error`` (an HTTP 503 by default). Returns a list that
    holds an entry once it has failed."""
    from fastapi import HTTPException
    real, failed = getattr(module, name), []

    async def once(*args, **kwargs):
        if not failed and when(*args, **kwargs):
            failed.append(True)
            raise error or HTTPException(503, "The answer was lost.")
        return await real(*args, **kwargs)
    monkeypatch.setattr(module, name, once)
    return failed


async def _readers_without_choosing(db):
    """h1's owner, co-owner and lessee (READERS), and a lessee whose lease has ended, without anyone choosing an email."""
    await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
    await _lease(db, "les")
    await _ended_lease(db, "other_own")


def test_a_care_plan_retry_after_the_history_link_was_lost_restores_it_from_the_publication(monkeypatch):
    """Care-plan replay (#1888, r4841719299): the save published the owner update and queued its email, then failed to
    record the update on the change, and its answer was lost. The identical save sent again answers with the change and
    its update, and restores that link on the change itself: a fresh read of the history shows the owner was told. One
    change, one publication, one delivery event, and each reader is sent it once."""
    async def check(db, as_):
        from core import care_editor_commands
        await _everyone_on_the_horse(db, as_)
        failed = _fails_once(monkeypatch, care_editor_commands, "update_one",
                             when=lambda _db, collection, *args, **kwargs: collection == "care_plan_changes")
        body, first = await _care_told_once(as_)
        assert failed and first.status_code == 503, first.text
        [update] = await db.owner_updates.find({}, {"_id": 0}).to_list(None)
        [change] = await db.care_plan_changes.find({}, {"_id": 0}).to_list(None)
        assert not change.get("owner_update_id"), change   # the link was lost
        again = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=body)
        assert again.status_code == 200, again.text
        assert again.json()["id"] == change["id"] and again.json()["owner_update_id"] == update["id"], again.text
        assert await _history_links(as_) == [(change["id"], update["id"])]
        assert await db.care_plan_changes.count_documents({}) == 1 and await db.owner_updates.count_documents({}) == 1
        assert len(await _events(db, update["id"])) == 1
        await as_.drain()
        assert sorted(as_.sent) == [(uid, update["id"]) for uid in READERS]
    _scenario(check, email=True, ledger=True)


def test_a_care_plan_retry_after_the_email_failed_to_queue_queues_it_once(monkeypatch):
    """Care-plan replay (#1888, r4841719299): the save published the owner update, but its email event was never queued
    (the emit failed, and the save does not wait on it), so a reader who chose an email for each update would get none.
    The identical save sent again queues it, once, from the update as published, and repeats nothing else; a third
    identical save adds nothing."""
    async def check(db, as_):
        from core import owner_update_email as oue
        await _everyone_on_the_horse(db, as_)
        failed = _fails_once(monkeypatch, oue, "emit_care_update", error=RuntimeError("The queue is unavailable."))
        body, first = await _care_told_once(as_)
        assert failed and first.status_code == 200, first.text
        update_id = first.json()["owner_update_id"]
        assert await _events(db, update_id) == []
        for _attempt in range(2):
            again = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=body)
            assert again.status_code == 200, again.text
            assert again.json()["id"] == first.json()["id"] and again.json()["owner_update_id"] == update_id
        assert len(await _events(db, update_id)) == 1
        assert await db.care_plan_changes.count_documents({}) == 1 and await db.owner_updates.count_documents({}) == 1
        assert await _history_links(as_) == [(first.json()["id"], update_id)]
        await as_.drain()
        assert sorted(as_.sent) == [(uid, update_id) for uid in READERS]
    _scenario(check, email=True, ledger=True)


@pytest.mark.parametrize("now", ["archived", "no_reader_now", "email_off"])
def test_a_care_plan_retry_queues_nothing_for_an_update_no_one_may_be_emailed(monkeypatch, now):
    """The controls: the email never queued, and since then the update was archived, or no one it was published to reads
    the horse now; or owner-update email is off. The identical save sent again answers with the change and its update,
    and queues and sends nothing."""
    async def check(db, as_):
        from core import owner_update_email as oue
        await _readers_without_choosing(db)
        if now != "email_off":
            for uid in READERS:
                await _choose(as_, uid)
        _fails_once(monkeypatch, oue, "emit_care_update", error=RuntimeError("The queue is unavailable."))
        failing, calls = oue.emit_care_update, []

        async def counted(*args, **kwargs):   # r4866141590: every call to the emitter, the first save's included
            calls.append(True)
            return await failing(*args, **kwargs)
        monkeypatch.setattr(oue, "emit_care_update", counted)
        body, first = await _care_told_once(as_)
        assert first.status_code == 200, first.text
        assert len(calls) == (0 if now == "email_off" else 1), calls
        update_id = first.json()["owner_update_id"]
        if now == "archived":
            archived = await as_("mgr").post(f"/api/owner-updates/{update_id}/archive")
            assert archived.status_code == 200, archived.text
        elif now == "no_reader_now":
            await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "other_own", "secondary_owner_ids": []},
                                                      "$pull": {"lessee_user_ids": "les"}})
            await db.horse_access_grants.update_one({"id": "lease-les"}, {"$set": {"status": "revoked", "revoked_at": _ago()}})
        again = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=body)
        assert again.status_code == 200, again.text
        assert again.json()["id"] == first.json()["id"] and again.json()["owner_update_id"] == update_id
        if now == "archived":   # no one reads it now: the answer names no one (the review of this successor, finding 1)
            assert "owner_readers" not in again.json() and again.json()["owner_told"] is True, again.text
        if now == "email_off":
            assert calls == [], calls   # the replay never asks the emitter either
        await as_.drain()
        assert await _events(db, update_id) == [] and as_.sent == []
        assert await db.care_plan_changes.count_documents({}) == 1 and await db.owner_updates.count_documents({}) == 1
    _scenario(check, email=now != "email_off", ledger=True)


@pytest.mark.parametrize("verb", ["publish", "approve"])
def test_an_identical_retry_after_the_update_was_archived_answers_with_the_publication_as_it_was(verb):
    """Replay after archive (#1888, r4841719311): an update published, then archived. The identical retry still finds
    its receipt, and answers with the publication as the first answer gave it (published), not the archived update it is
    now. Nothing changes: the update stays archived, and nothing is queued or sent again. The control: the same retry
    from someone no longer allowed to publish (removed from the horse by its owner) is refused, without the receipt."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        draft = await (_draft(as_, author="mgr") if verb == "publish" else _submitted(as_, author="mgr"))
        shown = await _preview(as_, "tr_own", draft["id"])
        url = f"/api/owner-updates/{draft['id']}/{verb}"
        first = await as_("tr_own").post(url, json=_reviewed(shown, "pub-archived"))
        assert first.status_code == 200 and first.json()["status"] == "published", first.text
        await as_.drain()
        archived = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/archive")
        assert archived.status_code == 200 and archived.json()["status"] == "archived", archived.text
        again = await as_("tr_own").post(url, json=_reviewed(shown, "pub-archived"))
        assert again.status_code == 200, again.text
        # The publication as the first answer gave it, except who can read it now (#1888 item 3): archived, no one,
        # so the retry names no one rather than the first answer's readers.
        assert "audience" in first.json() and "audience" not in again.json(), again.text
        assert again.json() == {k: v for k, v in first.json().items() if k != "audience"}
        stored = await db.owner_updates.find_one({"id": draft["id"]}, {"_id": 0})
        assert stored["status"] == "archived" and stored["archived_by"] == "mgr", stored
        assert stored["publication"] == first.json()["publication"]
        await db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["tr_own"]}})
        refused = await as_("tr_own").post(url, json=_reviewed(shown, "pub-archived"))
        assert refused.status_code == 404 and "publication" not in refused.text, refused.text
        assert len(await _events(db, draft["id"])) == 1
        await as_.drain()
        assert sorted(as_.sent) == [(uid, draft["id"]) for uid in READERS]
    _scenario(check, email=True)


@pytest.mark.parametrize("verb", ["publish", "approve"])
def test_a_racing_retry_that_finds_the_update_archived_since_answers_with_the_publication_as_it_was(monkeypatch, verb):
    """The other replay branch: a retry that raced the first request and lost finds the publication it asked for
    written, and the update archived since (made deterministic: the first request's publication commits, the update is
    archived, and only then is this request's own write refused as changed). It answers with the publication as it was
    made, not the archived update; the update stays archived, and nothing is queued or sent."""
    async def check(db, as_):
        from fastapi import HTTPException
        from core import owner_update_publication as publication
        from routes import owner_updates
        await _everyone_on_the_horse(db, as_)
        draft = await (_draft(as_, author="mgr") if verb == "publish" else _submitted(as_, author="mgr"))
        shown = await _preview(as_, "tr_own", draft["id"])
        real, raced = publication.commit_as_publisher, []

        async def first_then_archived(db_, user, horse_id, write, **kwargs):
            if raced:
                return await real(db_, user, horse_id, write, **kwargs)
            await real(db_, user, horse_id, write, **kwargs)   # the first request's publication
            await db_.owner_updates.update_one({"id": draft["id"]}, {"$set": {
                "status": "archived", "archived_at": _ago(), "archived_by": "mgr", "updated_at": _ago()}})
            raced.append(True)
            raise HTTPException(409, owner_updates._CHANGED)   # this request's own write, refused as changed
        monkeypatch.setattr(publication, "commit_as_publisher", first_then_archived)
        out = await as_("tr_own").post(f"/api/owner-updates/{draft['id']}/{verb}", json=_reviewed(shown, "pub-raced"))
        assert raced and out.status_code == 200, out.text
        stored = await db.owner_updates.find_one({"id": draft["id"]}, {"_id": 0})
        assert stored["status"] == "archived", stored
        assert out.json() == {**stored, "status": "published", "archived_at": None, "archived_by": None,
                              "updated_at": stored["publication"]["published_at"]}
        await as_.drain()
        assert await _events(db, draft["id"]) == [] and as_.sent == []
    _scenario(check, email=True)


_AUDIENCE_CHANGES = {
    "co_owner_added": ["les", "own", "own2", "own3"], "co_owner_removed": ["les", "own"],
    "lease_began": ["les", "own", "own2", "own3"], "lease_ended": ["own", "own2"]}


async def _change_the_readers(db, change):
    if change == "co_owner_added":
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2", "own3"]}})
    elif change == "co_owner_removed":
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": []}})
    elif change == "lease_began":
        await _lease(db, "own3")
    else:
        await db.horse_access_grants.update_one({"id": "lease-les"}, {"$set": {"status": "revoked", "revoked_at": _ago()}})
        await db.horses.update_one({"id": "h1"}, {"$pull": {"lessee_user_ids": "les"}})


@pytest.mark.parametrize("change", sorted(_AUDIENCE_CHANGES))
@pytest.mark.parametrize("path", ["publish", "approve", "care_plan"])
def test_readers_changed_after_the_preview_are_refused_and_a_fresh_preview_binds_the_new_ones(path, change):
    """Transfer ordering (#1888, r4841719328), the other reviewed-audience changes: after the preview and before the
    publication the horse's readers change (a co-owner added or removed, a lease begun or ended). Publishing, approving
    and the care-plan save each refuse it for a fresh review, and nothing is published or sent. The control: a fresh
    preview shows the new readers, and the publication binds exactly them, each sent it once."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        await _choose(as_, "own3")
        expected = _AUDIENCE_CHANGES[change]
        if path == "care_plan":
            shown = await _care_preview(as_)
            await _change_the_readers(db, change)
            refused = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=_care_told(shown))
            assert refused.status_code == 409, refused.text
            assert await db.care_plan_changes.count_documents({}) == 0 and await db.owner_updates.count_documents({}) == 0
            fresh = await _care_preview(as_)
            assert fresh["audience_user_ids"] == expected, fresh
            done = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=_care_told(fresh))
            assert done.status_code == 200, done.text
            update_id = done.json()["owner_update_id"]
        else:
            draft = await (_draft(as_) if path == "publish" else _submitted(as_))
            shown = await _preview(as_, "mgr", draft["id"])
            await _change_the_readers(db, change)
            refused = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/{path}", json=_reviewed(shown))
            assert refused.status_code == 409, refused.text
            await _nothing_published(db, as_, draft["id"], "draft" if path == "publish" else "pending_review")
            fresh = await _preview(as_, "mgr", draft["id"])
            assert fresh["audience_user_ids"] == expected, fresh
            done = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/{path}", json=_reviewed(fresh))
            assert done.status_code == 200, done.text
            update_id = draft["id"]
        stored = await db.owner_updates.find_one({"id": update_id}, {"_id": 0})
        assert stored["audience_user_ids"] == stored["publication"]["audience_shown"] == expected, stored
        await as_.drain()
        assert sorted(as_.sent) == [(uid, update_id) for uid in expected]
    _scenario(check, email=True, ledger=path == "care_plan")


@pytest.mark.parametrize("path", ["publish", "approve", "care_plan"])
def test_a_co_owner_added_while_the_publication_commits_is_not_among_its_readers(monkeypatch, path):
    """Transfer ordering, as decided (#1700, 7506103286, item 3): a co-owner added after the readers were read, while
    the publication commits, is no reader. The receipt and the update name exactly the readers the preview showed, and
    the co-owner neither reads it nor is sent it."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        await _choose(as_, "own3")

        async def add(db_):
            await db_.horses.update_one({"id": "h1"}, {"$addToSet": {"secondary_owner_ids": "own3"}})
        armed = []
        out, update_id, _unpublished = await _publish_on(as_, path, "mgr", lambda: armed.append(
            _inside_the_commit(monkeypatch, add)))
        assert len(armed[0]) == 1, "the window was never entered"
        assert out.status_code == 200, out.text
        await _told_as_shown(db, as_, update_id)
        assert await _single(as_, "own3", update_id) == 404
        assert update_id not in await _listed(as_, "own3")
    _scenario(check, email=True, ledger=path == "care_plan")


async def _owner_record(db, rid="rec_own2", *, linked="own2", barn=BARN):
    """An owner record (FF-07-R001) of ``barn``, linked to ``linked``'s account (core/owner_record_links: the link is the
    record's ``linked_user_id``), or to no one."""
    await db.owners.insert_one({"id": rid, "barn_id": barn, "full_name": "Record Owner",
                                **({"linked_user_id": linked} if linked else {})})


async def _co_owned_through_a_record(db, as_, **record):
    """h1's owner is ``own``, its co-owner the owner record ``rec_own2``, and ``les`` leases it. Each chose an email for
    each update, as did own2."""
    await _owner_record(db, **record)
    await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["rec_own2"]}})
    await _lease(db, "les")
    for uid in READERS:
        await _choose(as_, uid)


@pytest.mark.parametrize("path", ["publish", "approve", "care_plan"])
def test_an_adult_linked_to_an_owner_record_the_horse_names_reads_and_is_sent_the_update(path):
    """Owner-record recipients (#1888, r4841719349), a current linked adult: h1's co-owner is an owner record of its
    barn, linked to own2's account. The preview and the receipt name own2, never the record's id. own2 reads the update
    in the list and alone (the owner's copy, no receipt), and is sent it once through the test delivery adapter, as are
    the owner and the lessee."""
    async def check(db, as_):
        await _co_owned_through_a_record(db, as_)
        out, update_id, _unpublished = await _publish_on(as_, path, "mgr", lambda: None)
        assert out.status_code == 200, out.text
        stored = await db.owner_updates.find_one({"id": update_id}, {"_id": 0})
        assert stored["audience_user_ids"] == READERS == stored["publication"]["audience_shown"], stored
        for uid in READERS:
            assert update_id in await _listed(as_, uid), uid
            single = await as_(uid).get(f"/api/owner-updates/{update_id}")
            assert single.status_code == 200 and "publication" not in single.json(), (uid, single.text)
        assert await _email_audience(db, update_id) == READERS
        await as_.drain()
        assert sorted(as_.sent) == [(uid, update_id) for uid in READERS]
    _scenario(check, email=True, ledger=path == "care_plan")


def test_an_account_unlinked_from_the_owner_record_reads_and_is_sent_nothing_more():
    """Current authority: the link is undone after publication (core/owner_record_links.unlink). own2 no longer reads
    the update, in the list or alone, and is not sent it; the owner and the lessee are. A preview now names neither own2
    nor the record."""
    async def check(db, as_):
        await _co_owned_through_a_record(db, as_)
        published = await _published(as_)
        await db.owners.update_one({"id": "rec_own2"}, {"$unset": {"linked_user_id": ""}})
        assert published["id"] not in await _listed(as_, "own2")
        assert await _single(as_, "own2", published["id"]) == 404
        assert await _email_audience(db, published["id"]) == ["les", "own"]
        await as_.drain()
        assert sorted(as_.sent) == [(uid, published["id"]) for uid in ("les", "own")]
        draft = await _draft(as_, body="A later walk.")
        assert (await _preview(as_, "mgr", draft["id"]))["audience_user_ids"] == ["les", "own"]
    _scenario(check, email=True)


def test_an_account_linked_to_the_owner_record_later_reads_only_what_was_published_since():
    """Publication-time evidence: no account is linked to the record when the first update is published, so it reaches
    no one through the record, and its receipt names no record. Linked afterwards, own2 reads, and is sent, only the
    update published after the link."""
    async def check(db, as_):
        await _co_owned_through_a_record(db, as_, linked=None)
        earlier = await _published(as_)
        assert earlier["audience_user_ids"] == ["les", "own"], earlier
        await db.owners.update_one({"id": "rec_own2"}, {"$set": {"linked_user_id": "own2"}})
        later = await _published(as_, body="A later walk.")
        assert later["audience_user_ids"] == READERS, later
        assert await _listed(as_, "own2") == [later["id"]]
        assert await _single(as_, "own2", earlier["id"]) == 404
        assert await _single(as_, "own2", later["id"]) == 200
        await as_.drain()
        assert sorted(as_.sent) == sorted([(uid, earlier["id"]) for uid in ("les", "own")]
                                          + [(uid, later["id"]) for uid in READERS])
    _scenario(check, email=True)


def test_an_owner_record_of_another_barn_names_no_reader():
    """Another barn: the horse names an owner record that belongs to another barn, linked to own2. It is not this barn's
    owner record, so no one reads through it: the preview and the receipt name neither own2 nor the record, and own2
    reads nothing and is sent nothing."""
    async def check(db, as_):
        await _co_owned_through_a_record(db, as_, barn="barn-other")
        published = await _published(as_)
        assert published["audience_user_ids"] == ["les", "own"], published
        assert published["id"] not in await _listed(as_, "own2")
        assert await _single(as_, "own2", published["id"]) == 404
        assert await _email_audience(db, published["id"]) == ["les", "own"]
        await as_.drain()
        assert sorted(as_.sent) == [(uid, published["id"]) for uid in ("les", "own")]
    _scenario(check, email=True)


@pytest.mark.parametrize("verb", ["publish", "approve"])
def test_the_barn_owner_writes_reviews_publishes_and_archives_an_update_as_management_does(verb):
    """Barn Owner (#1700, 7506103286, item 2; carried on #1888): in their active barn the barn's owner is barn
    management. They write and edit a draft, submit it, send it back and approve it, or publish it, exactly as
    reviewed, and archive it; they read the staff list and the update with its receipt. The readers are told as shown."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        made = await as_("bo").post("/api/owner-updates", json={"horse_id": "h1", "body": "A draft by the barn owner."})
        assert made.status_code == 200, made.text
        update_id = made.json()["id"]
        edited = await as_("bo").patch(f"/api/owner-updates/{update_id}", json={"body": WALK})
        assert edited.status_code == 200, edited.text
        if verb == "approve":
            for step in ("submit", "request-changes", "submit"):
                body = {"review_note": "Say how long the walk was."} if step == "request-changes" else None
                moved = await as_("bo").post(f"/api/owner-updates/{update_id}/{step}", json=body)
                assert moved.status_code == 200, (step, moved.text)
            out = await _approve(as_, "bo", update_id)
        else:
            out = await _publish(as_, "bo", update_id)
        assert out.status_code == 200, out.text
        await _told_as_shown(db, as_, update_id, publisher="bo")
        staff = await as_("bo").get(f"/api/owner-updates/{update_id}")
        assert staff.status_code == 200 and staff.json()["publication"]["published_by"] == "bo", staff.text
        assert update_id in [row["id"] for row in (await as_("bo").get("/api/owner-updates")).json()]
        archived = await as_("bo").post(f"/api/owner-updates/{update_id}/archive")
        assert archived.status_code == 200 and archived.json()["status"] == "archived", archived.text
    _scenario(check, email=True)


@pytest.mark.parametrize("who, refusal", [("barn_owner_elsewhere", 404), ("barn_owner_removed", 404),
                                          ("groom", 403), ("own", 403)])
def test_the_barn_owner_reaches_no_other_barn_no_horse_they_were_removed_from_and_no_other_role_gains(monkeypatch, who,
                                                                                                       refusal):
    """The refusals: the owner of another barn (the horse's own 404), the barn owner removed from the horse by its owner
    (FD-27: the horse's own 404), and roles that are not barn management (a groom, a horse owner: 403). Each is refused
    writing, previewing, publishing, approving, sending back and archiving the horse's updates, and nothing is
    published or sent but what barn management published."""
    monkeypatch.setitem(PEOPLE, "barn_owner_elsewhere", {"role": "barn_owner", "barn_id": "barn-other"})
    monkeypatch.setitem(PEOPLE, "groom", {"role": "groom"})

    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        actor = "bo" if who == "barn_owner_removed" else who
        if who == "barn_owner_removed":
            await db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["bo"]}})
        draft = await _draft(as_, author="mgr")
        pending = await _submitted(as_, author="mgr", body="A second walk.")
        live = await _published(as_, body="A third walk.")
        shown, waiting = await _preview(as_, "mgr", draft["id"]), await _preview(as_, "mgr", pending["id"])
        attempts = {
            "create": await as_(actor).post("/api/owner-updates", json={"horse_id": "h1", "body": WALK}),
            "preview": await as_(actor).get(f"/api/owner-updates/{draft['id']}/publication-preview"),
            "publish": await as_(actor).post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown)),
            "approve": await as_(actor).post(f"/api/owner-updates/{pending['id']}/approve", json=_reviewed(waiting)),
            "send_back": await as_(actor).post(f"/api/owner-updates/{pending['id']}/request-changes",
                                               json={"review_note": "No."}),
            "archive": await as_(actor).post(f"/api/owner-updates/{live['id']}/archive"),
        }
        assert {k: a.status_code for k, a in attempts.items()} == {k: refusal for k in attempts}, \
            {k: (a.status_code, a.text[:160]) for k, a in attempts.items()}
        assert [(await db.owner_updates.find_one({"id": u["id"]}))["status"] for u in (draft, pending, live)] == \
            ["draft", "pending_review", "published"]
        assert await db.owner_updates.count_documents({}) == 3
        await as_.drain()
        assert sorted(as_.sent) == [(uid, live["id"]) for uid in READERS]
    _scenario(check, email=True)


def test_the_barn_owner_still_does_not_tell_the_owner_from_a_care_plan_save():
    """The care-plan role contract is unchanged (#1700, 7506103286, item 2): telling the owner from a care-plan save is
    for barn managers and admins (TELL_THE_OWNER_ROLES), and the barn owner may not change the care plan. They are
    refused the owner preview and a save that tells the owner, and nothing is written, published or sent."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        preview = await as_("bo").post("/api/horse-ledger/h1/care-plan-changes/owner-preview", json=CARE_CHANGE)
        assert preview.status_code == 403, preview.text
        shown = await _care_preview(as_)   # the manager's preview; then the barn owner sends it
        told = await as_("bo").post("/api/horse-ledger/h1/care-plan-changes", json=_care_told(shown))
        assert told.status_code == 403, told.text
        assert await db.care_plan_changes.count_documents({}) == 0 and await db.owner_updates.count_documents({}) == 0
        await as_.drain()
        assert as_.sent == []
    _scenario(check, email=True, ledger=True)


# ---------------- Replay authority on the same frozen revision (#1888, the packet's added section) ----------------
# "Both the early same-request return and the return after a competing write can call the email helper and return a
# staff document. Before either side effect or disclosure, verify the current principal, effective barn membership and
# role, applicable delegation, horse scope and capability for the original action. Verify an authorized retry recovers
# the original receipt and audience. After loss of the applicable authority, the retry must withhold the staff result
# and leave event and delivery counts unchanged."
#
# The harness signs each request in with the person as ``_person`` gives them, whatever their account says since: so a
# loss written before the retry lands after the request's own checks (the route dependency, ``require`` and
# ``_require_publisher``), as a loss between those checks and the answer does in the app. Only a fresh read of the
# publisher, as the commit reads them, sees it.

_HERE_BY_MEMBERSHIP = {"barn_id": BARN, "home_barn_id": "barn-other", "active_membership_id": "am-mgr_b",
                       "workspace": "barn"}


async def _lose_authority(db, loss, publisher):
    if loss == "demoted":
        await _demote(db, publisher)
    elif loss == "withdrawn":
        await _withdraw(db, publisher)
    elif loss in ("account_suspended", "role_suspended"):
        await db.users.update_one({"id": publisher}, {"$set": {f"{loss.split('_')[0]}_status": "suspended"}})
    elif loss == "membership_ended":
        await db.account_memberships.update_one({"id": "am-mgr_b"}, {"$set": {
            "membership_status": "ended", "ended_at": _ago(), "ended_reason": "staff_membership_ended"}})
    else:
        raise AssertionError(loss)


_REPLAY_LOSSES = ["demoted", "withdrawn", "account_suspended", "role_suspended", "membership_ended"]


async def _replayable(db, as_, verb, loss):
    """Everyone on h1 chose an email for each update; the publisher (a manager of this barn, or one working here by a
    membership when that is what ends) previews the update. Returns (publisher, their request context, the update's
    url, the reviewed body)."""
    await _everyone_on_the_horse(db, as_)
    publisher, here = "mgr", {}
    if loss == "membership_ended":
        publisher, here = "mgr_b", dict(_HERE_BY_MEMBERSHIP)
        await _guest_manager(db)
    draft = await (_draft(as_) if verb == "publish" else _submitted(as_))
    shown = await as_(publisher, **here).get(f"/api/owner-updates/{draft['id']}/publication-preview")
    assert shown.status_code == 200, shown.text
    return publisher, here, draft["id"], f"/api/owner-updates/{draft['id']}/{verb}", shown.json()


async def _withheld(db, as_, refused, verb, loss, update_id, receipt):
    """Refused as any publication by them is now, with no staff result; the publication stands as it was, and nothing
    is queued or delivered."""
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == (DEMOTED[verb] if loss == "demoted" else NOT_A_MEMBER), refused.text
    for private in ("publication", "request_key", "audience_user_ids", "body_sha256", WALK):
        assert private not in refused.text, (private, refused.text)
    stored = await db.owner_updates.find_one({"id": update_id}, {"_id": 0})
    assert stored["status"] == "published" and stored["publication"] == receipt, stored
    await as_.drain()
    assert await _events(db, update_id) == [] and as_.sent == []


@pytest.mark.parametrize("loss, window", [(None, None), *[(loss, window) for loss in _REPLAY_LOSSES
                                                             for window in ("before_the_retry", "inside_the_recovery")]])
@pytest.mark.parametrize("verb", ["publish", "approve"])
def test_an_identical_retry_recovers_the_receipt_only_while_its_publisher_still_may(monkeypatch, verb, loss, window):
    """The early same-request return. The first request published (or approved) the update, but its email event failed
    to queue, so the identical retry is what would queue it. The publisher then loses their authority: their role here
    changes to one that does not publish (a groom), the barn ends their staff membership, suspends their account or
    their role, or ends the membership by which they work here. Written before the retry, or inside the retry's own
    reading of who they are now. The retry is refused as any publication by them is now: no receipt, no staff document,
    nothing queued or delivered. The control: authority unchanged, the retry answers with the original receipt and
    audience, and queues the event once."""
    async def check(db, as_):
        from core import owner_update_email as oue
        publisher, here, update_id, url, shown = await _replayable(db, as_, verb, loss)
        failed = _fails_once(monkeypatch, oue, "emit_care_update", error=RuntimeError("the email event was not queued"))
        first = await as_(publisher, **here).post(url, json=_reviewed(shown, "pub-replay-01"))
        assert failed and first.status_code == 200, first.text
        receipt = first.json()["publication"]
        assert receipt["audience_user_ids"] == READERS and await _events(db, update_id) == []
        armed = None
        if loss is not None and window == "before_the_retry":
            await _lose_authority(db, loss, publisher)
        elif loss is not None:
            armed = _inside_the_commit(monkeypatch, lambda db_: _lose_authority(db_, loss, publisher))
        again = await as_(publisher, **here).post(url, json=_reviewed(shown, "pub-replay-01"))
        if loss is None:
            assert again.status_code == 200, again.text
            assert again.json()["publication"] == receipt and again.json()["audience_user_ids"] == READERS, again.text
            assert len(await _events(db, update_id)) == 1
            await as_.drain()
            assert sorted(as_.sent) == [(uid, update_id) for uid in READERS]
            return
        await _withheld(db, as_, again, verb, loss, update_id, receipt)
        assert armed is None or len(armed) == 1, "the window was never entered"
    _scenario(check, email=True)


@pytest.mark.parametrize("loss", [None, *_REPLAY_LOSSES])
@pytest.mark.parametrize("verb", ["publish", "approve"])
def test_a_racing_retry_answers_with_the_publication_written_only_while_its_publisher_still_may(monkeypatch, verb,
                                                                                                   loss):
    """The return after a competing write: the retry raced the first request and lost (made deterministic: the first
    request's publication commits under this same request, the publisher then loses their authority as above, and only
    then is this request's own write refused as changed). The publication it asked for is written, but the retry
    answers with it, and queues its email, only while the publisher still may publish it now. The control: authority
    unchanged, it answers with that publication's receipt and audience and queues the event once."""
    async def check(db, as_):
        from fastapi import HTTPException
        from core import owner_update_publication as publication
        from routes import owner_updates
        publisher, here, update_id, url, shown = await _replayable(db, as_, verb, loss)
        real, raced = publication.commit_as_publisher, []

        async def first_then_lost(db_, user, horse_id, write, **kwargs):
            if raced:
                return await real(db_, user, horse_id, write, **kwargs)
            await real(db_, user, horse_id, write, **kwargs)   # the first request's publication
            raced.append(True)
            if loss is not None:
                await _lose_authority(db_, loss, publisher)
            raise HTTPException(409, owner_updates._CHANGED)   # this request's own write, refused as changed
        monkeypatch.setattr(publication, "commit_as_publisher", first_then_lost)
        out = await as_(publisher, **here).post(url, json=_reviewed(shown, "pub-raced-02"))
        assert raced, "the race was never run"
        stored = await db.owner_updates.find_one({"id": update_id}, {"_id": 0})
        assert stored["status"] == "published" and stored["publication"]["audience_user_ids"] == READERS, stored
        if loss is None:
            assert out.status_code == 200, out.text
            assert out.json()["publication"] == stored["publication"], out.text
            assert out.json()["audience_user_ids"] == READERS
            assert len(await _events(db, update_id)) == 1
            await as_.drain()
            assert sorted(as_.sent) == [(uid, update_id) for uid in READERS]
            return
        await _withheld(db, as_, out, verb, loss, update_id, stored["publication"])
    _scenario(check, email=True)


@pytest.mark.parametrize("window", [None, "before_the_check", "inside_the_check"])
def test_the_replay_check_reads_a_delegation_as_the_commit_does(monkeypatch, window):
    """The applicable delegation, for the replay check on its own (core/owner_update_publication.confirm_publisher, as
    the replay branches call it with the original action's capability): a groom holds the publishing capability only by
    a delegation from barn management. Revoked before the check, or inside it after it was read: refused with the
    capability's own 403, and nothing written. The control: the delegation stands and the check passes. (No one the
    horse's rule lets publish needs a delegation for it; see the first delegation test.)"""
    monkeypatch.setitem(PEOPLE, "dlg", {"role": "groom"})

    async def check(db, as_):
        from fastapi import HTTPException
        from core import owner_update_publication as publication
        await _delegated_by(db, "mgr")

        async def confirm():
            return await publication.confirm_publisher(db, _person("dlg"), "h1", capability="owner_update:publish")

        async def revoke(db_):
            await db_.delegations.update_one({"id": "dlg-dlg"}, {"$set": {"status": "revoked", "revoked_at": _ago()}})
        horse_before = await db.horses.find_one({"id": "h1"}, {"_id": 0})
        if window is None:
            await confirm()
        else:
            armed = _inside_the_commit(monkeypatch, revoke) if window == "inside_the_check" else None
            if armed is None:
                await revoke(db)
            with pytest.raises(HTTPException) as refused:
                await confirm()
            assert refused.value.status_code == 403 and refused.value.detail == DEMOTED["publish"], refused.value.detail
            assert armed is None or len(armed) == 1, "the window was never entered"
        _horse_unchanged(horse_before, await db.horses.find_one({"id": "h1"}, {"_id": 0}))
        assert await db.delegations.count_documents({"_owner_update_publication_hold": {"$exists": True}}) == 0
    _scenario(check)


@pytest.mark.parametrize("link", ["linked", "unlinked_since", "linked_later", "another_barn"])
def test_the_daily_digest_reads_an_owner_record_as_its_linked_adult_as_each_email_does(link):
    """Owner-record recipients, digest eligibility (#1888, the packet's added section): own2 reads h1's updates through
    the owner record linked to their account, and chose the daily digest instead of an email for each update. Their
    digest carries the update exactly when their individual eligibility does: linked when it was published and still
    now; not once the link is undone; only what was published after a link made later; and never through a record of
    another barn. The owner's own digest is the control."""
    async def check(db, as_):
        await _owner_record(db, linked=None if link == "linked_later" else "own2",
                            barn="barn-other" if link == "another_barn" else BARN)
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["rec_own2"]}})
        for uid in ("own", "own2"):
            await _choose(as_, uid, "daily")
        earlier = await _published(as_)
        if link == "unlinked_since":
            await db.owners.update_one({"id": "rec_own2"}, {"$unset": {"linked_user_id": ""}})
        elif link == "linked_later":
            await db.owners.update_one({"id": "rec_own2"}, {"$set": {"linked_user_id": "own2"}})
        later = await _published(as_, body="Mercury had his feet trimmed.")
        expected = {"linked": [earlier["id"], later["id"]], "unlinked_since": [], "linked_later": [later["id"]],
                    "another_barn": []}[link]
        assert await _digest(db, "own2") == expected
        emailed = [uid for uid in (earlier["id"], later["id"]) if "own2" in await _email_audience(db, uid)]
        assert sorted(emailed) == sorted(expected)   # the same updates as each email reaches them
        assert await _digest(db, "own") == [earlier["id"], later["id"]]
    _scenario(check, email=True)


@pytest.mark.parametrize("loss", [None, "demoted", "withdrawn", "account_suspended"])
def test_an_identical_care_plan_retry_answers_with_the_told_change_only_while_its_manager_still_may(monkeypatch, loss):
    """The same rule on the care-plan save's own replay, which (#1888, r4841719299) now restores the update's link and
    queues its email when the first save's never was: the manager told the owner, the email event failed to queue, and
    the manager then loses the authority to tell the owner (a groom now, their staff membership ended, or their account
    suspended). The identical save is refused as telling the owner is refused to them now: no change, no update id,
    nothing queued or sent. The control: authority unchanged, it answers with the change and its update and queues the
    event once."""
    async def check(db, as_):
        from core import owner_update_email as oue
        await _everyone_on_the_horse(db, as_)
        failed = _fails_once(monkeypatch, oue, "emit_care_update", error=RuntimeError("The queue is unavailable."))
        body, first = await _care_told_once(as_)
        assert failed and first.status_code == 200, first.text
        change_id, update_id = first.json()["id"], first.json()["owner_update_id"]
        if loss is not None:
            await _lose_authority(db, loss, "mgr")
        again = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json=body)
        if loss is None:
            assert again.status_code == 200, again.text
            assert again.json()["id"] == change_id and again.json()["owner_update_id"] == update_id, again.text
            assert len(await _events(db, update_id)) == 1
            await as_.drain()
            assert sorted(as_.sent) == [(uid, update_id) for uid in READERS]
            return
        assert again.status_code == 403, again.text
        assert again.json()["detail"] == (DEMOTED["care_plan"] if loss == "demoted" else NOT_A_MEMBER), again.text
        for private in (change_id, update_id, "owner_update_id", PRIVATE_CARE_NOTE):
            assert private not in again.text, (private, again.text)
        assert await db.care_plan_changes.count_documents({}) == 1 and await db.owner_updates.count_documents({}) == 1
        await as_.drain()
        assert await _events(db, update_id) == [] and as_.sent == []
    _scenario(check, email=True, ledger=True)


# ---------------- The consolidated B12 corrections on a4f1cd79 (#1888, comment 7522535876), item 4 ----------------
# "Reconcile current eligibility in preview, publication receipt, exact detail, list and email. Use exact-subject
# authority where possible or finish pagination before applying response limits. Verify matches beyond 200 reverse links
# and beyond 500 horses, current active/inactive linked principals, qualifying ward, revoked link, direct and unrelated
# controls. Keep current authority distinct from evidence of entitlement at publication."

REVERSE_LINKS, HORSES = 250, 550   # past the 200 owner records and the 500 horses one reverse read used to stop at


async def _beyond_the_limits(db, beyond):
    """own2 reads the update's horse only past one of the old limits, the matching row written after every other:
    ``reverse_links``: own2 is linked to 250 owner records of the barn, and h1's co-owner is the last of them;
    ``horses_owned``: own2 owns 550 other horses of the barn, and then h3; ``horses_through_a_record``: an owner record
    linked to own2 owns 550 other horses, and then h3. Returns the horse the update is about."""
    if beyond == "reverse_links":
        await db.owners.insert_many([{"id": f"rec_{i:03d}", "barn_id": BARN, "full_name": f"Record {i}",
                                      "linked_user_id": "own2"} for i in range(REVERSE_LINKS)])
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": [f"rec_{REVERSE_LINKS - 1:03d}"]}})
        return "h1"
    owner = "own2" if beyond == "horses_owned" else "rec_own2"
    if owner == "rec_own2":
        await _owner_record(db)
    await db.horses.insert_many([{"id": f"hf_{i:03d}", "barn_id": BARN, "name": f"Filler {i}", "owner_id": owner}
                                 for i in range(HORSES)])
    await db.horses.insert_one({"id": "h3", "barn_id": BARN, "name": "Vega", "owner_id": owner, "trainer_id": "tr_own"})
    return "h3"


@pytest.mark.parametrize("beyond", ["reverse_links", "horses_owned", "horses_through_a_record"])
def test_a_linked_owner_past_the_old_query_limits_reads_and_is_told_of_the_update(beyond):
    """Item 4: own2 reads the update's horse only past one of the old limits. The preview and the receipt name own2 (the
    horse's own owners, read for that horse); own2 reads it in the list and alone, and is in its email audience and their
    daily digest, as those read every link and horse before any response limit. The controls: the horse's direct owner
    (h1's own) reads it where they own it, and another horse's owner (other_own) reads nothing and is told nothing."""
    async def check(db, as_):
        horse = await _beyond_the_limits(db, beyond)
        await _choose(as_, "own2", "daily")
        draft = await _draft(as_, horse=horse)
        assert "own2" in (await _preview(as_, "mgr", draft["id"]))["audience_user_ids"]
        out = await _publish(as_, "mgr", draft["id"])
        assert out.status_code == 200, out.text
        published = out.json()
        assert "own2" in published["audience_user_ids"] and "own2" in published["publication"]["audience_shown"]
        assert published["id"] in await _listed(as_, "own2")
        single = await as_("own2").get(f"/api/owner-updates/{published['id']}")
        assert single.status_code == 200 and "publication" not in single.json(), single.text
        assert "own2" in await _email_audience(db, published["id"])
        assert await _digest(db, "own2") == [published["id"]]
        if horse == "h1":   # the direct control
            assert published["id"] in await _listed(as_, "own") and await _single(as_, "own", published["id"]) == 200
        assert published["id"] not in await _listed(as_, "other_own")   # the unrelated control
        assert await _single(as_, "other_own", published["id"]) == 404
        assert "other_own" not in await _email_audience(db, published["id"]) and await _digest(db, "other_own") == []
    _scenario(check, email=True)


@pytest.mark.parametrize("now", ["link_revoked", "account_inactive", "account_active_again"])
def test_a_linked_owner_past_the_reverse_link_limit_is_read_for_only_while_current(now):
    """Item 4, current authority kept apart from the publication's evidence: own2, linked past the old reverse-link
    limit, is on the update's receipt (entitled when it was published). Then the link is revoked: own2 reads nothing and
    is told nothing more. Or own2's account is suspended: the receipt still names them, and no email or digest tells them
    while it is (signing in refuses such an account, outside this harness). Or it is active again, with the link
    standing: own2 reads it and is told of it again."""
    async def check(db, as_):
        await _beyond_the_limits(db, "reverse_links")
        await _choose(as_, "own2", "daily")
        published = await _published(as_)
        assert "own2" in published["audience_user_ids"], published
        if now == "link_revoked":
            await db.owners.update_one({"id": f"rec_{REVERSE_LINKS - 1:03d}"}, {"$unset": {"linked_user_id": ""}})
        else:
            await db.users.update_one({"id": "own2"}, {"$set": {"account_status": "suspended"}})
            if now == "account_active_again":
                await db.users.update_one({"id": "own2"}, {"$set": {"account_status": "active"}})
        stored = await db.owner_updates.find_one({"id": published["id"]}, {"_id": 0})
        assert "own2" in stored["audience_user_ids"]   # the evidence of the publication is unchanged
        told = now == "account_active_again"
        assert ("own2" in await _email_audience(db, published["id"])) is told
        assert await _digest(db, "own2") == ([published["id"]] if told else [])
        if now != "account_inactive":
            assert (published["id"] in await _listed(as_, "own2")) is told
            assert await _single(as_, "own2", published["id"]) == (200 if told else 404)
        assert published["id"] in await _listed(as_, "own")   # the direct control
    _scenario(check, email=True)


# ---------------- The independent review of this successor: item 4 for lessees ----------------

@pytest.mark.parametrize("beyond", ["horses_listing_them", "active_leases"])
def test_a_lessee_past_the_old_query_limits_reads_and_is_told_of_the_update(beyond):
    """Item 4, a lessee: les leases the update's horse (h3) only past one of the old limits on reading a lessee's
    horses, the matching rows written after every other: ``horses_listing_them``: 550 other horses list les as their
    lessee (no lease issued for them); ``active_leases``: 250 other horses are each leased to les. les is in the
    publication's audience, reads it in the list and alone, and is in its email audience and their daily digest. The
    control: another horse's owner reads nothing and is told nothing."""
    async def check(db, as_):
        fillers = HORSES if beyond == "horses_listing_them" else REVERSE_LINKS
        await db.horses.insert_many([{"id": f"hf_{i:03d}", "barn_id": BARN, "name": f"Filler {i}",
                                      "lessee_user_ids": ["les"]} for i in range(fillers)])
        if beyond == "active_leases":
            ends = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
            await db.horse_access_grants.insert_many([{
                "id": f"lease-les-{i:03d}", "horse_id": f"hf_{i:03d}", "barn_id": BARN, "grant_type": "lessee",
                "status": "active", "grantee_user_id": "les", "starts_at": _ago(days=90), "activated_at": _ago(days=90),
                "revoked_at": None, "ends_at": ends, "history": []} for i in range(fillers)])
        await db.horses.insert_one({"id": "h3", "barn_id": BARN, "name": "Vega", "trainer_id": "tr_own"})
        await _lease(db, "les", horse="h3")
        await _choose(as_, "les", "daily")
        published = await _published(as_, horse="h3")
        assert "les" in published["audience_user_ids"], published
        assert published["id"] in await _listed(as_, "les")
        assert await _single(as_, "les", published["id"]) == 200
        assert "les" in await _email_audience(db, published["id"])
        assert await _digest(db, "les") == [published["id"]]
        assert published["id"] not in await _listed(as_, "other_own")   # the unrelated control
        assert "other_own" not in await _email_audience(db, published["id"])
    _scenario(check, email=True)
