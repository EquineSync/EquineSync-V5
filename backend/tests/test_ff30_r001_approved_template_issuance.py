"""FF-30-R001 PR A (COMMS_FEATURES=approved_template_issuance; #1701 item 17, switched per the lead's Q35 ruling): an
agreement is issued only from an approved template. Nothing approves a template yet (Q11's accession writer is PR 2), so
with the switch on, creating a request, sending it, and the older sandbox-envelope route each refuse
approval_profile_needed, naming the dependency, before anything is written. The template list gives each template its
approval state. Switched off, everything is as before.

Real Mongo through the real routes; DocuSign's HTTP calls are faked as test_docusign_sending.py fakes them.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core import agreement_texts as texts
from core.document_workflows import build_template_contract
from core.mongo import mongo_client_kwargs
from datetime import datetime, timedelta, timezone

from core import guardian_envelopes as fanout
from test_docusign_sending import AGREEMENT, BARN, MANAGER, ds, minor_setup, request_row, user  # noqa: F401

ISSUING = "docusign_send,approved_template_issuance"
WAITS = "Issuing waits on template approval, which isn't set up: who approves an agreement template is still being decided."
CREATE_REFUSED = {"code": "approval_profile_needed", "dependency": "template_approval_policy",
                  "message": "This template isn't approved for issuing yet, so no request was created. " + WAITS}
SEND_REFUSED = {"code": "approval_profile_needed", "dependency": "template_approval_policy",
                "message": "This agreement's template isn't approved for issuing yet, so it wasn't sent. " + WAITS}
NOT_APPROVED = {"state": "approval_profile_needed", "message": "Not approved for issuing: template approval isn't set up yet."}
NEW_REQUEST = {"template_id": "tpl-1", "subject_user_id": "owner"}


@pytest.fixture
def run(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def go(scenario):
        async def main():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_ff30_r001_test_" + uuid.uuid4().hex]
            texts._indexed.discard(db.name)
            try:
                await texts.ensure_indexes(db)
                await db.users.insert_many([dict(MANAGER, account_status="active"),
                                            user("owner", minor_status="adult", birthdate="1985-01-01"),
                                            user("mom"), user("dad"), user("teen")])
                await db.document_templates.insert_one({
                    **build_template_contract("boarding_facility_services_agreement", template_id="tpl-1", barn_id=BARN,
                                              provider_template_id="p-1", status="active"),
                    "display_name": "Boarding agreement", "created_at": "2026-12-01T00:00:00Z"})
                await texts.add_version(db, template=await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0}),
                                        text=AGREEMENT, created_by="mgr", expected_latest_version=0)
                from routes.document_signatures import build_router
                from routes.docusign_sending import build_router as build_sending
                app = FastAPI()
                app.state.quick_add_db = db
                app.include_router(build_router(get_current_user=lambda: MANAGER, db=db, include_webhook=False), prefix="/api")
                app.include_router(build_sending(db=db, get_current_user=lambda: MANAGER), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(main())
    return go


def create(api):
    return api.post("/api/document-signatures/requests", headers={"X-Editor-Request-ID": "request-0001"}, json=NEW_REQUEST)


def send(api):
    return api.post("/api/document-signatures/requests/req-1/docusign-send", json={})


@pytest.fixture
def sandbox(monkeypatch):
    import routes.document_signatures as routes
    made = []

    def fake(**kwargs):
        made.append(kwargs)
        return {"provider_envelope_id": "env-sandbox", "provider_status": "created"}
    monkeypatch.setattr(routes, "create_docusign_sandbox_envelope", fake)
    return made


def sandbox_envelope(api):
    return api.post("/api/document-signatures/requests/req-1/sandbox-envelope")


def test_switched_on_creating_a_request_is_refused_before_anything_is_written(run, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        r = await create(api)
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == CREATE_REFUSED
        # A clean refusal: the quick-add claim is released, so the sheet keeps its input and may try again.
        assert r.json().get("code") == "quick_add_rejected"
        assert await db.quick_add_command_receipts.count_documents({}) == 0
        assert await db.document_requests.count_documents({}) == 0
        assert await db.audit_log.count_documents({}) == 0
    run(scenario)


def test_switched_on_sending_is_refused_and_nothing_is_sent(run, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        r = await send(api)
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == SEND_REFUSED
        assert ds.created == [] and ds.lookups == []
        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert row == request_row()
    run(scenario)


def test_switched_on_a_minors_agreement_sends_no_guardian_copy(run, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        await minor_setup(db)
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"] == SEND_REFUSED, r.text
        assert ds.created == []
        assert await db.document_requests.count_documents({}) == 1      # no guardian copy was made
    run(scenario)


def test_switched_on_the_sandbox_envelope_route_is_refused(run, ds, sandbox, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        r = await sandbox_envelope(api)
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == SEND_REFUSED
        assert sandbox == []
        assert await db.document_requests.find_one({"id": "req-1"}, {"_id": 0}) == request_row()
    run(scenario)


def test_switched_on_the_template_list_says_each_template_needs_an_approval_profile(run, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        listed = (await api.get("/api/document-signatures/templates")).json()["templates"]
        assert [t["approval"] for t in listed] == [NOT_APPROVED]
    run(scenario)


def test_switched_off_creating_sending_and_the_list_are_as_before(run, ds, sandbox):  # noqa: F811
    async def scenario(db, api):
        made = await create(api)
        assert made.status_code == 200, made.text
        assert await db.document_requests.count_documents({}) == 1
        await db.document_requests.insert_one(request_row())
        sent = await send(api)
        assert sent.status_code == 200, sent.text
        assert len(ds.created) == 1
        listed = (await api.get("/api/document-signatures/templates")).json()["templates"]
        assert "approval" not in listed[0]
    run(scenario)


def test_switched_off_the_sandbox_envelope_route_is_as_before(run, ds, sandbox):  # noqa: F811
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        r = await sandbox_envelope(api)
        assert r.status_code == 200, r.text
        assert len(sandbox) == 1
    run(scenario)


# ------------------------------------------------- what an earlier attempt already sent is still found and recorded

async def stale(db):
    """As test_docusign_sending.make_stale, for the request and any guardian copy: an attempt that stopped long ago."""
    then = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
    await db.document_requests.update_many({}, {"$set": {"docusign_send.claimed_at": then}})


async def unconfirmed_send(db, api, ds, monkeypatch):  # noqa: F811
    """A send made before the switch went on, whose outcome DocuSign never confirmed."""
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
    ds.create_result = RuntimeError("timeout after DocuSign accepted it")
    r = await send(api)
    assert r.status_code in (409, 502), r.text
    ds.create_result = None
    await stale(db)
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)


def test_switched_on_a_retry_still_records_the_envelope_an_earlier_send_made(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        await unconfirmed_send(db, api, ds, monkeypatch)
        [earlier] = (await db.document_requests.find_one({"id": "req-1"}))["docusign_send"]["uncertain"]
        ds.existing = [{"envelope_id": "env-earlier", "status": "sent", "attempt_id": earlier["attempt_id"],
                        "created": "2026-12-01T09:00:00Z"}]
        r = await send(api)
        assert r.status_code == 200, r.text
        assert len(ds.created) == 1 and ds.lookups == ["req-1"]          # looked, and created nothing new
        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert row["provider_envelope_id"] == "env-earlier" and row["docusign_send"]["adopted_earlier_envelope"] is True
    run(scenario)


def test_switched_on_a_retry_that_finds_nothing_creates_nothing_and_keeps_the_earlier_attempt(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        await unconfirmed_send(db, api, ds, monkeypatch)
        before = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"] == SEND_REFUSED, r.text
        assert len(ds.created) == 1 and ds.lookups == ["req-1"]
        # As it was: the earlier attempt stays on record for a later lookup, and this one left nothing behind.
        assert await db.document_requests.find_one({"id": "req-1"}, {"_id": 0}) == before
    run(scenario)


def test_switched_on_checking_an_earlier_boarding_envelope_is_never_refused_for_approval(run, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        await db.document_requests.insert_one(request_row(boarding_term={"effective_from": "2027-01-01",
                                                                         "effective_through": "2027-06-30",
                                                                         "continuation": "none"}))
        r = await api.post("/api/document-signatures/requests/req-1/docusign-send", json={"boarding_recovery_only": True})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "boarding_reconfirm_required", r.text
        assert ds.created == []
    run(scenario)


def test_switched_on_a_guardian_copy_is_looked_for_but_no_new_copy_is_made(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})       # dad gets no copy the first time
        await unconfirmed_send(db, api, ds, monkeypatch)
        assert await db.document_requests.count_documents({fanout.PARENT_FIELD: "req-1"}) == 1
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        before = await db.document_requests.find({}, {"_id": 0}).sort("id", 1).to_list(None)
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"] == SEND_REFUSED, r.text
        assert len(ds.created) == 1 and len(ds.lookups) == 1               # mom's copy looked for; nothing created
        # No copy made for dad, and mom's copy and the request are as they were.
        assert await db.document_requests.find({}, {"_id": 0}).sort("id", 1).to_list(None) == before
    run(scenario)


# ------------------------------------------------------------------------- the other refusals come first, as before

def test_switched_on_a_request_already_sent_is_still_said_to_be_sent(run, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        await db.document_requests.insert_one(request_row(provider_envelope_id="env-0"))
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "already_sent", r.text
    run(scenario)


def test_switched_on_a_minors_request_is_refused_before_the_guardian_check_records_anything(run, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        await minor_setup(db)
        await db.document_requests.delete_many({})
        r = await api.post("/api/document-signatures/requests", headers={"X-Editor-Request-ID": "request-0002"},
                           json={"template_id": "tpl-1", "subject_student_profile_id": "sp-teen",
                                 "guardian_user_ids": ["mom", "stranger"]})
        assert r.status_code == 409 and r.json()["detail"] == CREATE_REFUSED, r.text
        assert await db.audit_log.count_documents({}) == 0
        assert await db.document_requests.count_documents({}) == 0
    run(scenario)


def test_switched_on_a_retry_whose_template_is_gone_says_not_found(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        await unconfirmed_send(db, api, ds, monkeypatch)
        await db.document_templates.delete_many({})
        r = await send(api)
        assert r.status_code == 404, r.text
        assert len(ds.created) == 1
    run(scenario)


def test_switched_on_a_guardian_copy_that_cant_be_looked_for_says_so_not_approval(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await unconfirmed_send(db, api, ds, monkeypatch)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        ds.lookup_error = RuntimeError("DocuSign down")
        r = await send(api)
        assert r.status_code == 502 and r.json()["detail"]["code"] == "docusign_unreachable", r.text
        assert len(ds.created) == 1
    run(scenario)


def test_switched_on_a_request_whose_copy_went_but_was_not_recorded_is_caught_up(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        assert (await send(api)).status_code == 200
        # The send stopped after mom's copy was recorded but before the request was.
        await db.document_requests.update_one({"id": "req-1"}, {"$unset": {fanout.FANOUT_FIELD: ""},
                                                                "$set": {"status": "draft", "local_status": "draft"}})
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        monkeypatch.setenv("COMMS_FEATURES", ISSUING)
        r = await send(api)
        assert r.status_code == 200, r.text
        assert r.json()["docusign_send"]["guardian_copies_sent"] == 1
        parent = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert parent[fanout.FANOUT_FIELD]["sent_user_ids"] == ["mom"] and parent["local_status"] == "sent"
        assert len(ds.created) == 1                                          # dad was given no copy
        assert await db.document_requests.count_documents({fanout.PARENT_FIELD: "req-1"}) == 1
    run(scenario)


def test_switched_on_a_confirmed_boarding_send_that_finds_nothing_creates_nothing(run, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        earlier = {"attempt_id": "a-1", "claimed_at": "2026-12-01T09:00:00+00:00",
                   "contents": {"account_id": "acct", "mode": "sandbox"}}
        await db.document_requests.insert_one(request_row(
            boarding_term={"effective_from": "2027-01-01", "effective_through": "2027-06-30", "continuation": "none"},
            docusign_send={"state": "unresolved", "attempts": 1, "uncertain": [earlier]}))
        before = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        r = await api.post("/api/document-signatures/requests/req-1/docusign-send", json={"boarding_confirmed_mode": "sandbox"})
        assert r.status_code == 409 and r.json()["detail"] == SEND_REFUSED, r.text
        assert ds.lookups == ["req-1"] and ds.created == []
        assert await db.document_requests.find_one({"id": "req-1"}, {"_id": 0}) == before
    run(scenario)


def test_switched_on_a_boarding_check_needs_no_template(run, ds, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)

    async def scenario(db, api):
        await db.document_requests.insert_one(request_row(boarding_term={"effective_from": "2027-01-01",
                                                                         "effective_through": "2027-06-30",
                                                                         "continuation": "none"}))
        await db.document_templates.delete_many({})
        r = await api.post("/api/document-signatures/requests/req-1/docusign-send", json={"boarding_recovery_only": True})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "boarding_reconfirm_required", r.text
    run(scenario)


def test_switched_on_a_copy_that_ended_is_not_something_to_recover(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        assert (await send(api)).status_code == 200
        # The send stopped before the request recorded mom's copy; mom then declined, which ended the request.
        await db.document_requests.update_one({"id": "req-1"}, {"$unset": {fanout.FANOUT_FIELD: ""},
                                                                "$set": {"status": "declined", "local_status": "declined"}})
        await db.document_requests.update_one({fanout.PARENT_FIELD: "req-1"},
                                              {"$set": {"status": "declined", "local_status": "declined"}})
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        # Nobody is a verified guardian any more: had the ended copy counted as something to recover, the send would
        # go on to the guardian check, which refuses and records that it did.
        await db.guardian_links.update_many({}, {"$set": {"status": "revoked"}})
        monkeypatch.setenv("COMMS_FEATURES", ISSUING)
        before = await db.document_requests.find({}, {"_id": 0}).sort("id", 1).to_list(None)
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"] == SEND_REFUSED, r.text
        assert await db.document_requests.find({}, {"_id": 0}).sort("id", 1).to_list(None) == before
        assert await db.audit_log.count_documents({"action": "document_request.guardian_minor_blocked"}) == 0
    run(scenario)


def test_switched_on_a_retry_that_finds_and_records_nothing_writes_nothing(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await minor_setup(db)
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        assert (await send(api)).status_code == 200
        # Mom's copy went but the request doesn't record it; mom is no longer one of the student's guardians.
        await db.document_requests.update_one({"id": "req-1"}, {"$pull": {f"{fanout.FANOUT_FIELD}.sent_user_ids": "mom"},
                                                                "$set": {"guardian_guard_state_token": None,
                                                                         "required_signer_user_ids": ["dad"]}})
        await db.guardian_links.update_one({"guardian_user_id": "mom"}, {"$set": {"status": "revoked"}})
        monkeypatch.setenv("COMMS_FEATURES", ISSUING)
        before = await db.document_requests.find({}, {"_id": 0}).sort("id", 1).to_list(None)
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"] == SEND_REFUSED, r.text
        assert await db.document_requests.find({}, {"_id": 0}).sort("id", 1).to_list(None) == before
        assert await db.audit_log.count_documents({"action": "document_request.docusign_sent_to_guardians"}) == 1
    run(scenario)


def test_switched_on_a_copy_to_catch_up_is_not_held_back_by_a_changed_text(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        assert (await send(api)).status_code == 200
        await db.document_requests.update_one({"id": "req-1"}, {"$unset": {fanout.FANOUT_FIELD: ""},
                                                                "$set": {"status": "draft", "local_status": "draft"}})
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=AGREEMENT + "3. Fly spray provided.\n", created_by="mgr",
                                expected_latest_version=1)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        monkeypatch.setenv("COMMS_FEATURES", ISSUING)
        r = await send(api)
        assert r.status_code == 200, r.text
        parent = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert parent[fanout.FANOUT_FIELD]["sent_user_ids"] == ["mom"] and len(ds.created) == 1
    run(scenario)


def test_switched_on_a_copy_that_ended_is_never_reported_as_sent(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        assert (await send(api)).status_code == 200                            # mom's copy went
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        ds.create_result = RuntimeError("lost")
        await send(api)                                                          # dad's copy: outcome unknown
        ds.create_result = None
        await stale(db)
        # The request never recorded mom's copy, and mom has since declined it.
        await db.document_requests.update_one({"id": "req-1"}, {"$unset": {fanout.FANOUT_FIELD: ""},
                                                                "$set": {"status": "draft", "local_status": "draft"}})
        await db.document_requests.update_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": "mom"},
                                              {"$set": {"status": "declined", "local_status": "declined"}})
        monkeypatch.setenv("COMMS_FEATURES", ISSUING)
        before = await db.document_requests.find({}, {"_id": 0}).sort("id", 1).to_list(None)
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"] == SEND_REFUSED, r.text
        assert await db.document_requests.find({}, {"_id": 0}).sort("id", 1).to_list(None) == before
        assert await db.audit_log.count_documents({"action": "document_request.docusign_sent_to_guardians"}) == 1
    run(scenario)


@pytest.mark.parametrize("ended, code", [("completed", "already_signed"), ("declined", "copies_ended")])
def test_switched_on_a_minors_signed_or_ended_request_says_so_not_approval(run, ds, monkeypatch, ended, code):  # noqa: F811
    async def scenario(db, api):
        await minor_setup(db)
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        assert (await send(api)).status_code == 200
        await db.document_requests.update_one({"id": "req-1"}, {"$set": {"status": ended, "local_status": ended}})
        monkeypatch.setenv("COMMS_FEATURES", ISSUING)
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"]["code"] == code, r.text
    run(scenario)


def test_switched_on_a_guardian_copy_sent_with_an_earlier_text_is_still_recorded(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        assert (await send(api)).status_code == 200                            # mom's copy went
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        ds.create_result = RuntimeError("lost")
        await send(api)                                                          # dad's copy: outcome unknown
        ds.create_result = None
        await stale(db)
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=AGREEMENT + "3. Fly spray provided.\n", created_by="mgr",
                                expected_latest_version=1)
        dad = await db.document_requests.find_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": "dad"}, {"_id": 0})
        [earlier] = dad["docusign_send"]["uncertain"]
        ds.existing = [{"envelope_id": "env-dad", "status": "sent", "attempt_id": earlier["attempt_id"],
                        "created": "2026-12-01T09:00:00Z"}]
        monkeypatch.setenv("COMMS_FEATURES", ISSUING)
        r = await send(api)
        assert r.status_code == 200, r.text
        dad = await db.document_requests.find_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": "dad"}, {"_id": 0})
        assert dad["provider_envelope_id"] == "env-dad" and dad["docusign_send"]["sent"] == earlier["contents"]
        assert len(ds.created) == 2                                              # mom's, and dad's lost one; no new one
    run(scenario)


def test_switched_on_a_copy_that_went_and_ended_still_counts_as_sent_when_the_request_is_caught_up(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        assert (await send(api)).status_code == 200                            # mom's copy went
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        ds.create_result = RuntimeError("lost")
        await send(api)                                                          # dad's copy: outcome unknown
        ds.create_result = None
        await stale(db)
        await db.document_requests.update_one({"id": "req-1"}, {"$unset": {fanout.FANOUT_FIELD: ""},
                                                                "$set": {"status": "draft", "local_status": "draft"}})
        await db.document_requests.update_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": "mom"},
                                              {"$set": {"status": "declined", "local_status": "declined"}})
        dad = await db.document_requests.find_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": "dad"}, {"_id": 0})
        ds.existing = [{"envelope_id": "env-dad", "status": "sent", "attempt_id": dad["docusign_send"]["uncertain"][0]["attempt_id"],
                        "created": "2026-12-01T09:00:00Z"}]
        monkeypatch.setenv("COMMS_FEATURES", ISSUING)
        r = await send(api)
        assert r.status_code == 200, r.text
        assert r.json()["docusign_send"]["guardian_copies_sent"] == 2 and r.json()["docusign_send"]["guardian_copies_not_sent"] == 0
        parent = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert sorted(parent[fanout.FANOUT_FIELD]["sent_user_ids"]) == ["dad", "mom"]   # mom's copy went; it isn't "not sent"
        assert len(ds.created) == 2
    run(scenario)


async def three_guardians(db):
    await minor_setup(db)
    await db.users.insert_one(user("gran"))
    await db.guardian_links.insert_one({"id": "gl-gran", "barn_id": BARN, "student_profile_id": "sp-teen",
                                        "guardian_user_id": "gran", "status": "active", "version": 1,
                                        "authority_scopes": ["DOCUMENT_SIGNATURE"]})
    await db.guardian_workflow_consents.insert_one({
        "id": "c-gran", "barn_id": BARN, "student_profile_id": "sp-teen", "guardian_user_id": "gran",
        "workflow": "document_signature", "scope_reference": "document_template:tpl-1:v1",
        "policy_version": "boarding_facility_services_agreement-v1", "status": "granted", "version": 1})
    await db.document_requests.update_one({"id": "req-1"}, {"$set": {"required_signer_user_ids": ["mom", "dad", "gran"]}})


def test_switched_on_an_ended_copy_alone_never_has_the_request_written(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await three_guardians(db)
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        r = await send(api)
        assert r.status_code == 200 and r.json()["docusign_send"]["guardian_copies_sent"] == 3, r.text
        # Mom: her copy is open but unrecorded, and she is no longer a guardian (so the send is a recovery).
        # Dad: his copy went and has ended, unrecorded. Gran: open and recorded. Nothing is left to catch up.
        await db.document_requests.update_one({"id": "req-1"}, {
            "$pull": {f"{fanout.FANOUT_FIELD}.sent_user_ids": {"$in": ["mom", "dad"]}},
            "$set": {"guardian_guard_state_token": None, "required_signer_user_ids": ["dad", "gran"]}})
        await db.guardian_links.update_one({"guardian_user_id": "mom"}, {"$set": {"status": "revoked"}})
        await db.document_requests.update_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": "dad"},
                                              {"$set": {"status": "declined", "local_status": "declined"}})
        monkeypatch.setenv("COMMS_FEATURES", ISSUING)
        before = await db.document_requests.find({}, {"_id": 0}).sort("id", 1).to_list(None)
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"] == SEND_REFUSED, r.text
        assert await db.document_requests.find({}, {"_id": 0}).sort("id", 1).to_list(None) == before
    run(scenario)


def test_switched_on_a_guardian_whose_copy_ended_is_not_told_it_was_sent(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        assert (await send(api)).status_code == 200                            # mom's copy went
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        ds.create_result = RuntimeError("lost")
        await send(api)                                                          # dad's copy: outcome unknown
        ds.create_result = None
        await stale(db)
        await db.document_requests.update_one({"id": "req-1"}, {"$unset": {fanout.FANOUT_FIELD: ""},
                                                                "$set": {"status": "draft", "local_status": "draft"}})
        await db.document_requests.update_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": "mom"},
                                              {"$set": {"status": "declined", "local_status": "declined"}})
        await db.notifications.delete_many({})       # the send that sent mom's copy stopped before telling anyone
        dad = await db.document_requests.find_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": "dad"}, {"_id": 0})
        ds.existing = [{"envelope_id": "env-dad", "status": "sent", "attempt_id": dad["docusign_send"]["uncertain"][0]["attempt_id"],
                        "created": "2026-12-01T09:00:00Z"}]
        monkeypatch.setenv("COMMS_FEATURES", ISSUING)
        assert (await send(api)).status_code == 200
        told = await db.notifications.find({"event_type": "document_request.guardian_copies_sent"}, {"_id": 0}).to_list(None)
        assert sorted(n["user_id"] for n in told) == ["dad"]
    run(scenario)


# ------------------------------------------------------------------------------------------ CodeRabbit on #1944

def test_switched_on_a_guardian_copy_found_already_signed_settles_the_request(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        assert (await send(api)).status_code == 200                            # mom's copy went
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        ds.create_result = RuntimeError("lost")
        await send(api)                                                          # dad's copy: outcome unknown
        ds.create_result = None
        await stale(db)
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=AGREEMENT + "3. Fly spray provided.\n", created_by="mgr",
                                expected_latest_version=1)
        dad = await db.document_requests.find_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": "dad"}, {"_id": 0})
        ds.existing = [{"envelope_id": "env-dad", "status": "completed",
                        "attempt_id": dad["docusign_send"]["uncertain"][0]["attempt_id"], "created": "2026-12-01T09:00:00Z"}]
        monkeypatch.setenv("COMMS_FEATURES", ISSUING)
        r = await send(api)
        assert r.status_code == 200, r.text
        parent = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        # DocuSign already has dad's signature: the request records his consent now, not only once a webhook comes.
        assert parent["local_status"] == "completed" and parent.get(fanout.CONSENT_FIELD), parent
        assert len(ds.created) == 2
        # He signed already: he isn't told he has been sent it to sign.
        assert await db.notifications.count_documents({"user_id": "dad",
                                                       "event_type": "document_request.guardian_copies_sent"}) == 0
    run(scenario)


def test_switched_on_a_lookup_that_fails_leaves_no_attempt_on_record_that_could_never_send(run, ds, monkeypatch):  # noqa: F811
    async def scenario(db, api):
        await db.document_requests.insert_one(request_row())
        await unconfirmed_send(db, api, ds, monkeypatch)
        [earlier] = (await db.document_requests.find_one({"id": "req-1"}))["docusign_send"]["uncertain"]
        ds.lookup_error = RuntimeError("DocuSign down")
        r = await send(api)
        assert r.status_code == 502 and r.json()["detail"]["code"] == "docusign_unreachable", r.text
        row = await db.document_requests.find_one({"id": "req-1"}, {"_id": 0})
        assert row["docusign_send"]["uncertain"] == [earlier]                # only the attempt that may have sent
        ds.lookup_error = None
        ds.existing = [{"envelope_id": "env-earlier", "status": "sent", "attempt_id": earlier["attempt_id"],
                        "created": "2026-12-01T09:00:00Z"}]
        r = await send(api)
        assert r.status_code == 200 and len(ds.created) == 1, r.text          # still found and recorded later
    run(scenario)


def test_switched_on_a_boarding_check_reads_no_template_at_all(run, ds, monkeypatch):  # noqa: F811
    """A check-only boarding command with an earlier attempt on record goes straight to DocuSign's lookup: it never reads
    the template or asks for approval, so a template read that fails can't stop it (CodeRabbit, #1944). The lookup here
    finds nothing, so it ends with its own answer."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    from core import template_approvals
    monkeypatch.setenv("COMMS_FEATURES", ISSUING)
    read, original = [], AsyncIOMotorCollection.find_one

    def find_one(self, *args, **kwargs):
        if self.name == "document_templates":
            read.append(args)
            raise RuntimeError("template read failed")
        return original(self, *args, **kwargs)

    def asked(*_args, **_kwargs):
        raise AssertionError("approval was checked for a check-only command")

    async def scenario(db, api):
        earlier = {"attempt_id": "a-1", "claimed_at": "2026-12-01T09:00:00+00:00",
                   "contents": {"account_id": "acct", "mode": "sandbox"}}
        await db.document_requests.insert_one(request_row(
            boarding_term={"effective_from": "2027-01-01", "effective_through": "2027-06-30", "continuation": "none"},
            docusign_send={"state": "unresolved", "attempts": 1, "uncertain": [earlier]}))
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)
        monkeypatch.setattr(template_approvals, "refusal", asked)
        monkeypatch.setattr(template_approvals, "require", asked)
        r = await api.post("/api/document-signatures/requests/req-1/docusign-send", json={"boarding_recovery_only": True})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "boarding_reconfirm_required", r.text
        assert read == [] and ds.lookups == ["req-1"] and ds.created == []
    run(scenario)
