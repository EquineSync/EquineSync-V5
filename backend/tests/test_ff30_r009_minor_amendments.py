"""FF-30-R009 PR C2b (COMMS_FEATURES=agreement_amendments): a minor's agreement is amended through its verified
guardians (the lead's option A, #1701 comment 7724088463).

A minor's agreement went to every verified guardian, one copy each, and the first counted signature completed it
(core/guardian_envelopes.py). Its amendment is decided the same way: every guardian send would use today, each
passing the guardian guard alone, never the minor; the first decision counts, either way. The checks run when the
change is proposed and again before a decision is saved, so nothing is offered that can't become a draft. The signed
text, the signing date and the consent are read from the counted copy.

Real Mongo; DocuSign HTTP is faked (see test_docusign_sending.py)."""
import asyncio
import uuid
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI

from core import agreement_texts as texts
from core import docusign_envelopes as envelopes
from core import guardian_envelopes as fanout
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from core.mongo import mongo_client_kwargs
from test_docusign_sending import AGREEMENT, BARN, MANAGER, ds, minor_setup, request_row, user  # noqa: F401

ON = "docusign_send,agreement_amendments"
NEWER = "Boarding agreement\n1. Board is due on the 5th.\n2. Turnout as posted.\n"
EFFECTS = "Board moves from the 1st to the 5th of each month. Nothing else changes."
LATER = (date.today() + timedelta(days=10)).isoformat()
MOM_SIGNED_AT = "2026-11-02T10:00:00+00:00"   # when mom's copy completed: the agreement's signing day
SIGNER = "/api/owner-portal/documents/req-1/amendment"
STAFF = "/api/document-signatures/requests/req-1/amendments"
AMENDMENTS = "agreement_amendments"
STAFF_ONLY = "guardian_staff_attention"   # core/guardian_envelopes.STAFF_FLAG: for staff only, never a guardian's own page


@pytest.fixture
def minor(mongo_url, _require_mongo, ds, monkeypatch):  # noqa: F811
    """Runs ``scenario(db, as_)`` with req-1 a minor's agreement (student sp-teen, guardians mom and dad, both
    verified) sent to both guardians, mom's copy signed and counted, and version 2 of its text stored. ``as_(uid)`` is
    an HTTP client acting as that person, over the sending, documents and amendment routes."""
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setenv("COMMS_FEATURES", ON)
    voided, reasons = [], {}
    monkeypatch.setattr(envelopes, "void_envelope", lambda env, envelope_id, *, reason, timeout=15: voided.append(
        envelope_id) or reasons.__setitem__(envelope_id, reason) or "voided")

    def run(scenario, *, counted=True):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_minor_amendments_test_" + uuid.uuid4().hex]
            texts._indexed.discard(db.name)
            clients = []

            async def as_(uid):
                from routes.agreement_amendments import build_router as amendments
                from routes.document_signatures import build_router as documents
                from routes.docusign_sending import build_router as sending
                person = await db.users.find_one({"id": uid}, {"_id": 0})
                app = FastAPI()
                for build in (sending, amendments):
                    app.include_router(build(db=db, get_current_user=lambda: person), prefix="/api")
                app.include_router(documents(get_current_user=lambda: person, db=db, include_webhook=False), prefix="/api")
                api = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
                clients.append(api)
                return api
            try:
                await texts.ensure_indexes(db)
                await db.users.insert_many([dict(MANAGER, account_status="active"), user("mom"), user("dad"),
                                            user("teen", role="rider"), user("aunt"), user("other"),
                                            user("mgr2", role="barn_manager", full_name="Max Manager")])
                await db.document_templates.insert_one({"id": "tpl-1", "barn_id": BARN, "version": 1, "status": "active",
                                                        "document_type": "boarding_facility_services_agreement",
                                                        "display_name": "Boarding agreement", "provider_template_id": None})
                template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
                await texts.add_version(db, template=template, text=AGREEMENT, created_by="mgr", expected_latest_version=0)
                await minor_setup(db)
                sent = await (await as_("mgr")).post("/api/document-signatures/requests/req-1/docusign-send", json={})
                assert sent.status_code == 200, sent.text
                if counted:
                    await sign_copy(db, "req-1", "mom", MOM_SIGNED_AT)
                    parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
                    assert parent["guardian_consent"]["row_id"] == fanout.child_id("req-1", "mom")
                await texts.add_version(db, template=template, text=NEWER, created_by="mgr", expected_latest_version=1)
                await scenario(db, as_)
            finally:
                for api in clients:
                    await api.aclose()
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    run.voided, run.void_reasons = voided, reasons   # the reason DocuSign would show, by envelope
    return run


async def sign_copy(db, parent_id, guardian, at):
    """A guardian's copy completes at ``at`` and is settled, as the webhook does (core/guardian_envelopes.settle)."""
    copy_id = fanout.child_id(parent_id, guardian)
    await db[REQUESTS].update_one({"id": copy_id}, {"$set": {
        "status": "completed", "local_status": "completed", "provider_status": "completed",
        "provider_status_changed_at": at, "provider_event_at": at}})
    copy = await db[REQUESTS].find_one({"id": copy_id}, {"_id": 0})
    await fanout.settle(db, collection=REQUESTS, child=copy)


async def newer(db):
    return await db[texts.COLLECTION].find_one({"template_id": "tpl-1", "version": 2}, {"_id": 0})


async def propose(as_, db, who="mgr", **over):
    v2 = await newer(db)
    body = {"text_version_id": v2["id"], "text_sha256": v2["sha256"], "effective_from": LATER, "effects": EFFECTS, **over}
    return await (await as_(who)).post(STAFF, json=body)


async def decide(as_, who, accept=True, number=2):
    api = await as_(who)
    shown = await api.get(SIGNER)
    assert shown.status_code == 200, shown.text
    return await api.post(f"{SIGNER}/{number}/decision", json={"accept": accept, "terms_hash": shown.json()["terms_hash"]})


async def snapshot(db):
    """Everything a refused decision must leave as it was."""
    return (await db[AMENDMENTS].find({}, {"_id": 0}).to_list(None),
            await db[REQUESTS].find({}, {"_id": 0}).sort("id", 1).to_list(None))


async def link(db, gid, *, consent=True):
    """A guardian linked to the student since the agreement was sent, with the guard's consent or without."""
    await db.guardian_links.insert_one({"id": f"gl-{gid}", "barn_id": BARN, "student_profile_id": "sp-teen",
                                        "guardian_user_id": gid, "status": "active", "version": 1,
                                        "authority_scopes": ["DOCUMENT_SIGNATURE"]})
    if consent:
        await db.guardian_workflow_consents.insert_one({
            "id": f"c-{gid}", "barn_id": BARN, "student_profile_id": "sp-teen", "guardian_user_id": gid,
            "workflow": "document_signature", "scope_reference": "document_template:tpl-1:v1",
            "policy_version": "boarding_facility_services_agreement-v1", "status": "granted", "version": 1})


async def revoke(db, gid):
    await db.guardian_links.update_one({"guardian_user_id": gid}, {"$set": {"status": "revoked"}})


# ------------------------------------------------------------------ who decides

def test_a_minors_agreement_is_decided_by_its_verified_guardians_never_the_minor(minor):
    async def scenario(db, as_):
        r = await propose(as_, db)
        assert r.status_code == 200, r.text
        assert (await (await as_("teen")).get(SIGNER)).status_code == 404
        for guardian in ("mom", "dad"):
            shown = await (await as_(guardian)).get(SIGNER)
            assert shown.status_code == 200, shown.text
            assert shown.json()["before"]["text"] == AGREEMENT and shown.json()["after"]["text"] == NEWER
        approved = await decide(as_, "dad")
        assert approved.status_code == 200, approved.text
        record = await db[AMENDMENTS].find_one({}, {"_id": 0})
        assert [v["status"] for v in record["versions"]] == ["accepted", "accepted"]
        assert record["versions"][1]["decided_by"] == "dad"
        # The first decision counts: nothing waits for mom now, and her late decision changes nothing.
        assert (await (await as_("mom")).get(SIGNER)).status_code == 404
        before = await snapshot(db)
        late = await (await as_("mom")).post(f"{SIGNER}/2/decision",
                                             json={"accept": False, "terms_hash": record["versions"][1]["terms_hash"]})
        assert late.status_code in (404, 409) and await snapshot(db) == before
        assert await db[REQUESTS].count_documents({"amends_request_id": "req-1"}) == 1
    minor(scenario)


def test_a_guardians_decline_ends_the_proposal_and_the_barn_may_propose_again(minor):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        declined = await decide(as_, "mom", accept=False)
        assert declined.status_code == 200, declined.text
        assert (await (await as_("dad")).get(SIGNER)).status_code == 404
        assert (await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0}))["local_status"] == "completed"
        assert await db[REQUESTS].count_documents({"amends_request_id": "req-1"}) == 0
        again = await propose(as_, db)
        assert again.status_code == 200, again.text
    minor(scenario)


def test_who_decides_is_worked_out_again_when_they_decide(minor):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        shown = (await (await as_("dad")).get(SIGNER)).json()
        # Dad loses standing: his decision is refused as if nothing waited for him, and nothing is written.
        await revoke(db, "dad")
        before = await snapshot(db)
        r = await (await as_("dad")).post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": shown["terms_hash"]})
        assert r.status_code == 404 and await snapshot(db) == before
        assert (await (await as_("dad")).get(SIGNER)).status_code == 404
        # The aunt is verified since the proposal: she may decide, and hers counts.
        await link(db, "aunt")
        approved = await decide(as_, "aunt")
        assert approved.status_code == 200, approved.text
        record = await db[AMENDMENTS].find_one({}, {"_id": 0})
        assert record["versions"][1]["decided_by"] == "aunt"
    minor(scenario)


def test_a_guardian_the_guard_refuses_neither_decides_nor_is_told(minor):
    async def scenario(db, as_):
        await link(db, "aunt", consent=False)   # linked, but the guard wants her consent
        assert (await propose(as_, db)).status_code == 200
        assert (await (await as_("aunt")).get(SIGNER)).status_code == 404
        told = sorted(n["user_id"] for n in await db.notifications.find(
            {"event_type": "document_request.amendment_proposed"}, {"_id": 0}).to_list(None))
        assert told == ["dad", "mom"]
    minor(scenario)


def test_a_manager_who_is_one_of_the_deciders_cant_propose_the_change(minor):
    async def scenario(db, as_):
        await link(db, "mgr2")
        r = await propose(as_, db, who="mgr2")
        assert r.status_code == 409 and "guardian" in r.text, r.text
        assert await db[AMENDMENTS].count_documents({}) == 0
        assert (await propose(as_, db)).status_code == 200   # another manager may
    minor(scenario)


def test_a_guardian_whose_role_in_this_barn_is_staff_decides_as_the_students_parent(minor):
    # The owner's answer to Q2 on #1701 (7804555541): "Guardians and parents should be one in the same and refer to the
    # same type of account". A verified guardian decides as the student's parent whatever else their role here (a
    # manager here): told, finding the change on My Documents through the notice's link, and deciding it.
    async def scenario(db, as_):
        await link(db, "mgr2")
        assert (await propose(as_, db)).status_code == 200
        told = sorted(n["user_id"] for n in await db.notifications.find(
            {"event_type": "document_request.amendment_proposed"}, {"_id": 0}).to_list(None))
        assert told == ["dad", "mgr2", "mom"]
        mgr2 = await as_("mgr2")
        listed = await mgr2.get("/api/owner-portal/documents?document=req-1")
        assert listed.status_code == 200, listed.text
        rows = [d for d in listed.json()["documents"] if d["id"] == "req-1"]
        assert len(rows) == 1 and rows[0]["amendment_waiting"] == {"number": 2}, listed.text
        assert (await mgr2.get(SIGNER)).status_code == 200
        decided = await decide(as_, "mgr2")
        assert decided.status_code == 200, decided.text
    minor(scenario)


def test_my_documents_opens_for_a_staff_account_only_on_a_change_waiting_for_them_as_a_guardian(minor, monkeypatch):
    # Q2: a staff account reaches My Documents only for that; a manager who is nobody's guardian finds nothing there,
    # and with the switch off My Documents stays the owner's, parent's and rider's alone, as before.
    async def scenario(db, as_):
        mgr = await as_("mgr")
        await link(db, "mgr2")
        assert (await propose(as_, db)).status_code == 200
        for path in ("/api/owner-portal/documents", "/api/owner-portal/documents?document=req-1"):
            r = await mgr.get(path)
            assert r.status_code == 200 and r.json()["documents"] == [], r.text
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        for who in ("mgr", "mgr2"):
            assert (await (await as_(who)).get("/api/owner-portal/documents")).status_code == 403
    minor(scenario)


def test_with_no_verified_guardian_no_change_is_proposed(minor):
    async def scenario(db, as_):
        await revoke(db, "mom")
        await revoke(db, "dad")
        r = await propose(as_, db)
        assert r.status_code == 422 and "passes the guardian check" in r.text, r.text
        assert "My Documents" not in r.text   # Q2: every verified guardian decides, whatever their role here
        assert await db[AMENDMENTS].count_documents({}) == 0 and await db.notifications.count_documents(
            {"event_type": "document_request.amendment_proposed"}) == 0
    minor(scenario)


# ------------------------------------------------------------------ checked at propose and at decide

def test_a_student_who_reads_as_an_adult_today_is_refused_at_propose(minor):
    async def scenario(db, as_):
        await db.student_profiles.update_one({"id": "sp-teen"}, {"$set": {"minor_status": "adult"}})
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"minor_status": "adult"}})
        r = await propose(as_, db)
        assert r.status_code == 422 and "now reads as an adult" in r.text and "new agreement" in r.text, r.text
        assert await db[AMENDMENTS].count_documents({}) == 0
    minor(scenario)


def test_a_student_who_reads_as_an_adult_by_the_decision_is_refused_with_nothing_written(minor):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        shown = (await (await as_("mom")).get(SIGNER)).json()
        await db.student_profiles.update_one({"id": "sp-teen"}, {"$set": {"minor_status": "adult"}})
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"minor_status": "adult"}})
        before = await snapshot(db)
        r = await (await as_("mom")).post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": shown["terms_hash"]})
        assert r.status_code == 409 and "fresh agreement" in r.text, r.text
        assert await snapshot(db) == before
    minor(scenario)


def test_a_missing_student_profile_or_unknown_age_is_refused_as_request_create_refuses_it(minor):
    async def scenario(db, as_):
        profile = await db.student_profiles.find_one({"id": "sp-teen"}, {"_id": 0})
        await db.student_profiles.delete_one({"id": "sp-teen"})
        r = await propose(as_, db)
        assert r.status_code == 404 and "Student profile not found" in r.text, r.text
        # No profile named, and the subject account reads as a minor: the profile is needed to check each guardian.
        await db.student_profiles.insert_one(profile)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"subject_student_profile_id": None,
                                                                 "subject_user_id": "teen"}})
        r = await propose(as_, db)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "student_profile_required", r.text
        # Neither: no age on file, so they are a possible minor, and recording it is the fix.
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"subject_user_id": None}})
        r = await propose(as_, db)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "subject_age_unknown", r.text
        assert await db[AMENDMENTS].count_documents({}) == 0
    minor(scenario)


def test_the_guard_is_checked_again_before_an_approval_is_saved(minor):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        shown = (await (await as_("mom")).get(SIGNER)).json()
        await db.guardian_workflow_consents.delete_many({})   # nobody passes the guard now
        before = await snapshot(db)
        r = await (await as_("mom")).post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": shown["terms_hash"]})
        assert r.status_code == 404 and await snapshot(db) == before
    minor(scenario)


# ------------------------------------------------------------------ the draft

def test_the_approved_draft_takes_the_guard_scope_and_policy_of_the_templates_current_version(minor):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        # The template moves on, and both guardians consent for its new version as well (who decides is still read
        # against the agreement they signed).
        await db.document_templates.update_one({"id": "tpl-1"}, {"$set": {"version": 2}})
        for consent in await db.guardian_workflow_consents.find({}, {"_id": 0}).to_list(None):
            await db.guardian_workflow_consents.insert_one({
                **consent, "id": consent["id"] + "-v2", "scope_reference": "document_template:tpl-1:v2",
                "policy_version": "boarding_facility_services_agreement-v2"})
        approved = await decide(as_, "mom")
        assert approved.status_code == 200, approved.text
        draft = await db[REQUESTS].find_one({"id": approved.json()["new_request_id"]}, {"_id": 0})
        assert draft["guardian_guard_scope_reference"] == "document_template:tpl-1:v2"
        assert draft["guardian_guard_policy_version"] == "boarding_facility_services_agreement-v2"
        assert draft["guardian_guard_state_token"] is None
        assert draft["subject_student_profile_id"] == "sp-teen" and "guardian" in draft["signer_roles"]
    minor(scenario)


# ------------------------------------------------------------------ the four misreadings

def test_the_signed_text_is_read_from_the_counted_copy(minor):
    async def scenario(db, as_):
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert not (parent.get("docusign_send") or {}).get("sent")   # the request itself never carried an envelope
        r = await propose(as_, db)
        assert r.status_code == 200, r.text
        shown = (await (await as_("mom")).get(SIGNER)).json()
        assert shown["before"]["version"] == 1 and shown["before"]["text"] == AGREEMENT
        staff = (await (await as_("mgr")).get(STAFF)).json()
        assert staff["signed_text_version"] == 1
    minor(scenario)


def test_the_signing_day_is_the_counted_copys_completion(minor):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        record = await db[AMENDMENTS].find_one({}, {"_id": 0})
        assert record["versions"][0]["effective_from"] == MOM_SIGNED_AT[:10]
        approved = await decide(as_, "mom")
        draft = await db[REQUESTS].find_one({"id": approved.json()["new_request_id"]}, {"_id": 0})
        assert draft["amendment"]["amends"]["signed_on"] == MOM_SIGNED_AT[:10]
    minor(scenario)


def test_an_amendments_signing_day_is_its_own_counted_copys_completion(minor):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        assert (await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                                json={})).status_code == 200
        later = (date.fromisoformat(LATER) + timedelta(days=3)).isoformat() + "T09:00:00+00:00"
        await sign_copy(db, new_id, "dad", later)
        staff = (await (await as_("mgr")).get(STAFF)).json()
        assert staff["versions"][1]["effective_from_actual"] == later[:10]
    minor(scenario)


def test_a_minors_agreement_completed_before_its_consent_counts_is_not_amended(minor):
    async def scenario(db, as_):
        await db[REQUESTS].update_one({"id": "req-1"}, {"$unset": {"guardian_consent": ""}})
        r = await propose(as_, db)
        assert r.status_code == 409 and "hasn't been counted yet" in r.text, r.text
        assert await db[AMENDMENTS].count_documents({}) == 0
    minor(scenario)


def test_an_amendment_completed_before_its_consent_counts_doesnt_govern(minor):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        # With signed copies on, a request reads completed before its consent is recorded.
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "completed", "local_status": "completed"}})
        staff = (await (await as_("mgr")).get(STAFF)).json()
        assert staff["versions"][1]["effective_from_actual"] is None
        # still waiting to be signed, so no new proposal either
        assert (await propose(as_, db)).status_code == 409
    minor(scenario)


def test_a_draft_with_a_guardians_copy_sent_or_maybe_sent_isnt_voided_here(minor):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        assert (await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                                json={})).status_code == 200
        # fan_out leaves the request a draft until its loop ends: a copy already has its envelope.
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "draft", "local_status": "draft"}})
        void = f"{STAFF}/2/void-draft"
        r = await (await as_("mgr")).post(void)
        assert r.status_code == 409, r.text
        # A copy whose send may have reached DocuSign holds it too.
        await db[REQUESTS].update_many({fanout.PARENT_FIELD: new_id}, {"$set": {
            "provider_envelope_id": None, "docusign_send.uncertain": [{"attempt_id": "a-1"}]}})
        r = await (await as_("mgr")).post(void)
        assert r.status_code == 409, r.text
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "draft"
    minor(scenario)


def test_a_draft_whose_copies_all_ended_with_none_counted_is_ended_by_staff(minor):
    # Q3 on #1701 (7763191191): every copy ended and none counts (guardian_attention), so nothing is left to void at
    # DocuSign and the draft would never lapse on its own. Staff end it; its approval lapses and the barn may propose
    # again.
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        assert (await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                                json={})).status_code == 200
        await revoke(db, "mom")   # mom signs her copy, but she is no longer a verified guardian: it doesn't count
        await sign_copy(db, new_id, "mom", "2026-12-16T09:00:00+00:00")
        dad_copy = fanout.child_id(new_id, "dad")
        await db[REQUESTS].update_one({"id": dad_copy}, {"$set": {"status": "declined", "local_status": "declined"}})
        await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": dad_copy}, {"_id": 0}))
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft.get("guardian_attention") and not draft.get("guardian_consent"), draft
        r = await (await as_("mgr")).post(f"{STAFF}/2/void-draft")
        assert r.status_code == 200, r.text
        assert [v["status"] for v in r.json()["versions"]] == ["accepted", "lapsed"]
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "voided"
        audit = await db.audit_log.find_one({"action": "agreement_amendment.draft_voided"}, {"_id": 0})
        assert audit["metadata"]["docusign"] == "copies_ended"
        assert (await propose(as_, db)).status_code == 200   # dad still decides
    minor(scenario)


def test_a_draft_left_completed_by_a_signed_copy_that_failed_its_check_is_ended_by_staff(minor, monkeypatch):
    # CodeRabbit 4971749768 on #2095: with signed copies checked, a draft reads "completed" as soon as a guardian signs.
    # If that copy then fails its check and every other copy has ended, none counts (guardian_attention), and the
    # draft stays "completed". The void refused it as ended already, so the change could never be proposed again.
    async def scenario(db, as_):
        from core import docusign_signed_copies as signed_copies
        monkeypatch.setattr(signed_copies, "enabled", lambda env=None: True)
        # The agreement being changed has its own verified copy: without one it isn't amended (FF-30-R006).
        await db[REQUESTS].update_one({"id": fanout.child_id("req-1", "mom")},
                                      {"$set": {signed_copies.FIELD: {"state": signed_copies.VERIFIED}}})
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        assert (await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                                json={})).status_code == 200
        mom_copy, dad_copy = fanout.child_id(new_id, "mom"), fanout.child_id(new_id, "dad")
        await db[REQUESTS].update_one({"id": mom_copy}, {"$set": {signed_copies.FIELD: {"state": signed_copies.FAILED}}})
        await sign_copy(db, new_id, "mom", "2026-12-16T09:00:00+00:00")
        await db[REQUESTS].update_one({"id": dad_copy}, {"$set": {"status": "declined", "local_status": "declined"}})
        await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": dad_copy}, {"_id": 0}))
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "completed" and draft.get("guardian_attention") \
            and not draft.get("guardian_consent"), draft
        r = await (await as_("mgr")).post(f"{STAFF}/2/void-draft")
        assert r.status_code == 200, r.text
        assert [v["status"] for v in r.json()["versions"]] == ["accepted", "lapsed"]
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "voided"
        audit = await db.audit_log.find_one({"action": "agreement_amendment.draft_voided"}, {"_id": 0})
        assert audit["metadata"]["docusign"] == "copies_ended"
        assert (await propose(as_, db)).status_code == 200
    minor(scenario)


# ------------------------------------------------------------------ notices

def test_each_deciding_guardian_is_told_once_directly_and_the_minor_never(minor):
    async def scenario(db, as_):
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"subject_user_id": "teen"}})
        assert (await propose(as_, db)).status_code == 200
        from core import agreement_amendments as amendments
        request = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert await amendments.tell_signer(db, request=request, number=2)   # told again: still once each
        told = await db.notifications.find({"event_type": "document_request.amendment_proposed"}, {"_id": 0}).to_list(None)
        assert sorted(n["user_id"] for n in told) == ["dad", "mom"]
        assert all(n["link"] == "/owner-documents?document=req-1" for n in told)
        teen = (await (await as_("teen")).get("/api/owner-portal/documents")).json()["documents"]
        assert all("amendment_waiting" not in d for d in teen)
        for guardian in ("mom", "dad"):
            docs = (await (await as_(guardian)).get("/api/owner-portal/documents?document=req-1")).json()["documents"]
            assert next(d for d in docs if d["id"] == "req-1")["amendment_waiting"] == {"number": 2}
        staff = (await (await as_("mgr")).get(STAFF)).json()
        assert staff["pending"]["signer_told"] is True and staff["by_guardians"] is True
        assert staff["pending"]["signer_can_open"] is True
    minor(scenario)


# ------------------------------------------------------------------ sending the approved draft

def test_each_guardians_copy_of_an_approved_change_carries_its_cover_page(minor, ds):  # noqa: F811
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        before = len(ds.created)
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert r.status_code == 200, r.text
        assert r.json()["docusign_send"]["state"] == "sent_to_guardians"
        from test_docusign_sending import pdf_text
        bodies = ds.created[before:]
        assert len(bodies) == 2
        assert all("A change to a signed agreement" in pdf_text(body) and "Teen" not in str(body) for body in bodies)
        copies = await db[REQUESTS].find({fanout.PARENT_FIELD: new_id}, {"_id": 0}).to_list(None)
        assert all("amends_request_id" not in c and c["amendment"]["number"] == 2 for c in copies)
    minor(scenario)


def test_a_guardian_the_request_doesnt_name_finds_the_change_waiting_on_my_documents(minor):
    # Q1 on #1701 (7763191191): a guardian only linked to the student, not named on the request, sees the agreement
    # on My Documents while a change waits for them as a current decider, and only then.
    async def scenario(db, as_):
        await link(db, "aunt")
        aunt = await as_("aunt")

        async def listed():
            docs = (await aunt.get("/api/owner-portal/documents?document=req-1")).json()["documents"]
            return next((d for d in docs if d["id"] == "req-1"), None)
        assert await listed() is None
        assert (await propose(as_, db)).status_code == 200
        told = await db.notifications.find_one({"user_id": "aunt", "event_type": "document_request.amendment_proposed"})
        assert told and told["link"] == "/owner-documents?document=req-1"
        assert (await listed())["amendment_waiting"] == {"number": 2}
        # Not for anyone else, and not once she no longer decides it.
        other = (await (await as_("other")).get("/api/owner-portal/documents?document=req-1")).json()["documents"]
        assert all(d["id"] != "req-1" for d in other)
        await revoke(db, "aunt")
        assert await listed() is None
    minor(scenario)


# ------------------------------------------------------------------ CodeRabbit on #2095 (f96790ae)

def test_a_guardian_whose_account_isnt_current_neither_decides_nor_is_told(minor):
    # Q2 dropped the role check, never the account check: a guardian decides only while they could sign in to this
    # barn to answer (core/acknowledgement_receipts._role_here), whatever their role here.
    async def scenario(db, as_):
        for gid in ("mom", "dad"):
            await db.users.update_one({"id": gid}, {"$set": {"account_status": "suspended"}})
        staff = (await (await as_("mgr")).get(STAFF)).json()
        assert staff["may_propose"] is False and "can sign in" in staff["cannot_propose_because"], staff
        r = await propose(as_, db)
        assert r.status_code == 422 and "can sign in" in r.text, r.text
        await db.users.update_one({"id": "dad"}, {"$set": {"account_status": "active"}})
        assert (await propose(as_, db)).status_code == 200
        told = sorted(n["user_id"] for n in await db.notifications.find(
            {"event_type": "document_request.amendment_proposed"}, {"_id": 0}).to_list(None))
        assert told == ["dad"]
        assert (await (await as_("mom")).get(SIGNER)).status_code == 404
        assert (await (await as_("mgr")).get(STAFF)).json()["pending"]["signer_can_open"] is True
        await db.users.update_one({"id": "dad"}, {"$set": {"account_status": "suspended"}})
        assert (await (await as_("mgr")).get(STAFF)).json()["pending"]["signer_can_open"] is False
    minor(scenario)


@pytest.mark.parametrize("today", [None, "2026-12-10"], ids=["today", "on_2026_12_10"])
def test_the_baseline_day_is_the_utc_day_of_the_counted_copys_completion(minor, monkeypatch, today):
    # The change is dated after both the signed agreement's day (Dec 25) and today, whatever day this runs: dated ten
    # days on (LATER), a run on or before Dec 15 proposed a change replacing the signed agreement before it took effect,
    # which is refused (CodeRabbit 4971749835 on #2095). So it is run as if on Dec 10 too.
    async def scenario(db, as_):
        from core import agreement_amendments as amendments
        if today:
            monkeypatch.setattr(amendments.al, "_today", lambda given: given or today)
        start = date.fromisoformat(today) if today else date.today()
        await db[REQUESTS].update_one({"id": "req-1"},
                                      {"$set": {"guardian_consent.completed_at": "2026-12-24T23:30:00-07:00"}})
        when = max(start + timedelta(days=10), date(2026, 12, 26)).isoformat()
        r = await propose(as_, db, effective_from=when)
        assert r.status_code == 200, r.text
        record = await db[AMENDMENTS].find_one({}, {"_id": 0})
        assert record["versions"][0]["effective_from"] == "2026-12-25"
    minor(scenario)


def test_the_signed_agreement_follows_the_copy_that_counts_when_an_earlier_one_is_heard_later(minor):
    # CodeRabbit 4971749756 on #2095: dad's copy is heard first and counts, and a change is proposed; mom's, which
    # completed earlier, is heard after and counts instead. Version 1 (the signed agreement) then says mom signed it,
    # on her day, as the draft's cover does; the change proposed meanwhile is left exactly as it was.
    async def scenario(db, as_):
        dad_at, mom_at = "2026-11-05T10:00:00+00:00", "2026-11-02T10:00:00+00:00"
        await sign_copy(db, "req-1", "dad", dad_at)
        assert (await propose(as_, db)).status_code == 200
        first = await db[AMENDMENTS].find_one({}, {"_id": 0})
        assert (first["versions"][0]["decided_by"], first["versions"][0]["effective_from"]) == ("dad", dad_at[:10])
        await sign_copy(db, "req-1", "mom", mom_at)
        assert (await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0}))["guardian_consent"]["guardian_user_id"] == "mom"
        staff = (await (await as_("mgr")).get(STAFF)).json()
        assert staff["versions"][0]["effective_from"] == mom_at[:10], staff["versions"][0]
        record = await db[AMENDMENTS].find_one({}, {"_id": 0})
        v1 = record["versions"][0]
        assert (v1["decided_by"], v1["decided_at"], v1["effective_from"]) == ("mom", mom_at, mom_at[:10]), v1
        assert v1["terms"] == first["versions"][0]["terms"]
        # Its hash covers its day, so it is made again for the day it has now (CodeRabbit 4986753177 on #2117).
        from core import agreement_lifecycle as al
        assert v1["terms_hash"] == al.terms_hash(v1) != first["versions"][0]["terms_hash"], v1
        assert record["versions"][1] == first["versions"][1]   # the proposal's terms and dates are untouched
        # Read again from the same copy, nothing more is written.
        assert (await (await as_("mgr")).get(STAFF)).status_code == 200
        assert (await db[AMENDMENTS].find_one({}, {"_id": 0}))["revision"] == record["revision"]
    minor(scenario, counted=False)


def test_the_effective_date_follows_the_copy_that_counts_when_an_earlier_one_is_heard_later(minor):
    # Dad's copy is heard first and counts; mom's, which completed earlier, is heard after and counts instead
    # (guardian_envelopes.settle moves the consent only towards an earlier completion). The amendment takes effect
    # from the day of the copy that counts now, not the one read first.
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        assert (await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                                json={})).status_code == 200
        base = date.fromisoformat(LATER)
        dad_at, mom_at = [(base + timedelta(days=d)).isoformat() + "T09:00:00+00:00" for d in (5, 2)]
        await sign_copy(db, new_id, "dad", dad_at)
        staff = (await (await as_("mgr")).get(STAFF)).json()
        assert staff["versions"][1]["effective_from_actual"] == dad_at[:10]
        await sign_copy(db, new_id, "mom", mom_at)
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["guardian_consent"]["guardian_user_id"] == "mom"
        staff = (await (await as_("mgr")).get(STAFF)).json()
        assert staff["versions"][1]["effective_from_actual"] == mom_at[:10]
        assert staff["versions"][1]["signed_at"] == mom_at
    minor(scenario)


def test_a_guardian_drafts_end_is_written_once(minor, monkeypatch):
    # A void that ended the draft but couldn't save the lapse is answered as done and audited once; tried again, the
    # draft is already ended, so the retry changes nothing (no second actor, time or audit entry), and the next read
    # lapses the approval. Through the route, so the audit is what is checked (CodeRabbit on #2095, outside the diff:
    # this stubbed a failure the settle never raises and called the core directly).
    async def scenario(db, as_):
        from pymongo.errors import PyMongoError
        from core import agreement_amendments as amendments
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        assert (await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                                json={})).status_code == 200
        # As test_a_draft_whose_copies_all_ended_with_none_counted_is_ended_by_staff: every copy ended, none counted.
        await revoke(db, "mom")
        await sign_copy(db, new_id, "mom", "2026-12-16T09:00:00+00:00")
        dad_copy = fanout.child_id(new_id, "dad")
        await db[REQUESTS].update_one({"id": dad_copy}, {"$set": {"status": "declined", "local_status": "declined"}})
        await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": dad_copy}, {"_id": 0}))
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})).get("guardian_attention")
        save = amendments.al.save

        async def lapse_not_saved(*args, **kwargs):
            raise PyMongoError("the lapse wasn't saved")
        monkeypatch.setattr(amendments.al, "save", lapse_not_saved)
        r = await answered((await as_("mgr")).post(f"{STAFF}/2/void-draft"))
        assert r.status_code == 200, r.text

        async def audits():
            return await db.audit_log.count_documents({"action": "agreement_amendment.draft_voided"})
        assert await audits() == 1
        ended = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert ended["local_status"] == "voided" and ended["voided_by_user_id"] == "mgr"
        again = await answered((await as_("mgr2")).post(f"{STAFF}/2/void-draft"))
        assert again.status_code == 409, again.text
        assert await audits() == 1
        after = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert (after["voided_by_user_id"], after["voided_at"]) == ("mgr", ended["voided_at"])
        monkeypatch.setattr(amendments.al, "save", save)
        staff = (await (await as_("mgr")).get(STAFF)).json()
        assert [v["status"] for v in staff["versions"]] == ["accepted", "lapsed"]
    minor(scenario)


def test_the_cover_gives_no_signing_day_when_docusign_gave_none_for_the_counted_copy(minor):
    # The lead's review of #2009, point 4: the cover's date is DocuSign's own completion time, never the time the
    # callback was heard. A minor's: that of the copy that counted.
    async def scenario(db, as_):
        mom_copy = fanout.child_id("req-1", "mom")
        heard = "2026-11-03T01:00:00+00:00"
        await db[REQUESTS].update_one({"id": mom_copy}, {"$set": {
            "webhook_last_applied": {"status": "completed", "changed_at": None, "at": heard},
            "provider_event_at": heard, "provider_status_changed_at": None}})
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"guardian_consent.completed_at": heard}})
        assert (await propose(as_, db)).status_code == 200
        approved = await decide(as_, "mom")
        draft = await db[REQUESTS].find_one({"id": approved.json()["new_request_id"]}, {"_id": 0})
        assert draft["amendment"]["amends"]["signed_on"] is None
    minor(scenario)


def test_only_a_guardian_hears_that_the_student_now_reads_as_an_adult(minor):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        terms_hash = (await (await as_("mom")).get(SIGNER)).json()["terms_hash"]
        await db.student_profiles.update_one({"id": "sp-teen"}, {"$set": {"minor_status": "adult"}})
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"minor_status": "adult"}})
        body = {"accept": True, "terms_hash": terms_hash}
        other = await (await as_("other")).post(f"{SIGNER}/2/decision", json=body)
        assert other.status_code == 404 and "adult" not in other.text, other.text
        mom = await (await as_("mom")).post(f"{SIGNER}/2/decision", json=body)
        assert mom.status_code == 409 and "adult" in mom.text, mom.text
    minor(scenario)


def test_a_guardian_finds_their_change_however_many_others_wait_in_the_barn(minor):
    async def scenario(db, as_):
        from core import agreement_amendments as amendments
        await db[AMENDMENTS].insert_many([{"id": f"other-{i}", "barn_id": BARN, "subject_id": f"other-req-{i}",
                                           "versions": [{"number": 2, "status": "proposed"}]}
                                          for i in range(amendments.GUARDIAN_WAITING_MAX + 1)])
        await link(db, "aunt")
        assert (await propose(as_, db)).status_code == 200
        docs = (await (await as_("aunt")).get("/api/owner-portal/documents?document=req-1")).json()["documents"]
        row = next((d for d in docs if d["id"] == "req-1"), None)
        assert row is not None and row["amendment_waiting"] == {"number": 2}, docs
    minor(scenario)


def test_the_agreement_a_notice_names_is_found_however_many_of_their_own_changes_wait(minor, monkeypatch):
    # CodeRabbit 4971749790 on #2095: the changes waiting for a guardian the request doesn't name were read up to the
    # cap in no set order, so the one a notice's link names could be left out. It is read first, with the same checks.
    async def scenario(db, as_):
        from core import agreement_amendments as amendments
        monkeypatch.setattr(amendments, "GUARDIAN_WAITING_MAX", 1)
        agreement = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        await db[REQUESTS].insert_one({**agreement, "id": "req-0"})
        await db[AMENDMENTS].insert_one({"id": "amd-0", "barn_id": BARN, "subject_id": "req-0", "versions": [
            {"number": 1, "status": "accepted"}, {"number": 2, "status": "proposed"}]})
        await link(db, "aunt")
        assert (await propose(as_, db)).status_code == 200
        aunt = await as_("aunt")
        docs = (await aunt.get("/api/owner-portal/documents?document=req-1")).json()["documents"]
        row = next((d for d in docs if d["id"] == "req-1"), None)
        assert row is not None and row["amendment_waiting"] == {"number": 2}, docs
        docs = (await aunt.get("/api/owner-portal/documents?document=req-0")).json()["documents"]
        assert [d["id"] for d in docs if d.get("amendment_waiting")] == ["req-0"], docs
        # The same for a staff account deciding as a guardian (My Documents' guardian-only answer).
        await link(db, "mgr2")
        docs = (await (await as_("mgr2")).get("/api/owner-portal/documents?document=req-1")).json()["documents"]
        assert [d["id"] for d in docs] == ["req-1"], docs
    minor(scenario)


def test_an_agreement_the_last_check_finds_not_waiting_for_a_guardian_isnt_listed_for_them(minor, monkeypatch):
    # CodeRabbit 4971749783 on #2095: an agreement listed only because a change waits for this guardian was kept on My
    # Documents even when the last check, which marks what waits, found it no longer did (their standing changed
    # meanwhile, or that read failed). It is listed only once that check finds it; their own agreements stay listed.
    async def scenario(db, as_):
        from core import agreement_amendments as amendments
        await link(db, "aunt")
        assert (await propose(as_, db)).status_code == 200

        async def listed(who):
            docs = (await (await as_(who)).get("/api/owner-portal/documents?document=req-1")).json()["documents"]
            return [d for d in docs if d["id"] == "req-1"]
        assert [d.get("amendment_waiting") for d in await listed("aunt")] == [{"number": 2}]

        async def nothing_waits(db, *, user, requests):
            return {}
        monkeypatch.setattr(amendments, "waiting_for", nothing_waits)
        assert await listed("aunt") == []
        mom = await listed("mom")   # named on the request: listed as before, with nothing marked waiting
        assert len(mom) == 1 and "amendment_waiting" not in mom[0], mom
    minor(scenario)


def test_a_change_its_guardians_decided_goes_to_them_whatever_roles_the_request_stored(minor, ds):  # noqa: F811
    # A minor's agreement sent through its guardians, whose stored signer roles don't name a guardian: its change was
    # decided by a guardian, so its draft goes to the guardians, never refused as if its adult signer had approved it.
    async def scenario(db, as_):
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"signer_roles": ["subject", "facility_countersigner"]}})
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert r.status_code == 200, r.text
        assert r.json()["docusign_send"]["state"] == "sent_to_guardians"
    minor(scenario)


def test_a_voided_guardian_draft_is_never_sent(minor, ds):  # noqa: F811
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        assert (await (await as_("mgr")).post(f"{STAFF}/2/void-draft")).status_code == 200
        created = len(ds.created)
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "request_voided", r.text
        assert len(ds.created) == created
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "voided"
        assert await db[REQUESTS].count_documents({fanout.PARENT_FIELD: new_id}) == 0
    minor(scenario)


def test_a_guardian_drafts_send_and_void_never_both_go_ahead(minor, ds):  # noqa: F811
    # While a send of its copies runs, the draft isn't voided; while a void of it runs, no copy is sent. Each holds
    # the draft for the other's check, so a void never reads "no copy out" just before a copy goes.
    async def scenario(db, as_):
        from core import agreement_amendments as amendments
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        now = datetime.now(timezone.utc).isoformat()
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"guardian_send_claim": {"id": "s-1", "at": now}}})
        r = await (await as_("mgr")).post(f"{STAFF}/2/void-draft")
        assert r.status_code == 409, r.text
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "draft"
        await db[REQUESTS].update_one({"id": new_id}, {"$unset": {"guardian_send_claim": ""}, "$set": {
            amendments.VOID_CLAIM: {"id": "v-1", "at": now, "by_user_id": "mgr2"}}})
        created = len(ds.created)
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert r.status_code == 409, r.text
        assert len(ds.created) == created and await db[REQUESTS].count_documents({fanout.PARENT_FIELD: new_id}) == 0
    minor(scenario)


@pytest.mark.parametrize("found", [True, False], ids=["found", "none-there"])
def test_a_refused_send_of_a_guardian_draft_looks_for_its_unconfirmed_copies_first(minor, ds, found):  # noqa: F811
    # The lead's reviews of #2012 (point 1) and #2028 (point 2), for a guardian draft: a copy's send timed out, and
    # the template's text has moved on since, so a send is refused before any copy goes. Each unconfirmed copy is
    # looked up first. Found, it is recorded; none there, the attempt is settled and the refusal stands, so the draft
    # can be voided. Nothing new is posted either way.
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        ds.create_result = RuntimeError("timed out")
        sent = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert sent.status_code == 502, sent.text
        copies = await db[REQUESTS].find({fanout.PARENT_FIELD: new_id}, {"_id": 0}).to_list(None)
        assert copies and all(c["docusign_send"]["uncertain"] for c in copies), copies
        ds.create_result = None
        stale = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
        await db[REQUESTS].update_many({fanout.PARENT_FIELD: new_id}, {"$set": {"docusign_send.claimed_at": stale}})
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=NEWER + "3. New.\n", created_by="mgr",
                                expected_latest_version=2)
        if found:   # only this copy's (CodeRabbit's review 6422230838 on #2117: a lookup is by the copy's own id)
            found_at_docusign(ds, copies[0], "env-first-attempt")
        created = len(ds.created)
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert len(ds.created) == created   # nothing new was posted
        after = {c["id"]: c for c in await db[REQUESTS].find({fanout.PARENT_FIELD: new_id}, {"_id": 0}).to_list(None)}
        if found:
            # Answered as recorded (CodeRabbit 4971749827 on #2095): a copy recorded and then an error would fail here.
            assert r.status_code == 200, r.text
            assert after[copies[0]["id"]]["provider_envelope_id"] == "env-first-attempt", after
            assert after[copies[0]["id"]]["docusign_send"]["uncertain"] == [], after
            # The other copy isn't at DocuSign: its attempt is settled, with nothing recorded.
            assert not after[copies[1]["id"]]["provider_envelope_id"], after
            assert after[copies[1]["id"]]["docusign_send"]["uncertain"] == [], after
            # Its guardian, and only they, hear of it under the draft's name: refused before any copy went, no title
            # was read for the send, and the notice read "None: sent to each guardian".
            draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0, "display_name": 1})
            told = await db.notifications.find({"event_type": "document_request.guardian_copies_sent",
                                                "event_id": new_id}, {"_id": 0, "title": 1, "user_id": 1}).to_list(None)
            assert [n["user_id"] for n in told] == [copies[0]["guardian_user_id"]], told
            assert {n["title"] for n in told} == {f"{draft['display_name']}: sent to each guardian"}, told
        else:
            # Answered as it was raised, with what it carries (REFUSED_BEFORE_SEND in the amendments tests).
            detail = r.json()["detail"]
            assert r.status_code == 409 and {"code": "amendment_text_changed", "approved_version": 2,
                                              "current_version": 3}.items() <= detail.items(), r.text
            assert all(not c["docusign_send"]["uncertain"] and not c["provider_envelope_id"] for c in after.values())
            assert (await (await as_("mgr")).post(f"{STAFF}/2/void-draft")).status_code == 200
    minor(scenario)


def test_a_guardian_withheld_since_the_first_attempt_isnt_told_when_their_copy_is_found(minor, ds):  # noqa: F811
    # CodeRabbit 4971749814 on #2095: looking up an earlier attempt took its guardians from the stored copies, so a
    # guardian withheld since then was told the copy was sent when it was found. The copy is recorded either way.
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        ds.create_result = RuntimeError("timed out")
        sent = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert sent.status_code == 502, sent.text
        copies = await db[REQUESTS].find({fanout.PARENT_FIELD: new_id}, {"_id": 0}).to_list(None)
        ds.create_result = None
        stale = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
        await db[REQUESTS].update_many({fanout.PARENT_FIELD: new_id}, {"$set": {"docusign_send.claimed_at": stale}})
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=NEWER + "3. New.\n", created_by="mgr",
                                expected_latest_version=2)
        # Only the withheld guardian's copy is at DocuSign (CodeRabbit's review 6422230838 on #2117: a lookup is by
        # the copy's own id, so the other copy never finds it).
        found_at_docusign(ds, copies[0], "env-first-attempt")
        gone = copies[0]["guardian_user_id"]
        await withhold(db, gone)
        await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        found = await db[REQUESTS].find_one({"id": copies[0]["id"]}, {"_id": 0})
        assert found["provider_envelope_id"] == "env-first-attempt", found
        other = await db[REQUESTS].find_one({"id": copies[1]["id"]}, {"_id": 0})
        assert not other["provider_envelope_id"] and other["docusign_send"]["uncertain"] == [], other
        # Nobody is told: the copy found is a withheld guardian's, and the other copy wasn't found or sent.
        assert await told_sent(db, new_id) == []
    minor(scenario)


def test_a_refused_void_lets_the_draft_go_so_its_missing_copies_can_still_be_sent(minor, ds):  # noqa: F811
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        assert (await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                                json={})).status_code == 200
        # Dad's copy never went (its row is gone); mom's is out, so the void is refused.
        await db[REQUESTS].delete_one({"id": fanout.child_id(new_id, "dad")})
        await db[REQUESTS].update_one({"id": new_id}, {"$pull": {f"{fanout.FANOUT_FIELD}.sent_user_ids": "dad"},
                                                        "$set": {"status": "draft", "local_status": "draft"}})
        refused = await (await as_("mgr")).post(f"{STAFF}/2/void-draft")
        assert refused.status_code == 409, refused.text
        created = len(ds.created)
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert r.status_code == 200, r.text
        assert len(ds.created) == created + 1
    minor(scenario)


# ------------------------------------------------------------------ the lead's review of a94c7d85 (7823962284)

async def withhold(db, gid, since=None):
    """A protected report about this guardian, naming the student, that withholds them from notices (HLF-115, C48),
    made at ``since`` (with no time, when its withholding began isn't known)."""
    await db.safeguarding_reports.insert_one({"id": f"sg-{gid}", "barn_id": BARN, "student_profile_id": "sp-teen",
                                              "about_user_id": gid, "guardian_notice_exception": True, "status": "open",
                                              **({"created_at": since} if since else {})})


async def second_request(db):
    """req-2: another agreement about the same student, unsent, for both guardians."""
    await db[REQUESTS].insert_one(request_row(
        rid="req-2", subject_user_id=None, subject_student_profile_id="sp-teen", minor_status="minor_13_to_17",
        signer_roles=["guardian", "subject", "facility_countersigner"], required_signer_user_ids=["mom", "dad"]))
    return "/api/document-signatures/requests/req-2/docusign-send"


async def answered(request):
    """A request's answer. A failed read that escapes the request (a 500 in service) fails the test here, on this
    check, rather than as an error raised out of the test client."""
    from pymongo.errors import PyMongoError
    try:
        return await request
    except PyMongoError as error:
        pytest.fail(f"a failed read escaped the request, so it would answer 500: {error}")


def test_a_withheld_guardian_is_never_told_never_decides_and_is_sent_no_copy(minor, ds):  # noqa: F811
    async def scenario(db, as_):
        await withhold(db, "mom")
        assert (await propose(as_, db)).status_code == 200
        told = sorted(n["user_id"] for n in await db.notifications.find(
            {"event_type": "document_request.amendment_proposed"}, {"_id": 0}).to_list(None))
        assert told == ["dad"]
        assert (await (await as_("mom")).get(SIGNER)).status_code == 404
        terms_hash = (await (await as_("dad")).get(SIGNER)).json()["terms_hash"]
        mom = await (await as_("mom")).post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": terms_hash})
        assert mom.status_code == 404, mom.text
        new_id = (await decide(as_, "dad")).json()["new_request_id"]
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert r.status_code == 200, r.text
        copies = await db[REQUESTS].find({fanout.PARENT_FIELD: new_id}, {"_id": 0}).to_list(None)
        assert [c["guardian_user_id"] for c in copies] == ["dad"]
    minor(scenario)


def test_a_withheld_guardian_never_hears_that_the_student_now_reads_as_an_adult(minor):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        terms_hash = (await (await as_("dad")).get(SIGNER)).json()["terms_hash"]
        await withhold(db, "mom")
        await db.student_profiles.update_one({"id": "sp-teen"}, {"$set": {"minor_status": "adult"}})
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"minor_status": "adult"}})
        body = {"accept": True, "terms_hash": terms_hash}
        mom = await (await as_("mom")).post(f"{SIGNER}/2/decision", json=body)
        assert mom.status_code == 404 and "adult" not in mom.text, mom.text
        assert (await (await as_("dad")).post(f"{SIGNER}/2/decision", json=body)).status_code == 409
    minor(scenario)


def test_when_every_guardian_left_is_withheld_the_refusals_read_as_when_none_passes_the_guard(minor, ds):  # noqa: F811
    async def scenario(db, as_):
        send = await second_request(db)
        for gid in ("mom", "dad"):
            await withhold(db, gid)
        withheld = (await propose(as_, db), await (await as_("mgr")).post(send, json={}))
        await db.safeguarding_reports.delete_many({})
        for gid in ("mom", "dad"):
            await revoke(db, gid)
        refused = (await propose(as_, db), await (await as_("mgr")).post(send, json={}))
        assert [r.status_code for r in withheld] == [r.status_code for r in refused] == [422, 403]
        assert [r.json() for r in withheld] == [r.json() for r in refused]
        assert await db[REQUESTS].count_documents({fanout.PARENT_FIELD: "req-2"}) == 0
    minor(scenario)


def test_a_failed_read_of_withheld_guardians_refuses_send_and_propose_and_keeps_my_documents(minor, ds,  # noqa: F811
                                                                                            monkeypatch):
    async def scenario(db, as_):
        from pymongo.errors import PyMongoError
        from core import agreement_amendments as amendments
        from core import safeguarding, student_reach
        send = await second_request(db)
        await link(db, "aunt")   # a guardian the request doesn't name: only the waiting list shows her the change
        real = safeguarding.guardian_notice_exceptions

        async def unreadable(*args, **kwargs):
            raise PyMongoError("the reports couldn't be read")
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", unreadable)
        assert (await answered(propose(as_, db))).status_code == 503

        async def within_reach(*args, **kwargs):   # past the staff route's own check, the change's own read refuses too
            return False
        with monkeypatch.context() as past:
            past.setattr(student_reach, "out_of_reach", within_reach)
            refused = await answered(propose(as_, db))
        assert (refused.status_code, refused.json()["detail"]) == (503, amendments.SIGNER_NOT_CHECKED), refused.text
        assert await db[AMENDMENTS].count_documents({}) == 0
        created = len(ds.created)
        r = await answered((await as_("mgr")).post(send, json={}))
        assert r.status_code == 503, r.text
        assert len(ds.created) == created and await db[REQUESTS].count_documents({fanout.PARENT_FIELD: "req-2"}) == 0
        assert fanout.SEND_CLAIM not in await db[REQUESTS].find_one({"id": "req-2"}, {"_id": 0})
        # A change waits; then the read fails again: My Documents still answers, and shows nothing waiting.
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", real)
        assert (await propose(as_, db)).status_code == 200
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", unreadable)
        for who in ("aunt", "mom"):
            listed = await answered((await as_(who)).get("/api/owner-portal/documents?document=req-1"))
            assert listed.status_code == 200, listed.text
            assert all("amendment_waiting" not in d for d in listed.json()["documents"]), listed.text
        aunt = (await (await as_("aunt")).get("/api/owner-portal/documents?document=req-1")).json()["documents"]
        assert all(d["id"] != "req-1" for d in aunt)
    minor(scenario)


def test_a_failed_read_of_withheld_guardians_decides_nothing_and_tells_nobody_the_student_is_an_adult(  # noqa: F811
        minor, monkeypatch):
    async def scenario(db, as_):
        from pymongo.errors import PyMongoError
        from core import safeguarding
        assert (await propose(as_, db)).status_code == 200
        terms_hash = (await (await as_("dad")).get(SIGNER)).json()["terms_hash"]
        body = {"accept": True, "terms_hash": terms_hash}

        async def unreadable(*args, **kwargs):
            raise PyMongoError("the reports couldn't be read")
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", unreadable)
        before = await snapshot(db)
        dad = await answered((await as_("dad")).post(f"{SIGNER}/2/decision", json=body))
        assert dad.status_code == 404, dad.text
        assert await snapshot(db) == before
        # Now an adult: whether she is one of the guardians can't be read either, so she is told nothing about age.
        await db.student_profiles.update_one({"id": "sp-teen"}, {"$set": {"minor_status": "adult"}})
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"minor_status": "adult"}})
        mom = await answered((await as_("mom")).post(f"{SIGNER}/2/decision", json=body))
        assert mom.status_code == 404 and "adult" not in mom.text, mom.text
    minor(scenario)


def test_with_amendments_switched_off_a_guardian_draft_isnt_sent(minor, ds, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        created = len(ds.created)
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "agreement_amendments_off", r.text
        assert len(ds.created) == created and await db[REQUESTS].count_documents({fanout.PARENT_FIELD: new_id}) == 0
    minor(scenario)


# ------------------------------------------------------------------ CodeRabbit on #2095: copies a send never confirmed

async def unconfirmed_draft(as_, db, ds):  # noqa: F811
    """An approved guardian draft whose send timed out for both copies: each copy keeps an attempt DocuSign never
    confirmed, and its claim is stale, so a retry may look it up. Returns the draft's id and its copies by guardian."""
    assert (await propose(as_, db)).status_code == 200
    new_id = (await decide(as_, "mom")).json()["new_request_id"]
    ds.create_result = RuntimeError("timed out")
    sent = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
    assert sent.status_code == 502, sent.text
    ds.create_result = None
    stale = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
    await db[REQUESTS].update_many({fanout.PARENT_FIELD: new_id}, {"$set": {"docusign_send.claimed_at": stale}})
    copies = {c["guardian_user_id"]: c for c in await db[REQUESTS].find({fanout.PARENT_FIELD: new_id}, {"_id": 0})
              .to_list(None)}
    assert set(copies) == {"mom", "dad"} and all(c["docusign_send"]["uncertain"] for c in copies.values()), copies
    return new_id, copies


def found_at_docusign(ds, copy, envelope_id, *, status="sent", changed_at=None):  # noqa: F811
    """DocuSign has this copy's earlier attempt (and only this copy's), in ``status`` since ``changed_at``."""
    ds.existing.append({"envelope_id": envelope_id, "status": status, "request_id": copy["id"],
                        "attempt_id": copy["docusign_send"]["uncertain"][0]["attempt_id"],
                        "status_changed_at": changed_at, "created": "2026-12-15T09:00:00Z"})


def created_for(ds, since):  # noqa: F811
    """The request ids of the envelopes created since ``since`` (an index into ds.created)."""
    return [f["value"] for body in ds.created[since:] for f in body["customFields"]["textCustomFields"]
            if f["name"] == envelopes.REQUEST_ID_FIELD]


async def told_sent(db, new_id):
    return sorted(n["user_id"] for n in await db.notifications.find(
        {"event_type": "document_request.guardian_copies_sent", "event_id": new_id}, {"_id": 0}).to_list(None))


@pytest.mark.parametrize("text", ["same_text", "new_text"])
def test_an_unconfirmed_copy_of_a_guardian_whose_account_isnt_current_is_still_looked_up(minor, ds, text):  # noqa: F811
    # CodeRabbit 4971749794 on #2095: a retry read each guardian's account before looking up their copy, so a guardian
    # suspended since the copy's send timed out never had it looked up, and the attempt held the draft for good.
    async def scenario(db, as_):
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        mom = copies["mom"]
        await db.users.update_one({"id": "mom"}, {"$set": {"account_status": "suspended"}})
        found_at_docusign(ds, mom, "env-mom")
        if text == "new_text":
            template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
            await texts.add_version(db, template=template, text=NEWER + "3. New.\n", created_by="mgr",
                                    expected_latest_version=2)
        lookups, created = len(ds.lookups), len(ds.created)
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert mom["id"] in ds.lookups[lookups:], ds.lookups
        assert r.status_code == 200, r.text
        after = await db[REQUESTS].find_one({"id": mom["id"]}, {"_id": 0})
        assert after["provider_envelope_id"] == "env-mom" and after["docusign_send"]["uncertain"] == [], after
        assert mom["id"] not in created_for(ds, created)   # looked up, never sent again
        assert "mom" not in await told_sent(db, new_id)
    minor(scenario)


@pytest.mark.parametrize("found", [True, False], ids=["found", "none-there"])
@pytest.mark.parametrize("amendments_on", [True, False], ids=["amendments_on", "amendments_off"])
def test_a_withheld_guardians_unconfirmed_copy_is_looked_up_and_never_sent_again(minor, ds, monkeypatch,  # noqa: F811
                                                                                 amendments_on, found):
    # CodeRabbit 4971749796 on #2095 (and review 6403331752's finding on retry eligibility): a retry looked up only the
    # copies of guardians verified now, so the copy of a guardian withheld since its send timed out was never looked
    # up, with amendments on or off, and its attempt held the draft. It is looked up now: found, it is recorded; none
    # there, its attempt is settled. Either way it is never sent again, and its guardian never told.
    async def scenario(db, as_):
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        mom, dad = copies["mom"], copies["dad"]
        await withhold(db, "mom")
        if found:
            found_at_docusign(ds, mom, "env-mom")
        if not amendments_on:
            monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        lookups, created = len(ds.lookups), len(ds.created)
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert mom["id"] in ds.lookups[lookups:], ds.lookups
        after = await db[REQUESTS].find_one({"id": mom["id"]}, {"_id": 0})
        assert after["provider_envelope_id"] == ("env-mom" if found else None), after
        assert after["docusign_send"]["uncertain"] == [], after
        # Dad, verified, is sent his copy with amendments on; off, nothing new goes to anyone.
        assert created_for(ds, created) == ([dad["id"]] if amendments_on else [])
        if amendments_on or found:
            assert r.status_code == 200, r.text
        else:
            assert r.status_code == 409 and r.json()["detail"]["code"] == "agreement_amendments_off", r.text
        assert "mom" not in await told_sent(db, new_id)
    minor(scenario)


def test_with_every_guardian_withheld_the_unconfirmed_copies_are_looked_up_first(minor, ds):  # noqa: F811
    # CodeRabbit 4971749796 on #2095: with nobody verified now, a retry was refused before any copy was looked up.
    # Each is looked up first; none there, its attempt is settled, the refusal stands as it reads without them, and the
    # draft can be voided.
    async def scenario(db, as_):
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        for gid in ("mom", "dad"):
            await withhold(db, gid)
        send = f"/api/document-signatures/requests/{new_id}/docusign-send"
        lookups, created = len(ds.lookups), len(ds.created)
        r = await (await as_("mgr")).post(send, json={})
        assert sorted(ds.lookups[lookups:]) == sorted(c["id"] for c in copies.values()), ds.lookups
        assert len(ds.created) == created
        after = await db[REQUESTS].find({fanout.PARENT_FIELD: new_id}, {"_id": 0}).to_list(None)
        assert all(not c["provider_envelope_id"] and c["docusign_send"]["uncertain"] == [] for c in after), after
        again = await (await as_("mgr")).post(send, json={})   # nothing left to look up
        assert r.status_code == again.status_code == 403 and r.json() == again.json(), r.text
        assert await db.audit_log.count_documents({"action": "document_request.guardian_minor_blocked"}) == 2
        assert fanout.SEND_CLAIM not in await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert await told_sent(db, new_id) == []
        assert (await (await as_("mgr")).post(f"{STAFF}/2/void-draft")).status_code == 200
    minor(scenario)


def test_with_the_student_profile_gone_an_unconfirmed_copy_is_still_looked_up(minor, ds):  # noqa: F811
    # CodeRabbit 4971749807 on #2095: the lookup of an earlier attempt read the student's profile again, so with the
    # profile gone the retry answered 404 and never asked DocuSign. The copies are looked up without it; nobody can be
    # checked as a guardian now, so nobody is told.
    async def scenario(db, as_):
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        found_at_docusign(ds, copies["mom"], "env-mom")
        await db.student_profiles.delete_one({"id": "sp-teen"})
        lookups, created = len(ds.lookups), len(ds.created)
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert sorted(ds.lookups[lookups:]) == sorted(c["id"] for c in copies.values()), (r.text, ds.lookups)
        assert r.status_code == 200, r.text
        assert len(ds.created) == created
        mom = await db[REQUESTS].find_one({"id": copies["mom"]["id"]}, {"_id": 0})
        assert mom["provider_envelope_id"] == "env-mom" and mom["docusign_send"]["uncertain"] == [], mom
        dad = await db[REQUESTS].find_one({"id": copies["dad"]["id"]}, {"_id": 0})
        assert not dad["provider_envelope_id"] and dad["docusign_send"]["uncertain"] == [], dad
        assert await told_sent(db, new_id) == []
    minor(scenario)


# ------------------------------------------------------------------ CodeRabbit on #2095: a send and a void of a draft

def test_a_send_stalled_past_its_claim_sends_nothing_once_the_draft_is_voided(minor, ds, monkeypatch):  # noqa: F811
    # CodeRabbit's review 6403331752 on #2095, its finding on parent-level cancellation: a send of a draft's copies
    # stalled before any copy's attempt was written, its claim went stale, and staff voided the draft as not sent, so
    # its approval lapsed. The stalled send then went on: it sent the copies and wrote the draft back to "sent".
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        real, voided = envelopes.load_signers, []

        async def stalls(*args, **kwargs):
            if not voided:
                stale = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
                await db[REQUESTS].update_one({"id": new_id}, {"$set": {f"{fanout.SEND_CLAIM}.at": stale}})
                voided.append(await (await as_("mgr2")).post(f"{STAFF}/2/void-draft"))
            return await real(*args, **kwargs)
        monkeypatch.setattr(envelopes, "load_signers", stalls)
        created = len(ds.created)
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert voided and voided[0].status_code == 200, voided and voided[0].text
        assert len(ds.created) == created, r.text
        assert r.status_code == 409 and r.json()["detail"]["code"] == "request_voided", r.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "voided" and fanout.FANOUT_FIELD not in draft, draft
        assert await db[REQUESTS].count_documents({fanout.PARENT_FIELD: new_id}) == 0
        staff = (await (await as_("mgr")).get(STAFF)).json()
        assert [v["status"] for v in staff["versions"]] == ["accepted", "lapsed"]
    minor(scenario)


@pytest.mark.parametrize("rollback", ["taken_back", "write_fails"])
def test_a_copy_whose_draft_is_voided_before_its_attempt_is_written_is_not_sent(minor, ds, monkeypatch,  # noqa: F811
                                                                             rollback):
    # The same point, narrowly: the draft is voided after the send checked it and before a copy's attempt is written.
    # The copy checks the draft again once its attempt is written and before anything is posted, so nothing goes and
    # the attempt is taken back. (A void that reads the copies after that attempt refuses instead.) When taking it back
    # fails, the send still answers that the draft was voided, never 500, and the attempt stays on record for a later
    # send to look up (CodeRabbit 4986753188 on #2117).
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import PyMongoError

    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        real, meanwhile = AsyncIOMotorCollection.find_one_and_update, []

        async def find_one_and_update(self, filter, *args, **kwargs):
            if not meanwhile and str(filter.get("id", "")).startswith(f"{new_id}-g-"):   # a copy's claim
                meanwhile.append(True)
                await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "voided", "local_status": "voided"}})
            return await real(self, filter, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one_and_update", find_one_and_update)
        real_update, failed = AsyncIOMotorCollection.update_one, []

        async def update_one(self, filter, update, *args, **kwargs):
            if rollback == "write_fails" and str(filter.get("id", "")).startswith(f"{new_id}-g-") \
                    and "docusign_send.uncertain" in (update.get("$pull") or {}):   # the attempt taken back
                failed.append(filter["id"])
                raise PyMongoError("the attempt couldn't be taken back")
            return await real_update(self, filter, update, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", update_one)
        created = len(ds.created)
        r = await answered((await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                                   json={}))
        assert meanwhile == [True]
        assert len(ds.created) == created, r.text
        assert r.status_code == 409 and r.json()["detail"]["code"] == "request_voided", r.text
        copies = await db[REQUESTS].find({fanout.PARENT_FIELD: new_id}, {"_id": 0}).to_list(None)
        assert copies and all(not c["provider_envelope_id"] for c in copies), copies
        if rollback == "taken_back":
            assert all(not c["docusign_send"].get("uncertain") for c in copies), copies
        else:   # never read as taken back: the attempt stays for a later send's lookup
            assert len(failed) == 1 and [c["id"] for c in copies if c["docusign_send"].get("uncertain")] == failed, \
                copies
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "voided"
    minor(scenario)


# ------------------------------------------------------------------ CodeRabbit on #2095: the student's own account

@pytest.mark.parametrize("field", ["linked_user_id", "rider_user_id", "minor_user_id", "student_user_id"])
def test_an_account_the_profile_names_as_the_students_is_never_one_of_their_guardians(minor, ds, field):  # noqa: F811
    # CodeRabbit's review 6403331752 on #2095 (its additional comment on guardian_envelopes.py:342): the guardians left
    # out the request's subject and the profile's user_id only, while request create reads every account field of the
    # profile as the student's. A guardian link to one of the others made the student their own guardian: told,
    # deciding, and sent a copy.
    async def scenario(db, as_):
        await db.users.insert_one(user("teen2"))
        await db.student_profiles.update_one({"id": "sp-teen"}, {"$set": {field: "teen2"}})
        await link(db, "teen2")
        send = await second_request(db)
        assert (await propose(as_, db)).status_code == 200
        told = sorted(n["user_id"] for n in await db.notifications.find(
            {"event_type": "document_request.amendment_proposed"}, {"_id": 0}).to_list(None))
        assert told == ["dad", "mom"]
        assert (await (await as_("teen2")).get(SIGNER)).status_code == 404
        r = await (await as_("mgr")).post(send, json={})
        assert r.status_code == 200, r.text
        copies = await db[REQUESTS].find({fanout.PARENT_FIELD: "req-2"}, {"_id": 0}).to_list(None)
        assert sorted(c["guardian_user_id"] for c in copies) == ["dad", "mom"]
    minor(scenario)


# ------------------------------------------------------------------ CodeRabbit on #2095: letting go of a claim

def release_fails(monkeypatch, field):
    """Letting go of the claim held in ``field`` fails; every other write goes ahead. Returns the filters it failed."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import PyMongoError
    real, failed = AsyncIOMotorCollection.update_one, []

    async def update_one(self, filter, update, *args, **kwargs):
        if update == {"$unset": {field: ""}}:
            failed.append(filter)
            raise PyMongoError("the claim couldn't be let go")
        return await real(self, filter, update, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", update_one)
    return failed


@pytest.mark.parametrize("how", ["not_sent", "copies_ended", "refused"])
def test_a_guardian_drafts_void_answers_as_it_ended_whatever_letting_go_of_its_claim_meets(minor, monkeypatch, how):
    # CodeRabbit 4971749775 on #2095: the void let go of its claim once more after it was committed, and a failure of
    # that write replaced its answer: staff saw an error, no audit entry was written, and a retry was refused as ended.
    # A refusal met the same and answered 500. Committed, the void's own write let the claim go; refused, it is let go,
    # and a failure to is only logged (the claim is taken over once stale).
    async def scenario(db, as_):
        from core import agreement_amendments as amendments
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        if how != "not_sent":
            assert (await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                                    json={})).status_code == 200
        if how == "copies_ended":   # as test_a_draft_whose_copies_all_ended_with_none_counted_is_ended_by_staff
            await revoke(db, "mom")
            await sign_copy(db, new_id, "mom", "2026-12-16T09:00:00+00:00")
            dad = fanout.child_id(new_id, "dad")
            await db[REQUESTS].update_one({"id": dad}, {"$set": {"status": "declined", "local_status": "declined"}})
            await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": dad}, {"_id": 0}))
        failed = release_fails(monkeypatch, amendments.VOID_CLAIM)
        r = await answered((await as_("mgr")).post(f"{STAFF}/2/void-draft"))
        audits = await db.audit_log.count_documents({"action": "agreement_amendment.draft_voided"})
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        if how == "refused":
            assert r.status_code == 409 and r.json()["detail"] == amendments.COPY_OUT, r.text
            assert audits == 0 and failed and draft["local_status"] == "sent", draft
        else:
            assert r.status_code == 200, r.text
            assert [v["status"] for v in r.json()["versions"]] == ["accepted", "lapsed"]
            assert audits == 1 and failed == [], failed   # committed, nothing is let go again
            assert draft["local_status"] == "voided" and amendments.VOID_CLAIM not in draft, draft
    minor(scenario)


@pytest.mark.parametrize("how", ["sent", "refused"])
def test_a_guardian_send_answers_as_it_went_whatever_letting_go_of_its_claim_meets(minor, ds, monkeypatch,  # noqa: F811
                                                                                 how):
    # CodeRabbit 4971749821 on #2095: the send let go of its claim in a finally, and a failure of that write replaced
    # the send's answer: staff saw an error for copies that went, and the send's audit entry was never written. A
    # failure to let it go is only logged now (the claim is taken over once stale).
    async def scenario(db, as_):
        send = await second_request(db) if how == "sent" else "/api/document-signatures/requests/req-1/docusign-send"
        failed = release_fails(monkeypatch, fanout.SEND_CLAIM)
        r = await answered((await as_("mgr")).post(send, json={}))
        assert failed
        if how == "sent":
            assert r.status_code == 200 and r.json()["docusign_send"]["state"] == "sent_to_guardians", r.text
            assert await db.audit_log.count_documents({"action": "document_request.docusign_sent_to_guardians",
                                                       "resource_id": "req-2"}) == 1
        else:   # req-1 is signed already
            assert r.status_code == 409 and r.json()["detail"]["code"] == "already_signed", r.text
    minor(scenario)


# ------------------------------------------------------------------ CodeRabbit 4971749745 on #2095

@pytest.mark.parametrize("failure", ["read_failed", "profile_gone"])
def test_a_failed_second_read_of_the_student_tells_nobody_the_student_is_an_adult(minor, monkeypatch, failure):
    # CodeRabbit 4971749745 on #2095: when the student now reads as an adult, whether the person deciding is one of
    # their guardians is read again, and that read of the student failed open: a database error answered 500, and a
    # profile gone meanwhile answered its own 404. It fails closed now, as the rest of the check does: nothing waits.
    async def scenario(db, as_):
        import sys
        from fastapi import HTTPException
        from pymongo.errors import PyMongoError
        from core import agreement_amendments as amendments
        assert (await propose(as_, db)).status_code == 200
        terms_hash = (await (await as_("mom")).get(SIGNER)).json()["terms_hash"]
        await db.student_profiles.update_one({"id": "sp-teen"}, {"$set": {"minor_status": "adult"}})
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"minor_status": "adult"}})
        real, failed = amendments._student_today, []

        async def student_today(*args, **kwargs):
            if sys._getframe(1).f_code.co_name == "_guardian_of":   # the second read, whether they are a guardian
                failed.append(failure)
                if failure == "read_failed":
                    raise PyMongoError("the student couldn't be read")
                raise HTTPException(404, "Student profile not found")
            return await real(*args, **kwargs)
        monkeypatch.setattr(amendments, "_student_today", student_today)
        before = await snapshot(db)
        r = await answered((await as_("mom")).post(f"{SIGNER}/2/decision",
                                                   json={"accept": True, "terms_hash": terms_hash}))
        assert failed == [failure]
        assert r.status_code == 404 and r.json()["detail"] == amendments.NOTHING_WAITING, r.text
        assert await snapshot(db) == before
    minor(scenario)


# ------------------------------------------------------------------ CodeRabbit's review of 4b20fafd on #2117 (6422230838)

@pytest.mark.parametrize("how", ["check_failed", "not_counted_again", "link_restored", "link_restored_gated"])
def test_a_draft_staff_ended_stays_ended_whatever_its_copies_report_afterwards(minor, monkeypatch, how):
    # CodeRabbit 4986753182 on #2117, and its architecture finding 2: staff end a draft whose copies all ended with none
    # counted (Q3 on #1701). A later delivery for either copy settles it again: a repeated or late DocuSign event, or
    # the signed-copy check finishing. That settle wrote "completed" over "voided" (a copy that failed its check), set
    # "Needs attention" again (a copy still not counted), or counted a copy whose guardian has standing again. The
    # draft read completed with its approval lapsed, so the agreement could never be changed again.
    async def scenario(db, as_):
        from core import agreement_amendments as amendments
        from core import docusign_signed_copies as signed_copies
        if how in ("check_failed", "link_restored_gated"):
            monkeypatch.setattr(signed_copies, "enabled", lambda env=None: True)
            # The agreement being changed has its own verified copy: without one it isn't amended (FF-30-R006).
            await db[REQUESTS].update_one({"id": fanout.child_id("req-1", "mom")},
                                          {"$set": {signed_copies.FIELD: {"state": signed_copies.VERIFIED}}})
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        assert (await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                                json={})).status_code == 200
        mom_copy, dad_copy = fanout.child_id(new_id, "mom"), fanout.child_id(new_id, "dad")
        if how == "check_failed":   # as test_a_draft_left_completed_by_a_signed_copy_that_failed_its_check_is_ended_by_staff
            await db[REQUESTS].update_one({"id": mom_copy}, {"$set": {signed_copies.FIELD: {"state": signed_copies.FAILED}}})
            await sign_copy(db, new_id, "mom", "2026-12-16T09:00:00+00:00")
        elif how == "link_restored_gated":   # mom signs as a verified guardian, then loses standing while it is checked
            await sign_copy(db, new_id, "mom", "2026-12-16T09:00:00+00:00")
            await revoke(db, "mom")
        else:   # as test_a_draft_whose_copies_all_ended_with_none_counted_is_ended_by_staff
            await revoke(db, "mom")
            await sign_copy(db, new_id, "mom", "2026-12-16T09:00:00+00:00")
        await db[REQUESTS].update_one({"id": dad_copy}, {"$set": {"status": "declined", "local_status": "declined"}})
        await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": dad_copy}, {"_id": 0}))
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft.get("guardian_attention") and not draft.get("guardian_consent"), draft
        if how == "link_restored_gated":   # not while her copy is being checked; then it is verified, and doesn't count
            r = await (await as_("mgr")).post(f"{STAFF}/2/void-draft")
            assert (r.status_code, r.json()["detail"]) == (409, amendments.DRAFT_BEING_CHECKED), r.text
            await db[REQUESTS].update_one({"id": mom_copy},
                                          {"$set": {signed_copies.FIELD: {"state": signed_copies.VERIFIED}}})
            await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": mom_copy}, {"_id": 0}))
            draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
            assert draft.get("guardian_attention") and not draft.get("guardian_consent"), draft
        r = await (await as_("mgr")).post(f"{STAFF}/2/void-draft")
        assert r.status_code == 200, r.text
        assert [v["status"] for v in r.json()["versions"]] == ["accepted", "lapsed"]
        if how.startswith("link_restored"):   # mom is a verified guardian again
            await db.guardian_links.update_one({"guardian_user_id": "mom"}, {"$set": {"status": "active"}})
        for copy in ((mom_copy, dad_copy) if how == "check_failed" else (mom_copy,)):
            await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": copy}, {"_id": 0}))
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert (draft["status"], draft["local_status"]) == ("voided", "voided"), draft
        assert fanout.CONSENT_FIELD not in draft and draft["provider_attention"] is False, draft
        again = await propose(as_, db)
        assert again.status_code == 200, again.text
    minor(scenario)


@pytest.mark.parametrize("field", ["linked_user_id", "rider_user_id", "minor_user_id", "student_user_id"])
def test_a_copy_signed_by_an_account_the_profile_now_names_as_the_students_never_counts(minor, ds, field):  # noqa: F811
    # CodeRabbit's architecture finding 1 on #2117: the student's own accounts are never sent a copy, but the check a
    # completed copy must pass to count never left them out. A copy sent to an account before the profile named it as
    # the student's (or before sends left those accounts out) counted as a guardian's consent once signed, whether the
    # webhook or a retry's lookup brought it in.
    async def scenario(db, as_):
        await db.users.insert_one(user("teen2"))
        await link(db, "teen2")
        send = await second_request(db)
        r = await (await as_("mgr")).post(send, json={})
        assert r.status_code == 200, r.text
        assert await db[REQUESTS].count_documents({"id": fanout.child_id("req-2", "teen2")}) == 1
        await db.student_profiles.update_one({"id": "sp-teen"}, {"$set": {field: "teen2"}})
        await sign_copy(db, "req-2", "teen2", "2026-12-01T10:00:00+00:00")
        parent = await db[REQUESTS].find_one({"id": "req-2"}, {"_id": 0})
        assert fanout.CONSENT_FIELD not in parent, parent[fanout.CONSENT_FIELD]
        teen2 = await db[REQUESTS].find_one({"id": fanout.child_id("req-2", "teen2")}, {"_id": 0})
        assert teen2[fanout.ROLE_FIELD] == fanout.NOT_COUNTED, teen2
        await sign_copy(db, "req-2", "mom", "2026-12-02T10:00:00+00:00")
        parent = await db[REQUESTS].find_one({"id": "req-2"}, {"_id": 0})
        assert parent[fanout.CONSENT_FIELD]["guardian_user_id"] == "mom", parent
    minor(scenario)


@pytest.mark.parametrize("suspended", [("mom", "dad"), ("mom",)], ids=["both", "mom_only"])
def test_an_unconfirmed_copy_of_a_guardian_who_cant_sign_found_absent_keeps_their_refusal(minor, ds,  # noqa: F811
                                                                                         suspended):
    # CodeRabbit 4986753190 on #2117: a guardian whose account can't sign is only looked up while their copy has an
    # attempt DocuSign never confirmed. When the lookup found nothing, their refusal was lost: the send answered
    # "not_sent, try again" (or counted one copy fewer not sent), and the next send answered "signer_unavailable".
    async def scenario(db, as_):
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        for gid in suspended:
            await db.users.update_one({"id": gid}, {"$set": {"account_status": "suspended"}})
        send = f"/api/document-signatures/requests/{new_id}/docusign-send"
        r = await (await as_("mgr")).post(send, json={})
        for gid in suspended:
            after = await db[REQUESTS].find_one({"id": copies[gid]["id"]}, {"_id": 0})
            assert not after["provider_envelope_id"] and after["docusign_send"]["uncertain"] == [], after
        again = await (await as_("mgr")).post(send, json={})
        assert again.status_code == 409 and again.json()["detail"]["code"] == "signer_unavailable", again.text
        if suspended == ("mom", "dad"):
            assert r.status_code == 409 and r.json()["detail"]["code"] == "signer_unavailable", r.text
            assert r.json() == again.json()
        else:   # dad's copy went
            assert r.status_code == 200, r.text
            assert (r.json()["docusign_send"]["guardian_copies_sent"],
                    r.json()["docusign_send"]["guardian_copies_not_sent"]) == (1, 1), r.json()["docusign_send"]
    minor(scenario)


def test_a_copy_found_on_an_earlier_text_keeps_the_rest_from_going_on_a_newer_one(minor, ds):  # noqa: F811
    # CodeRabbit 4986753193 on #2117: the copies of one agreement never go on different texts or modes, but that was
    # checked before an unconfirmed copy only looked up (its guardian withheld since) was recorded. The send then
    # posted the other guardian's copy on the template's newer text. The copy found is still recorded, and nothing
    # new goes.
    async def scenario(db, as_):
        send = await second_request(db)
        ds.create_result = RuntimeError("timed out")
        assert (await (await as_("mgr")).post(send, json={})).status_code == 502
        ds.create_result = None
        stale = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
        await db[REQUESTS].update_many({fanout.PARENT_FIELD: "req-2"}, {"$set": {"docusign_send.claimed_at": stale}})
        copies = {c["guardian_user_id"]: c for c in await db[REQUESTS].find({fanout.PARENT_FIELD: "req-2"}, {"_id": 0})
                  .to_list(None)}
        assert set(copies) == {"mom", "dad"} and all(c["docusign_send"]["uncertain"] for c in copies.values()), copies
        await withhold(db, "mom")
        found_at_docusign(ds, copies["mom"], "env-mom")
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=NEWER + "3. New.\n", created_by="mgr",
                                expected_latest_version=2)
        created = len(ds.created)
        r = await (await as_("mgr")).post(send, json={})
        assert created_for(ds, created) == []   # nothing went on the newer text
        mom = await db[REQUESTS].find_one({"id": copies["mom"]["id"]}, {"_id": 0})
        assert mom["provider_envelope_id"] == "env-mom" and mom["docusign_send"]["uncertain"] == [], mom
        dad = await db[REQUESTS].find_one({"id": copies["dad"]["id"]}, {"_id": 0})
        assert not dad["provider_envelope_id"] and dad["docusign_send"]["uncertain"] == [], dad
        assert r.status_code == 200, r.text
        assert r.json()["docusign_send"]["guardian_copies_not_sent"] == 1, r.json()["docusign_send"]
        again = await (await as_("mgr")).post(send, json={})
        assert again.status_code == 409 and again.json()["detail"]["code"] == "agreement_text_changed", again.text
        assert created_for(ds, created) == []
    minor(scenario)


@pytest.mark.parametrize("first", ["mom", "dad"], ids=["mom_signed_first", "dad_signed_first"])
def test_copies_found_signed_count_the_first_signed_not_the_first_found(minor, ds, first):  # noqa: F811
    # CodeRabbit 4986753196 on #2117: a copy found at DocuSign kept no time of DocuSign's, only when it was recorded, so
    # of two copies found signed on one retry the first recorded counted, not the first signed, and the consent had no
    # completion time (version 1's day became the day it was read). Mom's copy is always recorded first here: her
    # account can't sign, so it is looked up before dad's.
    async def scenario(db, as_):
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        await db.users.update_one({"id": "mom"}, {"$set": {"account_status": "suspended"}})
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=NEWER + "3. New.\n", created_by="mgr",
                                expected_latest_version=2)
        at = {first: "2026-12-16T10:00:00Z", ({"mom", "dad"} - {first}).pop(): "2026-12-16T11:00:00Z"}
        for gid in ("mom", "dad"):
            found_at_docusign(ds, copies[gid], f"env-{gid}", status="completed", changed_at=at[gid])
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert r.status_code == 200, r.text
        consent = (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})).get(fanout.CONSENT_FIELD) or {}
        assert (consent.get("guardian_user_id"), consent.get("completed_at")) == (first, at[first]), consent
    minor(scenario)


@pytest.mark.parametrize("status", ["completed", "declined"])
def test_a_copy_a_send_finds_already_ended_is_settled_and_its_guardian_isnt_told_it_was_sent(minor, ds,  # noqa: F811
                                                                                            status):
    # Found in triage of CodeRabbit's review 6422230838 on #2117 (older than #2117): a verified guardian's unconfirmed
    # copy, found by the send that posts the other copies, was recorded with DocuSign's status, but only a copy looked
    # up was settled. One found signed never counted (no webhook comes for it again: it had no envelope id when one
    # came), and its guardian was told it was sent to sign.
    async def scenario(db, as_):
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        found_at_docusign(ds, copies["dad"], "env-dad", status=status, changed_at="2026-12-16T10:00:00Z")
        created = len(ds.created)
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert r.status_code == 200, r.text
        assert created_for(ds, created) == [copies["mom"]["id"]]
        dad = await db[REQUESTS].find_one({"id": copies["dad"]["id"]}, {"_id": 0})
        assert dad["provider_envelope_id"] == "env-dad" and dad["local_status"] == status, dad
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        if status == "completed":
            assert (draft.get(fanout.CONSENT_FIELD) or {}).get("guardian_user_id") == "dad", draft
            assert dad[fanout.ROLE_FIELD] == fanout.COUNTED, dad
        else:
            assert fanout.CONSENT_FIELD not in draft and dad[fanout.ROLE_FIELD] == fanout.VOIDED, dad
        assert await told_sent(db, new_id) == ["mom"]
    minor(scenario)


def test_a_guardian_withheld_for_the_student_gets_no_routed_copy_of_a_notice_to_a_minor_guardian(  # noqa: F811
        minor, ds, monkeypatch):
    # CodeRabbit's review 6422230838 on #2117 (guardian_envelopes.py:137-139): a guardian of the student who is a minor
    # themselves has their notices routed to their own guardians, and that routing reads the withholding for their own
    # profile only. So a guardian withheld for this student, who also stands for that minor guardian, was sent a copy
    # of a notice about this student's agreement.
    async def scenario(db, as_):
        monkeypatch.setenv("COMMS_FEATURES", ON + ",minor_sender_policy")
        await db.users.insert_many([user("teenmom", minor_status="minor_13_to_17"), user("gran"), user("gramps")])
        await link(db, "teenmom")
        await db.student_profiles.insert_one({"id": "sp-teenmom", "barn_id": BARN, "user_id": "teenmom",
                                              "linked_user_id": "teenmom", "minor_status": "minor_13_to_17"})
        for gid in ("gran", "gramps"):   # teenmom's own guardians
            await db.guardian_links.insert_one({"id": f"gl-{gid}", "barn_id": BARN, "student_profile_id": "sp-teenmom",
                                                "guardian_user_id": gid, "status": "active", "version": 1,
                                                "authority_scopes": ["DOCUMENT_SIGNATURE"]})
        await withhold(db, "gran")   # withheld from notices about sp-teen, not about sp-teenmom
        send = await second_request(db)
        r = await (await as_("mgr")).post(send, json={})
        assert r.status_code == 200, r.text
        assert await db[REQUESTS].count_documents({"id": fanout.child_id("req-2", "teenmom")}) == 1
        routed = await db.notifications.find({"guardian_copy_for": "teenmom", "event_id": "req-2"},
                                             {"_id": 0, "user_id": 1}).to_list(None)
        assert sorted(n["user_id"] for n in routed) == ["gramps"]   # routed as before, only never to gran
    minor(scenario)


def test_an_older_read_of_the_agreement_never_puts_back_the_copy_that_counted_before(minor):
    # CodeRabbit's architecture finding 3 on #2117: version 1 follows the copy that counts, rewritten when a read finds
    # it differs. A read holding the request from before the consent moved to an earlier copy, which read the record
    # after a newer read had rewritten version 1, found a difference and wrote the superseded signer and day back.
    async def scenario(db, as_):
        from core import agreement_amendments as amendments
        dad_at, mom_at = "2026-11-05T10:00:00+00:00", "2026-11-02T10:00:00+00:00"
        await sign_copy(db, "req-1", "dad", dad_at)
        assert (await propose(as_, db)).status_code == 200
        stale = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})   # read before mom's copy is heard
        await sign_copy(db, "req-1", "mom", mom_at)
        assert (await (await as_("mgr")).get(STAFF)).status_code == 200   # a newer read: version 1 is mom's
        v1 = (await db[AMENDMENTS].find_one({}, {"_id": 0}))["versions"][0]
        assert (v1["decided_by"], v1["effective_from"]) == ("mom", mom_at[:10]), v1
        await amendments._settle(db, stale, await amendments.record_for(db, stale))   # the older read goes on
        v1 = (await db[AMENDMENTS].find_one({}, {"_id": 0}))["versions"][0]
        assert (v1["decided_by"], v1["decided_at"], v1["effective_from"]) == ("mom", mom_at, mom_at[:10]), v1
    minor(scenario, counted=False)


def test_a_copy_whose_draft_cant_be_read_before_it_is_posted_is_taken_back(minor, ds, monkeypatch):  # noqa: F811
    # CodeRabbit 4986753185 on #2117: just before a copy is posted, once its attempt is written ahead, its draft is read
    # again. That read failing answered 500 and left the attempt on record as one that may have reached DocuSign,
    # though nothing was posted: a retry was refused as "being sent" for ten minutes, and the draft couldn't be voided.
    # The attempt is taken back now, and the send answers that it can be tried again; tried again, it goes.
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import PyMongoError

    async def scenario(db, as_):
        from core import agreement_amendments as amendments
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        real, reads = AsyncIOMotorCollection.find_one, []

        async def find_one(self, filter=None, *args, **kwargs):
            projection = kwargs.get("projection", args[0] if args else None) or {}
            if (filter or {}).get("id") == new_id and amendments.VOID_CLAIM in projection:
                reads.append(True)
                if len(reads) == 2:   # the first is before the copy's attempt; the second just before it is posted
                    raise PyMongoError("the draft couldn't be read")
            return await real(self, filter, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)
        send = f"/api/document-signatures/requests/{new_id}/docusign-send"
        created = len(ds.created)
        r = await answered((await as_("mgr")).post(send, json={}))
        assert len(reads) == 2 and len(ds.created) == created, r.text
        assert r.status_code == 503 and r.json()["detail"]["code"] == "request_not_checked", r.text
        copies = await db[REQUESTS].find({fanout.PARENT_FIELD: new_id}, {"_id": 0}).to_list(None)
        assert copies and all(not c["docusign_send"].get("uncertain") and c["docusign_send"].get("state") != "claimed"
                              for c in copies), copies
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", real)
        again = await (await as_("mgr")).post(send, json={})
        assert again.status_code == 200, again.text
        assert len(ds.created) == created + 2
    minor(scenario)


@pytest.mark.parametrize("dad", ["sent_now", "found_declined"])
def test_a_guardian_who_lost_standing_whose_copy_is_found_signed_is_told_only_that_it_cant_count(  # noqa: F811
        minor, ds, dad):
    # CodeRabbit 4986753198 on #2117, the lead's option (a): a copy only looked up is never announced as sent, but once
    # found it is settled as any other. So a guardian who lost standing since (here, a revoked link; never one withheld,
    # whom no notice reaches) and whose copy is found signed is told their signature can't count, as the webhook would
    # tell them, once. With every copy ended and none counted, staff are asked to decide.
    async def scenario(db, as_):
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        await revoke(db, "mom")
        found_at_docusign(ds, copies["mom"], "env-mom", status="completed", changed_at="2026-12-16T10:00:00Z")
        if dad == "found_declined":
            found_at_docusign(ds, copies["dad"], "env-dad", status="declined", changed_at="2026-12-16T11:00:00Z")
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert r.status_code == 200, r.text
        mom = await db[REQUESTS].find_one({"id": copies["mom"]["id"]}, {"_id": 0})
        assert (mom["provider_envelope_id"], mom["local_status"], mom[fanout.ROLE_FIELD]) == (
            "env-mom", "completed", fanout.NOT_COUNTED), mom

        async def not_counted():
            return sorted(n["user_id"] for n in await db.notifications.find(
                {"event_type": "document_request.guardian_signature_not_counted", "event_id": new_id},
                {"_id": 0}).to_list(None))
        assert await told_sent(db, new_id) == (["dad"] if dad == "sent_now" else [])
        assert await not_counted() == ["mom"]
        await fanout.settle(db, collection=REQUESTS, child=mom)   # settled again, as a repeated event does
        assert await not_counted() == ["mom"]
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert fanout.CONSENT_FIELD not in draft, draft
        assert draft.get(STAFF_ONLY) == ["signature_not_counted"] and "provider_attention" not in draft, draft   # staff's
        if dad == "found_declined":
            assert draft.get("guardian_attention") == "signed_without_current_guardian_link", draft
        else:   # dad's copy is still open
            assert "guardian_attention" not in draft and draft["local_status"] == "sent", draft
    minor(scenario)


# ------------------------------------------------------------------ the independent review of 4b20fafd..ad927777

@pytest.mark.parametrize("found", ["mom", "dad"])
def test_a_verified_guardians_copy_found_on_an_earlier_text_keeps_the_rest_from_going_on_a_newer_one(  # noqa: F811
        minor, ds, found):
    # The independent review of #2117, item 1: as the test of a copy found on an earlier text above, with every guardian
    # verified and able to sign. Such a copy's earlier attempt was found only while the copies were being posted, after
    # the check of what went, so the other guardian's copy was posted on the newer text, whichever came first.
    async def scenario(db, as_):
        send = await second_request(db)
        ds.create_result = RuntimeError("timed out")
        assert (await (await as_("mgr")).post(send, json={})).status_code == 502
        ds.create_result = None
        stale = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
        await db[REQUESTS].update_many({fanout.PARENT_FIELD: "req-2"}, {"$set": {"docusign_send.claimed_at": stale}})
        copies = {c["guardian_user_id"]: c for c in await db[REQUESTS].find({fanout.PARENT_FIELD: "req-2"}, {"_id": 0})
                  .to_list(None)}
        assert set(copies) == {"mom", "dad"} and all(c["docusign_send"]["uncertain"] for c in copies.values()), copies
        other = ({"mom", "dad"} - {found}).pop()
        found_at_docusign(ds, copies[found], f"env-{found}")
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=NEWER + "3. New.\n", created_by="mgr",
                                expected_latest_version=2)
        created = len(ds.created)
        r = await (await as_("mgr")).post(send, json={})
        assert created_for(ds, created) == []   # nothing went on the newer text
        recorded = await db[REQUESTS].find_one({"id": copies[found]["id"]}, {"_id": 0})
        assert recorded["provider_envelope_id"] == f"env-{found}" and recorded["docusign_send"]["uncertain"] == [], \
            recorded
        rest = await db[REQUESTS].find_one({"id": copies[other]["id"]}, {"_id": 0})
        assert not rest["provider_envelope_id"] and rest["docusign_send"]["uncertain"] == [], rest
        assert r.status_code == 200, r.text
        assert r.json()["docusign_send"]["guardian_copies_not_sent"] == 1, r.json()["docusign_send"]
        assert await told_sent(db, "req-2") == [found]   # a verified guardian whose copy went
        again = await (await as_("mgr")).post(send, json={})
        assert again.status_code == 409 and again.json()["detail"]["code"] == "agreement_text_changed", again.text
        assert created_for(ds, created) == []
    minor(scenario)


def test_a_copy_found_signed_by_a_send_that_stopped_is_counted_by_the_next_send(minor, ds, monkeypatch):  # noqa: F811
    # The independent review of #2117, item 2: a copy found already ended was settled only at the end of the send that
    # found it. A send that stopped after recording it left it unsettled for good: no webhook comes for it (it had no
    # envelope id when one came), and a later send counts it as sent, not found. Signed copies off. The next send
    # settles it. (A send stopped by its own check of the draft now records and settles what went itself: the lead's
    # change 3. An error that escapes still stops it here.)
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import PyMongoError

    async def scenario(db, as_):
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        found_at_docusign(ds, copies["mom"], "env-mom", status="completed", changed_at="2026-12-16T10:00:00Z")
        send = f"/api/document-signatures/requests/{new_id}/docusign-send"
        real = AsyncIOMotorCollection.update_one

        async def update_one(self, filter, update, *args, **kwargs):   # dad's copy, before he is sent: an error
            if filter.get("id") == copies["dad"]["id"] and "$setOnInsert" in update:
                raise PyMongoError("dad's copy couldn't be written")
            return await real(self, filter, update, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", update_one)
        with pytest.raises(PyMongoError):
            await (await as_("mgr")).post(send, json={})
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", real)
        mom = await db[REQUESTS].find_one({"id": copies["mom"]["id"]}, {"_id": 0})
        assert (mom["provider_envelope_id"], mom["local_status"]) == ("env-mom", "completed"), mom
        assert fanout.CONSENT_FIELD not in await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        again = await (await as_("mgr")).post(send, json={})
        assert again.status_code == 200, again.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        consent = draft.get(fanout.CONSENT_FIELD) or {}
        assert (consent.get("guardian_user_id"), consent.get("completed_at")) == ("mom", "2026-12-16T10:00:00Z"), draft
        assert draft["local_status"] == "completed", draft
        mom = await db[REQUESTS].find_one({"id": copies["mom"]["id"]}, {"_id": 0})
        assert mom[fanout.ROLE_FIELD] == fanout.COUNTED, mom
        dad = await db[REQUESTS].find_one({"id": copies["dad"]["id"]}, {"_id": 0})
        assert (dad.get(fanout.VOID_FIELD) or {}).get("state") == "voided", dad   # posted, then voided: mom's counts
        assert "mom" not in await told_sent(db, new_id)
    minor(scenario)


# ------------------------------------------------------------------ the lead's review of 5dcc52bf (7882430142)

def test_a_copy_whose_attempt_appears_after_the_lookup_is_only_looked_up_when_the_copies_disagree(  # noqa: F811
        minor, ds, monkeypatch):
    # The lead on #2117 (Y08): when the copies disagree, a copy left to post is only looked up, never posted, even one
    # met with an unconfirmed attempt of its own after the lookup before the loop. A fake writes that attempt in
    # between (one whose claim has gone stale, so this send may take it over), as no real send of these copies can in
    # that moment: a send that writes an attempt holds its claim, and this send is refused it.
    async def scenario(db, as_):
        send = await second_request(db)
        ds.create_result = RuntimeError("timed out")
        assert (await (await as_("mgr")).post(send, json={})).status_code == 502
        ds.create_result = None
        stale = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
        await db[REQUESTS].update_many({fanout.PARENT_FIELD: "req-2"}, {"$set": {"docusign_send.claimed_at": stale}})
        copies = {c["guardian_user_id"]: c for c in await db[REQUESTS].find({fanout.PARENT_FIELD: "req-2"}, {"_id": 0})
                  .to_list(None)}
        found_at_docusign(ds, copies["mom"], "env-mom")   # mom's copy went, on version 2
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=NEWER + "3. New.\n", created_by="mgr",
                                expected_latest_version=2)
        real, wrote = envelopes.send, []
        attempt = {**copies["dad"]["docusign_send"]["uncertain"][0], "attempt_id": "a-other", "claimed_at": stale}

        async def send_copy(db_, **kwargs):
            try:
                return await real(db_, **kwargs)
            except envelopes.SendRefused as refusal:
                if refusal.code == "copy_looked_up_only" and kwargs["doc"]["id"] == copies["dad"]["id"] and not wrote:
                    wrote.append(True)   # dad's copy, looked up and found absent: an attempt of its own appears now
                    await db[REQUESTS].update_one({"id": copies["dad"]["id"]}, {"$set": {
                        "docusign_send.state": "claimed", "docusign_send.claimed_at": stale,
                        "docusign_send.attempt_id": "a-other", "docusign_send.uncertain": [attempt]}})
                raise
        monkeypatch.setattr(envelopes, "send", send_copy)
        created = len(ds.created)
        r = await (await as_("mgr")).post(send, json={})
        assert wrote == [True]
        assert created_for(ds, created) == []   # dad's copy was only looked up again, never posted on version 3
        dad = await db[REQUESTS].find_one({"id": copies["dad"]["id"]}, {"_id": 0})
        assert not dad["provider_envelope_id"] and dad["docusign_send"]["uncertain"] == [], dad
        assert r.status_code == 200 and r.json()["docusign_send"]["guardian_copies_not_sent"] == 1, r.text
    minor(scenario)



@pytest.mark.parametrize("case", ["signed_before", "signed_after", "withholding_time_unknown", "signing_time_unknown",
                                  "reports_unreadable"])
def test_a_withheld_guardians_signature_counts_only_if_made_before_the_withholding_began(minor, monkeypatch, case):
    # The lead's ruling on #2117 (7882430142, change 1): a signature made while its guardian is withheld isn't
    # consent; one made before the withholding began still is (the owner, 7862882335). With either time unknown, or
    # the reports unreadable, it doesn't count; unreadable, it is checked again once they can be read.
    async def scenario(db, as_):
        from pymongo.errors import PyMongoError
        from core import safeguarding
        signed = "2026-12-16T10:00:00+00:00"
        if case != "reports_unreadable":
            await withhold(db, "mom", since=None if case == "withholding_time_unknown" else
                           "2026-12-16T12:00:00+00:00" if case in ("signed_before", "signing_time_unknown") else
                           "2026-12-16T08:00:00+00:00")
        real = safeguarding.guardian_notice_exception_periods
        if case == "reports_unreadable":
            async def unreadable(*args, **kwargs):
                raise PyMongoError("the reports couldn't be read")
            monkeypatch.setattr(safeguarding, "guardian_notice_exception_periods", unreadable)
        mom_copy = fanout.child_id("req-1", "mom")
        await db[REQUESTS].update_one({"id": mom_copy}, {"$set": {
            "status": "completed", "local_status": "completed", "provider_status": "completed",
            "provider_status_changed_at": signed, "provider_event_at": signed,
            # DocuSign's event gave no time for the completion: the time it was heard is not when it was signed
            **({"webhook_last_applied": {"status": "completed", "changed_at": None, "at": signed}}
               if case == "signing_time_unknown" else {})}})
        await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": mom_copy}, {"_id": 0}))
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        mom = await db[REQUESTS].find_one({"id": mom_copy}, {"_id": 0})
        if case == "signed_before":
            assert (parent.get(fanout.CONSENT_FIELD) or {}).get("guardian_user_id") == "mom", parent
            return
        assert fanout.CONSENT_FIELD not in parent, parent[fanout.CONSENT_FIELD]
        assert await db.notifications.count_documents(   # never told, as withheld
            {"user_id": "mom", "event_type": "document_request.guardian_signature_not_counted"}) == 0
        if case != "reports_unreadable":
            assert mom[fanout.ROLE_FIELD] == fanout.NOT_COUNTED, mom
            return
        # Nothing is concluded while the reports can't be read: the copy waits, marked, and the sweep settles it again.
        assert mom[fanout.ROLE_FIELD] == fanout.OPEN and mom[fanout.WITHHELD_CHECK]["state"] == "unread", mom
        monkeypatch.setattr(safeguarding, "guardian_notice_exception_periods", real)
        earlier = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        await db[REQUESTS].update_one({"id": mom_copy}, {"$set": {f"{fanout.WITHHELD_CHECK}.at": earlier}})
        assert await fanout.sweep_pending_voids(db, collection=REQUESTS) == 1
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert (parent.get(fanout.CONSENT_FIELD) or {}).get("guardian_user_id") == "mom", parent   # not withheld
        assert fanout.WITHHELD_CHECK not in await db[REQUESTS].find_one({"id": mom_copy}, {"_id": 0})
    minor(scenario, counted=False)


def test_a_withheld_guardians_copy_found_still_open_is_voided_at_docusign(minor, ds):  # noqa: F811
    # The lead's ruling on #2117 (change 1): a withheld guardian's copy that a retry finds still open can't be signed
    # as consent any more, so it is voided at DocuSign, as settlement voids an open copy. Their guardian isn't told.
    async def scenario(db, as_):
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        await withhold(db, "mom", since="2026-12-16T08:00:00+00:00")
        found_at_docusign(ds, copies["mom"], "env-mom")   # sent, and still open
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert r.status_code == 200, r.text
        mom = await db[REQUESTS].find_one({"id": copies["mom"]["id"]}, {"_id": 0})
        assert mom["provider_envelope_id"] == "env-mom", mom
        assert (mom.get(fanout.VOID_FIELD) or {}).get("state") == "voided", mom
        assert minor.void_reasons.get("env-mom") == fanout.WITHHELD_VOID_REASON, minor.void_reasons
        assert "mom" not in await told_sent(db, new_id)
        # A send's finding it open is an event of its own, so this void (and its email) never dates the report (the
        # owner's decision on Q4), and it never ends the request: dad's copy went on this send, and stays open.
        await voided_at_docusign(db, mom["id"])
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "sent" and await fanout.ended(db, collection=REQUESTS, parent=draft) is None
    minor(scenario)


@pytest.mark.parametrize("dad", ["found_signed", "none_there"])
def test_an_unconfirmed_copy_is_looked_up_before_a_send_is_refused_for_its_text(minor, ds, dad):  # noqa: F811
    # The lead on #2117 (7882430142, change 2; the independent review's item 3): mom's copy went on version 2; dad's
    # send timed out, with an attempt that may have reached DocuSign; the text then moved to version 3. Every retry was
    # refused for the changed text before dad's copy was looked up, and no webhook ever finds a copy with no envelope
    # id, so dad's signature never counted. It is looked up first now, and nothing is posted on version 3 either way.
    async def scenario(db, as_):
        send = await second_request(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        assert (await (await as_("mgr")).post(send, json={})).status_code == 200   # mom's copy went
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        ds.create_result = RuntimeError("timed out")
        assert (await (await as_("mgr")).post(send, json={})).status_code == 502   # dad's: outcome unknown
        ds.create_result = None
        stale = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
        await db[REQUESTS].update_many({fanout.PARENT_FIELD: "req-2"}, {"$set": {"docusign_send.claimed_at": stale}})
        dad_copy = await db[REQUESTS].find_one({"id": fanout.child_id("req-2", "dad")}, {"_id": 0})
        assert dad_copy["docusign_send"]["uncertain"] and not dad_copy["provider_envelope_id"], dad_copy
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=NEWER + "3. New.\n", created_by="mgr",
                                expected_latest_version=2)
        if dad == "found_signed":
            found_at_docusign(ds, dad_copy, "env-dad", status="completed", changed_at="2026-12-16T10:00:00Z")
        lookups, created = len(ds.lookups), len(ds.created)
        r = await (await as_("mgr")).post(send, json={})
        assert dad_copy["id"] in ds.lookups[lookups:], ds.lookups
        assert created_for(ds, created) == []   # nothing on version 3
        after = await db[REQUESTS].find_one({"id": dad_copy["id"]}, {"_id": 0})
        assert after["docusign_send"]["uncertain"] == [], after
        if dad == "found_signed":
            assert after["provider_envelope_id"] == "env-dad", after
            assert r.status_code == 200, r.text
            parent = await db[REQUESTS].find_one({"id": "req-2"}, {"_id": 0})
            assert (parent.get(fanout.CONSENT_FIELD) or {}).get("guardian_user_id") == "dad", parent
        else:
            assert not after["provider_envelope_id"], after
            assert r.status_code == 409 and r.json()["detail"]["code"] == "agreement_text_changed", r.text
    minor(scenario)


@pytest.mark.parametrize("stop", ["void_under_way", "draft_unreadable"])
def test_a_send_stopped_after_a_copy_went_still_records_tells_and_audits_that_copy(minor, ds, monkeypatch, stop):
    # The lead on #2117 (7882430142, change 3): a send stopped before its next copy (a void of the draft under way, or
    # the draft unreadable) once a copy had gone left that copy off the draft's record: its guardian wasn't told, the
    # send wasn't audited, and it answered as if nothing went. The copy that went is recorded, told and audited now,
    # and the copies stopped are answered as not sent.
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import PyMongoError

    async def scenario(db, as_):
        from core import agreement_amendments as amendments
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        real, reads = AsyncIOMotorCollection.find_one, []

        async def find_one(self, filter=None, *args, **kwargs):
            projection = kwargs.get("projection", args[0] if args else None) or {}
            if (filter or {}).get("id") == new_id and amendments.VOID_CLAIM in projection:
                reads.append(True)
                if len(reads) == 3:   # the second copy's check, once the first copy went (its two checks before)
                    if stop == "draft_unreadable":
                        raise PyMongoError("the draft couldn't be read")
                    now = datetime.now(timezone.utc).isoformat()
                    await db[REQUESTS].update_one({"id": new_id}, {"$set": {
                        amendments.VOID_CLAIM: {"id": "v-1", "at": now, "by_user_id": "mgr2"}}})
            return await real(self, filter, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)
        created = len(ds.created)
        r = await answered((await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                                   json={}))
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", real)
        went = created_for(ds, created)
        assert len(reads) == 3 and len(went) == 1, (reads, went)
        first = (await db[REQUESTS].find_one({"id": went[0]}, {"_id": 0}))["guardian_user_id"]
        assert r.status_code == 200, r.text
        counts = r.json()["docusign_send"]
        assert (counts["guardian_copies_sent"], counts["guardian_copies_not_sent"]) == (1, 1), counts
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft[fanout.FANOUT_FIELD]["sent_user_ids"] == [first] and draft["local_status"] == "sent", draft
        assert await told_sent(db, new_id) == [first]
        assert await db.audit_log.count_documents({"action": "document_request.docusign_sent_to_guardians",
                                                   "resource_id": new_id}) == 1
    minor(scenario)


@pytest.mark.parametrize("reports", ["readable", "unreadable"])
def test_a_proposed_changes_notice_never_reaches_a_guardian_withheld_for_the_student(minor, monkeypatch, reports):
    # The lead on #2117 (7882430142, change 4): a proposal's notices (tell_signer) were written without leaving out the
    # guardians withheld for this student from routing, as guardian_envelopes._notify does. A deciding guardian who is
    # a minor has notices routed to their own guardians, so one withheld for this student was told of the change.
    # When who is withheld can't be read, nobody is told, as _notify does.
    async def scenario(db, as_):
        from pymongo.errors import PyMongoError
        from core import agreement_amendments as amendments
        from core import safeguarding
        monkeypatch.setenv("COMMS_FEATURES", ON + ",minor_sender_policy")
        await db.users.insert_many([user("teenmom", minor_status="minor_13_to_17"), user("gran"), user("gramps")])
        await link(db, "teenmom")
        await db.student_profiles.insert_one({"id": "sp-teenmom", "barn_id": BARN, "user_id": "teenmom",
                                              "linked_user_id": "teenmom", "minor_status": "minor_13_to_17"})
        for gid in ("gran", "gramps"):   # teenmom's own guardians
            await db.guardian_links.insert_one({"id": f"gl-{gid}", "barn_id": BARN, "student_profile_id": "sp-teenmom",
                                                "guardian_user_id": gid, "status": "active", "version": 1,
                                                "authority_scopes": ["DOCUMENT_SIGNATURE"]})
        await withhold(db, "gran")   # withheld from notices about sp-teen, not about sp-teenmom
        assert (await propose(as_, db)).status_code == 200
        if reports == "readable":
            routed = await db.notifications.find({"guardian_copy_for": "teenmom", "event_id": "req-1"},
                                                 {"_id": 0, "user_id": 1}).to_list(None)
            assert sorted(n["user_id"] for n in routed) == ["gramps"]   # routed as before, only never to gran
            return
        import sys
        await db.notifications.delete_many({})
        real, calls = safeguarding.guardian_notice_exceptions, []

        async def unreadable_for_the_notices(*args, **kwargs):   # only the notices' own read fails
            if sys._getframe(1).f_code.co_name == "tell_signer":
                calls.append(True)
                raise PyMongoError("the reports couldn't be read")
            return await real(*args, **kwargs)
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", unreadable_for_the_notices)
        request = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        told = await amendments.tell_signer(db, request=request, number=2)
        assert await db.notifications.count_documents({"event_type": "document_request.amendment_proposed"}) == 0
        assert told is False and calls == [True]
    minor(scenario)


def test_version_1_keeps_its_day_when_the_copy_that_counts_has_no_completion_time(minor):
    # The lead on #2117 (7882430142, change 5): version 1 follows the copy that counts, and with no completion time
    # on the consent, it took the time it was read: so a record made before version 1 named its copy had its signed
    # agreement moved to today on its first read. With no completion time, version 1 keeps its own day and time.
    async def scenario(db, as_):
        from core import agreement_lifecycle as al
        assert (await propose(as_, db)).status_code == 200
        record = await db[AMENDMENTS].find_one({}, {"_id": 0})
        v1 = record["versions"][0]
        assert v1["effective_from"] == MOM_SIGNED_AT[:10], v1
        # A record from before version 1 named its copy, and a consent with no completion time.
        await db[AMENDMENTS].update_one({"id": record["id"]}, {"$unset": {"versions.0.counted_copy": ""}})
        await db[REQUESTS].update_one({"id": "req-1"}, {"$unset": {"guardian_consent.completed_at": ""}})
        assert (await (await as_("mgr")).get(STAFF)).status_code == 200
        after = (await db[AMENDMENTS].find_one({}, {"_id": 0}))["versions"][0]
        assert (after["effective_from"], after["decided_at"]) == (v1["effective_from"], v1["decided_at"]), after
        assert (after["decided_by"], after["counted_copy"]) == ("mom", fanout.child_id("req-1", "mom")), after
        assert after["terms_hash"] == al.terms_hash(after) == v1["terms_hash"], after
    minor(scenario)


def test_a_void_that_stalled_past_its_claim_cant_end_a_draft_a_send_has_taken_over(  # noqa: F811
        minor, ds, monkeypatch):
    # The lead on #2117 (7882430142, change 6): a void of a guardian draft read "no copy out", then stalled past its
    # 120-second claim; a send took the draft over and began posting copies; the void then woke and ended the draft
    # as not sent, with a copy out. A send taking over a stale void claim now clears it, so that void can't commit.
    import threading
    from motor.motor_asyncio import AsyncIOMotorCollection

    async def scenario(db, as_):
        from core import agreement_amendments as amendments
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        send_url = f"/api/document-signatures/requests/{new_id}/docusign-send"
        posted, release, sends, stalled = threading.Event(), threading.Event(), [], []
        real_create = envelopes.create_envelope

        def create(env, body, timeout=30):   # the send's first copy is being posted, and waits there
            if not posted.is_set():
                posted.set()
                release.wait(10)
            return real_create(env, body, timeout)
        monkeypatch.setattr(envelopes, "create_envelope", create)
        real_find = AsyncIOMotorCollection.find

        def find(self, filter=None, *args, **kwargs):
            cursor = real_find(self, filter, *args, **kwargs)
            projection = (args[0] if args else kwargs.get("projection")) or {}
            if (filter or {}).get(fanout.PARENT_FIELD) == new_id and "docusign_send.uncertain" in projection \
                    and not stalled:
                stalled.append(True)

                class Stalls:   # the void reads its copies (none out), then stalls past its claim
                    async def to_list(self_, length=None):
                        rows = await cursor.to_list(length)
                        old = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()
                        await db[REQUESTS].update_one({"id": new_id}, {"$set": {f"{amendments.VOID_CLAIM}.at": old}})
                        sends.append(asyncio.ensure_future((await as_("mgr")).post(send_url, json={})))
                        for _ in range(1000):
                            if posted.is_set():
                                break
                            await asyncio.sleep(0.01)
                        return rows
                return Stalls()
            return cursor
        monkeypatch.setattr(AsyncIOMotorCollection, "find", find)
        created = len(ds.created)
        void = await (await as_("mgr2")).post(f"{STAFF}/2/void-draft")
        monkeypatch.setattr(AsyncIOMotorCollection, "find", real_find)
        release.set()
        sent = await sends[0]
        assert stalled and posted.is_set()
        assert void.status_code == 409, void.text   # the send took the draft over: the stalled void can't end it
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "sent" and amendments.VOID_CLAIM not in draft, draft
        assert sent.status_code == 200 and len(ds.created) == created + 2, sent.text
    minor(scenario)


# ------------------------------------------------------------------ the independent review of 5dcc52bf..67f07952

def _report(rid, opened, *, closed=None, outcome=None, restored=None):
    """A protected report about mom naming the student: open from ``opened``, closed with ``outcome`` at ``closed``,
    and restored by a lead at ``restored`` (December 2026, at 09:00 UTC)."""
    at = (lambda day: f"2026-12-{day:02d}T09:00:00+00:00")
    return {"id": rid, "barn_id": BARN, "student_profile_id": "sp-teen", "about_user_id": "mom",
            "guardian_notice_exception": True, "status": "closed" if closed else "open", "created_at": at(opened),
            "closed_at": at(closed) if closed else None, "outcome": outcome,
            **({"guardian_restored_at": at(restored)} if restored else {})}


COPY_MADE = "2026-12-01T00:00:00+00:00"   # mom's copy, made (and sent) before any of these reports
WITHHOLDINGS = [   # (case, the reports when she signs, the reports at a later settle, the day she signs, counts)
    ("restored_then_withheld_again", [_report("r1", 2)],
     [_report("r1", 2, closed=5, outcome="substantiated", restored=10), _report("r2", 12)], 3, False),
    ("closed_unsubstantiated", [_report("r1", 2)], [_report("r1", 2, closed=5, outcome="unsubstantiated")], 3, False),
    ("withdrawn", [_report("r1", 2)], [_report("r1", 2, closed=5, outcome="withdrawn")], 3, False),
    ("overlapping", [_report("r1", 2)], [_report("r1", 2, closed=6, outcome="unsubstantiated"), _report("r2", 4)], 3,
     False),
    ("between_two_withholdings", [_report("r1", 2, closed=5, outcome="substantiated", restored=10)],
     [_report("r1", 2, closed=5, outcome="substantiated", restored=10), _report("r2", 12)], 11, True),
]


@pytest.mark.parametrize("case, when_signed, later, signed_on, counts", WITHHOLDINGS, ids=[c[0] for c in WITHHOLDINGS])
def test_a_signature_made_under_any_withholding_never_counts_whatever_the_reports_say_later(  # noqa: F811
        minor, case, when_signed, later, signed_on, counts):
    # The independent review of 5dcc52bf..67f07952 on #2117, finding 1: the withholding start was read only from the
    # reports withholding the guardian now. So a signature made under a withholding that was later closed, withdrawn or
    # restored counted on the next settle, even with the guardian withheld again since. A signature is judged against
    # every withholding period of the guardian for the student, at the time DocuSign says it was made. Each case is
    # settled as she signs, and again after the reports change (the independent review of round 5: a later settle, as
    # a webhook for dad's copy runs one), and she is never told.
    async def scenario(db, as_):
        mom_copy = fanout.child_id("req-1", "mom")
        await db[REQUESTS].update_one({"id": mom_copy}, {"$set": {"created_at": COPY_MADE}})   # before the reports

        async def counted():
            parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
            mom = await db[REQUESTS].find_one({"id": mom_copy}, {"_id": 0})
            if counts:
                assert (parent.get(fanout.CONSENT_FIELD) or {}).get("guardian_user_id") == "mom", parent
            else:
                assert fanout.CONSENT_FIELD not in parent, parent[fanout.CONSENT_FIELD]
                assert mom[fanout.ROLE_FIELD] == fanout.NOT_COUNTED, mom
            assert await told_not_counted(db, "mom") == 0, case
        await db.safeguarding_reports.insert_many([dict(r) for r in when_signed])
        await sign_copy(db, "req-1", "mom", f"2026-12-{signed_on:02d}T10:00:00+00:00")
        await counted()
        await db.safeguarding_reports.delete_many({})
        await db.safeguarding_reports.insert_many([dict(r) for r in later])
        dad = await db[REQUESTS].find_one({"id": fanout.child_id("req-1", "dad")}, {"_id": 0})
        await fanout.settle(db, collection=REQUESTS, child=dad)
        await counted()
    minor(scenario, counted=False)


@pytest.mark.parametrize("guardian", ["withheld_is_voided", "not_withheld_stays_open"])
def test_a_copy_found_open_while_the_reports_cant_be_read_is_settled_once_they_can_be(  # noqa: F811
        minor, ds, monkeypatch, guardian):
    # The independent review of 5dcc52bf..67f07952 on #2117, finding 3: a retry voids a withheld guardian's copy it
    # finds still open, but when who is withheld couldn't be read there, the copy was recorded open and nothing ever
    # came back to it. It is marked now; while the reports still can't be read it keeps the mark; once they can and
    # show its guardian withheld, the sweep voids it with the neutral reason; a guardian not withheld only loses the
    # mark (the independent review of round 5: each is checked here; another guardian counting first is
    # test_a_withheld_copy_voided_as_another_guardian_counts_is_voided_with_the_neutral_reason).
    import sys
    from pymongo.errors import PyMongoError

    async def scenario(db, as_):
        from core import safeguarding
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        if guardian == "withheld_is_voided":
            await withhold(db, "mom", since="2026-12-16T08:00:00+00:00")
        else:
            await revoke(db, "mom")   # looked up only, as not verified now, but withheld by nothing
        found_at_docusign(ds, copies["mom"], "env-mom")   # sent, and still open
        real = safeguarding.guardian_notice_exceptions

        async def unreadable_for_the_lookup(*args, **kwargs):   # the send's own check of who is withheld works
            if sys._getframe(1).f_code.co_name == "fan_out":
                raise PyMongoError("the reports couldn't be read")
            return await real(*args, **kwargs)
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", unreadable_for_the_lookup)
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert r.status_code == 200, r.text
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", real)
        mom = await db[REQUESTS].find_one({"id": copies["mom"]["id"]}, {"_id": 0})
        assert mom["provider_envelope_id"] == "env-mom" and "env-mom" not in minor.voided, mom   # not voided yet
        assert mom[fanout.WITHHELD_CHECK]["state"] == "unread", mom

        async def sweep_later():
            earlier = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
            await db[REQUESTS].update_one({"id": copies["mom"]["id"]},
                                          {"$set": {f"{fanout.WITHHELD_CHECK}.at": earlier}})
            await fanout.sweep_pending_voids(db, collection=REQUESTS)
            return earlier, await db[REQUESTS].find_one({"id": copies["mom"]["id"]}, {"_id": 0})

        async def unreadable(*args, **kwargs):
            raise PyMongoError("the reports couldn't be read")
        real_periods = safeguarding.guardian_notice_exception_periods
        monkeypatch.setattr(safeguarding, "guardian_notice_exception_periods", unreadable)
        earlier, mom = await sweep_later()   # still unreadable: it keeps its mark, checked again later
        assert mom[fanout.WITHHELD_CHECK]["state"] == "unread" and mom[fanout.WITHHELD_CHECK]["at"] > earlier, mom
        assert fanout.VOID_FIELD not in mom and "env-mom" not in minor.voided, mom
        monkeypatch.setattr(safeguarding, "guardian_notice_exception_periods", real_periods)
        _, mom = await sweep_later()
        assert fanout.WITHHELD_CHECK not in mom, mom
        if guardian == "withheld_is_voided":
            assert (mom.get(fanout.VOID_FIELD) or {}).get("state") == "voided" and "env-mom" in minor.voided, mom
            assert minor.void_reasons["env-mom"] == fanout.WITHHELD_VOID_REASON, minor.void_reasons
        else:   # only loses the mark
            assert fanout.VOID_FIELD not in mom and "env-mom" not in minor.voided, mom
            assert mom["local_status"] not in fanout.TERMINAL, mom
        assert "mom" not in await told_sent(db, new_id)
    minor(scenario)


def test_an_abandoned_void_of_a_withheld_copy_never_stops_the_other_guardians_copies(  # noqa: F811
        minor, ds, monkeypatch):
    # The independent review of 5dcc52bf..67f07952 on #2117, finding 4: a void that keeps failing is handed to staff
    # (void_abandoned), which ends the request, as it should once a copy counted. A withheld guardian's copy is voided
    # before any counts, so its abandoned void refused every later send as "every copy has ended" while dad's copy was
    # still to go. Before any consent it only flags the request now; once a copy counted, it ends it as before.
    async def scenario(db, as_):
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        await withhold(db, "mom", since="2026-12-16T08:00:00+00:00")
        found_at_docusign(ds, copies["mom"], "env-mom")   # sent, and still open: voided, which keeps failing

        def void_fails(env, envelope_id, *, reason, timeout=15):
            raise RuntimeError("DocuSign said no")
        monkeypatch.setattr(envelopes, "void_envelope", void_fails)
        monkeypatch.setattr(fanout, "VOID_MAX_ATTEMPTS", 1)
        monkeypatch.setattr(fanout, "VOID_RETRY_DELAYS", (0.01, 0.01))
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})   # dad's copy can't go on this send
        send = f"/api/document-signatures/requests/{new_id}/docusign-send"
        r = await (await as_("mgr")).post(send, json={})
        assert r.status_code == 200, r.text
        mom = await db[REQUESTS].find_one({"id": copies["mom"]["id"]}, {"_id": 0})
        assert (mom.get(fanout.VOID_FIELD) or {}).get("state") == "abandoned", mom
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft.get(STAFF_ONLY) == ["void_abandoned"] and "guardian_attention" not in draft, draft   # staff are told
        assert "provider_attention" not in draft, draft   # for staff, never the guardians' own page
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        created = len(ds.created)
        again = await (await as_("mgr")).post(send, json={})
        assert again.status_code == 200, again.text
        assert created_for(ds, created) == [copies["dad"]["id"]]
    minor(scenario)


@pytest.mark.parametrize("fails", ["nothing", "the_signed_copy_retry", "the_sweep", "one_copy_in_the_sweep"])
def test_the_hourly_signed_copy_retry_also_runs_the_guardian_copy_sweep(monkeypatch, fails):
    # The independent review of 5dcc52bf..67f07952 on #2117, finding 2: a signature checked while who is withheld
    # couldn't be read (and a void that didn't finish) was settled again only by the sweep after some later DocuSign
    # webhook, which may not come for days. The hourly signed-copy retry runs that sweep too, after its own pass,
    # whatever that pass meets, and a failure of either is logged and marks the job, never stopping the loop. The pass
    # is run here as the loop runs it (the independent review of round 5: this test read the loop's source before). A
    # copy whose settle fails is a failure of the run too, though the sweep goes on past it (round 6 review, finding 8).
    import asyncio
    import inspect
    from core import background_jobs, docusign_signed_copies, guardian_envelopes, lifespan, runtime_state
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
    calls, marked = [], []

    async def retry_due(db):
        calls.append("signed copy retry")
        if fails == "the_signed_copy_retry":
            raise RuntimeError("the retry failed")
        return {}

    async def sweep(db, *, collection, failed=None):
        calls.append(("guardian sweep", collection))
        if fails == "the_sweep":
            raise RuntimeError("the sweep failed")
        if fails == "one_copy_in_the_sweep" and failed is not None:
            failed.append(fanout.child_id("req-1", "dad"))   # its settle failed; the sweep settled the rest
        return 1
    monkeypatch.setattr(docusign_signed_copies, "retry_due", retry_due)
    monkeypatch.setattr(guardian_envelopes, "sweep_pending_voids", sweep)
    monkeypatch.setattr(runtime_state, "mark_job_failure", marked.append)
    asyncio.run(lifespan._docusign_signed_copy_retry_pass(object()))
    assert calls == ["signed copy retry", ("guardian sweep", DOCUMENT_REQUESTS_COLLECTION)], calls
    assert marked == ([] if fails == "nothing" else ["docusign_signed_copy_retry"]), marked
    loop = inspect.getsource(lifespan.register_lifecycle)
    loop = loop[loop.index("async def _docusign_signed_copy_retry_loop():"):]
    assert "await _docusign_signed_copy_retry_pass(db)" in loop[:loop.index("await asyncio.sleep(60 * 60)")], loop
    spec = next(j for j in background_jobs.JOBS if j.name == "docusign_signed_copy_retry")
    assert "guardian" in spec.purpose and "DISABLE_DOCUSIGN_SIGNED_COPY_RETRY" in spec.purpose, spec.purpose



# ------------------------------------------------------------------ the independent review of round 5 (to 42633b36)

NOT_COUNTED_EVENT = "document_request.guardian_signature_not_counted"


async def my_documents(as_, uid):
    """The guardian's own documents page (My Documents), by request id."""
    r = await (await as_(uid)).get("/api/owner-portal/documents")
    assert r.status_code == 200, r.text
    return {d["id"]: d for d in r.json()["documents"]}


def staff_sees(*rows):
    """What paperwork review (staff only) says of these requests of one agreement."""
    from core import paperwork_review
    template = {"id": "tpl-1", "document_type": "boarding_facility_services_agreement",
                "display_name": "Boarding agreement", "version": 1}
    item = paperwork_review.match([template], list(rows), {"tpl-1": 1}, "minor_13_to_17", datetime.now(timezone.utc))
    return {code: (item.get("uncertainty_messages") or {}).get(code) for code in item["uncertain"]}


async def told_not_counted(db, uid):
    return await db.notifications.count_documents({"user_id": uid, "event_type": NOT_COUNTED_EVENT})


@pytest.mark.parametrize("ended", ["closed_unsubstantiated", "restored_by_a_lead"])
def test_a_guardian_whose_signature_fell_in_a_withholding_is_never_told_and_staff_are_flagged(minor, ended):
    # The independent review of round 5 on #2117, finding 1: a signature that falls in a withholding period doesn't
    # count, but once the guardian was no longer withheld (the report closed, or a lead restored them), the next settle
    # told them "signature not counted ... you are not currently a verified guardian": false, and dated by when they
    # were let back in. Such a guardian is never told; staff are flagged as for any signature that doesn't count.
    async def scenario(db, as_):
        await db[REQUESTS].update_one({"id": fanout.child_id("req-1", "mom")}, {"$set": {"created_at": COPY_MADE}})
        await db.safeguarding_reports.insert_one(_report("r1", 2))   # withholds mom from Dec 2
        await sign_copy(db, "req-1", "mom", "2026-12-03T10:00:00+00:00")
        assert await told_not_counted(db, "mom") == 0   # withheld now
        at = (lambda day: f"2026-12-{day:02d}T09:00:00+00:00")
        await db.safeguarding_reports.update_one({"id": "r1"}, {"$set": {
            "status": "closed", "closed_at": at(5),
            **({"outcome": "unsubstantiated"} if ended == "closed_unsubstantiated" else
               {"outcome": "substantiated", "guardian_restored_at": at(10)})}})
        dad_copy = fanout.child_id("req-1", "dad")
        await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": dad_copy}, {"_id": 0}))
        assert await told_not_counted(db, "mom") == 0   # no longer withheld, and still never told
        await db[REQUESTS].update_one({"id": dad_copy}, {"$set": {"status": "declined", "local_status": "declined"}})
        await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": dad_copy}, {"_id": 0}))
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert fanout.CONSENT_FIELD not in parent, parent
        assert parent.get("guardian_attention") == "signed_without_current_guardian_link", parent   # staff decide
        assert await told_not_counted(db, "mom") == 0
        # ... on a screen of their own: neither guardian's page shows it (the independent review of round 6, finding 3)
        assert parent.get(STAFF_ONLY) == ["signature_not_counted"] and "provider_attention" not in parent, parent
        for guardian in ("mom", "dad"):
            card = (await my_documents(as_, guardian))["req-1"]
            assert card["provider_attention"] is False and STAFF_ONLY not in card, card
        assert "guardian_signature_not_counted" in staff_sees(parent)
    minor(scenario, counted=False)


def test_a_withheld_copy_voided_as_another_guardian_counts_is_voided_with_the_neutral_reason(minor, ds,  # noqa: F811
                                                                                            monkeypatch):
    # The independent review of round 5 on #2117, finding 3: a withheld guardian's copy, found open while the reports
    # couldn't be read, was marked for its neutral void in the same settle that recorded dad's consent, but voided from
    # the copies as read before that mark, so DocuSign told her "Another guardian signed this agreement.".
    import sys
    from pymongo.errors import PyMongoError

    async def scenario(db, as_):
        from core import safeguarding
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        await withhold(db, "mom", since="2026-12-16T08:00:00+00:00")
        found_at_docusign(ds, copies["mom"], "env-mom")
        real = safeguarding.guardian_notice_exceptions

        async def unreadable_for_the_lookup(*args, **kwargs):
            if sys._getframe(1).f_code.co_name == "fan_out":
                raise PyMongoError("the reports couldn't be read")
            return await real(*args, **kwargs)
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", unreadable_for_the_lookup)
        assert (await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                                json={})).status_code == 200
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", real)
        assert (await db[REQUESTS].find_one({"id": copies["mom"]["id"]}))[fanout.WITHHELD_CHECK]["state"] == "unread"
        await sign_copy(db, new_id, "dad", datetime.now(timezone.utc).isoformat())   # before the sweep comes back
        parent = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert (parent.get(fanout.CONSENT_FIELD) or {}).get("guardian_user_id") == "dad", parent
        assert minor.void_reasons.get("env-mom") == fanout.WITHHELD_VOID_REASON, minor.void_reasons
    minor(scenario)


def test_a_copy_sent_before_its_guardian_was_withheld_is_voided_neutrally_once_another_guardian_signs(minor):
    # The independent review of round 5 on #2117, finding 2: a copy sent before the guardian was withheld stayed open,
    # and once another guardian signed it was voided with "Another guardian signed this agreement.", which DocuSign shows
    # its recipient. Another guardian's signature, an event of its own, voids it with the neutral reason (the owner's
    # decision on Q4: only unrelated events void it), and the void changes nothing on the request it completed.
    async def scenario(db, as_):
        mom = await db[REQUESTS].find_one({"id": fanout.child_id("req-1", "mom")}, {"_id": 0})
        await withhold(db, "mom", since=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat())
        await sign_copy(db, "req-1", "dad", datetime.now(timezone.utc).isoformat())
        before = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert (before.get(fanout.CONSENT_FIELD) or {}).get("guardian_user_id") == "dad", before
        after = await db[REQUESTS].find_one({"id": mom["id"]}, {"_id": 0})
        assert (after.get(fanout.VOID_FIELD) or {}).get("state") == "voided", after
        assert minor.void_reasons.get(mom["provider_envelope_id"]) == fanout.WITHHELD_VOID_REASON, minor.void_reasons
        await voided_at_docusign(db, mom["id"])
        assert await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0}) == before   # the void changed nothing on it
        assert await db.notifications.count_documents({"user_id": "mom", "event_type": {"$in": [
            "document_request.guardian_signed", NOT_COUNTED_EVENT]}}) == 0
    minor(scenario, counted=False)


@pytest.mark.parametrize("dad", ["declined_before", "still_open"])
def test_a_report_alone_never_voids_a_copy_or_changes_the_request_its_cards_or_any_notice(minor, dad):
    # The independent review of round 6 on #2117, finding 1 (the owner's decision on Q4, "only on unrelated events"):
    # the sweep voided a
    # withheld guardian's open copy at its next pass, minutes after the report, and DocuSign emails the void. With dad's
    # copy declined, the request then turned declined on both guardians' My Documents at that moment too. Her copy now
    # stays open, whatever runs after the report (the sweep, hourly or after any webhook; a settle of another copy),
    # and nobody is sent a notice. (With a change waiting for the guardians, her card does lose it while she is withheld:
    # a question for the lead, the independent review of round 7, finding 2; this test has no change waiting.)
    async def scenario(db, as_):
        dad_copy, mom_copy = fanout.child_id("req-1", "dad"), fanout.child_id("req-1", "mom")
        if dad == "declined_before":
            await db[REQUESTS].update_one({"id": dad_copy}, {"$set": {"status": "declined", "local_status": "declined"}})
            await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": dad_copy}, {"_id": 0}))
        seen = {g: (await my_documents(as_, g))["req-1"] for g in ("mom", "dad")}
        notices = await db.notifications.find({}, {"_id": 0}).sort("id", 1).to_list(None)
        request = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        envelope = (await db[REQUESTS].find_one({"id": mom_copy}))["provider_envelope_id"]
        await withhold(db, "mom", since=datetime.now(timezone.utc).isoformat())
        assert await fanout.sweep_pending_voids(db, collection=REQUESTS) == 0
        await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": dad_copy}, {"_id": 0}))
        mom = await db[REQUESTS].find_one({"id": mom_copy}, {"_id": 0})
        assert envelope not in minor.voided and fanout.VOID_FIELD not in mom and mom["local_status"] == "sent", mom
        assert await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0}) == request
        assert {g: (await my_documents(as_, g))["req-1"] for g in ("mom", "dad")} == seen
        assert await db.notifications.find({}, {"_id": 0}).sort("id", 1).to_list(None) == notices   # nobody told
    minor(scenario, counted=False)


@pytest.mark.parametrize("period", ["ended_before_the_copy", "overlaps_the_copy"])
def test_a_withholding_that_ended_before_the_copy_existed_never_holds_back_its_signature(minor, period):
    # The independent review of round 5 on #2117, finding 4: every past withholding period applied, also one that
    # ended before the copy existed, so with DocuSign giving no completion time a guardian cleared long before lost a
    # valid consent (round 4 counted it). A period that ended before the copy's own creation can't hold its signature;
    # one that overlaps the copy's life, with no completion time, still fails closed.
    async def scenario(db, as_):
        mom_copy = fanout.child_id("req-1", "mom")
        await db[REQUESTS].update_one({"id": mom_copy}, {"$set": {"created_at": "2026-12-01T00:00:00+00:00"}})
        await db.safeguarding_reports.insert_one({
            **_report("r0", 1, closed=5, outcome="unsubstantiated"), "created_at": "2026-11-01T09:00:00+00:00",
            "closed_at": "2026-11-02T09:00:00+00:00" if period == "ended_before_the_copy" else
            "2026-12-05T09:00:00+00:00"})
        at = "2026-12-16T10:00:00+00:00"
        await db[REQUESTS].update_one({"id": mom_copy}, {"$set": {   # DocuSign gave no time for the completion
            "status": "completed", "local_status": "completed", "provider_status": "completed",
            "provider_status_changed_at": at, "provider_event_at": at,
            "webhook_last_applied": {"status": "completed", "changed_at": None, "at": at}}})
        await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": mom_copy}, {"_id": 0}))
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        if period == "ended_before_the_copy":
            assert (parent.get(fanout.CONSENT_FIELD) or {}).get("guardian_user_id") == "mom", parent
        else:
            assert fanout.CONSENT_FIELD not in parent, parent[fanout.CONSENT_FIELD]
        assert await told_not_counted(db, "mom") == 0
    minor(scenario, counted=False)


def test_an_abandoned_void_always_flags_staff_even_as_a_consent_lands(minor, ds, monkeypatch):  # noqa: F811
    # The independent review of round 5 on #2117, finding 6: an abandoned void flagged the request in two writes, one
    # for a request with a consent and one for one without. A consent landing between them made both miss: no flag, and
    # the copy's void read final (abandoned), so staff were never told. The flag is one write now.
    from motor.motor_asyncio import AsyncIOMotorCollection

    async def scenario(db, as_):
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        await withhold(db, "mom", since="2026-12-16T08:00:00+00:00")
        found_at_docusign(ds, copies["mom"], "env-mom")   # open: voided, which keeps failing

        def void_fails(env, envelope_id, *, reason, timeout=15):
            raise RuntimeError("DocuSign said no")
        monkeypatch.setattr(envelopes, "void_envelope", void_fails)
        monkeypatch.setattr(fanout, "VOID_MAX_ATTEMPTS", 1)
        monkeypatch.setattr(fanout, "VOID_RETRY_DELAYS", (0.01, 0.01))
        real, landed = AsyncIOMotorCollection.update_one, []

        async def update_one(self, filter, update, *args, **kwargs):
            result = await real(self, filter, update, *args, **kwargs)
            if filter.get("id") == new_id and STAFF_ONLY in str(update) and not landed:
                landed.append(True)   # another guardian's consent lands just after the first flag write
                await real(self, {"id": new_id}, {"$set": {fanout.CONSENT_FIELD: {
                    "guardian_user_id": "dad", "row_id": copies["dad"]["id"], "order_key": "0"}}})
            return result
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", update_one)
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", real)
        assert r.status_code == 200, r.text
        assert landed == [True]
        mom = await db[REQUESTS].find_one({"id": copies["mom"]["id"]}, {"_id": 0})
        assert (mom.get(fanout.VOID_FIELD) or {}).get("state") == "abandoned", mom
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft.get(STAFF_ONLY) == ["void_abandoned"], draft   # staff are told, whichever came first
    minor(scenario)


def test_a_copy_whose_settle_fails_never_stops_the_sweep_for_the_rest(minor, monkeypatch, caplog):  # noqa: F811
    # The independent review of round 5 on #2117, finding 7: the guardian copies' sweep settled its rows one after
    # another with nothing around each, so one whose settle raised ended every pass there, and was first again on the
    # next. Each row is settled on its own now; a failure is logged by id and listed for the hourly job. Whichever row
    # the sweep reads first fails here, so this needs no row order, and nothing may escape the sweep (the independent
    # review of round 6: this test swallowed an escaping error, and two rows of equal sort keys fixed the order).
    async def scenario(db, as_):
        await second_request(db)
        assert (await (await as_("mgr")).post("/api/document-signatures/requests/req-2/docusign-send",
                                                json={})).status_code == 200
        copies = [fanout.child_id("req-1", "dad"), fanout.child_id("req-2", "dad")]
        for copy in copies:
            await db[REQUESTS].update_one({"id": copy}, {"$set": {
                fanout.WITHHELD_CHECK: {"state": "unread", "at": _ago(5)}}})
        real, settled = fanout.settle, []

        async def settle(db_, *, collection, child, **kwargs):
            settled.append(child["id"])
            if len(settled) == 1:
                raise RuntimeError("this one can't be settled")
            return await real(db_, collection=collection, child=child, **kwargs)
        monkeypatch.setattr(fanout, "settle", settle)
        failed = []
        assert await fanout.sweep_pending_voids(db, collection=REQUESTS, failed=failed) == 2
        assert sorted(settled) == sorted(copies) and failed == settled[:1], (settled, failed)
        assert fanout.WITHHELD_CHECK not in await db[REQUESTS].find_one({"id": settled[1]}, {"_id": 0})   # settled
        assert fanout.WITHHELD_CHECK in await db[REQUESTS].find_one({"id": settled[0]}, {"_id": 0})   # tried again
        assert settled[0] in caplog.text and "can't be settled" not in caplog.text   # logged by id, never its message
    minor(scenario, counted=False)


# ------------------------------------------------------------------ the independent review of round 6 (to faaa2d10)

def _ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def test_a_stale_void_reclaimed_after_its_guardian_is_withheld_is_voided_neutrally(minor):
    # The independent review of round 6 on #2117, finding 6: mom's consent counted and dad's copy's void was claimed,
    # then the process stopped before DocuSign voided it. Dad was withheld before the sweep reclaimed it, and the
    # reclaimed void told him "Another guardian signed this agreement.": only a void marked for a withheld guardian was
    # neutral. The reason is chosen as the void runs, from who is withheld then.
    async def scenario(db, as_):
        dad = fanout.child_id("req-1", "dad")
        envelope = (await db[REQUESTS].find_one({"id": dad}))["provider_envelope_id"]
        minor.void_reasons.pop(envelope, None)
        await db[REQUESTS].update_one({"id": dad}, {"$set": {
            fanout.VOID_FIELD: {"state": "voiding", "at": _ago(10), "attempts": 1}}})   # stopped mid-void
        await withhold(db, "dad", since=_ago(2))
        assert await fanout.sweep_pending_voids(db, collection=REQUESTS) == 1
        assert minor.void_reasons.get(envelope) == fanout.WITHHELD_VOID_REASON, minor.void_reasons
        copy = await db[REQUESTS].find_one({"id": dad}, {"_id": 0})
        assert copy[fanout.VOID_FIELD]["state"] == "voided" and copy[fanout.VOID_FIELD].get("why") == fanout.WITHHELD_VOID, \
            copy   # recorded as a withheld guardian's void
    minor(scenario)


SIGNED_EVENT = "document_request.guardian_signed"


@pytest.mark.parametrize("withheld", ["when_she_signed", "after_she_signed"])
def test_a_signature_that_cant_count_is_never_told_once_its_guardian_was_withheld(minor, withheld):
    # The independent review of round 6 on #2117, finding 4: a signature that fails the guardian check for another
    # reason (her link revoked, say as a protective step) never had its withholding checked, so the first settle after
    # the report closed told her "signature not counted", dating the close. Whether she is told is judged by when she
    # signed: withheld then, or at any time since, she never is.
    async def scenario(db, as_):
        mom = fanout.child_id("req-1", "mom")
        await db[REQUESTS].update_one({"id": mom}, {"$set": {"created_at": COPY_MADE}})
        opened = 2 if withheld == "when_she_signed" else 4   # she signs on Dec 3
        await db.safeguarding_reports.insert_one(_report("r1", opened))
        await revoke(db, "mom")
        await sign_copy(db, "req-1", "mom", "2026-12-03T10:00:00+00:00")
        assert await told_not_counted(db, "mom") == 0   # withheld now
        await db.safeguarding_reports.update_one({"id": "r1"}, {"$set": {
            "status": "closed", "outcome": "unsubstantiated", "closed_at": "2026-12-05T09:00:00+00:00"}})
        dad = fanout.child_id("req-1", "dad")
        await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": dad}, {"_id": 0}))
        assert await told_not_counted(db, "mom") == 0   # the report has closed, and she is still never told
        await db[REQUESTS].update_one({"id": dad}, {"$set": {"status": "declined", "local_status": "declined"}})
        await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": dad}, {"_id": 0}))
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent.get("guardian_attention") == "signed_without_current_guardian_link", parent   # staff decide
        assert await told_not_counted(db, "mom") == 0
    minor(scenario, counted=False)


def test_a_guardian_who_lost_standing_and_was_never_withheld_is_told_her_signature_cant_count(minor):
    # The other side of the test above: nothing withholds mom, so she is told as she signs.
    async def scenario(db, as_):
        await revoke(db, "mom")
        await sign_copy(db, "req-1", "mom", datetime.now(timezone.utc).isoformat())
        assert await told_not_counted(db, "mom") == 1
    minor(scenario, counted=False)


def test_a_guardian_withheld_when_another_guardian_signed_is_never_told_it_was_signed(minor, monkeypatch):
    # The independent review of round 6 on #2117, finding 5: dad signed while mom was withheld, and she rightly wasn't
    # told. Her copy's void kept failing, so the sweep settled the request again on each pass, and the first pass after
    # the report closed told her "signed by another guardian", dated by that pass. Judged by when he signed, she never is.
    async def scenario(db, as_):
        await withhold(db, "mom", since=_ago(10))

        def void_fails(env, envelope_id, *, reason, timeout=15):
            raise RuntimeError("DocuSign unreachable")
        monkeypatch.setattr(envelopes, "void_envelope", void_fails)
        monkeypatch.setattr(fanout, "VOID_RETRY_DELAYS", (0.01, 0.01))
        await sign_copy(db, "req-1", "dad", datetime.now(timezone.utc).isoformat())
        mom = fanout.child_id("req-1", "mom")
        assert (await db[REQUESTS].find_one({"id": mom}))[fanout.VOID_FIELD]["state"] == "void_failed"
        assert await db.notifications.count_documents({"user_id": "mom", "event_type": SIGNED_EVENT}) == 0
        await db.safeguarding_reports.update_one({"id": "sg-mom"}, {"$set": {
            "status": "closed", "outcome": "unsubstantiated", "closed_at": datetime.now(timezone.utc).isoformat()}})
        await db[REQUESTS].update_one({"id": mom}, {"$set": {f"{fanout.VOID_FIELD}.at": _ago(5)}})
        assert await fanout.sweep_pending_voids(db, collection=REQUESTS) == 1   # the void is tried again
        assert await db.notifications.count_documents({"user_id": "mom", "event_type": SIGNED_EVENT}) == 0
    minor(scenario, counted=False)



def test_an_abandoned_void_after_a_consent_is_shown_to_staff_and_never_on_a_guardians_page(minor, monkeypatch):
    # The independent review of round 6 on #2117, findings 3 and 7: a void DocuSign never did is handed to staff. The
    # flag was provider_attention, which My Documents shows every named guardian as "Needs attention" on the agreement,
    # while the only staff screen reading it skipped a completed request. It is staff's own flag now, which paperwork
    # review shows whatever the request's state.
    async def scenario(db, as_):
        def void_fails(env, envelope_id, *, reason, timeout=15):
            raise RuntimeError("DocuSign said no")
        monkeypatch.setattr(envelopes, "void_envelope", void_fails)
        monkeypatch.setattr(fanout, "VOID_MAX_ATTEMPTS", 1)
        monkeypatch.setattr(fanout, "VOID_RETRY_DELAYS", (0.01, 0.01))
        await sign_copy(db, "req-1", "mom", MOM_SIGNED_AT)
        dad = await db[REQUESTS].find_one({"id": fanout.child_id("req-1", "dad")}, {"_id": 0})
        assert dad[fanout.VOID_FIELD]["state"] == "abandoned", dad
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent["local_status"] == "completed" and parent["guardian_attention"] == "void_abandoned", parent
        assert parent.get(STAFF_ONLY) == ["void_abandoned"] and "provider_attention" not in parent, parent
        for guardian in ("mom", "dad"):
            card = (await my_documents(as_, guardian))["req-1"]
            assert card["status"] == "completed" and card["provider_attention"] is False, card
        assert staff_sees(parent).get("guardian_copy_not_voided") == (
            "A guardian’s copy couldn’t be cancelled at DocuSign. Void it there."), staff_sees(parent)
    minor(scenario, counted=False)


def test_an_older_staff_flag_on_a_guardian_request_never_reaches_a_guardians_own_page(minor):
    # Requests flagged before this change carry provider_attention. A request sent to each guardian has no envelope of
    # its own, so on it the flag was only ever staff's: My Documents never shows it. An adult's request still does.
    async def scenario(db, as_):
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"provider_attention": True}})
        await db[REQUESTS].insert_one(request_row(rid="req-other", subject_user_id="other",
                                                  required_signer_user_ids=["other"], provider_attention=True))
        for guardian in ("mom", "dad"):
            assert (await my_documents(as_, guardian))["req-1"]["provider_attention"] is False
        assert (await my_documents(as_, "other"))["req-other"]["provider_attention"] is True
    minor(scenario)


WAIVER = "minor_participant_liability_waiver"


async def waiver_sent_to_both(db):
    """req-w: the teen's waiver, which a rider must have, sent to mom and dad (one copy each). Its paperwork review, by
    the member's own route, reads this guardian request through the teen's student profile."""
    await db.users.update_one({"id": "teen"}, {"$set": {"student_profile_id": "sp-teen", "minor_status": "minor_13_to_17"}})
    await db.account_memberships.insert_one({"user_id": "teen", "barn_id": BARN, "role": "rider",
                                             "membership_status": "active"})
    await db.document_templates.insert_one({"id": "tpl-w", "barn_id": BARN, "version": 1, "status": "active",
                                            "document_type": WAIVER, "display_name": "Waiver",
                                            "required_for_roles": ["rider"], "requires_guardian_signature": True})
    parent = request_row(rid="req-w", template_id="tpl-w", document_type=WAIVER, display_name="Waiver",
                         subject_user_id=None, subject_student_profile_id="sp-teen", minor_status="minor_13_to_17",
                         signer_roles=["guardian", "subject"], required_signer_user_ids=["mom", "dad"], status="sent",
                         local_status="sent", guardian_fanout={"guardian_user_ids": ["mom", "dad"],
                                                               "sent_user_ids": ["mom", "dad"], "mode": "sandbox"})
    await db[REQUESTS].insert_one(parent)
    for gid in ("mom", "dad"):
        await db[REQUESTS].insert_one({**fanout.child_row(parent, gid, [gid]), "provider_envelope_id": f"env-w-{gid}",
                                       "status": "sent", "local_status": "sent"})


async def review_answer(db, reader):
    """GET /paperwork-review/teen, read by ``reader``."""
    from routes.paperwork_review import build_router
    person = await db.users.find_one({"id": reader}, {"_id": 0})
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=lambda: person), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
        return await api.get("/api/paperwork-review/teen")


async def reviewed(db, reader):
    """The waiver's item in that review."""
    r = await review_answer(db, reader)
    assert r.status_code == 200, r.text
    return next(i for i in r.json()["items"] if i["document_type"] == WAIVER)


def staff_codes(item):
    return {code: (item.get("uncertainty_messages") or {}).get(code) for code in item["uncertain"]
            if code.startswith("guardian_")}


@pytest.mark.parametrize("state", ["open", "ended", "completed", "flagged_before_this_change"])
def test_paperwork_review_shows_a_guardian_request_staff_must_look_at_whatever_its_state(minor, monkeypatch, state):
    # The independent review of round 6 on #2117, finding 3: paperwork review read the flag only for a request still
    # draft, sent or viewed. Through the member's own review (its route, the barn's scope, the teen's student profile),
    # never a row made by hand (the independent review of round 7: this test called match() on one). A request flagged
    # before this change carries only guardian_attention, as main writes it, and is shown too.
    async def scenario(db, as_):
        await waiver_sent_to_both(db)
        if state == "flagged_before_this_change":
            await db[REQUESTS].update_one({"id": "req-w"}, {"$set": {
                "guardian_attention": "signed_without_current_guardian_link", "provider_attention": True}})
        elif state == "completed":   # mom's consent counts; dad's copy's void DocuSign never does
            def void_fails(env, envelope_id, *, reason, timeout=15):
                raise RuntimeError("DocuSign said no")
            monkeypatch.setattr(envelopes, "void_envelope", void_fails)
            monkeypatch.setattr(fanout, "VOID_MAX_ATTEMPTS", 1)
            monkeypatch.setattr(fanout, "VOID_RETRY_DELAYS", (0.01, 0.01))
            await sign_copy(db, "req-w", "mom", _ago(5))
        else:   # mom, withheld, signs: it can't count
            await withhold(db, "mom", since=_ago(60))
            await sign_copy(db, "req-w", "mom", _ago(30))
            if state == "ended":
                dad = fanout.child_id("req-w", "dad")
                await db[REQUESTS].update_one({"id": dad}, {"$set": {"status": "declined", "local_status": "declined"}})
                await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": dad}, {"_id": 0}))
        parent = await db[REQUESTS].find_one({"id": "req-w"}, {"_id": 0})
        assert parent["local_status"] == ("completed" if state == "completed" else "sent"), parent
        shown = staff_codes(await reviewed(db, "mgr"))
        code = "guardian_copy_not_voided" if state == "completed" else "guardian_signature_not_counted"
        assert set(shown) == {code} and shown[code], shown
    minor(scenario, counted=False)


def test_a_staff_reader_who_is_a_guardian_on_the_request_never_reads_its_staff_flags(minor):
    # The independent review of round 7 on #2117, its finding 6: a guardian who is also barn staff could read her own
    # flag (set as she signed while withheld) through the staff list, a request's page and paperwork review, which
    # tells her she is withheld. A staff reader who is a guardian on the request, or of its student, never reads its
    # staff flags; staff who aren't still do.
    async def scenario(db, as_):
        await waiver_sent_to_both(db)
        await withhold(db, "mom", since=_ago(60))
        await sign_copy(db, "req-w", "mom", _ago(30))
        # Both are staff here too. Mom, withheld, reads no paperwork review of the teen at all (core/student_reach.py);
        # dad, who isn't, reads it without the flag.
        await db.users.update_many({"id": {"$in": ["mom", "dad"]}}, {"$set": {"role": "barn_manager"}})
        for reader, sees in (("mgr", True), ("mom", False), ("dad", False)):
            listed = (await (await as_(reader)).get("/api/document-signatures/requests")).json()["requests"]
            row = next(r for r in listed if r["id"] == "req-w")
            one = (await (await as_(reader)).get("/api/document-signatures/requests/req-w")).json()
            for shown in (row, one):
                assert (shown.get(STAFF_ONLY) == ["signature_not_counted"]) is sees, (reader, shown)
            if reader != "mom":
                assert bool(staff_codes(await reviewed(db, reader))) is sees, reader
        assert (await review_answer(db, "mom")).status_code == 404
    minor(scenario, counted=False)


async def voided_at_docusign(db, copy_id):
    """DocuSign's 'voided' status for the copy lands, and is settled as the webhook settles it."""
    await db[REQUESTS].update_one({"id": copy_id}, {"$set": {"status": "voided", "local_status": "voided",
                                                             "provider_status": "voided"}})
    await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": copy_id}, {"_id": 0}))


def test_a_withheld_guardians_void_never_ends_the_request_so_the_other_guardian_still_gets_a_copy(minor, ds):
    # The independent review of round 6 on #2117, finding 2: with mom's the only copy out, her void ended the request,
    # which read "voided" as a staff void does, so a send to dad was refused (409 copies_ended) and staff had to make a
    # new request. Her void never ends it now: it stays open, and dad's copy goes once it can.
    async def scenario(db, as_):
        send = await second_request(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})   # dad's copy can't go yet: no row of his
        ds.create_result = RuntimeError("timed out")   # mom's goes, but DocuSign never confirms it
        await (await as_("mgr")).post(send, json={})
        ds.create_result = None
        mom_copy = fanout.child_id("req-2", "mom")
        await db[REQUESTS].update_one({"id": mom_copy}, {"$set": {"docusign_send.claimed_at": _ago(11)}})
        rows = await db[REQUESTS].find({fanout.PARENT_FIELD: "req-2"}, {"_id": 0}).to_list(None)
        assert [r["guardian_user_id"] for r in rows] == ["mom"] and rows[0]["docusign_send"]["uncertain"], rows
        await withhold(db, "mom", since=_ago(5))
        found_at_docusign(ds, rows[0], "env-mom-2")   # it went before she was withheld, and is still open
        await (await as_("mgr")).post(send, json={})   # a retry finds it open: the lead's change 1 voids it
        assert minor.void_reasons.get("env-mom-2") == fanout.WITHHELD_VOID_REASON, minor.void_reasons
        await voided_at_docusign(db, mom_copy)
        parent = await db[REQUESTS].find_one({"id": "req-2"}, {"_id": 0})
        assert parent["local_status"] == "sent" and "guardian_attention" not in parent, parent   # never ended by it
        assert await fanout.ended(db, collection=REQUESTS, parent=parent) is None
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        created = len(ds.created)
        again = await (await as_("mgr")).post(send, json={})
        assert again.status_code == 200, again.text
        assert created_for(ds, created) == [fanout.child_id("req-2", "dad")]
    minor(scenario)



def test_a_notice_is_never_written_for_a_guardian_withheld_now_whoever_asks_for_it(minor):
    # _notify's own guard (HLF-115, C48), behind each caller's: settle now leaves out of its notices any guardian
    # withheld since the signing (the independent review of round 6, findings 4 and 5), so its tests no longer reach
    # this guard. It is pinned here on its own.
    async def scenario(db, as_):
        await withhold(db, "dad", since=_ago(1))
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        await fanout._notify(db, user_ids=["mom", "dad"], parent=parent, event="guardian_signed",
                             title="Boarding agreement: signed by another guardian", summary="Signed.")
        told = await db.notifications.find({"event_type": SIGNED_EVENT, "event_id": "req-1"}, {"_id": 0}).to_list(None)
        assert sorted(n["user_id"] for n in told) == ["mom"], told
    minor(scenario, counted=False)



# ------------------------------------------------------------------ the independent review of round 7 (to b813a0b0)

def test_a_staff_flag_that_a_valid_consent_settles_is_cleared(minor):
    # The independent review of round 7 on #2117, finding 4 (its probe 3): mom, withheld, signed, and staff were
    # flagged. Dad then signed, and his consent counts, so the request is complete with nothing left to decide, yet the
    # flag stayed, and paperwork review said "Staff decide what happens next" on the matched agreement for good.
    async def scenario(db, as_):
        await withhold(db, "mom", since=_ago(60))
        await sign_copy(db, "req-1", "mom", _ago(30))
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent.get(STAFF_ONLY) == ["signature_not_counted"], parent
        await sign_copy(db, "req-1", "dad", _ago(10))
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert (parent.get(fanout.CONSENT_FIELD) or {}).get("guardian_user_id") == "dad", parent
        assert not parent.get(STAFF_ONLY), parent   # resolved: nothing left for staff
        assert not [code for code in staff_sees(parent) if code.startswith("guardian_")], staff_sees(parent)
    minor(scenario, counted=False)


def test_every_reason_staff_are_flagged_for_is_kept_and_each_clears_on_its_own(minor, ds, monkeypatch):  # noqa: F811
    # The same review, finding 4: the flag held one value, so a void DocuSign never did and a signature that can't
    # count hid each other while the request was open. It holds each reason now; a void's reason clears once its copy
    # has ended at DocuSign (staff voided it there), and the other stays.
    async def scenario(db, as_):
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        await withhold(db, "mom", since="2026-12-16T08:00:00+00:00")
        found_at_docusign(ds, copies["mom"], "env-mom")   # found open: voided, which keeps failing

        def void_fails(env, envelope_id, *, reason, timeout=15):
            raise RuntimeError("DocuSign said no")
        monkeypatch.setattr(envelopes, "void_envelope", void_fails)
        monkeypatch.setattr(fanout, "VOID_MAX_ATTEMPTS", 1)
        monkeypatch.setattr(fanout, "VOID_RETRY_DELAYS", (0.01, 0.01))
        assert (await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                                json={})).status_code == 200
        await revoke(db, "dad")
        await sign_copy(db, new_id, "dad", datetime.now(timezone.utc).isoformat())   # can't count: dad lost standing
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert sorted(draft.get(STAFF_ONLY) or []) == ["signature_not_counted", "void_abandoned"], draft
        assert {"guardian_copy_not_voided", "guardian_signature_not_counted"} <= set(staff_sees(draft)), staff_sees(draft)
        await voided_at_docusign(db, copies["mom"]["id"])   # staff voided it in DocuSign
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft.get(STAFF_ONLY) == ["signature_not_counted"], draft
    minor(scenario)


async def ends(db, how):
    """The report about mom ends: closed unsubstantiated, or closed substantiated and then restored by a lead."""
    now = datetime.now(timezone.utc).isoformat()
    await db.safeguarding_reports.update_one({"id": "sg-mom"}, {"$set": {
        "status": "closed", "closed_at": now, **({"outcome": "unsubstantiated"} if how == "closed" else
                                                 {"outcome": "substantiated", "guardian_restored_at": now})}})


async def her_copy_found_open_and_voided(as_, db, ds, send, copy_id):  # noqa: F811
    """Mom's copy, whose send timed out, is found open by a retry once she is withheld, and voided."""
    await db[REQUESTS].update_one({"id": copy_id}, {"$set": {"docusign_send.claimed_at": _ago(11)}})
    copy = await db[REQUESTS].find_one({"id": copy_id}, {"_id": 0})
    await withhold(db, "mom", since=_ago(5))
    found_at_docusign(ds, copy, "env-mom-2")
    await (await as_("mgr")).post(send, json={})
    await voided_at_docusign(db, copy_id)


@pytest.mark.parametrize("dad, end", [("never_linked", "closed"), ("never_linked", "restored"),
                                      ("has_no_email", "closed")])
def test_with_no_copy_left_a_withheld_void_flags_staff_and_a_send_once_the_report_ends_gives_her_a_new_copy(  # noqa: F811
        minor, ds, dad, end):
    # The independent review of round 7 on #2117, finding 1 (its probes 1 and 1b): when no other guardian could be sent
    # a copy (dad never linked to the student, or with no email), a withheld guardian's void left the request "sent"
    # for good: no copy open, nothing for staff, and once the report ended, Send answered "1 copy sent" (or 409) and
    # sent nothing, as her voided copy counted as sent. Staff are flagged now, and a send once she is a verified
    # guardian again gives her a new copy, on a new envelope.
    async def scenario(db, as_):
        if dad == "never_linked":
            await revoke(db, "dad")
        send = await second_request(db)
        if dad == "has_no_email":
            await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        ds.create_result = RuntimeError("timed out")
        await (await as_("mgr")).post(send, json={})
        ds.create_result = None
        mom_copy = fanout.child_id("req-2", "mom")
        assert [r["guardian_user_id"] for r in await db[REQUESTS].find({fanout.PARENT_FIELD: "req-2"}).to_list(None)] \
            == ["mom"]
        await her_copy_found_open_and_voided(as_, db, ds, send, mom_copy)
        assert minor.void_reasons.get("env-mom-2") == fanout.WITHHELD_VOID_REASON, minor.void_reasons
        parent = await db[REQUESTS].find_one({"id": "req-2"}, {"_id": 0})
        assert parent["local_status"] == "sent" and "guardian_attention" not in parent, parent   # never ended by her void
        assert parent.get(STAFF_ONLY) == ["no_copy_open"], parent
        assert "guardian_copy_none_open" in staff_sees(parent), staff_sees(parent)
        await ends(db, end)
        created = len(ds.created)
        again = await (await as_("mgr")).post(send, json={})
        assert again.status_code == 200, again.text
        assert created_for(ds, created) == [mom_copy]
        copy = await db[REQUESTS].find_one({"id": mom_copy}, {"_id": 0})
        assert copy["provider_envelope_id"] not in (None, "env-mom-2") and copy["local_status"] == "sent", copy
        assert [h["envelope_id"] for h in copy.get(fanout.COPY_HISTORY, [])] == ["env-mom-2"], copy
        assert "no_copy_open" not in ((await db[REQUESTS].find_one({"id": "req-2"}))[STAFF_ONLY] or [])
        # A document manager who isn't a safeguarding lead never reads why her copy was renewed (the lead on #2117 at
        # ecd49964, point 3): the history says "guardian_withheld".
        read = await (await as_("mgr")).get(f"/api/document-signatures/requests/{mom_copy}")
        assert read.status_code == 200, read.text
        assert fanout.COPY_HISTORY not in read.json() and fanout.WITHHELD_CHECK not in read.json(), read.json()
    minor(scenario)


@pytest.mark.parametrize("dad", ["no_copy", "a_copy_never_sendable"])
def test_a_draft_whose_only_open_copy_was_a_withheld_guardians_can_be_voided_and_a_new_change_proposed(  # noqa: F811
        minor, ds, dad):
    # The same review, finding 1 (its probes 2 and 2b): an approved change's draft whose only copy that went was a
    # withheld guardian's, voided, read "sent" for good: staff's void was refused (a copy has an envelope) and every new
    # proposal was refused ("waiting to be signed"). Dad's copy there was never made (his link ended first), or was a
    # row that could never go (he was no longer a guardian). Staff are flagged, and can end the draft now.
    async def scenario(db, as_):
        if dad == "no_copy":
            assert (await propose(as_, db)).status_code == 200
            new_id = (await decide(as_, "mom")).json()["new_request_id"]
            await revoke(db, "dad")
            ds.create_result = RuntimeError("timed out")
            await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
            ds.create_result = None
        else:
            new_id, _ = await unconfirmed_draft(as_, db, ds)
            await revoke(db, "dad")   # his copy is only looked up, and none is there: a row that never goes
        send = f"/api/document-signatures/requests/{new_id}/docusign-send"
        await her_copy_found_open_and_voided(as_, db, ds, send, fanout.child_id(new_id, "mom"))
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "sent" and draft.get(STAFF_ONLY) == ["no_copy_open"], draft
        void = await (await as_("mgr")).post(f"{STAFF}/2/void-draft")
        assert void.status_code == 200, void.text
        assert (await db[REQUESTS].find_one({"id": new_id}))["local_status"] == "voided"
        await ends(db, "closed")
        assert (await propose(as_, db)).status_code == 200
    minor(scenario)


def test_a_copy_found_open_while_the_reports_cant_be_read_is_judged_by_when_it_was_found(minor, ds,  # noqa: F811
                                                                                       monkeypatch):
    # The independent review of round 7 on #2117, finding 3 (its probe 4): a copy found open while the reports couldn't
    # be read was judged, once they could, by who is withheld then. So a report made after the lookup had the next
    # sweep void it, and DocuSign's email followed the report, not the send. It is judged by when it was found: nothing
    # withheld mom then, so her copy stays open, also after a sweep that still couldn't read them refreshed the mark.
    import sys
    from pymongo.errors import PyMongoError

    async def scenario(db, as_):
        from core import safeguarding
        new_id, copies = await unconfirmed_draft(as_, db, ds)
        await revoke(db, "mom")   # only looked up, as not verified now; nothing withholds her
        found_at_docusign(ds, copies["mom"], "env-mom")
        real = safeguarding.guardian_notice_exceptions

        async def unreadable_for_the_lookup(*args, **kwargs):
            if sys._getframe(1).f_code.co_name == "fan_out":
                raise PyMongoError("the reports couldn't be read")
            return await real(*args, **kwargs)
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", unreadable_for_the_lookup)
        await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", real)
        mom = await db[REQUESTS].find_one({"id": copies["mom"]["id"]}, {"_id": 0})
        assert mom[fanout.WITHHELD_CHECK]["state"] == "unread", mom
        await withhold(db, "mom", since=datetime.now(timezone.utc).isoformat())   # a report, made after the lookup

        async def unreadable(*args, **kwargs):
            raise PyMongoError("the reports couldn't be read")
        real_periods = safeguarding.guardian_notice_exception_periods
        monkeypatch.setattr(fanout, "VOID_BACKOFF_SECONDS", 0)   # each sweep takes the mark as it stands
        monkeypatch.setattr(safeguarding, "guardian_notice_exception_periods", unreadable)
        assert await fanout.sweep_pending_voids(db, collection=REQUESTS) == 1   # still unreadable: the mark is refreshed
        monkeypatch.setattr(safeguarding, "guardian_notice_exception_periods", real_periods)
        assert await fanout.sweep_pending_voids(db, collection=REQUESTS) == 1   # read now, and judged by when found
        mom = await db[REQUESTS].find_one({"id": copies["mom"]["id"]}, {"_id": 0})
        assert "env-mom" not in minor.voided and fanout.VOID_FIELD not in mom, (minor.voided, mom)
        assert fanout.WITHHELD_CHECK not in mom and mom["local_status"] not in fanout.TERMINAL, mom   # settled, open
    minor(scenario)


def test_a_draft_is_not_voided_while_a_signature_on_it_is_still_being_checked(minor, ds, monkeypatch):  # noqa: F811
    # The lead on #2117 at ecd49964, point 1: a guardian who isn't withheld signs the draft's only copy out while the
    # reports can't be read, so settle marks it unread and records no consent. The draft still read "sent", staff could
    # void it (copies_ended: a completed copy isn't "out"), and once the reports could be read the consent's write
    # skipped the voided request, so a signature that would have counted was thrown away. The void is refused while a
    # copy is completed with no consent recorded and nothing for staff (guardian_attention).
    from pymongo.errors import PyMongoError

    async def scenario(db, as_):
        from core import safeguarding
        assert (await propose(as_, db)).status_code == 200
        new_id = (await decide(as_, "mom")).json()["new_request_id"]
        sent = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})
        assert sent.status_code == 200, sent.text
        dad_copy, mom_copy = fanout.child_id(new_id, "dad"), fanout.child_id(new_id, "mom")
        await db[REQUESTS].update_one({"id": dad_copy}, {"$set": {"status": "declined", "local_status": "declined"}})
        await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": dad_copy}, {"_id": 0}))
        real = safeguarding.guardian_notice_exception_periods

        async def unreadable(*args, **kwargs):
            raise PyMongoError("the reports couldn't be read")
        monkeypatch.setattr(safeguarding, "guardian_notice_exception_periods", unreadable)
        await sign_copy(db, new_id, "mom", datetime.now(timezone.utc).isoformat())
        monkeypatch.setattr(safeguarding, "guardian_notice_exception_periods", real)
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert fanout.CONSENT_FIELD not in draft and "guardian_attention" not in draft, draft
        void = await (await as_("mgr")).post(f"{STAFF}/2/void-draft")
        assert void.status_code == 409 and "still being checked" in void.text, void.text
        assert (await db[REQUESTS].find_one({"id": new_id}))["local_status"] != "voided"
        await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": mom_copy}, {"_id": 0}))
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert (draft.get(fanout.CONSENT_FIELD) or {}).get("guardian_user_id") == "mom", draft   # it counts now
    minor(scenario)


def test_an_abandoned_void_beside_a_consent_clears_both_staff_messages_once_its_copy_ends(minor, monkeypatch):
    # The lead on #2117 at ecd49964, point 2: beside a consent, an abandoned void writes void_abandoned to both
    # guardian_staff_attention and guardian_attention. Once its copy ended at DocuSign only the first was cleared, and
    # paperwork review reads both, so staff were asked for good to void a copy already voided.
    async def scenario(db, as_):
        def void_fails(env, envelope_id, *, reason, timeout=15):
            raise RuntimeError("DocuSign said no")
        monkeypatch.setattr(envelopes, "void_envelope", void_fails)
        monkeypatch.setattr(fanout, "VOID_MAX_ATTEMPTS", 1)
        monkeypatch.setattr(fanout, "VOID_RETRY_DELAYS", (0.01, 0.01))
        await sign_copy(db, "req-1", "dad", datetime.now(timezone.utc).isoformat())   # counts; mom's open copy owes a void
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert (parent.get(fanout.CONSENT_FIELD) or {}).get("guardian_user_id") == "dad", parent
        assert parent.get(STAFF_ONLY) == ["void_abandoned"] and parent.get("guardian_attention") == "void_abandoned", \
            parent
        assert "guardian_copy_not_voided" in staff_sees(parent), staff_sees(parent)
        await voided_at_docusign(db, fanout.child_id("req-1", "mom"))   # staff voided it in DocuSign
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert not parent.get(STAFF_ONLY) and "guardian_attention" not in parent, parent
        assert "guardian_copy_not_voided" not in staff_sees(parent), staff_sees(parent)
    minor(scenario, counted=False)


def test_a_document_manager_never_reads_why_a_guardian_copy_was_renewed_or_checked(minor):
    # The lead on #2117 at ecd49964, point 3: neither guardian_copy_history (whose "why" is guardian_withheld) nor
    # guardian_withheld_check was a private document field, so GET /document-signatures/requests/{id} returned them
    # on a copy's row to any document manager, telling one who isn't a safeguarding lead that a guardian is withheld.
    async def scenario(db, as_):
        mom_copy = fanout.child_id("req-1", "mom")
        await db[REQUESTS].update_one({"id": mom_copy}, {"$set": {
            fanout.COPY_HISTORY: [{"envelope_id": "env-old", "ended": "voided", "why": fanout.WITHHELD_VOID,
                                   "replaced_at": "2026-12-20T09:00:00+00:00"}],
            fanout.WITHHELD_CHECK: {"state": "unread", "at": "2026-12-20T09:00:00+00:00",
                                    "found_at": "2026-12-20T09:00:00+00:00"}}})
        read = await (await as_("mgr")).get(f"/api/document-signatures/requests/{mom_copy}")
        assert read.status_code == 200, read.text
        assert fanout.COPY_HISTORY not in read.json() and fanout.WITHHELD_CHECK not in read.json(), read.json()
        assert fanout.WITHHELD_VOID not in read.text, read.text
    minor(scenario, counted=False)


def test_signature_not_counted_never_lands_after_a_consent(minor, monkeypatch):
    # The lead on #2117 at ecd49964, point 4: the write that adds signature_not_counted had no "no consent recorded"
    # condition, unlike the writes after it. A consent landing after settle read the request (here, mom's, as dad's
    # signature that can't count is settled) left staff asked to decide a request already decided.
    from motor.motor_asyncio import AsyncIOMotorCollection

    async def scenario(db, as_):
        dad_copy, mom_copy = fanout.child_id("req-1", "dad"), fanout.child_id("req-1", "mom")
        await revoke(db, "dad")
        at = datetime.now(timezone.utc).isoformat()
        await db[REQUESTS].update_one({"id": dad_copy}, {"$set": {
            "status": "completed", "local_status": "completed", "provider_status": "completed",
            "provider_status_changed_at": at, "provider_event_at": at}})
        real, landed = AsyncIOMotorCollection.update_one, []

        async def update_one(self, filter, update, *args, **kwargs):
            result = await real(self, filter, update, *args, **kwargs)
            if filter.get("id") == dad_copy and not landed:
                landed.append(True)   # mom's consent lands just after settle read the request
                await real(self, {"id": "req-1"}, {"$set": {fanout.CONSENT_FIELD: {
                    "guardian_user_id": "mom", "row_id": mom_copy, "order_key": "0"}}})
            return result
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", update_one)
        await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one({"id": dad_copy}, {"_id": 0}))
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", real)
        assert landed == [True]
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert "signature_not_counted" not in (parent.get(STAFF_ONLY) or []), parent
    minor(scenario, counted=False)
