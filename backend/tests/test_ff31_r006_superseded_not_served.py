"""FF-31-R006 item C (revocation inventory, lead's order of 9 Nov 2026).

1. A horse document replaced by a correction stays as history, but its file is no longer served: not by the download
   route, a share link, the API's own serving of a withheld filename, or the export manifest. A file kept in private
   recovery was already refused this way; a storage-backed one was served for 15 minutes on request.
2. A temporary request names some of the horse's documents with the titles they had then. Read back, a title shows
   only while the document is still listed and the reader may list the horse's documents.

Real application and test DB (A9 fixtures, as test_horse_documents_a9), except the unit checks at the top.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

from core import horse_documents as hdocs

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import PDF, _upload, world  # noqa: E402,F401,F811
from test_temporary_requests import BARN, OWNER, TRAINER, create, enabled, h, headers, seed  # noqa: E402,F401


# --- the serving rule, without a database -------------------------------------------------------------------------

def test_a_superseded_row_is_refused_by_both_serving_paths():
    row = {"id": "d1", "status": hdocs.STATUS_SUPERSEDED, "storage_key": "horse-documents/h1/d1/old.pdf"}
    with pytest.raises(HTTPException) as signed:
        hdocs.read_url(row)
    assert signed.value.status_code == 409 and signed.value.detail == hdocs.SUPERSEDED_NOT_SERVED
    with pytest.raises(HTTPException) as served:
        asyncio.run(hdocs.read_bytes(row))
    assert served.value.status_code == 409 and served.value.detail == hdocs.SUPERSEDED_NOT_SERVED


@pytest.mark.parametrize("status", [hdocs.STATUS_UPLOADED, hdocs.STATUS_DECLINED])
def test_a_listed_row_is_still_served(status):
    out = hdocs.read_url({"id": "d1", "status": status, "storage_key": "horse-documents/h1/d1/ok.pdf",
                          "mime_type": "application/pdf"})
    assert out["url"] and out["ttl_minutes"] == hdocs.READ_TTL_MINUTES


def test_what_is_served_is_exactly_what_is_listed():
    assert set(hdocs.SERVED_STATUSES) == set(hdocs.LISTED_STATUSES)
    assert hdocs.STATUS_SUPERSEDED not in hdocs.SERVED_STATUSES


# --- the routes -----------------------------------------------------------------------------------------------------

def _correct(client, headers, hid, old_id):
    r = client.post(f"/api/horses/{hid}/documents/upload-intent", headers=headers,
                    json={**PDF, "kind": "coggins_eia", "supersedes_document_id": old_id, "correction_reason": "Wrong horse"})
    assert r.status_code == 201, r.text
    new = r.json()["document"]
    c = client.post(f"/api/horses/{hid}/documents/{new['id']}/confirm", headers=headers, json={"byte_size": PDF["byte_size"]})
    assert c.status_code == 200, c.text
    return new


def test_a_corrected_file_is_history_and_is_no_longer_served(client, world):
    hid, owner = world["hid"], world["owner"]
    old = _upload(client, owner, hid)
    new = _correct(client, owner, hid, old["id"])
    for who in ("owner", "mgr", "prov"):
        reader = world[who]
        r = client.get(f"/api/horses/{hid}/documents/{old['id']}/download", headers=reader)
        assert r.status_code == 409 and r.json()["detail"] == hdocs.SUPERSEDED_NOT_SERVED, (who, r.text)
        assert client.get(f"/api/horses/{hid}/documents/{new['id']}/download", headers=reader).status_code == 200, who
    shared = client.post(f"/api/horses/{hid}/documents/{old['id']}/share", headers=owner)
    assert shared.status_code == 409 and "url" not in shared.text, shared.text
    listing = client.get(f"/api/horses/{hid}/documents", headers=owner).json()
    assert [d["id"] for d in listing["history"]] == [old["id"]]   # still shown as history, with when it was replaced
    assert listing["history"][0]["status"] == "superseded" and listing["history"][0]["superseded_at"]


def test_the_export_manifest_leaves_out_a_corrected_file_with_its_reason(client, world, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "media_export")
    hid, owner = world["hid"], world["owner"]
    old = _upload(client, owner, hid)
    new = _correct(client, owner, hid, old["id"])
    manifest = client.get(f"/api/horses/{hid}/documents/export-manifest", headers=owner).json()
    assert [e["id"] for e in manifest["included"]] == [new["id"]]
    assert {e["id"]: e["reason"] for e in manifest["omitted"]} == {old["id"]: "earlier version kept privately: not served"}
    [omitted] = manifest["omitted"]
    assert "url" not in omitted and "download_path" not in omitted   # no way to fetch the corrected file
    assert manifest["included"][0]["supersedes_document_id"] == old["id"]   # the replacement still names it


# --- temporary requests ---------------------------------------------------------------------------------------------

BARN_OWNER = "tr-barn-owner"


def _documents_seen(client, uid, role):
    r = client.get("/api/horses/tr-h1/temporary-requests", headers=headers(uid, role))
    assert r.status_code == 200, r.text
    return r.json()["items"][0]["documents"]


def _with_barn_owner(db):
    seed(db)
    db.users.insert_one({"id": BARN_OWNER, "barn_id": BARN, "role": "barn_owner", "full_name": "Barn Owner",
                         "email": "tr-barn-owner@example.invalid", "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "m-tr-barn-owner", "user_id": BARN_OWNER, "account_id": BARN,
                                       "barn_id": BARN, "account_type": "facility", "role": "barn_owner",
                                       "role_status": "active", "membership_status": "active"})
    return db


SHOWN = [{"id": "tr-doc", "title": "Rehab plan"}]
HIDDEN = [{"id": "tr-doc", "title": None, "available": False}]


def test_a_temporary_request_shows_a_document_title_only_to_who_may_list_it(client, isolated_app_database, enabled):
    db = _with_barn_owner(isolated_app_database)
    made = create(client, document_ids=["tr-doc"])
    assert made.status_code == 201, made.text
    assert made.json()["documents"] == SHOWN
    assert _documents_seen(client, OWNER, "horse_owner") == SHOWN
    assert _documents_seen(client, TRAINER, "trainer") == SHOWN          # the horse's trainer holds health:read
    # A barn owner decides the barn's requests but holds no health:read: they cannot list the horse's documents.
    assert _documents_seen(client, BARN_OWNER, "barn_owner") == HIDDEN
    db.horse_documents.update_one({"id": "tr-doc"}, {"$set": {"status": "revoked"}})
    assert _documents_seen(client, OWNER, "horse_owner") == HIDDEN
    assert _documents_seen(client, TRAINER, "trainer") == HIDDEN
    stored = db.temporary_requests.find_one({"horse_id": "tr-h1"}, {"_id": 0})
    assert stored["documents"] == SHOWN   # the request row keeps what was attached; only the answer changes


def test_the_decision_answer_rechecks_the_title_too(client, isolated_app_database, enabled):
    db = _with_barn_owner(isolated_app_database)
    rid = create(client, document_ids=["tr-doc"]).json()["id"]
    db.horse_documents.update_one({"id": "tr-doc"}, {"$set": {"status": "superseded"}})
    r = client.post(f"/api/horses/tr-h1/temporary-requests/{rid}/decision", headers=h(TRAINER),
                    json={"decision": "decline", "reason": "Not this month"})
    assert r.status_code == 200, r.text
    assert r.json()["documents"] == HIDDEN
