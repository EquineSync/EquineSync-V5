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
LIST = "/api/service-provider/document-handoffs"
# One refusal covers a minor and a student whose age is not recorded, so its words are true of both.
NOT_HANDED = "Documents are not handed to a minor or to a student whose age is not recorded."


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
    assert r.status_code == 422 and r.json()["detail"] == NOT_HANDED, r.text
    assert db.provider_document_handoffs.count_documents({}) == 0


def test_a_student_whose_age_is_not_recorded_is_never_a_recipient(client, isolated_app_database, enabled):
    """A rider account with no age recorded anywhere (an invited rider records none) is unknown age, and is refused
    as a minor is (FF-04-R008, minor_communication._student_for_user). Nothing says this person is a minor, so the
    refusal must not say so either."""
    db = seed(isolated_app_database)
    db.users.update_one({"id": OWNER}, {"$set": {"role": "rider"}})
    r = handoff(client)
    assert r.status_code == 422 and r.json()["detail"] == NOT_HANDED, r.text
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
    # The same row inside a hand-off: nothing writes one today (create refuses it above), so the hand-off's stored
    # list is given the id by hand. The recipient's list leaves the document out and its download answers 404.
    hid = handoff(client).json()["id"]
    db.provider_document_handoffs.update_one({"id": hid}, {"$push": {"document_ids": "d-nowhere"}})
    items = received(client, OWNER, "horse_owner")
    assert sorted(d["id"] for d in items[0]["documents"]) == ["d-lab", "d-report"]
    gone = client.get(f"/api/me/document-handoffs/{hid}/documents/d-nowhere/download",
                      headers=headers(OWNER, "horse_owner"))
    assert gone.status_code == 404 and gone.json()["detail"] == "Document not found", gone.text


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


# A row on a horse the provider no longer holds a grant for carries exactly these keys: what the hand-off row stored
# when it was made, counts of its stored lists, and the mark. A field added to provider_view later must not reach it.
ENDED_KEYS = {"id", "horse_name", "purpose", "purpose_note", "status", "created_at", "withdrawn_at",
              "document_count", "recipient_count", "access_ended"}


def test_a_provider_whose_grant_ended_still_lists_the_handoff_from_what_it_stored_and_recipients_keep_it(
        client, isolated_app_database, enabled):
    """A grant ending does not erase what was handed off: its recipients keep reading it, so the provider keeps the
    row, to withdraw it. The row is answered from the hand-off row alone (the horse's name as stored when it was made,
    and counts of its stored lists): no id of the horse, its barn, its documents or its people, and nothing read about
    them now. A row whose grant holds is answered as before."""
    db = seed(isolated_app_database)
    made = handoff(client, recipient_user_ids=[TRAINER], purpose="other", purpose_note="Insurance form").json()
    hid = made["id"]
    kept = handoff(client, horse_id="pdh-horse-2", document_ids=["d-other-horse"], recipient_user_ids=[MANAGER])
    assert kept.status_code == 201, kept.text
    db.horse_provider_assignments.update_one({"id": "pdh-hpa"}, {"$set": {"status": "revoked"}})
    # Renamed after the hand-off: the row still says the stored name, so nothing about the horse was read now.
    db.horses.update_one({"id": "pdh-horse"}, {"$set": {"name": "Renamed later"}})
    db.provider_documents.update_one({"id": "d-lab"}, {"$set": {"archived_at": "2026-10-27T00:00:00+00:00"}})
    r = client.get(LIST, headers=VET_H())
    assert r.status_code == 200, r.text
    listed = {i["id"]: i for i in r.json()["items"]}
    assert set(listed) == {hid, kept.json()["id"]}
    assert set(listed[hid]) == ENDED_KEYS
    assert listed[hid] == {"id": hid, "horse_name": "Bella", "purpose": "other", "purpose_note": "Insurance form",
                           "status": "active", "created_at": made["created_at"], "withdrawn_at": None,
                           "document_count": 2, "recipient_count": 1, "access_ended": True}
    assert listed[kept.json()["id"]] == kept.json()     # unmarked and unchanged
    # The attributable history stays with the recipient the provider chose.
    assert [i["id"] for i in received(client, TRAINER, "trainer")] == [hid]
    dl = client.get(f"/api/me/document-handoffs/{hid}/documents/d-report/download",
                    headers=headers(TRAINER, "trainer"))
    assert dl.status_code == 200
    # Making a new one on that horse still needs the grant.
    again = handoff(client, recipient_user_ids=[TRAINER])
    assert again.status_code == 404, again.text
    assert db.provider_document_handoffs.count_documents({}) == 2


def test_a_provider_whose_grant_ended_withdraws_the_handoff_and_its_recipients_then_read_nothing(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    hid = handoff(client, recipient_user_ids=[TRAINER]).json()["id"]
    db.horse_provider_assignments.update_one({"id": "pdh-hpa"}, {"$set": {"status": "revoked"}})
    r = client.post(f"{LIST}/{hid}/withdraw", headers=VET_H())
    assert r.status_code == 200, r.text
    # The withdrawal's answer is the same trimmed row: no id of the horse or its documents leaves here either.
    assert set(r.json()) == ENDED_KEYS
    assert (r.json()["status"], r.json()["access_ended"], bool(r.json()["withdrawn_at"])) == ("withdrawn", True, True)
    again = client.post(f"{LIST}/{hid}/withdraw", headers=VET_H())
    assert again.status_code == 200 and set(again.json()) == ENDED_KEYS, again.text
    listed = client.get(LIST, headers=VET_H()).json()["items"]
    assert [(i["id"], i["status"], i["access_ended"]) for i in listed] == [(hid, "withdrawn", True)]
    assert received(client, TRAINER, "trainer") == []
    dl = client.get(f"/api/me/document-handoffs/{hid}/documents/d-lab/download", headers=headers(TRAINER, "trainer"))
    assert dl.status_code == 404


@pytest.mark.parametrize("field,value", [("primary_owner_id", OUTSIDER), ("owner_user_id", OUTSIDER),
                                         ("secondary_owner_ids", [OUTSIDER]), ("owner_user_ids", [OUTSIDER])])
def test_a_co_owner_receives_a_handoff_like_any_owner(client, isolated_app_database, enabled, field, value):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "pdh-horse"}, {"$set": {field: value}})
    hid = handoff(client, recipient_user_ids=[OUTSIDER]).json()["id"]
    assert [x["id"] for x in received(client, OUTSIDER, "horse_owner")] == [hid]
    assert client.get(f"/api/me/document-handoffs/{hid}/documents/d-report/download",
                      headers=headers(OUTSIDER, "horse_owner")).status_code == 200


def test_a_provider_whose_plan_no_longer_grants_document_uploads_still_lists_and_withdraws(
        client, isolated_app_database, enabled):
    """Recipients keep reading a hand-off after the provider's plan stops granting document uploads, so the provider
    still sees it and can take it back. Making a new one still needs the capability."""
    db = seed(isolated_app_database)
    hid = handoff(client).json()["id"]
    db.subscriptions.update_one({"id": "pdh-sub"}, {"$set": {"plan_tier_code": "service_provider_free"}})
    again = handoff(client)
    assert again.status_code == 403 and again.json()["detail"]["code"] == "premium_required", again.text
    listed = client.get(LIST, headers=VET_H())
    assert listed.status_code == 200, listed.text
    assert [i["id"] for i in listed.json()["items"]] == [hid]
    assert [i["id"] for i in received(client, OWNER, "horse_owner")] == [hid]     # still read until withdrawn
    r = client.post(f"{LIST}/{hid}/withdraw", headers=VET_H())
    assert r.status_code == 200 and r.json()["status"] == "withdrawn", r.text
    assert received(client, OWNER, "horse_owner") == []
    # The list is still a provider's own: anyone else is refused, as before.
    assert client.get(LIST, headers=headers(MANAGER, "barn_manager")).status_code == 403
    assert db.provider_document_handoffs.count_documents({}) == 1


def test_the_providers_row_says_how_many_of_its_documents_can_still_be_opened(client, isolated_app_database, enabled):
    """Archiving a document ends its recipients' reading of it while the hand-off stays active. The provider's row
    carries how many of its documents a recipient is still sent, beside the ids handed off; a withdrawn row carries
    none, since nothing is opened through it."""
    seed(isolated_app_database)
    made = handoff(client).json()
    hid = made["id"]
    assert made["openable_documents"] == 2

    def row():
        return client.get(LIST, headers=VET_H()).json()["items"][0]

    assert (row()["id"], row()["openable_documents"]) == (hid, 2)
    archived = client.delete("/api/service-provider/documents/d-lab", headers=VET_H())
    assert archived.status_code == 200, archived.text
    assert (len(row()["document_ids"]), row()["openable_documents"]) == (2, 1)
    assert [d["id"] for d in received(client, OWNER, "horse_owner")[0]["documents"]] == ["d-report"]
    r = client.post(f"{LIST}/{hid}/withdraw", headers=VET_H())
    assert r.status_code == 200 and r.json()["openable_documents"] is None, r.text
    assert row()["status"] == "withdrawn" and row()["openable_documents"] is None


def test_a_withdraw_whose_grant_read_fails_withdraws_nothing_and_a_retry_records_it_once(
        client, isolated_app_database, enabled, monkeypatch):
    """Withdraw reads the provider's grants to choose the shape of its answer. That read comes before the write, so a
    failed read withdraws nothing and owes no audit row; the retry withdraws and records it once."""
    from fastapi import HTTPException
    from core import provider_access
    db = seed(isolated_app_database)
    hid = handoff(client, recipient_user_ids=[TRAINER]).json()["id"]
    real = provider_access.provider_granted_horse_ids

    async def unavailable(db_, user):
        raise HTTPException(503, "Provider access is temporarily unavailable")
    monkeypatch.setattr(provider_access, "provider_granted_horse_ids", unavailable)
    r = client.post(f"{LIST}/{hid}/withdraw", headers=VET_H())
    assert r.status_code == 503, r.text
    assert db.provider_document_handoffs.find_one({"id": hid})["status"] == "active"
    monkeypatch.setattr(provider_access, "provider_granted_horse_ids", real)
    assert [i["id"] for i in received(client, TRAINER, "trainer")] == [hid]
    again = client.post(f"{LIST}/{hid}/withdraw", headers=VET_H())
    assert again.status_code == 200 and again.json()["status"] == "withdrawn", again.text
    assert db.audit_log.count_documents({"action": "provider.document.handoff_withdrawn"}) == 1
    assert received(client, TRAINER, "trainer") == []


def test_the_list_reads_documents_only_for_active_handoffs_whose_grant_holds(monkeypatch):
    """A row whose grant has ended is answered from what it stored, and a withdrawn row counts nothing, so neither has
    its documents read. Fakes stand in for the two collections and record the one documents query the list makes."""
    from core import provider_access
    queries = []

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        def sort(self, *args, **kwargs):
            return self

        async def to_list(self, length):
            return list(self.rows)

    class Collection:
        def __init__(self, rows, record=False):
            self.rows, self.record = rows, record

        def find(self, query, projection=None):
            if self.record:
                queries.append(query)
            return Cursor(self.rows)

    def row(hid, horse, status, documents):
        return {"id": hid, "horse_id": horse, "horse_name": "H", "barn_id": BARN, "provider_user_id": VET,
                "purpose": "visit_results", "purpose_note": None, "document_ids": documents,
                "recipient_user_ids": [OWNER], "status": status, "created_at": "2026-12-01T00:00:00+00:00",
                "withdrawn_at": None}
    rows = [row("h-kept", "horse-kept", "active", ["d-kept"]), row("h-ended", "horse-gone", "active", ["d-gone"]),
            row("h-old", "horse-kept", "withdrawn", ["d-old"])]
    db = {handoffs.COLLECTION: Collection(rows), handoffs.pdocs.COLLECTION: Collection([], record=True)}

    async def granted(db_, user):
        return ["horse-kept"]
    monkeypatch.setattr(provider_access, "provider_granted_horse_ids", granted)
    listed = asyncio.run(handoffs.list_for_provider(db, {"id": VET}))
    assert queries == [{"id": {"$in": ["d-kept"]}, "provider_user_id": VET}]
    assert [(r["id"], r.get("access_ended")) for r in listed] == [("h-kept", None), ("h-ended", True), ("h-old", None)]
