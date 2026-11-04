"""Founder C103: a minor is never an owner independently. A minor named on a horse reads its documents as an owner does and
writes nothing; their verified guardian, through a link that stands, acts as the owner. The real app over a real MongoDB."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import PDF, _place, _signup, _upload, world  # noqa: E402,F401,F811

WRITES = ("can_upload", "can_archive", "can_revoke", "can_correct")


def minor(world, status="minor_13_to_17"):
    world["db"].users.update_one({"id": world["owner_id"]}, {"$set": {"minor_status": status}})


def guardian(client, world):
    """A parent with a guardian link that stands, for the horse's minor owner."""
    db, bid = world["db"], world["bid"]
    account = _signup(client)
    _place(db, account["user"]["id"], bid, "parent")
    db.users.update_one({"id": world["owner_id"]}, {"$set": {"minor_status": "minor_13_to_17", "student_profile_id": "s_minor"}})
    db.student_profiles.insert_one({"id": "s_minor", "barn_id": bid, "minor_status": "minor_13_to_17",
                                    "user_id": world["owner_id"]})
    db.guardian_links.insert_one({"id": "gl_minor", "barn_id": bid, "guardian_user_id": account["user"]["id"],
                                  "student_profile_id": "s_minor", "status": "active", "authority_scopes": ["CARE"]})
    return {"Authorization": f"Bearer {account['token']}"}


def intent(client, headers, hid, **body):
    return client.post(f"/api/horses/{hid}/documents/upload-intent", json={**PDF, "kind": "coggins_eia", **body}, headers=headers)


def test_a_minor_reads_the_documents_and_is_offered_no_write(client, world):
    hid, owner = world["hid"], world["owner"]
    doc = _upload(client, owner, hid)
    minor(world)
    listed = client.get(f"/api/horses/{hid}/documents", headers=owner)
    assert listed.status_code == 200 and [d["id"] for d in listed.json()["items"]] == [doc["id"]]
    assert listed.json()["viewer"] == "minor_owner"
    assert not any(listed.json()[k] for k in WRITES)
    assert client.get(f"/api/horses/{hid}/documents/{doc['id']}/download", headers=owner).status_code != 403


def test_a_minor_writes_nothing(client, world, monkeypatch):
    db, hid, owner = world["db"], world["hid"], world["owner"]
    doc = _upload(client, owner, hid)
    pending = client.post(f"/api/horses/{hid}/documents/upload-intent", json={**PDF, "kind": "cvi"}, headers=owner).json()["document"]
    minor(world)
    monkeypatch.setattr("core.media_export.enabled", lambda: True)
    assert "can_export" not in client.get(f"/api/horses/{hid}/documents", headers=owner).json()
    base = f"/api/horses/{hid}"
    for method, path, body in (("post", f"{base}/documents/upload-intent", {**PDF, "kind": "cvi"}),
                               ("post", f"{base}/documents/upload-intent",
                                {**PDF, "kind": "coggins_eia", "supersedes_document_id": doc["id"], "correction_reason": "Wrong"}),
                               ("post", f"{base}/documents/{pending['id']}/confirm", {"byte_size": PDF["byte_size"]}),
                               ("post", f"{base}/documents/{doc['id']}/revoke", {"reason": "No longer valid"}),
                               ("post", f"{base}/documents/{doc['id']}/share", {}),
                               ("get", f"{base}/documents/export-manifest", None),
                               ("delete", f"{base}/documents/{doc['id']}", None),
                               ("put", f"{base}/emergency-authorization", {"authorized": True, "max_amount": 100})):
        got = getattr(client, method)(path, headers=owner, **({} if body is None else {"json": body}))
        assert got.status_code == 403, (path, got.status_code, got.text)
    row = db.horse_documents.find_one({"id": doc["id"]})
    assert row["status"] == "uploaded" and "archived_at" not in row


@pytest.mark.parametrize("status", ["under_13", "minor_13_to_17", "unknown", "something_else"])
def test_an_unknown_or_unreadable_age_fails_closed_as_billing_does(client, world, status):
    minor(world, status)
    assert intent(client, world["owner"], world["hid"]).status_code == 403


def test_a_conflicting_birthdate_fails_closed(client, world):
    world["db"].users.update_one({"id": world["owner_id"]}, {"$set": {"minor_status": "adult", "birthdate": "2015-06-01"}})
    assert intent(client, world["owner"], world["hid"]).status_code == 403


def test_a_minor_by_another_age_record_is_a_minor(client, world):
    world["db"].riders.insert_one({"id": "r_minor", "barn_id": world["bid"], "user_id": world["owner_id"],
                                   "minor_status": "minor_13_to_17"})
    assert intent(client, world["owner"], world["hid"]).status_code == 403


@pytest.mark.parametrize("status", [None, "", "adult"], ids=["no_age_recorded", "blank", "adult"])
def test_an_adult_and_an_account_with_no_age_still_act(client, world, status):
    if status is not None:
        minor(world, status)
    assert intent(client, world["owner"], world["hid"]).status_code == 201


def test_the_guardian_acts_as_the_owner(client, world):
    hid = world["hid"]
    doc = _upload(client, world["owner"], hid)
    headers = guardian(client, world)
    assert client.get(f"/api/horses/{hid}/documents", headers=headers).json()["viewer"] == "owner"
    assert intent(client, headers, hid, kind="cvi").status_code == 201
    assert client.post(f"/api/horses/{hid}/documents/{doc['id']}/revoke", json={"reason": "No longer valid"},
                       headers=headers).status_code == 200
    assert client.put(f"/api/horses/{hid}/emergency-authorization", json={"authorized": True, "max_amount": 100},
                      headers=headers).status_code == 200


def test_a_guardian_link_that_no_longer_stands_opens_nothing(client, world):
    headers = guardian(client, world)
    world["db"].guardian_links.update_one({"id": "gl_minor"}, {"$set": {"status": "revoked"}})
    assert client.get(f"/api/horses/{world['hid']}/documents", headers=headers).status_code == 404


def test_a_guardian_the_owner_side_removed_gets_the_answer_of_any_other_horse(client, world):
    headers = guardian(client, world)
    guardian_id = world["db"].guardian_links.find_one({"id": "gl_minor"})["guardian_user_id"]
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"removed_custodian_user_ids": [guardian_id]}})
    assert client.get(f"/api/horses/{world['hid']}/documents", headers=headers).status_code == 404


def test_a_guardian_of_someone_else_opens_nothing(client, world):
    headers = guardian(client, world)
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"owner_id": "another-owner"}})
    assert client.get(f"/api/horses/{world['hid']}/documents", headers=headers).status_code == 404
