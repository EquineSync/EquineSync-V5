"""FF-30-R006, founder answer of 28 Oct: a minor's agreement goes to every
verified guardian in a separate envelope; the first completed signature
completes the request, the other envelopes are voided through DocuSign, a
second completion is recorded as superseded (never a second consent), and the
other guardians are told at send and at completion. A minor never signs.

Real Mongo; DocuSign HTTP is faked (see test_docusign_sending.py).
"""
import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI

from core import docusign_envelopes as envelopes
from core import guardian_envelopes as fanout
from core.document_signing import docusign_hmac_signature
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from test_docusign_sending import BARN, MANAGER, ds, minor_setup, on_mongo, request_row, send  # noqa: F401

STAFF_ONLY = "guardian_staff_attention"   # core/guardian_envelopes.STAFF_FLAG: for staff only

WEBHOOK = {"DOCUSIGN_WEBHOOKS_ENABLED": "true", "DOCUSIGN_WEBHOOK_SECRET": "hook-secret",
           "DOCUSIGN_CONNECT_CONFIGURATION_ID": "cfg-1", "DOCUSIGN_ACCOUNT_ID": "acct"}


class Voids:
    def __init__(self):
        self.calls, self.fail = [], False


    def __call__(self, env, envelope_id, *, reason, timeout=15):
        self.calls.append(envelope_id)
        if self.fail:
            raise RuntimeError("DocuSign down")
        return "voided"


@pytest.fixture
def voids(monkeypatch):
    fake = Voids()
    monkeypatch.setattr(envelopes, "void_envelope", fake)
    monkeypatch.setattr(fanout, "VOID_RETRY_DELAYS", (0.01, 0.01))
    return fake


async def children(db):
    return sorted(await db[REQUESTS].find({fanout.PARENT_FIELD: "req-1"}, {"_id": 0}).to_list(10), key=lambda r: r["guardian_user_id"])


async def complete(db, row, at):
    await db[REQUESTS].update_one({"id": row["id"]}, {"$set": {"local_status": "completed", "status": "completed",
                                                               "provider_status": "completed", "provider_status_changed_at": at}})
    return await db[REQUESTS].find_one({"id": row["id"]}, {"_id": 0})


# ------------------------------------------------------------------ sending

def test_every_verified_guardian_gets_their_own_envelope_and_the_minor_none(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        r = await send(api)
        assert r.status_code == 200, r.text
        assert r.json()["docusign_send"] == {"state": "sent_to_guardians", "mode": "sandbox",
                                             "guardian_copies_sent": 2, "guardian_copies_not_sent": 0}
        assert len(ds.created) == 2
        names = [[s["name"] for s in body["recipients"]["signers"]] for body in ds.created]
        # The barn countersigns first, so each envelope completes exactly when its guardian signs.
        assert sorted(names) == [["Mia Manager", "Dad"], ["Mia Manager", "Mom"]]
        assert all("Teen" not in n for n in sum(names, []))
        rows = await children(db)
        assert [r["guardian_user_id"] for r in rows] == ["dad", "mom"]
        assert all(r["provider_envelope_id"] and r["local_status"] == "sent" for r in rows)
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent["provider_envelope_id"] is None and parent["local_status"] == "sent"
        assert sorted(parent[fanout.FANOUT_FIELD]["sent_user_ids"]) == ["dad", "mom"]
        told = await db.notifications.find({"event_type": "document_request.guardian_copies_sent"}, {"_id": 0}).to_list(10)
        assert sorted(n["user_id"] for n in told) == ["dad", "mom"]
        # Sending again sends nothing new.
        assert (await send(api)).status_code == 200 and len(ds.created) == 2
    on_mongo(scenario)


def test_only_guardians_the_guard_accepts_are_sent_a_copy(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db, consent_for=("mom",))                       # dad is linked but gave no consent
        r = await send(api)
        assert r.status_code == 200 and r.json()["docusign_send"]["guardian_copies_sent"] == 1
        assert [r["guardian_user_id"] for r in await children(db)] == ["mom"]
        await db.guardian_links.update_many({}, {"$set": {"status": "revoked"}})
        await db[REQUESTS].delete_many({fanout.PARENT_FIELD: "req-1"})
        await db[REQUESTS].update_one({"id": "req-1"}, {"$unset": {fanout.FANOUT_FIELD: ""}})
        assert (await send(api)).status_code == 403                        # nobody qualifies now
        assert await db.audit_log.count_documents({"action": "document_request.guardian_minor_blocked"}) == 1
    on_mongo(scenario)


def test_a_minor_without_a_student_profile_is_refused_not_guessed(on_mongo, ds):
    async def scenario(db, api):
        await db[REQUESTS].insert_one(request_row(minor_status="minor_13_to_17", required_signer_user_ids=["mom"],
                                                  signer_roles=["guardian", "subject", "facility_countersigner"]))
        r = await send(api)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "student_profile_required" and ds.created == []
    on_mongo(scenario)


def test_a_request_marked_adult_about_a_minor_goes_to_the_guardians(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"minor_status": "adult", "subject_user_id": "teen"}})
        assert (await send(api)).status_code == 200
        assert sorted(r["guardian_user_id"] for r in await children(db)) == ["dad", "mom"]
        assert all("Teen" not in [s["name"] for s in b["recipients"]["signers"]] for b in ds.created)
    on_mongo(scenario)


def test_a_changed_guardian_state_since_the_request_is_refused(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"guardian_guard_state_token": "stale-token"}})
        assert (await send(api)).status_code == 403 and ds.created == []
    on_mongo(scenario)


def test_a_legacy_row_without_a_guard_workflow_still_needs_consent(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db, consent_for=("mom",))
        await db[REQUESTS].update_one({"id": "req-1"}, {"$unset": {"guardian_guard_workflow": ""}})
        assert (await send(api)).status_code == 200
        assert [r["guardian_user_id"] for r in await children(db)] == ["mom"]
    on_mongo(scenario)


def test_a_guardians_copy_is_not_sent_by_itself_and_stays_out_of_the_lists(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        copy = (await children(db))[0]
        r = await send(api, copy["id"])
        assert r.status_code == 422 and r.json()["detail"]["code"] == "guardian_copy"
        from routes.document_signatures import build_router
        app = FastAPI()
        app.include_router(build_router(get_current_user=lambda: MANAGER, db=db), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as docs:
            listed = (await docs.get("/api/document-signatures/requests")).json()["requests"]
        assert [row["id"] for row in listed] == ["req-1"]
    on_mongo(scenario)


# ------------------------------------------------------------------ settling

def test_the_first_signature_counts_the_rest_are_voided_and_the_others_told(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        signed = await complete(db, mom, "2026-10-28T10:00:00Z")
        consent = await fanout.settle(db, collection=REQUESTS, child=signed)
        assert consent["guardian_user_id"] == "mom" and consent["row_id"] == mom["id"]
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent["local_status"] == "completed" and parent[fanout.CONSENT_FIELD]["completed_at"] == "2026-10-28T10:00:00Z"
        assert voids.calls == [dad["provider_envelope_id"]]
        dad, mom = await children(db)
        assert mom[fanout.ROLE_FIELD] == "counted" and dad[fanout.VOID_FIELD]["state"] == "voided"
        told = await db.notifications.find({"event_type": "document_request.guardian_signed"}, {"_id": 0}).to_list(10)
        assert [n["user_id"] for n in told] == ["dad"]
        # Once a guardian has signed, the agreement is not sent again.
        again = await send(api)
        assert again.status_code == 409 and again.json()["detail"]["code"] == "already_signed" and len(ds.created) == 2
        # Settling again changes nothing and voids nothing twice.
        await fanout.settle(db, collection=REQUESTS, child=mom)
        assert voids.calls == [dad["provider_envelope_id"]]
        assert await db.notifications.count_documents({"event_type": "document_request.guardian_signed"}) == 1
    on_mongo(scenario)


def test_two_completions_keep_the_earlier_and_the_later_is_superseded_whatever_the_order(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        later = await complete(db, mom, "2026-10-28T10:00:05Z")
        earlier = await complete(db, dad, "2026-10-28T10:00:01Z")
        # The later completion is settled first; the earlier one then takes over.
        await fanout.settle(db, collection=REQUESTS, child=later)
        await fanout.settle(db, collection=REQUESTS, child=earlier)
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent[fanout.CONSENT_FIELD]["guardian_user_id"] == "dad"
        dad, mom = await children(db)
        assert dad[fanout.ROLE_FIELD] == "counted" and mom[fanout.ROLE_FIELD] == "superseded"
        assert voids.calls == []                                            # both completed: nothing left to void
    on_mongo(scenario)


def test_a_settle_with_a_stale_view_never_replaces_an_earlier_consent(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        # Another settle already recorded dad's earlier completion; this one still sees only mom's.
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {fanout.CONSENT_FIELD: {
            "guardian_user_id": "dad", "row_id": dad["id"], "completed_at": "2026-10-28T09:59:00Z",
            "order_key": f"2026-10-28T09:59:00Z|{dad['provider_envelope_id']}"}}})
        later = await complete(db, mom, "2026-10-28T10:00:00Z")
        consent = await fanout.settle(db, collection=REQUESTS, child=later)
        assert consent["guardian_user_id"] == "dad"
        assert {r["guardian_user_id"]: r[fanout.ROLE_FIELD] for r in await children(db)} == {"dad": "counted", "mom": "superseded"}
    on_mongo(scenario)


def test_concurrent_settles_agree_on_one_consent(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        a = await complete(db, mom, "2026-10-28T10:00:00Z")
        b = await complete(db, dad, "2026-10-28T10:00:00Z")                # the same instant: envelope id decides
        await asyncio.gather(*(fanout.settle(db, collection=REQUESTS, child=c) for c in (a, b, a, b)))
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        first = min((a, b), key=lambda r: r["provider_envelope_id"])
        assert parent[fanout.CONSENT_FIELD]["row_id"] == first["id"]
        roles = {r["id"]: r[fanout.ROLE_FIELD] for r in await children(db)}
        assert sorted(roles.values()) == ["counted", "superseded"]
    on_mongo(scenario)


def test_a_void_that_fails_is_retried_by_the_next_settle_and_never_runs_twice_at_once(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        signed = await complete(db, mom, "2026-10-28T10:00:00Z")
        voids.fail = True
        await fanout.settle(db, collection=REQUESTS, child=signed)
        assert (await children(db))[0][fanout.VOID_FIELD]["state"] == "void_failed"
        assert voids.calls == [dad["provider_envelope_id"]] * 3               # tried at once, then twice more
        voids.fail = False
        await fanout.settle(db, collection=REQUESTS, child=signed)           # too soon: the back-off holds it
        assert len(voids.calls) == 3
        await db[REQUESTS].update_one({"id": dad["id"]}, {"$set": {f"{fanout.VOID_FIELD}.at": "2026-01-01T00:00:00+00:00"}})
        await asyncio.gather(fanout.settle(db, collection=REQUESTS, child=signed),
                             fanout.settle(db, collection=REQUESTS, child=signed))
        assert voids.calls == [dad["provider_envelope_id"]] * 4               # then exactly one retry, not two
        assert (await children(db))[0][fanout.VOID_FIELD]["state"] == "voided"
    on_mongo(scenario)


def test_nothing_settles_before_any_guardian_signs(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, _mom = await children(db)
        assert await fanout.settle(db, collection=REQUESTS, child=dad) is None
        assert voids.calls == [] and (await db[REQUESTS].find_one({"id": "req-1"}))["local_status"] == "sent"
    on_mongo(scenario)


@pytest.mark.parametrize("features", ["docusign_send", "docusign_send,signature_webhook_gate"])
def test_a_signed_copy_reaching_the_webhook_completes_the_request(on_mongo, ds, voids, monkeypatch, features):
    for key, value in WEBHOOK.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("COMMS_FEATURES", features)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        from routes.document_signatures import build_router
        app = FastAPI()
        app.include_router(build_router(get_current_user=lambda: {}, db=db), prefix="/api")
        payload = {"event": "envelope-completed", "configurationId": "cfg-1", "generatedDateTime": "2026-10-28T10:00:00Z",
                   "data": {"accountId": "acct", "envelopeId": mom["provider_envelope_id"],
                            "envelopeSummary": {"status": "completed", "statusChangedDateTime": "2026-10-28T10:00:00Z"}}}
        body = json.dumps(payload).encode()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as hook:
            r = await hook.post("/api/document-signatures/docusign/webhook", content=body, headers={
                "Content-Type": "application/json", "X-DocuSign-Signature-1": docusign_hmac_signature(body, "hook-secret")})
        assert r.status_code == 200, r.text
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})   # the consent is recorded before the answer
        assert parent["local_status"] == "completed" and parent[fanout.CONSENT_FIELD]["guardian_user_id"] == "mom"
        await fanout.drain()                                                  # the void runs after it
        assert voids.calls == [dad["provider_envelope_id"]]
    on_mongo(scenario)


# Review findings (28 Oct, slice 1b): who is a guardian, one bad account, voids
# that must be retried, a copy sent after the first signature, other readers,
# all copies ending, ended links, notices, completion times.

def test_a_student_now_adult_gets_no_guardian_copies(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db.student_profiles.update_one({"id": "sp-teen"}, {"$set": {"minor_status": "adult"}})
        assert (await send(api)).status_code == 403 and ds.created == []   # "allow" with nobody qualifying is not a guardian
    on_mongo(scenario)


def test_every_linked_guardian_counts_even_if_the_request_names_only_one(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"required_signer_user_ids": ["mom"]}})
        assert (await send(api)).status_code == 200
        assert [r["guardian_user_id"] for r in await children(db)] == ["dad", "mom"]
    on_mongo(scenario)


def test_one_guardians_unusable_account_does_not_hold_back_the_others(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        r = await send(api)
        assert r.status_code == 200 and r.json()["docusign_send"]["guardian_copies_sent"] == 1
        assert r.json()["docusign_send"]["guardian_copies_not_sent"] == 1
        assert [r["guardian_user_id"] for r in await children(db)] == ["mom"]
    on_mongo(scenario)


def test_a_copy_sent_after_the_first_signature_is_voided(on_mongo, ds, voids, monkeypatch):
    real_send = envelopes.send

    async def scenario(db, api):
        await minor_setup(db)

        order = []

        async def send_then_first_signs(db_, **kw):
            out = await real_send(db_, **kw)
            order.append(kw["doc"]["guardian_user_id"])
            if len(order) == 1:                                              # the first copy is signed at once,
                row = await db_[REQUESTS].find_one({"id": kw["doc"]["id"]}, {"_id": 0})   # before the next exists
                await fanout.settle(db_, collection=REQUESTS, child=await complete(db_, row, "2026-10-28T10:00:00Z"))
            return out
        monkeypatch.setattr(envelopes, "send", send_then_first_signs)
        assert (await send(api)).status_code == 200
        rows = {r["guardian_user_id"]: r for r in await children(db)}
        late = rows[order[1]]
        assert late["provider_envelope_id"] and voids.calls == [late["provider_envelope_id"]]
        assert late[fanout.VOID_FIELD]["state"] == "voided"
    on_mongo(scenario)


def test_a_void_left_mid_way_is_reclaimed_and_swept(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        signed = await complete(db, mom, "2026-10-28T10:00:00Z")
        voids.fail = True
        await fanout.settle(db, collection=REQUESTS, child=signed)
        # A process stopped mid-void long ago: the sweep picks it up.
        await db[REQUESTS].update_one({"id": dad["id"]}, {"$set": {fanout.VOID_FIELD: {"state": "voiding", "at": "2026-01-01T00:00:00+00:00"}}})
        voids.fail = False
        assert await fanout.sweep_pending_voids(db, collection=REQUESTS) == 1
        assert (await children(db))[0][fanout.VOID_FIELD]["state"] == "voided"
        assert await fanout.sweep_pending_voids(db, collection=REQUESTS) == 0
    on_mongo(scenario)


@pytest.mark.parametrize("status,code,expected", [(400, "ENVELOPE_CANNOT_VOID_INVALID_STATE", "not_voidable"),
                                                  (429, "HOURLY_APIINVOCATION_LIMIT_EXCEEDED", None),
                                                  (401, "USER_AUTHENTICATION_FAILED", None), (200, "", "voided")])
def test_only_an_invalid_state_answer_ends_a_void(monkeypatch, status, code, expected):
    import requests

    class Response:
        status_code = status

        def json(self):
            return {"errorCode": code}
    monkeypatch.setattr(envelopes, "_session", lambda env: {"base": "https://demo.docusign.net/restapi/v2.1/accounts/a", "auth": "x"})
    monkeypatch.setattr(requests, "put", lambda *a, **k: Response())
    if expected is None:
        with pytest.raises(RuntimeError):
            envelopes.void_envelope({}, "env-1", reason="r")
    else:
        assert envelopes.void_envelope({}, "env-1", reason="r") == expected


def test_when_every_copy_ends_unsigned_the_request_says_so(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        await db[REQUESTS].update_many({fanout.PARENT_FIELD: "req-1"}, {"$set": {"local_status": "expired"}})
        await db[REQUESTS].update_one({"id": mom["id"]}, {"$set": {"local_status": "declined"}})
        assert await fanout.settle(db, collection=REQUESTS, child=mom) is None
        assert (await db[REQUESTS].find_one({"id": "req-1"}))["local_status"] == "declined"
    on_mongo(scenario)


def test_a_guardian_whose_link_ended_cannot_be_the_consent(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        await db.guardian_links.update_one({"id": "gl-mom"}, {"$set": {"status": "revoked"}})
        early = await complete(db, mom, "2026-10-28T09:00:00Z")
        assert await fanout.settle(db, collection=REQUESTS, child=early) is None
        late = await complete(db, dad, "2026-10-28T10:00:00Z")
        consent = await fanout.settle(db, collection=REQUESTS, child=late)
        assert consent["guardian_user_id"] == "dad"
        assert {r["guardian_user_id"]: r[fanout.ROLE_FIELD] for r in await children(db)} == {"dad": "counted", "mom": "not_counted"}
        assert await db.notifications.count_documents({"event_type": "document_request.guardian_signature_not_counted",
                                                       "user_id": "mom"}) == 1
    on_mongo(scenario)


def test_completion_times_compare_as_instants_not_strings():
    a = {"provider_status_changed_at": "2026-10-28T10:00:01Z", "provider_envelope_id": "b"}
    b = {"provider_status_changed_at": "2026-10-28T10:00:01.5Z", "provider_envelope_id": "a"}
    c = {"provider_status_changed_at": "2026-10-28T05:00:00.9999999-05:00", "provider_envelope_id": "z"}
    assert sorted([b, c, a], key=fanout._completion_key) == [c, a, b]
    assert fanout._completion_key({"provider_status_changed_at": "garbage"}).startswith("9999")


def test_copies_stay_out_of_paperwork_review_and_private_fields_out_of_projections(on_mongo, ds):
    async def scenario(db, api):
        from core import paperwork_review
        from core.document_workflows import project_document_record
        await minor_setup(db)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"subject_user_id": "teen"}})
        await send(api)
        await db.account_memberships.insert_one({"user_id": "teen", "barn_id": BARN, "membership_status": "active",
                                                 "role": "horse_owner"})
        await db.document_templates.update_one({"id": "tpl-1"}, {"$set": {"required_for_roles": ["horse_owner"]}})
        review = await paperwork_review.review(db, barn_id=BARN, subject_user_id="teen")
        ids = [src["id"] for item in review["items"] for src in item["sources"] if src["kind"] == "document_request"]
        assert ids == ["req-1"]
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        copy = (await children(db))[0]
        for row in (parent, copy):
            out = project_document_record(row)
            assert not set(out) & {"guardian_fanout", "guardian_consent", "guardian_user_id", "guardian_copy",
                                   "guardian_void", "guardian_envelope_of"}
    on_mongo(scenario)


def test_every_other_guardian_is_told_once_and_never_the_one_who_counts(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        later = await complete(db, mom, "2026-10-28T10:00:05Z")
        earlier = await complete(db, dad, "2026-10-28T10:00:01Z")
        await fanout.settle(db, collection=REQUESTS, child=earlier)
        await fanout.settle(db, collection=REQUESTS, child=later)
        told = await db.notifications.find({"event_type": "document_request.guardian_signed"}, {"_id": 0}).to_list(10)
        assert [n["user_id"] for n in told] == ["mom"] and "cancelled" not in told[0]["summary"].split(".")[0]
    on_mongo(scenario)


# Review round 2 (28 Oct): void bookkeeping, back-off and cap, after-answer
# voids, unmatched webhooks, ended copies, the full guard for a signer.

def test_a_copy_that_ends_on_its_own_needs_no_void_and_is_not_swept(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        signed = await complete(db, mom, "2026-10-28T10:00:00Z")
        voids.fail = True
        await fanout.settle(db, collection=REQUESTS, child=signed)
        await db[REQUESTS].update_one({"id": dad["id"]}, {"$set": {"local_status": "declined"}})
        await fanout.settle(db, collection=REQUESTS, child=signed)
        assert (await children(db))[0][fanout.VOID_FIELD]["state"] == "not_needed"
        await db[REQUESTS].update_one({"id": dad["id"]}, {"$set": {f"{fanout.VOID_FIELD}.at": "2026-01-01T00:00:00+00:00"}})
        assert await fanout.sweep_pending_voids(db, collection=REQUESTS) == 0
    on_mongo(scenario)


def test_failed_voids_back_off_and_are_handed_to_staff_after_the_cap(on_mongo, ds, voids, monkeypatch):
    monkeypatch.setattr(fanout, "VOID_MAX_ATTEMPTS", 2)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        signed = await complete(db, mom, "2026-10-28T10:00:00Z")
        voids.fail = True
        await fanout.settle(db, collection=REQUESTS, child=signed)          # attempt 1
        assert await fanout.sweep_pending_voids(db, collection=REQUESTS) == 0   # just tried: backing off
        await fanout.settle(db, collection=REQUESTS, child=signed)          # a burst of events is held off too
        assert (await children(db))[0][fanout.VOID_FIELD]["attempts"] == 1
        await db[REQUESTS].update_one({"id": dad["id"]}, {"$set": {f"{fanout.VOID_FIELD}.at": "2026-01-01T00:00:00+00:00"}})
        assert await fanout.sweep_pending_voids(db, collection=REQUESTS) == 1   # attempt 2 reaches the cap
        assert (await children(db))[0][fanout.VOID_FIELD]["state"] == "abandoned"
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent["guardian_attention"] == "void_abandoned" and parent.get(STAFF_ONLY) == ["void_abandoned"], parent
        assert "provider_attention" not in parent, parent   # staff's, never the guardians' own page (round 6 review, 3)
        await db[REQUESTS].update_one({"id": dad["id"]}, {"$set": {f"{fanout.VOID_FIELD}.at": "2026-01-01T00:00:00+00:00"}})
        assert await fanout.sweep_pending_voids(db, collection=REQUESTS) == 0   # never again
    on_mongo(scenario)


def test_an_envelope_docusign_no_longer_has_is_not_retried(monkeypatch):
    import requests

    class Response:
        status_code = 404

        def json(self):
            return {"errorCode": "ENVELOPE_DOES_NOT_EXIST"}
    monkeypatch.setattr(envelopes, "_session", lambda env: {"base": "https://demo.docusign.net/restapi/v2.1/accounts/a", "auth": "x"})
    monkeypatch.setattr(requests, "put", lambda *a, **k: Response())
    assert envelopes.void_envelope({}, "env-gone", reason="r") == "not_voidable"


def test_an_unmatched_webhook_still_retries_unfinished_voids(on_mongo, ds, voids, monkeypatch):
    for key, value in WEBHOOK.items():
        monkeypatch.setenv(key, value)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        voids.fail = True
        await fanout.settle(db, collection=REQUESTS, child=await complete(db, mom, "2026-10-28T10:00:00Z"))
        await db[REQUESTS].update_one({"id": dad["id"]}, {"$set": {f"{fanout.VOID_FIELD}.at": "2026-01-01T00:00:00+00:00"}})
        voids.fail = False
        from routes.document_signatures import build_router
        app = FastAPI()
        app.include_router(build_router(get_current_user=lambda: {}, db=db), prefix="/api")
        body = json.dumps({"event": "envelope-sent", "configurationId": "cfg-1",
                           "data": {"accountId": "acct", "envelopeId": "someone-elses",
                                    "envelopeSummary": {"status": "sent"}}}).encode()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as hook:
            r = await hook.post("/api/document-signatures/docusign/webhook", content=body, headers={
                "Content-Type": "application/json", "X-DocuSign-Signature-1": docusign_hmac_signature(body, "hook-secret")})
        assert r.status_code == 200 and r.json()["matched"] is False
        await fanout.drain()
        assert (await children(db))[0][fanout.VOID_FIELD]["state"] == "voided"
    on_mongo(scenario)


def test_once_every_copy_ended_the_request_is_not_sent_again_or_relabelled(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        await db[REQUESTS].update_many({fanout.PARENT_FIELD: "req-1"}, {"$set": {"local_status": "expired"}})
        await fanout.settle(db, collection=REQUESTS, child=mom)
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "copies_ended"
        assert (await db[REQUESTS].find_one({"id": "req-1"}))["local_status"] == "expired" and len(ds.created) == 2
    on_mongo(scenario)


def test_a_signature_from_someone_no_longer_a_verified_guardian_goes_to_staff(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        # mom's consent was withdrawn after sending: the full guard, not just the link status, decides.
        await db.guardian_workflow_consents.update_one({"id": "c-mom"}, {"$set": {"status": "revoked"}})
        await db[REQUESTS].update_one({"id": dad["id"]}, {"$set": {"local_status": "expired"}})
        assert await fanout.settle(db, collection=REQUESTS, child=await complete(db, mom, "2026-10-28T10:00:00Z")) is None
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent["local_status"] == "sent" and parent.get(STAFF_ONLY) == ["signature_not_counted"], parent
        assert "provider_attention" not in parent, parent   # staff's, never the guardians' own page (round 6 review, 3)
        assert parent["guardian_attention"] == "signed_without_current_guardian_link"
    on_mongo(scenario)


def test_copies_stay_out_of_the_compliance_export(on_mongo, ds):
    async def scenario(db, api):
        from routes.report_exports import build_router
        await db.barns.insert_one({"id": BARN, "name": "Cedar"})
        await db[REQUESTS].insert_many([
            {"id": "req-x", "barn_id": BARN, "template_id": "t", "status": "sent", "created_at": "2026-10-28T00:00:00+00:00"},
            {"id": "req-x-g-abc", "barn_id": BARN, "template_id": "t", "status": "sent",
             "created_at": "2026-10-28T00:00:01+00:00", fanout.PARENT_FIELD: "req-x"}])
        admin = {**MANAGER, "role": "admin"}

        async def current():
            return admin
        app = FastAPI()
        app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as reports:
            r = await reports.post("/api/reports/families/compliance/export", json={"format": "manifest"})
        assert r.status_code == 200, r.text
        section = next(s for s in r.json()["sections"] if s["source_key"] == "document_requests")
        assert [row["id"] for row in section["rows"]] == ["req-x"]
    on_mongo(scenario)



# Review round 3 (28 Oct): owed voids survive a restart, ended requests stay
# ended, the send's workflow is the completion's, no wrong notice to the winner.

def test_a_void_owed_when_the_process_stops_is_finished_by_the_sweep(on_mongo, ds, voids, monkeypatch):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        dropped = []
        monkeypatch.setattr(fanout, "_spawn", lambda coro: (dropped.append(coro), coro.close()))   # the process stops
        await fanout.settle(db, collection=REQUESTS, child=await complete(db, mom, "2026-10-28T10:00:00Z"), background=True)
        assert dropped and voids.calls == []
        assert (await children(db))[0][fanout.VOID_FIELD]["state"] == "pending"           # recorded before any call
        assert await fanout.sweep_pending_voids(db, collection=REQUESTS) == 1
        assert voids.calls == [dad["provider_envelope_id"]] and (await children(db))[0][fanout.VOID_FIELD]["state"] == "voided"
    on_mongo(scenario)


def test_a_request_flagged_for_staff_is_not_sent_again(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"provider_attention": True, "guardian_attention": "void_abandoned"}})
        r = await send(api)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "copies_ended"
        assert (await db[REQUESTS].find_one({"id": "req-1"}))["local_status"] == "sent" and len(ds.created) == 2
    on_mongo(scenario)


def test_the_send_records_the_workflow_the_completion_check_uses(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$unset": {"guardian_guard_workflow": ""}})
        await send(api)
        assert (await db[REQUESTS].find_one({"id": "req-1"}))["guardian_guard_workflow"] == "document_signature"
    on_mongo(scenario)


def test_the_guardian_who_counts_is_never_told_their_signature_did_not(on_mongo, ds, voids):
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        signed = await complete(db, mom, "2026-10-28T10:00:00Z")
        await fanout.settle(db, collection=REQUESTS, child=signed)
        await db.guardian_links.update_one({"id": "gl-mom"}, {"$set": {"status": "revoked"}})   # ends after she counted
        await fanout.settle(db, collection=REQUESTS, child=signed)
        assert await db.notifications.count_documents({"event_type": "document_request.guardian_signature_not_counted"}) == 0
        assert (await db[REQUESTS].find_one({"id": "req-1"}))[fanout.CONSENT_FIELD]["guardian_user_id"] == "mom"
    on_mongo(scenario)


# ------------------------------------------------------------------ withheld guardians (C48)

async def withhold(db, gid):
    """A protected report about this guardian, naming the student, that withholds them from notices (HLF-115, C48)."""
    await db.safeguarding_reports.insert_one({"id": f"sg-{gid}", "barn_id": BARN, "student_profile_id": "sp-teen",
                                              "about_user_id": gid, "guardian_notice_exception": True, "status": "open"})


def test_a_guardian_withheld_after_the_send_isnt_told_another_guardian_signed(on_mongo, ds, voids):
    # CodeRabbit's review of b5f13014 on #2095: settlement told every other copy holder from the stored rows, so a
    # guardian withheld since their copy went was still told that the agreement was signed.
    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        await withhold(db, "dad")
        consent = await fanout.settle(db, collection=REQUESTS, child=await complete(db, mom, "2026-10-28T10:00:00Z"))
        assert consent["guardian_user_id"] == "mom"
        assert voids.calls == [dad["provider_envelope_id"]]   # their copy is still voided
        assert await db.notifications.count_documents({"event_type": "document_request.guardian_signed"}) == 0
    on_mongo(scenario)


def test_when_only_the_notice_list_cant_be_read_no_guardian_is_told_and_the_signature_still_counts(on_mongo, ds, voids,
                                                                                                   monkeypatch, caplog):
    # The notices' own read of who is withheld fails, while settlement's read of the withholding works (nobody is
    # withheld): the signature counts, and nobody is told, as _notify fails closed (CodeRabbit on #2095, its review of
    # b5f13014). Restored beside the next test, whose reads both fail, so no notice is ever reached there.
    async def scenario(db, api):
        from pymongo.errors import PyMongoError
        from core import safeguarding
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)

        async def unreadable(*args, **kwargs):
            raise PyMongoError("the reports couldn't be read")
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", unreadable)
        consent = await fanout.settle(db, collection=REQUESTS, child=await complete(db, mom, "2026-10-28T10:00:00Z"))
        assert consent["guardian_user_id"] == "mom"
        assert voids.calls == [dad["provider_envelope_id"]]   # dad's copy is still voided
        assert await db.notifications.count_documents({"event_type": "document_request.guardian_signed"}) == 0
        assert "nobody is told" in caplog.text
    on_mongo(scenario)


def test_when_withheld_guardians_cant_be_read_no_guardian_is_told_and_no_signature_counts_yet(on_mongo, ds, voids,
                                                                                             monkeypatch, caplog):
    # The lead's ruling on #2117 (7882430142): with the reports unreadable, a signature may be one made while its
    # guardian is withheld, so it doesn't count until they can be read (it did, before).
    async def scenario(db, api):
        from pymongo.errors import PyMongoError
        from core import safeguarding
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)

        async def unreadable(*args, **kwargs):
            raise PyMongoError("the reports couldn't be read")
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", unreadable)
        monkeypatch.setattr(safeguarding, "guardian_notice_exception_periods", unreadable)
        consent = await fanout.settle(db, collection=REQUESTS, child=await complete(db, mom, "2026-10-28T10:00:00Z"))
        assert consent is None and fanout.CONSENT_FIELD not in await db[REQUESTS].find_one({"id": "req-1"})
        assert voids.calls == []   # nothing counts, so no copy is voided
        assert await db.notifications.count_documents({"event_type": "document_request.guardian_signed"}) == 0
        assert "so no signature counts yet" in caplog.text
    on_mongo(scenario)
