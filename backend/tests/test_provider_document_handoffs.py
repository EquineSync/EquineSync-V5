"""FF-26-R006: provider document handoff for a named purpose to named
recipients (core/provider_document_handoffs.py) behind
PROVIDER_FEATURES=document_handoff. Real application, normal JWT, test DB;
object storage is a stub, as in test_service_provider_document_uploads."""
import asyncio
import os
from types import SimpleNamespace

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import provider_document_handoffs as handoffs

from core.auth import create_token

BARN, OTHER_BARN = "pdh-barn", "pdh-barn-2"
VET, OWNER, TRAINER, MANAGER, OUTSIDER = "pdh-vet", "pdh-owner", "pdh-trainer", "pdh-manager", "pdh-outsider"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "document_handoff")


@pytest.fixture(autouse=True)
def storage(monkeypatch):
    stub = SimpleNamespace(prepare_read=lambda *, key, ttl_minutes=15: f"https://signed.example.invalid/{key}?ttl={ttl_minutes}")
    monkeypatch.setattr("storage.get_provider", lambda: stub)
    monkeypatch.setattr("core.provider_documents.get_provider", lambda: stub)
    return stub


def headers(uid, role):
    return {"Authorization": "Bearer " + create_token(uid, role, BARN), "X-Active-Barn": BARN}


VET_H = lambda: headers(VET, "veterinarian")  # noqa: E731


def doc(did, **over):
    return {"id": did, "horse_id": "pdh-horse", "horse_name": "Bella", "barn_id": BARN, "provider_user_id": VET,
            "provider_name": "Pdh-Vet", "kind": "vet_report", "title": f"Report {did}", "filename": f"{did}.pdf",
            "mime_type": "application/pdf", "byte_size": 100, "status": "uploaded", "storage_key": f"secret/{did}",
            "created_at": "2026-10-26T00:00:00+00:00", "uploaded_at": "2026-10-26T00:00:00+00:00", **over}


def seed(db, *, premium=True):
    db.barns.insert_many([{"id": BARN, "name": "Handoff Barn", "status": "active"},
                          {"id": OTHER_BARN, "name": "Elsewhere", "status": "active"}])
    for uid, role in ((VET, "veterinarian"), (OWNER, "horse_owner"), (TRAINER, "trainer"),
                      (MANAGER, "barn_manager"), (OUTSIDER, "horse_owner")):
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    if premium:
        db.subscriptions.insert_one({"id": "pdh-sub", "owner_user_id": VET,
                                     "plan_tier_code": "service_provider_premium", "status": "active"})
    db.horses.insert_many([
        {"id": "pdh-horse", "barn_id": BARN, "name": "Bella", "owner_id": OWNER, "trainer_id": TRAINER},
        {"id": "pdh-horse-2", "barn_id": BARN, "name": "Comet", "owner_id": OUTSIDER},
    ])
    db.horse_provider_assignments.insert_many([
        {"id": "pdh-hpa", "horse_id": "pdh-horse", "barn_id": BARN, "provider_user_id": VET,
         "status": "active", "category": "vet"},
        {"id": "pdh-hpa-2", "horse_id": "pdh-horse-2", "barn_id": BARN, "provider_user_id": VET,
         "status": "active", "category": "vet"}])
    db.provider_documents.insert_many([
        doc("d-report"), doc("d-lab", kind="lab_result"), doc("d-invoice", kind="invoice_attachment"),
        doc("d-archived", archived_at="2026-10-26T01:00:00+00:00"), doc("d-other-horse", horse_id="pdh-horse-2"),
        doc("d-pending", status="upload_pending"), doc("d-not-mine", provider_user_id="someone-else"),
    ])
    return db


def handoff(client, **over):
    body = {"horse_id": "pdh-horse", "document_ids": ["d-report", "d-lab"], "recipient_user_ids": [OWNER, MANAGER],
            "purpose": "visit_results", **over}
    return client.post("/api/service-provider/document-handoffs", headers=VET_H(), json=body)


def received(client, uid, role):
    r = client.get("/api/me/document-handoffs", headers=headers(uid, role))
    assert r.status_code == 200, r.text
    return r.json()["items"]


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert handoff(client).status_code == 404
    assert client.get("/api/service-provider/document-handoffs", headers=VET_H()).status_code == 404
    assert client.get("/api/me/document-handoffs", headers=headers(OWNER, "horse_owner")).status_code == 404


def test_a_handoff_reaches_named_recipients_for_its_purpose(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    r = handoff(client)
    assert r.status_code == 201, r.text
    hid = r.json()["id"]
    assert r.json()["purpose"] == "visit_results" and r.json()["recipient_user_ids"] == [OWNER, MANAGER]
    for uid, role in ((OWNER, "horse_owner"), (MANAGER, "barn_manager")):
        items = received(client, uid, role)
        assert [i["id"] for i in items] == [hid]
        assert sorted(d["id"] for d in items[0]["documents"]) == ["d-lab", "d-report"]
        assert "storage_key" not in repr(items) and "secret/" not in repr(items)
    # Named recipients only: the trainer could have been named, but was not.
    assert received(client, TRAINER, "trainer") == []
    dl = client.get(f"/api/me/document-handoffs/{hid}/documents/d-report/download",
                    headers=headers(OWNER, "horse_owner"))
    assert dl.status_code == 200 and dl.json()["url"].startswith("https://signed.example.invalid/")
    assert "storage_key" not in dl.json()["document"]
    assert db.audit_log.count_documents({"action": "provider.document.handoff_created"}) == 1
    # A document outside the handoff is not reachable through it.
    other = client.get(f"/api/me/document-handoffs/{hid}/documents/d-archived/download",
                       headers=headers(OWNER, "horse_owner"))
    assert other.status_code == 404


@pytest.mark.parametrize("over,status", [
    ({"recipient_user_ids": [OUTSIDER]}, 403),        # not connected to this horse
    ({"recipient_user_ids": [VET]}, 403),             # never the provider themself
    ({"document_ids": ["d-not-mine"]}, 404),
    ({"document_ids": ["d-other-horse"]}, 404),
    ({"document_ids": ["d-archived"]}, 404),
    ({"document_ids": ["d-pending"]}, 409),
    ({"document_ids": ["d-invoice"]}, 422),           # financial data travels with the invoice
    ({"purpose": "other"}, 422),                      # an unexplained purpose
    ({"purpose": "marketing"}, 422),
    ({"horse_id": "pdh-horse-none"}, 404),
])
def test_what_a_handoff_refuses(client, isolated_app_database, enabled, over, status):
    db = seed(isolated_app_database)
    r = handoff(client, **over)
    assert r.status_code == status, r.text
    assert db.provider_document_handoffs.count_documents({}) == 0


def test_a_recipient_whose_account_is_not_active_cannot_be_named(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.users.update_one({"id": MANAGER}, {"$set": {"account_status": "suspended"}})
    assert handoff(client).status_code == 409


def test_a_free_plan_provider_and_a_provider_without_a_grant_cannot_hand_off(client, isolated_app_database, enabled):
    db = seed(isolated_app_database, premium=False)
    r = handoff(client)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "premium_required"
    db.subscriptions.insert_one({"id": "pdh-sub", "owner_user_id": VET,
                                 "plan_tier_code": "service_provider_premium", "status": "active"})
    db.horse_provider_assignments.update_one({"id": "pdh-hpa"}, {"$set": {"status": "revoked"}})
    assert handoff(client).status_code == 404


@pytest.mark.parametrize("change", ["owner_changed", "recipient_suspended", "horse_moved", "withdrawn", "archived"])
def test_access_is_rechecked_on_every_read(client, isolated_app_database, enabled, change):
    db = seed(isolated_app_database)
    hid = handoff(client).json()["id"]
    if change == "owner_changed":
        db.horses.update_one({"id": "pdh-horse"}, {"$set": {"owner_id": OUTSIDER}})
    elif change == "recipient_suspended":
        db.users.update_one({"id": OWNER}, {"$set": {"disabled": True}})
    elif change == "horse_moved":
        db.horses.update_one({"id": "pdh-horse"}, {"$set": {"barn_id": OTHER_BARN}})
    elif change == "withdrawn":
        w = client.post(f"/api/service-provider/document-handoffs/{hid}/withdraw", headers=VET_H())
        assert w.status_code == 200 and w.json()["status"] == "withdrawn"
        again = client.post(f"/api/service-provider/document-handoffs/{hid}/withdraw", headers=VET_H())
        assert again.status_code == 200
    else:
        db.provider_documents.update_many({}, {"$set": {"archived_at": "2026-10-26T02:00:00+00:00"}})
    path = f"/api/me/document-handoffs/{hid}/documents/d-report/download"
    owner_h = headers(OWNER, "horse_owner")
    if change == "recipient_suspended":
        # The session gate refuses the account before any handoff read runs.
        assert client.get("/api/me/document-handoffs", headers=owner_h).status_code == 401
        assert client.get(path, headers=owner_h).status_code == 401
        return
    if change == "archived":
        items = received(client, OWNER, "horse_owner")
        assert items and items[0]["documents"] == []
    else:
        assert received(client, OWNER, "horse_owner") == []
    assert client.get(path, headers=owner_h).status_code == 404


def test_the_provider_lists_and_only_the_provider_withdraws(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    hid = handoff(client).json()["id"]
    listed = client.get("/api/service-provider/document-handoffs", headers=VET_H()).json()
    assert [i["id"] for i in listed["items"]] == [hid] and "other" in listed["purposes"]
    assert "history" not in listed["items"][0]
    r = client.post(f"/api/service-provider/document-handoffs/{hid}/withdraw",
                    headers=headers(MANAGER, "barn_manager"))
    assert r.status_code == 403
    assert [i["id"] for i in received(client, OWNER, "horse_owner")] == [hid]


def test_the_handoff_rechecks_the_recipients_own_account(client, isolated_app_database, enabled):
    """Independent of the session gate: a recipient row that stops being a
    current principal reads nothing, and cannot download."""
    db = seed(isolated_app_database)
    hid = handoff(client).json()["id"]
    db.users.update_one({"id": OWNER}, {"$set": {"role_status": "pending_review"}})
    owner = db.users.find_one({"id": OWNER}, {"_id": 0})

    async def read():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        adb = motor[os.environ["DB_NAME"]]
        try:
            listed = await handoffs.list_for_recipient(adb, owner)
            try:
                await handoffs.recipient_download(adb, owner, hid, "d-report")
                downloaded = True
            except Exception as error:
                downloaded = getattr(error, "status_code", None)
            return listed, downloaded
        finally:
            motor.close()

    listed, downloaded = asyncio.run(read())
    assert listed == [] and downloaded == 404


def test_another_provider_cannot_withdraw_a_handoff(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.users.insert_one({"id": "pdh-vet-2", "barn_id": BARN, "role": "veterinarian", "full_name": "Other Vet",
                         "email": "pdh-vet-2@example.invalid", "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    hid = handoff(client).json()["id"]
    r = client.post(f"/api/service-provider/document-handoffs/{hid}/withdraw",
                    headers=headers("pdh-vet-2", "veterinarian"))
    assert r.status_code == 404
    assert db.provider_document_handoffs.find_one({"id": hid})["status"] == "active"


def test_a_minor_is_never_a_recipient(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.users.update_one({"id": OWNER}, {"$set": {"minor_status": "minor_13_to_17"}})
    r = handoff(client)
    # The refusal says only what is so. It does not tell the provider to name a guardian: a guardian is not among
    # the people a hand-off can be read by (the owner, the trainer, the barn's admin and managers).
    assert r.status_code == 422 and r.json()["detail"] == "Documents are not handed to a minor.", r.text
    assert db.provider_document_handoffs.count_documents({}) == 0


def test_a_recipient_later_recorded_as_a_minor_reads_nothing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    hid = handoff(client).json()["id"]
    db.users.update_one({"id": OWNER}, {"$set": {"minor_status": "under_13"}})
    assert received(client, OWNER, "horse_owner") == []
    assert client.get(f"/api/me/document-handoffs/{hid}/documents/d-report/download",
                      headers=headers(OWNER, "horse_owner")).status_code == 404


def test_a_recipient_the_owner_removed_from_the_horse_reads_nothing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    hid = handoff(client).json()["id"]
    assert [x["id"] for x in received(client, MANAGER, "barn_manager")] == [hid]
    db.horses.update_one({"id": "pdh-horse"}, {"$set": {"removed_custodian_user_ids": [MANAGER]}})
    assert received(client, MANAGER, "barn_manager") == []
    assert client.get(f"/api/me/document-handoffs/{hid}/documents/d-report/download",
                      headers=headers(MANAGER, "barn_manager")).status_code == 404
    assert [x["id"] for x in received(client, OWNER, "horse_owner")] == [hid]     # the owner still reads


def test_an_uploaded_document_with_no_stored_file_is_not_handed_off(client, isolated_app_database, enabled):
    """A row marked uploaded that names neither an object-storage key nor protected recovery storage. No writer makes
    one today; it is refused rather than handed off and then found unreadable. A document kept in protected recovery
    storage (a dashboard upload) is handed off: test_provider_document_handoff_dashboard_uploads.py, with real bytes."""
    db = seed(isolated_app_database)
    db.provider_documents.insert_one({k: v for k, v in doc("d-nowhere").items() if k != "storage_key"})
    r = handoff(client, document_ids=["d-nowhere"])
    assert r.status_code == 409 and r.json()["detail"] == "This document has no stored file to hand off.", r.text
    assert db.provider_document_handoffs.count_documents({}) == 0


def test_every_handoff_route_is_404_while_off_even_with_a_malformed_body(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    owner_h = headers(OWNER, "horse_owner")
    assert client.post("/api/service-provider/document-handoffs", headers=VET_H(), json={"nonsense": 1}).status_code == 404
    assert client.post("/api/service-provider/document-handoffs/x/withdraw", headers=VET_H()).status_code == 404
    assert client.get("/api/me/document-handoffs/x/documents/y/download", headers=owner_h).status_code == 404


def test_a_repeat_withdraw_writes_one_audit_row(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    hid = handoff(client).json()["id"]
    for _ in range(2):
        assert client.post(f"/api/service-provider/document-handoffs/{hid}/withdraw", headers=VET_H()).status_code == 200
    assert db.audit_log.count_documents({"action": "provider.document.handoff_withdrawn"}) == 1


def test_a_provider_who_lost_the_grant_no_longer_lists_the_handoff_but_recipients_keep_it(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    hid = handoff(client, recipient_user_ids=[TRAINER]).json()["id"]
    db.horse_provider_assignments.update_one({"id": "pdh-hpa"}, {"$set": {"status": "revoked"}})
    listed = client.get("/api/service-provider/document-handoffs", headers=VET_H()).json()["items"]
    assert listed == []
    # The attributable history stays with the recipient the provider chose.
    assert [i["id"] for i in received(client, TRAINER, "trainer")] == [hid]
    dl = client.get(f"/api/me/document-handoffs/{hid}/documents/d-lab/download", headers=headers(TRAINER, "trainer"))
    assert dl.status_code == 200


@pytest.mark.parametrize("field,value", [("primary_owner_id", OUTSIDER), ("owner_user_id", OUTSIDER),
                                         ("secondary_owner_ids", [OUTSIDER]), ("owner_user_ids", [OUTSIDER])])
def test_a_co_owner_receives_a_handoff_like_any_owner(client, isolated_app_database, enabled, field, value):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "pdh-horse"}, {"$set": {field: value}})
    hid = handoff(client, recipient_user_ids=[OUTSIDER]).json()["id"]
    assert [x["id"] for x in received(client, OUTSIDER, "horse_owner")] == [hid]
    assert client.get(f"/api/me/document-handoffs/{hid}/documents/d-report/download",
                      headers=headers(OUTSIDER, "horse_owner")).status_code == 200
