"""G1 WS-E documents (ES-FEAT-DOCUMENTS-006 requests, -009 decline, -010
expiration, -011 revocation, -012 correction) on the A9 plumbing. In-process
with the CI MongoDB and the local storage stub."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import PDF, _upload, world  # noqa: E402,F401,F811


def test_request_decline_correction_and_revocation(client, world):  # noqa: F811
    db, hid = world["db"], world["hid"]
    owner, mgr, other, prov = world["owner"], world["mgr"], world["other"], world["prov"]

    # the barn asks for a CVI; the owner is told; a second open request for the same kind is refused
    assert client.post(f"/api/horses/{hid}/document-requests", headers=owner, json={"kind": "cvi"}).status_code == 403
    asked = client.post(f"/api/horses/{hid}/document-requests", headers=mgr, json={"kind": "cvi", "note": "Needed for the show", "due_date": "2026-10-05"})
    assert asked.status_code == 201, asked.text
    rid = asked.json()["id"]
    assert client.post(f"/api/horses/{hid}/document-requests", headers=mgr, json={"kind": "cvi"}).status_code == 409
    assert [n["user_id"] for n in db.notifications.find({"event_type": "document.requested"})] == [world["owner_id"]]
    listing = client.get(f"/api/horses/{hid}/documents", headers=owner).json()
    assert listing["requests"][0]["status"] == "open" and listing["can_correct"] is True and listing["can_request"] is False
    assert client.get(f"/api/horses/{hid}/documents", headers=mgr).json()["can_request"] is True

    # the owner's CVI upload fulfils the request and the managers are told
    # Relative to today, well outside the 30-day expiring-soon window (a fixed
    # "2026-12-01" turned expiring_soon on 1 Nov 2026 and failed every gate).
    cvi_expires = (datetime.now(timezone.utc) + timedelta(days=200)).date().isoformat()
    cvi = _upload(client, owner, hid, kind="cvi", expires_at=cvi_expires)
    assert cvi["request_id"] == rid and cvi["expiry_state"] == "valid"
    assert db.horse_document_requests.find_one({"id": rid})["status"] == "fulfilled"
    assert db.notifications.count_documents({"event_type": "document.request_fulfilled"}) >= 1

    # decline: staff only, reason required; the owner is told; the request reopens
    assert client.post(f"/api/horses/{hid}/documents/{cvi['id']}/decline", headers=owner, json={"reason": "x"}).status_code == 403
    assert client.post(f"/api/horses/{hid}/documents/{cvi['id']}/decline", headers=mgr, json={"reason": " "}).status_code == 422
    declined = client.post(f"/api/horses/{hid}/documents/{cvi['id']}/decline", headers=mgr, json={"reason": "Illegible scan"})
    assert declined.status_code == 200 and declined.json()["status"] == "declined" and declined.json()["decline_reason"] == "Illegible scan"
    assert db.horse_document_requests.find_one({"id": rid})["status"] == "open"
    assert db.notifications.count_documents({"event_type": "document.declined", "user_id": world["owner_id"]}) == 1
    assert client.get(f"/api/horses/{hid}/documents", headers=other).status_code == 404
    # a declined document is still listed (with its reason) and readable
    rows = {d["id"]: d for d in client.get(f"/api/horses/{hid}/documents", headers=owner).json()["items"]}
    assert rows[cvi["id"]]["status"] == "declined"
    assert client.get(f"/api/horses/{hid}/documents/{cvi['id']}/download", headers=mgr).status_code == 200

    # correction: a new upload replaces the declined one with a reason; the old one becomes history
    r = client.post(f"/api/horses/{hid}/documents/upload-intent", headers=owner, json={**PDF, "kind": "cvi", "supersedes_document_id": cvi["id"]})
    assert r.status_code == 422  # reason required
    r = client.post(f"/api/horses/{hid}/documents/upload-intent", headers=owner, json={**PDF, "kind": "cvi", "supersedes_document_id": cvi["id"], "correction_reason": "Rescanned at 300 dpi"})
    assert r.status_code == 201, r.text
    new_doc = r.json()["document"]
    assert new_doc["supersedes_document_id"] == cvi["id"]
    c = client.post(f"/api/horses/{hid}/documents/{new_doc['id']}/confirm", headers=owner, json={"byte_size": PDF["byte_size"]})
    assert c.status_code == 200 and c.json()["request_id"] == rid
    old = db.horse_documents.find_one({"id": cvi["id"]})
    assert old["status"] == "superseded" and old["superseded_by_document_id"] == new_doc["id"]
    after = client.get(f"/api/horses/{hid}/documents", headers=mgr).json()
    assert cvi["id"] not in {d["id"] for d in after["items"]} and [h["id"] for h in after["history"]] == [cvi["id"]]
    assert after["requests"][0]["status"] == "fulfilled"

    # revocation: the provider may not; the owner may, with a reason; it is no longer served and the managers are told
    assert client.post(f"/api/horses/{hid}/documents/{new_doc['id']}/revoke", headers=prov, json={"reason": "x"}).status_code == 403
    assert client.post(f"/api/horses/{hid}/documents/{new_doc['id']}/revoke", headers=owner, json={"reason": ""}).status_code == 422
    revoked = client.post(f"/api/horses/{hid}/documents/{new_doc['id']}/revoke", headers=owner, json={"reason": "Wrong horse on the certificate"})
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked" and revoked.json()["revoked_by_role"] == "owner"
    assert client.get(f"/api/horses/{hid}/documents/{new_doc['id']}/download", headers=mgr).status_code == 409
    assert db.notifications.count_documents({"event_type": "document.revoked"}) >= 1
    assert client.post(f"/api/horses/{hid}/documents/{new_doc['id']}/revoke", headers=owner, json={"reason": "again"}).status_code == 409
    assert {a["action"] for a in db.audit_log.find({"resource_type": {"$in": ["horse_document", "horse_document_request"]}})} >= {
        "horse.document.requested", "horse.document.declined", "horse.document.revoked", "horse.document.uploaded"}

    # cancelling a request needs a reason and only works while it is open
    again = client.post(f"/api/horses/{hid}/document-requests", headers=mgr, json={"kind": "vaccination_certificate"}).json()
    assert client.post(f"/api/horses/{hid}/document-requests/{again['id']}/cancel", headers=mgr, json={"reason": ""}).status_code == 422
    assert client.post(f"/api/horses/{hid}/document-requests/{again['id']}/cancel", headers=mgr, json={"reason": "Not needed after all"}).json()["status"] == "cancelled"
    assert client.post(f"/api/horses/{hid}/document-requests/{again['id']}/cancel", headers=mgr, json={"reason": "x"}).status_code == 409


def test_expiry_states_sweep_once_and_the_expiring_list(client, world):  # noqa: F811
    db, hid = world["db"], world["hid"]
    owner, mgr, prov = world["owner"], world["mgr"], world["prov"]
    today = datetime.now(timezone.utc)
    soon = _upload(client, owner, hid, kind="coggins_eia", expires_at=(today + timedelta(days=10)).date().isoformat())
    gone = _upload(client, owner, hid, kind="vaccination_certificate", expires_at=(today - timedelta(days=2)).date().isoformat())
    fine = _upload(client, owner, hid, kind="cvi", expires_at=(today + timedelta(days=200)).date().isoformat())
    assert (soon["expiry_state"], gone["expiry_state"], fine["expiry_state"]) == ("expiring_soon", "expired", "valid")

    assert client.post("/api/documents/expiring/sweep", headers=owner).status_code == 403
    first = client.post("/api/documents/expiring/sweep", headers=mgr)
    assert first.status_code == 200 and first.json() == {"expiring_soon": 1, "expired": 1}
    assert client.post("/api/documents/expiring/sweep", headers=mgr).json() == {"expiring_soon": 0, "expired": 0}  # once each
    told = list(db.notifications.find({"event_type": {"$in": ["document.expiring_soon", "document.expired"]}}))
    assert {n["user_id"] for n in told} >= {world["owner_id"]} and any("expires soon" in n["title"] for n in told) and any("expired" in n["title"] for n in told)

    listed = client.get("/api/documents/expiring?days=60", headers=mgr)
    assert listed.status_code == 200 and [d["id"] for d in listed.json()["documents"]] == [gone["id"], soon["id"]]
    assert client.get("/api/documents/expiring", headers=owner).status_code == 403
    assert client.get("/api/documents/expiring", headers=prov).status_code == 403
