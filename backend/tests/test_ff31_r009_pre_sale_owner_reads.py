"""FF-31-R009, F5a-1 (lead, 16 Nov 2026): a live gap since staged transfers went on in production at 11:07:45Z.

Founder 3e-3: a horse's health documents, care history and released provider notes follow it to a new owner; the
previous owner's billing notes, incident notes and personal media stay with them. So after a horse changes owner,
the new owner does not read owner updates of kind billing or incident, nor legacy owner media updates (migrated or
not), written before the horse's ownership_transfer_last_at. Everything else they read as before.

- Only a reader whose ownership began with that transfer is fenced. One already on the owner side before it (named
  in the transfer row's earlier owners) keeps their reads.
- A horse never transferred has no stamp and no fence.
- Staff reads are unchanged.
- Fail closed: a stamp whose transfer row cannot be found fences the current owner.

FF-11-R005 (the lead, 6 Dec 2026): FF11-1 now also withholds every earlier owner update from a later owner ("a later
owner doesn't read earlier ones"), whatever its kind. Each update here records the readers it was published to, as the
routes now do: the seller, and a co-owner where the test has one. The fence above still decides for a reader who was
among them.

One test per owner-change path HLC named: staged acceptance (on in production), and the two older paths horses
changed owner through before today (single-step acceptance, the management "completed" note). Runs against an
isolated loopback replica set (HLC_TEST_MONGO_URL), as test_horse_transfer_continuity: staged acceptance is one
transaction.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from urllib.parse import urlparse
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import hlc_features

PRE = "2026-01-05T10:00:00+00:00"   # written while the seller owned the horse
BARN = "barn-a"


def _u(uid, role):
    return {"id": uid, "role": role, "barn_id": BARN, "email": f"{uid}@x.test", "full_name": uid.title(),
            "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"}


USERS = {u["id"]: u for u in (_u("olive", "horse_owner"), _u("sam", "horse_owner"), _u("mgr-a", "barn_manager"))}


def _update(uid, kind, *, horse="h-1", at=PRE, audience=("olive",), **extra):
    return {"id": uid, "barn_id": BARN, "horse_id": horse, "kind": kind, "body": f"{kind} note {uid}",
            "visibility": "owner_facing", "status": "published", "sensitive": False, "author_user_id": "mgr-a",
            "created_at": at, "updated_at": at, "published_at": at, "archived_at": None,
            "audience_user_ids": list(audience), **extra}


async def _published_to_the_co_owner_too(db):
    """The co-owner owned the horse with the seller when the earlier updates were published, so they were sent them."""
    await db.owner_updates.update_many({"id": {"$in": [u["id"] for u in PRE_UPDATES]}},
                                       {"$set": {"audience_user_ids": ["olive", "sam"]}})


def _media(mid, *, horse="h-1", at=PRE):
    return {"id": mid, "barn_id": BARN, "data": {"visibility": "owner_only", "horse_id": horse, "caption": mid},
            "created_at": at, "updated_at": at, "created_by": "mgr-a"}


PRE_UPDATES = [_update("u-pre-billing", "billing"), _update("u-pre-incident", "incident"),
               _update("u-pre-routine", "routine"),
               _update("u-pre-media", "routine", legacy_source="owner_media_updates", legacy_record_id="m-old")]
FENCED = {"u-pre-billing", "u-pre-incident", "u-pre-media"}


def _run(callback, monkeypatch, *, staged):
    url = os.getenv("HLC_TEST_MONGO_URL") or os.getenv("PAYER_TEST_MONGO_URL")
    if not url:
        pytest.skip("Set HLC_TEST_MONGO_URL to an isolated loopback replica set")
    parsed = urlparse(url)
    if parsed.hostname not in {"127.0.0.1", "localhost"} or parsed.username or "," in parsed.netloc:
        raise RuntimeError("Only isolated loopback Mongo is permitted")
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.STAGED_TRANSFERS if staged else "")
    monkeypatch.setattr("routes.horse_transfers.audit.record", AsyncMock())
    monkeypatch.setattr("core.audit.record", AsyncMock())

    async def main():
        from routes import backlog, horse_transfers, horses, owner_updates
        client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=2000)
        db = client["es_f5a1_" + uuid4().hex]
        await db.users.insert_many([dict(u) for u in USERS.values()])
        await db.barns.insert_one({"id": BARN, "name": "Alder Farm", "status": "active"})
        await db.horses.insert_one({"id": "h-1", "barn_id": BARN, "name": "Bella", "owner_id": "olive",
                                    "primary_owner_id": "olive", "owner_user_id": "olive", "owner_user_ids": ["olive"]})
        await db.owner_updates.insert_many([dict(u) for u in PRE_UPDATES])
        await db.owner_media_updates.insert_one(_media("m-pre"))
        holder = {"user": USERS["olive"]}

        async def current():
            return dict(holder["user"])

        async def list_collection(coll, query=None, sort_field=None, limit=500):
            cursor = db[coll].find(query or {}, {"_id": 0})
            return await (cursor.sort(sort_field, -1) if sort_field else cursor).to_list(limit)

        def clean(row):
            return {k: v for k, v in row.items() if k != "_id"}

        app = FastAPI()
        app.include_router(horse_transfers.build_router(db=db, get_current_user=current, new_id=lambda: uuid4().hex),
                           prefix="/api")
        app.include_router(horses.build_router(db=db, get_current_user=current, list_collection=list_collection,
                                               clean=clean, new_id=lambda: uuid4().hex), prefix="/api")
        app.include_router(owner_updates.build_router(db=db, get_current_user=current, list_collection=list_collection,
                                                      clean=clean, new_id=lambda: uuid4().hex), prefix="/api")
        app.include_router(backlog.build_router(db=db, get_current_user=current, new_id=lambda: uuid4().hex),
                           prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                def as_user(uid):
                    holder["user"] = USERS[uid]
                    return c
                await callback(as_user, db)
        finally:
            await client.drop_database(db.name)
            client.close()

    asyncio.run(main())


async def _staged_or_single_step(as_user, db, staged):
    created = await as_user("olive").post("/api/horse-transfers", json={"horse_id": "h-1", "new_owner_user_id": "sam"})
    assert created.status_code == 200, created.text
    tid = created.json()["id"]
    if created.json()["status"] == "owner_approved":
        approved = await as_user("mgr-a").post(f"/api/horse-transfers/{tid}/barn-approve", json={})
        assert approved.status_code == 200, approved.text
    body = {}
    if staged:
        preview = await as_user("sam").get(f"/api/horse-transfers/{tid}/continuity-preview")
        assert preview.status_code == 200, preview.text
        body = {"request_id": "accept-f5a1", "review_version": preview.json()["review_version"]}
    accepted = await as_user("sam").post(f"/api/horse-transfers/{tid}/accept", json=body)
    assert accepted.status_code == 200, accepted.text


async def _management_note(as_user, db, staged):
    done = await as_user("mgr-a").post("/api/horses/h-1/transfer", json={"to_owner_id": "sam", "reason": "Sold",
                                                                          "transfer_status": "completed"})
    assert done.status_code == 200, done.text


PATHS = {"staged": (_staged_or_single_step, True), "single_step": (_staged_or_single_step, False),
         "management_completed": (_management_note, False)}


async def _ids(as_user, uid, path="/api/owner-updates"):
    r = await as_user(uid).get(path)
    assert r.status_code == 200, r.text
    return {row["id"] for row in r.json()}


async def _after_sale_rows(db):
    now = datetime.now(timezone.utc).isoformat()
    await db.owner_updates.insert_one(_update("u-post-billing", "billing", at=now, audience=("sam",)))
    await db.owner_media_updates.insert_one(_media("m-post", at=now))


@pytest.mark.parametrize("path", sorted(PATHS))
def test_a_new_owner_reads_none_of_the_sellers_billing_incident_or_media_notes(monkeypatch, path):
    change, staged = PATHS[path]

    async def check(as_user, db):
        await change(as_user, db, staged)
        horse = await db.horses.find_one({"id": "h-1"})
        assert horse["owner_id"] == "sam" and horse["ownership_transfer_last_at"]   # the change of hands is stamped
        await _after_sale_rows(db)
        # FF-11-R005, FF11-1: the seller's routine update is no longer the buyer's either; it was published to the seller.
        assert await _ids(as_user, "sam") == {"u-post-billing"}
        for uid in FENCED | {"u-pre-routine"}:
            r = await as_user("sam").get(f"/api/owner-updates/{uid}")
            assert r.status_code == 404, (uid, r.text)
        assert await _ids(as_user, "sam", "/api/owner-portal/media-updates") == {"m-post"}
        # Staff read the horse's whole record as before.
        assert {"u-pre-billing", "u-pre-incident", "u-pre-media", "u-post-billing"} <= await _ids(as_user, "mgr-a")
        assert {"m-pre", "m-post"} <= await _ids(as_user, "mgr-a", "/api/owner-portal/media-updates")
    _run(check, monkeypatch, staged=staged)


def test_a_horse_never_transferred_keeps_every_read(monkeypatch):
    async def check(as_user, db):
        assert await _ids(as_user, "olive") == {u["id"] for u in PRE_UPDATES}
        for uid in FENCED:
            assert (await as_user("olive").get(f"/api/owner-updates/{uid}")).status_code == 200, uid
        assert await _ids(as_user, "olive", "/api/owner-portal/media-updates") == {"m-pre"}
    _run(check, monkeypatch, staged=False)


def test_an_owner_who_was_already_on_the_owner_side_keeps_their_reads(monkeypatch):
    """A co-owner buys the other out: the transfer row names them among the earlier owners, so their ownership did
    not begin with it."""
    async def check(as_user, db):
        await _published_to_the_co_owner_too(db)
        stamp = datetime.now(timezone.utc).isoformat()
        await db.horse_transfer_requests.insert_one({"id": "tr-buyout", "horse_id": "h-1", "status": "accepted",
                                                     "to_owner_user_id": "sam", "accepted_at": stamp,
                                                     "from_owner_people": ["olive", "sam"]})
        await db.horses.update_one({"id": "h-1"}, {"$set": {
            "owner_id": "sam", "primary_owner_id": "sam", "owner_user_id": "sam", "owner_user_ids": ["sam"],
            "secondary_owner_ids": [], "ownership_transfer_last_id": "tr-buyout", "ownership_transfer_last_at": stamp}})
        assert await _ids(as_user, "sam") == {u["id"] for u in PRE_UPDATES}
        assert await _ids(as_user, "sam", "/api/owner-portal/media-updates") == {"m-pre"}
    _run(check, monkeypatch, staged=True)


def test_a_stamp_whose_transfer_row_is_missing_fences_the_current_owner(monkeypatch):
    """Fail closed: the earlier owners cannot be read, so the current owner is not taken to be one of them."""
    async def check(as_user, db):
        await _published_to_the_co_owner_too(db)
        stamp = datetime.now(timezone.utc).isoformat()
        await db.horses.update_one({"id": "h-1"}, {"$set": {
            "owner_id": "sam", "primary_owner_id": "sam", "owner_user_id": "sam", "owner_user_ids": ["sam"],
            "ownership_transfer_last_id": "tr-gone", "ownership_transfer_last_at": stamp}})
        assert await _ids(as_user, "sam") == {"u-pre-routine"}
        assert await _ids(as_user, "sam", "/api/owner-portal/media-updates") == set()
    _run(check, monkeypatch, staged=True)


def test_a_co_owner_made_sole_owner_by_a_management_note_keeps_their_reads(monkeypatch):
    """Since HLC's #1548 a management "completed" row records who owned the horse before it (from_owner_people), as
    the acceptances do. A co-owner made sole owner through one is on that list, so keeps their reads (rule b)."""
    async def check(as_user, db):
        await _published_to_the_co_owner_too(db)
        await db.horses.update_one({"id": "h-1"}, {"$set": {"secondary_owner_ids": ["sam"], "owner_user_ids": ["olive", "sam"]}})
        assert await _ids(as_user, "sam") == {u["id"] for u in PRE_UPDATES}   # before: a co-owner reads it all
        await _management_note(as_user, db, False)
        note = await db.horse_transfers.find_one({}, {"_id": 0})
        assert note["from_owner_id"] == "olive" and "sam" in note["from_owner_people"]
        assert await _ids(as_user, "sam") == {u["id"] for u in PRE_UPDATES}
    _run(check, monkeypatch, staged=False)


def test_an_older_management_row_with_no_list_fences_even_a_co_owner(monkeypatch):
    """Lead with HLC (16 Nov, rule c): a management row from before #1548 records only from_owner_id, so it proves
    nobody continued, and even a co-owner made sole owner through it is fenced (fail closed). Such rows are in the
    data already; the list is taken off the new row to stand for one."""
    async def check(as_user, db):
        await _published_to_the_co_owner_too(db)
        await db.horses.update_one({"id": "h-1"}, {"$set": {"secondary_owner_ids": ["sam"], "owner_user_ids": ["olive", "sam"]}})
        await _management_note(as_user, db, False)
        await db.horse_transfers.update_many({}, {"$unset": {"from_owner_people": ""}})
        assert await _ids(as_user, "sam") == {"u-pre-routine"}
    _run(check, monkeypatch, staged=False)


def test_the_buyers_weekly_summary_leaves_out_the_sellers_notes(monkeypatch):
    """core/ai_horse_week.sources reads the last seven days of owner-facing updates for the owner's summary. FF-11-R005,
    FF11-1: the seller's updates were published to the seller, so the buyer's summary has none of them now, routine
    included."""
    async def check(as_user, db):
        from datetime import timedelta
        from core import ai_horse_week
        hours_ago = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        await db.owner_updates.insert_many([_update("u-week-billing", "billing", at=hours_ago),
                                            _update("u-week-incident", "incident", at=hours_ago),
                                            _update("u-week-routine", "routine", at=hours_ago)])
        await _staged_or_single_step(as_user, db, True)
        out = await ai_horse_week.sources(db, dict(USERS["sam"]), "h-1")
        ids = {row["id"] for row in out["sources"] if row["kind"] == "owner_update"}
        assert ids == set()
    _run(check, monkeypatch, staged=True)


def test_an_owner_record_linked_to_the_buyer_on_the_list_does_not_open_the_sellers_media(monkeypatch):
    """CodeRabbit on #1551, and the lead's 22:03Z rule: the owner portal reads a horse through the reader's owner
    records too. Those links say who is an owner now; they never exempt. A management row (HLC's after a failed
    lookup) whose list holds the raw record id must not let the buyer who stands behind that record now read the
    seller's media."""
    async def check(as_user, db):
        stamp = datetime.now(timezone.utc).isoformat()
        await db.owners.insert_one({"id": "rec-sam", "barn_id": BARN, "user_id": "sam", "name": "Sam's record"})
        await db.horse_transfers.insert_one({"id": "tr-mgmt", "horse_id": "h-1", "from_owner_id": "olive",
                                             "from_owner_people": ["rec-sam"], "status": "completed",
                                             "created_at": stamp})
        await db.horses.update_one({"id": "h-1"}, {"$set": {
            "owner_id": "rec-sam", "primary_owner_id": "rec-sam", "secondary_owner_ids": [],
            "ownership_transfer_last_id": "tr-mgmt", "ownership_transfer_last_at": stamp},
            "$unset": {"owner_user_id": "", "owner_user_ids": ""}})
        assert await _ids(as_user, "sam", "/api/owner-portal/media-updates") == set()
    _run(check, monkeypatch, staged=False)
