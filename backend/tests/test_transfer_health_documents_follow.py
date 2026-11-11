"""Founder 18c, 10 Nov 2026: "Yes health docs follow the horse" (FD11, PR 2). `health_documents` is a safe transfer
category: a transfer may carry it (no 422), and the export snapshot (the export preview and the archive kept at
acceptance) lists each of the horse's documents with its metadata and #1349's provenance, as the new owner will read
it: never the file, a storage key, a link or a person's id. Real app and Mongo; no switch.
"""
from __future__ import annotations

from test_c103_minor_owner_writes import BARN, _headers, _seed

SECRET_KEY = "s3://equinesync-private/horse-docs/h_adult/coggins-2026.pdf"


def _documents(db):
    base = {"horse_id": "h_adult", "barn_id": BARN, "status": "uploaded", "mime_type": "application/pdf",
            "byte_size": 2048, "storage_key": SECRET_KEY, "sha256": "f" * 64, "owner_user_id": "adult"}
    db.horse_documents.insert_many([
        {**base, "id": "doc_coggins", "kind": "coggins", "title": "Coggins 2026", "filename": "coggins-2026.pdf",
         "issued_at": "2026-03-01", "expires_at": "2027-03-01", "uploaded_by_user_id": "adult",
         "uploaded_by_role": "owner", "uploaded_by_name": "Adult Seller", "filed_owner_side_ids": ["adult"],
         "filed_name_withheld_later": False, "created_at": "2026-03-02T00:00:00+00:00", "uploaded_at": "2026-03-02T00:00:00+00:00"},
        {**base, "id": "doc_old", "kind": "vaccination", "title": "Vaccines 2024", "filename": "vax.pdf",
         "uploaded_by_user_id": "adult", "uploaded_by_role": "owner", "uploaded_by_name": "Adult Seller",
         "created_at": "2024-05-01T00:00:00+00:00", "uploaded_at": "2024-05-01T00:00:00+00:00"},   # before the stamps
        {**base, "id": "doc_barn", "kind": "health_certificate", "title": "Health certificate", "filename": "hc.pdf",
         "uploaded_by_user_id": "manager", "uploaded_by_role": "facility", "uploaded_by_name": "Mo Manager",
         "uploaded_by_barn_name": "C103", "created_at": "2026-06-01T00:00:00+00:00", "uploaded_at": "2026-06-01T00:00:00+00:00"},
    ])


def _transfer(client, categories=None):
    body = {"horse_id": "h_adult", "new_owner_user_id": "buyer"}
    if categories is not None:
        body["categories"] = categories
    return client.post("/api/horse-transfers", headers=_headers("adult"), json=body)


def _preview(client, db):
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    shown = client.get(f"/api/horse-transfers/{row['id']}/export-preview", headers=_headers("adult"))
    assert shown.status_code == 200, shown.text
    return shown.json(), row


def test_a_transfer_may_carry_health_documents_and_does_by_default(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    made = _transfer(client)
    assert made.status_code in (200, 201), made.text
    assert "health_documents" in db.horse_transfer_requests.find_one({"horse_id": "h_adult"})["categories"]


def test_the_snapshot_lists_each_document_with_provenance_and_never_the_file(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _documents(db)
    assert _transfer(client, ["identity_public", "health_documents"]).status_code in (200, 201)
    snapshot, _ = _preview(client, db)
    docs = {d["id"]: d for d in snapshot["health_documents"]}
    assert set(docs) == {"doc_coggins", "doc_old", "doc_barn"}
    coggins = docs["doc_coggins"]
    assert (coggins["kind"], coggins["title"], coggins["expires_at"]) == ("coggins", "Coggins 2026", "2027-03-01")
    # As the buyer will read it: the seller filed it, so a previous owner did, named (an adult, stamped).
    assert coggins["filed_by_previous_owner"] is True and coggins["uploaded_by_name"] == "Adult Seller"
    # A row from before the stamps: who was on the owner's side then can't be known, so no name (#1349).
    assert docs["doc_old"]["filed_by_previous_owner"] is True and docs["doc_old"]["uploaded_by_name"] is None
    assert docs["doc_barn"]["filed_by_previous_owner"] is False and docs["doc_barn"]["uploaded_by_name"] == "Mo Manager"
    assert SECRET_KEY not in str(snapshot)
    text = str(snapshot["health_documents"])
    for never in ("storage_key", "sha256", "uploaded_by_user_id", "owner_user_id", "url"):
        assert never not in text, never


def test_without_the_category_the_snapshot_carries_no_documents(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _documents(db)
    assert _transfer(client, ["identity_public"]).status_code in (200, 201)
    snapshot, _ = _preview(client, db)
    assert "health_documents" not in snapshot


def test_the_archive_kept_at_acceptance_carries_them(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _documents(db)
    assert _transfer(client, ["identity_public", "health_documents"]).status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    accepted = client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("buyer"),
                           json={"request_id": "fd11-accept-1"})
    assert accepted.status_code == 200, accepted.text
    archive = db.horse_transfer_archives.find_one({"transfer_id": row["id"]}, {"_id": 0})
    assert {d["id"] for d in archive["snapshot"]["health_documents"]} == {"doc_coggins", "doc_old", "doc_barn"}
    assert SECRET_KEY not in str(archive)


def test_other_blocked_categories_are_still_refused(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    refused = _transfer(client, ["identity_public", "messages"])
    assert refused.status_code == 422 and "blocked" in refused.text



def test_the_owner_pages_transfer_draft_takes_the_default_categories():
    """The transfer form ticks every safe category, health documents included, and keeps a private draft before it
    sends; the draft's own category check takes them (the independent review found it refused them, so a transfer with
    the default ticks could never be sent). Anything still blocked is refused there too."""
    import pytest
    from fastapi import HTTPException
    from core.recovery_care_editors import validate_payload
    from routes.horse_transfers import SAFE_TRANSFER_CATEGORIES
    validate_payload("care_editor_transfer", {"form": {"categories": sorted(SAFE_TRANSFER_CATEGORIES)}})
    with pytest.raises(HTTPException) as refused:
        validate_payload("care_editor_transfer", {"form": {"categories": ["identity_public", "messages"]}})
    assert refused.value.status_code == 422
