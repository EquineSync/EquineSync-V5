"""FF-30-R006 (founder rows D1-D5): a document request is sent for signature
through DocuSign, dormant behind COMMS_FEATURES=docusign_send.

What is signed is the barn's stored agreement text, rendered here; an adult
signs, or one verified guardian of a minor (the minor never does); sandbox
sends go to the sandbox inbox only; a live envelope needs its own flag and
the live hosts; and an envelope is created once, however an attempt stops.

Real Mongo; DocuSign's HTTP calls are replaced by recording fakes.
"""
import asyncio
import base64
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI

from core import agreement_text_receipts as receipts
from core import agreement_texts as texts
from core import docusign_envelopes as envelopes
from core.document_workflows import project_document_record
from core.mongo import mongo_client_kwargs

BARN = "barn"
MANAGER = {"id": "mgr", "role": "barn_manager", "barn_id": BARN, "full_name": "Mia Manager", "email": "mia@example.test"}
AGREEMENT = "Boarding agreement\n1. Board is due on the 1st.\n2. Turnout as posted.\n"
SANDBOX = {
    "COMMS_FEATURES": "docusign_send",
    "DOCUSIGN_SANDBOX_ENVELOPES_ENABLED": "true",
    "DOCUSIGN_AUTH_SERVER": "account-d.docusign.com",
    "DOCUSIGN_BASE_URL": "https://demo.docusign.net/restapi",
    "DOCUSIGN_INTEGRATION_KEY": "ik", "DOCUSIGN_USER_ID": "uid", "DOCUSIGN_ACCOUNT_ID": "acct",
    "DOCUSIGN_PRIVATE_KEY": "-----BEGIN RSA PRIVATE KEY-----\nx\n-----END RSA PRIVATE KEY-----",
    "DOCUSIGN_SANDBOX_SIGNER_EMAIL": "sandbox-inbox@example.test",
}
LIVE_HOSTS = {"DOCUSIGN_AUTH_SERVER": "account.docusign.com", "DOCUSIGN_BASE_URL": "https://na4.docusign.net/restapi"}


def user(uid, role="horse_owner", **extra):
    return {"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(), "email": f"{uid}@example.test",
            "account_status": "active", **extra}


def request_row(rid="req-1", document_type="boarding_facility_services_agreement", **extra):
    return {"id": rid, "barn_id": BARN, "template_id": "tpl-1", "document_type": document_type,
            "display_name": "Boarding agreement", "workflow_kind": "provider_signature", "provider": "docusign",
            "subject_user_id": "owner", "subject_student_profile_id": None, "minor_status": "adult",
            "signer_roles": ["subject", "facility_countersigner"], "required_signer_user_ids": ["owner"],
            "provider_envelope_id": None, "status": "draft", "local_status": "draft",
            "guardian_guard_workflow": "document_signature",
            "guardian_guard_scope_reference": "document_template:tpl-1:v1",
            "guardian_guard_policy_version": "boarding_facility_services_agreement-v1",
            "guardian_guard_state_token": None, **extra}


class FakeDocuSign:
    def __init__(self):
        self.created, self.lookups = [], []
        self.create_result = None      # an exception to raise, or None for success
        self.existing = []             # what a lookup finds
        self.lookup_error = None
        self.delay = 0.0

    def create(self, env, body, timeout=30):
        import time
        if self.delay:
            time.sleep(self.delay)
        self.created.append(body)
        if isinstance(self.create_result, BaseException):
            raise self.create_result
        return {"envelope_id": f"env-{len(self.created)}", "status": "sent"}

    def find(self, env, *, request_id, since, timeout=15):
        self.lookups.append(request_id)
        if self.lookup_error:
            raise self.lookup_error
        return list(self.existing)


@pytest.fixture
def ds(monkeypatch):
    fake = FakeDocuSign()
    monkeypatch.setattr(envelopes, "create_envelope", fake.create)
    monkeypatch.setattr(envelopes, "find_envelopes", fake.find)
    for key in ("DOCUSIGN_LIVE_ENVELOPES_ENABLED",):
        monkeypatch.delenv(key, raising=False)
    for key, value in SANDBOX.items():
        monkeypatch.setenv(key, value)
    return fake


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario, actor=MANAGER):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_docusign_send_test_" + uuid.uuid4().hex]
            texts._indexed.discard(db.name)
            try:
                await texts.ensure_indexes(db)
                await db.users.insert_many([dict(MANAGER, account_status="active"), user("owner"), user("mom"),
                                            user("dad"), user("teen"), user("groom", role="groom")])
                await db.document_templates.insert_one({"id": "tpl-1", "barn_id": BARN, "version": 1, "status": "active",
                                                        "document_type": "boarding_facility_services_agreement",
                                                        "display_name": "Boarding agreement", "provider_template_id": None})
                await texts.add_version(db, template=await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0}),
                                        text=AGREEMENT, created_by="mgr", expected_latest_version=0)
                from routes.docusign_sending import build_router
                app = FastAPI()
                app.include_router(build_router(db=db, get_current_user=lambda: actor), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


def send(api, rid="req-1", **body):
    return api.post(f"/api/document-signatures/requests/{rid}/docusign-send", json=body)


def pdf_text(body):
    import pymupdf
    raw = base64.b64decode(body["documents"][0]["documentBase64"])
    with pymupdf.open(stream=raw, filetype="pdf") as doc:
        return "".join(page.get_text() for page in doc)


async def minor_setup(db, consent_for=("mom",)):
    await db.student_profiles.insert_one({"id": "sp-teen", "barn_id": BARN, "user_id": "teen", "minor_status": "minor_13_to_17"})
    for gid in ("mom", "dad"):
        await db.guardian_links.insert_one({"id": f"gl-{gid}", "barn_id": BARN, "student_profile_id": "sp-teen",
                                            "guardian_user_id": gid, "status": "active", "version": 1,
                                            "authority_scopes": ["DOCUMENT_SIGNATURE"]})
    for gid in consent_for:
        await db.guardian_workflow_consents.insert_one({
            "id": f"c-{gid}", "barn_id": BARN, "student_profile_id": "sp-teen", "guardian_user_id": gid,
            "workflow": "document_signature", "scope_reference": "document_template:tpl-1:v1",
            "policy_version": "boarding_facility_services_agreement-v1", "status": "granted", "version": 1})
    await db.document_requests.insert_one(request_row(
        subject_user_id=None, subject_student_profile_id="sp-teen", minor_status="minor_13_to_17",
        signer_roles=["guardian", "subject", "facility_countersigner"], required_signer_user_ids=["mom", "dad"]))


# ------------------------------------------------------------------ sending

def test_an_adult_signs_the_stored_text_and_a_sandbox_send_reaches_only_the_sandbox_inbox(on_mongo, ds):
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        r = await send(api)
        assert r.status_code == 200, r.text
        assert len(ds.created) == 1
        body = ds.created[0]
        signers = body["recipients"]["signers"]
        assert [(s["name"], s["email"], s["routingOrder"]) for s in signers] == [
            ("Owner", "sandbox-inbox@example.test", "1"), ("Mia Manager", "sandbox-inbox@example.test", "2")]
        assert body["status"] == "sent" and body["emailSubject"].startswith("[Sandbox] ")
        tabs = signers[0]["tabs"]
        assert tabs["signHereTabs"][0]["anchorString"] == "/es_sig_1/" and tabs["signHereTabs"][0]["anchorCaseSensitive"] == "true"
        assert tabs["dateSignedTabs"][0]["anchorCaseSensitive"] == "true"
        fields = {f["name"]: f["value"] for f in body["customFields"]["textCustomFields"]}
        assert fields["equinesync_request_id"] == "req-1" and fields["equinesync_attempt_id"]
        content = pdf_text(body)
        assert "Board is due on the 1st." in content and "Turnout as posted." in content
        assert "/es_sig_1/" in content and "/es_sig_2/" in content           # where DocuSign places the tabs

        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        version = await texts.latest(db, barn_id=BARN, template_id="tpl-1")
        assert row["provider_envelope_id"] == "env-1" and row["local_status"] == "sent"
        assert row[receipts.ENVELOPE_FIELD]["state"] == "recorded"
        assert row[receipts.ENVELOPE_FIELD]["version_id"] == version["id"]
        assert row[receipts.ENVELOPE_FIELD]["sha256"] == version["sha256"]
        sent = row["docusign_send"]
        assert sent["state"] == "sent" and sent["sent"]["mode"] == "sandbox"
        assert [s["role"] for s in sent["sent"]["signers"]] == ["subject", "facility_countersigner"]
        assert sent["sent"]["pdf_sha256"] == row[receipts.ENVELOPE_FIELD]["rendered_pdf_sha256"]
        assert sent["adopted_earlier_envelope"] is False
        logged = await db.audit_log.find_one({"action": "document_request.docusign_sent"}, {"_id": 0})
        assert logged["resource_id"] == "req-1" and logged["metadata"]["docusign_mode"] == "sandbox"
        assert "owner@example.test" not in str(logged) and AGREEMENT[:20] not in str(logged)

        out = r.json()
        assert "provider_envelope_id" not in out and out["docusign_send"]["signer_roles"] == ["subject", "facility_countersigner"]
        # Every other projection keeps the attempt record and signer ids private.
        assert "docusign_send" not in project_document_record(row)

        again = await send(api)
        assert again.status_code == 409 and again.json()["detail"]["code"] == "already_sent"
        assert len(ds.created) == 1
    on_mongo(scenario)


def test_a_minor_never_signs_one_chosen_verified_guardian_does(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        assert (await send(api)).json()["detail"]["code"] == "guardian_required"
        assert (await send(api, guardian_user_id="owner")).json()["detail"]["code"] == "guardian_not_on_request"
        r = await send(api, guardian_user_id="mom")
        assert r.status_code == 200, r.text
        signers = ds.created[0]["recipients"]["signers"]
        assert [s["name"] for s in signers] == ["Mom", "Mia Manager"]       # the teen is never a signer
        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert [(s["role"], s["user_id"]) for s in row["docusign_send"]["sent"]["signers"]] == [
            ("guardian", "mom"), ("facility_countersigner", "mgr")]
    on_mongo(scenario)


def test_a_guardian_the_guard_does_not_accept_cannot_sign(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db, consent_for=("mom",))
        r = await send(api, guardian_user_id="dad")                         # named, linked, but no consent recorded
        assert r.status_code == 403 and ds.created == []
        await db.guardian_links.update_one({"id": "gl-mom"}, {"$set": {"status": "revoked"}})
        assert (await send(api, guardian_user_id="mom")).status_code == 403  # the link ended since the request
        assert ds.created == []
        assert await db.audit_log.count_documents({"action": "document_request.guardian_minor_blocked",
                                                   "resource_id": "req-1"}) == 2
    on_mongo(scenario)


def test_a_minor_without_a_student_profile_is_refused_not_guessed(on_mongo, ds):
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row(minor_status="minor_13_to_17", required_signer_user_ids=["mom"],
                                                          signer_roles=["guardian", "subject", "facility_countersigner"]))
        r = await send(api, guardian_user_id="mom")
        assert r.status_code == 422 and r.json()["detail"]["code"] == "student_profile_required" and ds.created == []
    on_mongo(scenario)


def test_only_the_founders_agreement_types_are_sent(on_mongo, ds):
    async def scenario(db, api):
        await db.document_requests.insert_many([
            request_row("req-media", document_type="media_photo_release", signer_roles=["subject"]),
            request_row("req-ack", document_type="arena_facility_rules_acknowledgement", workflow_kind="in_house_acknowledgement",
                        provider="none", signer_roles=["subject"])])
        for rid in ("req-media", "req-ack"):
            r = await send(api, rid)
            assert r.status_code == 422 and r.json()["detail"]["code"] == "not_a_docusign_agreement"
        assert ds.created == []
        assert envelopes.SEND_TYPES == {"boarding_facility_services_agreement", "general_liability_waiver",
                                        "minor_participant_liability_waiver", "lesson_program_agreement",
                                        "trainer_service_provider_agreement"}
    on_mongo(scenario)


def test_no_stored_text_or_a_failed_text_is_never_sent(on_mongo, ds):
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        await db[texts.COLLECTION].update_many({}, {"$set": {"text": AGREEMENT + "tampered"}})
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "agreement_text_integrity_failed"
        await db[texts.COLLECTION].delete_many({})
        r = await send(api)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "agreement_text_required"
        assert ds.created == []
    on_mongo(scenario)


def test_signers_must_be_current_and_the_countersigner_one_of_the_barns_managers(on_mongo, ds):
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        r = await send(api, facility_countersigner_user_id="groom")
        assert r.status_code == 422 and r.json()["detail"]["code"] == "countersigner_not_barn_management"
        await db.users.update_one({"id": "owner"}, {"$set": {"account_status": "disabled"}})
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "signer_unavailable"
        assert ds.created == []
    on_mongo(scenario)


def test_only_barn_management_sends(on_mongo, ds):
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        assert (await send(api)).status_code == 403 and ds.created == []
    on_mongo(scenario, actor=user("trainer", role="trainer"))


# ------------------------------------------------------------------ once only

def test_an_attempt_that_stopped_is_adopted_never_sent_twice(on_mongo, ds):
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        ds.create_result = RuntimeError("timeout after DocuSign accepted it")
        r = await send(api)
        assert r.status_code == 502 and r.json()["detail"]["code"] == "docusign_outcome_unknown"
        first = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert first["docusign_send"]["state"] == "claimed" and first["provider_envelope_id"] is None
        [uncertain] = first["docusign_send"]["uncertain"]
        ds.create_result = None
        r = await send(api)                                                  # too soon: the first may still finish
        assert r.status_code == 409 and r.json()["detail"]["code"] == "send_in_progress"
        await make_stale(db)
        # A second attempt finds DocuSign unreachable: it releases at once and keeps the first attempt on record.
        await db.users.update_one({"id": "owner"}, {"$set": {"full_name": "Owner Renamed"}})
        ds.lookup_error = RuntimeError("DocuSign down")
        r = await send(api)
        assert r.status_code == 502 and r.json()["detail"]["code"] == "docusign_unreachable"
        second = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert second["docusign_send"]["state"] == "unresolved" and second["docusign_send"]["uncertain"][0] == uncertain
        assert len(second["docusign_send"]["uncertain"]) == 2               # the second attempt, never posted, is kept too
        # The third attempt (no wait needed) finds the first attempt's envelope and adopts it.
        ds.lookup_error = None
        ds.existing = [{"envelope_id": "env-from-first-attempt", "status": "sent", "attempt_id": uncertain["attempt_id"],
                        "created": "2026-10-28T09:00:00Z"}]
        r = await send(api)
        assert r.status_code == 200, r.text
        assert len(ds.created) == 1 and ds.lookups == ["req-1", "req-1"]    # looked twice, created nothing new
        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert row["provider_envelope_id"] == "env-from-first-attempt"
        assert row["docusign_send"]["adopted_earlier_envelope"] is True and row["docusign_send"]["uncertain"] == []
        # Recorded with what the first attempt sent, not what a later one would have.
        assert row["docusign_send"]["sent"] == uncertain["contents"]
        assert row["docusign_send"]["sent"]["pdf_sha256"] == first["docusign_send"]["uncertain"][0]["contents"]["pdf_sha256"]
    on_mongo(scenario)


async def make_stale(db):
    stale = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
    await db.document_requests.update_one({"id": "req-1"}, {"$set": {"docusign_send.claimed_at": stale}})


def test_overlapping_attempts_that_both_created_envelopes_record_the_oldest_and_flag_the_rest(on_mongo, ds):
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        ds.create_result = RuntimeError("lost response")
        await send(api)
        await make_stale(db)
        [uncertain] = (await db.document_requests.find_one({"id": "req-1"}))["docusign_send"]["uncertain"]
        # An earlier late finisher listed env-a as extra; recording env-a must take it off that list.
        # env-z: a late attempt's own envelope, added after this claim; it must survive the recording.
        await db.document_requests.update_one({"id": "req-1"}, {"$set": {"docusign_send.extra_envelope_ids": ["env-a", "env-z"]}})
        ds.create_result = None
        ds.existing = [{"envelope_id": "env-a", "status": "sent", "attempt_id": uncertain["attempt_id"], "created": "2026-10-28T09:00:00Z"},
                       {"envelope_id": "env-b", "status": "sent", "attempt_id": "someone-else", "created": "2026-10-28T09:05:00Z"}]
        assert (await send(api)).status_code == 200
        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert row["provider_envelope_id"] == "env-a" and sorted(row["docusign_send"]["extra_envelope_ids"]) == ["env-b", "env-z"]
    on_mongo(scenario)


def test_a_stale_attempt_with_no_envelope_creates_one_and_a_refusal_can_be_retried(on_mongo, ds):
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        ds.create_result = envelopes.EnvelopeRejected("INVALID_EMAIL_ADDRESS_FOR_RECIPIENT")
        r = await send(api)
        assert r.status_code == 502 and r.json()["detail"]["code"] == "docusign_rejected"
        assert (await db.document_requests.find_one({"id": "req-1"}))["docusign_send"]["state"] == "failed"
        ds.create_result = None
        ds.lookup_error = RuntimeError("DocuSign lookups down")             # a refusal needs no lookup: retry at once
        r = await send(api)
        assert r.status_code == 200 and len(ds.created) == 2 and ds.lookups == []
        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert row["provider_envelope_id"] == "env-2" and row["docusign_send"]["attempts"] == 2
    on_mongo(scenario)


def test_an_unknown_outcome_then_an_empty_lookup_creates_exactly_one_new_envelope(on_mongo, ds):
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        ds.create_result = RuntimeError("lost")
        await send(api)
        await make_stale(db)
        ds.create_result = None
        r = await send(api)
        assert r.status_code == 200 and ds.lookups == ["req-1"] and len(ds.created) == 2
        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert row["provider_envelope_id"] == "env-2" and row["docusign_send"]["adopted_earlier_envelope"] is False
    on_mongo(scenario)


class Crash(BaseException):
    """The process stopping (a deploy, a cancellation): not an Exception, so no handler records it."""


def test_an_attempt_that_dies_right_after_docusign_accepted_is_still_found(on_mongo, ds):
    async def scenario(db, api):
        from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
        await db.document_requests.insert_one(request_row())
        signers = await envelopes.resolve_signers(db, doc=request_row(), barn_id=BARN, sender=MANAGER, student=None,
                                                  guardian_user_id=None, facility_countersigner_user_id=None)
        text_row = await texts.latest(db, barn_id=BARN, template_id="tpl-1")
        accepted = []

        def accept_then_die(env, body, timeout=30):
            accepted.append(body)
            raise Crash()
        envelopes_create = envelopes.create_envelope
        envelopes.create_envelope = accept_then_die
        try:
            with pytest.raises(Crash):
                await envelopes.send(db, collection=DOCUMENT_REQUESTS_COLLECTION, doc=request_row(), title="Boarding agreement",
                                     text_row=text_row, signers=signers, send_mode="sandbox", extra_update={})
        finally:
            envelopes.create_envelope = envelopes_create
        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        [uncertain] = row["docusign_send"]["uncertain"]                     # recorded before the POST
        attempt = {f["name"]: f["value"] for f in accepted[0]["customFields"]["textCustomFields"]}["equinesync_attempt_id"]
        assert uncertain["attempt_id"] == attempt
        await make_stale(db)
        ds.existing = [{"envelope_id": "env-accepted", "status": "sent", "attempt_id": attempt, "created": "2026-10-28T09:00:00Z"}]
        assert (await send(api)).status_code == 200
        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert row["provider_envelope_id"] == "env-accepted" and ds.created == [] and ds.lookups == ["req-1"]
        assert row["docusign_send"]["sent"] == uncertain["contents"]
    on_mongo(scenario)


def test_two_sends_at_once_create_one_envelope(on_mongo, ds):
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        ds.delay = 0.3
        first, second = await asyncio.gather(send(api), send(api))
        assert sorted([first.status_code, second.status_code]) == [200, 409]
        assert len(ds.created) == 1
    on_mongo(scenario)


# Review findings (28 Oct): the student record decides minority too, the stored
# state token, legacy rows, reserved markers, the sent receipt, URL parsing.

def test_a_request_marked_adult_about_a_minor_still_needs_a_guardian(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db.document_requests.update_one({"id": "req-1"}, {"$set": {"minor_status": "adult", "subject_user_id": "teen"}})
        r = await send(api)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "guardian_required" and ds.created == []
        assert (await send(api, guardian_user_id="mom")).status_code == 200
        assert [s["name"] for s in ds.created[0]["recipients"]["signers"]] == ["Mom", "Mia Manager"]
    on_mongo(scenario)


def test_a_changed_guardian_state_since_the_request_is_refused(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db.document_requests.update_one({"id": "req-1"}, {"$set": {"guardian_guard_state_token": "stale-token"}})
        r = await send(api, guardian_user_id="mom")
        assert r.status_code == 403 and ds.created == []
    on_mongo(scenario)


def test_a_legacy_row_without_a_guard_workflow_still_needs_consent(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db, consent_for=("mom",))
        await db.document_requests.update_one({"id": "req-1"}, {"$unset": {"guardian_guard_workflow": ""}})
        assert (await send(api, guardian_user_id="dad")).status_code == 403 and ds.created == []
        assert (await send(api, guardian_user_id="mom")).status_code == 200
    on_mongo(scenario)


def test_the_signing_marker_in_text_or_a_name_is_refused(on_mongo, ds):
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        await db.users.update_one({"id": "owner"}, {"$set": {"full_name": "Pat /ES_SIG_2/"}})
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "reserved_marker_in_text"
        await db.users.update_one({"id": "owner"}, {"$set": {"full_name": "Pat"}})
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=AGREEMENT + "Sign here /es_sig_1/\n", created_by="mgr",
                                expected_latest_version=1)
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "reserved_marker_in_text" and ds.created == []
    on_mongo(scenario)


def test_the_sent_receipt_is_written_when_the_envelope_is_recorded(on_mongo, ds, monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "agreement_explanation")

    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        assert (await send(api)).status_code == 200
        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        sent = row[receipts.RECEIPTS_FIELD]["sent"]
        assert sent["state"] == "recorded" and sent["version_id"] == row[receipts.ENVELOPE_FIELD]["version_id"]
    on_mongo(scenario)


@pytest.mark.parametrize("url", ["https://evil.test\\.docusign.net/restapi", "https://na4.docusign.net:8443/restapi",
                                 "https://user@na4.docusign.net/restapi", "https://na4.docusign.net/restapi?x=1",
                                 "https://demo.docusign.net/restapi", "http://na4.docusign.net/restapi",
                                 "https://na4.docusign.net:abc/restapi", "https://[na4.docusign.net/restapi"])
def test_only_a_plain_live_rest_root_counts_as_live(monkeypatch, url):
    for key, value in {**SANDBOX, **LIVE_HOSTS, "DOCUSIGN_LIVE_ENVELOPES_ENABLED": "true"}.items():
        monkeypatch.setenv(key, value)
    assert envelopes.mode() == envelopes.MODE_LIVE
    monkeypatch.setenv("DOCUSIGN_BASE_URL", url)
    assert envelopes.mode() == envelopes.MODE_MISCONFIGURED


# ------------------------------------------------------------------ modes

def test_switched_off_the_routes_are_absent(on_mongo, ds, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES")

    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        assert (await send(api)).status_code == 404
        assert (await api.get("/api/document-signatures/docusign-send/mode")).status_code == 404
        assert ds.created == []
    on_mongo(scenario)


def test_a_live_envelope_needs_its_own_flag_and_the_live_hosts(monkeypatch):
    for key, value in SANDBOX.items():
        monkeypatch.setenv(key, value)
    assert envelopes.mode() == envelopes.MODE_SANDBOX
    monkeypatch.setenv("DOCUSIGN_LIVE_ENVELOPES_ENABLED", "true")
    assert envelopes.mode() == envelopes.MODE_MISCONFIGURED                  # the flag on demo hosts: never a quiet sandbox
    for key, value in LIVE_HOSTS.items():
        monkeypatch.setenv(key, value)
    assert envelopes.mode() == envelopes.MODE_LIVE
    monkeypatch.delenv("DOCUSIGN_PRIVATE_KEY")
    assert envelopes.mode() == envelopes.MODE_MISCONFIGURED
    monkeypatch.setenv("DOCUSIGN_PRIVATE_KEY", SANDBOX["DOCUSIGN_PRIVATE_KEY"])
    monkeypatch.setenv("DOCUSIGN_BASE_URL", "https://na4.docusign.net.attacker.test/restapi")
    assert envelopes.mode() == envelopes.MODE_MISCONFIGURED
    monkeypatch.setenv("DOCUSIGN_BASE_URL", LIVE_HOSTS["DOCUSIGN_BASE_URL"])
    monkeypatch.delenv("COMMS_FEATURES")
    assert envelopes.mode() == envelopes.MODE_OFF                             # the feature switch is the first lock
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
    monkeypatch.delenv("DOCUSIGN_LIVE_ENVELOPES_ENABLED")
    assert envelopes.mode() == envelopes.MODE_OFF                             # live hosts without the flag: nothing


def test_a_misconfigured_or_unready_deployment_refuses_to_send(on_mongo, ds, monkeypatch):
    monkeypatch.setenv("DOCUSIGN_LIVE_ENVELOPES_ENABLED", "true")

    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "docusign_send_misconfigured"
        monkeypatch.delenv("DOCUSIGN_LIVE_ENVELOPES_ENABLED")
        monkeypatch.delenv("DOCUSIGN_SANDBOX_ENVELOPES_ENABLED")
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "docusign_send_off"
        assert ds.created == []
    on_mongo(scenario)


def test_a_live_send_goes_to_the_real_signer(on_mongo, ds, monkeypatch):
    monkeypatch.setenv("DOCUSIGN_LIVE_ENVELOPES_ENABLED", "true")
    for key, value in LIVE_HOSTS.items():
        monkeypatch.setenv(key, value)

    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        assert (await send(api)).status_code == 200
        body = ds.created[0]
        assert [s["email"] for s in body["recipients"]["signers"]] == ["owner@example.test", "mia@example.test"]
        assert not body["emailSubject"].startswith("[Sandbox]")
    on_mongo(scenario)
