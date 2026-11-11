"""FD-27 on horse documents: barn staff the owner removed from a horse read its documents as if the horse were not
there, on every path through the A9 reader and the barn-wide expiring list and sweep. The fence is for removed
custodians: it never catches the horse's owner or a provider with a grant, or staff on another horse."""
from __future__ import annotations

import hashlib
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import _place, _signup, _upload, world  # noqa: E402,F401,F811

SOON = (datetime.now(timezone.utc) + timedelta(days=10)).date().isoformat()


@pytest.fixture
def fenced(client, world):  # noqa: F811
    """A second manager the owner keeps; the first one, removed from the horse, with a document on it."""
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid, expires_at=SOON)
    kept = _signup(client)
    _place(db, kept["user"]["id"], world["bid"], "barn_manager")
    removed_id = db.users.find_one({"barn_id": world["bid"], "role": "barn_manager", "id": {"$ne": kept["user"]["id"]}})["id"]
    db.horses.update_one({"id": hid}, {"$set": {"removed_custodian_user_ids": [removed_id]}})
    return {**world, "doc": doc, "removed": world["mgr"], "removed_id": removed_id,
            "kept": {"Authorization": f"Bearer {kept['token']}"}, "kept_id": kept["user"]["id"]}


def test_a_removed_custodian_gets_the_404_of_any_other_horse_on_every_read_and_write(client, fenced):
    hid, doc, removed = fenced["hid"], fenced["doc"], fenced["removed"]
    base = f"/api/horses/{hid}"
    gone = client.get(f"{base}/documents", headers=removed)
    assert gone.status_code == 404
    assert gone.json() == client.get("/api/horses/horse_nowhere/documents", headers=removed).json()   # the same 404
    assert client.get(f"{base}/documents/{doc['id']}/download", headers=removed).status_code == 404
    assert client.post(f"{base}/documents/{doc['id']}/share", headers=removed, json={}).status_code == 404
    assert client.post(f"{base}/documents/{doc['id']}/decline", headers=removed, json={"reason": "x"}).status_code == 404
    assert client.post(f"{base}/documents/{doc['id']}/revoke", headers=removed, json={"reason": "x"}).status_code == 404
    assert client.post(f"{base}/document-requests", headers=removed, json={"kind": "cvi"}).status_code == 404
    assert client.get(f"{base}/emergency-authorization", headers=removed).status_code == 404
    assert fenced["db"].horse_documents.find_one({"id": doc["id"]})["status"] == "uploaded"


def test_the_fence_is_for_removed_custodians_only(client, fenced):
    db, hid, doc = fenced["db"], fenced["hid"], fenced["doc"]
    base = f"/api/horses/{hid}"
    # Staff the owner kept, the owner and the granted provider read it as before.
    for who, viewer in (("kept", "facility"), ("owner", "owner"), ("prov", "provider")):
        listed = client.get(f"{base}/documents", headers=fenced[who])
        assert listed.status_code == 200 and listed.json()["viewer"] == viewer, who
        assert client.get(f"{base}/documents/{doc['id']}/download", headers=fenced[who]).status_code == 200, who
    # Named on the list, the owner and the provider are still the owner and the provider.
    db.horses.update_one({"id": hid}, {"$set": {"removed_custodian_user_ids": [fenced["removed_id"], fenced["owner_id"], fenced["prov_id"]]}})
    assert client.get(f"{base}/documents", headers=fenced["owner"]).json()["viewer"] == "owner"
    assert client.get(f"{base}/documents", headers=fenced["prov"]).json()["viewer"] == "provider"
    # The removed manager still reads another horse in the barn.
    db.horses.insert_one({"id": "h_other", "barn_id": fenced["bid"], "name": "Other", "status": "active", "owner_id": fenced["owner_id"]})
    assert client.get("/api/horses/h_other/documents", headers=fenced["removed"]).status_code == 200


def test_the_expiring_list_and_its_notices_leave_out_a_removed_custodian(client, fenced):
    db, doc = fenced["db"], fenced["doc"]
    assert client.get("/api/documents/expiring", headers=fenced["removed"]).json()["documents"] == []
    assert [d["id"] for d in client.get("/api/documents/expiring", headers=fenced["kept"]).json()["documents"]] == [doc["id"]]
    assert client.post("/api/documents/expiring/sweep", headers=fenced["kept"]).json() == {"expiring_soon": 1, "expired": 0}
    told = {n["user_id"] for n in db.notifications.find({"event_type": "document.expiring_soon"})}
    assert told == {fenced["owner_id"], fenced["kept_id"]}   # never the manager the owner removed


def test_no_notice_about_the_horses_documents_reaches_a_removed_manager(client, fenced):
    db, hid, doc = fenced["db"], fenced["hid"], fenced["doc"]
    base = f"/api/horses/{hid}"
    # The owner's private reason for revoking goes to the managers they kept, never the one they removed.
    assert client.post(f"{base}/documents/{doc['id']}/revoke", headers=fenced["owner"],
                       json={"reason": "Private reason from the owner"}).status_code == 200
    revoked = {n["user_id"] for n in db.notifications.find({"event_type": "document.revoked"})}
    assert fenced["kept_id"] in revoked and fenced["removed_id"] not in revoked
    # A document the barn asked for arrives: told the same way.
    assert client.post(f"{base}/document-requests", headers=fenced["kept"], json={"kind": "cvi"}).status_code == 201
    _upload(client, fenced["owner"], hid, kind="cvi")
    received = {n["user_id"] for n in db.notifications.find({"event_type": "document.request_fulfilled"})}
    assert fenced["kept_id"] in received and fenced["removed_id"] not in received


async def _told(fenced, db_name, horse, barn_id):
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import horse_documents as docs
    mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
    try:
        return await docs.managers_told(mongo[db_name], horse, barn_id)
    finally:
        mongo.close()


def test_an_owner_on_the_removed_list_stays_told(client, fenced):
    import asyncio
    db, hid = fenced["db"], fenced["hid"]
    horse = db.horses.find_one({"id": hid}, {"_id": 0})
    assert fenced["removed_id"] not in asyncio.run(_told(fenced, db.name, horse, fenced["bid"]))
    # An owner of the horse who is also a manager is not fenced from their own horse's notices.
    told = asyncio.run(_told(fenced, db.name, {**horse, "secondary_owner_ids": [fenced["removed_id"]]}, fenced["bid"]))
    assert fenced["removed_id"] in told


def test_a_link_shared_before_the_removal_stops_working(client, fenced):
    db, hid, doc = fenced["db"], fenced["hid"], fenced["doc"]
    token = "t" * 48
    db.private_document_share_links.insert_one({
        "_id": hashlib.sha256(token.encode()).hexdigest(), "horse_id": hid, "document_id": doc["id"],
        "shared_by": fenced["removed_id"], "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()})
    assert client.get(f"/api/shared-horse-document/{token}", headers=fenced["kept"]).status_code == 404


def test_a_moved_horses_notices_go_to_the_barn_it_is_in_now(client, fenced):
    db, hid, doc = fenced["db"], fenced["hid"], fenced["doc"]
    db.users.insert_one({"id": "mgr_new_barn", "barn_id": "barn_new", "role": "barn_manager", "email": "n@example.test"})
    db.horses.update_one({"id": hid}, {"$set": {"barn_id": "barn_new", "removed_custodian_user_ids": None}})   # as a move leaves it
    assert client.post(f"/api/horses/{hid}/documents/{doc['id']}/revoke", headers=fenced["owner"],
                       json={"reason": "Private reason from the owner"}).status_code == 200
    told = {n["user_id"] for n in db.notifications.find({"event_type": "document.revoked"})}
    assert told == {"mgr_new_barn"}   # never the old barn's managers, who no longer look after this horse


def test_the_expiring_list_follows_the_horse_when_it_moves(client, fenced):
    db, hid, doc = fenced["db"], fenced["hid"], fenced["doc"]
    new = _signup(client)
    _place(db, new["user"]["id"], "barn_after_move", "barn_manager")
    db.barns.insert_one({"id": "barn_after_move", "name": "After", "status": "active"})
    db.horses.update_one({"id": hid}, {"$set": {"barn_id": "barn_after_move", "removed_custodian_user_ids": None}})
    assert client.get("/api/documents/expiring", headers=fenced["kept"]).json()["documents"] == []   # the barn it left
    listed = client.get("/api/documents/expiring", headers={"Authorization": f"Bearer {new['token']}"}).json()["documents"]
    assert [d["id"] for d in listed] == [doc["id"]]


def test_the_editor_notices_never_reach_a_removed_manager(monkeypatch):
    from unittest.mock import AsyncMock
    from routes import horse_documents as routes
    from test_private_attachments_custody import scenario, setup_file

    async def go(c, db, actor):
        actor["role"] = "horse_owner"
        await db.horses.insert_one({"id": "horse", "barn_id": "barn", "owner_id": "author", "name": "Valencia",
                                    "removed_custodian_user_ids": ["mgr_gone"]})
        await db.users.insert_many([dict(actor), {"id": "mgr_kept", "barn_id": "barn", "role": "barn_manager"},
                                    {"id": "mgr_gone", "barn_id": "barn", "role": "barn_manager"}])
        await db.horse_document_requests.insert_one({"id": "req", "horse_id": "horse", "barn_id": "barn", "kind": "cvi",
                                                     "status": "open"})
        c._transport.app.include_router(routes.build_router(db=db, get_current_user=lambda: actor), prefix="/api")
        monkeypatch.setattr(routes.audit, "record", AsyncMock())
        context = {"subject_id": "horse", "source_version": "everyday-editor:v1"}
        opened, attachment, *_ = await setup_file(c, "document_editor_upload", "horse", source="everyday-editor:v1")
        done = await c.post("/api/editor-commands/document_editor_upload/attach", json={
            "request_id": "fence-attach", "base_version": "new", "context": context,
            "data": {"kind": "cvi", "private_draft_id": opened["draft_id"], "private_attachment_id": attachment}})
        assert done.status_code == 200, done.text
        document_id = done.json()["result"]["id"]
        revoked = await c.post("/api/editor-commands/document_editor_reason/revoke", json={
            "request_id": "fence-revoke", "base_version": "new", "context": context,
            "data": {"document_id": document_id, "reason": "Private reason from the owner"}})
        assert revoked.status_code == 200, revoked.text
        row = await db.horse_documents.find_one({"id": document_id})   # FD11: the owner side when revoked, never shown
        assert row["revoked_owner_side_ids"] == ["author"] and row["revoked_name_withheld_later"] is False
        told = {}
        async for n in db.notifications.find({}):
            told.setdefault(n["event_type"], set()).add(n["user_id"])
        assert told["document.request_fulfilled"] == {"mgr_kept"}
        assert told["document.revoked"] == {"mgr_kept"}
    scenario(go)
