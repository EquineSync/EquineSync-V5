"""FD-27 on horse documents: barn staff the owner removed from a horse read its documents as if the horse were not
there, on every path through the A9 reader and the barn-wide expiring list and sweep. The fence is for removed
custodians: it never catches the horse's owner or a provider with a grant, or staff on another horse."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import _place, _signup, _upload, world  # noqa: E402,F401,F811

SOON = (datetime.now(timezone.utc) + timedelta(days=10)).date().isoformat()


@pytest.fixture
def fenced(client, world):  # noqa: F811
    """A second manager the owner keeps; the first one, removed from the horse, with a document on it."""
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid, expires_at=SOON)
    kept = _signup(client)
    _place(db, kept["user"]["id"], world["bid"], "barn_manager")
    removed_id = db.users.find_one({"barn_id": world["bid"], "role": "barn_manager", "id": {"$ne": kept["user"]["id"]}})["id"]
    db.horses.update_one({"id": hid}, {"$set": {"removed_custodian_user_ids": [removed_id]}})
    return {**world, "doc": doc, "removed": world["mgr"], "removed_id": removed_id,
            "kept": {"Authorization": f"Bearer {kept['token']}"}, "kept_id": kept["user"]["id"]}


def test_a_removed_custodian_gets_the_404_of_any_other_horse_on_every_read_and_write(client, fenced):
    hid, doc, removed = fenced["hid"], fenced["doc"], fenced["removed"]
    base = f"/api/horses/{hid}"
    gone = client.get(f"{base}/documents", headers=removed)
    assert gone.status_code == 404
    assert gone.json() == client.get("/api/horses/horse_nowhere/documents", headers=removed).json()   # the same 404
    assert client.get(f"{base}/documents/{doc['id']}/download", headers=removed).status_code == 404
    assert client.post(f"{base}/documents/{doc['id']}/share", headers=removed, json={}).status_code == 404
    assert client.post(f"{base}/documents/{doc['id']}/decline", headers=removed, json={"reason": "x"}).status_code == 404
    assert client.post(f"{base}/documents/{doc['id']}/revoke", headers=removed, json={"reason": "x"}).status_code == 404
    assert client.post(f"{base}/document-requests", headers=removed, json={"kind": "cvi"}).status_code == 404
    assert client.get(f"{base}/emergency-authorization", headers=removed).status_code == 404
    assert fenced["db"].horse_documents.find_one({"id": doc["id"]})["status"] == "uploaded"


def test_the_fence_is_for_removed_custodians_only(client, fenced):
    db, hid, doc = fenced["db"], fenced["hid"], fenced["doc"]
    base = f"/api/horses/{hid}"
    # Staff the owner kept, the owner and the granted provider read it as before.
    for who, viewer in (("kept", "facility"), ("owner", "owner"), ("prov", "provider")):
        listed = client.get(f"{base}/documents", headers=fenced[who])
        assert listed.status_code == 200 and listed.json()["viewer"] == viewer, who
        assert client.get(f"{base}/documents/{doc['id']}/download", headers=fenced[who]).status_code == 200, who
    # Named on the list, the owner and the provider are still the owner and the provider.
    db.horses.update_one({"id": hid}, {"$set": {"removed_custodian_user_ids": [fenced["removed_id"], fenced["owner_id"], fenced["prov_id"]]}})
    assert client.get(f"{base}/documents", headers=fenced["owner"]).json()["viewer"] == "owner"
    assert client.get(f"{base}/documents", headers=fenced["prov"]).json()["viewer"] == "provider"
    # The removed manager still reads another horse in the barn.
    db.horses.insert_one({"id": "h_other", "barn_id": fenced["bid"], "name": "Other", "status": "active", "owner_id": fenced["owner_id"]})
    assert client.get("/api/horses/h_other/documents", headers=fenced["removed"]).status_code == 200


def test_the_expiring_list_and_its_notices_leave_out_a_removed_custodian(client, fenced):
    db, doc = fenced["db"], fenced["doc"]
    assert client.get("/api/documents/expiring", headers=fenced["removed"]).json()["documents"] == []
    assert [d["id"] for d in client.get("/api/documents/expiring", headers=fenced["kept"]).json()["documents"]] == [doc["id"]]
    assert client.post("/api/documents/expiring/sweep", headers=fenced["kept"]).json() == {"expiring_soon": 1, "expired": 0}
    told = {n["user_id"] for n in db.notifications.find({"event_type": "document.expiring_soon"})}
    assert told == {fenced["owner_id"], fenced["kept_id"]}   # never the manager the owner removed
