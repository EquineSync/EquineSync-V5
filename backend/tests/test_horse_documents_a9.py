"""G1 A9: owner horse documents (D-V11, FD-2026-09-20-12).

Coggins/EIA, CVIs and vaccination certificates are the owner's documents:
uploaded by the owner or a granted provider on the owner's behalf, read by
the owner, the facility's staff with health:read and the granted provider,
archived by the owner only, never Premium-gated, and never a lab report.
In-process against the real app with the CI MongoDB and the local storage stub.
"""
from __future__ import annotations

import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
from _signup_fixtures import signup_fields  # noqa: E402

TAG = "_a9_test"
PDF = {"filename": "coggins-2026.pdf", "mime_type": "application/pdf", "byte_size": 12345}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _signup(client, role="horse_owner"):
    email = f"a9_{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/signup", json={"email": email, "password": "securepass1", "full_name": f"A9 {role}",
                                              "role": role, **signup_fields(role)})
    assert r.status_code == 200, r.text
    return r.json()


def _place(db, user_id, bid, role, **extra):
    db.users.update_one({"id": user_id}, {"$set": {"barn_id": bid, "role": role, "role_status": "active", TAG: True, **extra}})


@pytest.fixture
def world(client, isolated_app_database):
    db = isolated_app_database
    bid = f"barn_a9_{uuid.uuid4().hex[:8]}"
    db.barns.insert_one({"id": bid, "name": "A9 Barn", "status": "active", TAG: True})
    db.barn.insert_one({"id": bid, "name": "A9 Barn", TAG: True})
    owner = _signup(client); _place(db, owner["user"]["id"], bid, "horse_owner")
    other = _signup(client); _place(db, other["user"]["id"], bid, "horse_owner")
    mgr = _signup(client); _place(db, mgr["user"]["id"], bid, "barn_manager")
    prov = _signup(client, "service_provider"); _place(db, prov["user"]["id"], bid, "service_provider")
    hid = f"horse_a9_{uuid.uuid4().hex[:8]}"
    db.horses.insert_one({"id": hid, "barn_id": bid, "name": "Paper", "status": "active", "owner_id": owner["user"]["id"],
                          TAG: True, "created_at": _iso(datetime.now(timezone.utc))})
    db.horse_provider_assignments.insert_one({"id": f"grant_{uuid.uuid4().hex[:8]}", "horse_id": hid, "barn_id": bid,
                                              "provider_user_id": prov["user"]["id"], "status": "active",
                                              "category": "farrier", TAG: True})
    h = lambda s: {"Authorization": f"Bearer {s['token']}"}  # noqa: E731
    yield {"db": db, "bid": bid, "hid": hid, "owner": h(owner), "other": h(other), "mgr": h(mgr), "prov": h(prov),
           "owner_id": owner["user"]["id"], "prov_id": prov["user"]["id"]}


def _upload(client, headers, hid, **body):
    r = client.post(f"/api/horses/{hid}/documents/upload-intent", json={**PDF, "kind": "coggins_eia", **body}, headers=headers)
    assert r.status_code == 201, r.text
    doc = r.json()["document"]
    assert r.json()["upload"]["upload_method"] == "STUB"
    c = client.post(f"/api/horses/{hid}/documents/{doc['id']}/confirm", json={"byte_size": PDF["byte_size"]}, headers=headers)
    assert c.status_code == 200, c.text
    return c.json()


def test_owner_uploads_a_certificate_and_every_permitted_reader_sees_it(client, world):
    db, hid = world["db"], world["hid"]
    # Dates relative to today, so the certificate never drifts into the expiring-soon window.
    today = datetime.now(timezone.utc).date()
    issued, expires = (today - timedelta(days=90)).isoformat(), (today + timedelta(days=275)).isoformat()
    doc = _upload(client, world["owner"], hid, title="Coggins", issued_at=issued, expires_at=expires, issuer="State Lab")
    assert doc["status"] == "uploaded" and doc["uploaded_by_role"] == "owner" and doc["owner_user_id"] == world["owner_id"]
    assert doc["kind_label"] == "Coggins / EIA result" and doc["expires_at"] == expires
    assert doc["issuer"] == "State Lab" and doc["issuer_entry"] == "typed"
    assert "storage_key" not in doc and "upload_url" not in doc
    # owner, facility manager and the granted provider list it; another owner in the barn does not
    for who, viewer, can_upload, can_archive in (("owner", "owner", True, True), ("mgr", "facility", False, False), ("prov", "provider", True, False)):
        r = client.get(f"/api/horses/{hid}/documents", headers=world[who])
        assert r.status_code == 200, (who, r.text)
        body = r.json()
        assert [d["id"] for d in body["items"]] == [doc["id"]], who
        assert body["viewer"] == viewer and body["can_upload"] is can_upload and body["can_archive"] is can_archive
    assert client.get(f"/api/horses/{hid}/documents", headers=world["other"]).status_code == 404
    # reads are short-lived signed URLs, audited with the viewer class
    for who in ("owner", "mgr", "prov"):
        r = client.get(f"/api/horses/{hid}/documents/{doc['id']}/download", headers=world[who])
        assert r.status_code == 200 and r.json()["url"] and r.json()["ttl_minutes"] == 15, who
    viewers = sorted(a["metadata"]["viewer"] for a in db.audit_log.find({"action": "horse.document.read", "resource_id": doc["id"]}))
    assert viewers == ["facility", "owner", "provider"]
    assert client.get(f"/api/horses/{hid}/documents/{doc['id']}/download", headers=world["other"]).status_code == 404


def test_provider_uploads_on_the_owners_behalf_and_only_the_owner_archives(client, world):
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["prov"], hid, kind="vaccination_certificate", title="Spring vaccinations")
    assert doc["uploaded_by_role"] == "provider" and doc["uploaded_by_user_id"] == world["prov_id"]
    assert doc["owner_user_id"] == world["owner_id"], "the document belongs to the owner, not the uploader"
    # the facility cannot add one; a provider cannot remove one; the owner can
    r = client.post(f"/api/horses/{hid}/documents/upload-intent", json={**PDF, "kind": "cvi"}, headers=world["mgr"])
    assert r.status_code == 403
    assert client.delete(f"/api/horses/{hid}/documents/{doc['id']}", headers=world["prov"]).status_code == 403
    assert client.delete(f"/api/horses/{hid}/documents/{doc['id']}", headers=world["mgr"]).status_code == 403
    gone = client.delete(f"/api/horses/{hid}/documents/{doc['id']}", headers=world["owner"])
    assert gone.status_code == 200 and gone.json()["archived_at"]
    assert client.get(f"/api/horses/{hid}/documents", headers=world["owner"]).json()["items"] == []
    assert client.get(f"/api/horses/{hid}/documents/{doc['id']}/download", headers=world["owner"]).status_code == 404
    row = db.horse_documents.find_one({"id": doc["id"]})
    assert row["archived_at"] and row["storage_key"], "retention removes the object first, then the row"
    assert db.audit_log.count_documents({"action": "horse.document.archived", "resource_id": doc["id"]}) == 1


def test_gate_b_material_and_bad_files_are_refused_and_confirm_is_the_uploaders(client, world):
    hid = world["hid"]
    for kind in ("lab_result", "imaging", "vet_report"):
        r = client.post(f"/api/horses/{hid}/documents/upload-intent", json={**PDF, "kind": kind}, headers=world["owner"])
        assert r.status_code == 422 and "veterinary record" in r.text, kind
    r = client.post(f"/api/horses/{hid}/documents/upload-intent", json={**PDF, "kind": "coggins_eia", "mime_type": "application/zip"}, headers=world["owner"])
    assert r.status_code == 400
    r = client.post(f"/api/horses/{hid}/documents/upload-intent", json={**PDF, "kind": "coggins_eia", "byte_size": 50 * 1024 * 1024}, headers=world["owner"])
    assert r.status_code == 400
    r = client.post(f"/api/horses/{hid}/documents/upload-intent", json={**PDF, "kind": "cvi", "issued_at": "yesterday"}, headers=world["owner"])
    assert r.status_code == 422
    # a pending intent is visible to its uploader only, and only the uploader confirms it
    intent = client.post(f"/api/horses/{hid}/documents/upload-intent", json={**PDF, "kind": "cvi"}, headers=world["owner"]).json()["document"]
    assert intent["status"] == "upload_pending"
    assert [d["id"] for d in client.get(f"/api/horses/{hid}/documents", headers=world["owner"]).json()["items"]] == [intent["id"]]
    assert client.get(f"/api/horses/{hid}/documents", headers=world["mgr"]).json()["items"] == []
    assert client.get(f"/api/horses/{hid}/documents/{intent['id']}/download", headers=world["owner"]).status_code == 409
    assert client.post(f"/api/horses/{hid}/documents/{intent['id']}/confirm", json={}, headers=world["prov"]).status_code == 403
    bad = client.post(f"/api/horses/{hid}/documents/{intent['id']}/confirm", json={"byte_size": 1}, headers=world["owner"])
    assert bad.status_code == 409
    ok = client.post(f"/api/horses/{hid}/documents/{intent['id']}/confirm", json={"byte_size": PDF["byte_size"], "sha256": "a" * 64}, headers=world["owner"])
    assert ok.status_code == 200 and ok.json()["sha256"] == "a" * 64
    # no Premium gate anywhere: the provider is on no plan and still uploaded above


def test_sharing_a_stored_document_is_audited(client, world):
    """FF-31-R006: the signed link a share hands out is a bearer link until it expires, so making one is on the record."""
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid)
    shared = client.post(f"/api/horses/{hid}/documents/{doc['id']}/share", headers=world["owner"])
    assert shared.status_code == 200 and shared.json()["url"]
    rows = list(db.audit_log.find({"action": "horse.document.share", "resource_id": doc["id"]}))
    assert len(rows) == 1
    assert rows[0]["actor_user_id"] == world["owner_id"] and rows[0]["barn_id"] == world["bid"]
    assert rows[0]["metadata"]["link"] == "signed_storage_url" and rows[0]["metadata"]["viewer"] == "owner"
    assert shared.json()["url"] not in str(rows[0])
