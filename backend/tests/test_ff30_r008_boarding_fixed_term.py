"""#1701 PR 3 proposed contract, exercised through the ordinary manager routers.

The isolated Mongo fixture injects a fictional manager at the auth dependency.
Only provider creation/lookup, signed-copy HTTP and private storage use the
existing substitutes. The outbound PDF is real; the returned "signed copy"
adds a fictional PDF comment to those bytes. Signer metadata and certificate
evidence come from the synthetic provider.
Review also reads an unaccepted offer created as a separate ordinary draft.
"""
import asyncio
import base64
import json
import uuid
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import httpx
import pytest
from fastapi import FastAPI

from core import agreement_text_receipts as receipts
from core import docusign_envelopes as envelopes
from core import docusign_signed_copies as copies
from core import paperwork_review
from core.document_signing import docusign_hmac_signature
from core.mongo import mongo_client_kwargs
from test_docusign_sending import SANDBOX, ds, pdf_text  # noqa: F401 -- reuse the provider fixture
from test_ff30_r006_signed_copies import FakeDocuSign as CopyProvider
from test_ff30_r006_signed_copies import envelope, wire
from test_signature_webhook_gate import ENV as WEBHOOK_ENV
from test_signature_webhook_gate import event

DOCUMENT_TYPE = "boarding_facility_services_agreement"
DOCUMENTS = "/api/document-signatures"
REQUESTS = f"{DOCUMENTS}/requests"
BARN = "fictional-boarding-barn"
OWNER = "fictional-adult-owner"
MANAGER = {"id": "fictional-manager", "role": "barn_manager", "barn_id": BARN,
           "full_name": "Fictional Manager", "email": "manager@example.test"}
COUNTERSIGNER = {**MANAGER, "id": "fictional-countersigner", "full_name": "Fictional Countersigner",
                 "email": "countersigner@example.test"}
TEMPLATE_TEXT = "Fictional boarding agreement\nThe owner supplies a labeled halter.\n"
REVISED_TEXT = "Fictional boarding agreement\nThe owner supplies a labeled lead rope.\n"
TERM = {"effective_from": "2025-10-01", "effective_through": "2026-12-31", "continuation": "none"}
LATER_TERM = {"effective_from": "2027-01-01", "effective_through": "2027-12-31", "continuation": "none"}
SENT_AT = datetime(2025, 10, 1, 12, tzinfo=timezone.utc)
COMPLETED_AT = "2025-10-01T15:00:00Z"
COMMS = "docusign_send,signature_webhook_gate"
COMMS_WITH_TERMS = f"{COMMS},boarding_agreement_terms"
TERM_CAPABILITY = "boarding_agreement_terms_enabled"


@pytest.fixture
def ordinary_boarding(mongo_url, _require_mongo, monkeypatch, ds):
    from motor.motor_asyncio import AsyncIOMotorClient
    from routes import agreement_texts, document_signatures, docusign_sending
    from routes import paperwork_review as review_route

    for key in ("DOCUSIGN_WEBHOOKS_ENABLED", "DOCUSIGN_WEBHOOK_SECRET", "DOCUSIGN_CONNECT_CONFIGURATION_ID"):
        monkeypatch.setenv(key, WEBHOOK_ENV[key])
    monkeypatch.setenv("AI_FEATURES", "agreement_explanation")
    monkeypatch.setattr(envelopes, "_now", lambda: SENT_AT)
    monkeypatch.setattr(document_signatures, "_now_iso", lambda: SENT_AT.isoformat())
    # Use synthetic boundaries even if copy checking starts sooner than expected.
    provider, store = wire(monkeypatch, CopyProvider(status=503))

    def run(scenario, *, terms=False):
        monkeypatch.setenv("COMMS_FEATURES", COMMS_WITH_TERMS if terms else COMMS)

        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["codex_boarding_fixed_term_" + uuid.uuid4().hex]
            try:
                await db.users.insert_many([
                    {**MANAGER, "account_status": "active"},
                    {**COUNTERSIGNER, "account_status": "active"},
                    {"id": OWNER, "barn_id": BARN, "role": "horse_owner", "minor_status": "adult",
                     "account_status": "active", "full_name": "Fictional Adult Owner", "email": "owner@example.test"},
                ])
                await db.account_memberships.insert_one(
                    {"user_id": OWNER, "barn_id": BARN, "role": "horse_owner", "membership_status": "active"}
                )
                app = FastAPI()
                app.state.quick_add_db = db

                def current_user():
                    return MANAGER

                app.include_router(document_signatures.build_router(
                    db=db, get_current_user=current_user, include_webhook=False), prefix="/api")
                app.include_router(document_signatures.build_webhook_router(db=db), prefix="/api")
                for routes in (agreement_texts, docusign_sending, review_route):
                    app.include_router(routes.build_router(db=db, get_current_user=current_user), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
                    template = response_json(await api.post(f"{DOCUMENTS}/templates", json={
                        "document_type": DOCUMENT_TYPE, "status": "active",
                    }, headers={"X-Editor-Request-ID": "fictional-boarding-template"}))
                    version = await save_text(api, template["id"], TEMPLATE_TEXT, 0)
                    await scenario(db, api, template["id"], version, provider, store)
            finally:
                await copies.drain()
                await client.drop_database(db.name)
                client.close()

        asyncio.run(go())

    return run


def response_json(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


async def save_text(api, template_id, text, prior_version):
    return response_json(await api.post(f"{DOCUMENTS}/templates/{template_id}/texts", json={
        "text": text, "expected_latest_version": prior_version,
    }), 201)


async def create_request(api, template_id, term=None):
    action = term["effective_from"] if term else "undated"
    row = response_json(await api.post(REQUESTS, json={
        "template_id": template_id, "subject_user_id": OWNER,
        "facility_countersigner_user_id": COUNTERSIGNER["id"],
        **({"boarding_term": term} if term else {}),
    }, headers={"X-Editor-Request-ID": "fictional-boarding-" + action}))
    assert row["status"] == "draft" and row["minor_status"] == "adult"
    assert row["signer_roles"] == ["subject", "facility_countersigner"]
    return row["id"]


async def stored(db, rid):
    return await db.document_requests.find_one({"id": rid}, {"_id": 0})


def send(api, rid, countersigner=COUNTERSIGNER):
    return api.post(f"{REQUESTS}/{rid}/docusign-send", json={"facility_countersigner_user_id": countersigner["id"]})


def document_bytes(body):
    [pdf] = body["documents"]
    assert pdf["fileExtension"] == "pdf"
    return base64.b64decode(pdf["documentBase64"], validate=True)


def provider_completion(provider, rid, envelope_id, body, *, both_signed=True):
    provider.document = document_bytes(body) + b"\n% Fictional provider completion\n"
    provider.envelope_json = envelope(
        rid, envelopeId=envelope_id, completedDateTime=COMPLETED_AT, customFields=body["customFields"],
        recipients={"signers": [
            {"recipientId": "1", "routingOrder": "1", "status": "completed",
             "signedDateTime": "2025-10-01T14:00:00Z"},
            {"recipientId": "2", "routingOrder": "2",
             **({"status": "completed", "signedDateTime": COMPLETED_AT} if both_signed else {"status": "delivered"})},
        ]},
    )
    provider.status = 200


async def completed_callback(api, envelope_id):
    payload = event("completed", COMPLETED_AT, envelope=envelope_id, name="envelope-completed")
    payload["data"]["accountId"] = SANDBOX["DOCUSIGN_ACCOUNT_ID"]
    raw = json.dumps(payload, separators=(",", ":")).encode()
    signature = docusign_hmac_signature(raw, WEBHOOK_ENV["DOCUSIGN_WEBHOOK_SECRET"])
    return response_json(await api.post(
        f"{DOCUMENTS}/docusign/webhook", content=raw, headers={"X-DocuSign-Signature-1": signature},
    ))


async def review_on(api, monkeypatch, day):
    at = datetime.fromisoformat(day).replace(hour=18, tzinfo=timezone.utc)

    class ReviewClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at.astimezone(tz) if tz else at.replace(tzinfo=None)

    monkeypatch.setattr(paperwork_review, "datetime", ReviewClock)
    review = response_json(await api.get(f"/api/paperwork-review/{OWNER}"))
    assert review["as_of"] == at.isoformat() and review["review_aid"] is True and review["binding"] is False
    [item] = review["items"]
    assert item["document_type"] == DOCUMENT_TYPE
    return item


def test_retry_adopts_the_shared_pdf_and_original_offered_term(ordinary_boarding, ds, monkeypatch):
    async def scenario(db, api, template_id, version, provider, _store):
        rid = await create_request(api, template_id, TERM)
        ds.create_result = RuntimeError("Fictional provider accepted the envelope before the response was lost")
        failed = response_json(await send(api, rid), 502)
        assert failed["detail"]["code"] == "docusign_outcome_unknown"
        [body] = ds.created
        [attempt] = (await stored(db, rid))["docusign_send"]["uncertain"]
        pdf = document_bytes(body)
        fields = {field["name"]: field["value"] for field in body["customFields"]["textCustomFields"]}
        assert fields["equinesync_request_id"] == rid
        assert fields["equinesync_attempt_id"] == attempt["attempt_id"]

        # Both attempts read the same dates from the request. The first
        # provider attempt ID binds them to the original text version,
        # rendered PDF and signer plan despite the retry's new text and signer.
        await db.document_requests.update_one({"id": rid}, {"$set": {
            "docusign_send.claimed_at": (SENT_AT - timedelta(minutes=11)).isoformat(),
        }})
        await save_text(api, template_id, REVISED_TEXT, 1)
        assert response_json(await api.get(REQUESTS))[TERM_CAPABILITY] is True
        monkeypatch.setenv("COMMS_FEATURES", COMMS)
        ds.create_result = None
        ds.existing = [{"envelope_id": "fictional-first-envelope", "attempt_id": attempt["attempt_id"],
                        "status": "sent", "created": SENT_AT.isoformat()}]
        response_json(await send(api, rid, MANAGER))
        adopted = await stored(db, rid)

        assert len(ds.created) == 1 and ds.lookups == [rid]
        assert adopted["provider_envelope_id"] == "fictional-first-envelope"
        assert adopted["docusign_send"]["adopted_earlier_envelope"] is True
        assert adopted["docusign_send"]["attempt_id"] != fields["equinesync_attempt_id"]
        assert adopted["docusign_send"]["sent"] == attempt["contents"]
        assert adopted["docusign_send"]["sent"]["pdf_sha256"] == sha256(pdf).hexdigest()
        assert adopted["docusign_send"]["sent"]["signers"] == [
            {"role": "subject", "user_id": OWNER, "routing_order": 1},
            {"role": "facility_countersigner", "user_id": COUNTERSIGNER["id"], "routing_order": 2},
        ]
        text_evidence = adopted[receipts.ENVELOPE_FIELD]
        assert text_evidence["version_id"] == version["id"] and text_evidence["sha256"] == version["sha256"]
        assert text_evidence["rendered_pdf_sha256"] == sha256(pdf).hexdigest()
        original = response_json(await api.get(f"{DOCUMENTS}/agreement-texts/{version['id']}"))
        assert original["text"] == TEMPLATE_TEXT

        # The one PDF attached to the shared envelope has both signers' tabs.
        content = " ".join(pdf_text(body).split())
        assert "The owner supplies a labeled halter." in content and "labeled lead rope" not in content
        signers = body["recipients"]["signers"]
        assert [(s["name"], s["routingOrder"], s["email"]) for s in signers] == [
            ("Fictional Adult Owner", "1", SANDBOX["DOCUSIGN_SANDBOX_SIGNER_EMAIL"]),
            ("Fictional Countersigner", "2", SANDBOX["DOCUSIGN_SANDBOX_SIGNER_EMAIL"]),
        ]
        for signer in signers:
            for kind in ("signHereTabs", "dateSignedTabs"):
                [tab] = signer["tabs"][kind]
                assert tab["anchorString"] in content
        assert "2025-10-01" in content or "October 1, 2025" in content
        assert "2026-12-31" in content or "December 31, 2026" in content
        assert adopted["docusign_send"]["sent"]["boarding_term"] == TERM
        assert adopted["boarding_term"] == TERM
        assert adopted.get("accepted_boarding_term") is None

        # The original envelope was adopted during the pause and can complete.
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS},docusign_signed_copies")
        provider_completion(provider, rid, adopted["provider_envelope_id"], body)
        await completed_callback(api, adopted["provider_envelope_id"])
        await copies.drain()
        accepted = (await stored(db, rid))["accepted_boarding_term"]
        assert accepted["attempt_id"] == attempt["attempt_id"]
        assert accepted["offer_sha256"] == attempt["contents"]["offer_sha256"]
        assert accepted["pdf_sha256"] == sha256(pdf).hexdigest() and accepted["version_id"] == version["id"]
        assert accepted["signers"][1]["user_id"] == COUNTERSIGNER["id"]
        assert {key: accepted[key] for key in TERM} == TERM

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("offered_term,both_signed", [
    pytest.param(TERM, True, id="verified"),
    pytest.param(TERM, False, id="incomplete"),
    pytest.param(None, True, id="historical-producer-off"),
])
def test_only_verified_completion_records_one_boarding_term(
    ordinary_boarding, ds, monkeypatch, offered_term, both_signed,
):
    async def scenario(db, api, template_id, version, provider, store):
        rid = await create_request(api, template_id, offered_term)
        if offered_term is None:
            draft = await stored(db, rid)
            assert "boarding_term" not in draft
            assert response_json(await api.get(REQUESTS)).get(TERM_CAPABILITY, False) is False
        response_json(await send(api, rid))
        sent = await stored(db, rid)
        envelope_id = sent["provider_envelope_id"]
        assert sent.get("accepted_boarding_term") is None

        # Observe the real status-only callback, before enabling the copy worker.
        callback_at = datetime(2025, 10, 1, 15, 1, tzinfo=timezone.utc)
        monkeypatch.setattr("routes.document_signatures._now_iso", callback_at.isoformat)
        monkeypatch.setattr(copies, "_now", lambda now=None: now or callback_at)
        callback = await completed_callback(api, envelope_id)
        assert callback["status"] == "completed"
        callback_only = await stored(db, rid)
        assert callback_only["provider_completion_evidence"] == "callback_only"
        assert callback_only.get("accepted_boarding_term") is None
        if offered_term is not None:
            review = await review_on(api, monkeypatch, "2026-12-04")
            assert "completion_evidence_callback_only" in review["uncertain"]
            assert review["uncertainty_messages"]["agreement_term_not_recorded"] == "Term not recorded."
            assert review.get("agreement_term") is None

        [body] = ds.created
        provider_completion(provider, rid, envelope_id, body, both_signed=both_signed)
        producer = COMMS_WITH_TERMS if offered_term is not None else COMMS
        monkeypatch.setenv("COMMS_FEATURES", f"{producer},docusign_signed_copies")
        assert (await completed_callback(api, envelope_id))["outcome"] == "duplicate"
        await copies.drain()
        checked = await stored(db, rid)
        if not both_signed:
            assert checked["signed_copy"]["reason"] == "envelope_signer_not_completed"
            assert checked["provider_completion_evidence"] == "callback_only"
            assert checked.get("accepted_boarding_term") is None and store.puts == []
            review = await review_on(api, monkeypatch, "2026-12-04")
            assert review.get("agreement_term") is None
            assert "completion_evidence_callback_only" in review["uncertain"]
            assert "agreement_term_not_recorded" in review["uncertain"]
            assert review["uncertainty_messages"]["agreement_term_not_recorded"] == "Term not recorded."
            assert "document_key" not in checked["signed_copy"] and "certificate_key" not in checked["signed_copy"]
            return

        assert checked["provider_completion_evidence"] == "signed_copy_verified"
        copy = checked["signed_copy"]
        assert copy["state"] == "verified"
        assert copy["signers"] == [
            {"routing_order": 1, "signed_at": "2025-10-01T14:00:00+00:00"},
            {"routing_order": 2, "signed_at": "2025-10-01T15:00:00+00:00"},
        ]
        assert store.puts == [
            (copy["document_key"], sha256(provider.document).hexdigest(), "application/pdf"),
            (copy["certificate_key"], sha256(provider.certificate).hexdigest(), "application/pdf"),
        ]
        assert copy["document_sha256"] == sha256(provider.document).hexdigest()
        assert copy["certificate_sha256"] == sha256(provider.certificate).hexdigest()
        signed_text = checked[receipts.RECEIPTS_FIELD]["signed"]
        assert signed_text["version_id"] == version["id"] and signed_text["sha256"] == version["sha256"]

        accepted = checked.get("accepted_boarding_term")
        if offered_term is None:
            assert "boarding_term" not in checked
            assert "boarding_term" not in checked["docusign_send"]["sent"]
            assert accepted is None
            review = await review_on(api, monkeypatch, "2026-12-04")
            assert (review["finding"], review["reason"]) == ("match", "completed_on_current_version")
            assert review.get("agreement_term") is None
            assert review["uncertainty_messages"]["agreement_term_not_recorded"] == "Term not recorded."
            assert "completion_evidence_callback_only" not in review["uncertain"]
            assert any(s["kind"] == "document_request" and s["id"] == rid and s["status"] == "completed"
                       for s in review["sources"])
            return

        assert accepted is not None, "Verified two-signer completion must establish the offered boarding term"
        public_term = {**TERM, "request_id": rid, "version_id": version["id"]}
        assert {key: accepted[key] for key in public_term} == public_term
        assert (accepted["barn_id"], accepted["template_id"], accepted["envelope_id"]) == (BARN, template_id, envelope_id)
        assert accepted["text_sha256"] == version["sha256"]
        assert accepted["pdf_sha256"] != copy["document_sha256"]
        assert accepted["document_sha256"] == copy["document_sha256"]
        assert accepted["certificate_sha256"] == copy["certificate_sha256"]
        assert accepted["signers"] == [
            {"role": "subject", "user_id": OWNER, **copy["signers"][0]},
            {"role": "facility_countersigner", "user_id": COUNTERSIGNER["id"], **copy["signers"][1]},
        ]
        assert "accepted_boarding_term" not in copy
        assert "accepted_boarding_term" not in response_json(await api.get(f"{REQUESTS}/{rid}"))
        from routes.document_signatures import build_router
        owner = await db.users.find_one({"id": OWNER}, {"_id": 0})
        owner_app = FastAPI()
        owner_app.include_router(build_router(db=db, get_current_user=lambda: owner, include_webhook=False),
                                 prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=owner_app), base_url="http://test") as owner_api:
            [listed] = response_json(await owner_api.get("/api/owner-portal/documents"))["documents"]
        assert listed["id"] == rid and listed["status"] == "completed"
        assert {"boarding_term", "accepted_boarding_term", "docusign_send", "provider_envelope_id"}.isdisjoint(listed)
        assert await db.document_requests.count_documents({"accepted_boarding_term": {"$type": "object"}}) == 1

        await completed_callback(api, envelope_id)
        await copies.drain()
        repeated = await stored(db, rid)
        assert repeated["accepted_boarding_term"] == accepted
        assert repeated["signed_copy"] == copy and repeated[receipts.RECEIPTS_FIELD]["signed"] == signed_text
        assert len(provider.calls) == 3 and len(store.puts) == 2

        first_day = await review_on(api, monkeypatch, "2025-10-01")
        assert first_day["agreement_term"] == {**public_term, "status": "in_force"}
        assert first_day["finding"] == "match"

        # A second ordinary draft is an unaccepted offer for the same owner.
        pending_at = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
        with monkeypatch.context() as later:
            later.setattr("routes.document_signatures._now_iso", pending_at.isoformat)
            pending = await create_request(api, template_id, LATER_TERM)
        assert (await stored(db, pending))["boarding_term"] == LATER_TERM
        before_pause = await review_on(api, monkeypatch, "2026-12-04")
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS},docusign_signed_copies")
        assert (await review_on(api, monkeypatch, "2026-12-04")) == before_pause
        for day, status in [
            ("2026-12-04", "in_force"), ("2026-12-31", "in_force"), ("2027-01-01", "ended"),
        ]:
            item = await review_on(api, monkeypatch, day)
            assert item["agreement_term"] == {**public_term, "status": status}, day
            assert "agreement_term_not_recorded" not in item["uncertain"], day
            assert item["finding"] == ("match" if status == "in_force" else "gap"), day
            if status == "ended":
                assert item["reason"] == "agreement_term_ended"
            assert {source["id"]: source["status"] for source in item["sources"]
                    if source["kind"] == "document_request"} == {rid: "completed", pending: "draft"}
        assert await db.document_requests.count_documents({"accepted_boarding_term": {"$type": "object"}}) == 1

    ordinary_boarding(scenario, terms=offered_term is not None)


def test_retry_without_original_attempt_evidence_never_adopts_current_terms(ordinary_boarding, ds):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        ds.create_result = RuntimeError("Fictional provider lost the response")
        response_json(await send(api, rid), 502)
        await db.document_requests.update_one({"id": rid}, {"$set": {
            "docusign_send.claimed_at": (SENT_AT - timedelta(minutes=11)).isoformat(),
        }})
        ds.existing = [{"envelope_id": "fictional-unidentified-attempt", "attempt_id": None,
                        "status": "sent", "created": SENT_AT.isoformat()}]
        response_json(await send(api, rid))
        row = await stored(db, rid)
        assert len(ds.created) == 1 and row["provider_envelope_id"] == "fictional-unidentified-attempt"
        assert "boarding_term" not in row["docusign_send"]["sent"]
        assert "offer_sha256" not in row["docusign_send"]["sent"]
        assert "accepted_boarding_term" not in row

    ordinary_boarding(scenario, terms=True)


def test_interrupted_verified_write_recovers_once_with_the_producer_paused(ordinary_boarding, ds, monkeypatch):
    async def scenario(db, api, template_id, version, provider, store):
        rid = await create_request(api, template_id, TERM)
        response_json(await send(api, rid))
        envelope_id = (await stored(db, rid))["provider_envelope_id"]
        [body] = ds.created
        provider_completion(provider, rid, envelope_id, body)
        at = datetime(2025, 10, 1, 15, 1, tzinfo=timezone.utc)
        monkeypatch.setattr(copies, "_now", lambda now=None: now or at)
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS},docusign_signed_copies")

        async def interrupted(db, row, fields, at, claim=None):
            assert fields["state"] == copies.VERIFIED
            raise RuntimeError("Fictional worker stopped before its final write")

        with monkeypatch.context() as stopped:
            stopped.setattr(copies, "_write", interrupted)
            await completed_callback(api, envelope_id)
            await copies.drain()
        pending = await stored(db, rid)
        assert pending["signed_copy"]["state"] == copies.PENDING and len(store.puts) == 2
        assert pending["provider_completion_evidence"] == "callback_only" and "accepted_boarding_term" not in pending

        due = at + copies.CLAIM + timedelta(seconds=1)
        await asyncio.gather(copies.retry_due(db, now=due), copies.retry_due(db, now=due))
        recovered = await stored(db, rid)
        assert recovered["provider_completion_evidence"] == "signed_copy_verified"
        fact = recovered["accepted_boarding_term"]
        assert (fact["envelope_id"], fact["version_id"], fact["request_id"]) == (envelope_id, version["id"], rid)
        assert {key: fact[key] for key in TERM} == TERM
        assert len(store.puts) == 4 and store.puts[:2] == store.puts[2:]
        await completed_callback(api, envelope_id)
        await copies.drain()
        assert (await stored(db, rid))["accepted_boarding_term"] == fact and len(store.puts) == 4

    ordinary_boarding(scenario, terms=True)


def test_only_complete_calendar_dates_can_be_offered_while_enabled(ordinary_boarding, ds, monkeypatch):
    async def scenario(db, api, template_id, _version, _provider, _store):
        body = {"template_id": template_id, "subject_user_id": OWNER, "facility_countersigner_user_id": COUNTERSIGNER["id"]}
        for edits in [{"effective_from": "20251001"}, {"effective_from": "2025-02-29"},
                      {"effective_through": None}, {"effective_through": "2025-09-30"}, {"continuation": "monthly"}]:
            response = await api.post(REQUESTS, json={**body, "boarding_term": {**TERM, **edits}})
            assert response.status_code == 422, edits
        rid = await create_request(api, template_id, TERM)
        monkeypatch.setenv("COMMS_FEATURES", COMMS)
        assert (await api.post(REQUESTS, json={**body, "boarding_term": TERM})).status_code == 422
        assert response_json(await send(api, rid), 409)["detail"]["code"] == "boarding_offers_paused"
        assert len(ds.created) == 0 and await db.document_requests.count_documents({}) == 1

    ordinary_boarding(scenario, terms=True)
