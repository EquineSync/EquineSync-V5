"""FF-30-R002 PR B (COMMS_FEATURES=acknowledgement_receipts; #1701 item 18): an in-house acknowledgement (facility
rules, community programme, onboarding policy) can be accepted or refused in the app, bound to the exact stored text
version and its hash, with one receipt per request, never claimed as a legal signature.

Management offers the request in the app, which pins the template's newest stored text version to it. The adult it is
about reads that exact text and accepts or refuses it, echoing the version and hash. A minor's acknowledgement is a
guardian's (FD-2026-09-09-19) and is not offered here.

Real Mongo through the real routes.
"""
import asyncio
import json
import uuid

import httpx
import pytest
from fastapi import FastAPI, Request

from core import agreement_texts as texts
from core.document_workflows import build_template_contract
from core.mongo import mongo_client_kwargs
from notifications import ensure_notification_id_index

BARN = "barn"
ON = "acknowledgement_receipts"
RULES = "Arena rules\n1. Helmets on in the arena.\n2. Close the gate behind you.\n"
NEWER = RULES + "3. No lunging during lessons.\n"
PEOPLE = {
    "mgr": {"id": "mgr", "role": "barn_manager", "barn_id": BARN, "full_name": "Mia Manager", "email": "mia@example.test"},
    "owner": {"id": "owner", "role": "horse_owner", "barn_id": BARN, "full_name": "Olive Owner", "email": "o@example.test",
              "minor_status": "adult", "birthdate": "1985-01-01"},
    "other": {"id": "other", "role": "horse_owner", "barn_id": BARN, "full_name": "Otto Other", "email": "x@example.test",
              "minor_status": "adult", "birthdate": "1980-01-01"},
    "coach": {"id": "coach", "role": "trainer", "barn_id": BARN, "full_name": "Cleo Coach", "email": "c@example.test",
              "minor_status": "adult", "birthdate": "1979-01-01"},
}


@pytest.fixture
def run(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setenv("AI_FEATURES", "agreement_explanation")

    def go(scenario):
        async def main():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_ff30_r002_test_" + uuid.uuid4().hex]
            texts._indexed.discard(db.name)
            try:
                await texts.ensure_indexes(db)
                await ensure_notification_id_index(db)   # as start-up does: two presses at once write one notice
                await db.users.insert_many([{**p, "account_status": "active"} for p in PEOPLE.values()])
                await db.account_memberships.insert_one({"user_id": "owner", "barn_id": BARN, "role": "horse_owner",
                                                         "membership_status": "active"})
                await db.document_templates.insert_one({
                    **build_template_contract("arena_facility_rules_acknowledgement", template_id="tpl-ack",
                                              barn_id=BARN, status="active"),
                    "display_name": "Arena rules", "created_at": "2026-12-01T00:00:00Z"})
                await texts.add_version(db, template=await db.document_templates.find_one({"id": "tpl-ack"}, {"_id": 0}),
                                        text=RULES, created_by="mgr", expected_latest_version=0)

                async def current(request: Request):
                    return dict(PEOPLE[request.headers.get("X-As", "mgr")])
                from routes.document_signatures import build_router
                app = FastAPI()
                app.state.quick_add_db = db
                app.include_router(build_router(get_current_user=current, db=db, include_webhook=False), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(main())
    return go


def as_(uid):
    return {"X-As": uid}


async def new_request(api, subject="owner"):
    made = await api.post("/api/document-signatures/requests", headers=as_("mgr"),
                          json={"template_id": "tpl-ack", "subject_user_id": subject})
    assert made.status_code == 200, made.text
    return made.json()["id"]


def offer(api, rid, who="mgr"):
    return api.post(f"/api/document-signatures/requests/{rid}/acknowledgement-offer", headers=as_(who))


def read(api, rid, who="owner"):
    return api.get(f"/api/owner-portal/documents/{rid}/acknowledgement", headers=as_(who))


def decide(api, rid, decision, version, who="owner", **extra):
    return api.post(f"/api/owner-portal/documents/{rid}/acknowledgement", headers=as_(who),
                    json={"decision": decision, "version_id": version["id"], "sha256": version["sha256"], **extra})


async def stored(db):
    return await texts.latest(db, barn_id=BARN, template_id="tpl-ack")


def test_an_offer_pins_the_newest_stored_text_and_tells_the_signer_in_the_app(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        template = await db.document_templates.find_one({"id": "tpl-ack"}, {"_id": 0})
        await texts.add_version(db, template=template, text=NEWER, created_by="mgr", expected_latest_version=1)
        r = await offer(api, rid)
        assert r.status_code == 200, r.text
        version = await stored(db)
        row = await db.document_requests.find_one({"id": rid}, {"_id": 0})
        offered = row["acknowledgement"]["offered"]
        assert (offered["version_id"], offered["version"], offered["sha256"]) == (version["id"], 2, version["sha256"])
        assert offered["by"] == "mgr" and row["local_status"] == "sent" and row["status"] == "sent"
        told = await db.notifications.find({"user_id": "owner"}, {"_id": 0}).to_list(None)
        assert len(told) == 1 and told[0]["event_type"] == "document_request.acknowledgement_offered"
        # It opens My Documents, in the request's own barn.
        assert told[0]["link"] == "/owner-documents" and told[0]["barn_id"] == BARN
        listed = (await api.get("/api/owner-portal/documents", headers=as_("owner"))).json()["documents"]
        [mine] = [d for d in listed if d["id"] == rid]
        assert mine["acknowledgement"] == {"state": "offered", "version": 2}
        logged = await db.audit_log.find_one({"action": "document_request.acknowledgement_offered"}, {"_id": 0})
        assert logged["metadata"]["status"] == "sent" and logged["metadata"]["version"] == 2
    run(scenario)


def test_the_signer_reads_the_exact_text_offered_even_after_a_newer_version(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        await offer(api, rid)
        offered = await stored(db)
        template = await db.document_templates.find_one({"id": "tpl-ack"}, {"_id": 0})
        await texts.add_version(db, template=template, text=NEWER, created_by="mgr", expected_latest_version=1)
        r = await read(api, rid)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["text"] == RULES and body["version"] == 1 and body["sha256"] == offered["sha256"]
        assert body["version_id"] == offered["id"] and body["receipt"] is None
    run(scenario)


def test_accepting_writes_one_receipt_bound_to_the_version_and_never_a_legal_signature(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        await offer(api, rid)
        version = await stored(db)
        r = await decide(api, rid, "accept", version)
        assert r.status_code == 200, r.text
        row = await db.document_requests.find_one({"id": rid}, {"_id": 0})
        receipt = row["acknowledgement"]["receipt"]
        assert receipt["decision"] == "accept" and receipt["by"] == "owner"
        assert (receipt["version_id"], receipt["version"], receipt["sha256"]) == (version["id"], 1, version["sha256"])
        assert receipt["signature_scope"] == "local_acknowledgement_only"
        assert receipt["legal_signature_status"] == "not_legal_signature"
        assert row["local_status"] == "completed" and "signed" not in str(row.get("status"))
        assert r.json()["receipt"]["decision"] == "accept"
        # One receipt per instrument: a second decision is refused and the first stands.
        again = await decide(api, rid, "refuse", version)
        assert again.status_code == 409 and again.json()["detail"]["code"] == "acknowledgement_already_decided"
        assert (await db.document_requests.find_one({"id": rid}, {"_id": 0}))["acknowledgement"]["receipt"] == receipt
        listed = (await api.get("/api/owner-portal/documents", headers=as_("owner"))).json()["documents"]
        [mine] = [d for d in listed if d["id"] == rid]
        assert mine["acknowledgement"] == {"state": "accepted", "version": 1}
        logged = await db.audit_log.find_one({"action": "document_request.acknowledgement_decided"}, {"_id": 0})
        assert logged["metadata"]["status"] == "completed" and logged["metadata"]["decision"] == "accept"
    run(scenario)


def test_refusing_is_recorded_and_ends_the_request(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        await offer(api, rid)
        r = await decide(api, rid, "refuse", await stored(db))
        assert r.status_code == 200, r.text
        row = await db.document_requests.find_one({"id": rid}, {"_id": 0})
        assert row["acknowledgement"]["receipt"]["decision"] == "refuse"
        assert row["local_status"] == "declined"
    run(scenario)


@pytest.mark.parametrize("change", ["sha256", "version_id"])
def test_a_decision_on_text_other_than_the_one_offered_is_refused(run, monkeypatch, change):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        await offer(api, rid)
        version = dict(await stored(db))
        version[{"sha256": "sha256", "version_id": "id"}[change]] = "0" * 64
        r = await decide(api, rid, "accept", version)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "acknowledgement_text_changed", r.text
        assert "receipt" not in (await db.document_requests.find_one({"id": rid}, {"_id": 0}))["acknowledgement"]
    run(scenario)


def test_only_the_person_it_was_offered_to_reads_or_decides(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        await offer(api, rid)
        version = await stored(db)
        # Even someone the request lists as a signer: only the person it is about responds.
        await db.document_requests.update_one({"id": rid}, {"$set": {"required_signer_user_ids": ["owner", "other"],
                                                                     "guardian_user_ids": ["other"]}})
        assert (await read(api, rid, who="other")).status_code == 404
        assert (await decide(api, rid, "accept", version, who="other")).status_code == 404
        assert (await decide(api, rid, "accept", version, who="mgr")).status_code == 403
        assert "receipt" not in (await db.document_requests.find_one({"id": rid}, {"_id": 0}))["acknowledgement"]
    run(scenario)


def test_a_request_not_offered_has_nothing_to_read_or_decide(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        assert (await read(api, rid)).status_code == 404
        assert (await decide(api, rid, "accept", await stored(db))).status_code == 404
    run(scenario)


def test_an_offer_is_refused_without_stored_text_for_a_minor_for_a_docusign_agreement_or_twice(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        assert (await offer(api, rid)).status_code == 200
        again = await offer(api, rid)
        assert again.status_code == 409 and again.json()["detail"]["code"] == "acknowledgement_already_offered"

        await db.document_requests.insert_one({**(await db.document_requests.find_one({"id": rid}, {"_id": 0, "acknowledgement": 0})),
                                               "id": "minor-1", "minor_status": "minor_13_to_17", "status": "draft",
                                               "local_status": "draft"})
        minor = await offer(api, "minor-1")
        assert minor.status_code == 422 and minor.json()["detail"]["code"] == "guardian_acknowledgement_not_available"

        await db.document_requests.insert_one({**(await db.document_requests.find_one({"id": "minor-1"}, {"_id": 0})),
                                               "id": "ds-1", "minor_status": "adult", "workflow_kind": "provider_signature"})
        ds = await offer(api, "ds-1")
        assert ds.status_code == 422 and ds.json()["detail"]["code"] == "not_an_acknowledgement"

        await db[texts.COLLECTION].delete_many({})
        await db.document_requests.insert_one({**(await db.document_requests.find_one({"id": "minor-1"}, {"_id": 0})),
                                               "id": "no-text", "minor_status": "adult"})
        none = await offer(api, "no-text")
        assert none.status_code == 422 and none.json()["detail"]["code"] == "acknowledgement_text_required"
        for refused in ("minor-1", "ds-1", "no-text"):
            row = await db.document_requests.find_one({"id": refused}, {"_id": 0})
            assert "acknowledgement" not in row and row["local_status"] == "draft"
        assert await db.notifications.count_documents({}) == 1
    run(scenario)


def test_only_barn_management_offers(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        assert (await offer(api, rid, who="owner")).status_code == 403
    run(scenario)


def test_the_paperwork_review_reads_an_accepted_acknowledgement_as_done_and_a_refused_one_as_not(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        from core import paperwork_review
        rid = await new_request(api)
        await offer(api, rid)
        await decide(api, rid, "accept", await stored(db))
        review = await paperwork_review.review(db, barn_id=BARN, subject_user_id="owner")
        [item] = [i for i in review["items"] if i["document_type"] == "arena_facility_rules_acknowledgement"]
        assert item["finding"] == "match", item

        rid2 = await new_request(api)
        await db.document_requests.delete_one({"id": rid})
        await offer(api, rid2)
        await decide(api, rid2, "refuse", await stored(db))
        review = await paperwork_review.review(db, barn_id=BARN, subject_user_id="owner")
        [item] = [i for i in review["items"] if i["document_type"] == "arena_facility_rules_acknowledgement"]
        assert item["finding"] == "gap" and item["reason"] == "request_not_completed", item
    run(scenario)


def test_switched_off_the_routes_are_absent_and_the_list_is_as_before(run, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)

    async def scenario(db, api):
        rid = await new_request(api)
        assert (await offer(api, rid)).status_code == 404
        assert (await read(api, rid)).status_code == 404
        assert (await decide(api, rid, "accept", await stored(db))).status_code == 404
        listed = (await api.get("/api/owner-portal/documents", headers=as_("owner"))).json()["documents"]
        assert all("acknowledgement" not in d for d in listed)
        managed = (await api.get("/api/document-signatures/requests", headers=as_("mgr"))).json()
        assert managed["acknowledgement_receipts_enabled"] is False
        assert all("acknowledgement" not in r for r in managed["requests"])
    run(scenario)


def test_an_offer_needs_someone_who_can_open_my_documents(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api, subject="coach")
        r = await offer(api, rid)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "acknowledgement_reader_not_available", r.text
        row = await db.document_requests.find_one({"id": rid}, {"_id": 0})
        assert "acknowledgement" not in row and row["local_status"] == "draft"
        assert await db.notifications.count_documents({}) == 0
    run(scenario)


def test_an_adult_without_an_account_is_told_so_not_that_a_guardian_answers(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        await db.document_requests.update_one({"id": rid}, {"$set": {"subject_user_id": None}})
        r = await offer(api, rid)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "acknowledgement_account_required", r.text
    run(scenario)


def test_the_age_is_read_again_so_someone_who_now_reads_as_a_minor_is_never_offered_or_answers(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)                                             # made while they read as an adult
        version = await stored(db)
        await db.users.update_one({"id": "owner"}, {"$set": {"minor_status": "minor_13_to_17", "birthdate": "2011-05-01"}})
        r = await offer(api, rid)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "guardian_acknowledgement_not_available", r.text
        # Offered while an adult, then reading as a minor: no answer is taken.
        await db.users.update_one({"id": "owner"}, {"$set": {"minor_status": "adult", "birthdate": "1985-01-01"}})
        assert (await offer(api, rid)).status_code == 200
        await db.users.update_one({"id": "owner"}, {"$set": {"minor_status": "minor_13_to_17", "birthdate": "2011-05-01"}})
        r = await decide(api, rid, "accept", version)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "guardian_acknowledgement_not_available", r.text
        assert "receipt" not in (await db.document_requests.find_one({"id": rid}, {"_id": 0}))["acknowledgement"]
    run(scenario)


def test_the_single_request_read_never_shows_the_receipt_or_who_answered(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        await offer(api, rid)
        await decide(api, rid, "refuse", await stored(db), reason="Private reason")
        one = (await api.get(f"/api/document-signatures/requests/{rid}", headers=as_("mgr"))).json()
        assert "acknowledgement" not in one and "Private reason" not in str(one)
        listed = (await api.get("/api/document-signatures/requests", headers=as_("mgr"))).json()["requests"]
        [row] = [r for r in listed if r["id"] == rid]
        assert row["acknowledgement"] == {"state": "refused", "version": 1} and "Private reason" not in str(row)
    run(scenario)


def test_with_stored_agreement_text_switched_off_it_reads_as_off(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        monkeypatch.delenv("AI_FEATURES", raising=False)                        # text can't be stored or offered
        assert (await offer(api, rid)).status_code == 404
        managed = (await api.get("/api/document-signatures/requests", headers=as_("mgr"))).json()
        assert managed["acknowledgement_receipts_enabled"] is False
    run(scenario)


async def member_elsewhere(db, uid, *, home_role, home_barn, role_here=None):
    """Someone whose home barn is another one, with (or without) a facility membership in this barn."""
    await db.users.insert_one({"id": uid, "role": home_role, "barn_id": home_barn, "full_name": uid.title(),
                               "email": f"{uid}@example.test", "minor_status": "adult", "birthdate": "1980-01-01",
                               "account_status": "active"})
    if role_here:
        await db.account_memberships.insert_one({"user_id": uid, "barn_id": BARN, "role": role_here,
                                                 "membership_status": "active", "account_type": "facility"})


@pytest.mark.parametrize("uid, home_role, role_here, offered", [
    ("alice", "horse_owner", "trainer", False),     # an owner at home, but a trainer here: can't open My Documents here
    ("bob", "trainer", "rider", True),              # a trainer at home, but a rider here: answers it here
    ("zed", "horse_owner", None, False),            # not a member of this barn at all
])
def test_an_offer_goes_by_the_persons_role_in_the_requests_own_barn(run, monkeypatch, uid, home_role, role_here, offered):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await member_elsewhere(db, uid, home_role=home_role, home_barn="home-barn", role_here=role_here)
        rid = await new_request(api, subject=uid)
        r = await offer(api, rid)
        if offered:
            assert r.status_code == 200, r.text
        else:
            assert r.status_code == 422 and r.json()["detail"]["code"] == "acknowledgement_reader_not_available", r.text
            assert "acknowledgement" not in await db.document_requests.find_one({"id": rid}, {"_id": 0})
            assert await db.notifications.count_documents({}) == 0
    run(scenario)


@pytest.mark.parametrize("profile, offered", [
    ({"id": "sp-adult", "birthdate": "1985-01-01", "minor_status": "adult", "user_id": "owner"}, True),
    # A minor's profile the account's own records don't reach (not linked to the account): the stricter reading counts.
    ({"id": "sp-teen", "birthdate": "2011-05-01", "minor_status": "minor_13_to_17", "user_id": None}, False),
    (None, False),                                                                # named but missing: never adult
])
def test_a_named_student_profile_is_read_too_and_the_stricter_age_counts(run, monkeypatch, profile, offered):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        if profile:
            await db.student_profiles.insert_one({**profile, "barn_id": BARN, "status": "lesson_ready"})
        await db.document_requests.update_one({"id": rid}, {"$set": {"subject_student_profile_id": (profile or {}).get("id", "sp-gone")}})
        r = await offer(api, rid)
        if offered:
            assert r.status_code == 200, r.text
        else:
            assert r.status_code == 422 and r.json()["detail"]["code"] == "guardian_acknowledgement_not_available", r.text
    run(scenario)


@pytest.mark.parametrize("cant_sign_in", [{"account_status": "suspended"}, {"email_verified": False}],
                         ids=["suspended", "email-unverified"])
def test_an_account_that_cant_sign_in_is_never_offered_one(run, monkeypatch, cant_sign_in):
    # Sign-in also needs a verified email where that is enforced (core/config.user_verification_ok; the lead's review
    # of #2002, point 6, which the agreement amendments' signer check shares).
    monkeypatch.setenv("COMMS_FEATURES", ON)
    monkeypatch.setenv("ENFORCE_EMAIL_VERIFICATION", "true")

    async def scenario(db, api):
        rid = await new_request(api)
        await db.users.update_one({"id": "owner"}, {"$set": cant_sign_in})
        r = await offer(api, rid)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "acknowledgement_reader_not_available", r.text
        assert "acknowledgement" not in await db.document_requests.find_one({"id": rid}, {"_id": 0})
        assert await db.notifications.count_documents({}) == 0
    run(scenario)


@pytest.mark.parametrize("stored", [{}, {"barn_id": ""}, {"barn_id": None}])
def test_a_legacy_account_with_no_barn_stored_is_read_in_the_primary_barn(run, stored):
    """A users row with no barn stored signs in to the primary barn (core/tenancy.resolve_barn_id, as get_current_user
    reads it), so that is where it can open My Documents and answer: its home role counts there, as it would anywhere."""
    from core import acknowledgement_receipts as receipts
    from core.tenancy import PRIMARY_BARN_ID

    async def scenario(db, api):
        await db.users.insert_one({"id": "legacy", "role": "horse_owner", "full_name": "Lee Legacy", "email": "l@example.test",
                                   "account_status": "active", "minor_status": "adult", **stored})
        assert await receipts._role_here(db, {"subject_user_id": "legacy", "barn_id": PRIMARY_BARN_ID}) == "horse_owner"
        assert await receipts._role_here(db, {"subject_user_id": "legacy", "barn_id": BARN}) is None
    run(scenario)


def test_a_legacy_account_is_read_with_the_role_it_signs_in_with_not_a_membership_row_in_its_own_barn(run):
    """Review 5: with no barn stored, a primary-barn membership row is a row in its own home barn, which signing in passes
    over for the home role (core/active_barn). So a barn manager there is read as a barn manager, who can't open My
    Documents, never as the horse owner a stray row says."""
    from core import acknowledgement_receipts as receipts
    from core.tenancy import PRIMARY_BARN_ID

    async def scenario(db, api):
        await db.users.insert_one({"id": "legacy-mgr", "role": "barn_manager", "full_name": "Lee Manager",
                                   "email": "lm@example.test", "account_status": "active", "minor_status": "adult"})
        await db.account_memberships.insert_one({"user_id": "legacy-mgr", "barn_id": PRIMARY_BARN_ID, "account_id": PRIMARY_BARN_ID,
                                                 "role": "horse_owner", "membership_status": "active",
                                                 "account_type": "facility", "role_status": "active"})
        assert await receipts._role_here(db, {"subject_user_id": "legacy-mgr", "barn_id": PRIMARY_BARN_ID}) == "barn_manager"
    run(scenario)


def test_an_offer_whose_notice_fails_still_stands_and_a_retry_sends_the_notice(run, monkeypatch):
    """Review 11: the offer is written before its notice. A notice that fails never turns a written offer into "it
    couldn't be offered"; a retry (refused as already offered) sends the notice an earlier offer couldn't, once."""
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import in_app_notices
    real = in_app_notices.update_one
    failures = []

    async def flaky(*args, **kwargs):
        if not failures:
            failures.append(1)
            raise RuntimeError("the notice couldn't be written")
        return await real(*args, **kwargs)

    async def scenario(db, api):
        rid = await new_request(api)
        monkeypatch.setattr(in_app_notices, "update_one", flaky)
        first = await offer(api, rid)
        assert first.status_code == 200, first.text
        assert (await db.document_requests.find_one({"id": rid}, {"_id": 0}))["acknowledgement"]["offered"]
        assert await db.notifications.count_documents({}) == 0
        again = await offer(api, rid)
        assert again.status_code == 409 and again.json()["detail"]["code"] == "acknowledgement_already_offered", again.text
        assert await db.notifications.count_documents({"user_id": "owner"}) == 1
        assert (await offer(api, rid)).status_code == 409
        assert await db.notifications.count_documents({"user_id": "owner"}) == 1
    run(scenario)


def test_a_retry_after_an_answer_never_sends_a_late_read_and_respond_notice(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        assert (await offer(api, rid)).status_code == 200
        assert (await decide(api, rid, "accept", await stored(db))).status_code == 200
        await db.notifications.delete_many({})
        assert (await offer(api, rid)).status_code == 409
        assert await db.notifications.count_documents({}) == 0
    run(scenario)


def test_a_racing_second_offer_reads_the_offer_as_it_is_now_before_telling(run, monkeypatch):
    """Review 12: two offers racing. The loser's snapshot has no offer, but the row does: it is told from the row as it
    is now (unanswered here), dated now, and refused as already offered."""
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import acknowledgement_receipts as receipts
    from core import in_app_notices
    real, calls = in_app_notices.update_one, []

    async def first_fails(*args, **kwargs):
        calls.append(args[2]["$setOnInsert"]["created_at"])
        if len(calls) == 1:
            raise RuntimeError("the notice couldn't be written")
        return await real(*args, **kwargs)

    async def scenario(db, api):
        rid = await new_request(api)
        stale = await db.document_requests.find_one({"id": rid}, {"_id": 0})
        monkeypatch.setattr(in_app_notices, "update_one", first_fails)
        assert (await offer(api, rid)).status_code == 200
        with pytest.raises(receipts.Refused) as refused:
            await receipts.offer(db, collection="document_requests", request=stale, user=dict(PEOPLE["mgr"]), reader_roles={"horse_owner"})
        assert refused.value.detail()["code"] == "acknowledgement_already_offered"
        [notice] = await db.notifications.find({"user_id": "owner"}, {"_id": 0}).to_list(None)
        offered_at = (await db.document_requests.find_one({"id": rid}))["acknowledgement"]["offered"]["at"]
        assert notice["created_at"] > offered_at
    run(scenario)


def test_an_answer_written_after_the_routes_read_stops_a_late_notice(run, monkeypatch):
    """Review 12: the early "already offered" path reads the row as it is now, not the route's snapshot: an answer
    written meanwhile means no "read and respond" notice."""
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import acknowledgement_receipts as receipts

    async def scenario(db, api):
        rid = await new_request(api)
        assert (await offer(api, rid)).status_code == 200
        snapshot = await db.document_requests.find_one({"id": rid}, {"_id": 0})     # offered, unanswered
        assert (await decide(api, rid, "accept", await stored(db))).status_code == 200
        await db.notifications.delete_many({})
        with pytest.raises(receipts.Refused):
            await receipts.offer(db, collection="document_requests", request=snapshot, user=dict(PEOPLE["mgr"]), reader_roles={"horse_owner"})
        assert await db.notifications.count_documents({}) == 0
    run(scenario)


def test_an_offer_already_made_is_said_so_even_when_its_templates_text_now_fails_its_check(run, monkeypatch):
    """Review 13: "already offered" is read before the template's text, so a second offer answers that (and the offer
    card reloads on it), never the text check's refusal, which is about offering afresh."""
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        assert (await offer(api, rid)).status_code == 200
        await db[texts.COLLECTION].update_many({"template_id": "tpl-ack"}, {"$set": {"text": "Changed after it was stored"}})
        with pytest.raises(texts.AgreementTextError):
            await stored(db)                   # the template's text now fails its check
        again = await offer(api, rid)
        assert again.status_code == 409 and again.json()["detail"]["code"] == "acknowledgement_already_offered", again.text
    run(scenario)


def test_with_approved_template_issuance_on_a_fresh_offer_is_refused_and_nothing_is_written(run, monkeypatch):
    """CodeRabbit on #1950: offering issues the request (it is marked sent and the person told), so with
    approved_template_issuance on it waits on template approval as sending does (#1944). A request made before that
    switch went on is refused at offer, with the gate's own answer, and nothing is written or told."""
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)                     # made while the approval switch was off
        monkeypatch.setenv("COMMS_FEATURES", ON + ",approved_template_issuance")
        r = await offer(api, rid)
        assert r.status_code == 409, r.text
        from core import template_approvals
        assert r.json()["detail"] == {
            "code": "approval_profile_needed", "dependency": "template_approval_policy",
            "message": "This acknowledgement's template isn't approved for issuing yet, so it wasn't offered. "
                       + template_approvals.WAITS}
        assert "acknowledgement" not in await db.document_requests.find_one({"id": rid}, {"_id": 0})
        assert (await db.document_requests.find_one({"id": rid}))["status"] == "draft"
        assert await db.notifications.count_documents({}) == 0
    run(scenario)


def test_with_approved_template_issuance_on_an_offer_made_before_still_says_already_offered_and_sends_the_missed_notice(run, monkeypatch):
    """An offer made before the approval switch went on stands: a retry answers "already offered" (never the approval
    refusal), and sends the notice the first offer couldn't."""
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import in_app_notices
    real, failed = in_app_notices.update_one, []

    async def fails_first(*args, **kwargs):
        if not failed:
            failed.append(1)
            raise RuntimeError("the notice couldn't be written")
        return await real(*args, **kwargs)

    async def scenario(db, api):
        rid = await new_request(api)
        monkeypatch.setattr(in_app_notices, "update_one", fails_first)
        assert (await offer(api, rid)).status_code == 200
        assert await db.notifications.count_documents({}) == 0
        monkeypatch.setenv("COMMS_FEATURES", ON + ",approved_template_issuance")
        again = await offer(api, rid)
        assert again.status_code == 409 and again.json()["detail"]["code"] == "acknowledgement_already_offered", again.text
        assert await db.notifications.count_documents({"user_id": "owner"}) == 1
    run(scenario)


# --- a decision on another barn's request (owner_document_contexts on; CodeRabbit on #1950) ----------------------------

async def rider_from_elsewhere(db, monkeypatch, role_here="rider", home_role="horse_owner"):
    """Bob works from his home barn, where he holds `home_role`, and holds `role_here` in this barn, whose request he
    answers from My Documents with this barn named (owner_document_contexts)."""
    await member_elsewhere(db, "bob", home_role=home_role, home_barn="home-barn", role_here=role_here)
    monkeypatch.setitem(PEOPLE, "bob", {"id": "bob", "role": home_role, "barn_id": "home-barn", "full_name": "Bob",
                                        "email": "bob@example.test", "minor_status": "adult", "birthdate": "1980-01-01"})


def here(path):
    return f"{path}?barn_id={BARN}"


def test_a_decision_on_another_barns_request_is_filed_in_that_barns_audit(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", f"{ON},owner_document_contexts")

    async def scenario(db, api):
        await rider_from_elsewhere(db, monkeypatch)
        rid = await new_request(api, subject="bob")
        assert (await offer(api, rid)).status_code == 200
        version = await stored(db)
        r = await api.post(here(f"/api/owner-portal/documents/{rid}/acknowledgement"), headers=as_("bob"),
                           json={"decision": "accept", "version_id": version["id"], "sha256": version["sha256"]})
        assert r.status_code == 200, r.text
        logged = await db.audit_log.find_one({"action": "document_request.acknowledgement_decided"}, {"_id": 0})
        assert logged["barn_id"] == BARN and logged["resource_id"] == rid
        assert logged["actor_role"] == "rider"   # the role held in that barn, not "horse_owner" at home
    run(scenario)


@pytest.mark.parametrize("home_role, role_here, refused", [("horse_owner", "rider", True), ("rider", "horse_owner", False)])
def test_a_read_only_issuing_barn_refuses_the_decision_but_still_shows_the_text(run, monkeypatch, home_role, role_here,
                                                                                refused):
    # Read-only (FF-35-R006) stops new records, judged in the barn the request belongs to, by the role held there, not
    # only in the barn being worked in. A horse owner there is exempt (the founder's carve-out; the gate's other
    # exemptions, platform staff and the routes allowed while read-only, don't reach this answer).
    monkeypatch.setenv("COMMS_FEATURES", f"{ON},owner_document_contexts")
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")

    async def scenario(db, api):
        await rider_from_elsewhere(db, monkeypatch, role_here=role_here, home_role=home_role)
        rid = await new_request(api, subject="bob")
        assert (await offer(api, rid)).status_code == 200
        await db.barns.insert_many([{"id": BARN, "name": "Home", "status": "active", "dunning_read_only": True},
                                    {"id": "home-barn", "name": "Bob's", "status": "active"}])
        version = await stored(db)
        shown = await api.get(here(f"/api/owner-portal/documents/{rid}/acknowledgement"), headers=as_("bob"))
        assert shown.status_code == 200, shown.text
        r = await api.post(here(f"/api/owner-portal/documents/{rid}/acknowledgement"), headers=as_("bob"),
                           json={"decision": "accept", "version_id": version["id"], "sha256": version["sha256"]})
        row = await db.document_requests.find_one({"id": rid}, {"_id": 0})
        if refused:
            assert r.status_code == 403, r.text
            assert r.json()["detail"].startswith("This barn is read-only")
            assert "receipt" not in row["acknowledgement"] and row.get("local_status") != "completed"
            assert await db.audit_log.count_documents({"action": "document_request.acknowledgement_decided"}) == 0
        else:
            assert r.status_code == 200, r.text
            assert row["acknowledgement"]["receipt"]["decision"] == "accept"
            logged = await db.audit_log.find_one({"action": "document_request.acknowledgement_decided"}, {"_id": 0})
            assert (logged["barn_id"], logged["actor_role"]) == (BARN, "horse_owner")
    run(scenario)


# --- the lead's post-merge review of #1950 (comment 7674998343) ---------------------------------------------------------

def tell_again(api, rid, who="mgr"):
    return api.post(f"/api/document-signatures/requests/{rid}/acknowledgement-notice", headers=as_(who))


async def managed_row(api, rid):
    listed = (await api.get("/api/document-signatures/requests", headers=as_("mgr"))).json()["requests"]
    return next(r for r in listed if r["id"] == rid)


def test_an_offer_whose_notice_couldnt_be_written_says_so_and_management_can_tell_them_again(run, monkeypatch):
    # Item 1: a notice that fails leaves the offer standing; management sees the person wasn't told, and tells them.
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import acknowledgement_receipts as ar
    real = ar._tell

    async def scenario(db, api):
        told = await new_request(api)
        assert (await offer(api, told)).status_code == 200
        assert (await managed_row(api, told))["acknowledgement"] == {"state": "offered", "version": 1, "told": True}

        rid = await new_request(api)

        async def broken(*_args, **_kwargs):
            raise RuntimeError("bell down")
        monkeypatch.setattr(ar, "_tell", broken)
        assert (await offer(api, rid)).status_code == 200
        assert (await managed_row(api, rid))["acknowledgement"] == {"state": "offered", "version": 1, "told": False}
        assert await db.notifications.count_documents({"event_id": rid}) == 0

        monkeypatch.setattr(ar, "_tell", real)
        r = await tell_again(api, rid)
        assert r.status_code == 200, r.text
        assert r.json() == {"request_id": rid, "acknowledgement": {"state": "offered", "version": 1, "told": True}}
        assert (await managed_row(api, rid))["acknowledgement"]["told"] is True
        assert await db.notifications.count_documents({"event_id": rid}) == 1
        # Telling again once told changes nothing: still one notice.
        assert (await tell_again(api, rid)).status_code == 200
        assert await db.notifications.count_documents({"event_id": rid}) == 1
        # The person's own list never says whether they were told.
        listed = (await api.get("/api/owner-portal/documents", headers=as_("owner"))).json()["documents"]
        assert next(d for d in listed if d["id"] == rid)["acknowledgement"] == {"state": "offered", "version": 1}
    run(scenario)


def test_a_notice_that_still_cant_be_written_is_said_and_the_offer_stands(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import acknowledgement_receipts as ar

    async def broken(*_args, **_kwargs):
        raise RuntimeError("bell down")
    monkeypatch.setattr(ar, "_tell", broken)

    async def scenario(db, api):
        rid = await new_request(api)
        await offer(api, rid)
        r = await tell_again(api, rid)
        assert r.status_code == 503, r.text
        assert r.json()["detail"]["code"] == "acknowledgement_notice_not_written"
        assert (await managed_row(api, rid))["acknowledgement"] == {"state": "offered", "version": 1, "told": False}
    run(scenario)


def test_telling_again_is_for_management_while_it_is_unanswered(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        r = await tell_again(api, rid)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "acknowledgement_not_offered", r.text
        await offer(api, rid)
        assert (await tell_again(api, rid, who="owner")).status_code == 403
        assert (await tell_again(api, rid, who="coach")).status_code == 403
        await decide(api, rid, "accept", await stored(db))
        r = await tell_again(api, rid)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "acknowledgement_already_decided", r.text
        monkeypatch.delenv("COMMS_FEATURES")
        assert (await tell_again(api, rid)).status_code == 404
    run(scenario)


@pytest.mark.parametrize("change, code", [("now_a_minor", "guardian_acknowledgement_not_available"),
                                          ("left_the_barn", "acknowledgement_reader_not_available")])
def test_an_offer_already_made_is_said_so_first_even_when_the_person_has_since_changed(run, monkeypatch, change, code):
    # Item 3: "already offered" is answered before age and role. A missed notice goes only to someone who can still
    # answer it (review 2): never to a person who now reads as a minor or has left the barn, and telling again says why.
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import acknowledgement_receipts as ar
    real = ar._tell

    async def scenario(db, api):
        rid = await new_request(api)

        async def broken(*_args, **_kwargs):
            raise RuntimeError("bell down")
        monkeypatch.setattr(ar, "_tell", broken)
        await offer(api, rid)
        monkeypatch.setattr(ar, "_tell", real)
        if change == "now_a_minor":
            await db.users.update_one({"id": "owner"}, {"$set": {"minor_status": "minor_13_to_17",
                                                                 "birthdate": "2012-01-01"}})
        else:
            await db.account_memberships.delete_many({"user_id": "owner"})
            await db.users.update_one({"id": "owner"}, {"$set": {"barn_id": "elsewhere"}})
        r = await offer(api, rid)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "acknowledgement_already_offered", r.text
        assert await db.notifications.count_documents({"event_id": rid}) == 0
        assert (await managed_row(api, rid))["acknowledgement"]["told"] is False
        again = await tell_again(api, rid)
        assert again.status_code == 422 and again.json()["detail"]["code"] == code, again.text
        assert await db.notifications.count_documents({"event_id": rid}) == 0
        assert await db.audit_log.count_documents({"action": "document_request.acknowledgement_retold"}) == 0
    run(scenario)


def test_a_second_offer_that_sends_a_missed_notice_records_them_as_told(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import acknowledgement_receipts as ar
    real = ar._tell

    async def scenario(db, api):
        rid = await new_request(api)

        async def broken(*_args, **_kwargs):
            raise RuntimeError("bell down")
        monkeypatch.setattr(ar, "_tell", broken)
        await offer(api, rid)
        monkeypatch.setattr(ar, "_tell", real)
        assert (await offer(api, rid)).status_code == 409
        assert await db.notifications.count_documents({"event_id": rid}) == 1
        assert (await managed_row(api, rid))["acknowledgement"]["told"] is True
    run(scenario)


@pytest.mark.parametrize("result", ["held", "guardian_only"])
def test_a_notice_held_or_sent_only_to_guardians_is_not_told(run, monkeypatch, result):
    # Review 2: a notice the minor-communication rules hold (or send to guardians only) reached nobody who can answer.
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import in_app_notices

    async def kept_back(*_args, **_kwargs):
        return in_app_notices._Result(**{result: True})
    monkeypatch.setattr(in_app_notices, "update_one", kept_back)

    async def scenario(db, api):
        rid = await new_request(api)
        await offer(api, rid)
        assert (await managed_row(api, rid))["acknowledgement"]["told"] is False
        r = await tell_again(api, rid)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "acknowledgement_notice_held", r.text
        assert (await managed_row(api, rid))["acknowledgement"]["told"] is False
    run(scenario)


def test_telling_again_is_audited_once_when_it_tells(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import acknowledgement_receipts as ar
    real = ar._tell

    async def scenario(db, api):
        rid = await new_request(api)

        async def broken(*_args, **_kwargs):
            raise RuntimeError("bell down")
        monkeypatch.setattr(ar, "_tell", broken)
        await offer(api, rid)
        monkeypatch.setattr(ar, "_tell", real)
        for _ in range(3):
            assert (await tell_again(api, rid)).status_code == 200
        assert await db.audit_log.count_documents({"action": "document_request.acknowledgement_retold"}) == 1
    run(scenario)


def test_the_compliance_export_releases_only_what_forms_and_signatures_shows(run, monkeypatch):
    # Item 2: document_requests is fenced (core/report_exports.ALLOWED_FIELDS). Nothing private leaves: not the
    # acknowledgement (who offered, who answered and how, the hashes), not who must sign, not the guardian copies.
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core.document_workflows import PRIVATE_DOCUMENT_FIELDS
    from core import report_exports as rx
    from routes.report_exports import build_router as reports_router

    async def scenario(db, api):
        await db.barns.insert_one({"id": BARN, "name": "Home", "status": "active"})
        rid = await new_request(api)
        await offer(api, rid)
        await decide(api, rid, "refuse", await stored(db))
        await db.document_requests.insert_one({
            "id": "req-sent", "barn_id": BARN, "template_id": "tpl-x", "display_name": "Boarding agreement",
            "document_type": "boarding_agreement", "status": "sent", "minor_status": "minor_13_to_17",
            "required_signer_count": 2, "purpose": "Winter board", "due_at": "2026-12-20",
            "expires_at": "2027-01-01T00:00:00Z", "created_at": "2026-12-01T00:00:00Z",
            "updated_at": "2026-12-02T00:00:00Z", "required_signer_user_ids": ["owner", "dad"],
            "signed_user_ids": ["dad"], "subject_user_id": "owner", "requested_by_user_id": "mgr",
            "guardian_fanout": {"sent": [{"guardian_user_id": "dad"}]}, "docusign_send": {"attempt": "a-1"},
            "signed_copy": {"key": "k"}, "boarding_term": {"months": 6}, "guardian_guard_state_token": "tok",
            "private_memo": "LEAK"})
        admin = {**PEOPLE["mgr"], "role": "admin"}

        async def current():
            return admin
        app = FastAPI()
        app.include_router(reports_router(db=db, get_current_user=current), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as reports:
            r = await reports.post("/api/reports/families/compliance/export", json={"format": "manifest"})
        assert r.status_code == 200, r.text
        section = next(s for s in r.json()["sections"] if s["source_key"] == "document_requests")
        allowed = set(rx.ALLOWED_FIELDS["document_requests"])
        assert set(section["columns"]) <= allowed, sorted(set(section["columns"]) - allowed)
        assert set(section["columns"]) == allowed   # every allowed field is carried by one of these two rows
        # The lead's review of #1962, 2(a): after its id (every source leads with it), what the screens name a request
        # by, in this order, every one a field the fence keeps.
        assert section["columns"] == ["id", "display_name", "document_type", "status", "acknowledgement_state",
                                      "acknowledgement_version", "due_at", "expires_at", "purpose", "minor_status",
                                      "required_signer_count", "created_at", "updated_at", "template_id"]
        # Where it stands in the app, as Forms & Signatures says it (review 2): the state and version, never who or how.
        rows = {row["id"]: row for row in section["rows"]}
        assert (rows[rid]["acknowledgement_state"], rows[rid]["acknowledgement_version"]) == ("refused", 1)
        assert not rows["req-sent"].get("acknowledgement_state")
        text = json.dumps(section)
        for private in PRIVATE_DOCUMENT_FIELDS | {"subject_user_id", "requested_by_user_id", "guardian_guard_state_token"}:
            assert not any(c == private or c.startswith(private + ".") for c in section["columns"]), private
        assert "LEAK" not in text and "Olive Owner" not in text and "tok" not in text
    run(scenario)


def test_a_refusal_keeps_no_reason(run, monkeypatch):
    # Item 2, the refusal reason: FF-30-R002's row asks for distinct receipts, accepted or refused, and names no reason
    # and nobody who reads one, so none is asked for or kept. An older screen that still sends one is not refused.
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        await offer(api, rid)
        r = await decide(api, rid, "refuse", await stored(db), reason="Private reason")
        assert r.status_code == 200, r.text
        receipt = (await db.document_requests.find_one({"id": rid}, {"_id": 0}))["acknowledgement"]["receipt"]
        assert "reason" not in receipt and "reason" not in r.json()["receipt"]
        assert "Private reason" not in json.dumps((await read(api, rid)).json())
    run(scenario)


async def compliance_export(db, who, *, preview=False):
    """The Compliance report family's export, as ``who`` (a role in BARN), through the real reports route."""
    from routes.report_exports import build_router as reports_router
    person = {"id": f"{who}-1", "role": who, "barn_id": BARN, "full_name": who.title(), "email": f"{who}@example.test"}

    async def current():
        return person
    app = FastAPI()
    app.include_router(reports_router(db=db, get_current_user=current), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as reports:
        families = (await reports.get("/api/reports/families")).json()
        # The preview (report_settings) shows what a download would hold, under the same fences.
        exported = await (reports.post("/api/reports/families/compliance/preview", json={}) if preview else
                          reports.post("/api/reports/families/compliance/export", json={"format": "manifest"}))
    compliance = next(f for f in families["items"] if f["key"] == "compliance")
    readable = {src["key"]: src["readable"] for src in compliance["sources"]}
    return readable, exported


def test_an_old_reason_kept_on_a_receipt_is_never_shown(run, monkeypatch):
    # The lead's review of #1962, item 4: a receipt written before the reason was dropped may still carry one. Neither
    # the person's reads, management's reads nor the export show it.
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        await db.barns.insert_one({"id": BARN, "name": "Home", "status": "active"})
        rid = await new_request(api)
        await offer(api, rid)
        assert (await decide(api, rid, "refuse", await stored(db))).status_code == 200
        await db.document_requests.update_one({"id": rid}, {"$set": {"acknowledgement.receipt.reason": "Private reason"}})
        reads = [await read(api, rid), await api.get("/api/owner-portal/documents", headers=as_("owner")),
                 await api.get("/api/document-signatures/requests", headers=as_("mgr")),
                 await api.get(f"/api/document-signatures/requests/{rid}", headers=as_("mgr"))]
        _, exported = await compliance_export(db, "admin")
        for answer in [*reads, exported]:
            assert answer.status_code == 200, answer.text
            assert "Private reason" not in answer.text and '"reason"' not in answer.text, answer.request.url
    run(scenario)


@pytest.mark.parametrize("preview", [False, True], ids=["download", "preview"])
def test_a_trainers_compliance_export_carries_no_document_requests(run, monkeypatch, preview):
    # The lead's review of #1962, 2(b): an export shows a reader no more than their own screens show them. Forms &
    # Signatures lists the barn's requests to its management only, so a trainer's Compliance export (they hold
    # document_forms:read and reporting:read) carries no document_requests: not their purpose, their minor status or
    # where an acknowledgement stands.
    monkeypatch.setenv("COMMS_FEATURES", f"{ON},report_settings" if preview else ON)

    async def scenario(db, api):
        await db.barns.insert_one({"id": BARN, "name": "Home", "status": "active"})
        rid = await new_request(api)
        await offer(api, rid)
        assert (await decide(api, rid, "refuse", await stored(db))).status_code == 200
        await db.document_requests.update_one({"id": rid}, {"$set": {"purpose": "Winter board",
                                                                     "minor_status": "minor_13_to_17"}})
        readable, exported = await compliance_export(db, "trainer", preview=preview)
        assert readable["document_requests"] is False and readable["digital_forms"] is True
        assert exported.status_code == 200, exported.text
        body = exported.json()
        assert "document_requests" in body["skipped_sources"]
        assert not [s for s in body["sections"] if s.get("source_key") == "document_requests"]
        for words in ("Winter board", "minor_13_to_17", "refused", "acknowledgement_state", "Arena rules"):
            assert words not in exported.text, words
        # Management's still carries them.
        readable, exported = await compliance_export(db, "barn_manager", preview=preview)
        assert readable["document_requests"] is True
        assert "Winter board" in exported.text and "refused" in exported.text
    run(scenario)


@pytest.mark.parametrize("unreadable", ["_adult", "_role_here"])
@pytest.mark.parametrize("press", ["first offer", "second offer", "tell them again"])
def test_a_check_that_cant_be_read_is_said_never_a_500(run, monkeypatch, press, unreadable):
    # The lead's review of #1962, item 3: whether they can answer it is read again (age, membership). A read that fails
    # is a worded 503, nothing is written and nobody is told; the press can be tried again.
    monkeypatch.setenv("COMMS_FEATURES", ON)
    import core.acknowledgement_receipts as ar
    from pymongo.errors import PyMongoError

    async def fails(*_a, **_k):
        raise PyMongoError("unreadable")

    async def scenario(db, api):
        rid = await new_request(api)
        if press != "first offer":
            real = ar._tell

            async def missed(*_a, **_k):
                raise RuntimeError("the bell is down")
            monkeypatch.setattr(ar, "_tell", missed)
            assert (await offer(api, rid)).status_code == 200
            monkeypatch.setattr(ar, "_tell", real)
        before = await db.document_requests.find_one({"id": rid}, {"_id": 0})
        monkeypatch.setattr(ar, unreadable, fails)
        r = await (tell_again(api, rid) if press == "tell them again" else offer(api, rid))
        assert r.status_code == 503, r.text
        assert r.json()["detail"]["code"] == "acknowledgement_not_checked"
        assert r.json()["detail"]["message"] == (
            "Whether they can answer it in the app couldn't be checked just now, so they weren't told. Try again."
            if press == "tell them again" else
            "Whether they can answer it in the app couldn't be checked just now. Nothing changed. Try again.")
        assert await db.document_requests.find_one({"id": rid}, {"_id": 0}) == before
        assert await db.notifications.count_documents({}) == 0
        assert await db.audit_log.count_documents({"action": "document_request.acknowledgement_retold"}) == 0
    run(scenario)


@pytest.mark.parametrize("press", ["first offer", "tell them again"])
def test_a_membership_read_that_fails_is_a_503_never_not_a_member(run, monkeypatch, press):
    # Review 10 of the follow-up: someone who belongs to this barn through a facility membership, while that store
    # can't be read, is never taken for someone who left the barn (422): it is the worded 503, and the press can be
    # tried again.
    monkeypatch.setenv("COMMS_FEATURES", ON)
    import core.acknowledgement_receipts as ar
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import ServerSelectionTimeoutError
    real_find = AsyncIOMotorCollection.find

    def find(self, *args, **kwargs):
        if self.name == "account_memberships":
            raise ServerSelectionTimeoutError("the membership store is down")
        return real_find(self, *args, **kwargs)

    async def scenario(db, api):
        await member_elsewhere(db, "bob", home_role="trainer", home_barn="home-barn", role_here="rider")
        rid = await new_request(api, subject="bob")
        if press == "tell them again":
            real_tell = ar._tell

            async def missed(*_a, **_k):
                raise RuntimeError("the bell is down")
            monkeypatch.setattr(ar, "_tell", missed)
            assert (await offer(api, rid)).status_code == 200
            monkeypatch.setattr(ar, "_tell", real_tell)
        before = await db.document_requests.find_one({"id": rid}, {"_id": 0})
        monkeypatch.setattr(AsyncIOMotorCollection, "find", find)
        r = await (tell_again(api, rid) if press == "tell them again" else offer(api, rid))
        monkeypatch.setattr(AsyncIOMotorCollection, "find", real_find)
        assert r.status_code == 503, r.text
        assert r.json()["detail"]["code"] == "acknowledgement_not_checked"
        assert await db.document_requests.find_one({"id": rid}, {"_id": 0}) == before
        assert await db.notifications.count_documents({}) == 0
    run(scenario)


def test_only_a_read_that_failed_is_said_as_not_checked(run, monkeypatch):
    # Review 10 of the follow-up: a fault that isn't a failed read (a bug) is never dressed as "try again".
    monkeypatch.setenv("COMMS_FEATURES", ON)
    import core.acknowledgement_receipts as ar

    async def broken(*_a, **_k):
        raise RuntimeError("a fault, not a read that failed")

    async def scenario(db, api):
        rid = await new_request(api)
        monkeypatch.setattr(ar, "_adult", broken)
        with pytest.raises(RuntimeError):
            await offer(api, rid)
    run(scenario)


def test_a_second_offer_of_one_already_told_is_already_offered_even_when_the_check_cant_be_read(run, monkeypatch):
    # Review 9 of the follow-up: once they were told, a second offer reads nothing about them; it is "already offered"
    # (the screen then reads the list again), never a 503 that no retry can change while the read stays down.
    monkeypatch.setenv("COMMS_FEATURES", ON)
    import core.acknowledgement_receipts as ar
    from pymongo.errors import PyMongoError

    async def fails(*_a, **_k):
        raise PyMongoError("unreadable")

    async def scenario(db, api):
        rid = await new_request(api)
        assert (await offer(api, rid)).status_code == 200
        monkeypatch.setattr(ar, "_adult", fails)
        r = await offer(api, rid)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "acknowledgement_already_offered"
    run(scenario)


def test_a_manager_of_another_barn_cant_offer_it(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    monkeypatch.setitem(PEOPLE, "far", {"id": "far", "role": "barn_manager", "barn_id": "far-barn",
                                        "full_name": "Far Manager", "email": "far@example.test"})

    async def scenario(db, api):
        rid = await new_request(api)
        r = await offer(api, rid, who="far")
        assert r.status_code == 404, r.text
        assert "acknowledgement" not in await db.document_requests.find_one({"id": rid}, {"_id": 0})
        assert (await tell_again(api, rid, who="far")).status_code == 404
    run(scenario)


def test_naming_a_barn_the_person_doesnt_belong_to_reads_and_decides_nothing(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", f"{ON},owner_document_contexts")

    async def scenario(db, api):
        rid = await new_request(api)
        await offer(api, rid)
        await db.document_requests.update_one({"id": rid}, {"$set": {"barn_id": "stranger"}})
        version = await stored(db)
        path = f"/api/owner-portal/documents/{rid}/acknowledgement?barn_id=stranger"
        assert (await api.get(path, headers=as_("owner"))).status_code == 404
        r = await api.post(path, headers=as_("owner"),
                           json={"decision": "accept", "version_id": version["id"], "sha256": version["sha256"]})
        assert r.status_code == 404, r.text
        assert "receipt" not in (await db.document_requests.find_one({"id": rid}, {"_id": 0}))["acknowledgement"]
    run(scenario)


def test_accept_and_refuse_sent_together_only_one_lands(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        await offer(api, rid)
        version = await stored(db)
        answers = await asyncio.gather(decide(api, rid, "accept", version), decide(api, rid, "refuse", version))
        assert sorted(a.status_code for a in answers) == [200, 409], [a.text for a in answers]
        [landed] = [a for a in answers if a.status_code == 200]
        [lost] = [a for a in answers if a.status_code == 409]
        assert lost.json()["detail"]["code"] == "acknowledgement_already_decided"
        row = await db.document_requests.find_one({"id": rid}, {"_id": 0})
        assert row["acknowledgement"]["receipt"]["decision"] == landed.json()["receipt"]["decision"]
        assert row["local_status"] == landed.json()["status"]
    run(scenario)


def test_rows_offered_with_the_switch_on_read_as_before_once_it_is_off(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        await offer(api, rid)
        await decide(api, rid, "refuse", await stored(db))
        monkeypatch.delenv("COMMS_FEATURES")
        assert (await read(api, rid)).status_code == 404
        assert (await tell_again(api, rid)).status_code == 404
        listed = (await api.get("/api/owner-portal/documents", headers=as_("owner"))).json()["documents"]
        assert all("acknowledgement" not in d for d in listed)
        managed = (await api.get("/api/document-signatures/requests", headers=as_("mgr"))).json()
        assert managed["acknowledgement_receipts_enabled"] is False
        assert all("acknowledgement" not in r for r in managed["requests"])
        one = (await api.get(f"/api/document-signatures/requests/{rid}", headers=as_("mgr"))).json()
        assert "acknowledgement" not in one
    run(scenario)


def test_switched_off_the_compliance_export_carries_no_acknowledgement_columns(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from routes.report_exports import build_router as reports_router

    async def scenario(db, api):
        await db.barns.insert_one({"id": BARN, "name": "Home", "status": "active"})
        rid = await new_request(api)
        await offer(api, rid)
        monkeypatch.delenv("COMMS_FEATURES")
        admin = {**PEOPLE["mgr"], "role": "admin"}

        async def current():
            return admin
        app = FastAPI()
        app.include_router(reports_router(db=db, get_current_user=current), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as reports:
            r = await reports.post("/api/reports/families/compliance/export", json={"format": "manifest"})
        section = next(s for s in r.json()["sections"] if s["source_key"] == "document_requests")
        assert not any(c.startswith("acknowledgement") for c in section["columns"]), section["columns"]
    run(scenario)


# --- review 3 of the follow-up -------------------------------------------------------------------------------------------

def test_the_acknowledgement_columns_are_offered_to_report_settings_only_while_the_switch_is_on(monkeypatch):
    from core import report_settings as rs
    monkeypatch.setenv("AI_FEATURES", "agreement_explanation")
    monkeypatch.setenv("COMMS_FEATURES", ON)
    assert {"acknowledgement_state", "acknowledgement_version"} <= set(rs.permitted_columns("document_requests", ()))
    monkeypatch.delenv("COMMS_FEATURES")
    off = set(rs.permitted_columns("document_requests", ()))
    assert not {"acknowledgement_state", "acknowledgement_version"} & off and {"status", "display_name"} <= off


def test_a_filter_on_the_acknowledgement_state_finds_the_rows_that_carry_it(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from routes.report_exports import build_router as reports_router

    async def scenario(db, api):
        await db.barns.insert_one({"id": BARN, "name": "Home", "status": "active"})
        refused, offered_only = await new_request(api), await new_request(api)
        await offer(api, refused)
        await offer(api, offered_only)
        await decide(api, refused, "refuse", await stored(db))
        admin = {**PEOPLE["mgr"], "role": "admin"}

        async def current():
            return admin
        app = FastAPI()
        app.include_router(reports_router(db=db, get_current_user=current), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as reports:
            r = await reports.post("/api/reports/families/compliance/export",
                                   json={"format": "manifest", "filters": {"acknowledgement_state": "refused"}})
        assert r.status_code == 200, r.text
        section = next(s for s in r.json()["sections"] if s["source_key"] == "document_requests")
        assert [row["id"] for row in section["rows"]] == [refused]
    run(scenario)


@pytest.mark.parametrize("change, words", [("now_a_minor", "can't be told about it in the app"),
                                           ("left_the_barn", "can't be told about it in the app")])
def test_telling_again_someone_who_can_no_longer_answer_says_they_cant_be_told(run, monkeypatch, change, words):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import acknowledgement_receipts as ar
    real = ar._tell

    async def broken(*_args, **_kwargs):
        raise RuntimeError("bell down")

    async def scenario(db, api):
        rid = await new_request(api)
        monkeypatch.setattr(ar, "_tell", broken)
        await offer(api, rid)
        monkeypatch.setattr(ar, "_tell", real)
        if change == "now_a_minor":
            await db.users.update_one({"id": "owner"}, {"$set": {"minor_status": "minor_13_to_17", "birthdate": "2012-01-01"}})
        else:
            await db.account_memberships.delete_many({"user_id": "owner"})
            await db.users.update_one({"id": "owner"}, {"$set": {"barn_id": "elsewhere"}})
        r = await tell_again(api, rid)
        assert r.status_code == 422 and words in r.json()["detail"]["message"], r.text
        assert "offered" not in r.json()["detail"]["message"]
    run(scenario)


def test_two_presses_at_once_audit_one_telling(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import acknowledgement_receipts as ar
    real = ar._tell

    async def scenario(db, api):
        rid = await new_request(api)

        async def broken(*_args, **_kwargs):
            raise RuntimeError("bell down")
        monkeypatch.setattr(ar, "_tell", broken)
        await offer(api, rid)
        monkeypatch.setattr(ar, "_tell", real)
        answers = await asyncio.gather(tell_again(api, rid), tell_again(api, rid), tell_again(api, rid))
        assert [a.status_code for a in answers] == [200, 200, 200]
        assert await db.notifications.count_documents({"event_id": rid}) == 1
        assert await db.audit_log.count_documents({"action": "document_request.acknowledgement_retold"}) == 1
    run(scenario)


def test_a_notice_written_but_not_recorded_as_told_is_audited_once_when_it_is_recorded(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import acknowledgement_receipts as ar
    real = ar._mark_told

    async def scenario(db, api):
        rid = await new_request(api)

        async def lost(*_args, **_kwargs):
            return False   # the notice is written, but its "told" isn't recorded
        monkeypatch.setattr(ar, "_mark_told", lost)
        await offer(api, rid)
        assert (await managed_row(api, rid))["acknowledgement"]["told"] is False
        monkeypatch.setattr(ar, "_mark_told", real)
        for _ in range(2):
            assert (await tell_again(api, rid)).status_code == 200
        assert await db.notifications.count_documents({"event_id": rid}) == 1
        assert await db.audit_log.count_documents({"action": "document_request.acknowledgement_retold"}) == 1
    run(scenario)


# --- review 4 of the follow-up -------------------------------------------------------------------------------------------

def test_telling_again_someone_already_told_changes_nothing_even_if_they_can_no_longer_answer(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def scenario(db, api):
        rid = await new_request(api)
        await offer(api, rid)   # told
        await db.users.update_one({"id": "owner"}, {"$set": {"minor_status": "minor_13_to_17", "birthdate": "2012-01-01"}})
        r = await tell_again(api, rid)
        assert r.status_code == 200, r.text
        assert r.json()["acknowledgement"] == {"state": "offered", "version": 1, "told": True}
        assert await db.notifications.count_documents({"event_id": rid}) == 1
        assert await db.audit_log.count_documents({"action": "document_request.acknowledgement_retold"}) == 0
    run(scenario)


def test_a_told_that_cant_be_recorded_is_never_counted_as_recorded():
    from core import acknowledgement_receipts as ar

    class Broken:
        async def update_one(self, *_args, **_kwargs):
            raise RuntimeError("write lost")
    assert asyncio.run(ar._mark_told({"document_requests": Broken()}, "document_requests",
                                     {"id": "r", "barn_id": BARN})) is False


def test_a_second_offer_that_tells_them_is_audited_as_telling_them(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import acknowledgement_receipts as ar
    real = ar._tell

    async def scenario(db, api):
        rid = await new_request(api)
        template = await db.document_templates.find_one({"id": "tpl-ack"}, {"_id": 0})
        await texts.add_version(db, template=template, text=NEWER, created_by="mgr", expected_latest_version=1)

        async def broken(*_args, **_kwargs):
            raise RuntimeError("bell down")
        monkeypatch.setattr(ar, "_tell", broken)
        await offer(api, rid)
        monkeypatch.setattr(ar, "_tell", real)
        first = await offer(api, rid)
        # Only the code and the words ever reach the screen, never whether this press told them (review 5).
        assert (first.status_code, first.json()["detail"]) == (409, {
            "code": "acknowledgement_already_offered", "message": "This acknowledgement has already been offered."})
        assert (await offer(api, rid)).status_code == 409
        assert await db.audit_log.count_documents({"action": "document_request.acknowledgement_retold"}) == 1
        logged = await db.audit_log.find_one({"action": "document_request.acknowledgement_retold"}, {"_id": 0})
        assert logged["metadata"]["version"] == 2   # the version offered, as the retell route records it
        assert (await tell_again(api, rid)).status_code == 200
        assert await db.audit_log.count_documents({"action": "document_request.acknowledgement_retold"}) == 1
    run(scenario)


def test_a_second_offer_racing_the_first_records_the_version_it_finds(run, monkeypatch):
    # Review 6: an offer whose own read came before another offer was written still audits the version offered.
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import acknowledgement_receipts as ar
    real_tell = ar._tell

    async def scenario(db, api):
        rid = await new_request(api)

        async def broken(*_args, **_kwargs):
            raise RuntimeError("bell down")
        monkeypatch.setattr(ar, "_tell", broken)
        await offer(api, rid)
        monkeypatch.setattr(ar, "_tell", real_tell)
        stale = {k: v for k, v in (await db.document_requests.find_one({"id": rid}, {"_id": 0})).items()
                 if k != "acknowledgement"}   # the read a press made before the first offer was written
        with pytest.raises(ar.Refused) as refused:
            await ar.offer(db, collection="document_requests", request=stale, user=PEOPLE["mgr"],
                           reader_roles={"horse_owner", "parent", "rider"})
        assert refused.value.code == "acknowledgement_already_offered"
        assert (refused.value.told_now, refused.value.offered_version) == (True, 1)
        assert refused.value.detail() == {"code": "acknowledgement_already_offered",
                                          "message": "This acknowledgement has already been offered."}
    run(scenario)


def test_a_racing_second_offer_audits_the_version_and_state_through_the_route(run, monkeypatch):
    # Review 7: through the route, a press whose read came before the first offer was written still audits the version
    # offered and the request as sent.
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import acknowledgement_receipts as ar
    import routes.document_signatures as ds
    real_tell, real_load = ar._tell, ds._load_request_or_404

    async def scenario(db, api):
        rid = await new_request(api)
        template = await db.document_templates.find_one({"id": "tpl-ack"}, {"_id": 0})
        await texts.add_version(db, template=template, text=NEWER, created_by="mgr", expected_latest_version=1)
        stale = await db.document_requests.find_one({"id": rid}, {"_id": 0})   # read before the first offer

        async def broken(*_args, **_kwargs):
            raise RuntimeError("bell down")
        monkeypatch.setattr(ar, "_tell", broken)
        await offer(api, rid)
        monkeypatch.setattr(ar, "_tell", real_tell)

        async def stale_load(*_args, **_kwargs):
            return dict(stale)
        monkeypatch.setattr(ds, "_load_request_or_404", stale_load)
        r = await offer(api, rid)
        monkeypatch.setattr(ds, "_load_request_or_404", real_load)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "acknowledgement_already_offered", r.text
        logged = await db.audit_log.find_one({"action": "document_request.acknowledgement_retold"}, {"_id": 0})
        assert logged["metadata"]["version"] == 2
        assert logged["metadata"]["status"] == "sent" and logged["metadata"]["local_status"] == "sent"
    run(scenario)


# --- CodeRabbit on #1962 -------------------------------------------------------------------------------------------------

def test_telling_again_whose_told_cant_be_recorded_says_so_and_a_retry_records_it(run, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    from core import acknowledgement_receipts as ar
    real_tell, real_mark = ar._tell, ar._mark_told

    async def scenario(db, api):
        rid = await new_request(api)

        async def broken(*_args, **_kwargs):
            raise RuntimeError("bell down")
        monkeypatch.setattr(ar, "_tell", broken)
        await offer(api, rid)
        monkeypatch.setattr(ar, "_tell", real_tell)

        async def lost(*_args, **_kwargs):
            return False   # the notice is written; recording "told" fails
        monkeypatch.setattr(ar, "_mark_told", lost)
        r = await tell_again(api, rid)
        assert r.status_code == 503 and r.json()["detail"]["code"] == "acknowledgement_told_not_recorded", r.text
        assert (await managed_row(api, rid))["acknowledgement"]["told"] is False
        monkeypatch.setattr(ar, "_mark_told", real_mark)
        again = await tell_again(api, rid)
        assert again.status_code == 200 and again.json()["acknowledgement"]["told"] is True
        assert await db.notifications.count_documents({"event_id": rid}) == 1
        assert await db.audit_log.count_documents({"action": "document_request.acknowledgement_retold"}) == 1
    run(scenario)


def test_the_decision_audit_carries_the_role_that_admitted_it_with_no_second_read(run, monkeypatch):
    # CodeRabbit on #1962: the role is the one the admission read found; no later read (which could fail) is made.
    monkeypatch.setenv("COMMS_FEATURES", f"{ON},owner_document_contexts")
    from core import owner_document_contexts as odc
    reads = []
    real_entries = odc._other_entries

    async def counted(*args, **kwargs):
        reads.append(1)
        return await real_entries(*args, **kwargs)

    async def scenario(db, api):
        await rider_from_elsewhere(db, monkeypatch)   # horse owner at home, rider here
        rid = await new_request(api, subject="bob")
        await offer(api, rid)
        version = await stored(db)
        monkeypatch.setattr(odc, "_other_entries", counted)
        r = await api.post(here(f"/api/owner-portal/documents/{rid}/acknowledgement"), headers=as_("bob"),
                           json={"decision": "accept", "version_id": version["id"], "sha256": version["sha256"]})
        assert r.status_code == 200, r.text
        logged = await db.audit_log.find_one({"action": "document_request.acknowledgement_decided"}, {"_id": 0})
        assert (logged["barn_id"], logged["actor_role"]) == (BARN, "rider")
        assert len(reads) == 1   # the admission's own read, nothing after it
    run(scenario)
