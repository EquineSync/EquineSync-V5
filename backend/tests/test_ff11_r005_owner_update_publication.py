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
    # The barn's owner, management, publishing by a capability barn management delegated to them (core/delegation).
    "bo": {"role": "barn_owner", "delegated_capabilities": ["owner_update:publish"]},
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


@pytest.mark.parametrize("window", [None, "after_the_authority_check", "inside_the_commit"])
def test_a_delegated_publisher_publishes_only_while_the_delegation_stands(monkeypatch, window):
    """The barn's owner publishes by the owner-update capability barn management delegated to them (core/delegation).
    The delegation is revoked before the publication is committed: before the commit reads it, or after. Nothing is
    published or sent. The control: it stands, and the update is published as reviewed."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        await db.delegations.insert_one({
            "id": "dlg-bo", "from_user_id": "mgr", "to_user_id": "bo", "barn_id": BARN, "status": "active",
            "starts_at": _ago(days=1), "ends_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
            "capabilities": ["owner_update:publish"]})

        async def revoke(db_):
            await db_.delegations.update_one({"id": "dlg-bo"}, {"$set": {"status": "revoked", "revoked_at": _ago()}})
        armed = []
        out, update_id, unpublished = await _publish_on(as_, "publish", "bo", lambda: armed.append(
            _WINDOWS[window](monkeypatch, revoke) if window else [None]))
        assert len(armed[0]) == 1, "the window was never entered"
        if window is None:
            assert out.status_code == 200, out.text
            await _told_as_shown(db, as_, update_id, publisher="bo")
        else:
            assert out.status_code == 403, out.text
            assert out.json()["detail"] == DEMOTED["publish"]
            await _nothing_published(db, as_, update_id, unpublished)
    _scenario(check, email=True)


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


def test_two_emits_of_one_publication_at_once_queue_one_delivery_event():
    """Racing identical publishes each queue the update's delivery event: the one that wins after it commits, and the
    one that lost when it replays the publication written. The event is keyed by the update, so they queue one event,
    and each reader is sent the update once. Made deterministic: the first emit is written inside a transaction that is
    still open when the second runs, so the second cannot see it, and is committed after."""
    async def check(db, as_):
        from core import owner_update_email as oue
        await _everyone_on_the_horse(db, as_)
        draft = await _draft(as_)
        shown = await _preview(as_, "mgr", draft["id"])
        out = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/publish", json=_reviewed(shown, "pub-race"))
        assert out.status_code == 200, out.text
        await db.task_events.delete_many({})   # nothing sent yet; its event is queued again below, twice at once
        doc = await db.owner_updates.find_one({"id": draft["id"]}, {"_id": 0})
        async with await db.client.start_session() as session:
            session.start_transaction()
            await oue.emit_care_update(_InOpenTransaction(db, session), doc, "mgr")
            second = asyncio.ensure_future(oue.emit_care_update(db, doc, "mgr"))
            await asyncio.sleep(1)
            await session.commit_transaction()
            await second
        assert len(await _events(db, draft["id"])) == 1
        await as_.drain()
        assert sorted(as_.sent) == [(uid, draft["id"]) for uid in READERS]
    _scenario(check, email=True)


# ---------------- The independent review of round D: the delegator's standing, and an older membership row ----------------

async def _delegated_by(db, delegator):
    await db.delegations.insert_one({
        "id": "dlg-bo", "from_user_id": delegator, "to_user_id": "bo", "barn_id": BARN, "status": "active",
        "starts_at": _ago(days=1), "ends_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
        "capabilities": ["owner_update:publish"]})


async def _guest_manager(db, uid="mgr_b", *, role="barn_manager", role_status="active", row_id=None):
    """The person works in this barn by a facility membership (core/active_barn); their home barn is another."""
    await db.account_memberships.insert_one({
        "id": row_id or f"am-{uid}", "user_id": uid, "barn_id": BARN, "account_id": BARN, "account_type": "facility",
        "membership_status": "active", "role": role, "role_status": role_status})


@pytest.mark.parametrize("window", ["after_the_authority_check", "inside_the_commit"])
@pytest.mark.parametrize("loss", ["withdrawn", "suspended", "guest_membership_ended"])
def test_a_delegated_publication_publishes_nothing_once_its_delegator_no_longer_stands(monkeypatch, loss, window):
    """A delegation works only while its delegator is a current member of the barn (core/delegation, FF-04-R009). The
    barn owner publishes by a capability their manager delegated; before the publication is committed the delegator
    leaves the barn (their account moves to a workspace of its own), their account is suspended, or, for a delegator
    working here by membership, that membership ends: before the commit reads it, or after. Nothing is published or
    sent."""
    async def check(db, as_):
        await _everyone_on_the_horse(db, as_)
        delegator = "mgr_b" if loss == "guest_membership_ended" else "mgr"
        if delegator == "mgr_b":
            await _guest_manager(db)
        await _delegated_by(db, delegator)

        async def lose(db_):
            if loss == "withdrawn":
                await _withdraw(db_, "mgr")
            elif loss == "suspended":
                await db_.users.update_one({"id": "mgr"}, {"$set": {"account_status": "suspended"}})
            else:
                await db_.account_memberships.update_one({"id": "am-mgr_b"}, {"$set": {"membership_status": "ended"}})
        armed = []
        out, update_id, unpublished = await _publish_on(as_, "publish", "bo", lambda: armed.append(
            _WINDOWS[window](monkeypatch, lose)))
        assert len(armed[0]) == 1, "the window was never entered"
        assert out.status_code == 403, out.text
        assert out.json()["detail"] == DEMOTED["publish"]
        await _nothing_published(db, as_, update_id, unpublished)
    _scenario(check, email=True)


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
