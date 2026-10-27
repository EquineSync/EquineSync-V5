"""FD-27 removed-custodian fence on the facility side of provider documents
(routes/provider_documents.py::_facility_horse): a custodian the owner removed
from the horse gets the same 404 as another barn's horse, on the list and the
download, while the owner and everyone else in the barn keep reading."""
from core.auth import create_token

BARN = "pdf-barn"
OWNER, MANAGER, OTHER_MANAGER = "pdf-owner", "pdf-manager", "pdf-manager-2"
ROLES = {OWNER: "horse_owner", MANAGER: "barn_manager", OTHER_MANAGER: "barn_manager"}


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Fence barn", "status": "active"})
    for uid, role in ROLES.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.horses.insert_one({"id": "pdf-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER})
    return db


LIST = "/api/horses/pdf-h1/provider-documents"
DOWNLOAD = "/api/horses/pdf-h1/provider-documents/pdoc_1/download"


def test_a_removed_custodian_cannot_read_the_horses_provider_documents(client, isolated_app_database):
    db = seed(isolated_app_database)
    # An unconfirmed upload: the download reaches the document and refuses it (409) without needing storage.
    db.provider_documents.insert_one({"id": "pdoc_1", "horse_id": "pdf-h1", "barn_id": BARN,
                                      "status": "upload_pending"})
    assert client.get(LIST, headers=h(MANAGER)).status_code == 200
    assert client.get(DOWNLOAD, headers=h(MANAGER)).status_code == 409
    db.horses.update_one({"id": "pdf-h1"}, {"$set": {"removed_custodian_user_ids": [MANAGER]}})
    assert client.get(LIST, headers=h(MANAGER)).status_code == 404
    gone = client.get(DOWNLOAD, headers=h(MANAGER))
    assert gone.status_code == 404 and gone.json()["detail"] == "Horse not found"
    # Everyone else keeps reading: the owner, and the barn's other manager.
    assert client.get(LIST, headers=h(OWNER)).status_code == 200
    assert client.get(LIST, headers=h(OTHER_MANAGER)).status_code == 200
