"""#1588: the DocuSign emergency veterinary care authorization covers one horse in one ownership period.

A request for it names the horse (``authorization_horse_id``) and the horse's ownership period when it was made
(``owner_period``), the same pair the Authorization Record's PUT stores. A completed form counts for that horse only
while that period is the horse's current one, so an accepted sale to new owners ends it, as it ends the record. A form
that names no horse counts for no horse. The horse is never stored as ``horse_id``, which would let the horse's
trainers open the signed copy (core/signed_copy_readers).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import uuid

import pytest

from core import guardian_envelopes
from core import paperwork_review as pr
from core.auth import create_token
from core.document_workflows import build_template_contract
from core.mongo import mongo_client_kwargs

EMERGENCY = "emergency_vet_authorization"

# --- the request names the horse -------------------------------------------------------------------------------

BARN = "barn_ef"
PEOPLE = (("ef_admin", "admin"), ("ef_owner", "horse_owner"), ("ef_coowner", "horse_owner"),
          ("ef_other", "horse_owner"))
VET = "tmpl_ef_vet"
WAIVER = "tmpl_ef_waiver"
STAMP = {"ownership_transfer_last_id": "tr-1", "ownership_transfer_last_at": "2026-11-01T00:00:00+00:00"}


def _h(uid):
    return {"Authorization": f"Bearer {create_token(uid, dict(PEOPLE)[uid], BARN)}"}


def _seed(db, **horse):
    db.barns.insert_one({"id": BARN, "name": "EF Barn", "status": "active", "owner_user_id": "ef_admin"})
    for uid, role in PEOPLE:
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "birthdate": "1985-01-01", "minor_status": "adult"})
    for tid, kind in ((VET, EMERGENCY), (WAIVER, "general_liability_waiver")):
        db.document_templates.insert_one({**build_template_contract(kind, template_id=tid, barn_id=BARN,
                                                                    provider_template_id="p-1", status="active"),
                                          "created_at": "2026-09-01T00:00:00Z", "updated_at": "2026-09-01T00:00:00Z"})
    db.horses.insert_one({"id": "h_ef", "barn_id": BARN, "name": "Comet", "owner_id": "ef_owner",
                          "secondary_owner_ids": ["ef_coowner"], **STAMP, **horse})


def _create(client, **body):
    return client.post("/api/document-signatures/requests", headers=_h("ef_admin"),
                       json={"template_id": VET, "subject_user_id": "ef_owner", **body})


@pytest.mark.parametrize("subject", ["ef_owner", "ef_coowner"])
def test_the_form_names_the_owners_horse_and_its_ownership_period(client, isolated_app_database, subject):
    db = isolated_app_database
    _seed(db)
    made = _create(client, subject_user_id=subject, authorization_horse_id="h_ef")
    assert made.status_code == 200, made.text
    row = db.document_requests.find_one({"id": made.json()["id"]}, {"_id": 0})
    assert row["authorization_horse_id"] == "h_ef"
    assert row["owner_period"] == ["tr-1", "2026-11-01T00:00:00+00:00"]
    # Never horse_id: signed_copy_readers would let the horse's trainers open the signed copy.
    assert "horse_id" not in row


def test_the_period_is_the_one_the_record_reads_not_the_raw_stamp(client, isolated_app_database):
    """A note that kept the owners carries the earlier period through a newer stamp (core/emergency_vet_record)."""
    db = isolated_app_database
    _seed(db, emergency_vet_owner_change={"transfer_id": "tr-0", "at": "2026-10-01T00:00:00+00:00",
                                          "through_transfer": {"transfer_id": "tr-1",
                                                               "at": "2026-11-01T00:00:00+00:00"}})
    made = _create(client, authorization_horse_id="h_ef")
    assert made.status_code == 200, made.text
    row = db.document_requests.find_one({"id": made.json()["id"]}, {"_id": 0})
    assert row["owner_period"] == ["tr-0", "2026-10-01T00:00:00+00:00"]


@pytest.mark.parametrize("body,code", [
    ({}, "authorization_horse_required"),
    ({"authorization_horse_id": ""}, "authorization_horse_required"),
    ({"authorization_horse_id": "h_nowhere"}, "authorization_horse_not_found"),
    ({"authorization_horse_id": "h_ef", "subject_user_id": "ef_other"}, "authorization_subject_not_owner"),
    ({"template_id": WAIVER, "authorization_horse_id": "h_ef"}, "authorization_horse_not_for_this_form"),
])
def test_a_form_without_its_owners_horse_is_refused_and_writes_nothing(client, isolated_app_database, body, code):
    db = isolated_app_database
    _seed(db)
    refused = _create(client, **body)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == code
    assert refused.json()["detail"]["message"]
    assert db.document_requests.count_documents({}) == 0


@pytest.mark.parametrize("horse", [
    {"barn_id": "barn_elsewhere"},
    {"lifecycle_state": "merged", "merged_into_horse_id": "h_kept"},
    {"archived_at": "2026-11-15T00:00:00+00:00"},
])
def test_a_horse_from_another_barn_a_merged_profile_or_an_archived_horse_is_refused(client, isolated_app_database, horse):
    db = isolated_app_database
    _seed(db, **horse)
    refused = _create(client, authorization_horse_id="h_ef")
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "authorization_horse_not_found"
    assert db.document_requests.count_documents({}) == 0


def test_another_form_without_a_horse_is_made_as_before(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    made = _create(client, template_id=WAIVER)
    assert made.status_code == 200, made.text
    row = db.document_requests.find_one({"id": made.json()["id"]}, {"_id": 0})
    assert "authorization_horse_id" not in row and "owner_period" not in row


def test_a_guardians_copy_never_carries_the_horse():
    """A copy counts only through its parent row (paperwork_review excludes copies), so it holds no horse."""
    parent = {"id": "doc_req_p", "barn_id": BARN, "template_id": VET, "document_type": EMERGENCY,
              "subject_student_profile_id": "stu_1", "authorization_horse_id": "h_ef", "owner_period": ["tr-1", "x"]}
    copy = guardian_envelopes.child_row(parent, "guardian-1", ["guardian-1"])
    assert "authorization_horse_id" not in copy and "owner_period" not in copy and "horse_id" not in copy


# --- the paperwork review reads it per horse --------------------------------------------------------------------

NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
MEMBER = "owner-1"
PERIOD = ["tr-1", "2026-11-01T00:00:00+00:00"]


def template(tid="t-vet", **extra):
    return {"id": tid, "barn_id": "barn", "document_type": EMERGENCY, "display_name": "Emergency vet",
            "version": 1, "status": "active", "required_for_roles": ["horse_owner"],
            "requires_guardian_signature": False, "expires_after_days": None, **extra}


def form(rid, status="completed", subject=MEMBER, **extra):
    return {"id": rid, "barn_id": "barn", "template_id": "t-vet", "document_type": EMERGENCY,
            "subject_user_id": subject, "status": status, "local_status": status,
            "updated_at": "2026-12-01T00:00:00+00:00", **extra}


def horse(hid, name, owner=MEMBER, **extra):
    return {"id": hid, "barn_id": "barn", "name": name, "owner_id": owner, **STAMP, **extra}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_emergency_form_horse_test_" + uuid.uuid4().hex]
            try:
                for uid in (MEMBER, "owner-2"):
                    await db.users.insert_one({"id": uid, "role": "horse_owner", "barn_id": "barn",
                                               "minor_status": "adult"})
                    await db.account_memberships.insert_one({"user_id": uid, "barn_id": "barn", "role": "horse_owner",
                                                             "membership_status": "active"})
                await db.document_templates.insert_one(template())
                await scenario(db)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def vet_item(db, subject=MEMBER):
    result = await pr.review(db, barn_id="barn", subject_user_id=subject, now=NOW)
    return {item["document_type"]: item for item in result["items"]}[EMERGENCY]


def test_a_form_counts_for_the_horse_it_names_in_its_ownership_period(on_mongo):
    async def scenario(db):
        await db.horses.insert_one(horse("h1", "Comet"))
        await db.document_requests.insert_one(form("r1", authorization_horse_id="h1", owner_period=PERIOD))
        item = await vet_item(db)
        assert (item["finding"], item["reason"]) == ("match", "completed_on_current_version")
        assert [(h["horse_id"], h["horse_name"], h["finding"]) for h in item["horses"]] == [("h1", "Comet", "match")]
        assert any(s["id"] == "r1" for s in item["sources"])
    on_mongo(scenario)


def test_when_the_owners_change_the_form_stops_counting(on_mongo):
    """The member is still an owner, but a change of owners began a new period: the form is from an earlier one."""
    async def scenario(db):
        await db.horses.insert_one(horse("h1", "Comet", ownership_transfer_last_id="tr-2",
                                         ownership_transfer_last_at="2026-12-10T00:00:00+00:00"))
        await db.document_requests.insert_one(form("r1", authorization_horse_id="h1", owner_period=PERIOD))
        item = await vet_item(db)
        assert (item["finding"], item["reason"]) == ("gap", "form_from_an_earlier_ownership")
        assert item["horses"][0]["reason"] == "form_from_an_earlier_ownership"
    on_mongo(scenario)


def test_an_earlier_owners_form_never_counts_for_the_new_owner(on_mongo):
    async def scenario(db):
        await db.horses.insert_one(horse("h1", "Comet", owner="owner-2", ownership_transfer_last_id="tr-2",
                                         ownership_transfer_last_at="2026-12-10T00:00:00+00:00"))
        await db.document_requests.insert_one(form("r1", authorization_horse_id="h1", owner_period=PERIOD))
        item = await vet_item(db, subject="owner-2")
        assert (item["finding"], item["reason"]) == ("gap", "no_request")
        assert all(s["id"] != "r1" for s in item["sources"])
    on_mongo(scenario)


def test_a_form_that_names_no_horse_counts_for_no_horse(on_mongo):
    async def scenario(db):
        await db.horses.insert_one(horse("h1", "Comet"))
        await db.document_requests.insert_one(form("r-old"))
        item = await vet_item(db)
        assert (item["finding"], item["reason"]) == ("gap", "form_names_no_horse")
    on_mongo(scenario)


def test_each_horse_the_member_owns_needs_its_own_form(on_mongo):
    async def scenario(db):
        await db.horses.insert_many([horse("h2", "Dasher"), horse("h1", "Comet")])
        await db.document_requests.insert_one(form("r1", authorization_horse_id="h1", owner_period=PERIOD))
        item = await vet_item(db)
        assert [(h["horse_name"], h["finding"], h["reason"]) for h in item["horses"]] == [
            ("Comet", "match", "completed_on_current_version"), ("Dasher", "gap", "no_request")]
        assert (item["finding"], item["reason"]) == ("gap", "no_request")
    on_mongo(scenario)


def test_the_template_term_applies_to_each_horses_form(on_mongo):
    async def scenario(db):
        await db.document_templates.update_one({"id": "t-vet"}, {"$set": {"expires_after_days": 365}})
        await db.horses.insert_one(horse("h1", "Comet"))
        await db.document_requests.insert_one(form("r1", authorization_horse_id="h1", owner_period=PERIOD,
                                                   provider_status_changed_at="2025-09-01T00:00:00Z"))
        item = await vet_item(db)
        assert (item["finding"], item["reason"]) == ("gap", "completed_request_older_than_template_term")
    on_mongo(scenario)


def test_a_carried_period_still_counts(on_mongo):
    """A note that kept the owners moved the stamp but carried the period: the form made in it still counts."""
    async def scenario(db):
        await db.horses.insert_one(horse("h1", "Comet", ownership_transfer_last_id="tr-2",
                                         ownership_transfer_last_at="2026-12-10T00:00:00+00:00",
                                         emergency_vet_owner_change={
                                             "transfer_id": "tr-1", "at": "2026-11-01T00:00:00+00:00",
                                             "through_transfer": {"transfer_id": "tr-2",
                                                                  "at": "2026-12-10T00:00:00+00:00"}}))
        await db.document_requests.insert_one(form("r1", authorization_horse_id="h1", owner_period=PERIOD))
        item = await vet_item(db)
        assert (item["finding"], item["reason"]) == ("match", "completed_on_current_version")
    on_mongo(scenario)


@pytest.mark.parametrize("elsewhere", [
    {},
    {"barn_id": "other"},
    {"lifecycle_state": "merged", "merged_into_horse_id": "h-kept"},
    {"archived_at": "2026-11-15T00:00:00+00:00"},
    {"owner_id": "owner-2"},
])
def test_a_member_who_owns_no_current_horse_here_has_no_emergency_form_item(on_mongo, elsewhere):
    """The form has nothing to authorize for them, and the create route refuses one: no item, so nothing unsettled
    that no form could clear. Once they own a horse here, the item is back, as a gap until a form counts."""
    async def scenario(db):
        if elsewhere:
            await db.horses.insert_one(horse("h1", "Comet", **elsewhere))
        await db.document_requests.insert_one(form("r1", authorization_horse_id="h1", owner_period=PERIOD))
        result = await pr.review(db, barn_id="barn", subject_user_id=MEMBER, now=NOW)
        assert all(item["document_type"] != EMERGENCY for item in result["items"])
        assert result["summary"]["required"] == len(result["items"])
        await db.horses.insert_one(horse("h-new", "Nova"))
        item = await vet_item(db)
        assert (item["finding"], item["reason"]) == ("gap", "no_request")
        assert [h["horse_id"] for h in item["horses"]] == ["h-new"]
    on_mongo(scenario)


# --- the request form's saved draft keeps the horse ---------------------------------------------------------------

def test_a_request_draft_keeps_the_horse_and_checks_it_like_any_horse_a_form_names():
    from core import input_recovery as recovery
    recovery.validate_payload("quick_add_document_request", {
        "form": {"template_id": VET, "subject_user_id": "ef_owner", "authorization_horse_id": "h_ef"},
        "submission": None})
    # Restored, the draft's horse must still be a horse here (input_recovery.require_horse_here).
    assert recovery.NEW_NAME_REFERENCES["quick_add_document_request"]["authorization_horse_id"] is recovery._horse_here


def test_an_unsigned_form_that_names_no_horse_is_not_called_signed(on_mongo):
    async def scenario(db):
        await db.horses.insert_one(horse("h1", "Comet"))
        await db.document_requests.insert_one(form("r-sent", status="sent"))
        item = await vet_item(db)
        assert (item["finding"], item["reason"]) == ("gap", "no_request")
    on_mongo(scenario)


def test_a_subject_named_only_by_their_profile_is_checked_through_its_own_account(client, isolated_app_database):
    """A request may name the student profile instead of the login: the profile's own account must own the horse."""
    db = isolated_app_database
    _seed(db)
    db.student_profiles.insert_one({"id": "stu_ef", "barn_id": BARN, "user_id": "ef_owner", "display_name": "ef_owner",
                                    "birthdate": "1985-01-01", "minor_status": "adult", "status": "lesson_ready"})
    made = _create(client, subject_user_id=None, subject_student_profile_id="stu_ef", authorization_horse_id="h_ef")
    assert made.status_code == 200, made.text
    row = db.document_requests.find_one({"id": made.json()["id"]}, {"_id": 0})
    assert row["authorization_horse_id"] == "h_ef" and row["subject_student_profile_id"] == "stu_ef"


# --- a refusal from the sheet can be corrected and sent again; an amendment keeps the horse ----------------------

@pytest.mark.parametrize("body,code", [
    ({}, "authorization_horse_required"),
    ({"authorization_horse_id": "h_nowhere"}, "authorization_horse_not_found"),
    ({"authorization_horse_id": "h_ef", "subject_user_id": "ef_other"}, "authorization_subject_not_owner"),
    ({"template_id": WAIVER, "authorization_horse_id": "h_ef"}, "authorization_horse_not_for_this_form"),
])
def test_a_horse_refusal_from_the_request_sheet_is_clean_so_it_can_be_sent_again(client, isolated_app_database,
                                                                                 body, code):
    """The check only reads, so its 422 releases the Quick Add claim (refusal_writes_nothing): the sheet is told the
    attempt was rejected and may send again, rather than holding an attempt no receipt will complete."""
    db = isolated_app_database
    _seed(db)
    refused = client.post("/api/document-signatures/requests",
                          headers={**_h("ef_admin"), "X-Editor-Request-ID": "request-horse-0001"},
                          json={"template_id": VET, "subject_user_id": "ef_owner", **body})
    assert refused.status_code == 422, refused.text
    assert refused.json()["code"] == "quick_add_rejected", refused.text
    assert refused.json()["detail"]["code"] == code
    assert db.quick_add_command_receipts.count_documents({}) == 0
    assert db.document_requests.count_documents({}) == 0


def test_an_amendment_draft_keeps_the_horse_and_the_period_it_was_signed_in():
    """An amendment changes the text for the same horse and owner: its draft names the horse and keeps the signed
    form's period (not the horse's period now), so a later change of owners still ends it."""
    from core import agreement_amendments
    signed = {"id": "doc_req_signed", "barn_id": BARN, "template_id": VET, "document_type": EMERGENCY,
              "subject_user_id": "ef_owner", "authorization_horse_id": "h_ef", "owner_period": ["tr-1", "x"]}
    version = {"new_request_id": "doc_req_amend", "number": 1, "effective_from": "2026-12-21",
               "terms": {"text_version_id": "tv-2", "text_version": 2}}
    draft = agreement_amendments._draft(signed, {"id": "agr-1"}, version, {"version": 1}, "2026-12-01")
    assert draft["authorization_horse_id"] == "h_ef" and draft["owner_period"] == ["tr-1", "x"]
    assert "horse_id" not in draft
