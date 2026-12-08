"""Founder C103: a minor is never an owner independently. A minor named on a horse reads its documents as an owner does and
writes nothing. The real app over a real MongoDB."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import PDF, _place, _signup, _upload, world  # noqa: E402,F401,F811

from core import document_editor_effects as effects  # noqa: E402
from core import recovery_documents  # noqa: E402

WRITES = ("can_upload", "can_archive", "can_revoke", "can_correct")


def minor(world, status="minor_13_to_17"):
    world["db"].users.update_one({"id": world["owner_id"]}, {"$set": {"minor_status": status}})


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
    assert client.get(f"/api/horses/{hid}/documents/{doc['id']}/download", headers=owner).status_code == 200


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


def test_a_share_link_made_before_the_age_was_known_stops(client, world):
    hid, owner = world["hid"], world["owner"]
    doc = _upload(client, owner, hid)
    world["db"].horse_documents.update_one({"id": doc["id"]}, {"$set": {"storage_provider": "protected_recovery"}})
    made = client.post(f"/api/horses/{hid}/documents/{doc['id']}/share", headers=owner)
    assert made.status_code == 200
    minor(world)
    token = made.json()["url"].rsplit("/", 1)[-1]
    assert client.get(f"/api/shared-horse-document/{token}", headers=world["mgr"]).status_code == 404


def test_the_editor_commands_refuse_a_minor_too(client, world):
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid)
    minor(world)
    who = {"id": world["owner_id"], "role": "horse_owner", "barn_id": world["bid"], "full_name": "Minor"}

    async def go():
        from core import horse_documents as docs
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        store = mongo[db.name]
        out = []
        try:
            for adapter in ("document_editor_upload", "document_editor_reason"):
                with pytest.raises(HTTPException) as refused:
                    await recovery_documents.authorize(store, who, {"adapter": adapter, "subject_id": hid, "source_version": "everyday-editor:v1"})
                out.append(refused.value.status_code)
            horse, viewer = await docs.resolve_horse_for_reader(store, who, hid)
            with pytest.raises(HTTPException) as refused:
                await effects.reason_source(store, who, horse, viewer, SimpleNamespace(reason="No", document_id=doc["id"]), "revoke")
            out.append(refused.value.status_code)
        finally:
            mongo.close()
        return out
    assert asyncio.run(go()) == [403, 403, 403]


def guardian(client, world, role="parent", status="active"):
    """Someone with this role and a real guardian link to the horse's minor owner."""
    db, bid = world["db"], world["bid"]
    account = _signup(client)
    _place(db, account["user"]["id"], bid, role)
    db.users.update_one({"id": world["owner_id"]}, {"$set": {"minor_status": "minor_13_to_17", "student_profile_id": "s_minor"}})
    db.student_profiles.insert_one({"id": "s_minor", "barn_id": bid, "minor_status": "minor_13_to_17", "user_id": world["owner_id"]})
    db.guardian_links.insert_one({"id": "gl_minor", "barn_id": bid, "guardian_user_id": account["user"]["id"],
                                  "student_profile_id": "s_minor", "status": status, "authority_scopes": ["CARE"]})
    return {"Authorization": f"Bearer {account['token']}"}, account["user"]["id"]


def test_the_guardian_acts_as_the_owner(client, world, monkeypatch):
    hid = world["hid"]
    doc = _upload(client, world["owner"], hid)
    headers, _ = guardian(client, world)
    listed = client.get(f"/api/horses/{hid}/documents", headers=headers).json()
    assert listed["viewer"] == "owner" and all(listed[k] for k in WRITES)
    made = _upload(client, headers, hid, kind="cvi")
    assert made["uploaded_by_role"] == "owner"
    assert client.get(f"/api/horses/{hid}/documents/{doc['id']}/download", headers=headers).status_code == 200
    assert client.post(f"/api/horses/{hid}/documents/{doc['id']}/share", headers=headers).status_code == 200
    assert client.post(f"/api/horses/{hid}/documents/{doc['id']}/revoke", json={"reason": "No longer valid"},
                       headers=headers).status_code == 200
    assert client.delete(f"/api/horses/{hid}/documents/{made['id']}", headers=headers).status_code == 200
    monkeypatch.setattr("core.media_export.enabled", lambda: True)
    assert client.get(f"/api/horses/{hid}/documents/export-manifest", headers=headers).status_code == 200
    assert client.put(f"/api/horses/{hid}/emergency-authorization", json={"authorized": True, "max_amount": 100},
                      headers=headers).status_code == 200


def test_the_minor_stays_read_only_beside_their_guardian(client, world):
    hid = world["hid"]
    guardian(client, world)
    assert intent(client, world["owner"], hid).status_code == 403
    assert client.get(f"/api/horses/{hid}/documents", headers=world["owner"]).json()["viewer"] == "minor_owner"


@pytest.mark.parametrize("role", ["barn_manager", "trainer", "groom"])
def test_a_guardian_who_is_barn_staff_still_acts_as_the_owner(client, world, role):
    headers, _ = guardian(client, world, role=role)
    assert client.get(f"/api/horses/{world['hid']}/documents", headers=headers).json()["viewer"] == "owner"
    assert intent(client, headers, world["hid"]).status_code == 201


def test_a_guardian_who_is_a_provider_still_acts_as_the_owner(client, world):
    headers, _ = guardian(client, world, role="veterinarian")
    assert intent(client, headers, world["hid"]).status_code == 201


@pytest.mark.parametrize("status", ["revoked", "suspended"])
def test_a_guardian_link_that_no_longer_stands_opens_nothing(client, world, status):
    headers, _ = guardian(client, world, status=status)
    assert client.get(f"/api/horses/{world['hid']}/documents", headers=headers).status_code == 404


def test_a_guardian_the_owner_side_removed_gets_the_answer_of_any_other_horse(client, world):
    headers, uid = guardian(client, world)
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"removed_custodian_user_ids": [uid]}})
    assert client.get(f"/api/horses/{world['hid']}/documents", headers=headers).status_code == 404


def test_a_guardian_of_someone_who_owns_nothing_here_opens_nothing(client, world):
    headers, _ = guardian(client, world)
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"owner_id": "another-owner"}})
    assert client.get(f"/api/horses/{world['hid']}/documents", headers=headers).status_code == 404


def test_a_guardian_of_someone_of_unknown_age_does_not_act_for_them(client, world):
    headers, _ = guardian(client, world)
    db = world["db"]
    db.users.update_one({"id": world["owner_id"]}, {"$set": {"minor_status": "unknown"}})
    db.student_profiles.update_one({"id": "s_minor"}, {"$set": {"minor_status": "unknown"}})
    assert client.get(f"/api/horses/{world['hid']}/documents", headers=headers).status_code == 404


def test_a_guardian_who_is_a_minor_does_not_act(client, world):
    headers, uid = guardian(client, world)
    world["db"].users.update_one({"id": uid}, {"$set": {"minor_status": "minor_13_to_17"}})
    assert client.get(f"/api/horses/{world['hid']}/documents", headers=headers).status_code == 404


def test_an_unknown_age_record_never_hides_another_that_says_minor(client, world):
    """Each age record is read alone: the guardian still acts and the horse is not left with nobody."""
    headers, _ = guardian(client, world)
    world["db"].student_profiles.update_one({"id": "s_minor"}, {"$set": {"minor_status": "unknown"}})
    assert client.get(f"/api/horses/{world['hid']}/documents", headers=headers).json()["viewer"] == "owner"


def test_the_guardian_reads_the_rest_of_the_page_as_the_owner(client, world):
    headers, _ = guardian(client, world)
    hid = world["hid"]
    assert client.get(f"/api/horse-ledger/{hid}/care-plan-changes", headers=headers).status_code == 200
    assert client.get(f"/api/horses/{hid}/stall-rest", headers=headers).status_code == 200
    assert client.get(f"/api/horses/{hid}/provider-documents", headers=headers).status_code == 200


def test_the_portal_list_marks_a_wards_horse_and_only_that(client, world):
    headers, _ = guardian(client, world)
    db = world["db"]
    db.horses.insert_one({"id": "h_other", "barn_id": world["bid"], "name": "Other", "status": "active", "owner_id": "someone"})
    items = client.get("/api/owner-portal/horses", headers=headers).json()["items"]
    assert {h["id"]: h.get("guarded") for h in items} == {world["hid"]: True}
    assert client.get("/api/owner-portal/horses", headers=world["owner"]).json()["items"][0].get("guarded") is None


def test_a_guardian_of_any_role_reads_the_care_plan_changes(client, world):
    headers, _ = guardian(client, world, role="horse_owner")
    assert client.get(f"/api/horse-ledger/{world['hid']}/care-plan-changes", headers=headers).status_code == 200


def test_a_ward_of_unknown_age_is_not_marked_and_reads_nothing_new(client, world):
    headers, _ = guardian(client, world)
    db, hid = world["db"], world["hid"]
    db.users.update_one({"id": world["owner_id"]}, {"$set": {"minor_status": "unknown"}})
    db.student_profiles.update_one({"id": "s_minor"}, {"$set": {"minor_status": "unknown"}})
    assert [h.get("guarded") for h in client.get("/api/owner-portal/horses", headers=headers).json()["items"]] in ([], [None])
    assert client.get(f"/api/horses/{hid}/stall-rest", headers=headers).status_code == 404
    assert client.get(f"/api/horse-ledger/{hid}/care-plan-changes", headers=headers).status_code == 404


def test_a_removed_guardian_is_not_marked(client, world):
    headers, uid = guardian(client, world)
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"removed_custodian_user_ids": [uid]}})
    assert not any(h.get("guarded") for h in client.get("/api/owner-portal/horses", headers=headers).json()["items"])


def test_the_audit_names_a_guardian_as_the_owner_side(client, world):
    headers, _ = guardian(client, world)
    db, hid = world["db"], world["hid"]
    db.provider_documents.insert_one({"id": "pd1", "horse_id": hid, "barn_id": world["bid"], "status": "shared", "title": "Report"})
    listed = client.get(f"/api/horses/{hid}/provider-documents", headers=headers)
    assert listed.status_code == 200 and listed.json().get("viewer") == "owner"


def test_the_transfer_draft_opens_for_a_guardian_and_not_for_the_minor(client, world):
    from core import recovery_care_editors as editors
    db, hid, bid = world["db"], world["hid"], world["bid"]
    _, uid = guardian(client, world)

    async def opens(who):
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        context = {"adapter": "care_editor_transfer", "subject_id": hid, "source_version": editors.SOURCE_VERSION}
        try:
            await editors.authorize(mongo[db.name], who, context)
            return True
        except HTTPException as refused:
            assert refused.status_code == 403
            return False
        finally:
            mongo.close()
    assert asyncio.run(opens({"id": uid, "role": "parent", "barn_id": bid})) is True
    assert asyncio.run(opens({"id": world["owner_id"], "role": "horse_owner", "barn_id": bid})) is False


@pytest.mark.parametrize("role", ["horse_owner", "rider"])
def test_a_guardian_of_another_role_reaches_the_page_on_the_link_not_the_role(client, world, role):
    headers, _ = guardian(client, world, role=role)
    hid = world["hid"]
    listed = client.get("/api/owner/horses", headers=headers).json()["items"]
    assert [(h["id"], h.get("guarded")) for h in listed] == [(hid, True)]
    assert client.get(f"/api/horse-ledger/{hid}/owner-summary", headers=headers).status_code == 200
    assert client.get(f"/api/horse-ledger/{hid}/care-plan-changes", headers=headers).status_code == 200
    assert client.get(f"/api/horses/{hid}/documents", headers=headers).json()["viewer"] == "owner"


@pytest.mark.parametrize("role", ["horse_owner", "rider"])
def test_a_guardian_of_another_role_gets_nothing_for_someone_of_unknown_age(client, world, role):
    headers, _ = guardian(client, world, role=role)
    db, hid = world["db"], world["hid"]
    db.users.update_one({"id": world["owner_id"]}, {"$set": {"minor_status": "unknown"}})
    db.student_profiles.update_one({"id": "s_minor"}, {"$set": {"minor_status": "unknown"}})
    assert client.get("/api/owner/horses", headers=headers).json()["items"] == []
    assert client.get(f"/api/horse-ledger/{hid}/owner-summary", headers=headers).status_code == 404


def test_a_rider_who_leases_the_horse_gains_nothing_from_a_link_to_someone_of_unknown_age(client, world):
    headers, uid = guardian(client, world, role="rider")
    db, hid = world["db"], world["hid"]
    db.users.update_one({"id": world["owner_id"]}, {"$set": {"minor_status": "unknown"}})
    db.student_profiles.update_one({"id": "s_minor"}, {"$set": {"minor_status": "unknown"}})
    db.horses.update_one({"id": hid}, {"$set": {"lessee_user_ids": [uid]}})
    db.horse_access_grants.insert_one({"id": "g1", "horse_id": hid, "barn_id": world["bid"], "grant_type": "lessee",
                                       "grantee_user_id": uid, "status": "active"})
    assert client.get(f"/api/horse-ledger/{hid}/care-plan-changes", headers=headers).status_code == 404


@pytest.mark.parametrize("role", ["horse_owner", "rider"])
def test_the_same_roles_with_no_link_reach_nothing(client, world, role):
    db, bid = world["db"], world["bid"]
    account = _signup(client)
    _place(db, account["user"]["id"], bid, role)
    headers = {"Authorization": f"Bearer {account['token']}"}
    hid = world["hid"]
    assert client.get("/api/owner/horses", headers=headers).json()["items"] == []
    assert client.get(f"/api/horse-ledger/{hid}/owner-summary", headers=headers).status_code == 404


def test_a_link_that_no_longer_stands_takes_the_page_with_it(client, world):
    headers, _ = guardian(client, world, role="horse_owner", status="suspended")
    hid = world["hid"]
    assert not any(h.get("guarded") for h in client.get("/api/owner/horses", headers=headers).json()["items"])
    assert client.get(f"/api/horse-ledger/{hid}/owner-summary", headers=headers).status_code == 404


def _tell_the_minor_owner(client, world):
    """The manager tells the horse's minor owner, the only owner then, of a care-plan change, with its reason."""
    hid = world["hid"]
    change = {"sections": {"stall_bedding": {"stall_safety_notes": "kicks the wall"}}, "reason": "Kicks the wall at night",
              "effective_date": "2026-12-10"}
    shown = client.post(f"/api/horse-ledger/{hid}/care-plan-changes/owner-preview", json=change, headers=world["mgr"])
    assert shown.status_code == 200, shown.text
    assert shown.json()["audience_user_ids"] == [world["owner_id"]]
    saved = client.post(f"/api/horse-ledger/{hid}/care-plan-changes", headers=world["mgr"], json={
        **change, "notify_owner": True, "owner_copy": shown.json()["body"],
        "owner_reviewed_version": shown.json()["reviewed_version"], "owner_audience_user_ids": shown.json()["audience_user_ids"]})
    assert saved.status_code == 200, saved.text
    update = world["db"].owner_updates.find_one({"id": saved.json()["owner_update_id"]}, {"_id": 0})
    assert update["audience_user_ids"] == [world["owner_id"]]   # FF11-1: published to the minor owner
    return update


def _reason_read_by(client, world, headers):
    listed = client.get(f"/api/horse-ledger/{world['hid']}/care-plan-changes", headers=headers)
    assert listed.status_code == 200, listed.text
    return listed.json()["changes"][0].get("reason")


def test_the_guardian_reads_the_reason_their_ward_was_told(client, world):
    # FF-11-R005, FF11-1: a care-plan reason released because the owner was told reaches the readers that update was
    # published to; a verified guardian reads for the minor owner it was published to, as before (C47 off here).
    headers, _ = guardian(client, world)
    _tell_the_minor_owner(client, world)
    assert _reason_read_by(client, world, headers) == "Kicks the wall at night"


def test_the_guardian_reads_the_told_reason_but_no_receipt_or_review_detail(client, world):
    # FF-11-R005 part B (the lead, 6 Dec 2026: "Keep private review information out of owner and guardian responses"):
    # the update carries its publication receipt; the guardian's care-plan history shows the told reason only. (The
    # guardian's own read of the update is test_c47_owner_update_readers: the owner's copy, exactly.)
    headers, _ = guardian(client, world)
    update = _tell_the_minor_owner(client, world)
    assert update["publication"]["reviewed_version"] is not None   # the receipt is on the staff record
    history = client.get(f"/api/horse-ledger/{world['hid']}/care-plan-changes", headers=headers)
    assert history.status_code == 200, history.text
    assert history.json()["changes"][0]["reason"] == "Kicks the wall at night"
    for private in ("publication", "request_key", "reviewed_version", "audience_shown", "body_sha256",
                    "audience_user_ids", "owner_copy", "reviewed_by", "review_note", "published_by", update["id"]):
        assert private not in history.text, private


def test_a_later_co_owner_does_not_read_the_reason_told_to_the_minor_owner(client, world):
    # FF-11-R005, FF11-1: reading for a ward is the verified guardian's alone; a co-owner added after the minor owner
    # was told is not among that update's readers and reads no reason.
    guardian(client, world)
    _tell_the_minor_owner(client, world)
    co = _signup(client)
    _place(world["db"], co["user"]["id"], world["bid"], "horse_owner")
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"secondary_owner_ids": [co["user"]["id"]]}})
    assert _reason_read_by(client, world, {"Authorization": f"Bearer {co['token']}"}) is None


def test_the_guardian_reads_an_older_told_reason_only_with_proof_their_ward_was_told(client, world):
    # FF-11-R005, FF11-1 (the lead, 6 Dec 2026; the B12 ruling, 8 Dec 2026): an update told before audiences were
    # recorded releases its reason only to a reader shown, by dated evidence, to have been told; for a guardian, their
    # ward. A delivery record naming the ward is not that evidence on its own. No evidence: withheld.
    from datetime import datetime, timedelta
    from core import owner_update_email as oue
    headers, _ = guardian(client, world)
    update = _tell_the_minor_owner(client, world)
    db = world["db"]
    db.owner_updates.update_one({"id": update["id"]}, {"$unset": {"audience_user_ids": ""}})   # as told before 6 Dec
    db.task_events.delete_many({"id": oue.event_id(update["id"])})   # and no delivery record, whatever the save wrote
    assert _reason_read_by(client, world, headers) is None
    db.task_events.insert_one({   # the update's delivery record, as emit_care_update wrote it, naming the ward
        "id": oue.event_id(update["id"]), "tenant_id": oue.TENANT, "barn_id": update["barn_id"], "event_type": oue.EVENT_TYPE,
        "category": oue.CATEGORY, "occurred_at": update["published_at"], "recipient_user_ids": [world["owner_id"]],
        "payload_snapshot": {"owner_update_id": update["id"], "priority": "routine"}, "dispatched_at": update["published_at"]})
    assert _reason_read_by(client, world, headers) is None   # the record alone proves nothing
    bought = (datetime.fromisoformat(update["published_at"]) - timedelta(days=1)).isoformat()
    db.horse_transfer_requests.insert_one({"id": "tr-dated", "horse_id": world["hid"], "status": "accepted",
                                           "accepted_at": bought, "from_owner_people": ["earlier-owner"],
                                           "to_owner_user_id": world["owner_id"]})
    db.horses.update_one({"id": world["hid"]}, {"$set": {"ownership_transfer_last_id": "tr-dated",
                                                         "ownership_transfer_last_at": bought}})
    assert _reason_read_by(client, world, headers) == "Kicks the wall at night"   # the ward's dated ownership proves it


def test_a_guardian_is_judged_as_their_ward_for_an_older_told_reason(client, world):
    # FF-11-R005 (the lead, 6 Dec 2026): "A guardian reads on behalf of a qualifying minor." A delivery record naming
    # the guardian, not the ward, shows nothing about the ward, as for the update itself (routes/owner_updates).
    from core import owner_update_email as oue
    headers, guardian_id = guardian(client, world)
    update = _tell_the_minor_owner(client, world)
    db = world["db"]
    db.owner_updates.update_one({"id": update["id"]}, {"$unset": {"audience_user_ids": ""}})   # as told before 6 Dec
    db.task_events.delete_many({"id": oue.event_id(update["id"])})   # the only delivery record is the one below
    db.task_events.insert_one({
        "id": oue.event_id(update["id"]), "tenant_id": oue.TENANT, "barn_id": update["barn_id"], "event_type": oue.EVENT_TYPE,
        "category": oue.CATEGORY, "occurred_at": update["published_at"], "recipient_user_ids": [guardian_id],
        "payload_snapshot": {"owner_update_id": update["id"], "priority": "routine"}, "dispatched_at": update["published_at"]})
    assert _reason_read_by(client, world, headers) is None


def test_a_guardian_reads_no_reason_told_before_their_ward_joined_the_owner_record(client, world):
    # FF-11-R005: the horse names an owner record; the minor joined it after the owner was told. The update was published
    # to the record's people then, which the minor was not, so their guardian reads no reason (no record id stands in).
    headers, _ = guardian(client, world)
    db, hid = world["db"], world["hid"]
    db.owners.insert_one({"id": "rec_x", "barn_id": world["bid"], "user_ids": []})
    db.horses.update_one({"id": hid}, {"$set": {"owner_id": "rec_x"}})
    change = {"sections": {"stall_bedding": {"stall_safety_notes": "kicks the wall"}}, "reason": "Kicks the wall at night",
              "effective_date": "2026-12-10"}
    shown = client.post(f"/api/horse-ledger/{hid}/care-plan-changes/owner-preview", json=change, headers=world["mgr"])
    assert shown.status_code == 200, shown.text
    saved = client.post(f"/api/horse-ledger/{hid}/care-plan-changes", headers=world["mgr"], json={
        **change, "notify_owner": True, "owner_copy": shown.json()["body"],
        "owner_reviewed_version": shown.json()["reviewed_version"], "owner_audience_user_ids": shown.json()["audience_user_ids"]})
    assert saved.status_code == 200, saved.text
    # #1888 (owner-record recipients, r4841719349): a record is the people linked to it at publication, never its own
    # id. No one was linked then, so the update was published to no one.
    assert db.owner_updates.find_one({"id": saved.json()["owner_update_id"]})["audience_user_ids"] == []
    db.owners.update_one({"id": "rec_x"}, {"$push": {"user_ids": world["owner_id"]}})   # the minor joins the record now
    assert _reason_read_by(client, world, headers) is None


def test_a_guardian_reads_the_reason_told_while_their_ward_was_on_the_owner_record(client, world):
    # The positive control for the test above: the minor was linked to the owner record when the owner was told, so the
    # update was published to them and their guardian reads the reason.
    headers, _ = guardian(client, world)
    db, hid = world["db"], world["hid"]
    db.owners.insert_one({"id": "rec_x", "barn_id": world["bid"], "user_ids": [world["owner_id"]]})
    db.horses.update_one({"id": hid}, {"$set": {"owner_id": "rec_x"}})
    change = {"sections": {"stall_bedding": {"stall_safety_notes": "kicks the wall"}}, "reason": "Kicks the wall at night",
              "effective_date": "2026-12-10"}
    shown = client.post(f"/api/horse-ledger/{hid}/care-plan-changes/owner-preview", json=change, headers=world["mgr"])
    assert shown.status_code == 200, shown.text
    saved = client.post(f"/api/horse-ledger/{hid}/care-plan-changes", headers=world["mgr"], json={
        **change, "notify_owner": True, "owner_copy": shown.json()["body"],
        "owner_reviewed_version": shown.json()["reviewed_version"], "owner_audience_user_ids": shown.json()["audience_user_ids"]})
    assert saved.status_code == 200, saved.text
    assert db.owner_updates.find_one({"id": saved.json()["owner_update_id"]})["audience_user_ids"] == [world["owner_id"]]
    assert _reason_read_by(client, world, headers) == "Kicks the wall at night"


# ---------------- From CodeRabbit's first review of A (d4ea9ecf, 7 Dec 2026) ----------------

def test_a_guardian_who_also_co_owns_the_horse_reads_the_reason_their_ward_was_told(client, world):
    # Owning the horse too adds the guardian's own reading to the ward's; it never takes the ward's away. A co-owner
    # with no ward it was told to still reads no reason (test_a_later_co_owner_does_not_read_the_reason_told_to_the_minor_owner).
    headers, guardian_id = guardian(client, world, role="horse_owner")
    _tell_the_minor_owner(client, world)
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"secondary_owner_ids": [guardian_id]}})
    assert _reason_read_by(client, world, headers) == "Kicks the wall at night"


def test_a_guardian_reads_the_reason_told_to_a_ward_stored_alone_on_a_list_owner_field(client, world):
    # One id stored alone on a list owner field is that owner, for a guardian's ward as for the update's audience
    # (core/owner_update_publication.audience_at_publish).
    headers, _ = guardian(client, world)
    db, hid = world["db"], world["hid"]
    adult = _signup(client)
    _place(db, adult["user"]["id"], world["bid"], "horse_owner")
    db.horses.update_one({"id": hid}, {"$set": {"owner_id": adult["user"]["id"], "secondary_owner_ids": world["owner_id"]}})
    change = {"sections": {"stall_bedding": {"stall_safety_notes": "kicks the wall"}}, "reason": "Kicks the wall at night",
              "effective_date": "2026-12-10"}
    shown = client.post(f"/api/horse-ledger/{hid}/care-plan-changes/owner-preview", json=change, headers=world["mgr"])
    assert shown.status_code == 200, shown.text
    saved = client.post(f"/api/horse-ledger/{hid}/care-plan-changes", headers=world["mgr"], json={
        **change, "notify_owner": True, "owner_copy": shown.json()["body"],
        "owner_reviewed_version": shown.json()["reviewed_version"], "owner_audience_user_ids": shown.json()["audience_user_ids"]})
    assert saved.status_code == 200, saved.text
    update = db.owner_updates.find_one({"id": saved.json()["owner_update_id"]}, {"_id": 0})
    assert world["owner_id"] in update["audience_user_ids"]
    assert _reason_read_by(client, world, headers) == "Kicks the wall at night"


def test_a_guardian_reads_the_reason_told_to_a_ward_stored_as_a_list_on_a_single_owner_field(client, world):
    # Every owner field is read one way, as core/ownership_period reads it: a list on a single owner field names its ids,
    # so the minor named that way is still the ward their guardian reads for.
    headers, _ = guardian(client, world)
    _tell_the_minor_owner(client, world)
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"owner_id": [world["owner_id"]]}})
    assert _reason_read_by(client, world, headers) == "Kicks the wall at night"


def test_a_guardian_reads_a_reason_told_to_their_ward_who_leases_the_horse(client, world, monkeypatch):
    # FF-11-R005: with C47 on, a guardian also reads for a ward who leases the horse (owner_update_readers.guardian_horses),
    # as the update itself shows them; the told reason follows the same decision.
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    headers, guardian_id = guardian(client, world)
    update = _tell_the_minor_owner(client, world)
    db, hid, bid = world["db"], world["hid"], world["bid"]
    db.users.insert_one({"id": "kid2", "barn_id": bid, "role": "horse_owner", "account_status": "active",
                         "role_status": "active", "minor_status": "minor_13_to_17", "full_name": "Sam Lee",
                         "email": "kid2@example.test"})
    db.student_profiles.insert_one({"id": "s_kid2", "barn_id": bid, "user_id": "kid2", "minor_status": "minor_13_to_17",
                                    "birthdate": "2012-05-01"})
    db.guardian_links.insert_one({"id": "gl_kid2", "barn_id": bid, "guardian_user_id": guardian_id,
                                  "student_profile_id": "s_kid2", "status": "active", "version": 1,
                                  "authority_scopes": ["COMMUNICATION"]})
    db.horses.update_one({"id": hid}, {"$set": {"lessee_user_ids": ["kid2"]}})
    db.horse_access_grants.insert_one({"id": "lease-kid2", "horse_id": hid, "barn_id": bid, "grant_type": "lessee",
                                       "grantee_user_id": "kid2", "status": "active", "ends_at": None})
    db.owner_updates.update_one({"id": update["id"]}, {"$set": {"audience_user_ids": ["kid2"]}})   # told to the lessee only
    assert _reason_read_by(client, world, headers) == "Kicks the wall at night"
    db.owner_updates.update_one({"id": update["id"]}, {"$set": {"audience_user_ids": ["someone-else"]}})
    assert _reason_read_by(client, world, headers) is None


def test_a_failed_lessee_lookup_does_not_withhold_the_reason_a_guardian_reads_for_their_ward(client, world, monkeypatch):
    # FF-11-R005, FF11-1: each way a reader may have been told is found on its own. The first lessee lookup is the
    # history's access check, where the guardian link admits them; when the next, of whether they lease the horse
    # themselves, fails, they still read the reason told to their ward.
    headers, _ = guardian(client, world)
    _tell_the_minor_owner(client, world)
    from routes import horse_ledger
    admitted = horse_ledger.is_active_lessee
    calls = []

    async def fails_after_admission(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return await admitted(*args, **kwargs)
        raise RuntimeError("lessee lookup unreadable")

    monkeypatch.setattr(horse_ledger, "is_active_lessee", fails_after_admission)
    assert _reason_read_by(client, world, headers) == "Kicks the wall at night"
    assert len(calls) == 2   # admitted, then the failed lookup of the guardian's own reading

