"""FF-31-R008 C4: what the removal notice says about links is true of both kinds of link a horse document has.

A share link the API serves (a protected copy, or a withheld filename) reads the document on every use, so it stops as
soon as the document is removed, while the link itself is still within its 15 minutes. A storage-backed share or read is
a signed storage link handed out whole: EquineSync does not see it again, so it works until it expires, up to
READ_TTL_MINUTES later. So frontend/src/lib/documentRemoval.js says a link "may still work for up to 15 minutes"
(test_document_removal_copy.py pins the words). The real app over a real MongoDB with the local storage stub;
synthetic people only.
"""
from __future__ import annotations

import hashlib
import sys
from datetime import datetime, timezone
from pathlib import Path

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import _upload, world  # noqa: E402,F401
from test_horse_documents_withheld_filename import _protect, protected_bytes  # noqa: E402,F401

from core import horse_documents as hdocs  # noqa: E402

SHARED = "/api/shared-horse-document/"


def test_an_api_share_link_stops_as_soon_as_the_document_is_removed(client, world, protected_bytes):
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid)
    _protect(db, doc["id"])
    made = client.post(f"/api/horses/{hid}/documents/{doc['id']}/share", headers=world["owner"])
    assert made.status_code == 200, made.text
    assert SHARED in made.json()["url"] and made.json()["ttl_minutes"] == 15
    token = made.json()["url"].rsplit("/", 1)[-1]
    # Control: the link works before the removal.
    assert client.get(SHARED + token, headers=world["mgr"]).status_code == 200
    removed = client.delete(f"/api/horses/{hid}/documents/{doc['id']}", headers=world["owner"])
    assert removed.status_code == 200 and removed.json()["archived_at"]
    # The link has not expired, and it no longer opens the document.
    grant = db.private_document_share_links.find_one({"_id": hashlib.sha256(token.encode()).hexdigest()})
    assert datetime.fromisoformat(grant["expires_at"]) > datetime.now(timezone.utc)
    gone = client.get(SHARED + token, headers=world["mgr"])
    assert gone.status_code == 404, gone.text


def test_a_storage_backed_share_is_a_signed_link_handed_out_for_its_15_minutes(client, world):
    hid = world["hid"]
    doc = _upload(client, world["owner"], hid)
    made = client.post(f"/api/horses/{hid}/documents/{doc['id']}/share", headers=world["owner"])
    assert made.status_code == 200, made.text
    # Not a link the API serves and checks on each use: once handed out it is the storage's, until it expires.
    assert SHARED not in made.json()["url"]
    assert made.json()["ttl_minutes"] == hdocs.READ_TTL_MINUTES == 15
    assert client.delete(f"/api/horses/{hid}/documents/{doc['id']}", headers=world["owner"]).status_code == 200
    # A new share or read after the removal is refused; only the link already handed out may still work.
    assert client.post(f"/api/horses/{hid}/documents/{doc['id']}/share", headers=world["owner"]).status_code == 404
    assert client.get(f"/api/horses/{hid}/documents/{doc['id']}/download", headers=world["owner"]).status_code == 404
