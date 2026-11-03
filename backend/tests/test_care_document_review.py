"""FF-10-R007, slice 3, behind CARE_DOCUMENT_REVIEW_ENABLED: an upload gives its source date and its expiry (or that it
is unknown), a new upload waits in the barn's review queue, and accepting records who, when and the version accepted
without changing the document's status. Off, uploads accept exactly what they accept today. The upload routes run in
the real app; the switched queue and accept run through their router over the same real MongoDB."""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import PDF, _upload, world  # noqa: E402,F401,F811

from core import care_document_review as review  # noqa: E402
from core import recovery_documents  # noqa: E402
from routes.care_document_review import build_router  # noqa: E402

ISSUED = (datetime.now(timezone.utc) - timedelta(days=30)).date().isoformat()
EXPIRES = (datetime.now(timezone.utc) + timedelta(days=300)).date().isoformat()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(review.ENV, "1")


def intent(client, headers, hid, **body):
    return client.post(f"/api/horses/{hid}/documents/upload-intent", json={**PDF, "kind": "coggins_eia", **body},
                       headers=headers)


def actor_of(db, world, who):
    uid = {"mgr": None, "owner": world["owner_id"], "prov": world["prov_id"]}[who]
    row = db.users.find_one({"id": uid}) if uid else db.users.find_one({"barn_id": world["bid"], "role": "barn_manager"})
    return {"id": row["id"], "role": row["role"], "barn_id": world["bid"], "full_name": row.get("full_name") or "Staff"}


def run(db, steps):
    """Drive the switched router (queue and accept) as several people over the same real database."""
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        actor = {}
        app = FastAPI()
        app.include_router(build_router(db=mongo[db.name], get_current_user=lambda: dict(actor)), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                async def as_(person, method, path, **kw):
                    actor.clear()
                    actor.update(person)
                    return await getattr(client, method)(path, **kw)
                return await steps(as_, mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(go())


def accept_body(hid, doc, key="accept-0001", **override):
    data = {"document_id": doc["id"], "uploaded_at": doc["uploaded_at"], "sha256": doc.get("sha256"), **override}
    return {"request_id": key, "base_version": "current", "data": data,
            "context": {"subject_id": hid, "source_version": "everyday-editor:v1"}}


ACCEPT = "/api/editor-commands/document_editor_review/accept"


# ---------------- off ----------------

def test_off_an_upload_accepts_exactly_what_it_accepts_today(client, world):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    plain = _upload(client, owner, hid)   # no dates at all
    assert plain["status"] == "uploaded" and plain["issued_at"] is None and plain["expires_at"] is None
    stated = _upload(client, owner, hid, kind="cvi", expiry="unknown", issued_at="")   # ignored, as any unknown field was
    stored = db.horse_documents.find_one({"id": stated["id"]})
    assert "expiry" not in stored and "review" not in stored and "review" not in stated and "expiry" not in stated
    listing = client.get(f"/api/horses/{hid}/documents", headers=owner).json()
    assert all("review" not in d and "expiry" not in d for d in listing["items"])
    # The editor attach refuses an unknown field as it always has; its draft form does too.
    with pytest.raises(HTTPException) as refused:
        review.refuse_unknown_field_when_off(True)
    assert refused.value.status_code == 422
    assert review.upload_fields(None, None, "unknown") == {}   # nothing checked, nothing added
    with pytest.raises(HTTPException):
        recovery_documents.validate_payload("document_editor_upload", {"form": {"kind": "cvi", "expiry": "unknown"}})
    recovery_documents.validate_payload("document_editor_upload", {"form": {"kind": "cvi", "issued_at": ""}})


# ---------------- the upload rule ----------------

def test_on_an_upload_gives_its_source_date_and_its_expiry_or_that_it_is_unknown(client, world, on):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    assert intent(client, owner, hid).status_code == 422                                     # no dates
    assert intent(client, owner, hid, issued_at=ISSUED).status_code == 422                   # no expiry either way
    assert intent(client, owner, hid, expires_at=EXPIRES).status_code == 422                 # no source date
    assert intent(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES, expiry="unknown").status_code == 422
    assert intent(client, owner, hid, issued_at=ISSUED, expiry="soon").status_code == 422
    dated = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    assert dated["review"] == {"state": "awaiting", "reviewed_by_name": None, "reviewed_at": None, "version": None}
    assert dated["expiry"] is None and dated["status"] == "uploaded"
    unknown = _upload(client, owner, hid, kind="cvi", issued_at=ISSUED, expiry="Unknown")
    assert unknown["expiry"] == "unknown" and unknown["expires_at"] is None
    assert db.horse_documents.find_one({"id": unknown["id"]})["review"] == {"state": "awaiting"}
    # The draft form takes the stated expiry while the lane is on.
    recovery_documents.validate_payload("document_editor_upload", {"form": {"kind": "cvi", "expiry": "unknown"}})
    assert review.refuse_unknown_field_when_off(True) is None


# ---------------- the queue ----------------

def test_the_queue_lists_new_uploads_awaiting_review_for_barn_health_staff(client, world, monkeypatch):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    legacy = _upload(client, owner, hid, kind="cvi")   # before the switch: never queued
    monkeypatch.setenv(review.ENV, "1")
    first = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    second = _upload(client, world["prov"], hid, kind="vaccination_certificate", issued_at=ISSUED, expiry="unknown")
    db.horses.insert_one({"id": "h_fenced", "barn_id": world["bid"], "name": "Fenced", "status": "active",
                          "owner_id": world["owner_id"], "removed_custodian_user_ids": []})
    mgr = actor_of(db, world, "mgr")
    db.horse_documents.insert_one({"id": "hdoc_fenced", "barn_id": world["bid"], "horse_id": "h_fenced",
                                   "status": "uploaded", "uploaded_at": "2026-11-01T00:00:00+00:00",
                                   "review": {"state": "awaiting"}, "kind": "cvi"})

    async def steps(as_, _db):
        out = {"mgr": (await as_(mgr, "get", "/api/documents/review-queue")).json()}
        out["owner"] = (await as_(actor_of(db, world, "owner"), "get", "/api/documents/review-queue")).status_code
        out["prov"] = (await as_(actor_of(db, world, "prov"), "get", "/api/documents/review-queue")).status_code
        await _db.horses.update_one({"id": "h_fenced"}, {"$set": {"removed_custodian_user_ids": [mgr["id"]]}})
        out["fenced"] = (await as_(mgr, "get", "/api/documents/review-queue")).json()
        return out
    out = run(db, steps)
    assert [d["id"] for d in out["mgr"]["items"]] == ["hdoc_fenced", first["id"], second["id"]]   # oldest first
    assert out["mgr"]["count"] == 3 and legacy["id"] not in str(out["mgr"])
    assert out["owner"] == 403 and out["prov"] == 403
    assert [d["id"] for d in out["fenced"]["items"]] == [first["id"], second["id"]]
    listing = client.get(f"/api/horses/{hid}/documents", headers=owner).json()["items"]
    assert {d["id"]: d["review"] for d in listing}[legacy["id"]] is None   # reads "not reviewed"


# ---------------- accepting ----------------

def test_accepting_records_who_when_and_the_version_and_never_changes_status(client, world, on):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    mgr = actor_of(db, world, "mgr")

    async def steps(as_, _db):
        out = {}
        out["owner"] = (await as_(actor_of(db, world, "owner"), "post", ACCEPT, json=accept_body(hid, doc, "a-owner-1"))).status_code
        out["prov"] = (await as_(actor_of(db, world, "prov"), "post", ACCEPT, json=accept_body(hid, doc, "a-prov-01"))).status_code
        stale = await as_(mgr, "post", ACCEPT, json=accept_body(hid, doc, "a-stale-1", uploaded_at="2020-01-01T00:00:00+00:00"))
        out["stale"] = stale.status_code   # the editor command reports a refused preflight as editor_command_rejected
        done = await as_(mgr, "post", ACCEPT, json=accept_body(hid, doc))
        out["done"] = (done.status_code, done.text)
        out["receipt"] = (await as_(mgr, "get", ACCEPT + "/accept-0001")).json().get("state")
        out["again"] = (await as_(mgr, "post", ACCEPT, json=accept_body(hid, doc, "a-again-1"))).status_code
        out["queue"] = (await as_(mgr, "get", "/api/documents/review-queue")).json()["count"]
        return out
    out = run(db, steps)
    assert out["owner"] == 403 and out["prov"] == 403
    assert out["stale"] == 409
    assert out["done"][0] == 200, out["done"][1]
    assert out["receipt"] == "completed" and out["again"] == 409 and out["queue"] == 0
    stored = db.horse_documents.find_one({"id": doc["id"]})
    assert stored["status"] == "uploaded"   # never changed
    assert stored["review"]["state"] == "accepted" and stored["review"]["reviewed_by_user_id"] == mgr["id"]
    assert stored["review"]["version"] == {"uploaded_at": doc["uploaded_at"], "sha256": doc.get("sha256")}
    assert db.audit_log.count_documents({"action": "horse.document.reviewed", "resource_id": doc["id"]}) == 1
    # Readers see who reviewed it, never the reviewer's id; it is still served.
    seen = {d["id"]: d for d in client.get(f"/api/horses/{hid}/documents", headers=owner).json()["items"]}[doc["id"]]
    assert seen["review"]["state"] == "accepted" and seen["review"]["reviewed_by_name"] == mgr["full_name"]
    assert "reviewed_by_user_id" not in str(seen)
    assert client.get(f"/api/horses/{hid}/documents/{doc['id']}/download", headers=owner).status_code == 200


def test_acceptance_is_not_a_lock_a_later_decline_keeps_it_as_history(client, world, on):
    db, hid, owner, mgr_h = world["db"], world["hid"], world["owner"], world["mgr"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    legacy_like = _upload(client, owner, hid, kind="cvi", issued_at=ISSUED, expiry="unknown")
    db.horse_documents.update_one({"id": legacy_like["id"]}, {"$unset": {"review": ""}})   # as if uploaded before
    mgr = actor_of(db, world, "mgr")

    async def steps(as_, _db):
        a = await as_(mgr, "post", ACCEPT, json=accept_body(hid, doc))
        b = await as_(mgr, "post", ACCEPT, json=accept_body(hid, legacy_like, "accept-0002"))
        return a.status_code, b.status_code
    assert run(db, steps) == (200, 200)   # a document from before the switch is accepted from its row
    declined = client.post(f"/api/horses/{hid}/documents/{doc['id']}/decline", headers=mgr_h, json={"reason": "Wrong horse"})
    assert declined.status_code == 200 and declined.json()["status"] == "declined"
    assert declined.json()["review"]["state"] == "accepted"   # the acceptance stays on the row
    assert db.horse_documents.find_one({"id": legacy_like["id"]})["review"]["state"] == "accepted"


def test_accept_waits_while_a_correction_of_the_document_is_still_saving(client, world, on):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    db.horse_documents.insert_one({"id": "hdoc_correcting", "barn_id": world["bid"], "horse_id": hid,
                                   "status": "upload_pending", "supersedes_document_id": doc["id"], "kind": "coggins_eia"})
    mgr = actor_of(db, world, "mgr")

    async def steps(as_, _db):
        r = await as_(mgr, "post", ACCEPT, json=accept_body(hid, doc))
        return r.status_code
    assert run(db, steps) == 409
    assert db.horse_documents.find_one({"id": doc["id"]})["review"] == {"state": "awaiting"}   # nothing written under it
    db.horse_documents.delete_one({"id": "hdoc_correcting"})

    async def later(as_, _db):
        return (await as_(mgr, "post", ACCEPT, json=accept_body(hid, doc, "accept-0002"))).status_code
    assert run(db, later) == 200   # once the correction is no longer saving
