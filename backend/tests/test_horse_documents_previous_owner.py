"""FD11 (founder, 10 Nov 2026: "Yes health docs follow the horse"): a horse's documents follow it to its next owner,
keeping who filed each one and when (D-V11). A filing or revocation made on the owner's side under an earlier ownership
is flagged as a previous owner's and keeps their name, unless they were a minor or the document was filed for a minor,
so a child's name never reaches the buyer (lead, 10 Nov 2026). The real app over a real MongoDB; synthetic people only.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import _place, _signup, _upload, world  # noqa: E402,F401,F811
from test_horse_documents_minor_owner import guardian  # noqa: E402

SELLER_NAME = "Sally Seller"


@pytest.fixture
def sale(client, world):  # noqa: F811
    """The seller (the world's owner) filed a document; then the horse is sold to the buyer."""
    db, hid = world["db"], world["hid"]
    db.users.update_one({"id": world["owner_id"]}, {"$set": {"full_name": SELLER_NAME}})
    buyer = _signup(client)
    _place(db, buyer["user"]["id"], world["bid"], "horse_owner")
    return {**world, "buyer": {"Authorization": f"Bearer {buyer['token']}"}, "buyer_id": buyer["user"]["id"]}


def _sell(db, hid, buyer_id):
    # As the transfer's accept writes it (routes/horse_transfers.py): the new owner in every owner field.
    db.horses.update_one({"id": hid}, {"$set": {"owner_id": buyer_id, "primary_owner_id": buyer_id,
                                                "owner_user_id": buyer_id, "owner_user_ids": [buyer_id],
                                                "secondary_owner_ids": []}})


def _listed(client, headers, hid):
    r = client.get(f"/api/horses/{hid}/documents", headers=headers)
    assert r.status_code == 200, r.text
    return r


def test_the_buyer_sees_who_filed_each_document_and_when(client, sale):
    db, hid = sale["db"], sale["hid"]
    filed = _upload(client, sale["owner"], hid)
    _sell(db, hid, sale["buyer_id"])
    own = _upload(client, sale["buyer"], hid, kind="cvi")
    docs = {d["id"]: d for d in _listed(client, sale["buyer"], hid).json()["items"]}
    earlier = docs[filed["id"]]
    assert earlier["filed_by_previous_owner"] is True
    assert earlier["uploaded_by_name"] == SELLER_NAME and (earlier["uploaded_at"] or earlier["created_at"])
    assert docs[own["id"]]["filed_by_previous_owner"] is False


def test_a_minor_sellers_name_never_reaches_the_buyer(client, sale, monkeypatch):
    db, hid = sale["db"], sale["hid"]
    filed = _upload(client, sale["owner"], hid)
    revoked = _upload(client, sale["owner"], hid, kind="cvi")
    assert client.post(f"/api/horses/{hid}/documents/{revoked['id']}/revoke", json={"reason": "Wrong horse"},
                       headers=sale["owner"]).status_code == 200
    db.users.update_one({"id": sale["owner_id"]}, {"$set": {"minor_status": "minor_13_to_17"}})
    _sell(db, hid, sale["buyer_id"])
    listed = _listed(client, sale["buyer"], hid)
    doc = next(d for d in listed.json()["items"] if d["id"] == filed["id"])
    assert doc["filed_by_previous_owner"] is True and doc["uploaded_by_name"] is None
    gone = next(d for d in listed.json()["history"] if d["id"] == revoked["id"])
    assert gone["revoked_by_previous_owner"] is True and gone["revoked_by_name"] is None
    download = client.get(f"/api/horses/{hid}/documents/{filed['id']}/download", headers=sale["buyer"])
    monkeypatch.setattr("core.media_export.enabled", lambda: True)
    manifest = client.get(f"/api/horses/{hid}/documents/export-manifest", headers=sale["buyer"])
    for response in (listed, download, manifest):
        assert response.status_code == 200, response.text
        assert SELLER_NAME not in response.text, response.request.url.path


def test_a_document_filed_for_a_minor_keeps_the_guardians_name_from_the_buyer(client, sale):
    db, hid = sale["db"], sale["hid"]
    headers, guardian_id = guardian(client, sale)              # an adult guardian of the (minor) owner
    db.users.update_one({"id": guardian_id}, {"$set": {"full_name": "Gail Guardian"}})
    filed = _upload(client, headers, hid)
    assert db.horse_documents.find_one({"id": filed["id"]})["uploaded_by_user_id"] == guardian_id
    _sell(db, hid, sale["buyer_id"])
    listed = _listed(client, sale["buyer"], hid)
    doc = next(d for d in listed.json()["items"] if d["id"] == filed["id"])
    assert doc["filed_by_previous_owner"] is True and doc["uploaded_by_name"] is None
    assert "Gail Guardian" not in listed.text


def test_an_adult_previous_owners_revocation_keeps_their_name(client, sale):
    db, hid = sale["db"], sale["hid"]
    revoked = _upload(client, sale["owner"], hid)
    assert client.post(f"/api/horses/{hid}/documents/{revoked['id']}/revoke", json={"reason": "Wrong horse"},
                       headers=sale["owner"]).status_code == 200
    _sell(db, hid, sale["buyer_id"])
    gone = next(d for d in _listed(client, sale["buyer"], hid).json()["history"] if d["id"] == revoked["id"])
    assert gone["revoked_by_previous_owner"] is True and gone["revoked_by_name"] == SELLER_NAME
