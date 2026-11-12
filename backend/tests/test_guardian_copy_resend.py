"""FF-30-R006 follow-up to #1379: a minor's agreement sent to each guardian can
leave copies unsent (a guardian's account has no email address, DocuSign was
unreachable for one copy). Barn management's request list says how many went
and how many did not (counts, never who), behind COMMS_FEATURES=docusign_send,
and sending the request again sends only the missing copies.

Real Mongo; DocuSign HTTP is faked (see test_docusign_sending.py).
"""
import httpx
from fastapi import FastAPI

from core import guardian_envelopes as fanout
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from test_docusign_sending import MANAGER, ds, minor_setup, on_mongo, request_row, send  # noqa: F401


async def listed(db, rid="req-1"):
    from routes.document_signatures import build_router
    app = FastAPI()
    app.include_router(build_router(get_current_user=lambda: MANAGER, db=db, include_webhook=False), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        r = await client.get("/api/document-signatures/requests")
    assert r.status_code == 200, r.text
    return next(row for row in r.json()["requests"] if row["id"] == rid)


async def add_gran_without_email(db):
    from test_docusign_sending import BARN, user
    await db.users.insert_one(user("gran", email=""))
    await db.guardian_links.insert_one({"id": "gl-gran", "barn_id": BARN, "student_profile_id": "sp-teen",
                                        "guardian_user_id": "gran", "status": "active", "version": 1,
                                        "authority_scopes": ["DOCUMENT_SIGNATURE"]})
    await db.guardian_workflow_consents.insert_one({
        "id": "c-gran", "barn_id": BARN, "student_profile_id": "sp-teen", "guardian_user_id": "gran",
        "workflow": "document_signature", "scope_reference": "document_template:tpl-1:v1",
        "policy_version": "boarding_facility_services_agreement-v1", "status": "granted", "version": 1})


def test_the_list_counts_copies_not_sent_and_never_says_whose(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        assert (await send(api)).json()["docusign_send"]["guardian_copies_not_sent"] == 1
        row = await listed(db)
        assert row["status"] == "sent"
        assert row["guardian_copies"] == {"sent": 1, "not_sent": 1}
        assert fanout.FANOUT_FIELD not in row
        assert "required_signer_user_ids" not in row
    on_mongo(scenario)


def test_sending_again_sends_only_the_missing_copy(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)
        assert len(ds.created) == 1
        mom_copy = await db[REQUESTS].find_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": "mom"}, {"_id": 0})
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        r = await send(api)
        assert r.status_code == 200, r.text
        assert r.json()["docusign_send"]["guardian_copies_sent"] == 2
        assert r.json()["docusign_send"]["guardian_copies_not_sent"] == 0
        assert len(ds.created) == 2                                    # one new envelope: dad's
        signers = [s["email"] for s in ds.created[1]["recipients"]["signers"]]
        assert signers == ["sandbox-inbox@example.test", "sandbox-inbox@example.test"]
        assert ds.created[1]["recipients"]["signers"][1]["name"] == "Dad"
        again = await db[REQUESTS].find_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": "mom"}, {"_id": 0})
        assert again["provider_envelope_id"] == mom_copy["provider_envelope_id"]
        assert (await listed(db))["guardian_copies"] == {"sent": 2, "not_sent": 0}
        told = await db.notifications.find({"event_type": "document_request.guardian_copies_sent"}, {"_id": 0}).to_list(10)
        assert sorted(n["user_id"] for n in told) == ["dad", "mom"]   # mom is not told twice
    on_mongo(scenario)


def test_a_retry_that_still_cannot_reach_a_guardian_keeps_the_count(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)
        before = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        r = await send(api)
        # Nothing new went, so it is a refusal, not a send: no "Sent" for the page and no send in the audit log.
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == {"code": "signer_unavailable",
                                      "message": "None of the missing copies could be sent. Nothing was sent twice."}
        assert len(ds.created) == 1
        assert await db.audit_log.count_documents({"action": "document_request.docusign_sent_to_guardians"}) == 1
        assert (await listed(db))["guardian_copies"] == {"sent": 1, "not_sent": 1}
        after = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert after == before                                             # the refused retry wrote nothing
    on_mongo(scenario)


def test_no_count_for_an_adults_agreement(on_mongo, ds):
    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row(rid="req-adult"))
        assert (await send(api, rid="req-adult")).status_code == 200
        assert "guardian_copies" not in await listed(db, "req-adult")
    on_mongo(scenario)


def test_no_count_with_sending_switched_off(on_mongo, ds, monkeypatch):
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)
        assert (await listed(db))["guardian_copies"] == {"sent": 1, "not_sent": 1}
        monkeypatch.setenv("COMMS_FEATURES", "")
        assert "guardian_copies" not in await listed(db)
    on_mongo(scenario)


def test_a_guardian_who_already_has_a_copy_still_counts_once_their_account_changes(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        await db.users.update_one({"id": "mom"}, {"$set": {"email": ""}})   # mom's copy went before this
        r = await send(api)
        assert r.status_code == 200, r.text
        assert r.json()["docusign_send"]["guardian_copies_sent"] == 2
        assert r.json()["docusign_send"]["guardian_copies_not_sent"] == 0
        assert len(ds.created) == 2
        assert (await listed(db))["guardian_copies"] == {"sent": 2, "not_sent": 0}
    on_mongo(scenario)


def test_the_rest_is_never_sent_in_another_mode(on_mongo, ds, monkeypatch):
    from test_docusign_sending import LIVE_HOSTS

    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)                                                    # sandbox: mom's test copy
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        for key, value in {**LIVE_HOSTS, "DOCUSIGN_LIVE_ENVELOPES_ENABLED": "true"}.items():
            monkeypatch.setenv(key, value)
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "send_mode_changed"
        assert len(ds.created) == 1
        assert (await listed(db))["guardian_copies"] == {"sent": 1, "not_sent": 1}
    on_mongo(scenario)


def test_changed_guardian_details_stop_the_rest_and_change_nothing(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        await db.guardian_links.update_one({"id": "gl-dad"}, {"$set": {"version": 2}})
        r = await send(api)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "AUTHORIZATION_CHANGED_RETRY"
        assert len(ds.created) == 1
        assert (await listed(db))["guardian_copies"] == {"sent": 1, "not_sent": 1}
    on_mongo(scenario)


def test_a_send_that_finds_a_copy_still_being_sent_never_takes_it_off_the_sent_list(on_mongo, ds):
    from datetime import datetime, timezone
    from core import docusign_envelopes as envelopes

    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        # Another send has claimed dad's copy and recorded it as sent; this one finds the claim still open.
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        row = fanout.child_row(parent, "dad", ["mgr", "dad"])
        row[envelopes.SEND_FIELD] = {"state": envelopes.CLAIMED, "claimed_at": datetime.now(timezone.utc).isoformat()}
        await db[REQUESTS].insert_one(row)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$addToSet": {f"{fanout.FANOUT_FIELD}.sent_user_ids": "dad"}})
        r = await send(api)
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == {"code": "send_in_progress",
                                      "message": "This agreement is being sent. Check again in a few minutes."}
        assert len(ds.created) == 1
        assert (await listed(db))["guardian_copies"] == {"sent": 2, "not_sent": 0}
    on_mongo(scenario)


def test_the_rest_is_never_sent_with_a_different_text(on_mongo, ds):
    from core import agreement_texts as texts

    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)                                                    # mom is sent version 1
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text="Boarding agreement\n1. Board is due on the 5th.\n",
                                created_by="mgr", expected_latest_version=1)
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "agreement_text_changed"
        assert len(ds.created) == 1
        assert (await listed(db))["guardian_copies"] == {"sent": 1, "not_sent": 1}
    on_mongo(scenario)


def test_a_retry_that_sends_one_missing_copy_is_a_send_even_if_another_still_cannot_go(on_mongo, ds):
    from test_docusign_sending import BARN, user

    async def scenario(db, api):
        await minor_setup(db)
        await db.users.insert_one(user("gran", email=""))
        await db.guardian_links.insert_one({"id": "gl-gran", "barn_id": BARN, "student_profile_id": "sp-teen",
                                            "guardian_user_id": "gran", "status": "active", "version": 1,
                                            "authority_scopes": ["DOCUMENT_SIGNATURE"]})
        await db.guardian_workflow_consents.insert_one({
            "id": "c-gran", "barn_id": BARN, "student_profile_id": "sp-teen", "guardian_user_id": "gran",
            "workflow": "document_signature", "scope_reference": "document_template:tpl-1:v1",
            "policy_version": "boarding_facility_services_agreement-v1", "status": "granted", "version": 1})
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        first = await send(api)
        assert first.status_code == 200 and first.json()["docusign_send"]["guardian_copies_sent"] == 1
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})   # gran still has none
        r = await send(api)
        assert r.status_code == 200, r.text
        assert r.json()["docusign_send"]["guardian_copies_sent"] == 2
        assert r.json()["docusign_send"]["guardian_copies_not_sent"] == 1
        assert len(ds.created) == 2
        assert await db.audit_log.count_documents({"action": "document_request.docusign_sent_to_guardians"}) == 2
        assert (await listed(db))["guardian_copies"] == {"sent": 2, "not_sent": 1}
    on_mongo(scenario)


def test_sending_again_when_nothing_is_missing_is_not_refused_for_a_newer_text(on_mongo, ds):
    from core import agreement_texts as texts

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)                                                    # both copies go on version 1
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text="Boarding agreement\n1. Board is due on the 5th.\n",
                                created_by="mgr", expected_latest_version=1)
        r = await send(api)
        assert r.status_code == 200, r.text
        assert r.json()["docusign_send"]["guardian_copies_not_sent"] == 0
        assert len(ds.created) == 2
    on_mongo(scenario)


def test_sending_again_in_another_mode_with_nothing_missing_keeps_the_agreements_mode(on_mongo, ds, monkeypatch):
    from test_docusign_sending import LIVE_HOSTS

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)                                                    # both copies go in test mode
        for key, value in {**LIVE_HOSTS, "DOCUSIGN_LIVE_ENVELOPES_ENABLED": "true"}.items():
            monkeypatch.setenv(key, value)
        assert (await send(api)).status_code == 200                        # nothing missing: a no-op
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent[fanout.FANOUT_FIELD]["mode"] == "sandbox"
        assert len(ds.created) == 2
    on_mongo(scenario)


def test_a_retry_catches_up_a_copy_an_earlier_send_did_not_record(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await add_gran_without_email(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)                                                    # mom's copy goes
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        assert (await send(api)).status_code == 200 and len(ds.created) == 2   # dad's copy goes; gran's can't
        # As if that send had stopped before recording dad's copy on the request:
        await db[REQUESTS].update_one({"id": "req-1"}, {"$pull": {f"{fanout.FANOUT_FIELD}.sent_user_ids": "dad"}})
        assert (await listed(db))["guardian_copies"] == {"sent": 1, "not_sent": 2}
        r = await send(api)                                                # nothing new can go (gran), but dad's copy is caught up
        assert r.status_code == 200, r.text
        assert len(ds.created) == 2
        assert (await listed(db))["guardian_copies"] == {"sent": 2, "not_sent": 1}
    on_mongo(scenario)


def test_a_retry_docusign_refuses_writes_nothing_to_the_request(on_mongo, ds):
    from core import docusign_envelopes as envelopes

    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        before = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        ds.create_result = envelopes.EnvelopeRejected("INVALID_EMAIL_ADDRESS_FOR_RECIPIENT")
        r = await send(api)
        assert r.status_code == 502 and r.json()["detail"]["code"] == "docusign_rejected"
        assert await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0}) == before
        assert await db.audit_log.count_documents({"action": "document_request.docusign_sent_to_guardians"}) == 1
        assert (await listed(db))["guardian_copies"] == {"sent": 1, "not_sent": 1}
    on_mongo(scenario)


def test_a_send_in_another_mode_reports_the_agreements_mode(on_mongo, ds, monkeypatch):
    from test_docusign_sending import LIVE_HOSTS

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)                                                    # both copies go in test mode
        for key, value in {**LIVE_HOSTS, "DOCUSIGN_LIVE_ENVELOPES_ENABLED": "true"}.items():
            monkeypatch.setenv(key, value)
        r = await send(api)
        assert r.status_code == 200 and r.json()["docusign_send"]["mode"] == "sandbox"
        modes = [row["metadata"]["docusign_mode"] async for row in
                 db.audit_log.find({"action": "document_request.docusign_sent_to_guardians"})]
        assert modes == ["sandbox", "sandbox"]
    on_mongo(scenario)


def test_the_copies_mode_holds_even_when_the_first_send_stopped_before_recording_it(on_mongo, ds, monkeypatch):
    from test_docusign_sending import LIVE_HOSTS

    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)                                                    # mom's test copy goes
        # As if that send had stopped before writing anything to the request:
        await db[REQUESTS].update_one({"id": "req-1"}, {"$unset": {fanout.FANOUT_FIELD: ""},
                                                         "$set": {"status": "draft", "local_status": "draft"}})
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        for key, value in {**LIVE_HOSTS, "DOCUSIGN_LIVE_ENVELOPES_ENABLED": "true"}.items():
            monkeypatch.setenv(key, value)
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "send_mode_changed"
        assert len(ds.created) == 1
    on_mongo(scenario)


def test_a_copy_to_a_guardian_no_longer_verified_still_sets_the_agreements_mode(on_mongo, ds):
    """The route passes fan_out only the guardians who pass the guardian check now; a guardian whose link lapsed
    (by its expiry, which leaves the request's state token as it was) drops out of that list, but the copy they
    were sent still says what the agreement is."""
    from core import agreement_texts as texts
    from core import docusign_envelopes as envelopes
    from test_docusign_sending import BARN

    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)                                                    # mom's test copy goes
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        text_row = await texts.latest(db, barn_id=BARN, template_id="tpl-1")
        try:
            await fanout.fan_out(db, collection=REQUESTS, parent=parent, guardians=["dad"],
                                 countersigner={"role": "facility_countersigner", "user_id": "mgr"},
                                 title="Boarding agreement", text_row=text_row, send_mode="live", extra_update={})
        except envelopes.SendRefused as refused:
            assert refused.code == "send_mode_changed"
        else:
            raise AssertionError("dad's copy was sent live beside mom's test copy")
        assert len(ds.created) == 1
    on_mongo(scenario)
