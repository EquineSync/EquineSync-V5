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
    # The seller's filename is withheld too, so the API serves the stored bytes itself (lead ruling, 12 Nov):
    # give the stand-in store something to read.
    from storage import LocalDevStorage

    class _Readable(LocalDevStorage):
        async def fetch(self, key):
            return b"%PDF-1.4 stored"
    monkeypatch.setattr("core.horse_documents.get_provider", lambda: _Readable())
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


def _doc(client, headers, hid, doc_id, key="items"):
    return next(d for d in _listed(client, headers, hid).json()[key] if d["id"] == doc_id)


def test_the_buyers_own_revocation_of_the_sellers_document_is_theirs(client, sale):
    """Review finding 3: who revoked is judged by who revoked and when, not by whose filing it was."""
    db, hid = sale["db"], sale["hid"]
    db.users.update_one({"id": sale["buyer_id"]}, {"$set": {"full_name": "Bea Buyer"}})
    filed = _upload(client, sale["owner"], hid)
    _sell(db, hid, sale["buyer_id"])
    revoke = client.post(f"/api/horses/{hid}/documents/{filed['id']}/revoke", json={"reason": "Out of date"},
                         headers=sale["buyer"])
    assert revoke.status_code == 200, revoke.text
    gone = _doc(client, sale["buyer"], hid, filed["id"], "history")
    assert gone["revoked_by_previous_owner"] is False and gone["revoked_by_name"] == "Bea Buyer"
    assert gone["filed_by_previous_owner"] is True and gone["uploaded_by_name"] == SELLER_NAME


def test_a_co_owners_own_filing_stays_theirs_when_the_other_owner_leaves(client, sale):
    """Review finding 4: a filing is a previous owner's only if its filer is no longer an owner."""
    db, hid = sale["db"], sale["hid"]
    db.horses.update_one({"id": hid}, {"$set": {"secondary_owner_ids": [sale["buyer_id"]]}})
    own = _upload(client, sale["buyer"], hid)
    _sell(db, hid, sale["buyer_id"])                                  # the primary owner leaves; the co-owner stays
    assert _doc(client, sale["buyer"], hid, own["id"])["filed_by_previous_owner"] is False


def test_a_minor_co_owners_guardian_keeps_their_name_from_the_buyer(client, sale):
    """Review finding 1: a guardian acting for a minor named in any owner field, not only owner_id."""
    db, hid = sale["db"], sale["hid"]
    minor = _signup(client)
    _place(db, minor["user"]["id"], sale["bid"], "horse_owner", minor_status="minor_13_to_17")
    db.horses.update_one({"id": hid}, {"$set": {"secondary_owner_ids": [minor["user"]["id"]]}})
    gail = _signup(client, "parent")
    _place(db, gail["user"]["id"], sale["bid"], "parent", full_name="Gail Guardian")
    db.student_profiles.insert_one({"id": "s_co_minor", "barn_id": sale["bid"], "minor_status": "minor_13_to_17",
                                    "user_id": minor["user"]["id"]})
    db.guardian_links.insert_one({"id": "gl_co_minor", "barn_id": sale["bid"], "guardian_user_id": gail["user"]["id"],
                                  "student_profile_id": "s_co_minor", "status": "active", "authority_scopes": ["CARE"]})
    filed = _upload(client, {"Authorization": f"Bearer {gail['token']}"}, hid)
    assert db.horse_documents.find_one({"id": filed["id"]})["uploaded_by_user_id"] == gail["user"]["id"]
    _sell(db, hid, sale["buyer_id"])
    listed = _listed(client, sale["buyer"], hid)
    doc = next(d for d in listed.json()["items"] if d["id"] == filed["id"])
    assert doc["filed_by_previous_owner"] is True and doc["uploaded_by_name"] is None
    assert "Gail Guardian" not in listed.text


def test_the_name_stays_withheld_after_the_sellers_age_record_ends(client, sale):
    """Review finding 2: the guard is what was true when the document was filed; an ended record never un-hides it."""
    db, hid = sale["db"], sale["hid"]
    headers, guardian_id = guardian(client, sale)
    db.users.update_one({"id": guardian_id}, {"$set": {"full_name": "Gail Guardian"}})
    filed = _upload(client, headers, hid)
    _sell(db, hid, sale["buyer_id"])
    db.users.update_one({"id": sale["owner_id"]}, {"$unset": {"minor_status": ""}})          # no age on the account
    db.student_profiles.update_one({"id": "s_minor"}, {"$set": {"archived_at": "2026-11-10T00:00:00+00:00"}})
    listed = _listed(client, sale["buyer"], hid)
    assert next(d for d in listed.json()["items"] if d["id"] == filed["id"])["uploaded_by_name"] is None
    assert "Gail Guardian" not in listed.text


def test_an_older_row_with_no_owner_stamp_is_still_judged(client, sale):
    """Review finding 6: a row filed before owner_user_id or the stamp existed is judged by who filed it."""
    db, hid = sale["db"], sale["hid"]
    filed = _upload(client, sale["owner"], hid)
    db.horse_documents.update_one({"id": filed["id"]}, {"$unset": {"owner_user_id": "", "filed_owner_side_ids": "",
                                                                  "filed_name_withheld_later": ""}})
    db.users.update_one({"id": sale["owner_id"]}, {"$set": {"minor_status": "minor_13_to_17"}})
    _sell(db, hid, sale["buyer_id"])
    doc = _doc(client, sale["buyer"], hid, filed["id"])
    assert doc["filed_by_previous_owner"] is True and doc["uploaded_by_name"] is None


def test_every_document_response_withholds_a_minor_sellers_name(client, sale):
    """Review finding 8: the share and revoke responses as well as the reads."""
    db, hid = sale["db"], sale["hid"]
    filed = _upload(client, sale["owner"], hid)
    other = _upload(client, sale["owner"], hid, kind="cvi")
    db.users.update_one({"id": sale["owner_id"]}, {"$set": {"minor_status": "minor_13_to_17"}})
    _sell(db, hid, sale["buyer_id"])
    share = client.post(f"/api/horses/{hid}/documents/{filed['id']}/share", headers=sale["buyer"])
    revoke = client.post(f"/api/horses/{hid}/documents/{other['id']}/revoke", json={"reason": "Out of date"},
                         headers=sale["buyer"])
    for response in (share, revoke):
        assert response.status_code == 200, response.text
        assert SELLER_NAME not in response.text, response.request.url.path


def test_an_older_co_owner_filing_with_no_stamp_stays_theirs(client, sale):
    """A row filed before the stamp existed, by a co-owner who still owns: judged by its filer, not the primary."""
    db, hid = sale["db"], sale["hid"]
    db.horses.update_one({"id": hid}, {"$set": {"secondary_owner_ids": [sale["buyer_id"]]}})
    own = _upload(client, sale["buyer"], hid)
    db.horse_documents.update_one({"id": own["id"]}, {"$unset": {"filed_owner_side_ids": "", "filed_name_withheld_later": ""}})
    _sell(db, hid, sale["buyer_id"])
    assert _doc(client, sale["buyer"], hid, own["id"])["filed_by_previous_owner"] is False


STAMP = {"filed_owner_side_ids": "", "filed_name_withheld_later": ""}


def test_a_document_filed_before_the_stamp_sends_no_previous_owners_name(client, sale):
    """Re-check finding 1: who was on the owner's side when an older document was filed can't be known, so a previous
    owner's name on it is not sent, whoever they were."""
    db, hid = sale["db"], sale["hid"]
    filed = _upload(client, sale["owner"], hid)                      # an adult seller
    db.horse_documents.update_one({"id": filed["id"]}, {"$unset": STAMP})
    _sell(db, hid, sale["buyer_id"])
    listed = _listed(client, sale["buyer"], hid)
    doc = next(d for d in listed.json()["items"] if d["id"] == filed["id"])
    assert doc["filed_by_previous_owner"] is True and doc["uploaded_by_name"] is None
    assert SELLER_NAME not in listed.text


def test_an_older_guardian_filing_for_a_minor_co_owner_keeps_the_name_from_the_buyer(client, sale):
    db, hid = sale["db"], sale["hid"]
    minor = _signup(client)
    _place(db, minor["user"]["id"], sale["bid"], "horse_owner", minor_status="minor_13_to_17")
    db.horses.update_one({"id": hid}, {"$set": {"secondary_owner_ids": [minor["user"]["id"]]}})
    gail = _signup(client, "parent")
    _place(db, gail["user"]["id"], sale["bid"], "parent", full_name="Gail Guardian")
    db.student_profiles.insert_one({"id": "s_old_minor", "barn_id": sale["bid"], "minor_status": "minor_13_to_17",
                                    "user_id": minor["user"]["id"]})
    db.guardian_links.insert_one({"id": "gl_old_minor", "barn_id": sale["bid"], "guardian_user_id": gail["user"]["id"],
                                  "student_profile_id": "s_old_minor", "status": "active", "authority_scopes": ["CARE"]})
    filed = _upload(client, {"Authorization": f"Bearer {gail['token']}"}, hid)
    db.horse_documents.update_one({"id": filed["id"]}, {"$unset": STAMP})
    _sell(db, hid, sale["buyer_id"])
    listed = _listed(client, sale["buyer"], hid)
    assert next(d for d in listed.json()["items"] if d["id"] == filed["id"])["uploaded_by_name"] is None
    assert "Gail Guardian" not in listed.text


def test_a_current_guardians_older_revocation_is_theirs(client, sale):
    """Third-look finding: the horse is sold to a minor; the minor's guardian, who decides for the horse now, revoked
    the seller's document before the stamp existed. It is the guardian's own act, with their name."""
    db, hid = sale["db"], sale["hid"]
    filed = _upload(client, sale["owner"], hid)
    minor = _signup(client)
    _place(db, minor["user"]["id"], sale["bid"], "horse_owner", minor_status="minor_13_to_17")
    gail = _signup(client, "parent")
    _place(db, gail["user"]["id"], sale["bid"], "parent", full_name="Gail Guardian")
    db.student_profiles.insert_one({"id": "s_buyer_minor", "barn_id": sale["bid"], "minor_status": "minor_13_to_17",
                                    "user_id": minor["user"]["id"]})
    db.guardian_links.insert_one({"id": "gl_buyer_minor", "barn_id": sale["bid"], "guardian_user_id": gail["user"]["id"],
                                  "student_profile_id": "s_buyer_minor", "status": "active", "authority_scopes": ["CARE"]})
    _sell(db, hid, minor["user"]["id"])
    gail_headers = {"Authorization": f"Bearer {gail['token']}"}
    revoke = client.post(f"/api/horses/{hid}/documents/{filed['id']}/revoke", json={"reason": "Out of date"},
                         headers=gail_headers)
    assert revoke.status_code == 200, revoke.text
    db.horse_documents.update_one({"id": filed["id"]}, {"$unset": {"revoked_owner_side_ids": "",
                                                                  "revoked_name_withheld_later": ""}})
    gone = _doc(client, gail_headers, hid, filed["id"], "history")
    assert gone["revoked_by_previous_owner"] is False and gone["revoked_by_name"] == "Gail Guardian"
