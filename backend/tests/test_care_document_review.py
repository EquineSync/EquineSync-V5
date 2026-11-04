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
    assert out["mgr"]["count"] == 3 and out["mgr"]["truncated"] is False and legacy["id"] not in str(out["mgr"])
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


def test_only_an_editor_correction_still_saving_holds_an_accept(client, world, on):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    db.horse_documents.insert_one({"id": "hdoc_saving", "barn_id": world["bid"], "horse_id": hid, "kind": "coggins_eia",
                                   "status": "upload_pending", "supersedes_document_id": doc["id"],
                                   "storage_provider": "protected_recovery"})
    mgr = actor_of(db, world, "mgr")

    def post(key):
        async def steps(as_, _db):
            return (await as_(mgr, "post", ACCEPT, json=accept_body(hid, doc, key))).status_code
        return run(db, steps)
    assert post("saving-01") == 409
    assert db.horse_documents.find_one({"id": doc["id"]})["review"] == {"state": "awaiting"}   # nothing written under it
    db.horse_documents.update_one({"id": "hdoc_saving"}, {"$set": {"archived_at": "2026-11-03T00:00:00+00:00"}})
    # An abandoned REST intent compares nothing and may never finish: it holds nothing.
    db.horse_documents.insert_one({"id": "hdoc_abandoned", "barn_id": world["bid"], "horse_id": hid, "kind": "coggins_eia",
                                   "status": "upload_pending", "supersedes_document_id": doc["id"], "storage_provider": "local"})
    assert post("saving-02") == 200


def test_a_removed_custodian_can_neither_accept_nor_open_the_accept(client, world, on):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    mgr = actor_of(db, world, "mgr")
    db.horses.update_one({"id": hid}, {"$set": {"removed_custodian_user_ids": [mgr["id"]]}})

    async def steps(as_, _db):
        posted = (await as_(mgr, "post", ACCEPT, json=accept_body(hid, doc))).status_code
        with pytest.raises(HTTPException) as refused:
            await recovery_documents.authorize(_db, mgr, {"adapter": "document_editor_review", "subject_id": hid,
                                                          "source_version": "everyday-editor:v1"})
        queued = (await as_(mgr, "get", "/api/documents/review-queue")).json()["count"]
        return posted, refused.value.status_code, queued
    assert run(db, steps) == (404, 404, 0)
    assert db.horse_documents.find_one({"id": doc["id"]})["review"] == {"state": "awaiting"}


def test_the_accept_draft_is_refused_while_the_lane_is_off(client, world):
    db, hid = world["db"], world["hid"]
    mgr = actor_of(db, world, "mgr")

    async def steps(as_, _db):
        with pytest.raises(HTTPException) as refused:
            await recovery_documents.authorize(_db, mgr, {"adapter": "document_editor_review", "subject_id": hid,
                                                          "source_version": "everyday-editor:v1"})
        return refused.value.status_code
    assert run(db, steps) == 404


def test_accept_source_makes_its_own_checks(client, world, on):
    """The command's authorize runs first and asks the same; accept_source never relies on it."""
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    from routes.care_document_review import Accept
    body = Accept(document_id=doc["id"], uploaded_at=doc["uploaded_at"], sha256=doc.get("sha256"))
    groom_no_read = {"id": "x1", "role": "barn_owner", "barn_id": world["bid"], "delegated_capabilities": ["health:write"]}
    mgr = actor_of(db, world, "mgr")

    async def steps(as_, _db):
        horse = await _db.horses.find_one({"id": hid}, {"_id": 0})
        codes = []
        for who, viewer in ((mgr, "owner"), (mgr, "provider"), (groom_no_read, "facility")):
            with pytest.raises(HTTPException) as refused:
                await review.accept_source(_db, who, horse, viewer, body)
            codes.append(refused.value.status_code)
        return codes
    assert run(db, steps) == [403, 403, 403]


def test_only_uploaded_documents_are_queued(client, world, on):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    unfinished = intent(client, owner, hid, kind="cvi", issued_at=ISSUED, expires_at=EXPIRES).json()["document"]   # awaiting, unconfirmed
    declined = _upload(client, owner, hid, kind="vaccination_certificate", issued_at=ISSUED, expires_at=EXPIRES)
    assert client.post(f"/api/horses/{hid}/documents/{declined['id']}/decline", headers=world["mgr"],
                       json={"reason": "Illegible"}).status_code == 200
    assert db.horse_documents.find_one({"id": unfinished["id"]})["review"] == {"state": "awaiting"}
    mgr = actor_of(db, world, "mgr")

    async def steps(as_, _db):
        return (await as_(mgr, "get", "/api/documents/review-queue")).json()
    assert [d["id"] for d in run(db, steps)["items"]] == [doc["id"]]


def test_an_archived_document_cannot_be_accepted(client, world, on):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    assert client.delete(f"/api/horses/{hid}/documents/{doc['id']}", headers=owner).status_code == 200
    mgr = actor_of(db, world, "mgr")

    async def steps(as_, _db):
        return (await as_(mgr, "post", ACCEPT, json=accept_body(hid, doc))).status_code
    assert run(db, steps) == 404
    assert db.horse_documents.find_one({"id": doc["id"]})["review"] == {"state": "awaiting"}


def test_the_accept_draft_opens_for_a_reviewer_only(client, world, on):
    db, hid = world["db"], world["hid"]
    context = {"adapter": "document_editor_review", "subject_id": hid, "source_version": "everyday-editor:v1"}
    read_only_delegate = {"id": "d2", "role": "groom", "barn_id": world["bid"], "full_name": "Reader"}

    async def steps(as_, _db):
        await recovery_documents.authorize(_db, actor_of(db, world, "mgr"), context)   # a reviewer opens it
        with pytest.raises(HTTPException) as owner:
            await recovery_documents.authorize(_db, actor_of(db, world, "owner"), context)
        return owner.value.status_code
    assert run(db, steps) == 403
    # Barn staff who own the horse read it as its owner: they hold the capabilities, and the draft still refuses them.
    staff_owner = actor_of(db, world, "mgr")
    db.horses.update_one({"id": hid}, {"$set": {"secondary_owner_ids": [staff_owner["id"]]}})

    async def own_horse(as_, _db):
        with pytest.raises(HTTPException) as refused:
            await recovery_documents.authorize(_db, staff_owner, context)
        return refused.value.status_code
    assert run(db, own_horse) == 403
    db.horses.update_one({"id": hid}, {"$unset": {"secondary_owner_ids": ""}})
    # Someone who can read the barn's health records but not write them never reviews: the draft or the check.
    from core import horse_documents as docs
    real = docs.has_capability
    docs.has_capability = lambda user, cap: cap == "health:read"
    try:
        with pytest.raises(HTTPException) as refused:
            review.require_reviewer(read_only_delegate)

        async def read_only(as_, _db):
            with pytest.raises(HTTPException) as draft:
                await recovery_documents.authorize(_db, actor_of(db, world, "mgr"), context)
            return draft.value.status_code
        assert run(db, read_only) == 403
    finally:
        docs.has_capability = real
    assert refused.value.status_code == 403


def test_a_non_string_expiry_is_ignored_off_and_refused_on(client, world, monkeypatch):
    hid, owner = world["hid"], world["owner"]
    assert intent(client, owner, hid, expiry=5).status_code == 201             # off: ignored, as any unknown field
    assert intent(client, owner, hid, expiry=["unknown"]).status_code == 201
    monkeypatch.setenv(review.ENV, "1")
    for odd in (5, True, ["unknown"]):
        assert intent(client, owner, hid, issued_at=ISSUED, expiry=odd).status_code == 422, odd
        assert intent(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES, expiry=odd).status_code == 422, odd
    assert intent(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES, expiry=0).status_code == 201   # not stated


def test_the_list_says_whether_review_is_on_and_who_may_accept(client, world, monkeypatch):
    hid = world["hid"]
    off = client.get(f"/api/horses/{hid}/documents", headers=world["mgr"]).json()
    assert "review_required" not in off and "can_review" not in off   # off: the response is what it was
    monkeypatch.setenv(review.ENV, "1")
    for who, may in (("mgr", True), ("owner", False), ("prov", False)):
        listed = client.get(f"/api/horses/{hid}/documents", headers=world[who]).json()
        assert listed["review_required"] is True and listed["can_review"] is may, who
    # Each half of the rule alone: staff reading as the horse's owner, and a facility reader who cannot write.
    from core import horse_documents as docs
    staff = {"id": "s1", "role": "barn_manager"}
    assert review.list_flags(staff, docs.VIEWER_OWNER)["can_review"] is False
    assert review.list_flags(staff, docs.VIEWER_FACILITY)["can_review"] is True
    monkeypatch.setattr(docs, "has_capability", lambda user, cap: cap == "health:read")
    assert review.list_flags(staff, docs.VIEWER_FACILITY)["can_review"] is False


def test_who_reviews_vets_farriers_write_only_delegates_and_a_horses_own_staff_do_not(client, world, on):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    bid = world["bid"]
    vet = {"id": "v1", "role": "veterinarian", "barn_id": bid, "full_name": "Vet"}
    farrier = {"id": "f1", "role": "farrier", "barn_id": bid, "full_name": "Farrier"}
    delegate = {"id": "d1", "role": "barn_owner", "barn_id": bid, "full_name": "Delegate",
                "delegated_capabilities": ["health:write"]}
    groom = {"id": "g1", "role": "groom", "barn_id": bid, "full_name": "Groom"}
    staff_owner = actor_of(db, world, "mgr")
    db.horses.insert_one({"id": "h_mine", "barn_id": bid, "name": "Mine", "status": "active", "owner_id": staff_owner["id"]})
    db.horse_documents.insert_one({"id": "hdoc_mine", "barn_id": bid, "horse_id": "h_mine", "status": "uploaded", "kind": "cvi",
                                   "uploaded_at": "2026-11-01T00:00:00+00:00", "sha256": None, "review": {"state": "awaiting"}})

    async def steps(as_, _db):
        out = {}
        for name, who in (("vet", vet), ("farrier", farrier), ("delegate", delegate)):
            out[name] = (await as_(who, "get", "/api/documents/review-queue")).status_code
            out[name + "_accept"] = (await as_(who, "post", ACCEPT, json=accept_body(hid, doc, f"who-{name}"))).status_code
        groom_read = (await as_(groom, "get", "/api/documents/review-queue")).json()
        out["groom"] = sorted(d["id"] for d in groom_read["items"])
        out["staff_owner"] = [d["id"] for d in (await as_(staff_owner, "get", "/api/documents/review-queue")).json()["items"]]
        return out
    out = run(db, steps)
    assert out["vet"] == 403 and out["farrier"] == 403 and out["delegate"] == 403
    assert out["vet_accept"] in (403, 404) and out["farrier_accept"] in (403, 404) and out["delegate_accept"] in (403, 404)
    assert out["groom"] == sorted(["hdoc_mine", doc["id"]])   # any barn staff with the health capabilities
    assert out["staff_owner"] == [doc["id"]]                  # never the reader's own horse
    assert db.horse_documents.find_one({"id": doc["id"]})["review"] == {"state": "awaiting"}


def test_the_queue_follows_the_horse_when_it_moves(client, world, on):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    db.horses.update_one({"id": hid}, {"$set": {"barn_id": "barn_new"}})   # a document keeps the barn it was uploaded in
    old = actor_of(db, world, "mgr")
    new = {"id": "new_mgr", "role": "barn_manager", "barn_id": "barn_new", "full_name": "New"}

    async def steps(as_, _db):
        return ((await as_(old, "get", "/api/documents/review-queue")).json(),
                (await as_(new, "get", "/api/documents/review-queue")).json())
    was, now = run(db, steps)
    assert was["count"] == 0 and doc["id"] not in str(was)
    assert [d["id"] for d in now["items"]] == [doc["id"]]


def test_the_queue_leaves_out_archived_documents_and_counts_past_its_page(client, world, on, monkeypatch):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    _upload(client, owner, hid, kind="cvi", issued_at=ISSUED, expires_at=EXPIRES)
    gone = _upload(client, owner, hid, kind="vaccination_certificate", issued_at=ISSUED, expires_at=EXPIRES)
    assert client.delete(f"/api/horses/{hid}/documents/{gone['id']}", headers=owner).status_code == 200
    monkeypatch.setattr(review, "QUEUE_LIMIT", 1)
    mgr = actor_of(db, world, "mgr")

    async def steps(as_, _db):
        return (await as_(mgr, "get", "/api/documents/review-queue")).json()
    out = run(db, steps)
    assert out["count"] == 2 and out["truncated"] is True and len(out["items"]) == 1


def test_accept_refuses_a_changed_or_unavailable_document_and_writes_nothing(client, world, on, monkeypatch):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    mgr = actor_of(db, world, "mgr")
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    db.horse_documents.update_one({"id": doc["id"]}, {"$set": {"sha256": "a" * 64}})
    read = {**doc, "sha256": "a" * 64}

    def post(key, **override):
        async def steps(as_, _db):
            return (await as_(mgr, "post", ACCEPT, json=accept_body(hid, read, key, **override))).status_code
        return run(db, steps)
    assert post("changed-1", sha256="b" * 64) == 409                                   # another version's content
    db.horse_documents.update_one({"id": doc["id"]}, {"$set": {"document_editor_effects": {"k": {"state": "pending"}}}})
    assert post("changed-2") == 409                                                    # an action still finishing
    db.horse_documents.update_one({"id": doc["id"]}, {"$unset": {"document_editor_effects": ""}})
    db.horse_documents.update_one({"id": doc["id"]}, {"$set": {"status": "declined"}})
    assert post("changed-3") == 409                                                    # no longer uploaded
    db.horse_documents.update_one({"id": doc["id"]}, {"$set": {"status": "uploaded"}})
    assert post("missing-1", document_id="hdoc_none") == 404
    # The write itself is over the row read: a row that moved after the checks is refused, not overwritten.
    async def stale(_db, *args):   # the row as the checks read it, before whatever just happened to it
        row = await _db.horse_documents.find_one({"id": doc["id"]})
        return {**row, "review": {"state": "awaiting"}, "title": "As it was read"}
    monkeypatch.setattr(review, "accept_source", stale)

    async def racing(as_, _db):
        horse = await _db.horses.find_one({"id": hid}, {"_id": 0})
        from routes.care_document_review import Accept
        body = Accept(document_id=read["id"], uploaded_at=read["uploaded_at"], sha256=read["sha256"])
        return await review.accept(_db, mgr, horse, "facility", body, "race-0001")
    # Closed, not held: nothing was written, and the reply says what is true now.
    assert run(db, racing) == {"id": doc["id"], "review": "changed", "written": False}
    assert db.horse_documents.find_one({"id": doc["id"]})["review"] == {"state": "awaiting"}
    db.horse_documents.update_one({"id": doc["id"]}, {"$set": {"review": {"state": "accepted", "reviewed_by_name": "Other"}}})
    assert run(db, racing) == {"id": doc["id"], "review": "already_accepted", "written": False}   # the other reviewer
    assert db.horse_documents.find_one({"id": doc["id"]})["review"]["reviewed_by_name"] == "Other"
    assert db.audit_log.count_documents({"action": "horse.document.reviewed"}) == 0
    assert "document_editor_effects" not in db.horse_documents.find_one({"id": doc["id"]})


def test_a_lost_receipt_finishes_from_the_row_and_a_replay_repeats_nothing(client, world, on):
    from core.editor_commands import identity
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    mgr = actor_of(db, world, "mgr")

    async def steps(as_, _db):
        assert (await as_(mgr, "post", ACCEPT, json=accept_body(hid, doc))).status_code == 200
        first = await _db.horse_documents.find_one({"id": doc["id"]})
        replay = await as_(mgr, "post", ACCEPT, json=accept_body(hid, doc))
        await _db.registered_editor_command_receipts.update_one(
            identity(mgr, "document_editor_review", "accept", "accept-0001"), {"$set": {"state": "pending"}, "$unset": {"result": ""}})
        receipt = (await as_(mgr, "get", ACCEPT + "/accept-0001")).json()
        after = await _db.horse_documents.find_one({"id": doc["id"]})
        return replay.status_code, receipt["state"], first["review"] == after["review"]
    assert run(db, steps) == (200, "completed", True)
    assert db.audit_log.count_documents({"action": "horse.document.reviewed", "resource_id": doc["id"]}) == 1


def test_an_accept_leaves_nothing_pending_to_hold_the_document(client, world, on):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    mgr = actor_of(db, world, "mgr")

    async def steps(as_, _db):
        assert (await as_(mgr, "post", ACCEPT, json=accept_body(hid, doc))).status_code == 200
    run(db, steps)
    effects = db.horse_documents.find_one({"id": doc["id"]})["document_editor_effects"]
    assert [plan["state"] for plan in effects.values()] == ["complete"]


def test_a_losing_accept_closes_its_receipt_through_the_route(client, world, on, monkeypatch):
    """Another reviewer accepts after this command's check: the receipt completes, no audit row, nothing is held."""
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    mgr = actor_of(db, world, "mgr")
    source = review.accept_source
    calls = []

    async def second_sees_it_accepted(_db, *args):
        calls.append(1)
        if len(calls) == 2:   # the check inside the write, after the command's own preflight
            await _db.horse_documents.update_one({"id": doc["id"]}, {"$set": {"review": {"state": "accepted", "reviewed_by_name": "Other"}}})
        return await source(_db, *args)
    monkeypatch.setattr(review, "accept_source", second_sees_it_accepted)

    async def steps(as_, _db):
        posted = await as_(mgr, "post", ACCEPT, json=accept_body(hid, doc))
        receipt = await as_(mgr, "get", ACCEPT + "/accept-0001")
        replay = await as_(mgr, "post", ACCEPT, json=accept_body(hid, doc))
        return posted.status_code, posted.json(), receipt.json()["state"], replay.json()["result"]
    status, body, state, replay = run(db, steps)
    assert status == 200 and body["state"] == "completed" and body["result"] == {"id": doc["id"], "review": "already_accepted"}
    assert state == "completed" and replay == body["result"]
    assert db.audit_log.count_documents({"action": "horse.document.reviewed"}) == 0
    assert db.horse_documents.find_one({"id": doc["id"]})["review"]["reviewed_by_name"] == "Other"


def test_a_closed_accept_says_nothing_of_a_document_on_another_horse(client, world, on):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    db.horse_documents.insert_one({"id": "hdoc_elsewhere", "horse_id": "h_elsewhere", "barn_id": "barn_other", "status": "uploaded",
                                   "uploaded_at": doc["uploaded_at"], "review": {"state": "accepted"}})
    from routes.care_document_review import Accept
    body = Accept(document_id="hdoc_elsewhere", uploaded_at=doc["uploaded_at"], sha256=doc.get("sha256"))
    mgr = actor_of(db, world, "mgr")

    async def steps(as_, _db):
        horse = await _db.horses.find_one({"id": hid}, {"_id": 0})
        return await review.accept(_db, mgr, horse, "facility", body, "else-0001")
    assert run(db, steps) == {"id": "hdoc_elsewhere", "written": False, "review": "changed"}


def test_a_refusal_for_who_you_are_is_never_closed_as_a_race(client, world, on):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid, issued_at=ISSUED, expires_at=EXPIRES)
    from routes.care_document_review import Accept
    body = Accept(document_id=doc["id"], uploaded_at=doc["uploaded_at"], sha256=doc.get("sha256"))

    async def steps(as_, _db):
        horse = await _db.horses.find_one({"id": hid}, {"_id": 0})
        with pytest.raises(HTTPException) as refused:
            await review.accept(_db, actor_of(db, world, "owner"), horse, "owner", body, "who-0001")
        return refused.value.status_code
    assert run(db, steps) == 403


# ---------------- the editor attach ----------------

ATTACH = "/api/editor-commands/document_editor_upload/attach"


def attach_scenario(monkeypatch, fn):
    from unittest.mock import AsyncMock
    from routes import horse_documents as routes
    from test_private_attachments_custody import scenario, setup_file

    async def go(c, db, actor):
        actor["role"] = "horse_owner"
        await db.horses.insert_one({"id": "horse", "barn_id": "barn", "owner_id": "author", "name": "Valencia"})
        await db.users.insert_one(dict(actor))
        c._transport.app.include_router(routes.build_router(db=db, get_current_user=lambda: actor), prefix="/api")
        monkeypatch.setattr(routes.audit, "record", AsyncMock())

        async def attach(key, **data):
            opened, attachment, *_ = await setup_file(c, "document_editor_upload", "horse", source="everyday-editor:v1")
            return await c.post(ATTACH, json={"request_id": key, "base_version": "new", "data": {
                "kind": "coggins_eia", "private_draft_id": opened["draft_id"], "private_attachment_id": attachment, **data},
                "context": {"subject_id": "horse", "source_version": "everyday-editor:v1"}})
        await fn(attach, db)
    scenario(go)


def test_off_the_editor_attach_takes_what_it_takes_today_and_refuses_expiry(monkeypatch):
    async def run_(attach, db):
        assert (await attach("attach-off-1", expiry="unknown")).status_code == 422
        plain = await attach("attach-off-2")
        assert plain.status_code == 200, plain.text
        row = await db.horse_documents.find_one({"id": plain.json()["result"]["id"]})
        assert "review" not in row and "expiry" not in row and row["status"] == "uploaded"
    attach_scenario(monkeypatch, run_)


def test_on_the_editor_attach_gives_its_dates_and_awaits_review(monkeypatch):
    monkeypatch.setenv(review.ENV, "1")

    async def run_(attach, db):
        assert (await attach("attach-on-1")).status_code == 422                                   # no dates
        assert (await attach("attach-on-2", issued_at=ISSUED)).status_code == 422                 # no expiry either way
        done = await attach("attach-on-3", issued_at=ISSUED, expiry="unknown")
        assert done.status_code == 200, done.text
        row = await db.horse_documents.find_one({"id": done.json()["result"]["id"]})
        assert row["review"] == {"state": "awaiting"} and row["expiry"] == "unknown" and row["status"] == "uploaded"
    attach_scenario(monkeypatch, run_)
