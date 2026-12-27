"""#1701 PR 3 proposed contract, exercised through the ordinary manager routers.

The isolated Mongo fixture injects a fictional manager at the auth dependency.
Only provider creation/lookup, signed-copy HTTP and private storage use the
existing substitutes. The outbound PDF is real; the returned "signed copy"
adds a fictional PDF comment to those bytes. Signer metadata and certificate
evidence come from the synthetic provider. Separate completion controls use
a different readable edition, a printed date, or specimen marks and dates for both positions.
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
REAL_LOOKUP = envelopes.find_envelopes
REAL_CREATE = envelopes.create_envelope
CONFIRMED_SANDBOX = {"boarding_confirmed_mode": "sandbox"}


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

    def run(scenario, *, terms=False, actor=None, recover_drafts=False, raise_app_exceptions=True):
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
                    return actor if actor is not None else MANAGER

                app.include_router(document_signatures.build_router(
                    db=db, get_current_user=current_user, include_webhook=False), prefix="/api")
                app.include_router(document_signatures.build_webhook_router(db=db), prefix="/api")
                for routes in (agreement_texts, docusign_sending, review_route):
                    app.include_router(routes.build_router(db=db, get_current_user=current_user), prefix="/api")
                if recover_drafts:
                    from routes import input_recovery
                    app.include_router(input_recovery.build_router(db=db, get_current_user=current_user), prefix="/api")
                transport = httpx.ASGITransport(app=app, raise_app_exceptions=raise_app_exceptions)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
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


async def create_request(api, template_id, term=None, *, countersigner=COUNTERSIGNER["id"]):
    action = term["effective_from"] if term else "undated"
    row = response_json(await api.post(REQUESTS, json={
        "template_id": template_id, "subject_user_id": OWNER,
        "facility_countersigner_user_id": countersigner,
        **({"boarding_term": term} if term else {}),
    }, headers={"X-Editor-Request-ID": "fictional-boarding-" + action}))
    assert row["status"] == "draft" and row["minor_status"] == "adult"
    assert row["signer_roles"] == ["subject", "facility_countersigner"]
    return row["id"]


async def stored(db, rid):
    return await db.document_requests.find_one({"id": rid}, {"_id": 0})


def send(api, rid, countersigner=COUNTERSIGNER, *, dated=True):
    command = {"facility_countersigner_user_id": countersigner["id"]}
    if dated:
        command.update(CONFIRMED_SANDBOX)
    return api.post(f"{REQUESTS}/{rid}/docusign-send", json=command)


def document_bytes(body):
    [pdf] = body["documents"]
    assert pdf["fileExtension"] == "pdf"
    return base64.b64decode(pdf["documentBase64"], validate=True)


def provider_completion(provider, rid, envelope_id, body, *, both_signed=True, completed_at=COMPLETED_AT):
    provider.document = document_bytes(body) + b"\n% Fictional provider completion\n"
    completed = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
    first, second = body["recipients"]["signers"]
    provider.envelope_json = envelope(
        rid, envelopeId=envelope_id, completedDateTime=completed_at, customFields=body["customFields"],
        recipients={"signers": [
            {"name": first["name"], "email": first["email"], "recipientId": first["recipientId"],
             "routingOrder": first["routingOrder"], "status": "completed",
             "signedDateTime": (completed - timedelta(hours=1)).isoformat()},
            {"name": second["name"], "email": second["email"], "recipientId": second["recipientId"],
             "routingOrder": second["routingOrder"],
             **({"status": "completed", "signedDateTime": completed_at} if both_signed else {"status": "delivered"})},
        ]},
    )
    provider.status = 200


async def completed_callback(api, envelope_id, completed_at=COMPLETED_AT):
    return await status_callback(api, envelope_id, "completed", completed_at)


async def status_callback(api, envelope_id, status, at, *, event_only=False, event_name=None):
    payload = event(status, at, envelope=envelope_id, name=event_name or f"envelope-{status}")
    if event_only:
        del payload["data"]["envelopeSummary"]
    payload["data"]["accountId"] = SANDBOX["DOCUSIGN_ACCOUNT_ID"]
    raw = json.dumps(payload, separators=(",", ":")).encode()
    signature = docusign_hmac_signature(raw, WEBHOOK_ENV["DOCUSIGN_WEBHOOK_SECRET"])
    return response_json(await api.post(
        f"{DOCUMENTS}/docusign/webhook", content=raw, headers={"X-DocuSign-Signature-1": signature},
    ))


async def review_on(api, monkeypatch, day):
    at = datetime.fromisoformat(day if "T" in day else day + "T18:00:00+00:00")

    class ReviewClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at.astimezone(tz) if tz else at.replace(tzinfo=None)

    monkeypatch.setattr(paperwork_review, "datetime", ReviewClock)
    review = response_json(await api.get(f"/api/paperwork-review/{OWNER}"))
    assert review["as_of"] == at.isoformat() and review["review_aid"] is True and review["binding"] is False
    assert review["subject_user_id"] == OWNER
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
        response_json(await send(api, rid, dated=offered_term is not None))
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
        assert {"boarding_offer", "boarding_term", "accepted_boarding_term", "docusign_send",
                "provider_envelope_id"}.isdisjoint(listed)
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
        journal = (await stored(db, rid))["docusign_send"]["uncertain"]
        response_json(await send(api, rid), 502)
        row = await stored(db, rid)
        assert len(ds.created) == 1 and row["provider_envelope_id"] is None
        assert row["docusign_send"]["uncertain"] == journal
        assert not row["docusign_send"].get("sent")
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


def test_boarding_request_uses_recorded_adult_age_for_date_entry(ordinary_boarding):
    async def scenario(db, api, template_id, _version, _provider, _store):
        created = response_json(await api.post(REQUESTS, json={
            "template_id": template_id, "subject_user_id": OWNER, "minor_status": "minor_13_to_17",
            "boarding_term": TERM,
        }, headers={"X-Editor-Request-ID": "fictional-recorded-adult"}))
        assert created["minor_status"] == "adult"
        assert created["signer_roles"] == ["subject", "facility_countersigner"]
        assert (await stored(db, created["id"]))["boarding_term"] == TERM

    ordinary_boarding(scenario, terms=True)


def test_registered_boarding_request_can_correct_a_refused_due_date(ordinary_boarding, monkeypatch):
    from core.quick_add_commands import COLLECTION

    async def scenario(db, api, template_id, _version, _provider, _store):
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS_WITH_TERMS},owner_document_contexts")
        body = {"template_id": template_id, "subject_user_id": OWNER, "boarding_term": TERM,
                "purpose": "Review the fictional boarding agreement.", "expires_at": "2025-09-30",
                "due_at": "2025-10-01"}
        refused_id = "fictional-board-due-date-refused"
        refusal = response_json(await api.post(REQUESTS, json=body,
                                               headers={"X-Editor-Request-ID": refused_id}), 422)
        assert refusal["detail"]["code"] == "due_after_expiry"
        assert await db.document_requests.count_documents({}) == 0
        assert refusal.get("code") == "quick_add_rejected"
        assert await db[COLLECTION].find_one({"request_id": refused_id}) is None

        corrected = {**body, "due_at": "2025-09-25"}
        corrected_id = "fictional-board-due-date-corrected"
        headers = {"X-Editor-Request-ID": corrected_id}
        created = response_json(await api.post(REQUESTS, json=corrected, headers=headers))
        row = await stored(db, created["id"])
        assert {field: row[field] for field in ("boarding_term", "purpose", "due_at", "expires_at")} == {
            field: corrected[field] for field in ("boarding_term", "purpose", "due_at", "expires_at")
        }
        assert response_json(await api.post(REQUESTS, json=corrected, headers=headers))["id"] == created["id"]
        assert await db.document_requests.count_documents({}) == 1

    ordinary_boarding(scenario, terms=True)


def test_ordinary_send_uses_the_named_countersigner_and_projects_the_offer(ordinary_boarding, ds):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        [listed] = response_json(await api.get(REQUESTS))["requests"]

        # This is exactly the request made by the manager's Send now button.
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        [body] = ds.created
        signers = body["recipients"]["signers"]
        assert [(s["name"], s["routingOrder"]) for s in signers] == [
            ("Fictional Adult Owner", "1"), (COUNTERSIGNER["full_name"], "2"),
        ]
        assert {s["email"] for s in signers} == {SANDBOX["DOCUSIGN_SANDBOX_SIGNER_EMAIL"]}
        text = " ".join(pdf_text(body).split())
        assert TERM["effective_from"] in text and TERM["effective_through"] in text
        assert all(s["tabs"]["signHereTabs"][0]["anchorString"] in text for s in signers)
        assert listed["id"] == rid
        assert listed["boarding_offer"] == {
            **TERM, "subject_name": "Fictional Adult Owner", "countersigner_name": COUNTERSIGNER["full_name"],
        }
        assert {"accepted_boarding_term", "required_signer_user_ids", "provider_envelope_id",
                "docusign_send", "signed_copy"}.isdisjoint(listed)

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("changed", ["owner-role", "owner-age", "countersigner-role"])
def test_new_issue_checks_current_eligibility(ordinary_boarding, ds, changed):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        if changed == "owner-age":
            await db.users.update_one({"id": OWNER}, {"$set": {"minor_status": "minor_13_to_17"}})
        else:
            person = OWNER if changed == "owner-role" else COUNTERSIGNER["id"]
            await db.users.update_one({"id": person}, {"$set": {"role": "rider"}})
            await db.account_memberships.update_many({"user_id": person}, {"$set": {"role": "rider"}})
        # Exercise the fresh-issue validator directly. A refusal issues no envelope.
        from routes.docusign_sending import boarding_issue_signers
        with pytest.raises(envelopes.SendRefused) as refused:
            await boarding_issue_signers(db, await stored(db, rid), MANAGER, BARN, None)
        assert refused.value.code == ("countersigner_not_barn_management" if changed == "countersigner-role"
                                      else "boarding_owner_unavailable")
        assert ds.created == []
        assert (await stored(db, rid))["local_status"] == "draft"

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("evidence", [
    "different-envelope", "older-response-without-envelope-id", "no-readable-term", "no-party-identity",
    "corrected-recipient", "other-wording", "printed-date", "matching",
])
def test_copy_custody_and_accepted_term_have_distinct_evidence(ordinary_boarding, ds, monkeypatch, evidence):
    async def scenario(db, api, template_id, version, provider, store):
        undated = evidence == "older-response-without-envelope-id"
        rid = await create_request(api, template_id, None if undated else TERM)
        response_json(await send(api, rid, dated=not undated))
        sent = await stored(db, rid)
        [body] = ds.created
        envelope_id = sent["provider_envelope_id"]
        provider_completion(provider, rid, envelope_id, body)
        if evidence == "different-envelope":
            # Inconsistent optional identifier returned by the synthetic reader.
            provider.envelope_json["envelopeId"] = "fictional-other-envelope"
        elif undated:
            provider.envelope_json.pop("envelopeId")
        elif evidence == "no-readable-term":
            # A separately rendered readable PDF with the ordinary undated text.
            signers = [{"name": recipient["name"], "role": s["role"], "routing_order": s["routing_order"]}
                       for recipient, s in zip(body["recipients"]["signers"], sent["docusign_send"]["sent"]["signers"])]
            provider.document = envelopes.render_pdf(title="Fictional boarding agreement", text=TEMPLATE_TEXT,
                                                     reference=version, signers=signers)
        elif evidence == "other-wording":
            # A separately prepared ordinary document, same period and signing pair.
            revision = await save_text(api, template_id, REVISED_TEXT, 1)
            pair = [{"name": r["name"], **s} for r, s in zip(body["recipients"]["signers"],
                                                              sent["docusign_send"]["sent"]["signers"])]
            provider.document = envelopes.render_pdf(title=sent["display_name"], text=REVISED_TEXT, reference=revision,
                                                     signers=pair, boarding_term=TERM)
        elif evidence == "corrected-recipient":
            # The completed second position identifies a different named manager.
            provider.envelope_json["recipients"]["signers"][1]["name"] = MANAGER["full_name"]
        elif evidence == "printed-date":
            # Ordinary printed completion date on the PDF. This is a synthetic
            # appearance fixture, with no assertion about an actual signature.
            import pymupdf
            with pymupdf.open(stream=provider.document, filetype="pdf") as completed_pdf:
                [(page_number, field)] = [(page.number, box) for page in completed_pdf
                                          for box in page.search_for("/es_date_2/")]
                completed_pdf[page_number].insert_text((field.x0 + 2, field.y1), "2025-10-01", fontsize=8)
                provider.document = completed_pdf.tobytes()
        elif evidence == "no-party-identity":
            for recipient in provider.envelope_json["recipients"]["signers"]:
                recipient.pop("name")
                recipient.pop("email")

        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS_WITH_TERMS},docusign_signed_copies")
        await completed_callback(api, envelope_id)
        await copies.drain()
        completed = await stored(db, rid)
        if evidence == "different-envelope":
            assert completed["signed_copy"]["state"] == "mismatch"
            assert completed["provider_completion_evidence"] == "callback_only"
            assert not store.puts and "accepted_boarding_term" not in completed
        else:
            copy = completed["signed_copy"]
            assert copy["state"] == "verified"
            assert copy["document_sha256"] == sha256(provider.document).hexdigest()
            assert len(store.puts) == 2
            fact = completed.get("accepted_boarding_term")
            if evidence in {"matching", "printed-date"}:
                assert provider.document != document_bytes(body)
                assert fact is not None and fact["document_sha256"] == copy["document_sha256"]
                assert {key: fact[key] for key in TERM} == TERM
            else:
                assert fact is None

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("callback_path", ["gated", "legacy"])
def test_unverified_offer_shows_both_review_uncertainties(ordinary_boarding, monkeypatch, callback_path):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        response_json(await send(api, rid))
        if callback_path == "legacy":
            monkeypatch.setenv("COMMS_FEATURES", "docusign_send,boarding_agreement_terms")
        await completed_callback(api, (await stored(db, rid))["provider_envelope_id"])
        row = await stored(db, rid)
        assert row.get("accepted_boarding_term") is None and row.get("signed_copy") is None
        item = await review_on(api, monkeypatch, "2026-12-04")
        assert item.get("agreement_term") is None
        assert {"completion_evidence_callback_only", "agreement_term_not_recorded"} <= set(item["uncertain"])
        assert item["uncertainty_messages"]["agreement_term_not_recorded"] == "Term not recorded."

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("review_case", ["barn-midnight", "later-completions", "overlap"])
def test_review_keeps_independent_agreements_and_uses_barn_midnight(ordinary_boarding, ds, monkeypatch, review_case):
    async def scenario(db, api, template_id, _version, provider, _store):
        await db.barns.insert_one({"id": BARN, "timezone": "America/Chicago"})

        async def finish(term, at, *, verified):
            rid = await create_request(api, template_id, term)
            response_json(await send(api, rid))
            envelope_id = (await stored(db, rid))["provider_envelope_id"]
            flags = COMMS_WITH_TERMS
            if verified:
                flags += ",docusign_signed_copies"
                provider_completion(provider, rid, envelope_id, ds.created[-1], completed_at=at)
            monkeypatch.setenv("COMMS_FEATURES", flags)
            checked_at = datetime.fromisoformat(at.replace("Z", "+00:00")) + timedelta(minutes=1)
            monkeypatch.setattr(copies, "_now", lambda now=None: now or checked_at)
            monkeypatch.setattr("routes.document_signatures._now_iso", checked_at.isoformat)
            await completed_callback(api, envelope_id, at)
            await copies.drain()
            return rid

        current = await finish({**TERM, "effective_from": "2025-10-02"}, COMPLETED_AT, verified=True)
        def sources(item):
            return {s["id"]: s for s in item["sources"] if s["kind"] == "document_request"}

        if review_case == "barn-midnight":
            before = await review_on(api, monkeypatch, "2025-10-02T04:59:59+00:00")
            assert before["agreement_term"]["status"] == "scheduled" and before["finding"] == "gap"
            start = await review_on(api, monkeypatch, "2025-10-02T05:00:00+00:00")
            assert start["agreement_term"]["status"] == "in_force" and start["finding"] == "match"
            end = await review_on(api, monkeypatch, "2027-01-01T05:59:59+00:00")
            assert end["agreement_term"]["status"] == "in_force" and end["finding"] == "match"
            next_day = await review_on(api, monkeypatch, "2027-01-01T06:00:00+00:00")
            assert next_day["agreement_term"]["status"] == "ended" and next_day["finding"] == "gap"
        elif review_case == "later-completions":
            callback = await finish({**LATER_TERM, "effective_from": "2027-02-01"},
                                    "2025-10-02T15:00:00Z", verified=False)
            after_callback = await review_on(api, monkeypatch, "2026-12-04")
            future = await finish(LATER_TERM, "2025-10-03T15:00:00Z", verified=True)
            after_future = await review_on(api, monkeypatch, "2026-12-04")
            for item in (after_callback, after_future):
                assert item["finding"] == "match"
                assert (item["agreement_term"]["request_id"], item["agreement_term"]["status"]) == (current, "in_force")
            evidence = sources(after_future)
            assert set(evidence) == {current, callback, future}
            assert evidence[current]["agreement_term"]["status"] == "in_force"
            assert evidence[current]["signed_copy_test"] is True
            assert evidence[future]["agreement_term"]["status"] == "scheduled"
            assert evidence[callback]["provider_completion_evidence"] == "callback_only"
            assert evidence[callback].get("agreement_term") is None
            next_day = await review_on(api, monkeypatch, "2027-01-01T06:00:00+00:00")
            assert sources(next_day)[current]["agreement_term"]["status"] == "ended"
            assert (next_day["agreement_term"]["request_id"], next_day["agreement_term"]["status"]) == (future, "in_force")
        else:
            overlap = await finish({**TERM, "effective_from": "2026-01-01"}, "2025-10-04T15:00:00Z", verified=True)
            disputed = await review_on(api, monkeypatch, "2026-12-04")
            assert disputed["finding"] == "unsettled" and disputed.get("agreement_term") is None
            evidence = sources(disputed)
            assert {rid for rid, source in evidence.items()
                    if (source.get("agreement_term") or {}).get("status") == "in_force"} == {current, overlap}

    ordinary_boarding(scenario, terms=True)


def test_issued_attempt_can_be_reconciled_after_signers_change_roles(ordinary_boarding, ds):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        ds.create_result = RuntimeError("Fictional response lost after issuance")
        response_json(await send(api, rid), 502)
        [original] = (await stored(db, rid))["docusign_send"]["uncertain"]
        await db.document_requests.update_one({"id": rid}, {"$set": {
            "docusign_send.claimed_at": (SENT_AT - timedelta(minutes=11)).isoformat(),
        }})
        await db.users.update_one({"id": COUNTERSIGNER["id"]}, {"$set": {"role": "rider"}})
        await db.users.update_one({"id": OWNER}, {"$set": {"account_status": "suspended"}})
        ds.create_result = None
        ds.existing = [{"envelope_id": "fictional-original-envelope", "attempt_id": original["attempt_id"],
                        "status": "sent", "created": SENT_AT.isoformat()}]
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        adopted = await stored(db, rid)
        assert ds.lookups == [rid] and len(ds.created) == 1
        assert adopted["provider_envelope_id"] == "fictional-original-envelope"
        assert adopted["docusign_send"]["sent"] == original["contents"]
        assert adopted["docusign_send"]["sent"]["boarding_term"] == TERM
        assert adopted["docusign_send"]["sent"]["signers"][1]["user_id"] == COUNTERSIGNER["id"]

    ordinary_boarding(scenario, terms=True)


def lookup_http(monkeypatch, response, *, request_id=None):
    """Leave the real shared lookup and JSON parsing in place."""
    import requests

    monkeypatch.setattr(envelopes, "find_envelopes", REAL_LOOKUP)
    monkeypatch.setattr(envelopes, "_session", lambda env: {"base": "https://demo.docusign.net/restapi/v2.1/accounts/test",
                                                          "auth": "Bearer specimen"})

    def get(url, *, headers, timeout, params):
        assert url.endswith("/accounts/test/envelopes")
        if request_id is not None:
            assert params["custom_field"] == f"{envelopes.REQUEST_ID_FIELD}={request_id}"
        return httpx.Response(200, content=response)

    monkeypatch.setattr(requests, "get", get)


def test_empty_lookup_issues_the_current_wording_to_the_eligible_named_pair(ordinary_boarding, ds, monkeypatch):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        ds.create_result = RuntimeError("Fictional send outcome unknown")
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX), 502)
        await db.document_requests.update_one({"id": rid}, {"$set": {
            "docusign_send.claimed_at": (SENT_AT - timedelta(minutes=11)).isoformat(),
        }})
        current = await save_text(api, template_id, REVISED_TEXT, 1)
        ds.create_result = None
        lookup_http(monkeypatch, b'{"resultSetSize":"0","totalSetSize":"0","envelopes":[]}')
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        sent = (await stored(db, rid))["docusign_send"]
        assert len(ds.created) == 2 and not sent["adopted_earlier_envelope"]
        assert sent["sent"]["text"]["version_id"] == current["id"]
        assert [s["user_id"] for s in sent["sent"]["signers"]] == [OWNER, COUNTERSIGNER["id"]]
        assert "labeled lead rope" in " ".join(pdf_text(ds.created[-1]).split())

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("lookup", ["empty-after-resume", "created-while-paused"])
def test_manager_check_only_resolves_the_earlier_boarding_attempt(ordinary_boarding, ds, monkeypatch, lookup):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        path = f"{REQUESTS}/{rid}/docusign-send"
        ds.create_result = RuntimeError("Fictional send response unavailable")
        response_json(await api.post(path, json=CONFIRMED_SANDBOX), 502)
        [body] = ds.created
        [original] = (await stored(db, rid))["docusign_send"]["uncertain"]
        monkeypatch.setenv("COMMS_FEATURES", COMMS)
        [paused] = response_json(await api.get(REQUESTS))["requests"]
        assert paused["id"] == rid and paused["boarding_offer"]["recovery"] is True
        assert paused["boarding_offer"]["fresh_offer"] is None
        monkeypatch.setattr(envelopes, "_now", lambda: SENT_AT + timedelta(minutes=11))

        existing = lookup == "created-while-paused"
        eid = "fictional-created-boarding-envelope"
        matches = [{"envelopeId": eid, "status": "created", "customFields": body["customFields"]}] if existing else []
        page = {"envelopes": matches, "resultSetSize": str(len(matches)), "totalSetSize": str(len(matches))}
        lookup_http(monkeypatch, json.dumps(page).encode(), request_id=rid)
        read_lookup = envelopes.find_envelopes
        checked = []

        def read(*args, **kwargs):
            answer = read_lookup(*args, **kwargs)
            checked.append(answer)
            return answer

        def unexpected_issue(*args, **kwargs):
            pytest.fail("The manager approved only a lookup, but the command reached the local issuance boundary")

        monkeypatch.setattr(envelopes, "find_envelopes", read)
        monkeypatch.setattr(envelopes, "create_envelope", unexpected_issue)
        if not existing:
            monkeypatch.setenv("COMMS_FEATURES", COMMS_WITH_TERMS)
        response = await api.post(path, json={"boarding_recovery_only": True})
        [answer] = checked
        row = await stored(db, rid)
        [listed] = response_json(await api.get(REQUESTS))["requests"]
        assert listed["id"] == rid and listed["status"] == "draft"
        assert eid not in json.dumps(listed)
        if existing:
            assert [entry["envelope_id"] for entry in answer] == [eid]
            assert response_json(response)["status"] == "draft"
            assert row["provider_envelope_id"] == eid and row["docusign_send"]["sent"] == original["contents"]
            assert row["docusign_send"]["adopted_earlier_envelope"] is True
            repeated = response_json(await api.post(path, json={"boarding_recovery_only": True}), 409)
            assert repeated["detail"]["code"] == "already_sent"
            assert listed.get("docusign_envelope_attached") is True
        else:
            assert answer == [] and not row.get("provider_envelope_id")
            assert row["boarding_term"] == TERM
            assert response_json(response, 409)["detail"]["code"] == "boarding_reconfirm_required"
            offer = listed["boarding_offer"]
            current = offer["fresh_offer"] if offer.get("recovery") else offer
            assert {field: current[field] for field in TERM} == TERM
            assert current["countersigner_name"] == COUNTERSIGNER["full_name"]
        assert len(checked) == len(ds.created) == 1

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("after_check", ["stop-after-empty", "original-now-visible", "still-empty"])
def test_empty_boarding_check_keeps_the_original_offer_until_confirmed_send(
    ordinary_boarding, ds, monkeypatch, after_check
):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        path = f"{REQUESTS}/{rid}/docusign-send"
        ds.create_result = RuntimeError("Fictional send response unavailable")
        response_json(await api.post(path, json=CONFIRMED_SANDBOX), 502)
        [body] = ds.created
        [original] = (await stored(db, rid))["docusign_send"]["uncertain"]
        monkeypatch.setattr(envelopes, "_now", lambda: SENT_AT + timedelta(minutes=11))

        empty = b'{"envelopes":[],"resultSetSize":"0","totalSetSize":"0"}'
        monkeypatch.setenv("COMMS_FEATURES", COMMS)
        [paused] = response_json(await api.get(REQUESTS))["requests"]
        assert paused["boarding_offer"]["fresh_offer"] is None
        checked = []

        def serve_lookup(payload):
            lookup_http(monkeypatch, payload, request_id=rid)
            lookup = envelopes.find_envelopes

            def record_lookup(*args, **kwargs):
                result = lookup(*args, **kwargs)
                checked.append(result)
                return result

            monkeypatch.setattr(envelopes, "find_envelopes", record_lookup)

        serve_lookup(empty)

        def unexpected_create(*args, **kwargs):
            pytest.fail("The check reached the local create adapter")

        monkeypatch.setattr(envelopes, "create_envelope", unexpected_create)
        detail = response_json(await api.post(path, json={"boarding_recovery_only": True}), 409)["detail"]
        assert detail["code"] == "boarding_reconfirm_required"
        assert checked == [[]]
        row = await stored(db, rid)
        assert not row.get("provider_envelope_id")
        assert row["docusign_send"]["uncertain"] == [original]
        assert len(ds.created) == 1
        if after_check == "stop-after-empty":
            return

        monkeypatch.setenv("COMMS_FEATURES", COMMS_WITH_TERMS)
        current = await save_text(api, template_id, REVISED_TEXT, 1)
        [listed] = response_json(await api.get(REQUESTS))["requests"]
        assert listed["id"] == rid
        offer = listed["boarding_offer"]
        fresh = offer["fresh_offer"] if offer.get("recovery") else offer
        assert {field: fresh[field] for field in TERM} == TERM
        assert fresh["countersigner_name"] == COUNTERSIGNER["full_name"]
        mode = response_json(await api.get(f"{DOCUMENTS}/docusign-send/mode"))["mode"]

        eid = "fictional-original-now-visible"
        visible = after_check == "original-now-visible"
        if visible:
            serve_lookup(json.dumps({
                "envelopes": [{"envelopeId": eid, "status": "sent", "customFields": body["customFields"]}],
                "resultSetSize": "1", "totalSetSize": "1",
            }).encode())
        else:
            # The local lookup reported empty both times. Only the deliberate
            # second command may reach the synthetic create adapter.
            ds.create_result = None
            monkeypatch.setattr(envelopes, "create_envelope", ds.create)
        response_json(await api.post(path, json={"boarding_confirmed_mode": mode}))
        _, answer = checked
        settled = await stored(db, rid)
        if visible:
            assert [entry["envelope_id"] for entry in answer] == [eid]
            assert len(ds.created) == 1 and settled["provider_envelope_id"] == eid
            assert settled["docusign_send"]["adopted_earlier_envelope"] is True
            assert settled["docusign_send"]["sent"] == original["contents"]
        else:
            assert answer == [] and len(ds.created) == 2
            assert settled["docusign_send"]["adopted_earlier_envelope"] is False
            assert settled["docusign_send"]["sent"]["text"]["version_id"] == current["id"]

    ordinary_boarding(scenario, terms=True)


def test_dated_boarding_mode_mismatch_refuses_before_fresh_issue(ordinary_boarding, ds, monkeypatch):
    # Repaired-code acceptance only. A synthetic mismatch must stop before
    # signer preparation or a provider operation.
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        path = f"{REQUESTS}/{rid}/docusign-send"
        assert response_json(await api.get(f"{DOCUMENTS}/docusign-send/mode"))["mode"] == "sandbox"

        def unexpected_provider(*args, **kwargs):
            pytest.fail("A declined mode confirmation reached a provider adapter")

        async def unexpected_prepare(*args, **kwargs):
            pytest.fail("A declined mode confirmation reached signer preparation")

        with monkeypatch.context() as isolated:
            isolated.setattr(envelopes, "create_envelope", unexpected_provider)
            isolated.setattr(envelopes, "find_envelopes", unexpected_provider)
            isolated.setattr("routes.docusign_sending.boarding_issue_signers", unexpected_prepare)
            for command in ({}, {"boarding_confirmed_mode": "live"}):
                refused = response_json(await api.post(path, json=command), 409)
                assert refused["detail"]["code"] == "boarding_mode_changed"

        row = await stored(db, rid)
        journal = row.get("docusign_send") or {}
        assert not row.get("provider_envelope_id") and not journal.get("uncertain") and not journal.get("sent")
        assert journal.get("state") != envelopes.CLAIMED
        assert ds.created == [] and ds.lookups == []
        response_json(await api.post(path, json={"boarding_confirmed_mode": "sandbox"}))
        assert len(ds.created) == 1

    ordinary_boarding(scenario, terms=True)


def test_zero_total_lookup_can_omit_the_envelope_list(monkeypatch):
    lookup_http(monkeypatch, b'{"resultSetSize":"0","totalSetSize":"0"}')
    assert envelopes.find_envelopes({}, request_id="fictional-boarding-request", since=SENT_AT) == []


def test_complete_filtered_lookup_has_no_adoptable_envelope_when_only_voided(monkeypatch):
    request_id = "fictional-boarding-request"
    row = {"envelopeId": "fictional-voided-envelope", "status": "voided"}
    echo = {"customFields": {"textCustomFields": [{"name": envelopes.REQUEST_ID_FIELD, "value": request_id}]}}
    reply = {"envelopes": [{**row, **echo}], "resultSetSize": "1", "totalSetSize": "1"}
    lookup_http(monkeypatch, json.dumps(reply).encode(), request_id=request_id)
    assert envelopes.find_envelopes({}, request_id=request_id, since=SENT_AT) == []
    reply["envelopes"] = [row]
    lookup_http(monkeypatch, json.dumps(reply).encode(), request_id=request_id)
    # This exercises parsing only. An empty adoption result does not decide whether to send.
    assert envelopes.find_envelopes({}, request_id=request_id, since=SENT_AT) == []


@pytest.mark.parametrize("case", ["deleted", "dated", "missing-total", "conflicting-echo", "different-attempt",
                                  "unknown-status"])
def test_filtered_lookup_terminal_exception_is_limited(monkeypatch, case):
    request_id, attempt = "fictional-boarding-request", "fictional-original-attempt"
    row = {"envelopeId": "fictional-envelope", "status": "deleted"}
    reply = {"envelopes": [row], "resultSetSize": "1", "totalSetSize": "1"}
    if case == "missing-total":
        del reply["totalSetSize"]
    if case == "conflicting-echo":
        row["customFields"] = {"textCustomFields": [{"name": envelopes.REQUEST_ID_FIELD, "value": "fictional-other"}]}
    if case == "different-attempt":
        row["customFields"] = {"textCustomFields": [{"name": envelopes.ATTEMPT_ID_FIELD, "value": "fictional-other"}]}
    if case == "unknown-status":
        row.update(status="unknown", customFields={"textCustomFields": [
            {"name": envelopes.REQUEST_ID_FIELD, "value": request_id},
            {"name": envelopes.ATTEMPT_ID_FIELD, "value": attempt}]})
    lookup_http(monkeypatch, json.dumps(reply).encode(), request_id=request_id)
    options = {"request_id": request_id, "since": SENT_AT, "undated_attempt_ids": () if case == "dated" else (attempt,)}
    if case == "deleted":
        assert envelopes.find_envelopes({}, **options) == []
    else:
        if case == "dated":
            options["require_request_echo"] = True
        with pytest.raises(RuntimeError, match="docusign_envelope_lookup_incomplete"):
            envelopes.find_envelopes({}, **options)


@pytest.mark.parametrize("reply", [
    pytest.param(b'{"envelopes":[],"nextUri":"/envelopes?start_position=1"}', id="continued-page"),
    pytest.param(b'{"envelopes":[],"resultSetSize":"0","totalSetSize":"1"}', id="inconsistent-total"),
    pytest.param(b"temporarily unavailable", id="unreadable"),
    pytest.param(b'{"resultSetSize":"1","totalSetSize":"1"}', id="missing-results"),
])
def test_inconclusive_provider_lookup_keeps_the_original_attempt(ordinary_boarding, ds, monkeypatch, reply):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        ds.create_result = RuntimeError("Fictional create response lost")
        response_json(await send(api, rid), 502)
        [original] = (await stored(db, rid))["docusign_send"]["uncertain"]
        monkeypatch.setattr(envelopes, "_now", lambda: SENT_AT + timedelta(minutes=11))
        ds.create_result = None
        lookup_http(monkeypatch, reply)
        response_json(await send(api, rid), 502)
        row = await stored(db, rid)
        assert len(ds.created) == 1 and row["provider_envelope_id"] is None
        assert original in row["docusign_send"]["uncertain"]

    ordinary_boarding(scenario, terms=True)


def test_dated_lookup_waits_for_the_original_attempt_echo(ordinary_boarding, ds, monkeypatch):
    async def scenario(db, api, template_id, version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        path = f"{REQUESTS}/{rid}/docusign-send"
        ds.create_result = RuntimeError("Fictional create response lost")
        response_json(await api.post(path, json=CONFIRMED_SANDBOX), 502)
        [body] = ds.created
        [original] = (await stored(db, rid))["docusign_send"]["uncertain"]
        assert original["contents"]["text"]["version_id"] == version["id"]
        await save_text(api, template_id, REVISED_TEXT, 1)
        monkeypatch.setattr(envelopes, "_now", lambda: SENT_AT + timedelta(minutes=11))
        ds.create_result = None
        eid = "fictional-original-boarding-envelope"

        def lookup(fields):
            row = {"envelopeId": eid, "status": "sent", "createdDateTime": SENT_AT.isoformat(),
                   "customFields": {"textCustomFields": fields}}
            lookup_http(monkeypatch, json.dumps({"envelopes": [row]}).encode(), request_id=rid)

        fields = body["customFields"]["textCustomFields"]
        lookup([field for field in fields if field["name"] == envelopes.REQUEST_ID_FIELD])
        response_json(await api.post(path, json=CONFIRMED_SANDBOX), 502)
        unresolved = await stored(db, rid)
        assert unresolved.get("provider_envelope_id") is None
        assert unresolved["docusign_send"]["uncertain"] == [original]

        lookup(fields)
        response_json(await api.post(path, json=CONFIRMED_SANDBOX))
        adopted = await stored(db, rid)
        assert adopted["provider_envelope_id"] == eid and adopted["local_status"] == "sent"
        assert adopted["docusign_send"]["adopted_earlier_envelope"] is True
        assert adopted["docusign_send"]["sent"] == original["contents"]
        assert len(ds.created) == 1

    ordinary_boarding(scenario, terms=True)


def test_legacy_automatic_reply_does_not_become_a_completion_observation(ordinary_boarding, ds, monkeypatch):
    async def scenario(db, api, template_id, _version, provider, _store):
        rid = await create_request(api, template_id, TERM)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        eid = (await stored(db, rid))["provider_envelope_id"]
        provider_completion(provider, rid, eid, ds.created[-1])
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS_WITH_TERMS},docusign_signed_copies")
        await copies.retry_due(db, now=datetime.fromisoformat(COMPLETED_AT.replace("Z", "+00:00")))
        before = await stored(db, rid)
        assert before["local_status"] == "completed" and before["provider_completion_evidence"] == "provider_lookup_only"
        signed = before[receipts.RECEIPTS_FIELD]["signed"]
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send,boarding_agreement_terms")

        for event_only in (True, False):
            result = await status_callback(api, eid, "completed", COMPLETED_AT,
                                           event_name="recipient-autoresponded", event_only=event_only)
            assert result["status"] == "completed"
            after = await stored(db, rid)
            assert after["provider_completion_evidence"] == "provider_lookup_only"
            assert after["provider_status_changed_at"] == before["provider_status_changed_at"]
            assert after[receipts.RECEIPTS_FIELD]["signed"] == signed
            review = await review_on(api, monkeypatch, "2026-12-04")
            source = next(s for s in review["sources"] if s["id"] == rid)
            assert source["provider_completion_evidence"] == "provider_lookup_only"

        await completed_callback(api, eid)
        after = await stored(db, rid)
        assert after["provider_completion_evidence"] == "callback_only"
        assert after[receipts.RECEIPTS_FIELD]["signed"] == signed

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("name", ["recipient-autoresponded", "recipient-delivered"])
def test_boarding_delivery_observation_keeps_its_own_event(name):
    from core.signature_webhook_gate import boarding_observation

    notice = event("completed", COMPLETED_AT, name=name)
    assert boarding_observation(notice) == (name, None)


def test_boarding_completion_classification_requires_consistent_summary_if_present():
    from core.signature_webhook_gate import boarding_observation

    matching = event("completed", COMPLETED_AT, name="envelope-completed")
    assert boarding_observation(matching) == ("completed", COMPLETED_AT)
    summary_free = event("completed", COMPLETED_AT, name="envelope-completed")
    del summary_free["data"]["envelopeSummary"]
    assert boarding_observation(summary_free) == ("completed", None)
    disagreement = event("sent", SENT_AT.isoformat(), name="envelope-completed")
    status, changed_at = boarding_observation(disagreement)
    assert status != "completed"
    assert changed_at is None


def test_untimed_boarding_view_keeps_previous_ordering_bound():
    from core import signature_webhook_gate as gate

    viewed = {"local_status": "viewed", "provider_status_changed_at": None}
    assert gate.decide(viewed, local_status="sent", changed_at="2025-10-01T11:59:00Z",
                       event="envelope-sent", ordering_time=SENT_AT.isoformat()) == gate.STALE


def test_historical_boarding_receipt_needs_the_original_status_and_arrival():
    sent = {"status": "sent", "at": SENT_AT.isoformat(), "changed_at": SENT_AT.isoformat()}
    viewed = {"local_status": "viewed", "webhook_last_applied": sent,
              "docusign_send": {"status_order_at": SENT_AT.isoformat()}}
    assert receipts.first_progress_observation(viewed, "viewed") is None
    viewed["webhook_last_applied"] = {"status": "viewed", "changed_at": None}
    assert receipts.first_progress_observation(viewed, "viewed") is None
    viewed["webhook_last_applied"]["at"] = "2025-10-01T12:11:00Z"
    assert receipts.first_progress_observation(viewed, "viewed") is None
    viewed["webhook_last_applied"]["changed_at"] = "2025-10-01T12:10:00Z"
    assert receipts.first_progress_observation(viewed, "viewed") is None
    original = {"at": "2025-10-01T12:05:00Z", "changed_at": None}
    viewed["docusign_send"]["first_progress"] = {"viewed": original}
    assert receipts.first_progress_observation(viewed, "viewed") == original


@pytest.mark.parametrize("observed_callback", [True, False], ids=["callback-before-attachment", "lookup-only"])
def test_adopted_completion_keeps_the_actual_evidence_source(ordinary_boarding, ds, monkeypatch, observed_callback):
    async def scenario(db, api, template_id, _version, provider, _store):
        rid = await create_request(api, template_id, TERM)
        ds.create_result = RuntimeError("Fictional create response lost")
        response_json(await send(api, rid), 502)
        [body] = ds.created
        envelope_id = "fictional-completed-envelope"
        at = datetime.fromisoformat(COMPLETED_AT.replace("Z", "+00:00"))
        monkeypatch.setattr(envelopes, "_now", lambda: at)
        monkeypatch.setattr("routes.document_signatures._now_iso", at.isoformat)
        if observed_callback:
            unmatched = await completed_callback(api, envelope_id)
            assert unmatched["matched"] is False and unmatched["quarantined"] is True
        provider_completion(provider, rid, envelope_id, body, both_signed=False)
        lookup = {"resultSetSize": "1", "totalSetSize": "1", "envelopes": [{
            "envelopeId": envelope_id, "status": "completed", "createdDateTime": SENT_AT.isoformat(),
            "statusChangedDateTime": COMPLETED_AT, "customFields": body["customFields"],
        }]}
        lookup_http(monkeypatch, json.dumps(lookup).encode())
        ds.create_result = None
        response_json(await send(api, rid))
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS_WITH_TERMS},docusign_signed_copies")
        await copies.retry_due(db, now=at + timedelta(minutes=1))
        row = await stored(db, rid)
        assert row["provider_envelope_id"] == envelope_id and row["local_status"] == "completed"
        assert row["docusign_send"]["adopted_earlier_envelope"] is True and len(ds.created) == 1
        assert row["signed_copy"]["reason"] == "envelope_signer_not_completed"
        assert (row.get("provider_completion_evidence") == "callback_only") is observed_callback
        item = await review_on(api, monkeypatch, "2026-12-04")
        source = next(s for s in item["sources"] if s["id"] == rid)
        assert source["provider_completion_evidence"] == ("callback_only" if observed_callback else "provider_lookup_only")
        assert ("completion_evidence_provider_lookup_only" in item["uncertain"]) is (not observed_callback)
        assert ("completion_evidence_callback_only" in item["uncertain"]) is observed_callback
        assert item["uncertainty_messages"]["agreement_term_not_recorded"] == "Term not recorded."
        assert item.get("agreement_term") is None and row.get("accepted_boarding_term") is None

    ordinary_boarding(scenario, terms=True)


def test_recovery_confirmation_uses_the_unnamed_original_countersigner(ordinary_boarding, ds, monkeypatch):
    actor = dict(MANAGER)

    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM, countersigner=None)
        ds.create_result = RuntimeError("Fictional create response lost")
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX), 502)
        [original] = (await stored(db, rid))["docusign_send"]["uncertain"]
        monkeypatch.setattr(envelopes, "_now", lambda: SENT_AT + timedelta(minutes=11))
        actor.update(COUNTERSIGNER)
        [listed] = response_json(await api.get(REQUESTS))["requests"]
        confirmation = listed["boarding_offer"]
        assert confirmation["countersigner_name"] == MANAGER["full_name"]
        assert confirmation["fresh_offer"]["countersigner_name"] == COUNTERSIGNER["full_name"]
        assert MANAGER["email"] not in json.dumps(confirmation) and COUNTERSIGNER["email"] not in json.dumps(confirmation)
        assert all(confirmation[key] == value for key, value in TERM.items())
        assert original["attempt_id"] not in json.dumps(confirmation)
        ds.existing = [{"envelope_id": "fictional-original-envelope", "attempt_id": original["attempt_id"],
                        "status": "sent", "created": SENT_AT.isoformat()}]
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        assert len(ds.created) == 1 and (await stored(db, rid))["docusign_send"]["sent"] == original["contents"]

    ordinary_boarding(scenario, terms=True, actor=actor)


@pytest.mark.parametrize("failure", ["lookup", "retry-sign-in", "fresh-sign-in"])
def test_boarding_send_refusal_distinguishes_an_unconfirmed_earlier_send(ordinary_boarding, ds, monkeypatch, failure):
    async def scenario(db, api, template_id, _version, _provider, _store):
        import requests

        rid = await create_request(api, template_id, TERM)
        path = f"{REQUESTS}/{rid}/docusign-send"
        original = None
        if failure != "fresh-sign-in":
            ds.create_result = RuntimeError("Fictional create response lost")
            response_json(await api.post(path, json=CONFIRMED_SANDBOX), 502)
            [original] = (await stored(db, rid))["docusign_send"]["uncertain"]
            monkeypatch.setattr(envelopes, "_now", lambda: SENT_AT + timedelta(minutes=11))
        lookup_http(monkeypatch, b"Fictional unreadable lookup response", request_id=rid)
        if failure != "lookup":
            def refused_session(env):
                raise envelopes.DocuSignSignInFailed("consent_required")

            monkeypatch.setattr(envelopes, "_session", refused_session)
        if failure == "fresh-sign-in":
            monkeypatch.setattr(envelopes, "create_envelope", REAL_CREATE)

        def unexpected_post(*args, **kwargs):
            pytest.fail("A refused send reached the synthetic envelope POST boundary")

        monkeypatch.setattr(requests, "post", unexpected_post)
        if original:
            monkeypatch.setattr(envelopes, "create_envelope", unexpected_post)
        detail = response_json(await api.post(path, json=CONFIRMED_SANDBOX), 502)["detail"]
        row = await stored(db, rid)
        assert not row.get("provider_envelope_id")
        message = detail["message"].lower()
        if original:
            assert len(ds.created) == 1 and row["docusign_send"]["state"] == "unresolved"
            assert row["docusign_send"]["uncertain"] == [original]
            assert "nothing was sent" not in message
            assert "earlier" in message and "confirm" in message
        else:
            assert ds.created == [] and row["docusign_send"]["state"] == "failed"
            assert row["docusign_send"]["uncertain"] == []
            assert "nothing was sent" in message
        if failure != "lookup":
            assert detail["docusign_error"] == "consent_required"

    ordinary_boarding(scenario, terms=True)


def test_boarding_recovery_confirmation_keeps_earlier_label_after_rename(ordinary_boarding, ds, monkeypatch):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        path = f"{REQUESTS}/{rid}/docusign-send"
        ds.create_result = RuntimeError("Fictional create response lost")
        response_json(await api.post(path, json=CONFIRMED_SANDBOX), 502)
        [body] = ds.created
        [original] = (await stored(db, rid))["docusign_send"]["uncertain"]
        previous_name = COUNTERSIGNER["full_name"]
        assert body["recipients"]["signers"][1]["name"] == previous_name

        current_name = "Fictional Renamed Countersigner"
        await db.users.update_one({"id": COUNTERSIGNER["id"]}, {"$set": {"full_name": current_name}})
        [listed] = response_json(await api.get(REQUESTS))["requests"]
        confirmation = listed["boarding_offer"]
        assert confirmation["recovery"] is True
        assert confirmation["countersigner_name"] == previous_name
        assert confirmation["fresh_offer"]["countersigner_name"] == current_name
        assert {field: confirmation[field] for field in TERM} == TERM
        assert COUNTERSIGNER["email"] not in json.dumps(confirmation)

        eid = "fictional-original-renamed-envelope"
        lookup = {"envelopes": [{"envelopeId": eid, "status": "sent", "customFields": body["customFields"]}],
                  "resultSetSize": "1", "totalSetSize": "1"}
        lookup_http(monkeypatch, json.dumps(lookup).encode(), request_id=rid)
        monkeypatch.setattr(envelopes, "_now", lambda: SENT_AT + timedelta(minutes=11))
        response_json(await api.post(path, json=CONFIRMED_SANDBOX))
        adopted = await stored(db, rid)
        assert len(ds.created) == 1 and adopted["provider_envelope_id"] == eid
        assert adopted["docusign_send"]["adopted_earlier_envelope"] is True
        assert adopted["docusign_send"]["sent"] == original["contents"]

    ordinary_boarding(scenario, terms=True)


def test_manager_confirmation_for_an_older_attempt_without_display_labels(ordinary_boarding, ds):
    from core.boarding_agreement_terms import annotate_draft_offers

    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        ds.create_result = RuntimeError("Fictional create response lost")
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX), 502)
        row = await stored(db, rid)
        # Read only the fields available to confirmation on a pre-label journal.
        # This is a manager projection fixture. The stored attempt is untouched.
        [attempt] = row["docusign_send"]["uncertain"]
        attempt["contents"] = {k: attempt["contents"][k] for k in ("signers", "boarding_term")}
        projection = {}
        await annotate_draft_offers(db, [row], [projection], MANAGER)
        offer = projection["boarding_offer"]
        assert {field: offer[field] for field in TERM} == TERM
        assert not offer.get("subject_name") and not offer.get("countersigner_name")
        assert offer["fresh_offer"]["countersigner_name"] == COUNTERSIGNER["full_name"]

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("missing", ["same-recipient-label", "unreadable-offer"])
def test_fresh_issue_needs_usable_term_proof(ordinary_boarding, ds, monkeypatch, missing):
    from core import boarding_agreement_terms as boarding

    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        if missing == "same-recipient-label":
            await db.users.update_one({"id": COUNTERSIGNER["id"]},
                                      {"$set": {"full_name": "Fictional Adult Owner"}})
        else:
            monkeypatch.setattr(boarding, "document_appearance", lambda *args, **kwargs: None)
        response = await send(api, rid)
        assert response.status_code in {409, 422}, response.text
        assert ds.created == [] and (await stored(db, rid))["local_status"] == "draft"

    ordinary_boarding(scenario, terms=True)


def specimen_completion(body, fields):
    """Print fictional specimen marks at the four positions sent to DocuSign."""
    import pymupdf

    with pymupdf.open(stream=document_bytes(body), filetype="pdf") as pdf:
        for recipient in body["recipients"]["signers"]:
            for tab_type, label in (("signHereTabs", f'SPECIMEN {recipient["routingOrder"]}'),
                                    ("dateSignedTabs", "Oct 1, 2025")):
                [tab] = recipient["tabs"][tab_type]
                [(page_number, box)] = [(page.number, hit) for page in pdf
                                        for hit in page.search_for(tab["anchorString"])]
                page = pdf[page_number]
                [allowed] = [pymupdf.Rect(rect) for rect in fields[page_number] if pymupdf.Rect(rect).contains(box)]
                before = page.get_pixmap(clip=allowed).samples
                page.insert_text((box.x0 + 2, box.y1), label, fontsize=8,
                                 fontname="heit" if tab_type == "signHereTabs" else "helv")
                assert page.get_pixmap(clip=allowed).samples != before
                assert any(abs(mark.x0 - box.x0) < 4 and abs(mark.y1 - box.y1) < 6
                           for mark in page.search_for(label))
        return pdf.tobytes()


@pytest.mark.parametrize("temporary", ["docusign_busy", "boarding_proof_unavailable"], ids=["busy", "transient"])
def test_optional_proof_retries_after_copy_is_readable(ordinary_boarding, ds, monkeypatch, temporary):
    async def scenario(db, api, template_id, _version, provider, store):
        rid = await create_request(api, template_id, TERM)
        response_json(await send(api, rid))
        envelope_id = (await stored(db, rid))["provider_envelope_id"]
        [body] = ds.created
        provider_completion(provider, rid, envelope_id, body)
        sent = (await stored(db, rid))["docusign_send"]["sent"]
        provider.document = specimen_completion(body, sent["execution_proof"]["appearance"]["signature_fields"])
        from core import boarding_agreement_terms as boarding

        dispatch = copies._within
        interrupted = []

        async def temporarily_unavailable(code, call, *args, **kwargs):
            if call is boarding.execution_matches and not interrupted:
                interrupted.append(temporary)
                raise copies.Transient(temporary)
            return await dispatch(code, call, *args, **kwargs)

        async def fetch(key):
            return private_parts[key]

        private_parts = {}
        keep = store.put_private

        async def put_private(key, data, content_type):
            saved = await keep(key, data, content_type)
            private_parts[saved] = data
            return saved

        monkeypatch.setattr(store, "put_private", put_private)
        monkeypatch.setattr(store, "fetch", fetch)
        monkeypatch.setattr(copies, "_within", temporarily_unavailable)
        at = datetime(2025, 10, 1, 15, 1, tzinfo=timezone.utc)
        monkeypatch.setattr(copies, "_now", lambda now=None: now or at)
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS_WITH_TERMS},docusign_signed_copies")
        await completed_callback(api, envelope_id)
        await copies.drain()
        held = await stored(db, rid)
        assert interrupted == [temporary] and held.get("accepted_boarding_term") is None
        assert held["provider_completion_evidence"] == "signed_copy_verified"
        copy = held["signed_copy"]
        signed_receipt = held[receipts.RECEIPTS_FIELD]["signed"]

        async def readable():
            for part, expected in (("document", provider.document), ("certificate", provider.certificate)):
                response = await api.get(f"{REQUESTS}/{rid}/signed-copy", params={"part": part})
                assert response.status_code == 200 and response.content == expected

        await readable()
        review = await review_on(api, monkeypatch, "2026-12-04")
        assert review["uncertainty_messages"]["agreement_term_not_recorded"] == "Term not recorded."
        due = at + timedelta(days=1)
        if temporary == "boarding_proof_unavailable":
            async def not_ready(key):
                return None

            with monkeypatch.context() as paused:
                paused.setattr(store, "fetch", not_ready)
                await copies.retry_due(db, now=due)
            waiting = await stored(db, rid)
            assert waiting["signed_copy"] == copy and waiting.get("accepted_boarding_term") is None
            due += timedelta(days=1)
        await asyncio.gather(copies.retry_due(db, now=due), copies.retry_due(db, now=due))
        settled = await stored(db, rid)
        fact = settled["accepted_boarding_term"]
        assert {key: fact[key] for key in TERM} == TERM and fact["document_sha256"] == copy["document_sha256"]
        await copies.retry_due(db, now=due + timedelta(hours=1))
        again = await stored(db, rid)
        assert again["accepted_boarding_term"] == fact and again[receipts.RECEIPTS_FIELD]["signed"] == signed_receipt
        assert again["signed_copy"] == copy and len(store.puts) == 2
        assert (await review_on(api, monkeypatch, "2026-12-04"))["agreement_term"]["request_id"] == rid
        await readable()

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("case", ["first-active-boarding", "superseded-dated-agreement", "historical-current"])
def test_review_resolves_eligible_boarding_templates(ordinary_boarding, ds, monkeypatch, case):
    from core.document_workflows import build_template_contract

    async def scenario(db, api, template_id, _version, provider, _store):
        older_offer = case != "first-active-boarding"
        if older_offer:
            first = await create_request(api, template_id, TERM)
            response_json(await send(api, first))
            envelope_id = (await stored(db, first))["provider_envelope_id"]
            provider_completion(provider, first, envelope_id, ds.created[-1])
            monkeypatch.setenv("COMMS_FEATURES", f"{COMMS_WITH_TERMS},docusign_signed_copies")
            await completed_callback(api, envelope_id)
            await copies.drain()
            assert (await stored(db, first)).get("accepted_boarding_term")
        else:
            # The shared fixture's initial template is inactive in this case.
            await db.document_templates.update_one({"id": template_id}, {"$set": {"status": "draft"}})

        if case != "historical-current":
            # Ordinary unrelated registrations, bulk seeded to reach the
            # inventory boundary without hundreds of unrelated API calls.
            await db.document_templates.insert_many([
                {**build_template_contract("media_photo_release", template_id=f"fictional-photo-{i}", barn_id=BARN),
                 "created_at": (SENT_AT - timedelta(days=1)).isoformat(), "created_by_user_id": MANAGER["id"]}
                for i in range(500)
            ])
        current = response_json(await api.post(f"{DOCUMENTS}/templates", json={
            "document_type": DOCUMENT_TYPE, "version": 2 if older_offer else 1, "status": "active",
        }, headers={"X-Editor-Request-ID": "fictional-current-boarding-template"}))
        inventory = response_json(await api.get(f"{DOCUMENTS}/templates"))["templates"]
        assert current["id"] in {row["id"] for row in inventory}
        if case == "historical-current":
            await save_text(api, current["id"], TEMPLATE_TEXT, 0)
            historical = await create_request(api, current["id"])
            response_json(await send(api, historical, dated=False))
            envelope_id = (await stored(db, historical))["provider_envelope_id"]
            provider_completion(provider, historical, envelope_id, ds.created[-1])
            await completed_callback(api, envelope_id)
            await copies.drain()
            legacy = await review_on(api, monkeypatch, "2026-12-04")
            assert legacy["template"]["id"] == current["id"]
            assert (legacy["finding"], legacy["reason"]) == ("match", "completed_on_current_version")
            assert legacy.get("agreement_term") is None
            assert legacy["uncertainty_messages"]["agreement_term_not_recorded"] == "Term not recorded."
            assert any(s["id"] == historical and s["status"] == "completed" for s in legacy["sources"]
                       if s["kind"] == "document_request")
        else:
            item = await review_on(api, monkeypatch, "2026-12-04")
            assert item["template"]["id"] == current["id"] and item.get("agreement_term") is None
            assert item["finding"] == "gap"

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("ordering", ["before-attachment", "during-attachment", "legacy-unbound"])
def test_completion_around_a_successful_first_attachment(ordinary_boarding, ds, monkeypatch, ordering):
    from core import signature_webhook_gate as gate

    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        if ordering == "legacy-unbound":
            monkeypatch.setenv("COMMS_FEATURES", "docusign_send,boarding_agreement_terms")
        loop = asyncio.get_running_loop()
        quarantine_entered = asyncio.Event()
        attached = asyncio.Event()
        callback_tasks = []
        quarantine = gate.quarantine

        async def record_after_attachment(*args, **kwargs):
            quarantine_entered.set()
            await attached.wait()
            await quarantine(*args, **kwargs)

        if ordering == "during-attachment":
            monkeypatch.setattr(gate, "quarantine", record_after_attachment)

        async def observe(envelope_id):
            assert (await stored(db, rid))["provider_envelope_id"] is None
            task = asyncio.create_task(completed_callback(api, envelope_id))
            callback_tasks.append(task)
            if ordering == "during-attachment":
                await asyncio.wait_for(quarantine_entered.wait(), timeout=10)
            else:
                assert (await task)["matched"] is False

        def create_with_completion(env, body, timeout=30):
            result = ds.create(env, body, timeout)
            asyncio.run_coroutine_threadsafe(observe(result["envelope_id"]), loop).result(timeout=15)
            return result

        monkeypatch.setattr(envelopes, "create_envelope", create_with_completion)
        try:
            response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        finally:
            attached.set()
            await asyncio.gather(*callback_tasks)
        row = await stored(db, rid)
        envelope_id = row["provider_envelope_id"]
        assert envelope_id and len(ds.created) == 1 and not row["docusign_send"]["adopted_earlier_envelope"]
        if ordering == "legacy-unbound":
            assert row["local_status"] == "sent" and row.get("provider_completion_evidence") is None
            assert (await review_on(api, monkeypatch, "2026-12-04"))["finding"] == "gap"
            await completed_callback(api, envelope_id)

        async def check():
            saved = await stored(db, rid)
            assert saved["local_status"] == "completed" and saved["provider_completion_evidence"] == "callback_only"
            assert saved.get("accepted_boarding_term") is None
            item = await review_on(api, monkeypatch, "2026-12-04")
            source = next(s for s in item["sources"] if s["id"] == rid)
            assert source["provider_completion_evidence"] == "callback_only"
            assert item.get("agreement_term") is None
            assert {"completion_evidence_callback_only", "agreement_term_not_recorded"} <= set(item["uncertain"])

        await check()
        await completed_callback(api, envelope_id)
        await check()

    ordinary_boarding(scenario, terms=True)


def test_committed_boarding_send_succeeds_when_completion_read_is_interrupted(ordinary_boarding, ds, monkeypatch):
    from pymongo.errors import AutoReconnect

    from core import signature_webhook_gate as gate

    async def scenario(db, api, template_id, version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        path = f"{REQUESTS}/{rid}/docusign-send"
        original_read = gate.observed_completion
        interrupted = []

        async def read_completion(database, envelope_id, account, **kwargs):
            row = await stored(db, rid)
            if row.get("provider_envelope_id") == envelope_id and not interrupted:
                interrupted.append(envelope_id)
                raise AutoReconnect("Fictional completion read interrupted after attachment")
            return await original_read(database, envelope_id, account, **kwargs)

        monkeypatch.setattr(gate, "observed_completion", read_completion)
        response = await api.post(path, json=CONFIRMED_SANDBOX)
        [eid] = interrupted
        row = await stored(db, rid)
        assert row["provider_envelope_id"] == eid and row["local_status"] == "sent"
        assert row.get("provider_completion_evidence") is None
        sent = row[receipts.RECEIPTS_FIELD]["sent"]
        assert (sent["version_id"], sent["sha256"]) == (version["id"], version["sha256"])
        assert row["docusign_send"]["receipt_envelopes"]["sent"] == eid
        assert response_json(response)["status"] == "sent"
        [listed] = response_json(await api.get(REQUESTS))["requests"]
        assert listed["id"] == rid and listed["status"] == "sent"

        await completed_callback(api, eid)
        settled = await stored(db, rid)
        assert settled["provider_completion_evidence"] == "callback_only"
        assert settled[receipts.RECEIPTS_FIELD]["sent"] == sent
        assert settled[receipts.RECEIPTS_FIELD]["signed"]["version_id"] == version["id"]
        assert settled.get("accepted_boarding_term") is None and len(ds.created) == 1

    ordinary_boarding(scenario, terms=True, raise_app_exceptions=False)


@pytest.mark.parametrize("interruption", ["read", "apply"])
def test_committed_completed_adoption_recovers_its_saved_callback(ordinary_boarding, ds, monkeypatch, interruption):
    from pymongo.errors import AutoReconnect

    from core import signature_webhook_gate as gate

    async def scenario(db, api, template_id, version, provider, store):
        rid = await create_request(api, template_id, TERM)
        path = f"{REQUESTS}/{rid}/docusign-send"
        ds.create_result = RuntimeError("Fictional create response lost")
        response_json(await api.post(path, json=CONFIRMED_SANDBOX), 502)
        [body] = ds.created
        [original] = (await stored(db, rid))["docusign_send"]["uncertain"]
        assert (await save_text(api, template_id, REVISED_TEXT, 1))["id"] != version["id"]
        eid = "fictional-completed-original-envelope"
        at = datetime.fromisoformat(COMPLETED_AT.replace("Z", "+00:00"))
        received = at + timedelta(minutes=2)
        monkeypatch.setattr(envelopes, "_now", lambda: received + timedelta(minutes=1))
        monkeypatch.setattr("routes.document_signatures._now_iso", received.isoformat)
        lookup_http(monkeypatch, json.dumps({"envelopes": [{
            "envelopeId": eid, "status": "completed", "statusChangedDateTime": COMPLETED_AT,
            "customFields": body["customFields"],
        }]}).encode(), request_id=rid)

        def unexpected_create(*args, **kwargs):
            pytest.fail("Adopting the completed envelope requested a new create")

        monkeypatch.setattr(envelopes, "create_envelope", unexpected_create)

        observed_completion = gate.observed_completion
        account = original["contents"]["account_id"]
        delivered = []
        interrupted = []

        async def read_observation(database, envelope_id, account_id, **kwargs):
            observation = await observed_completion(database, envelope_id, account_id, **kwargs)
            if (envelope_id, account_id) == (eid, account) and not delivered:
                assert observation is None and not (await stored(db, rid)).get("provider_envelope_id")
                callback = await completed_callback(api, eid)
                assert callback["matched"] is False and callback["quarantined"] is True
                delivered.append(callback)
            elif observation and interruption == "read" and not interrupted:
                assert (await stored(db, rid))["provider_envelope_id"] == eid
                interrupted.append("read")
                raise AutoReconnect("Fictional interruption reading the saved completion")
            return observation

        collection_type = type(db.document_requests)
        update_one = collection_type.update_one

        async def write_observation(collection, scope, update, *args, **kwargs):
            if (interruption == "apply" and not interrupted and scope.get("id") == rid
                    and scope.get("provider_envelope_id") == eid and isinstance(update, list)):
                assert (await stored(db, rid))["provider_completion_evidence"] == "provider_lookup_only"
                interrupted.append("apply")
                raise AutoReconnect("Fictional interruption applying the saved completion")
            return await update_one(collection, scope, update, *args, **kwargs)

        monkeypatch.setattr(gate, "observed_completion", read_observation)
        monkeypatch.setattr(collection_type, "update_one", write_observation)
        response = await api.post(path, json=CONFIRMED_SANDBOX)
        attached = await stored(db, rid)
        assert interrupted == [interruption] and len(delivered) == 1 and len(ds.created) == 1
        assert attached["local_status"] == "completed" and attached["provider_envelope_id"] == eid
        assert attached["docusign_send"]["sent"] == original["contents"]
        assert attached["provider_completion_evidence"] == "provider_lookup_only"
        assert response_json(response)["status"] == "completed"

        saved_observation = await observed_completion(db, eid, account, lookup_completed_at=COMPLETED_AT)
        assert saved_observation["webhook_last_applied"]["at"] == received.isoformat()
        assert not copies.enabled()
        sign_ins = []
        session = copies._session

        def record_sign_in(env):
            sign_ins.append(True)
            return session(env)

        monkeypatch.setattr(copies, "_session", record_sign_in)
        due = received + timedelta(hours=1)
        await copies.retry_due(db, now=due, limit=1)
        settled = await stored(db, rid)
        assert settled["provider_completion_evidence"] == "callback_only"
        assert settled["local_status"] == "completed"
        assert settled["webhook_last_applied"] == saved_observation["webhook_last_applied"]
        assert settled["provider_envelope_id"] == eid and settled["docusign_send"]["sent"] == original["contents"]
        signed = settled[receipts.RECEIPTS_FIELD]["signed"]
        assert (signed["version_id"], signed["sha256"], signed["provider_status_changed_at"]) == (
            version["id"], version["sha256"], COMPLETED_AT)
        assert settled["docusign_send"]["receipt_envelopes"]["signed"] == eid
        earlier_receipt = attached.get(receipts.RECEIPTS_FIELD, {}).get("signed")
        if earlier_receipt:
            assert signed == earlier_receipt
        item = await review_on(api, monkeypatch, "2026-12-04")
        source = next(source for source in item["sources"] if source["id"] == rid)
        assert source["provider_completion_evidence"] == "callback_only"
        assert item["uncertainty_messages"]["agreement_term_not_recorded"] == "Term not recorded."
        await copies.retry_due(db, now=due + timedelta(hours=1), limit=1)
        repeated = await stored(db, rid)
        assert repeated[receipts.RECEIPTS_FIELD] == settled[receipts.RECEIPTS_FIELD]
        assert repeated["webhook_last_applied"] == settled["webhook_last_applied"]
        assert not repeated.get("accepted_boarding_term") and not repeated.get("signed_copy")
        assert sign_ins == [] and provider.calls == [] and store.puts == [] and len(ds.created) == 1

    ordinary_boarding(scenario, terms=True, raise_app_exceptions=False)


@pytest.mark.parametrize("verified,late_status", [
    pytest.param(False, "sent", id="callback-only-then-sent"),
    pytest.param(True, "delivered", id="accepted-then-delivered"),
    pytest.param(False, "created", id="callback-only-then-created"),
    pytest.param(True, "created", id="accepted-then-created"),
    pytest.param(True, "autoresponded", id="accepted-then-out-of-office"),
    pytest.param(True, "attention", id="accepted-then-attention-notice"),
])
def test_late_legacy_status_preserves_boarding_completion(ordinary_boarding, ds, monkeypatch, verified, late_status):
    async def scenario(db, api, template_id, _version, provider, _store):
        rid = await create_request(api, template_id, TERM)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        sent = await stored(db, rid)
        envelope_id = sent["provider_envelope_id"]
        if verified:
            [body] = ds.created
            provider_completion(provider, rid, envelope_id, body)
            fields = sent["docusign_send"]["sent"]["execution_proof"]["appearance"]["signature_fields"]
            provider.document = specimen_completion(body, fields)
            monkeypatch.setenv("COMMS_FEATURES", f"{COMMS_WITH_TERMS},docusign_signed_copies")
        else:
            monkeypatch.setenv("COMMS_FEATURES", "docusign_send,boarding_agreement_terms")
        await completed_callback(api, envelope_id)
        await copies.drain()
        completed = await stored(db, rid)
        evidence = "signed_copy_verified" if verified else "callback_only"
        fact = completed.get("accepted_boarding_term")
        assert completed["subject_user_id"] == OWNER
        assert completed["provider_completion_evidence"] == evidence
        if verified:
            assert {field: fact[field] for field in TERM} == TERM
        else:
            assert fact is None

        async def check_review():
            item = await review_on(api, monkeypatch, "2026-12-04")
            source = next(s for s in item["sources"] if s["id"] == rid)
            assert source["status"] == "completed" and source["provider_completion_evidence"] == evidence
            if verified:
                term = item["agreement_term"]
                assert term["request_id"] == rid and term["status"] == "in_force"
                assert {field: term[field] for field in TERM} == TERM
            else:
                assert item.get("agreement_term") is None
                assert {"completion_evidence_callback_only", "agreement_term_not_recorded"} <= set(item["uncertain"])

        await check_review()
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send,boarding_agreement_terms")
        # Reuse the ordinary notice that the shared gate suite treats as attention.
        event_name = {"autoresponded": "recipient-autoresponded",
                      "attention": "recipient-authenticationfailed"}.get(late_status)
        late = await status_callback(api, envelope_id, late_status, COMPLETED_AT if event_name else SENT_AT.isoformat(),
                                     event_only=True, event_name=event_name)
        assert late["status"] == "completed"
        after = await stored(db, rid)
        assert after["local_status"] == "completed" and after["provider_completion_evidence"] == evidence
        assert after.get("accepted_boarding_term") == fact and after.get("signed_copy") == completed.get("signed_copy")
        await check_review()

    ordinary_boarding(scenario, terms=True)


def test_review_counts_an_unambiguously_bound_historical_boarding_request(ordinary_boarding, monkeypatch):
    async def scenario(db, api, template_id, _version, _provider, _store):
        profile = "fictional-boarder-profile"
        await db.users.update_one({"id": OWNER}, {"$set": {"student_profile_id": profile}})
        await db.student_profiles.insert_one(
            {"id": profile, "barn_id": BARN, "linked_user_id": OWNER, "minor_status": "adult"})
        # An older completed request stored a profile subject and no account or structured term.
        rid = "fictional-historical-profile-boarding"
        await db.document_requests.insert_one({
            "id": rid, "barn_id": BARN, "template_id": template_id, "document_type": DOCUMENT_TYPE,
            "subject_student_profile_id": profile, "status": "completed", "local_status": "completed",
            "updated_at": COMPLETED_AT,
        })
        item = await review_on(api, monkeypatch, "2026-12-04")
        assert (item["finding"], item["reason"]) == ("match", "completed_on_current_version")
        assert any(source["id"] == rid and source["status"] == "completed" for source in item["sources"])
        assert item.get("agreement_term") is None
        assert item["uncertainty_messages"]["agreement_term_not_recorded"] == "Term not recorded."

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("named_owner,bound_profile,expected", [
    pytest.param(OWNER, None, True, id="named-owner"),
    pytest.param("different-fictional-owner", "fictional-profile", False, id="named-owner-takes-precedence"),
    pytest.param(None, "fictional-profile", True, id="ownerless-unambiguous"),
    pytest.param(None, None, False, id="ownerless-without-unique-binding"),
])
def test_boarding_review_subject_selection_contract(named_owner, bound_profile, expected):
    # Proposed pure boarding-only boundary. The caller supplies a profile
    # only after resolving its unique binding. This test makes no Review API read.
    from core.paperwork_review import boarding_request_matches_subject

    row = {"document_type": DOCUMENT_TYPE, "subject_user_id": named_owner,
           "subject_student_profile_id": "fictional-profile"}
    assert boarding_request_matches_subject(
        row, subject_user_id=OWNER, bound_student_profile_id=bound_profile,
    ) is expected


async def move_owner_to_another_home_barn(db, *, member=True, account_only=False):
    from core.account_memberships import compatibility_membership_from_user, invite_membership_from_user

    await db.users.update_one({"id": OWNER}, {"$set": {"barn_id": "fictional-home-barn"}})
    owner = await db.users.find_one({"id": OWNER}, {"_id": 0})
    await db.account_memberships.delete_one({"user_id": OWNER, "barn_id": BARN})
    await db.account_memberships.insert_one(compatibility_membership_from_user(owner, generated_at=SENT_AT.isoformat()))
    if member:
        membership = invite_membership_from_user(
            owner, invite={"id": "fictional-boarding-invite", "role": "horse_owner"}, barn_id=BARN,
            generated_at=SENT_AT.isoformat())
        if account_only:
            del membership["barn_id"]
        await db.account_memberships.insert_one(membership)


@pytest.mark.parametrize("draft_case", [
    "active-issuing-membership", "outside-issuing-barn", "owner-before-dates", "current-forward-profile", "corrected-owner",
    "owner-before-template", "corrected-countersigner", "corrected-profile", "dates-before-owner-correction",
    "profile-before-template", "countersigner-before-template",
])
def test_account_backed_boarding_draft_for_an_owner_with_another_home_barn(ordinary_boarding, monkeypatch, draft_case):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    from core import input_recovery as recovery
    from test_input_recovery import encrypted

    async def scenario(db, api, template_id, _version, _provider, _store):
        member = draft_case != "outside-issuing-barn"
        await move_owner_to_another_home_barn(db, member=member)
        subject = {"subject_user_id": OWNER}
        if draft_case in ("current-forward-profile", "corrected-profile", "profile-before-template"):
            profile = "fictional-current-boarder-profile"
            await db.student_profiles.insert_one(
                {"id": profile, "barn_id": BARN, "linked_user_id": OWNER, "minor_status": "adult"})
            subject["subject_student_profile_id"] = profile

        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS_WITH_TERMS},owner_document_contexts")
        monkeypatch.setenv("APP_ENV", "test")
        monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
        monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "test-v1")
        monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"test-v1": recovery.b64(bytes(range(32)))}))
        monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", "test-only-not-production-authority")
        path = "/api/recovery-drafts"
        context = {"adapter": "quick_add_document_request"}
        opened = response_json(await api.post(f"{path}/open", json=context))
        draft_url = f'{path}/{opened["draft_id"]}'
        form = {
            "template_id": template_id, **subject,
            "purpose": "Please review the fictional boarding agreement.", "due_at": "2025-09-25",
        }
        if draft_case in ("corrected-countersigner", "countersigner-before-template"):
            form["facility_countersigner_user_id"] = COUNTERSIGNER["id"]
        revision = 0
        early_field = {
            "profile-before-template": "subject_student_profile_id",
            "countersigner-before-template": "facility_countersigner_user_id",
        }.get(draft_case)
        if early_field:
            refused = await api.put(draft_url, json=encrypted(
                opened, {"form": {early_field: form[early_field][:-3]}, "submission": None},
                write_id="fictional-pre-template-prefix"))
            assert response_json(refused, 422)["detail"] == {
                "code": "boarding_draft_input_invalid", "message": "Check the boarding request input and try again."}
            unchanged = response_json(await api.get(draft_url))
            assert (unchanged["revision"], unchanged["snapshot_write_id"], unchanged["snapshot"]) == (0, None, None)
            corrected = {early_field: form[early_field]}
            for edit in (corrected, {**corrected, "template_id": template_id, **subject}):
                saved = await api.put(draft_url, json=encrypted(
                    opened, {"form": edit, "submission": None}, revision=revision,
                    write_id=f"fictional-pre-template-corrected-{revision}"))
                revision += 1
                assert response_json(saved)["revision"] == revision
        if draft_case == "dates-before-owner-correction":
            partial = {"subject_user_id": OWNER[:-3]}
            selected = {**partial, "template_id": template_id}
            starting = {**selected, "boarding_effective_from": TERM["effective_from"]}
            dated = {**starting, "boarding_effective_through": TERM["effective_through"]}
            for step, edit in enumerate((partial, selected, starting, dated)):
                refused = await api.put(draft_url, json=encrypted(
                    opened, {"form": edit, "submission": None}, revision=revision,
                    write_id=f"fictional-unresolved-owner-{step}"))
                assert response_json(refused, 422)["detail"] == {
                    "code": "boarding_draft_input_invalid", "message": "Check the boarding request input and try again."}
                unchanged = response_json(await api.post(f"{path}/open", json=context))
                for key in ("revision", "snapshot_write_id", "snapshot"):
                    assert unchanged.get(key) == opened.get(key)
        if draft_case == "owner-before-dates":
            for edit in ({"template_id": template_id}, form):
                saved = await api.put(draft_url, json=encrypted(
                    opened, {"form": edit, "submission": None}, revision=revision,
                    write_id=f"fictional-draft-edit-{revision}"))
                revision += 1
                assert response_json(saved)["revision"] == revision

        if draft_case == "corrected-owner":
            saved = await api.put(draft_url, json=encrypted(
                opened, {"form": {"template_id": template_id}, "submission": None}, write_id="fictional-template-edit"))
            revision = response_json(saved)["revision"]
            assert revision == 1
            partial = {"form": {**form, "subject_user_id": OWNER[:-3]}, "submission": None}
            refused = await api.put(draft_url, json=encrypted(opened, partial, revision=revision, write_id="fictional-partial-owner"))
            assert response_json(refused, 422)["detail"] == {
                "code": "boarding_draft_input_invalid", "message": "Check the boarding request input and try again."}
            unchanged = response_json(await api.post(f"{path}/open", json=context))
            assert (unchanged["revision"], unchanged["snapshot_write_id"]) == (revision, "fictional-template-edit")

        correction = {
            "owner-before-template": "subject_user_id",
            "corrected-countersigner": "facility_countersigner_user_id",
            "corrected-profile": "subject_student_profile_id",
        }.get(draft_case)
        if correction:
            before = opened
            partial = {correction: form[correction][:-3]}
            if draft_case == "owner-before-template":
                media = response_json(await api.post(f"{DOCUMENTS}/templates", json={
                    "document_type": "media_photo_release", "status": "active",
                }, headers={"X-Editor-Request-ID": "fictional-draft-media-template"}))
                for template_choice in ("fictional-unavailable-template", media["id"]):
                    unavailable = await api.put(draft_url, json=encrypted(
                        opened, {"form": {**partial, "template_id": template_choice}, "submission": None},
                        write_id="fictional-unavailable-" + template_choice))
                    assert response_json(unavailable, 404)["detail"]["code"] == "recovery_denied"
            else:
                selected = {key: value for key, value in form.items() if key != correction}
                saved = await api.put(draft_url, json=encrypted(
                    opened, {"form": selected, "submission": None}, write_id="fictional-before-correction"))
                revision = response_json(saved)["revision"]
                before = response_json(await api.post(f"{path}/open", json=context))
                assert revision == 1
                partial = {**selected, **partial}
            refused = await api.put(draft_url, json=encrypted(
                opened, {"form": partial, "submission": None}, revision=revision, write_id="fictional-id-prefix"))
            assert response_json(refused, 422)["detail"] == {
                "code": "boarding_draft_input_invalid", "message": "Check the boarding request input and try again."}
            unchanged = response_json(await api.post(f"{path}/open", json=context))
            for key in ("revision", "snapshot_write_id", "snapshot"):
                assert unchanged.get(key) == before.get(key)

        form.update(boarding_effective_from=TERM["effective_from"], boarding_effective_through=TERM["effective_through"])
        payload = {"form": form, "submission": None}
        write = encrypted(opened, payload, revision=revision, write_id=f"fictional-draft-edit-{revision}")
        save = await api.put(draft_url, json=write)
        if not member:
            assert response_json(save, 422)["detail"] == {
                "code": "boarding_draft_input_invalid", "message": "Check the boarding request input and try again."}
            command = {"state": "unknown", "request_id": "fictional-boarding-command", "started_at": SENT_AT.isoformat()}
            submitted = await api.put(draft_url, json=encrypted(
                opened, {**payload, "submission": command}, write_id="fictional-submitted-form"))
            assert response_json(submitted, 404)["detail"]["code"] == "recovery_denied"
            unchanged = response_json(await api.post(f"{path}/open", json=context))
            assert (unchanged["revision"], unchanged["snapshot_write_id"], unchanged["snapshot"]) == (0, None, None)
            refused = await api.post(REQUESTS, json={"template_id": template_id, **subject, "boarding_term": TERM},
                                     headers={"X-Editor-Request-ID": command["request_id"]})
            assert response_json(refused, 422)["detail"] == "Choose a current horse owner at this barn for a fixed-term boarding agreement."
            assert await db.document_requests.count_documents({}) == 0
            return
        revision += 1
        assert response_json(save)["revision"] == revision
        reopened = response_json(await api.post(f"{path}/open", json=context))
        assert reopened["draft_id"] == opened["draft_id"] and reopened["revision"] == revision
        if draft_case == "dates-before-owner-correction":
            assert reopened["snapshot_write_id"] == "fictional-draft-edit-0"
        if early_field:
            assert (revision, reopened["snapshot_write_id"]) == (3, "fictional-draft-edit-2")
        snap = reopened["snapshot"]
        plain = AESGCM(recovery.unb64(reopened["key_b64"])).decrypt(
            recovery.unb64(snap["nonce_b64"]), recovery.unb64(snap["ciphertext_b64"]),
            recovery.canonical({**reopened["binding"], "revision": revision}))
        restored = json.loads(plain)
        assert restored == payload
        submit = restored["form"]
        start = submit.pop("boarding_effective_from")
        end = submit.pop("boarding_effective_through")
        submit["boarding_term"] = {"effective_from": start, "effective_through": end, "continuation": "none"}
        invalid = await api.post(REQUESTS, json={**submit, "due_at": "2025-09-31"},
                                 headers={"X-Editor-Request-ID": "fictional-invalid-restored-boarding"})
        assert response_json(invalid, 422)["detail"]["code"] == "due_date_invalid"
        created = response_json(await api.post(REQUESTS, json=submit,
                                               headers={"X-Editor-Request-ID": "fictional-restored-boarding"}))
        row = await stored(db, created["id"])
        assert row["barn_id"] == BARN and row["subject_user_id"] == OWNER and row["minor_status"] == "adult"
        assert row.get("subject_student_profile_id") == subject.get("subject_student_profile_id")
        if draft_case in ("corrected-countersigner", "countersigner-before-template"):
            assert row["required_signer_user_ids"] == [OWNER, COUNTERSIGNER["id"]]
        assert row["boarding_term"] == TERM
        assert (row["purpose"], row["due_at"]) == (form["purpose"], form["due_at"])
        if draft_case == "active-issuing-membership":
            # Add forms PR 3: the owner a stored snapshot names is asked only of a save that newly names them.
            # With their membership suspended the draft still opens and its last write is answered as a replay;
            # naming them anew (after clearing them) is refused as bad boarding input.
            await db.account_memberships.update_one({"user_id": OWNER, "barn_id": BARN, "role": "horse_owner"},
                                                     {"$set": {"role_status": "suspended"}})
            assert response_json(await api.get(draft_url))["draft_id"] == opened["draft_id"]
            assert response_json(await api.put(draft_url, json=write))["replayed"] is True
            cleared = response_json(await api.put(draft_url, json=encrypted(
                opened, {"form": {**form, "subject_user_id": ""}, "submission": None}, revision=revision,
                write_id="fictional-owner-cleared")))
            anew = await api.put(draft_url, json=encrypted(
                opened, payload, revision=cleared["revision"], write_id="fictional-owner-anew"))
            assert response_json(anew, 422)["detail"]["code"] == "boarding_draft_input_invalid"

    ordinary_boarding(scenario, terms=True, recover_drafts=True)


def test_attached_boarding_lookup_reports_completion_until_callback_is_observed(ordinary_boarding, ds, monkeypatch):
    async def scenario(db, api, template_id, _version, provider, store):
        rid = await create_request(api, template_id, TERM)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        row = await stored(db, rid)
        assert row["local_status"] == "sent"
        eid = row["provider_envelope_id"]
        [issued] = ds.created
        provider_completion(provider, rid, eid, issued, both_signed=False)
        at = datetime.fromisoformat(COMPLETED_AT.replace("Z", "+00:00"))
        # Issuance is paused. The copy retry still checks offers already sent
        # in this account when both the webhook and signed-copy gates are on.
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS},docusign_signed_copies")
        await copies.retry_due(db, now=at)
        found = await stored(db, rid)
        assert found["local_status"] == "completed" and found["provider_completion_evidence"] == "provider_lookup_only"
        assert provider.calls and all(path == f"/envelopes/{eid}" for path in provider.calls)
        assert len(ds.created) == 1 and found.get("accepted_boarding_term") is None
        review = await review_on(api, monkeypatch, "2026-12-04")
        source = next(s for s in review["sources"] if s["id"] == rid)
        assert source["provider_completion_evidence"] == "provider_lookup_only"
        assert {"completion_evidence_provider_lookup_only", "agreement_term_not_recorded"} <= set(review["uncertain"])

        await copies.retry_due(db, now=at + timedelta(hours=1))
        checked = await stored(db, rid)
        assert checked["signed_copy"]["reason"] == "envelope_signer_not_completed" and store.puts == []
        await completed_callback(api, eid)
        await copies.drain()
        observed = await stored(db, rid)
        assert observed["provider_completion_evidence"] == "callback_only" and observed.get("accepted_boarding_term") is None
        review = await review_on(api, monkeypatch, "2026-12-04")
        assert "completion_evidence_callback_only" in review["uncertain"]
        assert "completion_evidence_provider_lookup_only" not in review["uncertain"]

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("typed_links", [
    pytest.param({}, id="missing-backlink"),
    pytest.param({"linked_user_id": OWNER, "rider_user_id": "fictional-unresolved-reference"}, id="conflicting-backlinks"),
])
def test_unresolved_profile_binding_supplies_no_historical_boarding_subject(ordinary_boarding, typed_links):
    from core.boarding_agreement_terms import bound_owner_profile

    async def scenario(db, _api, _template_id, _version, _provider, _store):
        profile = "fictional-unresolved-boarding-profile"
        await db.users.update_one({"id": OWNER}, {"$set": {"student_profile_id": profile}})
        await db.student_profiles.insert_one({"id": profile, "barn_id": BARN, **typed_links})
        assert await bound_owner_profile(db, BARN, OWNER, profile) is None

    ordinary_boarding(scenario)


@pytest.mark.parametrize("terminal", ["declined", "voided"])
def test_other_terminal_boarding_outcomes_survive_late_sent(ordinary_boarding, monkeypatch, terminal):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        eid = (await stored(db, rid))["provider_envelope_id"]
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send,boarding_agreement_terms")
        ended = await status_callback(api, eid, terminal, COMPLETED_AT, event_only=True)
        assert ended["status"] == terminal
        late = await status_callback(api, eid, "sent", SENT_AT.isoformat(), event_only=True)
        assert late["status"] == terminal
        row = await stored(db, rid)
        assert row["local_status"] == terminal and row.get("accepted_boarding_term") is None

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("source", ["first-send-observed", "adopted-lookup", "attached-lookup"])
def test_recovered_boarding_completion_enters_due_copy_queue(ordinary_boarding, ds, monkeypatch, source):
    async def scenario(db, api, template_id, _version, provider, _store):
        rid = await create_request(api, template_id, TERM)
        at = datetime.fromisoformat(COMPLETED_AT.replace("Z", "+00:00"))
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS_WITH_TERMS},docusign_signed_copies")
        monkeypatch.setattr(copies, "_now", lambda now=None: now or at)
        # Hold the asynchronous worker for the explicit normal sweep below.
        monkeypatch.setattr(copies, "check_soon", lambda *_: None)
        path = f"{REQUESTS}/{rid}/docusign-send"
        evidence = "provider_lookup_only"
        if source == "adopted-lookup":
            ds.create_result = RuntimeError("Fictional create response lost")
            response_json(await api.post(path, json=CONFIRMED_SANDBOX), 502)
            [body] = ds.created
            eid = "fictional-recovered-completion"
            provider_completion(provider, rid, eid, body)
            lookup = {"envelopes": [{
                "envelopeId": eid, "status": "completed", "customFields": body["customFields"],
            }]}
            lookup_http(monkeypatch, json.dumps(lookup).encode())
            ds.create_result = None
            monkeypatch.setattr(envelopes, "_now", lambda: at)
            response_json(await api.post(path, json=CONFIRMED_SANDBOX))
        else:
            if source == "first-send-observed":
                loop = asyncio.get_running_loop()

                def create_with_observed_completion(env, body):
                    issued = ds.create(env, body)
                    callback = asyncio.run_coroutine_threadsafe(completed_callback(api, issued["envelope_id"]), loop)
                    assert callback.result(timeout=15)["quarantined"] is True
                    return issued

                monkeypatch.setattr(envelopes, "create_envelope", create_with_observed_completion)
                evidence = "callback_only"
            response_json(await api.post(path, json=CONFIRMED_SANDBOX))
            eid = (await stored(db, rid))["provider_envelope_id"]
            [body] = ds.created
            provider_completion(provider, rid, eid, body)
            if source == "attached-lookup":
                await copies.retry_due(db, now=at)

        row = await stored(db, rid)
        assert row["provider_envelope_id"] == eid and len(ds.created) == 1
        assert row["local_status"] == "completed" and row["provider_completion_evidence"] == evidence
        pending = row.get("signed_copy") or {}
        assert pending.get("state") == "pending" and pending["attempts"] == 0
        assert datetime.fromisoformat(pending["next_at"]) <= at
        assert row.get("accepted_boarding_term") is None
        fields = row["docusign_send"]["sent"]["execution_proof"]["appearance"]["signature_fields"]
        provider.document = specimen_completion(body, fields)
        await copies.retry_due(db, now=at, limit=1)
        checked = await stored(db, rid)
        assert checked["signed_copy"]["state"] == "verified"
        assert checked["accepted_boarding_term"]["envelope_id"] == eid

    ordinary_boarding(scenario, terms=True)


def test_signed_text_receipt_recovers_after_lookup_completion_without_another_callback(ordinary_boarding, ds, monkeypatch):
    async def scenario(db, api, template_id, version, provider, store):
        rid = await create_request(api, template_id, TERM)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        sent = await stored(db, rid)
        eid = sent["provider_envelope_id"]
        [body] = ds.created
        provider_completion(provider, rid, eid, body)
        fields = sent["docusign_send"]["sent"]["execution_proof"]["appearance"]["signature_fields"]
        provider.document = specimen_completion(body, fields)
        revised = await save_text(api, template_id, REVISED_TEXT, 1)
        assert revised["id"] != version["id"]
        real_record = receipts._record
        interrupted = []

        async def record(db, collection, doc, event, now):
            if doc["id"] == rid and event == "signed" and not interrupted:
                interrupted.append((await stored(db, rid))["local_status"])
                raise OSError("Fictional temporary receipt write failure")
            return await real_record(db, collection, doc, event, now)

        monkeypatch.setattr(receipts, "_record", record)
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS},docusign_signed_copies")
        at = datetime.fromisoformat(COMPLETED_AT.replace("Z", "+00:00"))
        monkeypatch.setattr(copies, "_now", lambda now=None: now or at)
        await copies.retry_due(db, now=at)
        first = await stored(db, rid)
        assert interrupted == ["completed"] and first["provider_completion_evidence"] == "provider_lookup_only"
        assert "signed" not in first.get(receipts.RECEIPTS_FIELD, {})

        for hour in (1, 2):
            await copies.retry_due(db, now=at + timedelta(hours=hour))
        settled = await stored(db, rid)
        assert settled["signed_copy"]["state"] == "verified"
        signed = settled.get(receipts.RECEIPTS_FIELD, {}).get("signed")
        assert signed is not None
        envelope_text = sent[receipts.ENVELOPE_FIELD]
        keys = ("state", "version_id", "template_id", "version", "sha256", "provider_template_id")
        assert {k: signed[k] for k in keys} == {k: envelope_text[k] for k in keys}
        assert signed["version_id"] == version["id"] and settled["provider_envelope_id"] == eid
        assert settled[receipts.RECEIPTS_FIELD]["sent"] == sent[receipts.RECEIPTS_FIELD]["sent"]
        fact = settled["accepted_boarding_term"]
        assert (fact["request_id"], fact["envelope_id"], fact["version_id"]) == (rid, eid, version["id"])

        await copies.retry_due(db, now=at + timedelta(hours=3))
        repeated = await stored(db, rid)
        assert repeated[receipts.RECEIPTS_FIELD] == settled[receipts.RECEIPTS_FIELD]
        assert repeated["signed_copy"] == settled["signed_copy"] and len(store.puts) == 2

    ordinary_boarding(scenario, terms=True)


def test_manager_review_reads_verified_boarding_for_account_id_facility_membership(ordinary_boarding, ds, monkeypatch):
    async def scenario(db, api, template_id, _version, provider, _store):
        await move_owner_to_another_home_barn(db, account_only=True)
        rid = await create_request(api, template_id, TERM)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        sent = await stored(db, rid)
        eid = sent["provider_envelope_id"]
        [body] = ds.created
        fields = sent["docusign_send"]["sent"]["execution_proof"]["appearance"]["signature_fields"]
        provider_completion(provider, rid, eid, body)
        provider.document = specimen_completion(body, fields)
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS_WITH_TERMS},docusign_signed_copies")
        await completed_callback(api, eid)
        await copies.drain()
        completed = await stored(db, rid)
        assert completed["subject_user_id"] == OWNER
        assert completed["accepted_boarding_term"]["request_id"] == rid
        # A separate ordinary pending request remains visible as its own evidence.
        pending = await create_request(api, template_id, LATER_TERM)
        # Only boarding uses this additional membership placement in Review.
        response_json(await api.post(f"{DOCUMENTS}/templates", json={
            "document_type": "general_liability_waiver", "status": "active",
        }, headers={"X-Editor-Request-ID": "fictional-waiver-control"}))
        item = await review_on(api, monkeypatch, "2026-12-04")
        term = item["agreement_term"]
        assert term["request_id"] == rid and term["status"] == "in_force"
        assert {key: term[key] for key in TERM} == TERM
        states = {s["id"]: s["status"] for s in item["sources"] if s["kind"] == "document_request"}
        assert states == {rid: "completed", pending: "draft"}

    ordinary_boarding(scenario, terms=True)


def test_attached_boarding_sweep_signs_in_once_during_account_outage(ordinary_boarding, ds, monkeypatch):
    async def scenario(db, api, template_id, _version, provider, _store):
        ids = []
        answers = {}
        for term in (TERM, LATER_TERM):
            rid = await create_request(api, template_id, term)
            ids.append(rid)
            response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
            sent = await stored(db, rid)
            eid = sent["provider_envelope_id"]
            provider_completion(provider, rid, eid, ds.created[-1], both_signed=False)
            answers[f"/envelopes/{eid}"] = provider.envelope_json
        session = copies._session
        attempts = []

        def unavailable(_env):
            attempts.append("sign-in")
            raise copies.Transient("docusign_sign_in_failed")

        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS},docusign_signed_copies")
        monkeypatch.setattr(copies, "_session", unavailable)
        at = datetime.fromisoformat(COMPLETED_AT.replace("Z", "+00:00"))
        await copies.retry_due(db, now=at, limit=2)
        assert attempts == ["sign-in"] and provider.calls == []
        for rid in ids:
            assert (await stored(db, rid))["local_status"] == "sent"

        monkeypatch.setattr(copies, "_session", session)
        monkeypatch.setattr(copies, "_fetch", lambda _session, path, **_kwargs: answers[path])
        await copies.retry_due(db, now=at + timedelta(hours=1), limit=2)
        for rid in ids:
            row = await stored(db, rid)
            assert row["local_status"] == "completed" and row["provider_completion_evidence"] == "provider_lookup_only"
        assert len(ds.created) == 2

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("source", ["adopted", "attached-gated", "attached-legacy"])
def test_scheduled_signed_receipt_recovers_with_copy_custody_off(ordinary_boarding, ds, monkeypatch, source):
    async def scenario(db, api, template_id, version, provider, store):
        rid = await create_request(api, template_id, TERM)
        path = f"{REQUESTS}/{rid}/docusign-send"
        at = datetime.fromisoformat(COMPLETED_AT.replace("Z", "+00:00"))
        received = at + timedelta(minutes=2)
        if source == "adopted":
            ds.create_result = RuntimeError("Fictional create response lost")
            response_json(await api.post(path, json=CONFIRMED_SANDBOX), 502)
            eid = "fictional-adopted-receipt-envelope"
            [body] = ds.created
            lookup_http(monkeypatch, json.dumps({"envelopes": [{
                "envelopeId": eid, "status": "completed", "statusChangedDateTime": COMPLETED_AT,
                "customFields": body["customFields"],
            }]}).encode())
            monkeypatch.setattr(envelopes, "_now", lambda: received)
        else:
            response_json(await api.post(path, json=CONFIRMED_SANDBOX))
            eid = (await stored(db, rid))["provider_envelope_id"]
            if source == "attached-legacy":
                monkeypatch.setenv("COMMS_FEATURES", "docusign_send,boarding_agreement_terms")
        revised = await save_text(api, template_id, REVISED_TEXT, 1)
        assert revised["id"] != version["id"]
        real_record = receipts._record
        interrupted = []

        async def interrupt_once(db, collection, doc, event, now):
            if doc["id"] == rid and event == "signed" and not interrupted:
                interrupted.append((await stored(db, rid))["local_status"])
                raise OSError("Fictional temporary signed receipt storage interruption")
            return await real_record(db, collection, doc, event, now)

        monkeypatch.setattr(receipts, "_record", interrupt_once)
        monkeypatch.setattr("routes.document_signatures._now_iso", received.isoformat)
        if source == "adopted":
            response_json(await api.post(path, json=CONFIRMED_SANDBOX))
        else:
            await completed_callback(api, eid)
        assert interrupted == ["completed"]
        assert "signed" not in (await stored(db, rid)).get(receipts.RECEIPTS_FIELD, {})
        assert not copies.enabled()
        provider_sign_ins = []
        session = copies._session

        def observe_session(env):
            provider_sign_ins.append("sign-in")
            return session(env)

        monkeypatch.setattr(copies, "_session", observe_session)
        # The actual pass called by the registered hourly lifespan job.
        due = received + timedelta(hours=1)
        await copies.retry_due(db, now=due)
        settled = await stored(db, rid)
        signed = settled.get(receipts.RECEIPTS_FIELD, {}).get("signed")
        assert signed is not None
        assert (signed["version_id"], signed["sha256"], settled["provider_envelope_id"]) == (
            version["id"], version["sha256"], eid)
        assert signed["provider_status_changed_at"] == COMPLETED_AT
        assert settled["docusign_send"]["receipt_envelopes"]["signed"] == eid
        assert datetime.fromisoformat(settled["provider_status_changed_at"].replace("Z", "+00:00")) == at
        await copies.retry_due(db, now=due + timedelta(hours=1))
        repeated = await stored(db, rid)
        assert repeated[receipts.RECEIPTS_FIELD] == settled[receipts.RECEIPTS_FIELD]
        assert "signed_copy" not in repeated and repeated.get("accepted_boarding_term") is None
        assert provider_sign_ins == [] and provider.calls == [] and store.puts == [] and len(ds.created) == 1

    ordinary_boarding(scenario, terms=True)


def test_confirmed_send_keeps_sent_receipt_when_completion_precedes_attachment(ordinary_boarding, ds, monkeypatch):
    async def scenario(db, api, template_id, version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        loop = asyncio.get_running_loop()

        def create_then_complete(env, body):
            issued = ds.create(env, body)
            assert issued["status"] == "sent"
            issued["status_changed_at"] = SENT_AT.isoformat()
            observed = asyncio.run_coroutine_threadsafe(completed_callback(api, issued["envelope_id"]), loop)
            assert observed.result(timeout=15)["quarantined"] is True
            return issued

        monkeypatch.setattr(envelopes, "create_envelope", create_then_complete)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        row = await stored(db, rid)
        assert row["local_status"] == "completed" and row["provider_completion_evidence"] == "callback_only"
        recorded = row[receipts.RECEIPTS_FIELD]
        assert set(recorded) == {"sent", "signed"}
        assert row["docusign_send"]["receipt_envelopes"] == dict.fromkeys(("sent", "signed"), row["provider_envelope_id"])
        assert recorded["sent"]["provider_status_changed_at"] == SENT_AT.isoformat()
        assert recorded["signed"]["provider_status_changed_at"] == COMPLETED_AT
        for entry in recorded.values():
            assert (entry["version_id"], entry["sha256"]) == (version["id"], version["sha256"])
        assert row["provider_status_changed_at"] == COMPLETED_AT
        await completed_callback(api, row["provider_envelope_id"])
        assert (await stored(db, rid))[receipts.RECEIPTS_FIELD] == recorded

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("time_supplied", [True, False], ids=["provider-time", "provider-time-unknown"])
def test_lookup_and_callback_keep_completion_time_distinct_from_view(ordinary_boarding, ds, monkeypatch, time_supplied):
    async def scenario(db, api, template_id, _version, provider, _store):
        rid = await create_request(api, template_id, TERM)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        eid = (await stored(db, rid))["provider_envelope_id"]
        await status_callback(api, eid, "delivered", "2025-10-01T13:00:00Z")
        provider_completion(provider, rid, eid, ds.created[-1], both_signed=False)
        if not time_supplied:
            del provider.envelope_json["completedDateTime"]
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS},docusign_signed_copies")
        monkeypatch.setattr(copies, "check_soon", lambda *_: None)
        at = datetime.fromisoformat(COMPLETED_AT.replace("Z", "+00:00"))
        await copies.retry_due(db, now=at + timedelta(minutes=2))

        async def read_time():
            item = await review_on(api, monkeypatch, "2026-12-04")
            source = next(s for s in item["sources"] if s["id"] == rid)
            assert source["status"] == "completed"
            stamp = source.get("status_changed_at")
            return datetime.fromisoformat(stamp.replace("Z", "+00:00")) if stamp else None

        assert await read_time() == (at if time_supplied else None)
        await completed_callback(api, eid)
        assert await read_time() == at

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("webhook_mode", ["gated", "legacy"])
def test_dated_completion_with_only_notification_time_can_later_be_timed(ordinary_boarding, monkeypatch, webhook_mode):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        eid = (await stored(db, rid))["provider_envelope_id"]
        if webhook_mode == "legacy":
            monkeypatch.setenv("COMMS_FEATURES", "docusign_send,boarding_agreement_terms")
        await status_callback(api, eid, "delivered", "2025-10-01T13:00:00Z")
        await status_callback(api, eid, "completed", "2025-10-01T15:02:00Z", event_only=True)
        first = await stored(db, rid)
        assert first["local_status"] == "completed" and first["provider_completion_evidence"] == "callback_only"
        assert first.get("provider_status_changed_at") is None
        signed = first[receipts.RECEIPTS_FIELD]["signed"]
        assert signed["provider_status_changed_at"] is None
        await completed_callback(api, eid)
        await status_callback(api, eid, "completed", "2025-10-01T15:10:00Z", event_only=True)
        repeated = await stored(db, rid)
        assert repeated["provider_status_changed_at"] == COMPLETED_AT
        assert repeated[receipts.RECEIPTS_FIELD]["signed"] == signed

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("stage", ["affirmative-sent", "untimed-delivered", "verified-completion"])
def test_dated_boarding_uses_time_from_the_observed_event(ordinary_boarding, ds, monkeypatch, stage):
    async def scenario(db, api, template_id, version, provider, _store):
        if stage == "affirmative-sent":
            import requests

            def acknowledge(url, *, json, timeout, headers):
                assert url.endswith("/envelopes")
                return httpx.Response(201, content=b'{"envelopeId":"fictional-acknowledged-envelope"}')

            monkeypatch.setattr(envelopes, "_session", lambda env: {
                "base": "https://demo.docusign.net/restapi/v2.1/accounts/test", "auth": "Bearer specimen"})
            monkeypatch.setattr(envelopes, "create_envelope", REAL_CREATE)
            monkeypatch.setattr(requests, "post", acknowledge)
        else:
            def timed_create(env, body):
                return {**ds.create(env, body), "status_changed_at": SENT_AT.isoformat()}

            monkeypatch.setattr(envelopes, "create_envelope", timed_create)
        rid = await create_request(api, template_id, TERM)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        sent = await stored(db, rid)
        eid = sent["provider_envelope_id"]
        original = sent.get(receipts.RECEIPTS_FIELD, {})

        async def review_source(status):
            review = await review_on(api, monkeypatch, "2026-12-04")
            source = next(s for s in review["sources"] if s["id"] == rid)
            assert source["status"] == status
            stamp = source.get("status_changed_at")
            return datetime.fromisoformat(stamp.replace("Z", "+00:00")) if stamp else None

        if stage == "affirmative-sent":
            assert sent["local_status"] == "sent" and "sent" not in original
            await status_callback(api, eid, "sent", SENT_AT.isoformat())
            receipt = (await stored(db, rid))[receipts.RECEIPTS_FIELD]["sent"]
            assert receipt["provider_status_changed_at"] == SENT_AT.isoformat()
            assert (receipt["version_id"], receipt["sha256"]) == (version["id"], version["sha256"])
            assert await review_source("sent") == SENT_AT
            await status_callback(api, eid, "sent", SENT_AT.isoformat())
            assert (await stored(db, rid))[receipts.RECEIPTS_FIELD]["sent"] == receipt
            assert await review_source("sent") == SENT_AT
            return

        if stage == "untimed-delivered":
            await status_callback(api, eid, "delivered", "2025-10-01T13:00:00Z", event_only=True)
            viewed = await stored(db, rid)
            recorded = viewed[receipts.RECEIPTS_FIELD]
            assert viewed["local_status"] == "viewed"
            assert recorded["viewed"]["provider_status_changed_at"] is None
            assert recorded["viewed"]["version_id"] == version["id"] and recorded["sent"] == original["sent"]
            assert viewed["webhook_last_applied"]["changed_at"] is None
            assert await review_source("viewed") is None
            # Delayed replay of the actual send cannot replace the viewed observation.
            await status_callback(api, eid, "sent", SENT_AT.isoformat())
            assert (await stored(db, rid))[receipts.RECEIPTS_FIELD] == recorded
            assert await review_source("viewed") is None
            return

        await status_callback(api, eid, "completed", "2025-10-01T15:02:00Z", event_only=True)
        observed = await stored(db, rid)
        recorded = observed[receipts.RECEIPTS_FIELD]
        assert observed["provider_completion_evidence"] == "callback_only"
        assert recorded["signed"]["provider_status_changed_at"] is None
        assert recorded["signed"]["version_id"] == version["id"] and recorded["sent"] == original["sent"]
        assert await review_source("completed") is None
        [body] = ds.created
        provider_completion(provider, rid, eid, body)
        fields = sent["docusign_send"]["sent"]["execution_proof"]["appearance"]["signature_fields"]
        provider.document = specimen_completion(body, fields)
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS_WITH_TERMS},docusign_signed_copies")
        at = datetime.fromisoformat(COMPLETED_AT.replace("Z", "+00:00"))
        await copies.retry_due(db, now=at + timedelta(hours=1))
        verified = await stored(db, rid)
        assert verified["provider_completion_evidence"] == "signed_copy_verified"
        assert verified["accepted_boarding_term"]["envelope_id"] == eid
        assert verified[receipts.RECEIPTS_FIELD] == recorded
        assert verified["webhook_last_applied"] == observed["webhook_last_applied"]
        assert await review_source("completed") == at
        await status_callback(api, eid, "completed", "2025-10-01T16:05:00Z", event_only=True)
        assert (await stored(db, rid))[receipts.RECEIPTS_FIELD] == recorded
        assert await review_source("completed") == at

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("webhook_mode,provider_event,timed,after_completion", [
    pytest.param("gated", "sent", True, False, id="gated-affirmative-sent"),
    pytest.param("legacy", "sent", False, False, id="legacy-untimed-affirmative-sent"),
    pytest.param("legacy", "delivered", True, False, id="legacy-timed-view"),
    pytest.param("gated", "delivered", False, False, id="gated-unknown-view"),
    pytest.param("gated", "sent", True, True, id="gated-sent-after-completion"),
    pytest.param("gated", "delivered", True, True, id="gated-view-after-verified-completion"),
    pytest.param("legacy", "delivered", True, True, id="legacy-view-after-completion"),
    pytest.param("legacy", "delivered", False, True, id="legacy-untimed-view-after-completion"),
])
def test_boarding_receipt_retry_preserves_original_observation(ordinary_boarding, ds, monkeypatch,
                                                              webhook_mode, provider_event, timed, after_completion):
    async def scenario(db, api, template_id, version, provider, _store):
        is_sent = provider_event == "sent"
        status = "sent" if is_sent else "viewed"
        verify_copy = after_completion and not is_sent and webhook_mode == "gated"
        id_only_create = is_sent or (after_completion and webhook_mode == "legacy")

        def create(env, body):
            issued = ds.create(env, body)
            if id_only_create:
                # The parsed ID-only acknowledgement does not affirm a send.
                return {**issued, "status": "", "status_changed_at": None}
            return {**issued, "status_changed_at": SENT_AT.isoformat()}

        monkeypatch.setattr(envelopes, "create_envelope", create)
        rid = await create_request(api, template_id, TERM)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        sent = await stored(db, rid)
        eid = sent["provider_envelope_id"]
        initial = sent.get(receipts.RECEIPTS_FIELD, {})
        assert sent["local_status"] == "sent"
        if id_only_create:
            assert "sent" not in initial
        else:
            assert initial["sent"]["provider_status_changed_at"] == SENT_AT.isoformat()
        if webhook_mode == "legacy":
            monkeypatch.setenv("COMMS_FEATURES", "docusign_send,boarding_agreement_terms")

        record = receipts._record
        failures = []

        async def interrupt_once(db, collection, doc, event_name, now):
            if doc["id"] == rid and event_name == status and not failures:
                failures.append(now)
                raise OSError("Fictional temporary receipt-store failure")
            return await record(db, collection, doc, event_name, now)

        monkeypatch.setattr(receipts, "_record", interrupt_once)
        provider_time = (SENT_AT + timedelta(minutes=10)).isoformat()
        arrival = (SENT_AT + timedelta(minutes=11)).isoformat()
        expected_time = provider_time if timed else None
        monkeypatch.setattr("routes.document_signatures._now_iso", lambda: arrival)
        observed = await status_callback(api, eid, provider_event, provider_time, event_only=not timed)
        assert observed["status"] == status
        row = await stored(db, rid)
        observation = row["webhook_last_applied"]
        assert observation == {"status": status, "changed_at": expected_time, "at": arrival}
        assert failures == [arrival] and status not in row.get(receipts.RECEIPTS_FIELD, {})

        reference = row
        if after_completion:
            if verify_copy:
                [body] = ds.created
                provider_completion(provider, rid, eid, body)
                fields = sent["docusign_send"]["sent"]["execution_proof"]["appearance"]["signature_fields"]
                provider.document = specimen_completion(body, fields)
                monkeypatch.setenv("COMMS_FEATURES", f"{COMMS_WITH_TERMS},docusign_signed_copies")
            completion = datetime.fromisoformat(COMPLETED_AT.replace("Z", "+00:00"))
            completed_arrival = (completion + timedelta(minutes=1)).isoformat()
            monkeypatch.setattr("routes.document_signatures._now_iso", lambda: completed_arrival)
            await completed_callback(api, eid)
            await copies.drain()
            reference = await stored(db, rid)
            assert reference["local_status"] == "completed"
            assert reference["provider_completion_evidence"] == ("signed_copy_verified" if verify_copy else "callback_only")
            assert reference["webhook_last_applied"]["status"] == "completed"
            signed = reference[receipts.RECEIPTS_FIELD]["signed"]
            assert (signed["provider_status_changed_at"], signed["recorded_at"]) == (COMPLETED_AT, completed_arrival)
            assert (signed["version_id"], signed["sha256"]) == (version["id"], version["sha256"])
            assert reference["docusign_send"]["receipt_envelopes"]["signed"] == eid
            assert status not in reference[receipts.RECEIPTS_FIELD]
            if verify_copy:
                fact = reference["accepted_boarding_term"]
                assert fact["envelope_id"] == eid and {field: fact[field] for field in TERM} == TERM
            # An ordinary late progress notification cannot establish an
            # original observation for a stage that was never retained.
            if id_only_create and not is_sent:
                assert "sent" not in reference["docusign_send"]["first_progress"]
                late = (completion + timedelta(minutes=5)).isoformat()
                monkeypatch.setattr("routes.document_signatures._now_iso", lambda: late)
                assert (await status_callback(api, eid, "sent", SENT_AT.isoformat()))["status"] == "completed"
                assert (await stored(db, rid))[receipts.RECEIPTS_FIELD] == reference[receipts.RECEIPTS_FIELD]

        final_status = reference["local_status"]
        final_time = COMPLETED_AT if after_completion else expected_time
        recovered = None
        for minute in (20, 30):
            repeat_start = completion if after_completion else SENT_AT
            repeat = (repeat_start + timedelta(minutes=minute)).isoformat()
            monkeypatch.setattr("routes.document_signatures._now_iso", lambda: repeat)
            exact_repeat = after_completion and minute == 20
            response = await status_callback(api, eid, provider_event, provider_time if exact_repeat else repeat,
                                             event_only=not (exact_repeat and timed))
            assert response["status"] == final_status
            saved = await stored(db, rid)
            assert status in saved[receipts.RECEIPTS_FIELD]
            claim = saved[receipts.RECEIPTS_FIELD][status]
            assert (claim["provider_status_changed_at"], claim["recorded_at"]) == (expected_time, arrival)
            assert (claim["version_id"], claim["sha256"]) == (version["id"], version["sha256"])
            assert saved["docusign_send"]["receipt_envelopes"][status] == eid
            assert saved["webhook_last_applied"] == reference["webhook_last_applied"]
            if "sent" in initial:
                assert saved[receipts.RECEIPTS_FIELD]["sent"] == initial["sent"]
            if after_completion:
                assert response["outcome"] == ("stale" if exact_repeat and timed else "terminal_conflict")
                assert saved[receipts.RECEIPTS_FIELD] == {**reference[receipts.RECEIPTS_FIELD], status: claim}
                for key in ("provider_status_changed_at", "provider_completion_evidence", "accepted_boarding_term", "signed_copy"):
                    assert saved.get(key) == reference.get(key)
            if recovered is not None:
                assert claim == recovered
            recovered = claim
            review = await review_on(api, monkeypatch, "2026-12-04")
            source = next(s for s in review["sources"] if s["id"] == rid)
            assert (source["status"], source["status_changed_at"]) == (final_status, final_time)
            if after_completion:
                assert source["provider_completion_evidence"] == reference["provider_completion_evidence"]
            if verify_copy:
                term = review["agreement_term"]
                assert (term["request_id"], term["status"]) == (rid, "in_force")
                assert {field: term[field] for field in TERM} == TERM

    ordinary_boarding(scenario, terms=True)


def test_boarding_review_tracks_current_issuing_role_after_owner_role_ends(ordinary_boarding, monkeypatch):
    check_review_role_change(ordinary_boarding, monkeypatch, mixed_templates=False)


def test_mixed_review_preserves_general_roles_when_boarding_owner_role_ends(ordinary_boarding, monkeypatch):
    check_review_role_change(ordinary_boarding, monkeypatch, mixed_templates=True)


def check_review_role_change(ordinary_boarding, monkeypatch, *, mixed_templates):
    from core.account_memberships import invite_membership_from_user

    async def scenario(db, api, template_id, _version, _provider, _store):
        await move_owner_to_another_home_barn(db)
        rid = await create_request(api, template_id, TERM)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        await completed_callback(api, (await stored(db, rid))["provider_envelope_id"])
        before = await review_on(api, monkeypatch, "2026-12-04")
        assert any(source["id"] == rid for source in before["sources"])
        later = await create_request(api, template_id, LATER_TERM)
        owner = await db.users.find_one({"id": OWNER})
        if mixed_templates:
            release = response_json(await api.post(f"{DOCUMENTS}/templates", json={
                "document_type": "media_photo_release", "status": "active",
            }, headers={"X-Editor-Request-ID": "fictional-media-release-template"}))
        else:
            await db.account_memberships.insert_one(invite_membership_from_user(
                owner, invite={"id": "fictional-rider-invite", "role": "rider"}, barn_id=BARN,
                generated_at=COMPLETED_AT))
        await db.account_memberships.update_one({"user_id": OWNER, "barn_id": BARN, "role": "horse_owner"},
                                                {"$set": {"role_status": "suspended"}})
        refused = await api.post(f"{REQUESTS}/{later}/docusign-send", json=CONFIRMED_SANDBOX)
        assert response_json(refused, 422)["detail"]["code"] == "boarding_owner_unavailable"
        review = response_json(await api.get(f"/api/paperwork-review/{OWNER}"))
        assert all(item["document_type"] != DOCUMENT_TYPE for item in review["items"])
        if mixed_templates:
            [item] = review["items"]
            assert item["document_type"] == "media_photo_release" and item["template"]["id"] == release["id"]
            assert "horse_owner" in review["subject_roles"]
        assert (await stored(db, rid))["boarding_term"] == TERM

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("case", [
    "legacy-exact-attempt", "legacy-conflicting-request", "legacy-inconclusive", "dated-missing-request",
    "legacy-different-attempt", "legacy-two-envelopes",
])
def test_filtered_lookup_requires_the_applicable_envelope_identity(ordinary_boarding, ds, monkeypatch, case):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM if case == "dated-missing-request" else None)
        path = f"{REQUESTS}/{rid}/docusign-send"
        command = CONFIRMED_SANDBOX if case == "dated-missing-request" else {}
        ds.create_result = RuntimeError("Fictional create response lost")
        response_json(await api.post(path, json=command), 502)
        [body] = ds.created
        fields = [field for field in body["customFields"]["textCustomFields"]
                  if field["name"] == envelopes.ATTEMPT_ID_FIELD]
        [attempt] = (await stored(db, rid))["docusign_send"]["uncertain"]
        assert [field["value"] for field in fields] == [attempt["attempt_id"]]
        if case == "legacy-inconclusive":
            fields = []
        if case == "legacy-different-attempt":
            fields = [{"name": envelopes.ATTEMPT_ID_FIELD, "value": "fictional-other-attempt"}]
        if case == "legacy-conflicting-request":
            fields.append({"name": envelopes.REQUEST_ID_FIELD, "value": "fictional-unrelated-request"})
        eid = "fictional-earlier-filtered-envelope"
        result = {"envelopeId": eid, "status": "sent", "createdDateTime": SENT_AT.isoformat(),
                  "customFields": {"textCustomFields": fields}}
        rows = [result]
        if case == "legacy-two-envelopes":
            rows.append({**result, "envelopeId": "fictional-second-envelope",
                         "createdDateTime": (SENT_AT + timedelta(minutes=1)).isoformat()})
        lookup_http(monkeypatch, json.dumps({"envelopes": rows}).encode(), request_id=rid)
        monkeypatch.setattr(envelopes, "_now", lambda: SENT_AT + timedelta(minutes=11))
        ds.create_result = None
        expected = case == "legacy-exact-attempt"
        response_json(await api.post(path, json=command), 200 if expected else 502)
        saved = await stored(db, rid)
        assert len(ds.created) == 1
        assert saved["provider_envelope_id"] == (eid if expected else None)
        if expected:
            assert saved["docusign_send"]["adopted_earlier_envelope"] is True
        else:
            assert saved["docusign_send"]["uncertain"]

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("gated", [True, False], ids=["gated", "legacy"])
def test_contradictory_terminal_notice_leaves_dated_offer_open(ordinary_boarding, monkeypatch, gated):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        if not gated:
            monkeypatch.setenv("COMMS_FEATURES", "docusign_send,boarding_agreement_terms")
        before = await stored(db, rid)
        eid = before["provider_envelope_id"]

        # Same synthetic envelope and account. The summary still says sent
        # while the notification reports a decline.
        await status_callback(api, eid, "sent", "2025-10-01T13:00:00Z", event_name="envelope-declined")
        after = await stored(db, rid)
        assert after["local_status"] == before["local_status"] == "sent"
        assert after.get("provider_status_changed_at") == before.get("provider_status_changed_at")
        assert after.get("accepted_boarding_term") is None

        assert (await completed_callback(api, eid))["status"] == "completed"
        completed = await stored(db, rid)
        assert completed["provider_completion_evidence"] == "callback_only"
        assert completed.get("accepted_boarding_term") is None

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("terminal", ["declined", "voided"])
def test_legacy_dated_terminal_notices_follow_event_order(ordinary_boarding, monkeypatch, terminal):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        eid = (await stored(db, rid))["provider_envelope_id"]
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send,boarding_agreement_terms")
        assert (await status_callback(api, eid, "delivered", "2025-10-01T13:00:00Z"))["status"] == "viewed"
        viewed = await stored(db, rid)

        await status_callback(api, eid, terminal, "2025-10-01T12:30:00Z")
        assert (await stored(db, rid))["local_status"] == "viewed"
        assert (await stored(db, rid))["provider_status_changed_at"] == viewed["provider_status_changed_at"]

        assert (await status_callback(api, eid, terminal, COMPLETED_AT))["status"] == terminal
        ended = await stored(db, rid)
        assert ended["provider_status_changed_at"] == COMPLETED_AT
        assert ended.get("accepted_boarding_term") is None
        await status_callback(api, eid, terminal, "2025-10-01T16:00:00Z")
        await status_callback(api, eid, terminal, None, event_only=True)
        after_repeat = await stored(db, rid)
        assert after_repeat["local_status"] == terminal
        assert after_repeat["provider_status_changed_at"] == ended["provider_status_changed_at"]
        assert after_repeat["provider_event_at"] == ended["provider_event_at"]

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("terminal,when", [("declined", "2025-10-01T16:00:00Z"), ("voided", None)],
                         ids=["timed-decline", "untimed-void"])
def test_legacy_terminal_conflict_preserves_verified_boarding_term(ordinary_boarding, ds, monkeypatch, terminal, when):
    async def scenario(db, api, template_id, _version, provider, _store):
        rid = await create_request(api, template_id, TERM)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json=CONFIRMED_SANDBOX))
        sent = await stored(db, rid)
        eid = sent["provider_envelope_id"]
        [body] = ds.created
        provider_completion(provider, rid, eid, body)
        fields = sent["docusign_send"]["sent"]["execution_proof"]["appearance"]["signature_fields"]
        provider.document = specimen_completion(body, fields)
        arrival = datetime(2025, 10, 1, 15, 1, tzinfo=timezone.utc)
        monkeypatch.setattr("routes.document_signatures._now_iso", arrival.isoformat)
        monkeypatch.setattr(copies, "_now", lambda now=None: now or arrival)
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS_WITH_TERMS},docusign_signed_copies")
        await completed_callback(api, eid)
        await copies.drain()
        verified = await stored(db, rid)
        accepted = verified["accepted_boarding_term"]
        assert verified["provider_completion_evidence"] == "signed_copy_verified"
        assert {key: accepted[key] for key in TERM} == TERM

        monkeypatch.setenv("COMMS_FEATURES", "docusign_send,boarding_agreement_terms")
        await status_callback(api, eid, terminal, when, event_only=when is None)
        after = await stored(db, rid)
        assert after["local_status"] == "completed"
        for key in ("provider_status", "provider_status_changed_at", "provider_completion_evidence", "accepted_boarding_term"):
            assert after[key] == verified[key]
        item = await review_on(api, monkeypatch, "2026-12-04")
        assert (item["agreement_term"]["request_id"], item["agreement_term"]["status"]) == (rid, "in_force")

    ordinary_boarding(scenario, terms=True)


def test_legacy_undated_request_accepts_an_ordinary_void(ordinary_boarding, monkeypatch):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id)
        response_json(await api.post(f"{REQUESTS}/{rid}/docusign-send", json={}))
        eid = (await stored(db, rid))["provider_envelope_id"]
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        assert (await status_callback(api, eid, "voided", COMPLETED_AT))["status"] == "voided"
        row = await stored(db, rid)
        assert row["local_status"] == "voided" and row["provider_status_changed_at"] == COMPLETED_AT
        assert "boarding_term" not in row and row.get("accepted_boarding_term") is None

    ordinary_boarding(scenario)


def test_registered_boarding_draft_can_correct_a_refused_profile_selection(ordinary_boarding, ds, monkeypatch):
    from core import input_recovery as recovery
    from core.quick_add_commands import COLLECTION
    from test_input_recovery import encrypted

    async def scenario(db, api, template_id, _version, _provider, _store):
        profile = "fictional-boarding-owner-profile"
        other_profile = "fictional-other-adult-profile"
        other_owner = "fictional-other-adult-owner"
        await db.users.insert_one({"id": other_owner, "barn_id": BARN, "role": "horse_owner",
                                   "minor_status": "adult", "account_status": "active"})
        await db.student_profiles.insert_many([
            {"id": profile, "barn_id": BARN, "linked_user_id": OWNER, "minor_status": "adult"},
            {"id": other_profile, "barn_id": BARN, "linked_user_id": other_owner, "minor_status": "adult"},
        ])
        monkeypatch.setenv("APP_ENV", "test")
        monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
        monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "test-v1")
        monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"test-v1": recovery.b64(bytes(range(32)))}))
        monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", "test-only-not-production-authority")
        opened = response_json(await api.post("/api/recovery-drafts/open", json={"adapter": "quick_add_document_request"}))
        draft_url = f'/api/recovery-drafts/{opened["draft_id"]}'
        form = {"template_id": template_id, "subject_user_id": OWNER, "subject_student_profile_id": profile,
                "boarding_effective_from": TERM["effective_from"], "boarding_effective_through": TERM["effective_through"]}
        corrected = {"form": form, "submission": None}
        first = await api.put(draft_url, json=encrypted(opened, corrected, write_id="fictional-original-editor-form"))
        assert response_json(first)["revision"] == 1

        # The manager changes only the selected profile in the same barn.
        # Recovery preserves editable form values; create verifies the pair.
        bad_form = {**form, "subject_student_profile_id": other_profile}
        action = "fictional-boarding-profile-choice"
        submission = {"state": "unknown", "request_id": action, "started_at": SENT_AT.isoformat()}
        held = await api.put(draft_url, json=encrypted(
            opened, {"form": bad_form, "submission": submission}, revision=1, write_id="fictional-held-profile-choice"))
        assert response_json(held)["revision"] == 2
        command = {"template_id": template_id, "subject_user_id": OWNER,
                   "subject_student_profile_id": other_profile, "boarding_term": TERM}
        refusal = response_json(await api.post(REQUESTS, json=command, headers={"X-Editor-Request-ID": action}), 422)
        assert refusal["detail"] == "The subject must be this student's own account."
        assert await db.document_requests.count_documents({}) == 0 and not ds.created
        assert refusal.get("code") == "quick_add_rejected"
        assert await db[COLLECTION].find_one({"request_id": action}) is None

        cleared = await api.put(draft_url, json=encrypted(
            opened, corrected, revision=2, write_id="fictional-corrected-profile-form"))
        assert response_json(cleared)["revision"] == 3
        fixed_action = "fictional-corrected-boarding-profile"
        fixed_submission = {**submission, "request_id": fixed_action}
        held = await api.put(draft_url, json=encrypted(
            opened, {**corrected, "submission": fixed_submission}, revision=3, write_id="fictional-held-corrected-profile"))
        assert response_json(held)["revision"] == 4
        fixed_command = {**command, "subject_student_profile_id": profile}
        headers = {"X-Editor-Request-ID": fixed_action}
        created = response_json(await api.post(REQUESTS, json=fixed_command, headers=headers))
        row = await stored(db, created["id"])
        assert row["subject_student_profile_id"] == profile and row["boarding_term"] == TERM
        receipt = await db[COLLECTION].find_one({"request_id": fixed_action})
        assert receipt["state"] == "completed" and receipt["result"]["id"] == created["id"]
        assert response_json(await api.post(REQUESTS, json=fixed_command, headers=headers))["id"] == created["id"]
        assert await db.document_requests.count_documents({}) == 1 and not ds.created

    ordinary_boarding(scenario, terms=True, recover_drafts=True)


@pytest.mark.parametrize("gated", [True, False], ids=["gated", "legacy"])
def test_dated_expiry_follows_envelope_status_order(ordinary_boarding, monkeypatch, gated):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        response_json(await send(api, rid))
        eid = (await stored(db, rid))["provider_envelope_id"]
        if not gated:
            monkeypatch.setenv("COMMS_FEATURES", "docusign_send,boarding_agreement_terms")
        await status_callback(api, eid, "delivered", "2025-10-01T13:00:00Z")

        await status_callback(api, eid, "expired", "2025-10-01T12:30:00Z", event_name="envelope-updated")
        viewed = await stored(db, rid)
        assert viewed["local_status"] == "viewed"
        assert viewed["provider_status_changed_at"] == "2025-10-01T13:00:00Z"

        when = "2025-10-01T15:00:00Z"
        first = await status_callback(api, eid, "expired", when, event_name="envelope-updated")
        assert first["status"] == "expired"
        expired = await stored(db, rid)
        assert expired["provider_status_changed_at"] == when
        assert expired.get("accepted_boarding_term") is None
        await status_callback(api, eid, "expired", "2025-10-01T16:00:00Z", event_name="envelope-updated")
        await status_callback(api, eid, "expired", None, event_name="envelope-updated")
        await status_callback(api, eid, "unrecognized", None, event_name="envelope-updated")
        after = await stored(db, rid)
        for key in ("local_status", "provider_status", "provider_status_changed_at", "provider_event_at"):
            assert after[key] == expired[key]

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("gated", [True, False], ids=["gated", "legacy"])
def test_late_expiry_preserves_the_accepted_boarding_agreement(ordinary_boarding, ds, monkeypatch, gated):
    async def scenario(db, api, template_id, _version, provider, _store):
        rid = await create_request(api, template_id, TERM)
        response_json(await send(api, rid))
        sent = await stored(db, rid)
        eid = sent["provider_envelope_id"]
        [body] = ds.created
        provider_completion(provider, rid, eid, body)
        fields = sent["docusign_send"]["sent"]["execution_proof"]["appearance"]["signature_fields"]
        provider.document = specimen_completion(body, fields)
        arrival = datetime(2025, 10, 1, 15, 1, tzinfo=timezone.utc)
        monkeypatch.setattr("routes.document_signatures._now_iso", arrival.isoformat)
        monkeypatch.setattr(copies, "_now", lambda now=None: now or arrival)
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS_WITH_TERMS},docusign_signed_copies")
        await completed_callback(api, eid)
        await copies.drain()
        accepted = await stored(db, rid)
        assert accepted["provider_completion_evidence"] == "signed_copy_verified"
        assert {key: accepted["accepted_boarding_term"][key] for key in TERM} == TERM

        monkeypatch.setenv("COMMS_FEATURES", COMMS_WITH_TERMS if gated else "docusign_send,boarding_agreement_terms")
        late = await status_callback(api, eid, "expired", "2025-10-01T16:00:00Z", event_name="envelope-updated")
        assert late["status"] == "completed"
        after = await stored(db, rid)
        for key in ("local_status", "provider_status", "provider_status_changed_at", "provider_completion_evidence",
                    "accepted_boarding_term", receipts.RECEIPTS_FIELD):
            assert after[key] == accepted[key]
        item = await review_on(api, monkeypatch, "2026-12-04")
        assert (item["agreement_term"]["request_id"], item["agreement_term"]["status"]) == (rid, "in_force")

    ordinary_boarding(scenario, terms=True)


def test_dated_recipient_notifications_are_not_envelope_progress():
    # Pure classification of the ordinary fixture. No webhook or provider transport.
    from core import signature_webhook_gate as gate
    from core.document_workflows import provider_status_to_local_status

    at = "2025-10-01T13:00:00Z"
    for name in ("recipient-authenticationfailed", "recipient-delivered"):
        status, when = gate.boarding_observation(event("sent", at, name=name))
        assert provider_status_to_local_status(status) not in gate.RANK, name
        assert when is None

    assert gate.boarding_observation(event("declined", at, name="recipient-declined")) == ("declined", at)
    summary_only = event("completed", COMPLETED_AT)
    del summary_only["event"]
    assert gate.boarding_observation(summary_only) == ("completed", COMPLETED_AT)


def test_registered_boarding_draft_can_replace_a_countersigner_after_role_change(ordinary_boarding, ds, monkeypatch):
    from core import input_recovery as recovery
    from core.quick_add_commands import COLLECTION
    from test_input_recovery import encrypted

    async def scenario(db, api, template_id, _version, _provider, _store):
        monkeypatch.setenv("APP_ENV", "test")
        monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
        monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "test-v1")
        monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"test-v1": recovery.b64(bytes(range(32)))}))
        monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", "test-only-not-production-authority")
        opened = response_json(await api.post("/api/recovery-drafts/open", json={"adapter": "quick_add_document_request"}))
        draft_url = f'/api/recovery-drafts/{opened["draft_id"]}'
        form = {"template_id": template_id, "subject_user_id": OWNER,
                "facility_countersigner_user_id": COUNTERSIGNER["id"],
                "boarding_effective_from": TERM["effective_from"], "boarding_effective_through": TERM["effective_through"]}
        command = {"template_id": template_id, "subject_user_id": OWNER, "boarding_term": TERM,
                   "facility_countersigner_user_id": COUNTERSIGNER["id"]}
        saved = await api.put(draft_url, json=encrypted(
            opened, {"form": form, "submission": None}, write_id="fictional-countersigner-draft"))
        assert response_json(saved)["revision"] == 1

        # The selected person remains active at this barn and no longer manages it.
        await db.users.update_one({"id": COUNTERSIGNER["id"], "barn_id": BARN}, {"$set": {"role": "trainer"}})
        action = "fictional-countersigner-submit"
        submission = {"state": "unknown", "request_id": action, "started_at": SENT_AT.isoformat()}
        held = await api.put(draft_url, json=encrypted(
            opened, {"form": form, "submission": submission}, revision=1, write_id=action))
        assert response_json(held)["revision"] == 2

        refusal = response_json(await api.post(REQUESTS, json=command, headers={"X-Editor-Request-ID": action}), 422)
        assert refusal["detail"] == {"code": "countersigner_not_barn_management",
                                     "message": "The barn's countersigner is one of this barn's managers."}
        assert await db.document_requests.count_documents({}) == 0 and not ds.created
        assert refusal.get("code") == "quick_add_rejected"
        assert await db[COLLECTION].find_one({"request_id": action}) is None

        corrected = {**form, "facility_countersigner_user_id": MANAGER["id"]}
        saved = await api.put(draft_url, json=encrypted(
            opened, {"form": corrected, "submission": None}, revision=2, write_id="fictional-replacement-draft"))
        assert response_json(saved)["revision"] == 3
        retry = "fictional-replacement-submit"
        held = await api.put(draft_url, json=encrypted(
            opened, {"form": corrected, "submission": {**submission, "request_id": retry}}, revision=3, write_id=retry))
        assert response_json(held)["revision"] == 4

        command["facility_countersigner_user_id"] = MANAGER["id"]
        headers = {"X-Editor-Request-ID": retry}
        created = response_json(await api.post(REQUESTS, json=command, headers=headers))
        row = await stored(db, created["id"])
        assert row["boarding_term"] == TERM and row["required_signer_user_ids"] == [OWNER, MANAGER["id"]]
        receipt = await db[COLLECTION].find_one({"request_id": retry})
        assert receipt["state"] == "completed" and receipt["result"]["id"] == created["id"]
        assert response_json(await api.post(REQUESTS, json=command, headers=headers))["id"] == created["id"]
        assert await db.document_requests.count_documents({}) == 1 and not ds.created

    ordinary_boarding(scenario, terms=True, recover_drafts=True)


@pytest.mark.parametrize("lookup", ["empty", "voided"])
def test_boarding_check_reports_only_no_recoverable_envelope(ordinary_boarding, ds, monkeypatch, lookup):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        path = f"{REQUESTS}/{rid}/docusign-send"
        ds.create_result = RuntimeError("Fictional send response unavailable")
        response_json(await api.post(path, json=CONFIRMED_SANDBOX), 502)
        [body] = ds.created
        [original] = (await stored(db, rid))["docusign_send"]["uncertain"]
        monkeypatch.setattr(envelopes, "_now", lambda: SENT_AT + timedelta(minutes=11))
        monkeypatch.setenv("COMMS_FEATURES", COMMS)

        rows = ([{"envelopeId": "fictional-voided-boarding", "status": "voided", "customFields": body["customFields"]}]
                if lookup == "voided" else [])
        page = {"envelopes": rows, "resultSetSize": str(len(rows)), "totalSetSize": str(len(rows))}
        lookup_http(monkeypatch, json.dumps(page).encode(), request_id=rid)

        def unexpected_issue(*args, **kwargs):
            pytest.fail("The non-issuing Check reached the local create adapter")

        monkeypatch.setattr(envelopes, "create_envelope", unexpected_issue)
        detail = response_json(await api.post(path, json={"boarding_recovery_only": True}), 409)["detail"]
        assert detail["code"] == "boarding_reconfirm_required"
        row = await stored(db, rid)
        assert not row.get("provider_envelope_id") and row["docusign_send"]["uncertain"] == [original]
        assert len(ds.created) == 1
        assert detail["message"].strip().rstrip(".").lower() == "no recoverable envelope was found"
        [refreshed] = response_json(await api.get(REQUESTS))["requests"]
        assert refreshed["id"] == rid and refreshed["boarding_offer"]["recovery"] is True
        assert refreshed["boarding_offer"]["fresh_offer"] is None

    ordinary_boarding(scenario, terms=True)


@pytest.mark.parametrize("gated", [True, False], ids=["gated", "legacy"])
def test_dated_recipient_attention_preserves_viewed_progress(ordinary_boarding, monkeypatch, gated):
    async def scenario(db, api, template_id, _version, _provider, _store):
        rid = await create_request(api, template_id, TERM)
        response_json(await send(api, rid))
        eid = (await stored(db, rid))["provider_envelope_id"]
        if not gated:
            monkeypatch.setenv("COMMS_FEATURES", "docusign_send,boarding_agreement_terms")

        viewed_at = "2025-10-01T13:00:00Z"
        viewed = await status_callback(api, eid, "delivered", viewed_at)
        assert viewed["status"] == "viewed"
        before = await stored(db, rid)
        assert before["provider_status_changed_at"] == viewed_at
        assert not before.get("provider_attention")

        attention_at = "2025-10-01T14:00:00Z"
        monkeypatch.setattr("routes.document_signatures._now_iso", lambda: attention_at)
        attention = await status_callback(api, eid, "recipient-authenticationfailed", attention_at, event_only=True,
                                          event_name="recipient-authenticationfailed")
        assert (attention["status"], attention["outcome"]) == ("viewed", "unknown_provider_status")

        async def assert_viewed_with_attention():
            saved = await stored(db, rid)
            assert saved["status"] == saved["local_status"] == "viewed"
            for key in ("provider_status_changed_at", "provider_event_at", "webhook_last_applied"):
                assert saved[key] == before[key]
            assert saved["docusign_send"]["status_order_at"] == before["docusign_send"]["status_order_at"]
            assert saved["provider_attention"] is True and saved["provider_attention_at"] == attention_at
            [listed] = response_json(await api.get(REQUESTS))["requests"]
            assert listed["id"] == rid and listed["status"] == "viewed" and listed["provider_attention"] is True

        await assert_viewed_with_attention()
        repeated = await status_callback(api, eid, "delivered", viewed_at)
        assert (repeated["status"], repeated["outcome"]) == ("viewed", "duplicate")
        await assert_viewed_with_attention()

    ordinary_boarding(scenario, terms=True)
