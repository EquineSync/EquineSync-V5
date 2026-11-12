"""FD11 follow-up (lead, 12 Nov 2026): where a previous owner's name is withheld from this horse's readers (they were a
minor, or acted for one), so is the document's filename, which is typed text too ("Emma_coggins.pdf"). A download of
such a document is saved under a neutral name: what it is and when it arrived. Anyone else's filename is kept.
The real app over a real MongoDB; synthetic people only.
"""
from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import quote

from storage import LocalDevStorage

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import PDF, _upload, world  # noqa: E402,F401
from test_horse_documents_previous_owner import _listed, _sell, sale  # noqa: E402,F401

STORED = "Emma_coggins.pdf"


@pytest.fixture
def protected_bytes(monkeypatch):
    """The private copy a protected document is served from; its stored name is what the person typed."""
    async def raw_file(db, draft_id, attachment_id):
        return {"type": "application/pdf", "name": STORED}, b"%PDF-1.4 synthetic"
    monkeypatch.setattr("core.recovery_attachments.raw_file", raw_file)


def _protect(db, doc_id):
    db.horse_documents.update_one({"id": doc_id}, {"$set": {"storage_provider": "protected_recovery", "filename": STORED,
                                                            "private_draft_id": "draft-1", "private_attachment_id": "att-1"}})


def _row(client, headers, hid, doc_id):
    return next(d for d in _listed(client, headers, hid).json()["items"] if d["id"] == doc_id)


def _saved_as(response):
    assert response.status_code == 200, response.text
    return response.headers["content-disposition"]


def _neutral(db, doc_id):
    row = db.horse_documents.find_one({"id": doc_id})
    return f"Coggins-EIA-result-{row['uploaded_at'][:10]}.pdf"


def _share_and_read(client, headers, hid, doc_id, reader):
    made = client.post(f"/api/horses/{hid}/documents/{doc_id}/share", headers=headers)
    assert made.status_code == 200, made.text
    # The link is read by whoever it was given to; the route needs a signed-in reader (as the share tests use it).
    return client.get("/api/shared-horse-document/" + made.json()["url"].rsplit("/", 1)[-1], headers=reader)


def test_a_minor_sellers_filename_never_reaches_the_buyer(client, sale, protected_bytes):
    db, hid = sale["db"], sale["hid"]
    filed = _upload(client, sale["owner"], hid)
    db.users.update_one({"id": sale["owner_id"]}, {"$set": {"minor_status": "minor_13_to_17"}})
    _sell(db, hid, sale["buyer_id"])
    listed = _listed(client, sale["buyer"], hid)
    doc = next(d for d in listed.json()["items"] if d["id"] == filed["id"])
    assert doc["uploaded_by_name"] is None and doc["filename"] is None
    assert PDF["filename"] not in listed.text
    # (A storage-backed copy is served by the API itself: see the proxy tests below.)
    # A protected copy downloads, or is read through a share link, under a neutral name.
    _protect(db, filed["id"])
    neutral = f"attachment; filename*=UTF-8''{quote(_neutral(db, filed['id']))}"
    assert _saved_as(client.get(f"/api/horses/{hid}/documents/{filed['id']}/download", headers=sale["buyer"])) == neutral
    assert _saved_as(_share_and_read(client, sale["buyer"], hid, filed["id"], sale["mgr"])) == neutral
    assert STORED not in _listed(client, sale["buyer"], hid).text


def test_an_adult_previous_owners_filename_stays(client, sale, protected_bytes):
    db, hid = sale["db"], sale["hid"]
    filed = _upload(client, sale["owner"], hid)
    _sell(db, hid, sale["buyer_id"])
    doc = _row(client, sale["buyer"], hid, filed["id"])
    assert doc["filed_by_previous_owner"] is True and doc["filename"] == PDF["filename"]
    _protect(db, filed["id"])
    kept = f"attachment; filename*=UTF-8''{quote(STORED)}"
    assert _saved_as(client.get(f"/api/horses/{hid}/documents/{filed['id']}/download", headers=sale["buyer"])) == kept
    assert _saved_as(_share_and_read(client, sale["buyer"], hid, filed["id"], sale["mgr"])) == kept


def test_the_owner_and_staff_keep_the_filename_on_the_owners_own_rows(client, sale, protected_bytes):
    db, hid = sale["db"], sale["hid"]
    filed = _upload(client, sale["owner"], hid)   # before any sale: the owner's own filing
    for who in ("owner", "mgr"):
        doc = _row(client, sale[who], hid, filed["id"])
        assert doc["filed_by_previous_owner"] is False and doc["filename"] == PDF["filename"], who
    _protect(db, filed["id"])
    assert _saved_as(client.get(f"/api/horses/{hid}/documents/{filed['id']}/download", headers=sale["owner"])) == \
        f"attachment; filename*=UTF-8''{quote(STORED)}"


def test_the_neutral_name_comes_from_nothing_anyone_typed():
    from core.horse_documents import neutral_filename
    row = {"kind": "coggins_eia", "mime_type": "image/jpeg", "uploaded_at": "2026-08-02T10:00:00+00:00",
           "created_at": "2026-08-01T09:00:00+00:00", "issued_at": "1999-01-01", "title": "Emma's Coggins",
           "filename": STORED, "issuer": "Dr Emma"}
    assert neutral_filename(row) == "Coggins-EIA-result-2026-08-02.jpg"
    assert neutral_filename({"kind": "unknown_kind", "created_at": "2026-08-01T09:00:00+00:00"}) == "document-2026-08-01"
    assert neutral_filename({}) == "document"


def test_the_export_manifest_names_no_withheld_file_whether_it_is_served_or_left_out(client, sale, monkeypatch):
    db, hid = sale["db"], sale["hid"]
    served = _upload(client, sale["owner"], hid)
    revoked = _upload(client, sale["owner"], hid, kind="cvi")
    assert client.post(f"/api/horses/{hid}/documents/{revoked['id']}/revoke", json={"reason": "Wrong horse"},
                       headers=sale["owner"]).status_code == 200
    db.users.update_one({"id": sale["owner_id"]}, {"$set": {"minor_status": "minor_13_to_17"}})
    _sell(db, hid, sale["buyer_id"])
    monkeypatch.setattr("core.media_export.enabled", lambda: True)
    manifest = client.get(f"/api/horses/{hid}/documents/export-manifest", headers=sale["buyer"])
    assert manifest.status_code == 200, manifest.text
    body = manifest.json()
    by_id = {e["id"]: e for e in body["included"] + body["omitted"]}
    assert served["id"] in by_id and revoked["id"] in by_id
    assert by_id[served["id"]].get("filename") is None and by_id[revoked["id"]]["filename"] is None


# Lead ruling (12 Nov): a storage-backed row's key, and so any signed link, ends in its filename. Where the filename is
# withheld, the API serves the bytes itself (download and share link), and the export points at that route.

class _ReadingStore(LocalDevStorage):
    """A store that can hand the API an object's bytes; signed links name the key, as R2's do."""
    def __init__(self, content=b"%PDF-1.4 stored", fail=False):
        super().__init__()
        self.content, self.fail, self.fetched = content, fail, []

    def name(self):
        return "fake"

    def prepare_read(self, *, key, ttl_minutes=15):
        return f"https://bucket.invalid/{key}?sig=1"

    async def fetch(self, key):
        self.fetched.append(key)
        if self.fail:
            raise RuntimeError("bucket unreachable")
        return self.content


@pytest.fixture
def reading_store(monkeypatch):
    store = _ReadingStore()
    monkeypatch.setattr("core.horse_documents.get_provider", lambda: store)
    monkeypatch.setattr("core.media_export.get_provider", lambda: store)
    return store


def _storage_backed(db, doc_id):
    db.horse_documents.update_one({"id": doc_id}, {"$set": {"storage_key": f"barn/doc/abc123-{PDF['filename']}"}})


def test_a_withheld_storage_document_is_served_by_the_api_under_a_neutral_name(client, sale, reading_store):
    db, hid = sale["db"], sale["hid"]
    filed = _upload(client, sale["owner"], hid)
    _storage_backed(db, filed["id"])
    db.users.update_one({"id": sale["owner_id"]}, {"$set": {"minor_status": "minor_13_to_17"}})
    _sell(db, hid, sale["buyer_id"])
    neutral = f"attachment; filename*=UTF-8''{quote(_neutral(db, filed['id']))}"
    got = client.get(f"/api/horses/{hid}/documents/{filed['id']}/download", headers=sale["buyer"])
    assert _saved_as(got) == neutral and got.content == b"%PDF-1.4 stored"
    assert PDF["filename"] not in got.text and "bucket.invalid" not in got.text
    made = client.post(f"/api/horses/{hid}/documents/{filed['id']}/share", headers=sale["buyer"])
    assert made.status_code == 200 and "/api/shared-horse-document/" in made.json()["url"]
    assert PDF["filename"] not in made.text and "bucket.invalid" not in made.text
    shared = client.get("/api/shared-horse-document/" + made.json()["url"].rsplit("/", 1)[-1], headers=sale["mgr"])
    assert _saved_as(shared) == neutral and shared.content == b"%PDF-1.4 stored"


def test_an_adult_previous_owners_storage_document_keeps_its_signed_link(client, sale, reading_store):
    db, hid = sale["db"], sale["hid"]
    filed = _upload(client, sale["owner"], hid)
    _storage_backed(db, filed["id"])
    _sell(db, hid, sale["buyer_id"])
    got = client.get(f"/api/horses/{hid}/documents/{filed['id']}/download", headers=sale["buyer"])
    assert got.status_code == 200 and got.json()["url"].startswith("https://bucket.invalid/") and reading_store.fetched == []


def test_the_export_points_a_withheld_storage_document_at_the_api(client, sale, reading_store, monkeypatch):
    db, hid = sale["db"], sale["hid"]
    filed = _upload(client, sale["owner"], hid)
    _storage_backed(db, filed["id"])
    db.users.update_one({"id": sale["owner_id"]}, {"$set": {"minor_status": "minor_13_to_17"}})
    _sell(db, hid, sale["buyer_id"])
    monkeypatch.setattr("core.media_export.enabled", lambda: True)
    manifest = client.get(f"/api/horses/{hid}/documents/export-manifest", headers=sale["buyer"])
    assert manifest.status_code == 200, manifest.text
    entry = next(e for e in manifest.json()["included"] if e["id"] == filed["id"])
    assert entry["download_path"] == f"/horses/{hid}/documents/{filed['id']}/download" and "url" not in entry
    assert PDF["filename"] not in manifest.text and "bucket.invalid" not in manifest.text


def test_a_store_that_cannot_read_says_try_again(client, sale, reading_store):
    db, hid = sale["db"], sale["hid"]
    filed = _upload(client, sale["owner"], hid)
    _storage_backed(db, filed["id"])
    db.users.update_one({"id": sale["owner_id"]}, {"$set": {"minor_status": "minor_13_to_17"}})
    _sell(db, hid, sale["buyer_id"])
    reading_store.fail = True
    got = client.get(f"/api/horses/{hid}/documents/{filed['id']}/download", headers=sale["buyer"])
    assert got.status_code == 503 and PDF["filename"] not in got.text
