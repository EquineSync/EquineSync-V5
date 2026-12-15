"""Service Provider Premium — document uploads (core/provider_documents.py,
routes/provider_documents.py).

Access controls are the half of the founder's constraint tests can prove:
the capability gate refuses every plan while ``document_uploads`` is
unverified; once the founder flips it (simulated here by extending
VERIFIED_CAPABILITIES for one test), uploads are grant-scoped, reads are
short-lived signed URLs, the storage key never appears in a response, the
facility sees a horse's documents under health:read, and providers never
see the barn-wide route. Storage itself is proved on Gate D, not here.
"""
from __future__ import annotations

import json

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_service_provider_premium_entitlements import (  # noqa: E402
    FREE, PREMIUM, _DB, _capture_audit, _grant, _sub_row,
)
from test_service_provider_premium_readiness import _Coll, _Cursor, _matches, _provider  # noqa: E402

from core import provider_documents as pdocs  # noqa: E402
from core import provider_entitlements as pe  # noqa: E402
from routes.provider_documents import build_router  # noqa: E402
from storage import UploadIntent  # noqa: E402


class _DocColl(_Coll):
    """The readiness _Coll plus update_one and the ``archived_at`` $exists
    clause the document queries use."""

    def find(self, query=None, projection=None):
        q = dict(query or {})
        archived = q.pop("archived_at", None)
        rows = self.rows
        if isinstance(archived, dict) and "$exists" in archived:
            rows = [r for r in rows if (r.get("archived_at") is not None) == bool(archived["$exists"])]
        return _Cursor([r for r in rows if _matches(r, q)])

    async def update_one(self, query, update, upsert=False):
        assert not upsert, "This local fixture does not model upserts"
        for row in self.rows:
            remaining = dict(query or {})
            conditional_match = True
            for key, expected in list(remaining.items()):
                if isinstance(expected, dict) and ("$exists" in expected or "$eq" in expected):
                    assert set(expected) <= {"$exists", "$eq"}, "Unsupported conditional filter"
                    if "$exists" in expected and (key in row) != expected["$exists"]:
                        conditional_match = False
                    if "$eq" in expected and row.get(key) != expected["$eq"]:
                        conditional_match = False
                    remaining.pop(key)
            if conditional_match and _matches(row, remaining):
                before = dict(row)
                for k, v in (update.get("$set") or {}).items():
                    row[k] = v
                return SimpleNamespace(acknowledged=True, matched_count=1, modified_count=int(row != before))
        return SimpleNamespace(acknowledged=True, matched_count=0, modified_count=0)


class _DocDB(_DB):
    def __init__(self):
        super().__init__()
        self.provider_documents = _DocColl()
        self.horses.rows.append({"id": "horse-9", "barn_id": "barn-1", "name": "Secret"})
        self.horses.rows.append({"id": "horse-b2", "barn_id": "barn-2", "name": "Elsewhere"})


class _Storage:
    def __init__(self):
        self.puts: List[str] = []
        self.reads: List[str] = []

    def name(self) -> str:
        return "stub"

    def prepare_upload(self, *, key: str, mime: str, byte_size: int, ttl_minutes: int = 15) -> UploadIntent:
        self.puts.append(key)
        return UploadIntent(media_id="m1", upload_url=f"https://r2.example/put/{key}", upload_method="PUT",
                            public_url=f"https://cdn.example/{key}", storage_key=key, expires_at="2026-09-09T13:00")

    def prepare_read(self, *, key: str, ttl_minutes: int = 15) -> str:
        self.reads.append(key)
        return f"https://r2.example/get/{key}?sig=short-lived"


@pytest.fixture
def storage(monkeypatch) -> _Storage:
    stub = _Storage()
    monkeypatch.setattr("storage.get_provider", lambda: stub)
    monkeypatch.setattr("core.provider_documents.get_provider", lambda: stub)
    return stub


@pytest.fixture
def verified():
    """The founder's flip after the Gate D storage proof happened on 19 Sep
    2026; the fixture now only asserts the posture the tests below assume."""
    assert "document_uploads" in pe.VERIFIED_CAPABILITIES


PROVIDER = _provider(PREMIUM, subscription_status="active", full_name="Dr. Vale")
OTHER_PROVIDER = {"id": "prov-2", "role": "veterinarian", "barn_id": "barn-1", "email": "other@example.test",
                  "email_verified": True,   # a vet whose inbox is proven (core.config.inbox_proven)
                  "membership_tier": PREMIUM, "subscription_status": "active"}
ADMIN = {"id": "admin-1", "role": "admin", "barn_id": "barn-1", "full_name": "Ada"}
ADMIN_B2 = {"id": "admin-2", "role": "admin", "barn_id": "barn-2"}
OWNER = {"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1"}


def _client(user: Dict[str, Any], db: _DocDB) -> TestClient:
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _premium_db() -> _DocDB:
    db = _DocDB()
    db.subscriptions.rows.append(_sub_row("active"))
    _grant(db)
    return db


INTENT = {"horse_id": "horse-1", "kind": "vet_report", "filename": "../Coggins 2026.pdf",
          "mime_type": "application/pdf", "byte_size": 1024, "title": "Coggins 2026"}


# ---------------------------------------------------------------------------
# The gate, while unverified
# ---------------------------------------------------------------------------

def test_capability_is_locked_for_free_plans_and_refused_for_non_providers(monkeypatch, storage):
    """Verified on 19 Sep 2026: Premium providers are granted; a free-plan
    provider is locked (never disabled_pending_verification), owners and the
    barn-wide facility route keep their refusals."""
    captured = _capture_audit(monkeypatch)
    assert "document_uploads" in pe.VERIFIED_CAPABILITIES
    free_db = _DocDB()
    _grant(free_db)  # the same grant, but no Premium subscription row
    client = _client(_provider(FREE), free_db)
    for call in (
        lambda: client.get("/api/service-provider/documents"),
        lambda: client.post("/api/service-provider/documents/upload-intent", json=INTENT),
        lambda: client.post("/api/service-provider/documents/x/confirm", json={}),
        lambda: client.get("/api/service-provider/documents/x/download"),
        lambda: client.delete("/api/service-provider/documents/x"),
    ):
        r = call()
        assert r.status_code == 403, r.text
        assert r.json()["detail"]["code"] == "premium_required"
        assert r.json()["detail"]["state"] == "locked"
    assert free_db.provider_documents.rows == [] and storage.puts == []
    db = _premium_db()
    assert {c["action"] for c in captured} == {"provider.capability_denied"}
    assert _client(OWNER, db).get("/api/service-provider/documents").status_code == 403
    assert _client(PROVIDER, db).get("/api/service-provider/documents").status_code == 200
    # The facility route works but has nothing to show.
    assert _client(ADMIN, db).get("/api/horses/horse-1/provider-documents").json() == {"items": [], "viewer": "facility"}


# ---------------------------------------------------------------------------
# Once verified: grant-scoped uploads, signed reads, no key leaks
# ---------------------------------------------------------------------------

def test_upload_intent_confirm_read_and_archive_are_grant_scoped_and_audited(monkeypatch, storage, verified):
    captured = _capture_audit(monkeypatch)
    db = _premium_db()
    client = _client(PROVIDER, db)

    # Not granted: 404, nothing minted. Wrong kind / mime / size: rejected first.
    assert client.post("/api/service-provider/documents/upload-intent",
                       json={**INTENT, "horse_id": "horse-9"}).status_code == 404
    assert client.post("/api/service-provider/documents/upload-intent",
                       json={**INTENT, "kind": "selfie"}).status_code == 422
    assert client.post("/api/service-provider/documents/upload-intent",
                       json={**INTENT, "mime_type": "application/zip"}).status_code == 400
    assert client.post("/api/service-provider/documents/upload-intent",
                       json={**INTENT, "byte_size": 21 * 1024 * 1024}).status_code == 400
    assert storage.puts == [] and db.provider_documents.rows == []

    created = client.post("/api/service-provider/documents/upload-intent", json=INTENT)
    assert created.status_code == 201, created.text
    body = created.json()
    doc = body["document"]
    assert doc["status"] == "upload_pending" and doc["horse_name"] == "Comet"
    assert doc["filename"] == "Coggins 2026.pdf"
    assert doc["provider_user_id"] == "prov-1" and doc["title"] == "Coggins 2026"
    assert "storage_key" not in doc and "public_url" not in body["upload"]
    assert body["upload"]["upload_method"] == "PUT"
    assert body["upload"]["upload_url"].startswith("https://r2.example/put/")
    key = storage.puts[0]
    assert key.startswith("barn-1/default/document/") and "provider-prov-1/horse-1/" in key
    assert key.endswith("-Coggins2026.pdf")
    assert db.provider_documents.rows[0]["storage_key"] == key

    # Unconfirmed: no read, hidden from the facility.
    assert client.get(f"/api/service-provider/documents/{doc['id']}/download").status_code == 409
    assert _client(ADMIN, db).get("/api/horses/horse-1/provider-documents").json()["items"] == []

    # Confirm: size must match the intent; sha256 is recorded.
    assert client.post(f"/api/service-provider/documents/{doc['id']}/confirm",
                       json={"byte_size": 999}).status_code == 409
    confirmed = client.post(f"/api/service-provider/documents/{doc['id']}/confirm",
                            json={"byte_size": 1024, "sha256": "A" * 64})
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "uploaded"
    assert confirmed.json()["sha256"] == "a" * 64 and confirmed.json()["uploaded_at"]

    listed = client.get("/api/service-provider/documents").json()
    assert [d["id"] for d in listed["items"]] == [doc["id"]] and listed["kinds"][0] == "vet_report"
    assert "storage_key" not in listed["items"][0]

    read = client.get(f"/api/service-provider/documents/{doc['id']}/download")
    assert read.status_code == 200
    assert read.json()["url"] == f"https://r2.example/get/{key}?sig=short-lived"
    assert read.json()["ttl_minutes"] == 15 and "storage_key" not in read.json()["document"]

    # Another provider, even Premium with a grant on the same horse, sees nothing of it.
    _grant(db, "prov-2")
    other = _client(OTHER_PROVIDER, db)
    assert other.get("/api/service-provider/documents").json()["items"] == []
    assert other.get(f"/api/service-provider/documents/{doc['id']}/download").status_code == 404
    assert other.delete(f"/api/service-provider/documents/{doc['id']}").status_code == 404

    # Archive: gone from the provider's list, kept on the row with archived_at for retention.
    assert client.delete(f"/api/service-provider/documents/{doc['id']}").status_code == 200
    assert client.get("/api/service-provider/documents").json()["items"] == []
    assert client.get(f"/api/service-provider/documents/{doc['id']}/download").status_code == 404
    row = db.provider_documents.rows[0]
    assert row["archived_at"] and row["storage_key"] == key

    actions = [c["action"] for c in captured]
    assert actions.count("provider.document.upload_intent") == 1
    assert actions.count("provider.document.uploaded") == 1
    assert actions.count("provider.document.read") == 1
    assert actions.count("provider.document.archived") == 1
    intent_audit = next(c for c in captured if c["action"] == "provider.document.upload_intent")
    assert intent_audit["metadata"] == {"horse_id": "horse-1", "kind": "vet_report", "mime_type": "application/pdf",
                                        "byte_size": 1024, "capability": "document_uploads"}
    assert "storage_key" not in str(captured)


def test_revoked_grant_hides_documents_and_the_facility_sees_uploaded_ones_only(monkeypatch, storage, verified):
    _capture_audit(monkeypatch)
    db = _premium_db()
    client = _client(PROVIDER, db)
    doc = client.post("/api/service-provider/documents/upload-intent", json=INTENT).json()["document"]
    client.post(f"/api/service-provider/documents/{doc['id']}/confirm", json={})
    pending = client.post("/api/service-provider/documents/upload-intent",
                          json={**INTENT, "filename": "draft.png", "mime_type": "image/png"}).json()["document"]

    # Facility staff in the horse's barn see the uploaded document, not the pending one.
    facility = _client(ADMIN, db)
    items = facility.get("/api/horses/horse-1/provider-documents").json()["items"]
    assert [d["id"] for d in items] == [doc["id"]] and "storage_key" not in items[0]
    opened = facility.get(f"/api/horses/horse-1/provider-documents/{doc['id']}/download")
    assert opened.status_code == 200 and opened.json()["url"].startswith("https://r2.example/get/")
    assert facility.get(f"/api/horses/horse-1/provider-documents/{pending['id']}/download").status_code == 409
    assert facility.get("/api/horses/horse-9/provider-documents").json()["items"] == []

    # Another barn's admin, an owner, and a provider on the barn-wide route: refused.
    assert _client(ADMIN_B2, db).get("/api/horses/horse-1/provider-documents").status_code == 404
    assert _client(OWNER, db).get("/api/horses/horse-1/provider-documents").status_code == 403
    assert _client(PROVIDER, db).get("/api/horses/horse-1/provider-documents").status_code == 403
    vet_staff = {"id": "vet-9", "role": "veterinarian", "barn_id": "barn-1"}
    assert _client(vet_staff, db).get("/api/horses/horse-1/provider-documents").status_code == 403

    # The grant is revoked: the provider no longer lists the document; the facility still does.
    db.horse_provider_assignments.rows[0]["status"] = "revoked"
    assert client.get("/api/service-provider/documents").json()["items"] == []
    assert [d["id"] for d in facility.get("/api/horses/horse-1/provider-documents").json()["items"]] == [doc["id"]]
    assert len(storage.reads) == 1


def test_confirm_pending_intent_rechecks_current_horse_grant(monkeypatch, storage, verified):
    captured = _capture_audit(monkeypatch)
    db = _premium_db()
    client = _client(PROVIDER, db)
    doc = client.post("/api/service-provider/documents/upload-intent", json=INTENT).json()["document"]
    original = dict(db.provider_documents.rows[0])
    db.horse_provider_assignments.rows[0]["status"] = "revoked"
    response = client.post(f"/api/service-provider/documents/{doc['id']}/confirm", json={})
    assert response.status_code == 404, response.text
    assert db.provider_documents.rows == [original]
    assert original["status"] == "upload_pending" and original["uploaded_at"] is None
    _grant(db, "prov-2")
    other = _client(OTHER_PROVIDER, db).post(f"/api/service-provider/documents/{doc['id']}/confirm", json={})
    assert other.status_code == 404, other.text
    assert db.provider_documents.rows == [original]
    assert _client(ADMIN, db).get("/api/horses/horse-1/provider-documents").json()["items"] == []
    assert len(storage.puts) == 1 and storage.reads == []
    assert "provider.document.uploaded" not in [event["action"] for event in captured]


def test_confirm_authority_lookup_unavailable_preserves_pending_intent(monkeypatch, storage, verified):
    captured = _capture_audit(monkeypatch)
    db = _premium_db()
    client = _client(PROVIDER, db)
    doc = client.post("/api/service-provider/documents/upload-intent", json=INTENT).json()["document"]
    original = dict(db.provider_documents.rows[0])

    def unavailable(*args, **kwargs):
        raise RuntimeError("synthetic barn lookup failure")

    monkeypatch.setattr(db.barns, "find", unavailable)
    response = client.post(f"/api/service-provider/documents/{doc['id']}/confirm", json={})
    assert response.status_code == 503, response.text
    assert db.provider_documents.rows == [original]
    assert len(storage.puts) == 1 and storage.reads == []
    assert "provider.document.uploaded" not in [event["action"] for event in captured]


def test_confirm_rejects_nonpending_or_archived_intent(monkeypatch, storage, verified):
    for state in ("failed", "quarantined", "archived_before", "archived_during"):
        captured = _capture_audit(monkeypatch)
        db = _premium_db()
        client = _client(PROVIDER, db)
        doc = client.post("/api/service-provider/documents/upload-intent", json=INTENT).json()["document"]
        row = db.provider_documents.rows[0]
        if state == "archived_before":
            row["archived_at"] = "2026-10-24T12:00:00+00:00"
        elif state == "archived_during":
            update_one = db.provider_documents.update_one

            async def archive_then_update(query, update, upsert=False):
                row["archived_at"] = "2026-10-24T12:00:00+00:00"
                return await update_one(query, update, upsert=upsert)

            monkeypatch.setattr(db.provider_documents, "update_one", archive_then_update)
        else:
            row["status"] = state
        expected = dict(row)
        if state == "archived_during":
            expected["archived_at"] = "2026-10-24T12:00:00+00:00"
        response = client.post(f"/api/service-provider/documents/{doc['id']}/confirm", json={})
        assert response.status_code == (404 if state.startswith("archived") else 409), response.text
        assert row == expected
        assert row["uploaded_at"] is None and row["sha256"] is None
        assert "provider.document.uploaded" not in [event["action"] for event in captured]
    assert len(storage.puts) == 4 and storage.reads == []


def test_confirm_conditional_update_preserves_concurrently_changed_source(monkeypatch, storage, verified):
    changes = {"storage_key": "other-object", "storage_provider": "other-provider", "horse_id": "horse-9",
               "barn_id": "barn-2", "byte_size": 2048, "mime_type": "image/png", "title": "Corrected title"}
    for field, value in changes.items():
        captured = _capture_audit(monkeypatch)
        db = _premium_db()
        client = _client(PROVIDER, db)
        doc = client.post("/api/service-provider/documents/upload-intent", json=INTENT).json()["document"]
        row = db.provider_documents.rows[0]
        original = dict(row)
        update_one = db.provider_documents.update_one
        matches = []

        async def change_then_update(query, update, upsert=False):
            row[field] = value
            result = await update_one(query, update, upsert=upsert)
            matches.append(result.matched_count)
            return result

        monkeypatch.setattr(db.provider_documents, "update_one", change_then_update)
        response = client.post(f"/api/service-provider/documents/{doc['id']}/confirm",
                               json={"byte_size": 1024, "sha256": "a" * 64})
        assert response.status_code in (404, 409), response.text
        assert matches == [0]
        assert row == {**original, field: value}
        assert row["status"] == "upload_pending" and row["uploaded_at"] is None and row["sha256"] is None
        assert "provider.document.uploaded" not in [event["action"] for event in captured]
    assert len(storage.puts) == len(changes) and storage.reads == []


def test_confirm_concurrent_same_result_keeps_first_persisted_publication(monkeypatch, storage, verified):
    _capture_audit(monkeypatch)
    db = _premium_db()
    client = _client(PROVIDER, db)
    doc = client.post("/api/service-provider/documents/upload-intent", json=INTENT).json()["document"]
    stamps = iter(("2026-10-24T12:00:00+00:00", "2026-10-24T12:00:01+00:00"))
    monkeypatch.setattr(pdocs, "_now_iso", lambda: next(stamps))
    update_one = db.provider_documents.update_one
    winners, matches = [], []

    async def track_update(query, update, upsert=False):
        result = await update_one(query, update, upsert=upsert)
        matches.append((result.matched_count, result.modified_count))
        return result

    async def competitor_first(query, update, upsert=False):
        monkeypatch.setattr(db.provider_documents, "update_one", track_update)
        winners.append(await pdocs.confirm_upload(db, PROVIDER, doc["id"], byte_size=1024, sha256="a" * 64))
        return await track_update(query, update, upsert=upsert)

    monkeypatch.setattr(db.provider_documents, "update_one", competitor_first)
    response = client.post(f"/api/service-provider/documents/{doc['id']}/confirm",
                           json={"byte_size": 1024, "sha256": "A" * 64})
    assert response.status_code == 200, response.text
    assert matches == [(1, 1), (0, 0)]
    assert response.json() == winners[0] == pdocs.safe_document(db.provider_documents.rows[0])
    assert response.json()["uploaded_at"] == "2026-10-24T12:00:01+00:00"
    assert len(db.provider_documents.rows) == 1 and len(storage.puts) == 1 and storage.reads == []


def test_confirm_changed_metadata_is_not_same_result_replay(monkeypatch, storage, verified):
    _capture_audit(monkeypatch)
    db = _premium_db()
    client = _client(PROVIDER, db)
    doc = client.post("/api/service-provider/documents/upload-intent", json=INTENT).json()["document"]
    url = f"/api/service-provider/documents/{doc['id']}/confirm"
    first = client.post(url, json={"byte_size": 1024, "sha256": "A" * 64})
    assert first.status_code == 200, first.text
    stored = dict(db.provider_documents.rows[0])
    for payload in ({"byte_size": 999}, {"sha256": "b" * 64}):
        response = client.post(url, json=payload)
        assert response.status_code == 409, response.text
        assert db.provider_documents.rows == [stored]
    for payload in ({}, {"byte_size": 1024, "sha256": "A" * 64}):
        response = client.post(url, json=payload)
        assert response.status_code == 200 and response.json() == first.json()
        assert db.provider_documents.rows == [stored]
    assert len(storage.puts) == 1 and storage.reads == []


def test_confirm_lost_write_ack_reconciles_same_document(monkeypatch, storage, verified):
    for failure in ("lost", "false", "missing"):
        captured = _capture_audit(monkeypatch)
        db = _premium_db()
        client = _client(PROVIDER, db)
        doc = client.post("/api/service-provider/documents/upload-intent", json=INTENT).json()["document"]
        url = f"/api/service-provider/documents/{doc['id']}/confirm"
        update_one = db.provider_documents.update_one
        writes = []

        async def land_without_ack(query, update, upsert=False):
            result = await update_one(query, update, upsert=upsert)
            writes.append((result.matched_count, result.modified_count))
            if failure == "lost":
                raise TimeoutError("synthetic lost acknowledgement after applied write")
            if failure == "false":
                return SimpleNamespace(acknowledged=False, matched_count=1, modified_count=1)
            return SimpleNamespace(matched_count=1, modified_count=1)

        monkeypatch.setattr(db.provider_documents, "update_one", land_without_ack)
        payload = {"byte_size": 1024, "sha256": "a" * 64}
        uncertain = client.post(url, json=payload)
        assert uncertain.status_code == 503, uncertain.text
        assert writes == [(1, 1)]  # no automatic retry or recovery in the first request
        stored = dict(db.provider_documents.rows[0])
        assert stored["status"] == "uploaded" and stored["uploaded_at"]
        assert "provider.document.uploaded" not in [event["action"] for event in captured]
        # A separate explicit request recovers the persisted result without writing.
        recovered = client.post(url, json=payload)
        assert recovered.status_code == 200 and recovered.json() == pdocs.safe_document(stored)
        assert writes == [(1, 1)] and db.provider_documents.rows == [stored]
        db.horse_provider_assignments.rows[0]["status"] = "revoked"
        denied = client.post(url, json=payload)
        assert denied.status_code == 404, denied.text
        assert writes == [(1, 1)] and db.provider_documents.rows == [stored]
        assert [event["action"] for event in captured].count("provider.document.uploaded") == 1
    assert len(storage.puts) == 3 and storage.reads == []


# ---------------------------------------------------------------------------
# The constraint, as code and docs
# ---------------------------------------------------------------------------

def test_document_uploads_is_verified_with_its_gate_ui_and_proof_recorded():
    assert "document_uploads" in pe.VERIFIED_CAPABILITIES
    evidence = json.loads((ROOT / "docs" / "evidence" / "storage-proof-20260919T112426Z.json").read_text(encoding="utf-8"))
    assert evidence["result"] == "PASS" and evidence["bucket"] == "equinesync-media"
    assert [s["step"] for s in evidence["steps"]] == [
        "prepare_upload", "put_object", "signed_read", "unsigned_public_url", "delete_object"]
    assert evidence["steps"][2]["sha256_match"] is True and evidence["steps"][3]["http"] == 403
    runbook = (ROOT / "docs" / "STORAGE_PROOF_RUNBOOK.md").read_text(encoding="utf-8")
    assert "storage_app_proof.py" in runbook and "## 5. Results" in runbook
    assert pe.PREMIUM_CAPABILITIES["document_uploads"].startswith("Provider document uploads")
    route_src = (BACKEND / "routes" / "provider_documents.py").read_text(encoding="utf-8")
    # Five document routes, plus the FF-26-R006 handoff route a provider
    # creates with (listing and withdrawing need no Premium, so a lapsed plan
    # can still see and pull back what was shared).
    assert route_src.count("await _gate(user, request") == 6
    # FD-2026-09-09-28 (G1 A8): the owner reads too, so the facility check runs
    # inside _facility_horse after the owner is recognised.
    assert 'require_permission(user, HEALTH_READ)' in route_src and 'is_owner_of(user, horse)' in route_src
    ui_src = (ROOT / "frontend" / "src" / "features" / "dashboards" / "ServiceProviderDashboard.jsx").read_text(
        encoding="utf-8")
    for needle in ("capabilities.document_uploads", "provider-documents-locked", "not yet available",
                   'usePrivateAttachments({adapter:"provider_document_editor"', 'await files.sync()', 'editor.execute("attach"', 'private_attachment_id:selected.attachment_id',
                   "Archive"):
        assert needle in ui_src, needle
    doc = (ROOT / "docs" / "SERVICE_PROVIDER_PREMIUM_READINESS.md").read_text(encoding="utf-8")
    assert "Verified 19 September 2026: `document_uploads`" in doc and "Gate D" in doc
    storage_src = (BACKEND / "storage.py").read_text(encoding="utf-8")
    assert storage_src.count("def prepare_read(") == 3 and '"get_object"' in storage_src
    lifespan = (BACKEND / "core" / "lifespan.py").read_text(encoding="utf-8")
    assert "await ensure_provider_document_indexes(db)" in lifespan
    server = (BACKEND / "server.py").read_text(encoding="utf-8")
    assert "build_provider_documents_router(" in server
    assert pdocs.SAFE_FIELDS and "storage_key" not in pdocs.SAFE_FIELDS and "storage_provider" not in pdocs.SAFE_FIELDS
