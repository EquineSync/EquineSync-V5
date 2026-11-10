"""FF-31-R006: after a sale, the seller stops reading the barn's records about the horse in the owner portal.

/owner-portal/media-updates, /owner-portal/health-documents and /owner-portal/emergency read a record through who it
was addressed to (owner_user_id and the other person fields) or the horse it names. A record stamped with the seller
while they owned the horse kept opening to them through that person field after the horse was sold. Now a record that
names a horse is read only while every horse it names is the reader's; the person fields open only records naming
no horse. As in core.health_module_fence, a horse field a client sent can hide a row but never keep one open.
Real app and MongoDB; synthetic people only.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core.auth import create_token

BARN = "barn_sold_horse"


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _person(db, uid: str, role: str = "horse_owner"):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult", "created_at": _iso()})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def _record(db, collection: str, record_id: str, data: dict, **top):
    db[collection].insert_one({"id": record_id, "barn_id": BARN, "data": data, "created_at": _iso(),
                               "updated_at": _iso(), "created_by": "staff", "updated_by": "staff", **top})


@pytest.fixture
def sold(app_database):
    """Hay was sold by the seller to the buyer; the seller still owns Oat."""
    db = app_database
    db.barns.insert_one({"id": BARN, "name": "Sold Horse Barn", "status": "active"})
    people = {"seller": _person(db, "sold_seller"), "buyer": _person(db, "sold_buyer")}
    for horse_id, name, owner in (("hay", "Hay", "sold_buyer"), ("oat", "Oat", "sold_seller")):
        db.horses.insert_one({"id": horse_id, "barn_id": BARN, "name": name, "status": "active",
                              "owner_user_id": owner, "owner_id": owner, "created_at": _iso()})
    seller = "sold_seller"
    media = {"visibility": "owner_only", "caption": "x"}
    _record(db, "owner_media_updates", "m-hay-stamped-seller", {**media, "horse_id": "hay", "owner_user_id": seller})
    _record(db, "owner_media_updates", "m-addressed-no-horse", {**media, "owner_user_id": seller})
    _record(db, "owner_media_updates", "m-mixed-list", {**media, "horse_id": ["hay", "oat"], "owner_user_id": seller})
    _record(db, "owner_media_updates", "m-plural-only", {**media, "horse_ids": ["hay"], "owner_user_id": seller})
    _record(db, "owner_media_updates", "m-oat-top-level", {**media, "owner_user_id": seller}, horse_id="oat")
    _record(db, "owner_media_updates", "m-hay-top-level-seller", {**media, "owner_user_id": seller}, horse_id="hay")
    _record(db, "owner_media_updates", "m-oat-empty-plural", {**media, "horse_id": "oat", "horse_ids": None,
                                                              "owner_user_id": seller})
    _record(db, "owner_media_updates", "m-buyer-plural-hay", {**media, "horse_ids": ["hay"], "owner_user_id": "sold_buyer"})
    _record(db, "health_documents", "hd-hay-stamped-seller", {"horse_id": "hay", "owner_user_id": seller})
    _record(db, "health_documents", "hd-oat", {"horse_id": "oat", "owner_user_id": seller})
    _record(db, "emergency_contacts", "ec-hay-stamped-seller", {"horse_id": "hay", "owner_user_id": seller})
    _record(db, "emergency_workflows", "ew-hay-stamped-seller", {"horse_id": "hay", "owner_user_id": seller})
    return people


def _ids(rows):
    return {row["id"] for row in rows}


def test_the_seller_stops_reading_media_updates_about_the_sold_horse(client, sold):
    seller = client.get("/api/owner-portal/media-updates", headers=sold["seller"])
    buyer = client.get("/api/owner-portal/media-updates", headers=sold["buyer"])
    assert seller.status_code == buyer.status_code == 200, (seller.text, buyer.text)
    # Addressed to the seller with no horse, or about the horse they still own (an empty horse field names nothing):
    # still theirs. Hay's rows, through any horse field, top-level or in data, are not.
    assert _ids(seller.json()) == {"m-addressed-no-horse", "m-oat-top-level", "m-oat-empty-plural"}
    # The buyer reads the sold horse's updates, and one addressed to them that names Hay only in the plural field; a
    # row also naming the seller's other horse stays closed to both.
    assert _ids(buyer.json()) == {"m-hay-stamped-seller", "m-hay-top-level-seller", "m-buyer-plural-hay"}


def test_the_seller_stops_reading_health_documents_and_emergency_records_about_the_sold_horse(client, sold):
    seller_docs = client.get("/api/owner-portal/health-documents", headers=sold["seller"]).json()
    buyer_docs = client.get("/api/owner-portal/health-documents", headers=sold["buyer"]).json()
    assert _ids(seller_docs) == {"hd-oat"}
    assert _ids(buyer_docs) == {"hd-hay-stamped-seller"}
    seller_emergency = client.get("/api/owner-portal/emergency", headers=sold["seller"]).json()
    buyer_emergency = client.get("/api/owner-portal/emergency", headers=sold["buyer"]).json()
    assert seller_emergency == {"contacts": [], "workflows": []}
    assert _ids(buyer_emergency["contacts"]) == {"ec-hay-stamped-seller"}
    assert _ids(buyer_emergency["workflows"]) == {"ew-hay-stamped-seller"}
