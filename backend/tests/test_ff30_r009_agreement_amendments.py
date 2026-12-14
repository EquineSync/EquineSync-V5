"""FF-30-R009 PR A (COMMS_FEATURES=agreement_amendments): a signed agreement is changed only through an amendment.

Barn management proposes a newer stored text of the same agreement, with the date it would take effect and a plain
statement of what changes. The signer approves or declines it against the exact terms they were shown (QR-103,
core/agreement_lifecycle.py): a pending or declined proposal never touches the signed agreement. An approval makes a
new draft request for signature, linked to the one it amends; nothing is sent until staff send it. Billing never reads
an amendment.

Real Mongo; DocuSign HTTP is faked (see test_docusign_sending.py)."""
import asyncio
import uuid
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from core import agreement_texts as texts
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from core.mongo import mongo_client_kwargs
from test_docusign_sending import AGREEMENT, BARN, MANAGER, ds, request_row, user  # noqa: F401

ON = "docusign_send,agreement_amendments"
NEWER = "Boarding agreement\n1. Board is due on the 5th.\n2. Turnout as posted.\n"
EFFECTS = "Board moves from the 1st to the 5th of each month. Nothing else changes."
LATER = (date.today() + timedelta(days=10)).isoformat()


@pytest.fixture
def amend(mongo_url, _require_mongo, ds, monkeypatch):  # noqa: F811
    """Runs ``scenario(db, as_)`` with req-1 sent to the adult "owner" and signed, and version 2 of its text stored.
    ``as_(uid)`` is an HTTP client acting as that person, over the sending, documents and amendment routes."""
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setenv("COMMS_FEATURES", ON)

    def run(scenario, *, signed=True):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_amendments_test_" + uuid.uuid4().hex]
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
                await db.users.insert_many([dict(MANAGER, account_status="active"), user("owner"), user("other"),
                                            user("groom", role="groom")])
                await db.document_templates.insert_one({"id": "tpl-1", "barn_id": BARN, "version": 1, "status": "active",
                                                        "document_type": "boarding_facility_services_agreement",
                                                        "display_name": "Boarding agreement", "provider_template_id": None})
                template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
                await texts.add_version(db, template=template, text=AGREEMENT, created_by="mgr", expected_latest_version=0)
                await db[REQUESTS].insert_one(request_row())
                sent = await (await as_("mgr")).post("/api/document-signatures/requests/req-1/docusign-send", json={})
                assert sent.status_code == 200, sent.text
                if signed:
                    await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"status": "completed", "local_status": "completed"}})
                await texts.add_version(db, template=template, text=NEWER, created_by="mgr", expected_latest_version=1)
                await scenario(db, as_)
            finally:
                for api in clients:
                    await api.aclose()
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def newer(db):
    return await db[texts.COLLECTION].find_one({"template_id": "tpl-1", "version": 2}, {"_id": 0})


async def propose(as_, db, who="mgr", **over):
    v2 = await newer(db)
    body = {"text_version_id": v2["id"], "text_sha256": v2["sha256"], "effective_from": LATER, "effects": EFFECTS, **over}
    return await (await as_(who)).post("/api/document-signatures/requests/req-1/amendments", json=body)


SIGNER = "/api/owner-portal/documents/req-1/amendment"


def test_a_proposal_shows_the_signer_both_texts_and_never_touches_the_signed_agreement(amend):
    async def scenario(db, as_):
        signed = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        r = await propose(as_, db)
        assert r.status_code == 200, r.text
        assert r.json()["pending"]["number"] == 2 and r.json()["pending"]["effective_from"] == LATER
        shown = await (await as_("owner")).get(SIGNER)
        assert shown.status_code == 200, shown.text
        body = shown.json()
        assert body["before"]["text"] == AGREEMENT and body["before"]["version"] == 1
        assert body["after"]["text"] == NEWER and body["after"]["version"] == 2
        assert body["effects"] == EFFECTS and body["effective_from"] == LATER and body["terms_hash"]
        assert {"removed": "1. Board is due on the 1st.", "added": "1. Board is due on the 5th."} in body["changed_lines"]
        # A pending proposal never overwrites the signed agreement (QR-103).
        assert await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0}) == signed
        assert await db[REQUESTS].count_documents({}) == 1
    amend(scenario)


def test_approval_makes_a_new_draft_for_signature_linked_to_the_agreement_it_amends(amend, ds):  # noqa: F811
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        owner = await as_("owner")
        shown = (await owner.get(SIGNER)).json()
        r = await owner.post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": shown["terms_hash"]})
        assert r.status_code == 200, r.text
        new = await db[REQUESTS].find_one({"amends_request_id": "req-1"}, {"_id": 0})
        assert new and new["id"] == r.json()["new_request_id"]
        assert new["status"] == new["local_status"] == "draft" and new["provider_envelope_id"] is None
        assert (new["template_id"], new["subject_user_id"], new["barn_id"]) == ("tpl-1", "owner", BARN)
        assert new["amendment"] == {"agreement_id": r.json()["agreement_id"], "number": 2, "text_version": 2,
                                    "text_version_id": (await newer(db))["id"], "effective_from": LATER}
        signed = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert signed["local_status"] == "completed" and "amends_request_id" not in signed
        # Nothing was sent: staff send the new request as any other.
        assert len(ds.created) == 1 and new.get("docusign_send") is None
        # Decided once.
        again = await owner.post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": shown["terms_hash"]})
        assert again.status_code == 409 and await db[REQUESTS].count_documents({"amends_request_id": "req-1"}) == 1
    amend(scenario)


def test_a_decline_or_a_withdrawal_leaves_the_signed_agreement_as_it_stands(amend):
    async def scenario(db, as_):
        owner = await as_("owner")
        assert (await propose(as_, db)).status_code == 200
        shown = (await owner.get(SIGNER)).json()
        assert (await owner.post(f"{SIGNER}/2/decision", json={"accept": False, "terms_hash": shown["terms_hash"]})).status_code == 200
        assert (await owner.get(SIGNER)).status_code == 404   # nothing waits for them now
        assert (await propose(as_, db)).status_code == 200    # a declined proposal doesn't block another
        withdrawn = await (await as_("mgr")).post("/api/document-signatures/requests/req-1/amendments/3/withdraw")
        assert withdrawn.status_code == 200, withdrawn.text
        assert await db[REQUESTS].count_documents({}) == 1
        record = (await (await as_("mgr")).get("/api/document-signatures/requests/req-1/amendments")).json()
        assert [v["status"] for v in record["versions"]] == ["accepted", "declined", "withdrawn"]
    amend(scenario)


def test_the_signer_decides_against_the_exact_terms_they_were_shown(amend):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        r = await (await as_("owner")).post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": "0" * 64})
        assert r.status_code == 409 and await db[REQUESTS].count_documents({}) == 1
    amend(scenario)


def test_only_barn_management_proposes_and_only_the_signer_decides(amend):
    async def scenario(db, as_):
        assert (await propose(as_, db, who="groom")).status_code == 403
        assert (await propose(as_, db, who="owner")).status_code == 403
        assert (await propose(as_, db)).status_code == 200
        shown = (await (await as_("owner")).get(SIGNER)).json()
        assert (await (await as_("other")).get(SIGNER)).status_code == 404
        decide = {"accept": True, "terms_hash": shown["terms_hash"]}
        assert (await (await as_("other")).post(f"{SIGNER}/2/decision", json=decide)).status_code == 404
        assert (await (await as_("mgr")).post(f"{SIGNER}/2/decision", json=decide)).status_code in (403, 404)
        assert await db[REQUESTS].count_documents({}) == 1
    amend(scenario)


@pytest.mark.parametrize("change, why", [
    ({"effects": "  "}, 422),                 # what changes must be said
    ({"effects": "x" * 2001}, 422),
    ({"effective_from": (date.today() - timedelta(days=1)).isoformat()}, 422),
    ({"text_sha256": "0" * 64}, 409),         # not the text reviewed
    ({"text_version_id": "nope"}, 404),
])
def test_a_proposal_names_a_stored_newer_text_a_date_to_come_and_what_changes(amend, change, why):
    async def scenario(db, as_):
        r = await propose(as_, db, **change)
        assert r.status_code == why, r.text
        assert await db["agreement_amendments"].count_documents({"versions.1": {"$exists": True}}) == 0
    amend(scenario)


def test_the_text_signed_cannot_be_proposed_as_its_own_change(amend):
    async def scenario(db, as_):
        v1 = await db[texts.COLLECTION].find_one({"template_id": "tpl-1", "version": 1}, {"_id": 0})
        r = await propose(as_, db, text_version_id=v1["id"], text_sha256=v1["sha256"])
        assert r.status_code == 409, r.text
        # Still refused when the text signed is also the newest stored (no newer text yet).
        await db[texts.COLLECTION].delete_one({"template_id": "tpl-1", "version": 2})
        r = await (await as_("mgr")).post("/api/document-signatures/requests/req-1/amendments", json={
            "text_version_id": v1["id"], "text_sha256": v1["sha256"], "effective_from": LATER, "effects": EFFECTS})
        assert r.status_code == 409 and "signed on version 1" in r.text, r.text
    amend(scenario)


def test_one_proposal_waits_at_a_time_and_an_amended_agreement_is_amended_through_its_newest(amend):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        assert (await propose(as_, db)).status_code == 409
        owner = await as_("owner")
        shown = (await owner.get(SIGNER)).json()
        assert (await owner.post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": shown["terms_hash"]})).status_code == 200
        again = await propose(as_, db)
        assert again.status_code == 409 and "waiting to be signed" in again.text
    amend(scenario)


def test_only_a_signed_agreement_can_be_amended(amend):
    async def scenario(db, as_):
        r = await propose(as_, db)
        assert r.status_code == 409 and "signed" in r.text
    amend(scenario, signed=False)


def test_switched_off_every_amendment_route_answers_404(amend, monkeypatch):
    async def scenario(db, as_):
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        mgr, owner = await as_("mgr"), await as_("owner")
        assert (await propose(as_, db)).status_code == 404
        assert (await mgr.get("/api/document-signatures/requests/req-1/amendments")).status_code == 404
        assert (await mgr.post("/api/document-signatures/requests/req-1/amendments/2/withdraw")).status_code == 404
        assert (await owner.get(SIGNER)).status_code == 404
        assert (await owner.post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": "x"})).status_code == 404
        assert await db["agreement_amendments"].count_documents({}) == 0
    amend(scenario)


def test_no_billing_invoice_or_finance_code_reads_an_amendment():
    """Only the governing, signed agreement may ever reach billing (QR-103): no billing, invoice, payment or finance
    module names the amendments collection or module."""
    root = Path(__file__).resolve().parents[1]
    words = ("billing", "invoice", "payment", "payout", "finance", "financial", "charge", "dunning", "subscription")
    readers = [p for d in ("core", "routes") for p in (root / d).rglob("*.py")
               if any(w in p.name.lower() for w in words)]
    assert len(readers) > 10   # the scan reaches the billing code at all
    for path in readers:
        source = path.read_text(encoding="utf-8")
        assert "agreement_amendments" not in source, path


def test_staff_send_the_approved_draft_as_any_other_and_it_carries_the_text_approved(amend, ds):  # noqa: F811
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        owner = await as_("owner")
        shown = (await owner.get(SIGNER)).json()
        new_id = (await owner.post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": shown["terms_hash"]})).json()["new_request_id"]
        v2 = await newer(db)
        sent = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                             json={"agreement_text_version_id": v2["id"], "agreement_text_sha256": v2["sha256"]})
        assert sent.status_code == 200, sent.text
        assert len(ds.created) == 2
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["docusign_send"]["sent"]["text"]["version"] == 2
    amend(scenario)


def test_a_minors_agreement_is_not_amended_here(amend):
    async def scenario(db, as_):
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"minor_status": "minor"}})
        r = await propose(as_, db)
        assert r.status_code == 422 and "minor" in r.text
        assert await db["agreement_amendments"].count_documents({}) == 0
    amend(scenario)


def test_only_the_signer_asked_decides_even_if_the_request_names_someone_else_later(amend):
    # Who decides is fixed when the amendment starts: the signer of the agreement. A request whose subject changes
    # afterwards gives its new subject nothing to read or decide.
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        shown = (await (await as_("owner")).get(SIGNER)).json()
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"subject_user_id": "other"}})
        other = await as_("other")
        assert (await other.get(SIGNER)).status_code == 404
        r = await other.post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": shown["terms_hash"]})
        assert r.status_code == 404, r.text
        assert await db[REQUESTS].count_documents({}) == 1
    amend(scenario)


# --- after CodeRabbit's review of #1998 ---------------------------------------------------------------------------

async def approve(as_):
    owner = await as_("owner")
    shown = (await owner.get(SIGNER)).json()
    r = await owner.post(f"{SIGNER}/{shown['number']}/decision", json={"accept": True, "terms_hash": shown["terms_hash"]})
    assert r.status_code == 200, r.text
    return r.json()["new_request_id"]


@pytest.mark.parametrize("lapsed", ["voided", "declined", "expired"])
def test_an_approved_amendment_that_lapses_unsigned_leaves_the_signed_agreement_open_to_another(amend, lapsed):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        first = await approve(as_)
        # While its draft waits to be signed, nothing else is proposed on the agreement it amends.
        waiting = await propose(as_, db)
        assert waiting.status_code == 409 and "waiting to be signed" in waiting.text
        await db[REQUESTS].update_one({"id": first}, {"$set": {"status": lapsed, "local_status": lapsed}})
        again = await propose(as_, db)
        assert again.status_code == 200, again.text
        # The lapsed approval is marked so, and the signer compares with what they signed, not with it.
        record = (await (await as_("mgr")).get("/api/document-signatures/requests/req-1/amendments")).json()
        assert [v["status"] for v in record["versions"]] == ["accepted", "lapsed", "proposed"]
        assert (await (await as_("owner")).get(SIGNER)).json()["before"]["version"] == 1
        # Once an amendment is signed, the agreement is amended through it.
        second = await approve(as_)
        await db[REQUESTS].update_one({"id": second}, {"$set": {"status": "completed", "local_status": "completed"}})
        signed = await propose(as_, db)
        assert signed.status_code == 409 and "newest signed" in signed.text
    amend(scenario)


def test_an_approval_whose_draft_could_not_be_written_gets_it_on_the_next_read_once(amend, monkeypatch):
    from pymongo.errors import PyMongoError
    from core import agreement_amendments as amendments

    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        real, failed = amendments._put_draft, []

        async def fails_once(*args, **kwargs):
            if not failed:
                failed.append(1)
                raise PyMongoError("write lost")
            return await real(*args, **kwargs)
        monkeypatch.setattr(amendments, "_put_draft", fails_once)
        new_id = await approve(as_)
        assert new_id and await db[REQUESTS].count_documents({"amends_request_id": "req-1"}) == 0
        for _ in range(2):   # the next read writes it, once
            assert (await (await as_("mgr")).get("/api/document-signatures/requests/req-1/amendments")).status_code == 200
            assert [r["id"] for r in await db[REQUESTS].find({"amends_request_id": "req-1"}).to_list(None)] == [new_id]
    amend(scenario)


def test_the_changed_lines_are_bounded_and_both_texts_are_always_shown():
    from core.agreement_amendments import changed_lines
    assert changed_lines("a\nb\n", "a\nc\n") == [{"removed": "b", "added": "c"}]
    before, after = "A\n" * 6000 + "old\n", "A\n" * 6000 + "new\n"
    assert changed_lines(before, after) is None   # too large to compare line by line: the texts are shown whole


def test_the_draft_is_sent_only_on_the_text_approved(amend, ds):  # noqa: F811
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        v3 = await texts.add_version(db, template=template, text=NEWER + "3. Farrier every six weeks.\n",
                                     created_by="mgr", expected_latest_version=2)
        mgr = await as_("mgr")
        for body in ({}, {"agreement_text_version_id": v3["id"], "agreement_text_sha256": v3["sha256"]}):
            r = await mgr.post(f"/api/document-signatures/requests/{new_id}/docusign-send", json=body)
            assert r.status_code == 409 and r.json()["detail"]["code"] == "amendment_text_changed", r.text
        assert len(ds.created) == 1
    amend(scenario)


def test_a_proposal_is_answered_and_audited_as_committed_whatever_happens_to_it_next(amend, monkeypatch):
    from core import agreement_lifecycle as al

    async def scenario(db, as_):
        owner = await as_("owner")
        assert (await propose(as_, db)).status_code == 200
        shown = (await owner.get(SIGNER)).json()
        assert (await owner.post(f"{SIGNER}/2/decision", json={"accept": False, "terms_hash": shown["terms_hash"]})).status_code == 200
        real = al.save

        async def withdrawn_before_reread(db_, collection, before, after):
            saved = await real(db_, collection, before, after)
            for v in saved["versions"]:   # as if the barn withdrew it between the save and its re-read
                if v["status"] == al.PROPOSED:
                    v["status"] = al.WITHDRAWN
            return saved
        monkeypatch.setattr(al, "save", withdrawn_before_reread)
        r = await propose(as_, db)
        assert r.status_code == 200, r.text
        assert r.json()["proposed"]["number"] == 3 and r.json()["proposed"]["effective_from"] == LATER
        assert await db.audit_log.count_documents({"action": "agreement_amendment.proposed"}) == 2
    amend(scenario)


def test_switched_off_the_routes_answer_404_before_the_facility_gate():
    source = (Path(__file__).resolve().parents[1] / "server.py").read_text(encoding="utf-8")
    assert ("build_agreement_amendments_router(db=db, get_current_user=get_current_user),\n"
            "    dependencies=[_Depends(amendments_on), *PRODUCT_FACILITY_DEPS],") in source


def test_a_draft_is_written_once_even_by_reads_that_race(amend):
    # Two reads reconciling a missing draft at once both find it missing; only one draft may come of it. A unique index
    # on amendment drafts (barn, id) makes the second write a duplicate, which is taken as done.
    from pymongo.errors import DuplicateKeyError
    from core import agreement_amendments as amendments

    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        with pytest.raises(DuplicateKeyError):
            await db[REQUESTS].insert_one(dict(draft))
        await db[REQUESTS].delete_one({"id": new_id})
        signed = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        record = await amendments.record_for(db, signed)
        await asyncio.gather(*(amendments.ensure_drafts(db, signed, record) for _ in range(5)))
        assert await db[REQUESTS].count_documents({"id": new_id}) == 1
    amend(scenario)


def test_staff_void_an_unsent_approved_draft_and_the_agreement_is_open_again(amend, ds):  # noqa: F811
    # An approved amendment's draft that can't be sent (its template's text moved on) would hold the agreement for
    # good: staff void it while it is unsent, the approval lapses, and the signed agreement stands, open to another.
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=NEWER + "3. Farrier every six weeks.\n", created_by="mgr",
                                expected_latest_version=2)
        mgr = await as_("mgr")
        assert (await mgr.post(f"/api/document-signatures/requests/{new_id}/docusign-send", json={})).status_code == 409
        assert (await (await as_("owner")).post("/api/document-signatures/requests/req-1/amendments/2/void-draft")).status_code == 403
        r = await mgr.post("/api/document-signatures/requests/req-1/amendments/2/void-draft")
        assert r.status_code == 200, r.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["status"] == draft["local_status"] == "voided" and draft["voided_by_user_id"] == "mgr"
        assert [v["status"] for v in r.json()["versions"]] == ["accepted", "lapsed"]
        assert (await propose(as_, db)).status_code == 409   # v2 isn't the newest text any more
        v3 = await db[texts.COLLECTION].find_one({"template_id": "tpl-1", "version": 3}, {"_id": 0})
        assert (await propose(as_, db, text_version_id=v3["id"], text_sha256=v3["sha256"])).status_code == 200
        # Only an unsent draft is voided here; nothing was sent for it.
        assert len(ds.created) == 1
        again = await mgr.post("/api/document-signatures/requests/req-1/amendments/2/void-draft")
        assert again.status_code == 409
    amend(scenario)


def test_a_sent_draft_is_not_voided_here(amend):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "sent", "local_status": "sent",
                                                                "provider_envelope_id": "env-x"}})
        r = await (await as_("mgr")).post("/api/document-signatures/requests/req-1/amendments/2/void-draft")
        assert r.status_code == 409 and "sent" in r.text
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "sent"
    amend(scenario)


def test_a_proposal_names_the_newest_stored_text_which_is_what_send_takes(amend):
    async def scenario(db, as_):
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=NEWER + "3. Farrier every six weeks.\n", created_by="mgr",
                                expected_latest_version=2)
        r = await propose(as_, db)   # version 2: newer than the text signed, but not the newest
        assert r.status_code == 409 and "version 3" in r.text
        assert await db["agreement_amendments"].count_documents({}) == 0
    amend(scenario)


def test_a_voided_draft_is_never_sent(amend, ds):  # noqa: F811
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        mgr = await as_("mgr")
        assert (await mgr.post("/api/document-signatures/requests/req-1/amendments/2/void-draft")).status_code == 200
        v2 = await newer(db)
        for body in ({}, {"agreement_text_version_id": v2["id"], "agreement_text_sha256": v2["sha256"]}):
            r = await mgr.post(f"/api/document-signatures/requests/{new_id}/docusign-send", json=body)
            assert r.status_code == 409 and r.json()["detail"]["code"] == "request_voided", r.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "voided" and draft["provider_envelope_id"] is None and len(ds.created) == 1
    amend(scenario)


def test_a_draft_whose_send_may_have_reached_docusign_is_not_voided_here(amend):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        # As a send claim leaves it while its envelope may be being created: still a draft, no envelope id yet.
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {
            "docusign_send.state": "claimed", "docusign_send.attempt_id": "a1", "docusign_send.uncertain": [
                {"attempt_id": "a1", "claimed_at": "2026-12-14T19:00:00+00:00", "contents": {}}]}})
        r = await (await as_("mgr")).post("/api/document-signatures/requests/req-1/amendments/2/void-draft")
        assert r.status_code == 409, r.text
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "draft"
    amend(scenario)


def test_the_staff_read_shows_an_approval_lapsed_once_its_sent_draft_ends_unsigned(amend):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "declined", "local_status": "declined",
                                                                "provider_envelope_id": "env-x"}})
        for _ in range(2):
            record = (await (await as_("mgr")).get("/api/document-signatures/requests/req-1/amendments")).json()
            assert [v["status"] for v in record["versions"]] == ["accepted", "lapsed"]
    amend(scenario)
