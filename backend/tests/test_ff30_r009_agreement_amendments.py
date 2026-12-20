"""FF-30-R009 PR A (COMMS_FEATURES=agreement_amendments): a signed agreement is changed only through an amendment.

Barn management proposes a newer stored text of the same agreement, with the date it would take effect and a plain
statement of what changes. The signer approves or declines it against the exact terms they were shown (QR-103,
core/agreement_lifecycle.py): a pending or declined proposal never touches the signed agreement. An approval makes a
new draft request for signature, linked to the one it amends; nothing is sent until staff send it. Billing never reads
an amendment.

Real Mongo; DocuSign HTTP is faked (see test_docusign_sending.py)."""
import asyncio
import uuid
from datetime import date, datetime, timedelta, timezone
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


def today_utc() -> date:
    """The day amendment dates are read against: the UTC day (core/agreement_lifecycle._today), not this machine's.
    Worked out here rather than through core's helper, so a change to the server's day fails these tests."""
    return datetime.now(timezone.utc).date()


# Read once at import: it only has to be a day still to come, which it stays if the run crosses a UTC midnight.
LATER = (today_utc() + timedelta(days=10)).isoformat()


def years_ago(years: int) -> str:
    """Today's date that many years back; 28 Feb when today is 29 Feb and that year has none."""
    today = today_utc()
    try:
        return today.replace(year=today.year - years).isoformat()
    except ValueError:
        return today.replace(year=today.year - years, day=28).isoformat()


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
        signed = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        from core.agreement_amendments import _utc_day
        assert new["amendment"] == {"agreement_id": r.json()["agreement_id"], "number": 2, "text_version": 2,
                                    "text_version_id": (await newer(db))["id"], "effective_from": LATER,
                                    "original_request_id": "req-1", "effects": EFFECTS,
                                    # who approved it (CodeRabbit on #2095): send reads it, never the copied roles
                                    "decided_by": "signer",
                                    "amends": {"request_id": "req-1", "display_name": "Boarding agreement",
                                               "text_version": 1,
                                               "signed_on": _utc_day(signed.get("provider_event_at")
                                                                     or signed.get("provider_status_changed_at") or "")}}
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
    ({"effective_from": (today_utc() - timedelta(days=1)).isoformat()}, 422),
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


@pytest.mark.parametrize("features", ["docusign_send", "agreement_amendments"])
def test_switched_off_every_amendment_route_answers_404(amend, monkeypatch, features):
    # An amendment takes effect only through a signed request, so its routes need signature sending on too (lead,
    # #1701 comment 7708779271).
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        before = await db["agreement_amendments"].find_one({}, {"_id": 0})
        monkeypatch.setenv("COMMS_FEATURES", features)
        mgr, owner = await as_("mgr"), await as_("owner")
        assert (await propose(as_, db)).status_code == 404
        assert (await mgr.get("/api/document-signatures/requests/req-1/amendments")).status_code == 404
        assert (await mgr.post("/api/document-signatures/requests/req-1/amendments/2/withdraw")).status_code == 404
        assert (await mgr.post("/api/document-signatures/requests/req-1/amendments/2/void-draft")).status_code == 404
        assert (await owner.get(SIGNER)).status_code == 404
        assert (await owner.post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": "x"})).status_code == 404
        assert await db["agreement_amendments"].find_one({}, {"_id": 0}) == before
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "draft"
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


def test_a_minors_agreement_with_no_guardian_signature_counted_is_not_amended(amend):
    # C2b: a minor's agreement is amended through its guardians, once a guardian's signature counted on it
    # (test_ff30_r009_minor_amendments.py). One marked a minor's with none counted is refused, and nothing is written.
    async def scenario(db, as_):
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"minor_status": "minor"}})
        r = await propose(as_, db)
        assert r.status_code == 409 and "hasn't been counted" in r.text, r.text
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
    # on amendment drafts (barn, id) lets only one insert; MongoDB retries the other upsert as an update, which finds
    # the draft and changes nothing.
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


# --- the lead's scope ruling (#1701 comment 7708779271) -------------------------------------------------------------

def test_proposers_are_checked_with_the_roles_send_checks():
    # One list for proposing and sending, so the two can't drift apart.
    from routes import agreement_amendments, docusign_sending
    assert agreement_amendments.DOCUMENT_MANAGER_ROLES is docusign_sending.DOCUMENT_MANAGER_ROLES


def test_a_signer_who_now_needs_a_guardian_is_refused_when_they_decide(amend):
    # Re-checked at decide time, not only at propose time: an account whose age now reads as a minor's can't approve
    # an adult's amendment; staff send a fresh agreement instead.
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        owner = await as_("owner")
        shown = (await owner.get(SIGNER)).json()
        fifteen = years_ago(15)
        await db.users.update_one({"id": "owner"}, {"$set": {"birthdate": fifteen}})
        for accept in (True, False):
            r = await owner.post(f"{SIGNER}/2/decision", json={"accept": accept, "terms_hash": shown["terms_hash"]})
            assert r.status_code == 409 and "fresh agreement" in r.text, r.text
        assert await db[REQUESTS].count_documents({}) == 1
        record = (await (await as_("mgr")).get("/api/document-signatures/requests/req-1/amendments")).json()
        assert [v["status"] for v in record["versions"]] == ["accepted", "proposed"]
    amend(scenario)


def test_a_proposal_is_refused_once_the_signer_reads_as_a_minor(amend):
    async def scenario(db, as_):
        fifteen = years_ago(15)
        await db.users.update_one({"id": "owner"}, {"$set": {"birthdate": fifteen}})
        r = await propose(as_, db)
        assert r.status_code == 422 and "minor" in r.text, r.text
        assert await db["agreement_amendments"].count_documents({}) == 0
    amend(scenario)


def test_a_decision_on_a_request_no_longer_the_newest_signed_is_refused_as_stale(amend):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        owner = await as_("owner")
        shown = (await owner.get(SIGNER)).json()
        # The chain moved on: a signed request amends this one.
        await db[REQUESTS].insert_one({**request_row(), "id": "req-2", "status": "completed",
                                       "local_status": "completed", "amends_request_id": "req-1"})
        r = await owner.post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": shown["terms_hash"]})
        assert r.status_code == 409 and "stale" in r.text, r.text
        assert await db[REQUESTS].count_documents({"amends_request_id": "req-1"}) == 1
        r = await owner.post(f"{SIGNER}/2/decision", json={"accept": False, "terms_hash": shown["terms_hash"]})
        assert r.status_code == 409 and "stale" in r.text, r.text
        withdrawn = await (await as_("mgr")).post("/api/document-signatures/requests/req-1/amendments/2/withdraw")
        assert withdrawn.status_code == 200, withdrawn.text
        again = await propose(as_, db)
        assert again.status_code == 409 and "stale" in again.text, again.text
    amend(scenario)


def test_an_amendment_chain_is_amended_through_its_newest_signed_request_and_names_the_original(amend, ds):  # noqa: F811
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        second = await approve(as_)
        mgr = await as_("mgr")
        v2 = await newer(db)
        sent = await mgr.post(f"/api/document-signatures/requests/{second}/docusign-send",
                              json={"agreement_text_version_id": v2["id"], "agreement_text_sha256": v2["sha256"]})
        assert sent.status_code == 200, sent.text
        await db[REQUESTS].update_one({"id": second}, {"$set": {"status": "completed", "local_status": "completed"}})
        refused = await propose(as_, db)
        assert refused.status_code == 409 and "stale" in refused.text, refused.text
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        v3 = await texts.add_version(db, template=template, text=NEWER + "3. Farrier every six weeks.\n",
                                     created_by="mgr", expected_latest_version=2)
        r = await mgr.post(f"/api/document-signatures/requests/{second}/amendments", json={
            "text_version_id": v3["id"], "text_sha256": v3["sha256"], "effective_from": LATER, "effects": EFFECTS})
        assert r.status_code == 200, r.text
        owner = await as_("owner")
        shown = (await owner.get(f"/api/owner-portal/documents/{second}/amendment")).json()
        assert (shown["before"]["version"], shown["after"]["version"]) == (2, 3)
        third = (await owner.post(f"/api/owner-portal/documents/{second}/amendment/2/decision",
                                  json={"accept": True, "terms_hash": shown["terms_hash"]})).json()["new_request_id"]
        drafts = {d["id"]: d for d in await db[REQUESTS].find({"amends_request_id": {"$exists": True}}).to_list(None)}
        assert drafts[second]["amends_request_id"] == "req-1" and drafts[third]["amends_request_id"] == second
        assert drafts[second]["amendment"]["original_request_id"] == drafts[third]["amendment"]["original_request_id"] == "req-1"
    amend(scenario)


@pytest.mark.parametrize("starts_in, signed_in, at, actual_in", [
    pytest.param(10, 0, "T09:30:00+00:00", 10, id="date-after-signature"),
    pytest.param(0, 3, "T09:30:00+00:00", 3, id="signature-after-date"),
    pytest.param(0, 2, "T23:30:00-05:00", 3, id="signature-west-of-utc"),   # the 2nd day there, the 3rd in UTC
])
def test_both_dates_are_kept_and_the_actual_one_is_the_later_of_the_date_and_the_signature(
        amend, starts_in, signed_in, at, actual_in):
    async def scenario(db, as_):
        day = lambda n: (today_utc() + timedelta(days=n)).isoformat()  # noqa: E731
        assert (await propose(as_, db, effective_from=day(starts_in))).status_code == 200
        shown = (await (await as_("owner")).get(SIGNER)).json()
        assert shown["effective_from"] == day(starts_in) and shown["effective_from_actual"] is None
        new_id = await approve(as_)
        mgr = await as_("mgr")
        rows = (await mgr.get("/api/document-signatures/requests/req-1/amendments")).json()["versions"]
        assert (rows[1]["effective_from"], rows[1]["effective_from_actual"]) == (day(starts_in), None)
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {
            "status": "completed", "local_status": "completed", "provider_envelope_id": "env-x",
            "provider_status_changed_at": day(signed_in) + at}})
        for _ in range(2):   # recorded once, and every later read shows both
            rows = (await mgr.get("/api/document-signatures/requests/req-1/amendments")).json()["versions"]
            assert (rows[1]["effective_from"], rows[1]["effective_from_actual"]) == (day(starts_in), day(actual_in))
        stored = (await db["agreement_amendments"].find_one({}, {"_id": 0}))["versions"][1]
        assert stored["effective_from"] == day(starts_in) and stored["effective_from_actual"] == day(actual_in)
        assert stored["status"] == "accepted"
    amend(scenario)


def test_a_signature_with_no_recorded_time_takes_effect_from_the_day_it_is_seen_never_earlier(amend):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        # As if the date had passed while the draft waited to be signed.
        await db["agreement_amendments"].update_one({}, {"$set": {"versions.1.effective_from": "2026-01-05"}})
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "completed", "local_status": "completed"}})
        rows = (await (await as_("mgr")).get("/api/document-signatures/requests/req-1/amendments")).json()["versions"]
        assert (rows[1]["effective_from"], rows[1]["effective_from_actual"]) == ("2026-01-05", today_utc().isoformat())
    amend(scenario)


def test_the_decision_binds_to_both_versions_the_date_and_the_effects_as_stored(amend):
    from core import agreement_lifecycle as al

    async def scenario(db, as_):
        v1 = await db[texts.COLLECTION].find_one({"template_id": "tpl-1", "version": 1}, {"_id": 0})
        v2 = await newer(db)
        assert (await propose(as_, db, effects="  " + EFFECTS + "\n")).status_code == 200
        shown = (await (await as_("owner")).get(SIGNER)).json()
        record = await db["agreement_amendments"].find_one({}, {"_id": 0})
        version = record["versions"][1]
        # What is shown, stored and hashed is the same string.
        assert shown["effects"] == version["terms"]["effects"] == EFFECTS
        assert (shown["before"]["version_id"], shown["before"]["sha256"]) == (v1["id"], v1["sha256"])
        assert (shown["after"]["version_id"], shown["after"]["sha256"]) == (v2["id"], v2["sha256"])
        assert {k: version["terms"][k] for k in ("before_text_version_id", "before_text_sha256", "text_version_id",
                                                 "text_sha256")} == {
            "before_text_version_id": v1["id"], "before_text_sha256": v1["sha256"],
            "text_version_id": v2["id"], "text_sha256": v2["sha256"]}
        assert shown["terms_hash"] == version["terms_hash"] == al.terms_hash(version, record["id"])
        # Changing any one of them after it was shown breaks the decision.
        for field, value in (("terms.before_text_sha256", "0" * 64), ("terms.effects", "Nothing changes."),
                             ("effective_from", (today_utc() + timedelta(days=11)).isoformat())):
            await db["agreement_amendments"].update_one({}, {"$set": {f"versions.1.{field}": value}})
            if field == "terms.before_text_sha256":   # nor is a text read whose hash isn't the one recorded
                assert (await (await as_("owner")).get(SIGNER)).status_code == 409
            r = await (await as_("owner")).post(f"{SIGNER}/2/decision",
                                                json={"accept": True, "terms_hash": shown["terms_hash"]})
            assert r.status_code == 409, (field, r.text)
            await db["agreement_amendments"].replace_one({}, record)
        assert await db[REQUESTS].count_documents({}) == 1
    amend(scenario)


def test_a_pending_declined_or_approved_unsigned_amendment_changes_no_invoice(amend):
    words = ("billing", "invoice", "payment", "payout", "finance", "charge", "dunning", "subscription", "ledger")

    async def money(db):
        names = sorted(n for n in await db.list_collection_names() if any(w in n.lower() for w in words))
        return {n: await db[n].find({}, {"_id": 0}).sort("id", 1).to_list(None) for n in names}

    async def scenario(db, as_):
        await db.invoices.insert_one({"id": "inv-1", "barn_id": BARN, "owner_id": "owner", "status": "open",
                                      "total_cents": 85000, "lines": [{"description": "Board", "amount_cents": 85000}]})
        await db.subscriptions.insert_one({"id": "sub-1", "barn_id": BARN, "user_id": "owner", "status": "active",
                                           "amount_cents": 85000})
        await db.payments.insert_one({"id": "pay-1", "barn_id": BARN, "user_id": "owner", "amount_cents": 85000})
        before = await money(db)
        owner = await as_("owner")
        assert (await propose(as_, db)).status_code == 200                       # pending
        assert await money(db) == before
        shown = (await owner.get(SIGNER)).json()
        assert (await owner.post(f"{SIGNER}/2/decision", json={"accept": False, "terms_hash": shown["terms_hash"]})).status_code == 200
        assert await money(db) == before                                         # declined
        assert (await propose(as_, db)).status_code == 200
        await approve(as_)
        assert (await (await as_("mgr")).get("/api/document-signatures/requests/req-1/amendments")).status_code == 200
        assert await money(db) == before                                         # approved, not signed
    amend(scenario)


def test_a_send_and_a_void_of_the_same_draft_never_both_succeed(amend, ds):  # noqa: F811
    # The send claim records an attempt that may post in the same write that claims the draft, and refuses a voided
    # draft; the void needs no such attempt on record. Run at once, exactly one of them succeeds.
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        mgr, v2 = await as_("mgr"), await newer(db)
        sent, voided = await asyncio.gather(
            mgr.post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                     json={"agreement_text_version_id": v2["id"], "agreement_text_sha256": v2["sha256"]}),
            mgr.post("/api/document-signatures/requests/req-1/amendments/2/void-draft"))
        assert sorted([sent.status_code, voided.status_code]) == [200, 409], (sent.text, voided.text)
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        rows = (await mgr.get("/api/document-signatures/requests/req-1/amendments")).json()["versions"]
        if sent.status_code == 200:
            assert draft["local_status"] != "voided" and draft["provider_envelope_id"] and len(ds.created) == 2
            assert rows[1]["status"] == "accepted"
        else:
            assert draft["local_status"] == "voided" and draft["provider_envelope_id"] is None and len(ds.created) == 1
            assert rows[1]["status"] == "lapsed"
    amend(scenario)


# --- A2: the lead's pre-switch-on list (#1998 comment 7714441179) ---------------------------------------------------

def test_an_untimed_signature_after_a_timed_view_is_never_back_dated(amend):
    # The completion webhook carried no status time: provider_status_changed_at keeps the view's time and only
    # provider_event_at holds the signature's. Effective day 6, viewed day 8, signed day 22: it takes effect on day 22.
    async def scenario(db, as_):
        day = lambda n: (today_utc() + timedelta(days=n)).isoformat()  # noqa: E731
        assert (await propose(as_, db, effective_from=day(6))).status_code == 200
        new_id = await approve(as_)
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {
            "status": "completed", "local_status": "completed", "provider_envelope_id": "env-x",
            "provider_status_changed_at": day(8) + "T10:00:00+00:00", "provider_status_changed_basis": "envelope_status_changed",
            "provider_event_at": day(22) + "T15:00:00+00:00"}})
        rows = (await (await as_("mgr")).get("/api/document-signatures/requests/req-1/amendments")).json()["versions"]
        assert (rows[1]["effective_from"], rows[1]["effective_from_actual"]) == (day(6), day(22))
    amend(scenario)


def test_a_proposal_racing_the_amendments_signature_is_refused_as_stale(amend, monkeypatch):
    # The approved amendment's draft is signed while a new proposal on the agreement it amends is being made: the
    # proposal is refused once the record is settled, not saved on an agreement that is no longer the newest signed.
    from core import agreement_amendments as amendments

    async def scenario(db, as_):
        # Taking effect today, so a later proposal may follow it once it is signed (the library refuses to replace an
        # agreed change that hasn't taken effect yet).
        assert (await propose(as_, db, effective_from=today_utc().isoformat())).status_code == 200
        second = await approve(as_)
        real = amendments._settle

        async def signed_meanwhile(db_, request_, record_):
            if request_["id"] == "req-1":
                await db_[REQUESTS].update_one({"id": second}, {"$set": {"status": "completed",
                                                                         "local_status": "completed"}})
            return await real(db_, request_, record_)
        monkeypatch.setattr(amendments, "_settle", signed_meanwhile)
        r = await propose(as_, db)
        assert r.status_code == 409 and "stale" in r.text, r.text
        record = await db["agreement_amendments"].find_one({"subject_id": "req-1"}, {"_id": 0})
        assert [v["status"] for v in record["versions"]] == ["accepted", "accepted"]
        assert (await (await as_("owner")).get(SIGNER)).status_code == 404
    amend(scenario)


@pytest.mark.parametrize("outcome, status, answer", [
    ("voided", None, 200),
    ("not_voidable", "completed", 409),     # signed (or declined) there: its status arrives from DocuSign
    ("not_voidable", "voided", 200),        # an earlier void went through there, but not here
    ("unreachable", None, 502),
    ("not_voidable", "unreachable", 502),
], ids=["voided", "signed-there", "voided-there-before", "unreachable", "status-unreachable"])
def test_a_draft_in_provider_attention_is_voided_at_docusign_first(amend, monkeypatch, outcome, status, answer):
    # Its envelope exists and DocuSign may still report on it, so it is voided there before it is voided here.
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {
            "status": "provider_attention", "local_status": "provider_attention", "provider_attention": True,
            "provider_envelope_id": "env-x"}})
        asked = []

        def void(env, envelope_id, *, reason, timeout=15):
            asked.append(("void", envelope_id))
            if outcome == "unreachable":
                raise RuntimeError("docusign_void_failed")
            return outcome

        def status_of(env, envelope_id, *, timeout=15):
            asked.append(("status", envelope_id))
            if status == "unreachable":
                raise RuntimeError("docusign_envelope_lookup_failed")
            return status
        monkeypatch.setattr(envelopes, "void_envelope", void)
        monkeypatch.setattr(envelopes, "envelope_status", status_of)
        r = await (await as_("mgr")).post("/api/document-signatures/requests/req-1/amendments/2/void-draft")
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert asked == [("void", "env-x")] + ([("status", "env-x")] if status else [])
        assert r.status_code == answer, r.text
        if answer == 200:
            assert draft["local_status"] == "voided" and [v["status"] for v in r.json()["versions"]] == ["accepted", "lapsed"]
            assert await db.audit_log.count_documents({"action": "agreement_amendment.draft_voided"}) == 1
            assert (await propose(as_, db)).status_code == 200   # the chain is open again
        else:
            assert draft["local_status"] == "provider_attention"
    amend(scenario)


@pytest.mark.parametrize("envelope, answer", [("env-x", 200), ("env-y", 409)], ids=["same-envelope", "other-envelope"])
def test_a_void_confirmed_by_webhook_meanwhile_is_still_answered_as_done(amend, monkeypatch, envelope, answer):
    # DocuSign's voided webhook lands between its void and this one: the draft is voided already, for the same
    # envelope, so the void is answered as done and audited. A draft now on another envelope is not this void.
    from core import agreement_amendments as amendments

    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {
            "status": "provider_attention", "local_status": "provider_attention", "provider_envelope_id": "env-x"}})

        async def voided_and_webhook(envelope_id):
            await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "voided", "local_status": "voided",
                                                                    "provider_envelope_id": envelope}})
            return "voided"
        monkeypatch.setattr(amendments, "_void_at_docusign", voided_and_webhook)
        r = await (await as_("mgr")).post("/api/document-signatures/requests/req-1/amendments/2/void-draft")
        assert r.status_code == answer, r.text
        audited = await db.audit_log.count_documents({"action": "agreement_amendment.draft_voided"})
        if answer == 200:
            assert [v["status"] for v in r.json()["versions"]] == ["accepted", "lapsed"] and audited == 1
        else:
            assert audited == 0
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert "amendment_void_claim" not in draft   # let go
        if answer == 200:
            # This void is done: its intent is gone, and how DocuSign had it is on the draft (the follow-up to #2068).
            assert "amendment_void_intent" not in draft and draft.get("amendment_void_outcome") == "voided"
            # It is voided here, as the direct commit marks it, so no later event moves it (CodeRabbit on #2077).
            assert draft.get("voided_reason") == "amendment_draft_voided"
    amend(scenario)


def test_docusign_unreachable_is_reported_as_such_when_voiding_or_reading_an_envelope(monkeypatch):
    # void_envelope and envelope_status raise RuntimeError when DocuSign can't be asked, as their callers expect,
    # for a dropped connection or a timeout as for an error answer.
    import requests
    from requests.exceptions import ConnectionError as Dropped, Timeout as Slow
    from core import docusign_envelopes as envelopes
    monkeypatch.setattr(envelopes, "_session", lambda env: {"base": "https://demo.docusign.net/x", "auth": "Bearer t"})
    for failure in (Dropped("down"), Slow("slow")):   # requests.put and requests.get are patched: nothing is sent
        def fail(*args, **kwargs):
            raise failure
        monkeypatch.setattr(requests, "put", fail)
        monkeypatch.setattr(requests, "get", fail)
        with pytest.raises(RuntimeError):
            envelopes.void_envelope({}, "env-x", reason="r")
        with pytest.raises(RuntimeError):
            envelopes.envelope_status({}, "env-x")


def test_an_envelopes_status_is_read_from_docusign(monkeypatch):
    import requests
    from core import docusign_envelopes as envelopes
    from test_docusign_sending import _Response
    monkeypatch.setattr(envelopes, "_session", lambda env: {"base": "https://demo.docusign.net/x", "auth": "Bearer t"})
    seen = []
    monkeypatch.setattr(requests, "get", lambda url, **kw: seen.append(url) or _Response(200, {"status": "Voided"}))
    assert envelopes.envelope_status({}, "env-x") == "voided" and seen == ["https://demo.docusign.net/x/envelopes/env-x"]
    # No such envelope there (the lead's #1999 item 3): said as missing, not as a failed read.
    monkeypatch.setattr(requests, "get", lambda url, **kw: _Response(404, {"errorCode": "ENVELOPE_DOES_NOT_EXIST"}))
    assert envelopes.envelope_status({}, "env-x") == envelopes.ENVELOPE_MISSING == "missing"
    # A body that isn't an object is a failed read, never an AttributeError (CodeRabbit on #1999).
    for answer in (_Response(200, {"status": " "}), _Response(200, ValueError("not json")), _Response(200, ["voided"]),
                   _Response(500, {"errorCode": "X"})):
        monkeypatch.setattr(requests, "get", lambda url, answer=answer, **kw: answer)
        with pytest.raises(RuntimeError):
            envelopes.envelope_status({}, "env-x")


@pytest.mark.parametrize("failures, shown", [
    (["conflict"], "lapsed"), (["database"], "lapsed"),
    (["conflict", "conflict"], "accepted"),   # lapsed by the next read
], ids=["lost-race", "database-error", "lost-twice"])
def test_a_committed_void_is_answered_and_audited_even_if_its_settle_fails(amend, monkeypatch, failures, shown):
    from fastapi import HTTPException
    from pymongo.errors import PyMongoError
    from core import agreement_lifecycle as al

    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        real, left = al.save, list(failures)

        async def fails_first(*args, **kwargs):
            if left:
                kind = left.pop(0)
                if kind == "conflict":
                    raise HTTPException(409, "This agreement changed. Reload it and try again.")
                raise PyMongoError("write lost")
            return await real(*args, **kwargs)
        monkeypatch.setattr(al, "save", fails_first)
        r = await (await as_("mgr")).post("/api/document-signatures/requests/req-1/amendments/2/void-draft")
        assert r.status_code == 200, r.text
        assert not left and [v["status"] for v in r.json()["versions"]] == ["accepted", shown]
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "voided"
        assert await db.audit_log.count_documents({"action": "agreement_amendment.draft_voided"}) == 1
        rows = (await (await as_("mgr")).get("/api/document-signatures/requests/req-1/amendments")).json()["versions"]
        assert [v["status"] for v in rows] == ["accepted", "lapsed"]
    amend(scenario)


@pytest.mark.parametrize("carries", [{"boarding_term": {"start_date": "2027-01-01", "end_date": "2027-12-31"}},
                                     {"leasee_grant_id": "lease-1"}], ids=["boarding-term", "lease"])
def test_a_fixed_term_boarding_or_lease_agreement_is_not_amended_here(amend, carries):
    async def scenario(db, as_):
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": carries})
        r = await propose(as_, db)
        assert r.status_code == 422, r.text
        assert await db["agreement_amendments"].count_documents({}) == 0
    amend(scenario)


def test_the_sandbox_route_never_sends_an_amendments_draft(amend, monkeypatch):
    # It sends the provider template, never the stored text approved, and skips the send route's checks.
    import routes.document_signatures as documents
    created = []
    monkeypatch.setattr(documents, "create_docusign_sandbox_envelope",
                        lambda **kw: created.append(kw) or {"provider_envelope_id": "env-sb", "provider_status": "created"})

    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        await db.document_templates.update_one({"id": "tpl-1"}, {"$set": {"provider_template_id": "ptpl-1"}})
        r = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/sandbox-envelope")
        assert r.status_code == 422 and "amendment" in r.text, r.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert not created and draft["local_status"] == "draft" and draft["provider_envelope_id"] is None
    amend(scenario)


def test_a_signer_now_managing_the_barn_cant_open_my_documents_so_no_change_is_proposed(amend):
    # The lead's review of #2002 (7725388228): My Documents opens only for an owner, parent or rider, so a signer who
    # now manages the barn couldn't approve a change there. Refused before "another manager proposes", by anyone.
    async def scenario(db, as_):
        await db.users.update_one({"id": "owner"}, {"$set": {"role": "barn_manager"}})
        for who in ("owner", "mgr"):
            r = await propose(as_, db, who=who)
            assert r.status_code == 422 and r.json()["detail"] == SIGNER_CANT_OPEN, r.text
        assert await db["agreement_amendments"].count_documents({}) == 0
        assert await db.notifications.count_documents({}) == 0
    amend(scenario)


def test_the_signer_never_proposes_their_own_change(amend):
    # Behind the routes, the signer's own role decides first (above); the check that the signer doesn't propose their
    # own change still stands for one who can open My Documents.
    from core import agreement_amendments as amendments

    async def scenario(db, as_):
        doc = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        signer = await db.users.find_one({"id": "owner"}, {"_id": 0})
        assert await amendments.proposal_refusal(db, doc, signer) == (
            "You signed this agreement, so another manager proposes its changes.")
        assert await amendments.proposal_refusal(db, doc, MANAGER) is None
    amend(scenario)


def test_another_barns_manager_or_signer_reaches_nothing_here(amend):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        await db.users.insert_one(user("mgr-b", role="barn_manager", barn_id="barn-b"))
        before = await db["agreement_amendments"].find_one({}, {"_id": 0})
        other = await as_("mgr-b")
        staff = "/api/document-signatures/requests/req-1/amendments"
        assert (await other.get(staff)).status_code == 404
        assert (await propose(as_, db, who="mgr-b")).status_code == 404
        assert (await other.post(f"{staff}/2/withdraw")).status_code == 404
        assert (await other.post(f"{staff}/2/void-draft")).status_code == 404
        # The signer, now in another barn, reaches nothing of barn A's here either.
        shown = (await (await as_("owner")).get(SIGNER)).json()
        await db.users.update_one({"id": "owner"}, {"$set": {"barn_id": "barn-b"}})
        moved = await as_("owner")
        assert (await moved.get(SIGNER)).status_code == 404
        decide = {"accept": True, "terms_hash": shown["terms_hash"]}
        assert (await moved.post(f"{SIGNER}/2/decision", json=decide)).status_code == 404
        assert await db["agreement_amendments"].find_one({}, {"_id": 0}) == before
        assert await db[REQUESTS].count_documents({}) == 1
    amend(scenario)


# --- PR B: what the screens read ------------------------------------------------------------------------------------

@pytest.mark.parametrize("features, shown", [(ON, True), ("agreement_amendments", False), ("docusign_send", False)])
def test_the_request_list_says_whether_amendments_are_on(amend, monkeypatch, features, shown):
    async def scenario(db, as_):
        monkeypatch.setenv("COMMS_FEATURES", features)
        listed = await (await as_("mgr")).get("/api/document-signatures/requests")
        assert listed.status_code == 200, listed.text
        assert listed.json()["agreement_amendments_enabled"] is shown
    amend(scenario)


def test_my_documents_marks_a_document_with_a_change_waiting_for_this_person(amend, monkeypatch):
    async def scenario(db, as_):
        owner = await as_("owner")

        async def waiting():
            docs = (await owner.get("/api/owner-portal/documents")).json()["documents"]
            return next(d for d in docs if d["id"] == "req-1").get("amendment_waiting")
        assert await waiting() is None
        assert (await propose(as_, db)).status_code == 200
        assert await waiting() == {"number": 2}
        # Only for the signer it waits on: another person reading their own list sees nothing of it.
        other = await as_("other")
        assert all("amendment_waiting" not in d for d in (await other.get("/api/owner-portal/documents")).json()["documents"])
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        assert await waiting() is None   # switched off, nothing is said
        monkeypatch.setenv("COMMS_FEATURES", ON)
        shown = (await owner.get(SIGNER)).json()
        assert (await owner.post(f"{SIGNER}/2/decision", json={"accept": False, "terms_hash": shown["terms_hash"]})).status_code == 200
        assert await waiting() is None   # decided
    amend(scenario)


@pytest.mark.parametrize("mode, live", [("live", True), ("sandbox", False)])
def test_the_signer_is_told_whether_signing_is_live(amend, monkeypatch, mode, live):
    # FD-2026-09-20-21: no screen presents signing as live unless the send mode is live.
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        monkeypatch.setattr(envelopes, "mode", lambda env=None: mode)
        shown = (await (await as_("owner")).get(SIGNER)).json()
        assert shown["signing_live"] is live
    amend(scenario)


def test_the_staff_read_says_why_an_approval_lapsed(amend):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "expired", "local_status": "expired",
                                                                "provider_envelope_id": "env-x"}})
        rows = (await (await as_("mgr")).get("/api/document-signatures/requests/req-1/amendments")).json()["versions"]
        assert (rows[1]["status"], rows[1]["lapsed_because"]) == ("lapsed", "expired")
        assert rows[0].get("lapsed_because") is None
    amend(scenario)


def test_the_staff_read_names_the_text_version_the_agreement_was_signed_on(amend):
    # The propose form compares the newest stored text with this before any amendment record exists.
    async def scenario(db, as_):
        mgr = await as_("mgr")
        first = (await mgr.get("/api/document-signatures/requests/req-1/amendments")).json()
        assert (first["versions"], first["signed_text_version"]) == ([], 1)
        assert (await propose(as_, db)).status_code == 200
        assert (await mgr.get("/api/document-signatures/requests/req-1/amendments")).json()["signed_text_version"] == 1
    amend(scenario)


def test_a_comparison_past_the_entry_limit_is_never_shown_cut_short():
    from core.agreement_amendments import CHANGED_LINES_MAX, changed_lines
    full = "".join(f"line {i}\n" for i in range(CHANGED_LINES_MAX))
    assert len(changed_lines("old\n", full)) == CHANGED_LINES_MAX
    assert changed_lines("old\n", full + "one more\n") is None   # the texts are shown whole instead


# --- PR B, the lead's changes (#2000 comment 7719070892) ---------------------------------------------------------------

STAFF = "/api/document-signatures/requests/req-1/amendments"


@pytest.mark.parametrize("case, said", [
    ("ordinary", None),
    ("boarding-term", "fixed boarding term or a lease"),
    ("lease", "fixed boarding term or a lease"),
    ("no-recorded-text", "no record of the text it was signed with"),
    ("signer-now-a-minor", "now reads as a minor, who signs only through a guardian"),
    ("the-signer-as-manager", "can't open My Documents in this barn"),   # before "another manager proposes" (#2002)
])
def test_the_staff_read_says_whether_a_change_may_be_proposed_and_why_not(amend, case, said):
    # The screen offers Propose only where the server would take it, and says why not in the server's own words.
    async def scenario(db, as_):
        who = "owner" if case == "the-signer-as-manager" else "mgr"
        if case == "boarding-term":
            await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"boarding_term": {"start_date": "2027-01-01",
                                                                                       "end_date": "2027-12-31"}}})
        elif case == "lease":
            await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"leasee_grant_id": "lease-1"}})
        elif case == "no-recorded-text":
            await db[REQUESTS].update_one({"id": "req-1"}, {"$unset": {"docusign_send.sent.text": ""}})
        elif case == "signer-now-a-minor":
            fifteen = years_ago(15)
            await db.users.update_one({"id": "owner"}, {"$set": {"birthdate": fifteen}})
        elif case == "the-signer-as-manager":
            await db.users.update_one({"id": "owner"}, {"$set": {"role": "barn_manager"}})
        shown = (await (await as_(who)).get(STAFF)).json()
        assert shown["may_propose"] is (said is None)
        if said is None:
            assert shown["cannot_propose_because"] is None
        else:
            assert said in shown["cannot_propose_because"]
        proposed = await propose(as_, db, who=who)
        assert proposed.status_code == 200 if said is None else (proposed.status_code in (409, 422) and said in proposed.text)
    amend(scenario)


def test_the_staff_read_gives_the_servers_day_for_the_proposal_date(amend):
    # Amendment days are UTC days (core/agreement_lifecycle._today): the form's earliest date is the server's.
    async def scenario(db, as_):
        before = datetime.now(timezone.utc).date().isoformat()
        shown = (await (await as_("mgr")).get(STAFF)).json()
        after = datetime.now(timezone.utc).date().isoformat()
        assert shown["today"] in {before, after}   # either side of a UTC midnight crossed during the read
    amend(scenario)


def test_the_signer_is_told_when_a_change_can_no_longer_be_approved(amend):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        owner = await as_("owner")
        assert (await owner.get(SIGNER)).json()["approvable"] is True
        today = datetime.now(timezone.utc).date()

        async def dated(day):
            await db["agreement_amendments"].update_one({"versions.number": 2},
                                                        {"$set": {"versions.$.effective_from": day.isoformat()}})
        await dated(today)
        assert (await owner.get(SIGNER)).json()["approvable"] is True   # its day is still today
        await dated(today - timedelta(days=1))
        shown = (await owner.get(SIGNER)).json()
        assert shown["approvable"] is False
        refused = await owner.post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": shown["terms_hash"]})
        assert refused.status_code == 409 and "effective date has passed" in refused.text, refused.text
    amend(scenario)


def test_the_staff_read_says_plainly_when_the_minor_check_cant_run(amend, monkeypatch):
    # A database error in the minor lookup answers the read with no Propose and a plain reason, never a 500.
    import core.minor_communication as minors
    from pymongo.errors import ServerSelectionTimeoutError

    async def unreachable(*args, **kwargs):
        raise ServerSelectionTimeoutError("no server")

    async def scenario(db, as_):
        monkeypatch.setattr(minors, "account_minor_status", unreachable)
        shown = await (await as_("mgr")).get(STAFF)
        assert shown.status_code == 200, shown.text
        assert shown.json()["may_propose"] is False
        assert shown.json()["cannot_propose_because"] == ("Whether the signer is a minor can't be checked just now, "
                                                          "so a change can't be proposed. Try again shortly.")
    amend(scenario)


# --- PR C1: the lead's list after #2001 (comment 7722590379) -------------------------------------------------------------

def test_a_proposal_past_its_date_can_still_be_declined(amend):
    # agreement_lifecycle.decide refuses only an approval past the date; the card's Decline rests on that.
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
        await db["agreement_amendments"].update_one({"versions.number": 2}, {"$set": {"versions.$.effective_from": yesterday}})
        owner = await as_("owner")
        shown = (await owner.get(SIGNER)).json()
        declined = await owner.post(f"{SIGNER}/2/decision", json={"accept": False, "terms_hash": shown["terms_hash"]})
        assert declined.status_code == 200, declined.text
        rows = (await (await as_("mgr")).get(STAFF)).json()["versions"]
        assert rows[1]["status"] == "declined"
    amend(scenario)


@pytest.mark.parametrize("case", ["older-text", "changed-text", "unknown-text"])
def test_a_refusal_about_the_text_says_so_by_its_code(amend, case):
    # The screen reads the stored texts again only for these (frontend AgreementAmendments).
    async def scenario(db, as_):
        v1 = await db[texts.COLLECTION].find_one({"template_id": "tpl-1", "version": 1}, {"_id": 0})
        over = {"older-text": {"text_version_id": v1["id"], "text_sha256": v1["sha256"]},
                "changed-text": {"text_sha256": "0" * 64},
                "unknown-text": {"text_version_id": "txt-missing"}}[case]
        refused = await propose(as_, db, **over)
        assert refused.status_code in (404, 409), refused.text
        assert refused.json()["detail"]["code"] == "text_not_current"
        assert refused.json()["detail"]["message"]
    amend(scenario)


def test_a_refusal_not_about_the_text_carries_no_text_code(amend):
    async def scenario(db, as_):
        yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
        refused = await propose(as_, db, effective_from=yesterday)
        assert refused.status_code in (409, 422), refused.text
        detail = refused.json()["detail"]
        assert not (isinstance(detail, dict) and detail.get("code") == "text_not_current")
    amend(scenario)


def test_a_minor_lookup_error_is_logged_and_a_proposal_still_fails_closed(amend, monkeypatch, caplog):
    import logging
    import core.minor_communication as minors
    from pymongo.errors import ServerSelectionTimeoutError

    async def unreachable(*args, **kwargs):
        raise ServerSelectionTimeoutError("no server")

    async def scenario(db, as_):
        monkeypatch.setattr(minors, "account_minor_status", unreachable)
        with caplog.at_level(logging.WARNING, logger="core.agreement_amendments"):
            assert (await (await as_("mgr")).get(STAFF)).status_code == 200
        assert any(r.levelno == logging.WARNING and "minor" in r.getMessage() for r in caplog.records)
        with pytest.raises(ServerSelectionTimeoutError):
            await propose(as_, db)
        assert await db["agreement_amendments"].count_documents({}) == 0
    amend(scenario)


# --- PR C1: the signer is told in the app (lead's condition on #2000, comment 7721030088) -------------------------------

def test_a_proposal_tells_the_signer_in_the_app_once_with_the_barn_and_the_agreement(amend):
    async def scenario(db, as_):
        await db.barns.update_one({"id": BARN}, {"$set": {"id": BARN, "name": "Willow Creek"}}, upsert=True)
        assert (await propose(as_, db)).status_code == 200
        rows = await db.notifications.find({"user_id": "owner"}, {"_id": 0}).to_list(None)
        assert len(rows) == 1
        notice = rows[0]
        assert notice["event_type"] == "document_request.amendment_proposed"
        assert notice["barn_id"] == BARN and notice["event_id"] == "req-1" and notice["read_at"] is None
        assert notice["link"] == "/owner-documents?document=req-1"
        assert "Willow Creek" in notice["title"] and "Boarding agreement" in notice["title"]
        assert (await (await as_("mgr")).get(STAFF)).json()["pending"]["signer_told"] is True
        # A second change is its own notice; the same change is never told twice.
        assert (await (await as_("mgr")).post(f"{STAFF}/2/withdraw")).status_code == 200
        assert (await propose(as_, db)).status_code == 200
        assert await db.notifications.count_documents({"user_id": "owner"}) == 2
    amend(scenario)


def test_a_notice_that_cant_be_written_leaves_the_proposal_standing_and_says_so(amend, monkeypatch):
    from core import in_app_notices

    async def broken(*args, **kwargs):
        raise RuntimeError("notifications unavailable")

    async def scenario(db, as_):
        monkeypatch.setattr(in_app_notices, "update_one", broken)
        assert (await propose(as_, db)).status_code == 200
        shown = (await (await as_("mgr")).get(STAFF)).json()
        assert shown["pending"]["number"] == 2 and shown["pending"]["signer_told"] is False
        assert await db.notifications.count_documents({}) == 0
    amend(scenario)


# --- PR C2: CodeRabbit's five minors on #2002 -----------------------------------------------------------------------------

def test_the_notice_names_the_barn_from_its_profile_also_before_migration(amend):
    # An un-migrated barn keeps its name in the wizard's record (core/tenancy.find_barn_doc), not in barns.
    async def scenario(db, as_):
        await db.barns.update_one({"id": BARN}, {"$set": {"id": BARN, "name": "Seed Name"}}, upsert=True)
        await db.barn.insert_one({"id": BARN, "name": "Willow Creek"})
        assert (await propose(as_, db)).status_code == 200
        notice = await db.notifications.find_one({"user_id": "owner"}, {"_id": 0})
        assert "Willow Creek" in notice["title"] and "Seed Name" not in notice["title"]
    amend(scenario)


def test_a_stored_text_failing_its_own_check_is_a_text_refusal(amend, monkeypatch):
    async def failing(*args, **kwargs):
        raise texts.AgreementTextError("text_check_failed", "This stored text doesn't match its recorded hash.")

    async def scenario(db, as_):
        monkeypatch.setattr(texts, "get", failing)
        refused = await propose(as_, db)
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"] == {"code": "text_not_current",
                                            "message": "This stored text doesn't match its recorded hash."}
    amend(scenario)


def test_my_documents_includes_a_linked_document_beyond_the_newest_hundred(amend):
    async def scenario(db, as_):
        newer = [request_row(f"req-n{i}", local_status="completed", status="completed",
                             updated_at=f"2099-01-01T00:00:{i % 60:02d}+00:00") for i in range(100)]
        await db[REQUESTS].insert_many(newer)
        owner = await as_("owner")
        ids = {d["id"] for d in (await owner.get("/api/owner-portal/documents")).json()["documents"]}
        assert "req-1" not in ids and len([i for i in ids if i.startswith("req-")]) == 100
        linked = (await owner.get("/api/owner-portal/documents", params={"document": "req-1"})).json()["documents"]
        assert "req-1" in {d["id"] for d in linked}
        # Only through the same checks: another person's request is never added by naming it.
        await db[REQUESTS].insert_one(request_row("req-other", subject_user_id="other", required_signer_user_ids=["other"]))
        named = (await owner.get("/api/owner-portal/documents", params={"document": "req-other"})).json()["documents"]
        assert "req-other" not in {d["id"] for d in named}
        # A name is a request id: one longer than any is refused before anything is read.
        assert (await owner.get("/api/owner-portal/documents", params={"document": "r" * 201})).status_code == 422
        assert (await owner.get("/api/owner-portal/documents", params={"document": "r" * 200})).status_code == 200
    amend(scenario)


# --- #2002, the lead's review (7725388228) ---------------------------------------------------------------------------

SIGNER_CANT_OPEN = "The signer can't open My Documents in this barn, so a change can't be proposed to them here."
SIGNER_NOT_CHECKED = ("Whether the signer can open My Documents in this barn can't be checked just now, so a change "
                      "can't be proposed. Try again shortly.")


@pytest.mark.parametrize("change", [
    {"role": "trainer"},
    {"role": "service_provider"},
    {"barn_id": "barn-b"},                 # left the barn: no membership there
    {"account_status": "suspended"},       # can't sign in
    {"email_verified": False},             # can't sign in where verification is enforced (#2002, point 6)
], ids=["trainer", "service-provider", "left-the-barn", "suspended", "email-unverified"])
def test_a_signer_who_cant_open_my_documents_here_is_not_proposed_a_change(amend, change, monkeypatch):
    # The refusal is true for each case, and never says why (a suspended account isn't named; #2002, point 5).
    monkeypatch.setenv("ENFORCE_EMAIL_VERIFICATION", "true")

    async def scenario(db, as_):
        await db.users.update_one({"id": "owner"}, {"$set": change})
        r = await propose(as_, db)
        assert r.status_code == 422 and r.json()["detail"] == SIGNER_CANT_OPEN, r.text
        shown = (await (await as_("mgr")).get(STAFF)).json()
        assert shown["may_propose"] is False and shown["cannot_propose_because"] == SIGNER_CANT_OPEN
        assert await db["agreement_amendments"].count_documents({}) == 0
        assert await db.notifications.count_documents({}) == 0
    amend(scenario)


@pytest.mark.parametrize("setup", ["parent", "adult-rider", "member-here"])
def test_an_owner_parent_or_adult_rider_here_is_proposed_a_change(amend, setup):
    async def scenario(db, as_):
        if setup == "parent":   # an owner or parent with no age on file reads as an adult
            await db.users.update_one({"id": "owner"}, {"$set": {"role": "parent"}})
        elif setup == "adult-rider":
            await db.users.update_one({"id": "owner"}, {"$set": {"role": "rider", "birthdate": years_ago(30)}})
        else:   # home in another barn, and an owner in this one through an active membership
            await db.users.update_one({"id": "owner"}, {"$set": {"barn_id": "barn-b", "role": "barn_manager"}})
            await db.account_memberships.insert_one({"id": "m-1", "user_id": "owner", "barn_id": BARN,
                                                     "account_type": "facility", "membership_status": "active",
                                                     "role": "horse_owner"})
        assert (await (await as_("mgr")).get(STAFF)).json()["may_propose"] is True
        r = await propose(as_, db)
        assert r.status_code == 200, r.text
        assert await db.notifications.count_documents({"user_id": "owner"}) == 1
    amend(scenario)


def test_a_membership_read_that_fails_says_try_again_never_not_a_member(amend, monkeypatch):
    from pymongo.errors import ServerSelectionTimeoutError

    from core import active_barn

    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        assert (await (await as_("mgr")).post(f"{STAFF}/2/withdraw")).status_code == 200
        before = await db["agreement_amendments"].find_one({}, {"_id": 0})

        async def down(*args, **kwargs):
            raise ServerSelectionTimeoutError("memberships unavailable")
        monkeypatch.setattr(active_barn, "_other_memberships", down)
        r = await propose(as_, db)
        assert r.status_code == 503 and r.json()["detail"] == SIGNER_NOT_CHECKED, r.text
        shown = await (await as_("mgr")).get(STAFF)
        assert shown.status_code == 200, shown.text
        assert shown.json()["may_propose"] is False and shown.json()["cannot_propose_because"] == SIGNER_NOT_CHECKED
        assert await db["agreement_amendments"].find_one({}, {"_id": 0}) == before
        assert await db.notifications.count_documents({}) == 1   # the first change's notice only
    amend(scenario)


def test_the_staff_read_says_when_the_signer_can_no_longer_open_a_waiting_change(amend, monkeypatch):
    from pymongo.errors import ServerSelectionTimeoutError

    from core import active_barn

    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        staff = await as_("mgr")
        assert (await staff.get(STAFF)).json()["pending"]["signer_can_open"] is True
        await db.users.update_one({"id": "owner"}, {"$set": {"role": "trainer"}})
        assert (await staff.get(STAFF)).json()["pending"]["signer_can_open"] is False
        # A read that fails is neither: the screen says nothing it doesn't know.
        await db.users.update_one({"id": "owner"}, {"$set": {"role": "horse_owner"}})

        async def down(*args, **kwargs):
            raise ServerSelectionTimeoutError("memberships unavailable")
        monkeypatch.setattr(active_barn, "_other_memberships", down)
        shown = await staff.get(STAFF)
        assert shown.status_code == 200 and shown.json()["pending"]["signer_can_open"] is None, shown.text
    amend(scenario)


def test_telling_the_signer_twice_of_the_same_change_leaves_one_notice(amend):
    from core import agreement_amendments as amendments

    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        first = await db.notifications.find_one({"user_id": "owner"}, {"_id": 0})
        doc = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert await amendments.tell_signer(db, request=doc, number=2) is True
        assert await db.notifications.find({"user_id": "owner"}, {"_id": 0}).to_list(None) == [first]
    amend(scenario)


def test_the_newest_stored_text_refusal_is_a_text_refusal(amend):
    async def scenario(db, as_):
        template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
        await texts.add_version(db, template=template, text=NEWER + "3. Farrier on Fridays.\n", created_by="mgr",
                                expected_latest_version=2)
        refused = await propose(as_, db)   # version 2, no longer the newest
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"] == {"code": "text_not_current",
                                            "message": "The newest stored text of this agreement is version 3. "
                                                       "Propose that one."}
    amend(scenario)


def test_with_the_minor_rules_on_an_owner_with_no_age_on_file_is_told(amend, monkeypatch):
    # This file runs with minor_sender_policy off, where in_app_notices skips the routing; here it runs on the notice.
    from core import in_app_notices

    routed = []
    decide = in_app_notices._decide

    async def counted(db, doc, *args, **kwargs):
        routed.append((doc.get("event_type"), doc.get("user_id")))
        return await decide(db, doc, *args, **kwargs)

    async def scenario(db, as_):
        monkeypatch.setenv("COMMS_FEATURES", ON + ",minor_sender_policy")
        monkeypatch.setattr(in_app_notices, "_decide", counted)
        owner = await db.users.find_one({"id": "owner"}, {"_id": 0})
        assert not owner.get("birthdate") and not owner.get("date_of_birth")
        assert (await propose(as_, db)).status_code == 200
        assert routed == [("document_request.amendment_proposed", "owner")]
        assert await db.notifications.count_documents({"user_id": "owner"}) == 1
        assert (await (await as_("mgr")).get(STAFF)).json()["pending"]["signer_told"] is True
    amend(scenario)


# --- PR C2: the amendment's envelope opens with a cover page (lead, #1999) --------------------------------------------------

def test_an_amendments_envelope_opens_with_a_cover_page_naming_what_it_amends(amend, ds):  # noqa: F811
    from test_docusign_sending import pdf_text

    async def scenario(db, as_):
        # DocuSign's own completion time, on the evening of 1 November in New York: 04:30 on 2 November, UTC.
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {
            "provider_event_at": "2026-11-02T04:30:00+00:00",
            "webhook_last_applied": {"status": "completed", "changed_at": "2026-11-01T23:30:00-05:00",
                                     "at": "2026-11-02T04:31:00+00:00"}}})
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        v2 = await newer(db)
        sent = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                             json={"agreement_text_version_id": v2["id"], "agreement_text_sha256": v2["sha256"]})
        assert sent.status_code == 200, sent.text
        import unicodedata   # the PDF's text comes back with ligatures (ﬀ): compared as plain letters
        original, amendment = (unicodedata.normalize("NFKC", pdf_text(body)) for body in (ds.created[0], ds.created[-1]))
        flat = " ".join(amendment.split())
        # No change number (the lead's review of #2009, point 5): the first change ever isn't "Change 2".
        assert "A change to a signed agreement" in flat and "Change 2" not in flat
        assert "It amends Boarding agreement (request req-1), stored text version 1, completed on 2026-11-02 (UTC)." in flat
        assert (f"Proposed to take effect {LATER}; it takes effect on that day or the day this is signed (UTC), "
                "whichever is later.") in flat
        assert f"What changes: {EFFECTS}" in flat
        assert "first signed as" not in flat   # not a change to a changed agreement
        # The cover comes first, then the agreement as approved; an ordinary send has none.
        assert flat.index("What changes") < flat.index("Board is due on the 5th")
        assert "What changes" not in " ".join(original.split())
    amend(scenario)


# --- C2a: the cover page's own limits -----------------------------------------------------------------------------------

def test_what_changes_never_carries_the_marker_signing_reserves(amend):
    # The cover page prints what changes, and DocuSign places its tabs on every '/es_' it finds: refused at propose,
    # so a change approved by the signer is never refused later at send.
    async def scenario(db, as_):
        r = await propose(as_, db, effects="Board moves to the 5th. See /es_sig_1/ below.")
        assert r.status_code == 422, r.text
        assert r.json()["detail"] == "What changes can't contain '/es_', which signing reserves."
        assert await db["agreement_amendments"].count_documents({}) == 0
    amend(scenario)


def test_a_cover_page_carrying_the_reserved_marker_is_refused_at_render():
    from core import docusign_envelopes as envelopes
    ref = {"version": 2, "sha256": "a" * 64}
    signer = [{"role": "subject", "name": "Owner", "routing_order": 1}]
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(title="Boarding agreement", text="1. Board.", reference=ref, signers=signer,
                             cover=["Change 2 to a signed agreement", "What changes: /ES_date_1/"])
    assert refused.value.code == "reserved_marker_in_text"
    assert "cover page" in refused.value.message


def test_the_cover_page_counts_toward_the_page_limit():
    from core import docusign_envelopes as envelopes
    ref = {"version": 2, "sha256": "a" * 64}
    signer = [{"role": "subject", "name": "Owner", "routing_order": 1}]
    long_cover = ["Change 2 to a signed agreement"] + ["What changes: board moves."] * 20000
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(title="Boarding agreement", text="1. Board.", reference=ref, signers=signer,
                             cover=long_cover)
    assert refused.value.code == "agreement_text_too_large"
    # A cover that fits leaves the agreement its pages.
    assert envelopes.render_pdf(title="Boarding agreement", text="1. Board.", reference=ref, signers=signer,
                                cover=long_cover[:40]).startswith(b"%PDF")


# --- C2c: the cover page's fixes (the lead's review of #2009, 7730640970) ---------------------------------------------

SIGNERS = [{"role": "subject", "name": "Owner", "routing_order": 1},
           {"role": "facility_countersigner", "name": "Mia Manager", "routing_order": 2}]
REF = {"version": 2, "sha256": "a" * 64}


def _cover(**over):
    block = {"number": 2, "original_request_id": "req-1", "effective_from": "2026-12-25", "effects": EFFECTS,
             "amends": {"request_id": "req-1", "display_name": "Boarding agreement", "text_version": 1,
                        "signed_on": "2026-11-02"}}
    block.update(over)
    from core import docusign_envelopes as envelopes
    return envelopes.amendment_cover(block)


def _pages(pdf):
    import unicodedata

    import pymupdf
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        return [unicodedata.normalize("NFKC", page.get_text()) for page in doc]


@pytest.mark.parametrize("effects", ["See /e\u00ads_sig_1/ for the new day.", "Board moves.\x00 Nothing else.",
                                     "Board\u200bmoves.", "Board moves.\u202e"],
                         ids=["soft-hyphen", "nul", "zero-width", "bidi"])
def test_what_changes_refuses_control_and_invisible_characters(amend, effects):
    # Point 1 and 2: what is typed is what prints; a NUL drops the rest, a soft hyphen hides the signing marker.
    async def scenario(db, as_):
        r = await propose(as_, db, effects=effects)
        assert r.status_code == 422, r.text
        assert r.json()["detail"] == ("What changes can't contain control characters or invisible formatting. "
                                      "Type it again as plain text.")
        assert await db["agreement_amendments"].count_documents({}) == 0
    amend(scenario)


def test_what_changes_keeps_its_line_breaks(amend, ds):  # noqa: F811
    # Point 7 of the lead's review of #2012: checked on the page sent, not only by the answer to propose.
    async def scenario(db, as_):
        r = await propose(as_, db, effects="Board moves to the 5th.\nTurnout is unchanged.")
        assert r.status_code == 200, r.text
        new_id = await approve(as_)
        v2 = await newer(db)
        sent = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                             json={"agreement_text_version_id": v2["id"], "agreement_text_sha256": v2["sha256"]})
        assert sent.status_code == 200, sent.text
        from test_docusign_sending import pdf_text
        lines = [line.strip() for line in pdf_text(ds.created[-1]).splitlines()]
        assert "What changes: Board moves to the 5th." in lines and "Turnout is unchanged." in lines
    amend(scenario)


@pytest.mark.parametrize("where", ["text", "title", "cover"])
def test_a_marker_hidden_from_the_typed_check_is_caught_on_the_printed_page(where):
    # Point 1, closed on what prints: a soft hyphen hides '/es_' from the typed check, not from the printed page.
    from core import docusign_envelopes as envelopes
    hidden = "See /e\u00ads_sig_1/ here."
    kwargs = {"title": hidden if where == "title" else "Boarding agreement",
              "text": hidden if where == "text" else "1. Board.", "reference": REF, "signers": SIGNERS,
              "cover": _cover(effects=hidden) if where == "cover" else None}
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(**kwargs)
    assert refused.value.code == "reserved_marker_in_text"
    # The refusal names a cover page only when there is one (the lead's smaller point).
    assert ("cover page" in refused.value.message) is (where == "cover")


def test_the_cover_keeps_line_breaks_and_prints_long_words_whole():
    # Point 2: a list stays a list, and 400 unbroken characters print as 400.
    from core import docusign_envelopes as envelopes
    long_word = "x" * 400
    pdf = envelopes.render_pdf(title="Boarding agreement", text="1. Board.", reference=REF, signers=SIGNERS,
                               cover=_cover(effects=f"Board moves to the 5th.\nTurnout is unchanged.\n{long_word}"))
    cover = _pages(pdf)[0]
    lines = [line.strip() for line in cover.splitlines()]
    assert "Turnout is unchanged." in lines   # a line of its own, not run on
    assert "".join(cover.split()).count("x" * 400) == 1


def test_a_cover_line_that_wont_print_in_full_is_refused_at_render():
    # The printed page is read back: a NUL cuts the rest of its line off, with no error from the renderer.
    from core import docusign_envelopes as envelopes
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(title="Boarding agreement", text="1. Board.", reference=REF, signers=SIGNERS,
                             cover=_cover(effects="Board moves.\x00 Nothing else changes."))
    assert refused.value.code == "unprintable_character" and "U+0000" in refused.value.message


def test_the_cover_is_a_page_of_its_own_and_prints_what_changes_as_typed():
    from core import docusign_envelopes as envelopes
    pdf = envelopes.render_pdf(title="Boarding agreement", text="1. Board.", reference=REF, signers=SIGNERS,
                               cover=_cover(effects="<b>Board</b> & turnout move."))
    pages = _pages(pdf)
    assert len(pages) == 2
    assert "A change to a signed agreement" in pages[0] and "Agreement text version" not in pages[0]
    assert pages[1].lstrip().startswith("Boarding agreement") and "A change to a signed agreement" not in pages[1]
    assert "What changes: <b>Board</b> & turnout move." in " ".join(pages[0].split())   # escaped, printed as typed


def test_the_cover_says_its_days_are_utc_and_leaves_off_a_day_it_doesnt_know():
    # Points 3 and 4: the signing day says UTC; with no completion time from DocuSign there is no day.
    lines = _cover()
    assert lines[1] == "It amends Boarding agreement (request req-1), stored text version 1, completed on 2026-11-02 (UTC)."
    unknown = _cover(amends={"request_id": "req-1", "display_name": "Boarding agreement", "text_version": 1,
                             "signed_on": None})
    assert unknown[1] == "It amends Boarding agreement (request req-1), stored text version 1."
    assert "the day this is signed (UTC)" in lines[2]


@pytest.mark.parametrize("applied", [
    {"status": "completed", "changed_at": None, "at": "2026-11-09T10:00:00+00:00"},   # no status time from DocuSign
    {"status": "viewed", "changed_at": "2026-11-08T10:00:00+00:00", "at": "2026-11-08T10:00:01+00:00"},   # not the signing
], ids=["completed-untimed", "last-was-a-view"])
def test_the_signing_day_comes_only_from_docusigns_own_completion_time(amend, applied):
    # Point 4: the day we heard isn't the day it was signed, and a view's time isn't the signing's.
    async def scenario(db, as_):
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {
            "provider_event_at": "2026-11-09T10:00:00+00:00", "webhook_last_applied": applied}})
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["amendment"]["amends"]["signed_on"] is None
    amend(scenario)


def test_a_change_to_a_changed_agreement_names_the_one_it_changes_and_the_first():
    # Point 5: no number; the agreement directly changed, and the first one of its chain.
    lines = _cover(number=3, amends={"request_id": "req-2", "display_name": "Boarding agreement", "text_version": 2,
                                     "signed_on": "2026-12-01"})
    assert lines[0] == "A change to a signed agreement"
    assert lines[1] == "It amends Boarding agreement (request req-2), stored text version 2, completed on 2026-12-01 (UTC)."
    assert lines[2] == "That agreement is itself a change; the first agreement in its chain is request req-1."


@pytest.mark.parametrize("missing", ["amends", "effects"])
def test_a_draft_made_before_the_cover_page_is_never_sent(amend, ds, missing):  # noqa: F811
    # Point 6: an amendment draft stored before #2009 has nothing to print on its cover.
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        await db[REQUESTS].update_one({"id": new_id}, {"$unset": {f"amendment.{missing}": ""}})
        v2 = await newer(db)
        sent = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                             json={"agreement_text_version_id": v2["id"], "agreement_text_sha256": v2["sha256"]})
        assert sent.status_code == 409, sent.text
        assert sent.json()["detail"]["code"] == "amendment_draft_outdated"
        assert sent.json()["detail"]["message"] == ("This change's draft was made before its cover page could be "
                                                    "printed. Void it and propose the change again.")
        assert len(ds.created) == 1   # only the original agreement's envelope
    amend(scenario)


def test_a_change_its_adult_signer_approved_isnt_sent_to_guardians(amend, ds):  # noqa: F811
    # #2009 point 7, as C2b leaves it: a change its adult signer approved goes to nobody else. A signer who now needs a
    # guardian is refused, and the barn sends a new agreement (a guardian-decided change goes to its guardians,
    # test_ff30_r009_minor_amendments.py).
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        await db.student_profiles.insert_one({"id": "stu-1", "barn_id": BARN, "user_id": "owner",
                                              "birthdate": years_ago(15)})
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"subject_student_profile_id": "stu-1"}})
        v2 = await newer(db)
        sent = await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                             json={"agreement_text_version_id": v2["id"], "agreement_text_sha256": v2["sha256"]})
        assert sent.status_code == 409, sent.text
        assert sent.json()["detail"]["code"] == "amendment_signer_needs_guardian"
        assert len(ds.created) == 1
    amend(scenario)


def test_propose_and_decide_render_the_whole_document_first(amend, monkeypatch):
    # The lead's closure for points 1 and 2: what would print is checked before a proposal or an approval is saved.
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        # A title hiding the marker: refused at propose on the printed page, nothing stored.
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"display_name": "Boarding /e\u00ads_sig_1/"}})
        refused = await propose(as_, db)
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "reserved_marker_in_text", refused.text
        assert await db["agreement_amendments"].count_documents({}) == 0
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"display_name": "Boarding agreement"}})
        assert (await propose(as_, db)).status_code == 200
        # One page fits the agreement alone, not with its cover: refused at decide, before the approval is saved.
        monkeypatch.setattr(envelopes, "MAX_PAGES", 1)
        owner = await as_("owner")
        shown = (await owner.get(SIGNER)).json()
        r = await owner.post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": shown["terms_hash"]})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "agreement_text_too_large", r.text
        record = await db["agreement_amendments"].find_one({}, {"_id": 0})
        assert [v["status"] for v in record["versions"]] == ["accepted", "proposed"]
        assert await db[REQUESTS].count_documents({}) == 1
        # A decline needs nothing printed.
        declined = await owner.post(f"{SIGNER}/2/decision", json={"accept": False, "terms_hash": shown["terms_hash"]})
        assert declined.status_code == 200, declined.text
    amend(scenario)


def test_propose_refuses_a_change_whose_cover_would_overrun_the_page_limit(amend, monkeypatch):
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        monkeypatch.setattr(envelopes, "MAX_PAGES", 1)
        r = await propose(as_, db)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "agreement_text_too_large", r.text
        assert await db["agreement_amendments"].count_documents({}) == 0
    amend(scenario)


# --- C3a: the void path, the lead's list carried from #1999 (7717773789) ---------------------------------------------

VOID = "/api/document-signatures/requests/req-1/amendments/2/void-draft"
ATTENTION = {"status": "provider_attention", "local_status": "provider_attention", "provider_attention": True}


async def _approved_draft(as_, db, **fields):
    assert (await propose(as_, db)).status_code == 200
    new_id = await approve(as_)
    await db[REQUESTS].update_one({"id": new_id}, {"$set": {"provider_envelope_id": "env-x", **fields}})
    return new_id


async def _voided_audit(db):
    rows = await db.audit_log.find({"action": "agreement_amendment.draft_voided"}, {"_id": 0}).to_list(None)
    return [(row.get("metadata") or {}).get("docusign") for row in rows]


def test_a_late_webhook_between_the_docusign_void_and_the_local_write_is_still_this_void(amend, monkeypatch):
    # Item 1: a late "sent" applies after DocuSign voided the envelope (there is no rank for provider_attention).
    # Voided there is voided here: answered as done, and audited.
    from core import agreement_amendments as amendments

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, **ATTENTION)

        async def voided_then_late_sent(envelope_id):
            await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "sent", "local_status": "sent",
                                                                    "provider_attention": False}})
            return "voided"
        monkeypatch.setattr(amendments, "_void_at_docusign", voided_then_late_sent)
        r = await (await as_("mgr")).post(VOID)
        assert r.status_code == 200, r.text
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "voided"
        assert [v["status"] for v in r.json()["versions"]] == ["accepted", "lapsed"]
        assert await _voided_audit(db) == ["voided"]
    amend(scenario)


def test_an_unknown_status_under_the_webhook_gate_leaves_the_draft_voidable(amend, monkeypatch):
    # Item 2: with the gate on, an unknown status sets provider_attention but keeps local_status (sent here). The void
    # path keys on the flag too: voided at DocuSign first, then here, and the flag is cleared.
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, status="sent", local_status="sent", provider_attention=True)
        asked = []
        monkeypatch.setattr(envelopes, "void_envelope",
                            lambda env, envelope_id, *, reason, timeout=15: asked.append(envelope_id) or "voided")
        r = await (await as_("mgr")).post(VOID)
        assert r.status_code == 200, r.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert asked == ["env-x"] and draft["local_status"] == "voided" and draft["provider_attention"] is False
        assert await _voided_audit(db) == ["voided"]
    amend(scenario)


def test_an_ordinary_sent_draft_still_ends_through_its_envelope(amend, monkeypatch):
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, status="sent", local_status="sent", provider_attention=False)
        asked = []
        monkeypatch.setattr(envelopes, "void_envelope",
                            lambda env, envelope_id, *, reason, timeout=15: asked.append(envelope_id) or "voided")
        r = await (await as_("mgr")).post(VOID)
        assert r.status_code == 409 and "ends through its envelope" in r.text, r.text
        assert asked == [] and (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "sent"
    amend(scenario)


@pytest.mark.parametrize("there, said", [("missing", "missing"), ("voided", "already_voided")])
def test_an_envelope_docusign_no_longer_has_is_voided_here_and_audited_as_missing(amend, monkeypatch, there, said):
    # Item 3: a 404 from the void and from the status read is gone at DocuSign, not a 502 every time. The audit says
    # how DocuSign had it: missing there, or voided there before.
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, **ATTENTION)
        monkeypatch.setattr(envelopes, "void_envelope", lambda env, envelope_id, *, reason, timeout=15: "not_voidable")
        monkeypatch.setattr(envelopes, "envelope_status", lambda env, envelope_id, *, timeout=15: there)
        r = await (await as_("mgr")).post(VOID)
        assert r.status_code == 200, r.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "voided" and draft["provider_attention"] is False
        assert await _voided_audit(db) == [said]
    amend(scenario)


def test_a_row_already_final_here_is_never_voided_over(amend, monkeypatch):
    # Voided at DocuSign voids the row here only while it isn't final here: a completed row stays completed.
    from core import agreement_amendments as amendments

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, **ATTENTION)

        async def completed_meanwhile(envelope_id):
            await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "completed", "local_status": "completed",
                                                                    "provider_attention": False}})
            return "voided"
        monkeypatch.setattr(amendments, "_void_at_docusign", completed_meanwhile)
        r = await (await as_("mgr")).post(VOID)
        assert r.status_code == 409, r.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "completed" and "amendment_void_claim" not in draft
        assert await _voided_audit(db) == []
    amend(scenario)


@pytest.mark.parametrize("minutes_ago, answer", [(10, 200), (0, 409)], ids=["stale-claim", "fresh-claim"])
def test_a_claim_left_by_a_void_that_never_finished_is_taken_over(amend, monkeypatch, minutes_ago, answer):
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        at = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()
        await _approved_draft(as_, db, **ATTENTION, amendment_void_claim={"at": at, "by_user_id": "mgr"})
        monkeypatch.setattr(envelopes, "void_envelope", lambda env, envelope_id, *, reason, timeout=15: "voided")
        r = await (await as_("mgr")).post(VOID)
        assert r.status_code == answer, r.text
    amend(scenario)


def test_an_unsent_draft_void_is_audited_as_never_sent(amend):
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        await approve(as_)
        assert (await (await as_("mgr")).post(VOID)).status_code == 200
        assert await _voided_audit(db) == ["not_sent"]
    amend(scenario)


def test_a_void_answer_that_isnt_an_object_is_a_failed_void(monkeypatch):
    # CodeRabbit on #1999: void_envelope reads errorCode only from an object.
    import requests
    from core import docusign_envelopes as envelopes
    from test_docusign_sending import _Response
    monkeypatch.setattr(envelopes, "_session", lambda env: {"base": "https://demo.docusign.net/x", "auth": "Bearer t"})
    for body in (["ENVELOPE_INVALID_STATUS"], "INVALID_STATE", None):
        monkeypatch.setattr(requests, "put", lambda url, body=body, **kw: _Response(400, body))
        with pytest.raises(RuntimeError) as failed:
            envelopes.void_envelope({}, "env-x", reason="r")
        assert str(failed.value) == "docusign_void_failed"


def test_a_committed_void_whose_final_read_fails_is_answered_from_the_record_it_had(amend, monkeypatch):
    # CodeRabbit on #1999, and the lead's nit: the void is committed, so a failed final read never turns it into a 500.
    from pymongo.errors import ServerSelectionTimeoutError

    from core import agreement_amendments as amendments

    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        real, calls = amendments.record_for, []

        async def fails_after_the_first(db_, request_):
            calls.append(1)
            if len(calls) > 1:
                raise ServerSelectionTimeoutError("down")
            return await real(db_, request_)
        monkeypatch.setattr(amendments, "record_for", fails_after_the_first)
        r = await (await as_("mgr")).post(VOID)
        assert r.status_code == 200, r.text
        assert [v["number"] for v in r.json()["versions"]] == [1, 2]
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "voided"
        assert await _voided_audit(db) == ["not_sent"]
    amend(scenario)


def test_two_voids_at_once_make_one_docusign_call_and_one_audit(amend, monkeypatch):
    # The two overlap through the claim, not through timing (CodeRabbit on #2068, 4942951927): the first void's
    # DocuSign call is held until the second has answered.
    import threading

    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        await _approved_draft(as_, db, **ATTENTION)
        asked = []
        started, release = threading.Event(), threading.Event()

        expired = []

        def held_void(env, envelope_id, *, reason, timeout=15):
            asked.append(envelope_id)
            started.set()
            if not release.wait(10):    # CodeRabbit on #2077: a hold that ran out tests no overlap
                expired.append(envelope_id)
            return "voided"
        monkeypatch.setattr(envelopes, "void_envelope", held_void)
        first, second = await as_("mgr"), await as_("mgr")
        first_call = asyncio.ensure_future(first.post(VOID))
        assert await asyncio.to_thread(started.wait, 10)   # the first void holds the claim now
        try:
            second_answer = await asyncio.wait_for(second.post(VOID), 10)
        finally:
            release.set()
        answers = [await first_call, second_answer]
        assert expired == [], "the first void's hold ran out before the second answered"
        assert [a.status_code for a in answers] == [200, 409], [a.text for a in answers]
        assert "already being voided" in second_answer.text
        assert asked == ["env-x"] and await _voided_audit(db) == ["voided"]
    amend(scenario)


@pytest.mark.parametrize("failing", ["void", "status"])
def test_a_docusign_sign_in_failure_says_so_when_voiding(amend, monkeypatch, failing):
    # The lead's nit: a refused sign-in isn't "couldn't be reached".
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, **ATTENTION)

        def void(env, envelope_id, *, reason, timeout=15):
            if failing == "void":
                raise envelopes.DocuSignSignInFailed("invalid_grant")
            return "not_voidable"

        def status_of(env, envelope_id, *, timeout=15):
            raise envelopes.DocuSignSignInFailed("invalid_grant")
        monkeypatch.setattr(envelopes, "void_envelope", void)
        monkeypatch.setattr(envelopes, "envelope_status", status_of)
        r = await (await as_("mgr")).post(VOID)
        assert r.status_code == 502, r.text
        assert r.json()["detail"] == "This app couldn't sign in to DocuSign, so this draft wasn't voided. Try again."
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "provider_attention" and "amendment_void_claim" not in draft
        # The claim is let go, so a second try goes ahead.
        monkeypatch.setattr(envelopes, "void_envelope", lambda env, envelope_id, *, reason, timeout=15: "voided")
        assert (await (await as_("mgr")).post(VOID)).status_code == 200
    amend(scenario)



# --- C2d: the lead's review of #2012 (7733560654) -------------------------------------------------------------------------

async def _send_draft(as_, db, new_id):
    v2 = await newer(db)
    return await (await as_("mgr")).post(f"/api/document-signatures/requests/{new_id}/docusign-send",
                                         json={"agreement_text_version_id": v2["id"], "agreement_text_sha256": v2["sha256"]})


@pytest.mark.parametrize("found", [True, False], ids=["found", "none-there"])
@pytest.mark.parametrize("kind, code", [("outdated", "amendment_draft_outdated"),
                                        ("minor", "amendment_signer_needs_guardian"),
                                        ("printed", "reserved_marker_in_text")])
def test_a_refused_send_looks_for_an_earlier_unconfirmed_envelope_first(amend, ds, kind, code, found):  # noqa: F811
    # Point 1: after an unknown outcome, the draft is never stuck. An earlier envelope is found and recorded; with none
    # there, the refusal stands and the attempt is settled, so the draft can be voided.
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        ds.create_result = RuntimeError("timed out")
        first = await _send_draft(as_, db, new_id)
        assert first.status_code == 502 and first.json()["detail"]["code"] == "docusign_outcome_unknown", first.text
        ds.create_result = None
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        attempt = draft["docusign_send"]["uncertain"][0]["attempt_id"]
        stale = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"docusign_send.claimed_at": stale}})
        if kind == "outdated":
            await db[REQUESTS].update_one({"id": new_id}, {"$unset": {"amendment.amends": ""}})
        elif kind == "minor":
            await db.student_profiles.insert_one({"id": "stu-1", "barn_id": BARN, "user_id": "owner",
                                                  "birthdate": years_ago(15)})
            await db[REQUESTS].update_one({"id": new_id}, {"$set": {"subject_student_profile_id": "stu-1"}})
        else:
            await db[REQUESTS].update_one({"id": new_id}, {"$set": {"display_name": "Boarding /e\u00ads_sig_1/"}})
        created = len(ds.created)
        if found:
            ds.existing = [{"envelope_id": "env-first-attempt", "status": "sent", "attempt_id": attempt,
                            "created": "2026-12-15T09:00:00Z"}]
        r = await _send_draft(as_, db, new_id)
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert len(ds.created) == created   # nothing new was posted
        if found:
            assert r.status_code == 200, r.text
            assert draft["provider_envelope_id"] == "env-first-attempt" and draft["docusign_send"]["uncertain"] == []
        else:
            assert r.status_code in (409, 422) and r.json()["detail"]["code"] == code, r.text
            assert draft["docusign_send"]["uncertain"] == [] and draft["provider_envelope_id"] is None
            voided = await (await as_("mgr")).post(VOID_PATH)
            assert voided.status_code == 200, voided.text
    amend(scenario)


VOID_PATH = "/api/document-signatures/requests/req-1/amendments/2/void-draft"


@pytest.mark.parametrize("sample", ["बोर्ड पाँच तारीख को", "تنتقل الرسوم إلى اليوم الخامس", "ค่าดูแลม้าวันที่ห้า",
                                    "Board moves \u2764\ufe0f", "马房费用改到五号", "Pensión: el día cinco",
                                    "Family \U0001F468\u200d\U0001F469\u200d\U0001F467", "Board \u200emoves\u200f \u2764\ufe0e",
                                    "Board moves \u2764\U000E0067\U000E007F", "Board moves x\u0301 \u2764\ufe0f"],
                         ids=["hindi", "arabic", "thai", "emoji", "chinese", "spanish", "joined-emoji", "marks",
                              "tag-characters", "mark-on-an-x"])
def test_text_that_prints_is_never_refused(sample):
    # Point 2: text extracted from the PDF isn't the text printed for every script; what prints is never refused.
    from core import docusign_envelopes as envelopes
    pdf = envelopes.render_pdf(title="Boarding agreement", text=f"1. {sample}", reference=REF, signers=SIGNERS,
                               cover=_cover(effects=sample))
    assert pdf.startswith(b"%PDF")


@pytest.mark.parametrize("char, code", [("\ue000", "U+E000"), ("\U00020000", "U+20000"), ("\uffff", "U+FFFF")],
                         ids=["private-use", "no-font", "noncharacter"])
@pytest.mark.parametrize("where, named", [("text", "The agreement text"), ("cover", "The cover page"),
                                          ("title", "The agreement's title")])
def test_a_character_no_font_can_show_is_refused_and_named(where, named, char, code):
    # Point 2: what is really lost is refused, and the character named (it may itself show as nothing).
    from core import docusign_envelopes as envelopes
    odd = f"Board moves {char} to the 5th."
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(title=odd if where == "title" else "Boarding agreement",
                             text=odd if where == "text" else "1. Board.", reference=REF,
                             signers=SIGNERS, cover=_cover(effects=odd) if where == "cover" else None)
    assert refused.value.code == "unprintable_character", refused.value.message
    assert refused.value.message.startswith(f"{named} has a character that can't be printed: {code}.")


def test_a_lost_character_is_named_among_many():
    # The character named is the one lost, wherever it falls among the characters checked.
    from core import docusign_envelopes as envelopes
    many = "".join(chr(0x4E00 + i) for i in range(300))
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(title="Boarding agreement", text=f"1. {many} \ue000 {many[::-1]}", reference=REF,
                             signers=SIGNERS)
    assert refused.value.message.startswith("The agreement text has a character that can't be printed: U+E000.")


def test_a_control_character_in_the_agreement_text_is_refused_and_named():
    # A NUL drops the rest of its line from the page with no error from the renderer.
    from core import docusign_envelopes as envelopes
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(title="Boarding agreement", text="1. Board.\x00 2. Turnout.", reference=REF, signers=SIGNERS)
    assert refused.value.code == "unprintable_character" and "U+0000" in refused.value.message


def test_a_long_web_address_in_the_agreement_text_wraps_and_prints_whole():
    # The lead's review of #2012: an unbroken run wider than the line was cut off in the agreement's own text.
    from core import docusign_envelopes as envelopes
    url = "https://example.test/" + "a" * 150
    pdf = envelopes.render_pdf(title="Boarding agreement", text=f"1. See {url} for the rules.", reference=REF,
                               signers=SIGNERS)
    assert url in "".join("".join(_pages(pdf)).split())


def test_a_run_that_fits_is_printed_unbroken():
    # Only a run that would be cut off is broken: one that fits reads back from the page as stored, which the fixed-term
    # offer's appearance check relies on (boarding_agreement_terms.document_appearance).
    from core import docusign_envelopes as envelopes
    import pymupdf
    url = "https://example.test/rules/" + "b" * 20
    pdf = envelopes.render_pdf(title="Boarding agreement", text=f"1. See {url} for the rules.", reference=REF,
                               signers=SIGNERS)
    with pymupdf.open(stream=pdf, filetype="pdf") as printed:
        assert url in printed[0].get_text()


def test_a_run_that_still_cannot_fit_is_refused(monkeypatch):
    # The check behind the wrapping: anything printed past the margin is refused, never cut off.
    from core import docusign_envelopes as envelopes
    monkeypatch.setattr(envelopes, "_BREAK_AFTER", 100000)
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(title="Boarding agreement", text="1. " + "x" * 400, reference=REF, signers=SIGNERS)
    assert refused.value.code == "line_overflow"


def test_the_signer_is_told_what_they_can_do_when_an_approval_cant_be_printed(amend, monkeypatch):
    # Point 4: the signer never sees staff advice.
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        monkeypatch.setattr(envelopes, "MAX_PAGES", 1)
        owner = await as_("owner")
        shown = (await owner.get(SIGNER)).json()
        r = await owner.post(f"{SIGNER}/2/decision", json={"accept": True, "terms_hash": shown["terms_hash"]})
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["message"] == ("This change can't be approved: its updated agreement couldn't be "
                                                 "prepared for signing. You can decline it, or ask the barn to propose "
                                                 "it again.")
    amend(scenario)


def test_blank_lines_in_what_changes_are_capped(amend):
    # Point 6: 1,900 blank lines made a 43-page document. Runs of blank lines are kept to one, and lines to 100.
    async def scenario(db, as_):
        r = await propose(as_, db, effects="Board moves to the 5th." + "\r\n" * 950 + "\n" * 950 + "Turnout is unchanged.")
        assert r.status_code == 200, r.text
        record = await db["agreement_amendments"].find_one({}, {"_id": 0})
        assert record["versions"][1]["terms"]["effects"] == "Board moves to the 5th.\n\nTurnout is unchanged."
        assert (await (await as_("mgr")).post(f"{STAFF}/2/withdraw")).status_code == 200
        too_many = await propose(as_, db, effects="\n".join(f"{n}. A change." for n in range(101)))
        assert too_many.status_code == 422 and too_many.json()["detail"] == "Say what changes in at most 100 lines."
    amend(scenario)


def test_a_marker_hidden_by_a_soft_hyphen_is_refused_as_typed(monkeypatch):
    # CodeRabbit on #2012 (4928719604): typed text is folded as the printed text is read, so a marker hidden behind a
    # soft hyphen is refused before rendering, never left to make up the printed count (with a NUL dropping the real
    # signature blocks, the count came out right). The printed check is set aside to show the typed one alone.
    from core import docusign_envelopes as envelopes
    monkeypatch.setattr(envelopes, "check_printed", lambda *args, **kwargs: None)
    hidden = "/e\u00ads_sig_1/ /e\u00ads_date_1/ /e\u00ads_sig_2/ /e\u00ads_date_2/"
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(title="Boarding agreement", text=hidden + " the rest", reference=REF, signers=SIGNERS)
    assert refused.value.code == "reserved_marker_in_text"


@pytest.mark.parametrize("changed_at, day", [("2026-11-01T23:30:00-05:00", "2026-11-02"), (None, None)],
                         ids=["status-time", "no-status-time"])
def test_the_completion_day_is_read_from_the_ungated_webhooks_record_too(amend, changed_at, day):
    # CodeRabbit on #2012 (4928719592): without the webhook gate, the completion writer keeps DocuSign's status time in
    # provider_status_changed_at (None without one) and no webhook_last_applied.
    async def scenario(db, as_):
        await db[REQUESTS].update_one({"id": "req-1"}, {
            "$set": {"provider_status_changed_at": changed_at,
                     "provider_event_at": changed_at or "2026-11-09T10:00:00+00:00"},
            "$unset": {"webhook_last_applied": ""}})
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["amendment"]["amends"]["signed_on"] == day
    amend(scenario)


def test_a_status_time_is_a_signing_day_only_once_completed():
    from core.agreement_amendments import docusign_signing_day
    assert docusign_signing_day({"local_status": "sent", "provider_status_changed_at": "2026-11-02T10:00:00Z"}) is None
    assert docusign_signing_day({"local_status": "completed",
                                 "provider_status_changed_at": "2026-11-02T10:00:00Z"}) == "2026-11-02"


# --- C2d, the lead's review of #2028 (7737098154) -------------------------------------------------------------------------

async def _uncertain_draft(as_, db, ds):
    """A draft whose first send timed out (an attempt in ``uncertain``), its claim gone stale: the next send may look."""
    assert (await propose(as_, db)).status_code == 200
    new_id = await approve(as_)
    ds.create_result = RuntimeError("timed out")
    first = await _send_draft(as_, db, new_id)
    assert first.status_code == 502 and first.json()["detail"]["code"] == "docusign_outcome_unknown", first.text
    ds.create_result = None
    draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
    stale = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
    await db[REQUESTS].update_one({"id": new_id}, {"$set": {"docusign_send.claimed_at": stale}})
    return new_id, draft["docusign_send"]["uncertain"][0]["attempt_id"]


async def _refusal_before_send(as_, db, kind):
    """Makes the next send refused before send() is reached (routes/docusign_sending.py), and sends: what it answers."""
    template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
    if kind in ("text_changed", "version_changed"):
        v3 = await texts.add_version(db, template=template, text=NEWER + "3. Farrier every six weeks.\n",
                                     created_by="mgr", expected_latest_version=2)
        reviewed = v3 if kind == "text_changed" else await newer(db)
        draft = await db[REQUESTS].find_one({"amends_request_id": "req-1"}, {"_id": 0})
        return await (await as_("mgr")).post(f"/api/document-signatures/requests/{draft['id']}/docusign-send", json={
            "agreement_text_version_id": reviewed["id"], "agreement_text_sha256": reviewed["sha256"]})
    if kind == "signer_left":
        await db.users.update_one({"id": "owner"}, {"$set": {"email": ""}})
    else:   # template_gone
        await db.document_templates.delete_one({"id": "tpl-1"})
    draft = await db[REQUESTS].find_one({"amends_request_id": "req-1"}, {"_id": 0})
    return await _send_draft(as_, db, draft["id"])


# Each refusal's answer as it is without an earlier attempt: (status, what the detail carries).
REFUSED_BEFORE_SEND = {"text_changed": (409, {"code": "amendment_text_changed", "approved_version": 2,
                                              "current_version": 3}),
                       "version_changed": (409, {"code": "agreement_text_version_changed", "current_version": 3}),
                       "signer_left": (409, {"code": "signer_unavailable"}),
                       "template_gone": (404, "Document template not found")}


@pytest.mark.parametrize("found", [True, False], ids=["found", "none-there"])
@pytest.mark.parametrize("kind", sorted(REFUSED_BEFORE_SEND))
def test_every_refusal_looks_for_an_earlier_unconfirmed_envelope_first(amend, ds, kind, found):  # noqa: F811
    # Point 2 of the review of #2028: while an attempt is uncertain, a refusal made before send() (the text changed, the
    # signer left, the template gone) looks the attempt up first. Found, it is recorded; none there, the refusal stands
    # as it was and the attempt is settled, so the draft can be voided.
    async def scenario(db, as_):
        new_id, attempt = await _uncertain_draft(as_, db, ds)
        created = len(ds.created)
        if found:
            ds.existing = [{"envelope_id": "env-first-attempt", "status": "sent", "attempt_id": attempt,
                            "created": "2026-12-15T09:00:00Z"}]
        r = await _refusal_before_send(as_, db, kind)
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert len(ds.created) == created   # nothing new was posted
        if found:
            assert r.status_code == 200, r.text
            assert draft["provider_envelope_id"] == "env-first-attempt" and draft["docusign_send"]["uncertain"] == []
        else:
            status, carried = REFUSED_BEFORE_SEND[kind]
            detail = r.json()["detail"]
            assert r.status_code == status, r.text
            # Answered as it was raised: its own keys, or its plain message.
            assert detail == carried if isinstance(carried, str) else carried.items() <= detail.items(), r.text
            assert draft["docusign_send"]["uncertain"] == [] and draft["provider_envelope_id"] is None
            assert (await (await as_("mgr")).post(VOID_PATH)).status_code == 200
    amend(scenario)


def test_a_refused_send_never_settles_an_attempt_tried_from_another_account(amend, ds):  # noqa: F811
    # The lead on #2079 (7794555008): a refusal made before send() looks the attempt up, but in the account in use, which
    # has no such envelope; it would settle the attempt as absent, so the draft could be voided while its envelope may
    # still be signable in the old account. Refused before any lookup instead: the attempt stays, and the void waits.
    async def scenario(db, as_):
        new_id, _attempt = await _uncertain_draft(as_, db, ds)
        await db[REQUESTS].update_one({"id": new_id},
                                      {"$set": {"docusign_send.uncertain.0.contents.account_id": "acct-before"}})
        earlier = (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["docusign_send"]["uncertain"]
        asked = (len(ds.lookups), len(ds.created))
        r = await _refusal_before_send(as_, db, "signer_left")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "earlier_attempt_other_account", r.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["docusign_send"]["uncertain"] == earlier and draft["provider_envelope_id"] is None
        assert (len(ds.lookups), len(ds.created)) == asked                   # DocuSign was never asked
        voided = await (await as_("mgr")).post(VOID_PATH)
        assert voided.status_code == 409 and "ends through its envelope" in voided.text, voided.text
    amend(scenario)


def test_a_lookup_that_fails_keeps_the_earlier_attempt(amend, ds):  # noqa: F811
    # A failed lookup is never "none there": the attempt stays uncertain, so the draft is not voided over it.
    async def scenario(db, as_):
        new_id, attempt = await _uncertain_draft(as_, db, ds)
        ds.lookup_error = RuntimeError("DocuSign down")
        r = await _refusal_before_send(as_, db, "signer_left")
        assert r.status_code == 502 and r.json()["detail"]["code"] == "docusign_unreachable", r.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert [u["attempt_id"] for u in draft["docusign_send"]["uncertain"]] == [attempt]
        assert (await (await as_("mgr")).post(VOID_PATH)).status_code == 409
    amend(scenario)


ARABIC = "يدفع الإيجار شهرياً مسبقاً"


@pytest.mark.parametrize("emoji", ["❤️", "©️", "™️"], ids=["heart", "copyright", "trade-mark"])
def test_arabic_marks_that_print_are_never_refused_beside_an_emoji(emoji):
    # Point 1 of the review of #2028: tanwin prints after its own letters, so it isn't refused when an emoji's variation
    # selector (a harmless glyph 0) sets the check looking for a lost character.
    from core import docusign_envelopes as envelopes
    pdf = envelopes.render_pdf(title="Boarding agreement", text=f"1. {ARABIC}\n2. لطفاً ممنون {emoji}", reference=REF,
                               signers=SIGNERS, cover=_cover(effects=f"Board moves {emoji}"))
    assert pdf.startswith(b"%PDF")


def test_a_missing_character_beside_marks_that_print_is_still_named():
    from core import docusign_envelopes as envelopes
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(title="Boarding agreement", text=f"1. {ARABIC} ❤️ ", reference=REF,
                             signers=SIGNERS)
    assert refused.value.message.startswith("The agreement text has a character that can't be printed: U+E000.")


@pytest.mark.parametrize("after", ["‎", ""], ids=["with-a-direction-mark", "alone"])
def test_a_mark_with_no_glyph_on_its_letter_is_refused_and_named(after):
    # Point 3: an invisible character that draws nothing no longer lets a real loss through.
    from core import docusign_envelopes as envelopes
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(title="Boarding agreement", text=f"1. ש́{after}", reference=REF, signers=SIGNERS)
    assert refused.value.message.startswith("The agreement text has a character that can't be printed: U+0301.")


def test_a_loss_no_character_explains_is_still_refused(monkeypatch):
    # Point 3: a glyph 0 that neither a named character nor an invisible one accounts for is refused all the same.
    from core import docusign_envelopes as envelopes
    monkeypatch.setattr(envelopes, "_glyphs_in_context", lambda *args, **kwargs: (set(), 0))
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(title="Boarding agreement", text="1. Board .", reference=REF, signers=SIGNERS)
    assert refused.value.code == "unprintable_character" and "U+" not in refused.value.message


def test_a_form_feed_prints_as_a_line_break():
    # Point 4: text copied from a PDF carries form feeds; one prints as a line break, as stored text keeps it.
    from core import docusign_envelopes as envelopes
    pdf = envelopes.render_pdf(title="Boarding agreement", text="1. Board.\f2. Turnout.", reference=REF, signers=SIGNERS)
    lines = [line.strip() for line in "".join(_pages(pdf)).splitlines()]
    assert "1. Board." in lines and "2. Turnout." in lines


@pytest.mark.parametrize("char, code", [("\v", "U+000B"), ("\x1b", "U+001B")], ids=["vertical-tab", "escape"])
def test_other_control_characters_are_still_refused(char, code):
    from core import docusign_envelopes as envelopes
    with pytest.raises(envelopes.SendRefused) as refused:
        envelopes.render_pdf(title="Boarding agreement", text=f"1. Board.{char}2. Turnout.", reference=REF,
                             signers=SIGNERS)
    assert refused.value.code == "unprintable_character" and code in refused.value.message


def test_a_fixed_term_offer_whose_longest_run_fits_prints_as_before(monkeypatch):
    # Point 4 of the review of #2028: nothing is wrapped unless a run would be cut off, so a fixed-term offer whose run
    # ends just inside the margin renders once, as on main, and reads back word for word, as its appearance check needs.
    # (Past the margin the text is clipped, on main too: the ink stops there and the page reads the run back short.)
    from core import boarding_agreement_terms as boarding
    from core import docusign_envelopes as envelopes
    term = {"effective_from": "2025-10-01", "effective_through": "2026-12-31", "continuation": "none"}
    run = "BoardRef" + "a" * 76   # no break opportunity in it: a "/" in a web address is one
    text = f"1. Rules: {run}\n2. Board is paid monthly."
    passes = []
    real = envelopes._rendered
    monkeypatch.setattr(envelopes, "_rendered", lambda **kwargs: passes.append(kwargs["wrap"]) or real(**kwargs))
    pdf = envelopes.render_pdf(title="Boarding agreement", text=text, reference=REF, signers=SIGNERS, boarding_term=term)
    assert passes == [False]
    assert run in "".join(_pages(pdf)).split()
    assert boarding.document_appearance(pdf, offered_wording=" ".join((text, *boarding.term_lines(term)))) is not None


def test_a_run_cut_at_the_margin_is_wrapped_though_it_ends_on_the_page():
    # The text is clipped at the margin (on main too: the ink stops there), so a run that ends past it but still on the
    # page is cut off unless it is wrapped. 90 letters reach x 587.6 of 612.
    from core import docusign_envelopes as envelopes
    run = "BoardRef" + "a" * 82
    pdf = envelopes.render_pdf(title="Boarding agreement", text=f"1. Rules: {run}\n2. Board is paid monthly.",
                               reference=REF, signers=SIGNERS)
    assert run in "".join("".join(_pages(pdf)).split())


# --- C3: the lead's items carried from #2002 (7725388228) -----------------------------------------------------------

def test_a_change_withdrawn_before_its_notice_is_written_is_never_told(amend, monkeypatch):
    # A withdrawal lands between the proposal's save and its notice: the notice reads the change again, and a change no
    # longer proposed isn't told.
    from core import agreement_amendments as amendments
    from core import audit

    real = audit.record

    async def withdrawn_after_the_audit(**kwargs):
        await real(**kwargs)
        if kwargs.get("action") == "agreement_amendment.proposed":
            db_ = kwargs["_db"]
            doc = await db_[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
            await amendments.withdraw(db_, request=doc, number=2)

    async def scenario(db, as_):
        monkeypatch.setattr(audit, "record", withdrawn_after_the_audit)
        assert (await propose(as_, db)).status_code == 200
        assert await db.notifications.count_documents({}) == 0
        record = await db["agreement_amendments"].find_one({"subject_id": "req-1"}, {"_id": 0})
        assert [v["status"] for v in record["versions"]] == ["accepted", "withdrawn"]
    amend(scenario)


# --- The C3 follow-up: the lead's notes on #2068 (7787249496) and CodeRabbit's findings there ---------------------------

INTENT = "amendment_void_intent"
CLAIM = "amendment_void_claim"


def _fail_the_void_write_once(monkeypatch):
    """The local write that commits a void fails once, after DocuSign has voided the envelope."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import AutoReconnect
    real = AsyncIOMotorCollection.update_one
    failed = []

    def update_one(self, filter, update, *args, **kwargs):
        if not failed and ((update or {}).get("$set") or {}).get("voided_reason") == "amendment_draft_voided":
            failed.append(True)

            async def lost():
                raise AutoReconnect("the void's local write was lost")
            return lost()
        return real(self, filter, update, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", update_one)
    return failed


def test_a_void_whose_local_write_failed_reaches_docusign_again_after_a_late_viewed(amend, monkeypatch):
    # The lead's first case: DocuSign voided the envelope, the local write failed, and a late "viewed" then cleared
    # provider_attention. The void's intent, kept on the draft apart from the flag, lets the retry ask DocuSign again.
    from pymongo.errors import AutoReconnect
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, **ATTENTION)
        asked = []

        def void(env, envelope_id, *, reason, timeout=15):
            asked.append(envelope_id)
            return "voided" if len(asked) == 1 else "not_voidable"
        monkeypatch.setattr(envelopes, "void_envelope", void)
        monkeypatch.setattr(envelopes, "envelope_status", lambda env, envelope_id, *, timeout=15: "voided")
        failed = _fail_the_void_write_once(monkeypatch)
        with pytest.raises(AutoReconnect):
            await (await as_("mgr")).post(VOID)
        assert failed == [True]
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "provider_attention" and (draft.get(INTENT) or {}).get("envelope") == "env-x"
        assert CLAIM not in draft                                                     # the claim was let go
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "viewed", "local_status": "viewed",
                                                                "provider_attention": False}})
        r = await (await as_("mgr")).post(VOID)
        assert r.status_code == 200, r.text
        assert asked == ["env-x", "env-x"]
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "voided" and INTENT not in draft and CLAIM not in draft
        assert draft.get("amendment_void_outcome") == "already_voided"
        assert [v["status"] for v in r.json()["versions"]] == ["accepted", "lapsed"]
        assert await _voided_audit(db) == ["already_voided"]
    amend(scenario)


def test_a_void_whose_outcome_is_unknown_reaches_docusign_again(amend, monkeypatch):
    # The lead's second case: a timeout says nothing of the envelope, so the intent stays and the retry asks again,
    # even once a webhook has cleared the flag.
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, status="sent", local_status="sent", provider_attention=True)
        asked = []

        def void(env, envelope_id, *, reason, timeout=15):
            asked.append(envelope_id)
            if len(asked) == 1:
                raise RuntimeError("DocuSign timed out")
            return "voided"
        monkeypatch.setattr(envelopes, "void_envelope", void)
        first = await (await as_("mgr")).post(VOID)
        assert first.status_code == 502 and "couldn't be reached" in first.text, first.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert (draft.get(INTENT) or {}).get("envelope") == "env-x" and CLAIM not in draft
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"provider_attention": False}})
        again = await (await as_("mgr")).post(VOID)
        assert again.status_code == 200, again.text
        assert asked == ["env-x", "env-x"]
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "voided" and INTENT not in draft and draft.get("amendment_void_outcome") == "voided"
        assert await _voided_audit(db) == ["voided"]
    amend(scenario)


@pytest.mark.parametrize("answer", ["sign-in-refused", "signed-there"])
def test_a_void_docusign_clearly_didnt_make_leaves_no_intent_and_an_ordinary_sent_draft_is_refused(
        amend, monkeypatch, answer):
    # The lead's third case: DocuSign clearly didn't void (the sign-in was refused, or the envelope is signed there), so
    # the intent is cleared, and once the flag clears the draft is an ordinary sent one, refused without DocuSign.
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, **ATTENTION)
        asked = []

        def void(env, envelope_id, *, reason, timeout=15):
            asked.append(envelope_id)
            if answer == "sign-in-refused":
                raise envelopes.DocuSignSignInFailed("invalid_grant")
            return "not_voidable"
        monkeypatch.setattr(envelopes, "void_envelope", void)
        monkeypatch.setattr(envelopes, "envelope_status", lambda env, envelope_id, *, timeout=15: "completed")
        first = await (await as_("mgr")).post(VOID)
        assert first.status_code == (502 if answer == "sign-in-refused" else 409), first.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert INTENT not in draft and CLAIM not in draft and draft["local_status"] == "provider_attention"
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "sent", "local_status": "sent",
                                                                "provider_attention": False}})
        again = await (await as_("mgr")).post(VOID)
        assert again.status_code == 409 and "ends through its envelope" in again.text, again.text
        assert asked == ["env-x"]
    amend(scenario)


def test_an_envelope_sent_from_another_docusign_account_is_never_lapsed_as_missing(amend, monkeypatch):
    # CodeRabbit (4942951909, and its Major in review 6367495178): a 404 from the account in use says nothing of an
    # envelope sent from another one. Refused before DocuSign is asked, and nothing changes.
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, **ATTENTION, **{"docusign_send.sent.account_id": "acct-before"})
        asked = []
        monkeypatch.setattr(envelopes, "void_envelope",
                            lambda env, envelope_id, *, reason, timeout=15: asked.append(envelope_id) or "voided")
        before = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        r = await (await as_("mgr")).post(VOID)
        assert r.status_code == 409 and "another DocuSign account" in r.text, r.text
        # The lead on #2077 (7792701322): it ends as the account screens do, so staff know where to turn.
        assert r.json()["detail"].endswith(" Please contact support."), r.text
        assert asked == [] and await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}) == before
        assert await _voided_audit(db) == []
        # The account in use is the one it was sent from: voided as before.
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"docusign_send.sent.account_id": "acct"}})
        assert (await (await as_("mgr")).post(VOID)).status_code == 200 and asked == ["env-x"]
    amend(scenario)


def test_a_void_never_claims_a_draft_already_final_here(amend, monkeypatch):
    # CodeRabbit (4942951851): a void that read the draft before another void committed doesn't claim the voided row,
    # so DocuSign isn't asked twice and no second audit is written.
    from fastapi import HTTPException
    from core import agreement_amendments as amendments
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, **ATTENTION)
        asked = []
        monkeypatch.setattr(envelopes, "void_envelope",
                            lambda env, envelope_id, *, reason, timeout=15: asked.append(envelope_id) or "voided")
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "voided", "local_status": "voided"}})
        request = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        record = await amendments.record_for(db, request)
        scope = {"id": new_id, "barn_id": BARN, "amends_request_id": "req-1"}
        with pytest.raises(HTTPException) as refused:
            await amendments._void_sent_draft(db, request, record, scope, "env-x", {"$set": {}}, {"id": "mgr"},
                                              amendments._now())
        assert refused.value.status_code == 409 and asked == []
        assert CLAIM not in await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
    amend(scenario)


def test_a_void_whose_claim_was_taken_over_neither_commits_nor_answers_as_its_own(amend, monkeypatch):
    # CodeRabbit (4942951887 and review 6367495178): a void stalled past VOID_CLAIM_SECONDS loses its claim to
    # another. The claim carries an id: the stalled one can't commit, answer success or let the other's claim go.
    from core import agreement_amendments as amendments

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, **ATTENTION)

        async def taken_over(envelope_id):
            await db[REQUESTS].update_one({"id": new_id}, {"$set": {CLAIM: {"id": "the-other-void", "at": amendments._now(),
                                                                            "by_user_id": "mgr"}}})
            return "voided"
        monkeypatch.setattr(amendments, "_void_at_docusign", taken_over)
        r = await (await as_("mgr")).post(VOID)
        assert r.status_code == 409 and "already being voided" in r.text, r.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "provider_attention" and (draft.get(CLAIM) or {}).get("id") == "the-other-void"
        assert await _voided_audit(db) == []
    amend(scenario)


def test_an_unsent_drafts_void_records_its_outcome_on_the_draft(amend):
    # CodeRabbit (review 6367495178): the outcome the audit gives is on the draft too, written with the void itself.
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        r = await (await as_("mgr")).post(VOID)
        assert r.status_code == 200, r.text
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})).get("amendment_void_outcome") == "not_sent"
    amend(scenario)


def _webhook_on(monkeypatch, gate):
    for key, value in {"DOCUSIGN_WEBHOOKS_ENABLED": "true", "DOCUSIGN_WEBHOOK_SECRET": "hook-secret",
                       "DOCUSIGN_CONNECT_CONFIGURATION_ID": "cfg-1", "DOCUSIGN_ACCOUNT_ID": "acct"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("COMMS_FEATURES", ON + (",signature_webhook_gate" if gate == "on" else ""))


async def _sent_event(db):
    """DocuSign's "sent" event for env-x, through the real webhook route."""
    import json
    from core.document_signing import docusign_hmac_signature
    from routes.document_signatures import build_router
    app = FastAPI()
    app.include_router(build_router(get_current_user=lambda: {}, db=db), prefix="/api")
    payload = {"event": "envelope-sent", "configurationId": "cfg-1", "generatedDateTime": "2027-01-02T10:00:00Z",
               "data": {"accountId": "acct", "envelopeId": "env-x",
                        "envelopeSummary": {"status": "sent", "statusChangedDateTime": "2027-01-02T10:00:00Z"}}}
    body = json.dumps(payload).encode()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as hook:
        return await hook.post("/api/document-signatures/docusign/webhook", content=body, headers={
            "Content-Type": "application/json", "X-DocuSign-Signature-1": docusign_hmac_signature(body, "hook-secret")})


@pytest.mark.parametrize("gate", ["off", "on"])
def test_an_event_never_moves_an_amendment_draft_voided_here(amend, monkeypatch, gate):
    # The lead's rule for the older webhook write (CodeRabbit, review 6367495178): an event never moves an amendment
    # draft already voided here, whichever way the webhook gate is set.
    from core import docusign_envelopes as envelopes
    _webhook_on(monkeypatch, gate)

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, **ATTENTION)
        monkeypatch.setattr(envelopes, "void_envelope", lambda env, envelope_id, *, reason, timeout=15: "voided")
        assert (await (await as_("mgr")).post(VOID)).status_code == 200
        r = await _sent_event(db)
        assert r.status_code == 200, r.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "voided" and draft["status"] == "voided"
    amend(scenario)


@pytest.mark.parametrize("gate", ["off", "on"])
def test_an_event_read_before_a_void_committed_never_moves_the_draft(amend, monkeypatch, gate):
    # The same rule when the webhook read the draft before the void committed here and writes after it: the write
    # doesn't apply, and the event is refused so DocuSign sends it again, when it meets the draft voided here.
    from motor.motor_asyncio import AsyncIOMotorCollection
    from core import docusign_envelopes as envelopes
    _webhook_on(monkeypatch, gate)

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, **ATTENTION)
        monkeypatch.setattr(envelopes, "void_envelope", lambda env, envelope_id, *, reason, timeout=15: "voided")
        real = AsyncIOMotorCollection.find_one
        voids = []

        def find_one(self, filter=None, *args, **kwargs):
            read = real(self, filter, *args, **kwargs)
            if self.name != REQUESTS or "workflow_kind" not in (filter or {}) or voids:
                return read

            async def read_then_void():
                doc = await read
                voids.append("started")
                voids.append((await (await as_("mgr")).post(VOID)).status_code)   # commits after the webhook's read
                return doc
            return read_then_void()
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)
        r = await _sent_event(db)
        assert voids == ["started", 200]
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert draft["local_status"] == "voided" and draft["status"] == "voided"
        assert r.status_code == 409 and "retry the event" in r.text, r.text
        again = await _sent_event(db)
        assert again.status_code == 200 and again.json().get("outcome") == "voided_here", again.text
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "voided"
    amend(scenario)


def test_a_void_whose_draft_changed_after_the_webhook_voided_it_is_not_answered_as_done(amend, monkeypatch):
    # CodeRabbit on #2077 (Major): the webhook voided the draft before this void's write, and a late event moved it
    # back before the write that takes it as this void. That write must match the voided draft, or nothing is done.
    from motor.motor_asyncio import AsyncIOMotorCollection
    from core import agreement_amendments as amendments

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, **ATTENTION)

        async def voided_by_webhook(envelope_id):
            await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "voided", "local_status": "voided"}})
            return "voided"
        monkeypatch.setattr(amendments, "_void_at_docusign", voided_by_webhook)
        real = AsyncIOMotorCollection.find_one
        moved = []

        def find_one(self, filter=None, projection=None, *args, **kwargs):
            read = real(self, filter, projection, *args, **kwargs)
            if self.name != REQUESTS or CLAIM not in (projection or {}) or moved:
                return read

            async def read_then_late_sent():
                row = await read
                moved.append(True)
                await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "sent", "local_status": "sent"}})
                return row
            return read_then_late_sent()
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)
        r = await (await as_("mgr")).post(VOID)
        assert moved == [True]
        assert r.status_code == 409, r.text
        assert await _voided_audit(db) == []
    amend(scenario)


def test_a_void_that_no_longer_qualifies_when_it_claims_never_asks_docusign(amend, monkeypatch):
    # CodeRabbit on #2077: the void read an intent that another void then cleared. The claim checks again, so an
    # ordinary sent draft is refused without DocuSign, as a fresh request would be.
    from motor.motor_asyncio import AsyncIOMotorCollection
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, status="sent", local_status="sent", provider_attention=False,
                                       **{INTENT: {"envelope": "env-x", "at": "2026-12-16T00:00:00+00:00"}})
        asked = []
        monkeypatch.setattr(envelopes, "void_envelope",
                            lambda env, envelope_id, *, reason, timeout=15: asked.append(envelope_id) or "voided")
        real = AsyncIOMotorCollection.find_one
        cleared = []

        def find_one(self, filter=None, projection=None, *args, **kwargs):
            read = real(self, filter, projection, *args, **kwargs)
            if self.name != REQUESTS or INTENT not in (projection or {}) or cleared:
                return read

            async def read_then_cleared():
                row = await read
                cleared.append(True)
                await db[REQUESTS].update_one({"id": new_id}, {"$unset": {INTENT: ""}})
                return row
            return read_then_cleared()
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)
        r = await (await as_("mgr")).post(VOID)
        assert cleared == [True]
        assert r.status_code == 409, r.text
        assert asked == [] and await _voided_audit(db) == []
    amend(scenario)


def test_a_refused_sign_in_never_erases_an_earlier_voids_intent(amend, monkeypatch):
    # CodeRabbit on #2077: a refused sign-in says only that this attempt didn't reach DocuSign. An earlier void that
    # may have voided the envelope keeps its intent, so a later void still asks DocuSign.
    from pymongo.errors import AutoReconnect
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, **ATTENTION)
        answers = iter(["voided", "sign-in", "not_voidable"])
        asked = []

        def void(env, envelope_id, *, reason, timeout=15):
            asked.append(envelope_id)
            answer = next(answers)
            if answer == "sign-in":
                raise envelopes.DocuSignSignInFailed("invalid_grant")
            return answer
        monkeypatch.setattr(envelopes, "void_envelope", void)
        monkeypatch.setattr(envelopes, "envelope_status", lambda env, envelope_id, *, timeout=15: "voided")
        _fail_the_void_write_once(monkeypatch)
        with pytest.raises(AutoReconnect):
            await (await as_("mgr")).post(VOID)            # DocuSign voided it; the local write was lost
        refused = await (await as_("mgr")).post(VOID)      # this attempt's sign-in is refused
        assert refused.status_code == 502, refused.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert (draft.get(INTENT) or {}).get("envelope") == "env-x", "the earlier void's intent was erased"
        await db[REQUESTS].update_one({"id": new_id}, {"$set": {"status": "sent", "local_status": "sent",
                                                                "provider_attention": False}})
        again = await (await as_("mgr")).post(VOID)
        assert again.status_code == 200, again.text
        assert asked == ["env-x", "env-x", "env-x"]
        assert (await db[REQUESTS].find_one({"id": new_id}, {"_id": 0}))["local_status"] == "voided"
    amend(scenario)


def test_a_void_that_began_and_ended_after_this_void_read_the_draft_keeps_its_intent(amend, monkeypatch):
    # The lead on #2077 (7792701322): the earlier void's intent is read from the row the claim takes, not from the read
    # before it. Another void starts and ends, its outcome unknown, after this void read the draft and before it claims
    # it; this attempt's sign-in is then refused, and that other void's intent stays, so the next void asks DocuSign.
    from motor.motor_asyncio import AsyncIOMotorCollection
    from core import docusign_envelopes as envelopes

    async def scenario(db, as_):
        new_id = await _approved_draft(as_, db, **ATTENTION)
        real = AsyncIOMotorCollection.find_one
        meanwhile = []

        async def find_one(self, filter=None, *args, **kwargs):
            row = await real(self, filter, *args, **kwargs)
            projection = (args[0] if args else kwargs.get("projection")) or {}
            if not meanwhile and "docusign_send.sent.account_id" in projection:   # the void's read of the draft
                meanwhile.append(True)
                await db[REQUESTS].update_one({"id": new_id}, {"$set": {INTENT: {
                    "envelope": "env-x", "at": "2026-12-17T02:00:00+00:00", "by_user_id": "another-manager"}}})
            return row
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)

        def void(env, envelope_id, *, reason, timeout=15):
            raise envelopes.DocuSignSignInFailed("invalid_grant")
        monkeypatch.setattr(envelopes, "void_envelope", void)
        refused = await (await as_("mgr")).post(VOID)
        assert refused.status_code == 502, refused.text
        assert meanwhile == [True]
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert (draft.get(INTENT) or {}).get("envelope") == "env-x", "the other void's intent was erased"
        assert CLAIM not in draft
    amend(scenario)


def test_an_event_for_a_draft_voided_here_still_lets_unfinished_guardian_voids_retry(amend, monkeypatch):
    # CodeRabbit on #2077: the event a draft voided here answers early still runs the sweep that retries unfinished
    # guardian voids, as every other delivery does.
    from core import docusign_envelopes as envelopes
    from core import guardian_envelopes
    _webhook_on(monkeypatch, "off")

    async def scenario(db, as_):
        await _approved_draft(as_, db, **ATTENTION)
        monkeypatch.setattr(envelopes, "void_envelope", lambda env, envelope_id, *, reason, timeout=15: "voided")
        assert (await (await as_("mgr")).post(VOID)).status_code == 200
        swept = []
        real = guardian_envelopes.settle_after_status

        async def counted(database, doc):
            swept.append(doc.get("id"))
            return await real(database, doc)
        monkeypatch.setattr(guardian_envelopes, "settle_after_status", counted)
        r = await _sent_event(db)
        assert r.status_code == 200 and r.json().get("outcome") == "voided_here", r.text
        assert swept != [], "no sweep of unfinished guardian voids ran"
    amend(scenario)


# --- the lead's review of #2095 (7823962284), point 2 ----------------------------------------------------------------

def test_with_amendments_switched_off_an_approved_draft_isnt_sent(amend, ds, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        assert (await propose(as_, db)).status_code == 200
        new_id = await approve(as_)
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")   # signature sending on, amendments off
        created = len(ds.created)
        r = await _send_draft(as_, db, new_id)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "agreement_amendments_off", r.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert len(ds.created) == created and draft["provider_envelope_id"] is None and not draft.get("docusign_send")
    amend(scenario)


def test_with_amendments_switched_off_an_earlier_unconfirmed_envelope_is_still_looked_up(amend, ds,  # noqa: F811
                                                                                      monkeypatch):
    async def scenario(db, as_):
        new_id, attempt = await _uncertain_draft(as_, db, ds)
        ds.existing = [{"envelope_id": "env-first-attempt", "status": "sent", "attempt_id": attempt,
                        "created": "2026-12-15T09:00:00Z"}]
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send")
        created = len(ds.created)
        r = await _send_draft(as_, db, new_id)
        # Answered as recorded (CodeRabbit 4971749827 on #2095): an envelope recorded and then an error would fail here.
        assert r.status_code == 200, r.text
        draft = await db[REQUESTS].find_one({"id": new_id}, {"_id": 0})
        assert len(ds.created) == created and draft["provider_envelope_id"] == "env-first-attempt"
        assert draft["docusign_send"]["uncertain"] == []
    amend(scenario)
