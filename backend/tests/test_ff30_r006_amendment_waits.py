"""FF-30-R006: with the signed-copies switch on, an agreement's approved change takes effect only once its draft's signed
copy is verified, as a lease starts (core/docusign_signed_copies.rests_on_verified_copy, the one rule both read). Until
then its approval waits: no date, no signature time, and no second proposal. Its date is still the later of the date
proposed and the day it was signed, never the day it was checked. A change already in effect stays as it is, and with
either switch off nothing changes.

An agreement is amended only once its own signed copy is verified, by the same rule. A signed change whose copy could not
be checked would wait for good, so staff may void it. Its signer, or a minor's guardians, read where it stands on its
own card.

Real Mongo; DocuSign is faked (test_docusign_sending.py, test_ff30_r006_signed_copies.py)."""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pymongo
import pytest
from fastapi import FastAPI

import test_ff30_r009_agreement_amendments as adults
import test_ff30_r009_minor_amendments as minors
from core import agreement_amendments as amendments
from core import agreement_texts as texts
from core import docusign_envelopes as envelopes
from core import docusign_signed_copies as copies
from core import guardian_envelopes as fanout
from core import paperwork_review
from core import safeguarding
from core.account_memberships import MEMBERSHIP_COLLECTION
from core.document_signing import docusign_hmac_signature
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from routes.document_signatures import build_router
from test_docusign_sending import ds  # noqa: F401 - a fixture the two below use
from test_ff30_r006_signed_copies import FakeDocuSign, envelope, wire
from test_ff30_r009_agreement_amendments import amend  # noqa: F401 - a fixture
from test_ff30_r009_minor_amendments import minor  # noqa: F401 - a fixture

STAFF = "/api/document-signatures/requests/req-1/amendments"
ON = "docusign_send,agreement_amendments,signature_webhook_gate,docusign_signed_copies"
OFF = "docusign_send,agreement_amendments"
NOT_VERIFIED = [None, {"state": "pending", "attempts": 1}, {"state": "failed", "attempts": 5},
                {"state": "mismatch", "reason": "envelope_signers_mismatch"}]
NAMES = ["no-copy-yet", "pending", "failed", "mismatch"]
CHECKING = [(None, "checking"), ({"state": "pending", "attempts": 1}, "checking")]
ENDED = [({"state": "failed", "attempts": 5}, "not_checked"), ({"state": "mismatch"}, "not_checked")]


def day(n):
    return (adults.today_utc() + timedelta(days=n)).isoformat()


# Three days on, so a date taken from the check (today) or from the proposal (today) never passes for the signature's.
SIGNED_AT = day(3) + "T09:30:00+00:00"


async def approved(as_, db):
    """A change to take effect today, approved by its signer: the id of its draft."""
    assert (await adults.propose(as_, db, effective_from=day(0))).status_code == 200
    return await adults.approve(as_)


async def signed(db, draft_id, copy=None, at=SIGNED_AT):
    """DocuSign says the draft is completed; ``copy`` is where its signed copy stands."""
    await db[REQUESTS].update_one({"id": draft_id}, {"$set": {
        "status": "completed", "local_status": "completed", "provider_envelope_id": "env-x", "provider_event_at": at,
        **({copies.FIELD: copy} if copy else {})}})


async def send(as_, db, draft_id):
    """Sends the draft, on the newest text, through the real send: its row names the text, signers and account."""
    newest = await db[texts.COLLECTION].find_one({"template_id": "tpl-1"}, {"_id": 0}, sort=[("version", -1)])
    sent = await (await as_("mgr")).post(f"/api/document-signatures/requests/{draft_id}/docusign-send", json={
        "agreement_text_version_id": newest["id"], "agreement_text_sha256": newest["sha256"]})
    assert sent.status_code == 200, sent.text


async def switch_on(monkeypatch, db, *original):
    """Signed copies are checked from now on, and the agreement being changed has its own verified copy: req-1's, or
    for a minor's the guardian copies named."""
    monkeypatch.setenv("COMMS_FEATURES", ON)
    for row_id in original or ("req-1",):
        assert (await db[REQUESTS].update_one({"id": row_id}, {"$set": {copies.FIELD: {"state": "verified"}}})
                ).matched_count == 1


async def card(as_, who, request_id):
    """What this person's My Documents says of the change on its own card."""
    listed = await (await as_(who)).get("/api/owner-portal/documents")
    assert listed.status_code == 200, listed.text
    return next(d for d in listed.json()["documents"] if d["id"] == request_id)


async def void(as_, who="mgr"):
    return await (await as_(who)).post(f"{STAFF}/2/void-draft")


async def event(db, envelope_id, status, at="2027-01-02T10:00:00Z"):
    """DocuSign's event for an envelope, through the real webhook route (adults._webhook_on sets it up)."""
    app = FastAPI()
    app.include_router(build_router(get_current_user=lambda: {}, db=db), prefix="/api")
    body = json.dumps({"event": f"envelope-{status}", "configurationId": "cfg-1", "generatedDateTime": at, "data": {
        "accountId": "acct", "envelopeId": envelope_id,
        "envelopeSummary": {"status": status, "statusChangedDateTime": at}}}).encode()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as hook:
        heard = await hook.post("/api/document-signatures/docusign/webhook", content=body, headers={
            "Content-Type": "application/json", "X-DocuSign-Signature-1": docusign_hmac_signature(body, "hook-secret")})
    assert heard.status_code == 200 and heard.json()["matched"], heard.text


def why_not_amended(copy):
    """What staff, and whoever approves a change, read of an agreement whose own copy stands so."""
    ended = (copy or {}).get("state") in ("failed", "mismatch")
    return amendments.COPY_NOT_CHECKED if ended else amendments.COPY_BEING_CHECKED


async def why_not(as_, who):
    """What the staff screen says in place of Propose."""
    read = await (await as_(who)).get(STAFF)
    assert read.status_code == 200, read.text
    return read.json()["cannot_propose_because"]


async def change(as_, db):
    """The change as staff read it, and as it is stored after that read."""
    read = await (await as_("mgr")).get(STAFF)
    assert read.status_code == 200, read.text
    shown = next(v for v in read.json()["versions"] if v["number"] == 2)
    record = await db["agreement_amendments"].find_one({}, {"_id": 0})
    return shown, next(v for v in record["versions"] if v["number"] == 2)


def waits(shown, stored):
    assert (shown["status"], shown["effective_from_actual"], shown["signed_at"]) == ("accepted", None, None), shown
    assert stored["status"] == "accepted" and "effective_from_actual" not in stored and "signed_at" not in stored, stored


def in_effect(shown, stored, on=SIGNED_AT[:10], signed_at=SIGNED_AT):
    assert (shown["status"], shown["effective_from_actual"], shown["signed_at"]) == ("accepted", on, signed_at), shown
    assert (stored["effective_from_actual"], stored["signed_at"]) == (on, signed_at), stored


# ------------------------------------------------------------------ an adult's

@pytest.mark.parametrize("copy", NOT_VERIFIED, ids=NAMES)
def test_a_signed_change_waits_for_its_verified_copy_and_then_takes_effect_from_its_signature(
        amend, monkeypatch, copy):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await switch_on(monkeypatch, db)
        await signed(db, draft, copy)
        for _ in range(2):   # however often it is read
            waits(*await change(as_, db))
        await db[REQUESTS].update_one({"id": draft}, {"$set": {copies.FIELD: {"state": "verified"}}})
        for _ in range(2):   # settled by the next read, and the same at every read after it
            in_effect(*await change(as_, db))
    amend(scenario)


@pytest.mark.parametrize("copy", NOT_VERIFIED, ids=NAMES)
def test_while_a_signed_change_waits_no_other_is_proposed(amend, monkeypatch, copy):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await switch_on(monkeypatch, db)
        await signed(db, draft, copy)
        refused = await adults.propose(as_, db)
        ended = (copy or {}).get("state") in ("failed", "mismatch")
        assert refused.status_code == 409, refused.text
        assert refused.json().get("detail") == (amendments.CHANGE_NOT_CHECKED if ended else amendments.CHANGE_BEING_CHECKED)
        waits(*await change(as_, db))
        # Verified, it is the newest signed agreement, and the next change is proposed on it.
        await db[REQUESTS].update_one({"id": draft}, {"$set": {copies.FIELD: {"state": "verified"}}})
        stale = await adults.propose(as_, db)
        assert stale.status_code == 409 and "newest signed" in stale.text, stale.text
    amend(scenario)


@pytest.mark.parametrize("features", [OFF, OFF + ",docusign_signed_copies", OFF + ",signature_webhook_gate"],
                         ids=["both-off", "webhook-gate-off", "signed-copies-off"])
@pytest.mark.parametrize("copy", [None, {"state": "mismatch"}], ids=["no-copy", "mismatch"])
def test_with_either_switch_off_a_signed_change_takes_effect_as_before(amend, monkeypatch, features, copy):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        monkeypatch.setenv("COMMS_FEATURES", features)
        await signed(db, draft, copy)
        in_effect(*await change(as_, db))
    amend(scenario)


def test_the_copy_that_counts_is_the_drafts_own_never_the_agreements_it_changes(amend, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await switch_on(monkeypatch, db)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {copies.FIELD: {"state": "verified"}}})
        await signed(db, draft, {"state": "failed", "attempts": 5})
        waits(*await change(as_, db))
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {copies.FIELD: {"state": "mismatch"}}})
        await db[REQUESTS].update_one({"id": draft}, {"$set": {copies.FIELD: {"state": "verified"}}})
        in_effect(*await change(as_, db))
    amend(scenario)


@pytest.mark.parametrize("copy", NOT_VERIFIED, ids=NAMES)
def test_a_change_in_effect_before_the_switch_went_on_stays_in_effect(amend, monkeypatch, copy):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await signed(db, draft)
        in_effect(*await change(as_, db))
        await switch_on(monkeypatch, db)
        if copy:   # the hourly retry checks the copies completed before the switch went on
            await db[REQUESTS].update_one({"id": draft}, {"$set": {copies.FIELD: copy}})
        in_effect(*await change(as_, db))
        # It is signed and in effect, so nothing waits on this agreement: it is amended through the change.
        stale = await adults.propose(as_, db)
        assert stale.status_code == 409 and "newest signed" in stale.text, stale.text
    amend(scenario)


@pytest.mark.parametrize("ends", ["voided", "declined", "expired"])
def test_a_draft_that_ends_unsigned_still_lapses_with_the_switch_on(amend, monkeypatch, ends):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await switch_on(monkeypatch, db)
        await db[REQUESTS].update_one({"id": draft}, {"$set": {"status": ends, "local_status": ends}})
        shown, _ = await change(as_, db)
        assert (shown["status"], shown["lapsed_because"]) == ("lapsed", ends), shown
    amend(scenario)


async def completed_at_docusign(monkeypatch, db, draft, found="completed"):
    """The sent draft is reported completed, and DocuSign holds its envelope (``found`` is the status it reads there).
    Returns the row and DocuSign's fake, which counts what it was asked."""
    await db[REQUESTS].update_one({"id": draft}, {"$set": {
        "status": "completed", "local_status": "completed", "provider_event_at": SIGNED_AT}})
    row = await db[REQUESTS].find_one({"id": draft}, {"_id": 0})
    signers = [{"recipientId": str(n), "routingOrder": str(s["routing_order"]), "status": "completed",
                "signedDateTime": SIGNED_AT} for n, s in enumerate(row["docusign_send"]["sent"]["signers"], start=1)]
    docusign, _store = wire(monkeypatch, FakeDocuSign(envelope_json=envelope(
        draft, envelopeId=row["provider_envelope_id"], status=found, recipients={"signers": signers})))
    await copies.mark_pending(db, row)
    return row, docusign


@pytest.mark.parametrize("other", ["mode", "account"])
def test_a_change_sent_from_another_docusign_mode_or_account_is_held_never_failed(amend, monkeypatch, other):  # noqa: F811
    # Its copy is read only from the mode and account that sent it, so the change waits until those are in use again.
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await send(as_, db, draft)
        await switch_on(monkeypatch, db)
        sent_from = "docusign_send.sent.mode" if other == "mode" else "docusign_send.sent.account_id"
        ours = (await db[REQUESTS].find_one({"id": draft}, {"_id": 0}))["docusign_send"]["sent"][sent_from.split(".")[-1]]
        await db[REQUESTS].update_one({"id": draft}, {"$set": {
            sent_from: "live" if other == "mode" else "acct-elsewhere"}})
        row, docusign = await completed_at_docusign(monkeypatch, db, draft)
        now = datetime.now(timezone.utc)
        for days in (0, 2, 4):   # however often it is tried
            assert await copies.fetch_and_verify(db, row, now=now + timedelta(days=days)) == copies.PENDING
        kept = (await db[REQUESTS].find_one({"id": draft}, {"_id": 0}))[copies.FIELD]
        assert (kept["state"], kept["last_error"], kept["attempts"]) == (
            copies.PENDING, f"docusign_{other}_changed", 0), kept
        assert docusign.calls == []
        waits(*await change(as_, db))
        refused = await void(as_)   # and staff can't end it meanwhile
        assert (refused.status_code, refused.json().get("detail")) == (409, amendments.DRAFT_BEING_CHECKED)
        await db[REQUESTS].update_one({"id": draft}, {"$set": {sent_from: ours}})
        assert await copies.fetch_and_verify(db, row, now=now + timedelta(days=6)) == copies.VERIFIED
        in_effect(*await change(as_, db))
    amend(scenario)


@pytest.mark.parametrize("found, reached", [("completed", "verified"), ("sent", "mismatch")])
def test_the_check_itself_is_what_a_sent_change_waits_for(amend, monkeypatch, found, reached):  # noqa: F811
    # Through the real send and the real check: what DocuSign holds is read, compared with what was sent, and stored.
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await send(as_, db, draft)
        await switch_on(monkeypatch, db)
        row, _ = await completed_at_docusign(monkeypatch, db, draft, found)
        waits(*await change(as_, db))
        assert await copies.fetch_and_verify(db, row) == reached
        if reached == "verified":
            in_effect(*await change(as_, db))
        else:
            waits(*await change(as_, db))
    amend(scenario)


# ------------------------------------------------------------------ an agreement whose own copy isn't verified

@pytest.mark.parametrize("copy", NOT_VERIFIED, ids=NAMES)
def test_an_agreement_is_amended_only_once_its_own_signed_copy_is_verified(amend, monkeypatch, copy):  # noqa: F811
    async def scenario(db, as_):
        monkeypatch.setenv("COMMS_FEATURES", ON)
        if copy:
            await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {copies.FIELD: copy}})
        ended = (copy or {}).get("state") in ("failed", "mismatch")
        why = amendments.COPY_NOT_CHECKED if ended else amendments.COPY_BEING_CHECKED
        read = (await (await as_("mgr")).get(STAFF)).json()
        assert (read["may_propose"], read["cannot_propose_because"]) == (False, why)
        refused = await adults.propose(as_, db)
        assert (refused.status_code, refused.json().get("detail")) == (409, why)
        assert await db["agreement_amendments"].count_documents({}) == 0
        await switch_on(monkeypatch, db)
        assert (await (await as_("mgr")).get(STAFF)).json()["may_propose"] is True
        assert (await adults.propose(as_, db)).status_code == 200
    amend(scenario)


@pytest.mark.parametrize("features", [OFF, OFF + ",docusign_signed_copies", OFF + ",signature_webhook_gate"],
                         ids=["both-off", "webhook-gate-off", "signed-copies-off"])
def test_with_either_switch_off_an_agreement_is_amended_as_before(amend, monkeypatch, features):  # noqa: F811
    async def scenario(db, as_):
        monkeypatch.setenv("COMMS_FEATURES", features)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {copies.FIELD: {"state": "mismatch"}}})
        assert (await (await as_("mgr")).get(STAFF)).json()["may_propose"] is True
        assert (await adults.propose(as_, db)).status_code == 200
        assert await adults.approve(as_)
    amend(scenario)


@pytest.mark.parametrize("copy", NOT_VERIFIED, ids=NAMES)
def test_a_change_proposed_before_the_switch_is_approved_only_once_the_agreements_copy_is_verified(
        amend, monkeypatch, copy):  # noqa: F811
    # The signer reads why, in the words staff read when they propose.
    async def scenario(db, as_):
        assert (await adults.propose(as_, db)).status_code == 200
        monkeypatch.setenv("COMMS_FEATURES", ON)
        if copy:
            await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {copies.FIELD: copy}})
        owner = await as_("owner")
        terms = (await owner.get(adults.SIGNER)).json()["terms_hash"]
        refused = await owner.post(f"{adults.SIGNER}/2/decision", json={"accept": True, "terms_hash": terms})
        assert (refused.status_code, refused.json().get("detail")) == (409, why_not_amended(copy))
        assert await db[REQUESTS].count_documents({"amends_request_id": "req-1"}) == 0
        await switch_on(monkeypatch, db)
        assert await adults.approve(as_)
    amend(scenario)


def test_a_change_is_declined_whatever_the_agreements_copy(amend, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        assert (await adults.propose(as_, db)).status_code == 200
        monkeypatch.setenv("COMMS_FEATURES", ON)
        owner = await as_("owner")
        terms = (await owner.get(adults.SIGNER)).json()["terms_hash"]
        declined = await owner.post(f"{adults.SIGNER}/2/decision", json={"accept": False, "terms_hash": terms})
        assert declined.status_code == 200, declined.text
        assert (await change(as_, db))[1]["status"] == "declined"
    amend(scenario)


# ------------------------------------------------------------------ ending a change whose copy could not be checked

@pytest.mark.parametrize("copy", [c for c, _ in ENDED], ids=["failed", "mismatch"])
def test_staff_end_a_signed_change_whose_copy_could_not_be_checked(amend, monkeypatch, copy):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await switch_on(monkeypatch, db)
        await signed(db, draft, copy)
        ended = await void(as_)
        assert ended.status_code == 200, ended.text
        row = await db[REQUESTS].find_one({"id": draft}, {"_id": 0})
        assert (row["local_status"], row["status"], row["voided_by_user_id"]) == ("voided", "voided", "mgr")
        assert row["amendment_void_outcome"] == "signed_not_verified"
        shown, stored = await change(as_, db)
        assert (shown["status"], shown["lapsed_because"], shown["held"]) == ("lapsed", "voided", None), shown
        assert "effective_from_actual" not in stored
        audit = await db.audit_log.find_one({"action": "agreement_amendment.draft_voided"}, {"_id": 0})
        assert audit["metadata"]["docusign"] == "signed_not_verified"
        # The signed agreement stands, open to another proposal.
        assert (await adults.propose(as_, db)).status_code == 200
    amend(scenario)


@pytest.mark.parametrize("copy", [c for c, _ in CHECKING], ids=["no-copy-yet", "pending"])
def test_a_signed_change_still_being_checked_isnt_ended(amend, monkeypatch, copy):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await switch_on(monkeypatch, db)
        await signed(db, draft, copy)
        refused = await void(as_)
        assert (refused.status_code, refused.json().get("detail")) == (409, amendments.DRAFT_BEING_CHECKED)
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "completed"
        waits(*await change(as_, db))
    amend(scenario)


def test_a_change_in_effect_is_never_ended_by_a_copy_that_fails_later(amend, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await signed(db, draft)
        in_effect(*await change(as_, db))
        await switch_on(monkeypatch, db)
        await db[REQUESTS].update_one({"id": draft}, {"$set": {copies.FIELD: {"state": "mismatch"}}})
        refused = await void(as_)
        assert refused.status_code == 409 and "ends through its envelope" in refused.text, refused.text
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "completed"
        in_effect(*await change(as_, db))
    amend(scenario)


def test_with_the_switch_off_a_signed_change_isnt_ended_here(amend, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await signed(db, draft, {"state": "mismatch"})
        refused = await void(as_)
        assert refused.status_code == 409 and "ends through its envelope" in refused.text, refused.text
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "completed"
    amend(scenario)


def test_the_void_ends_only_a_draft_whose_copy_still_could_not_be_checked(amend, monkeypatch):  # noqa: F811
    # Read as "could not be checked", and verified by the time it is written: nothing is ended.
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await switch_on(monkeypatch, db)
        await signed(db, draft, {"state": "verified"})

        async def read_earlier(_db, _request, _version):
            return "not_checked"
        monkeypatch.setattr(amendments, "_held", read_earlier)
        refused = await void(as_)
        assert refused.status_code == 409 and "changed while it was being ended" in refused.text, refused.text
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "completed"
    amend(scenario)


# ------------------------------------------------------------------ what the person who signed it reads

@pytest.mark.parametrize("copy, says", CHECKING + ENDED, ids=NAMES)
def test_the_signers_own_card_says_a_change_they_signed_isnt_in_effect(amend, monkeypatch, copy, says):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await signed(db, draft, copy)
        assert "signed_change" not in await card(as_, "owner", draft)   # signed copies aren't being checked
        await switch_on(monkeypatch, db)
        assert (await card(as_, "owner", draft)).get("signed_change") == says
        assert "signed_change" not in await card(as_, "owner", "req-1")   # the agreement itself stands
        assert (await change(as_, db))[0]["held"] == says   # and staff read the same on the version
        # Verified, it says nothing, before anyone reads it on the staff side and after.
        await db[REQUESTS].update_one({"id": draft}, {"$set": {copies.FIELD: {"state": "verified"}}})
        assert "signed_change" not in await card(as_, "owner", draft)
        in_effect(*await change(as_, db))
        assert "signed_change" not in await card(as_, "owner", draft)
    amend(scenario)


@pytest.mark.parametrize("copy", [c for c, _ in ENDED], ids=["failed", "mismatch"])
def test_the_signers_own_card_says_lapsed_once_staff_end_the_change_they_signed(amend, monkeypatch, copy):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await switch_on(monkeypatch, db)
        await signed(db, draft, copy)
        assert (await void(as_)).status_code == 200
        shown = await card(as_, "owner", draft)
        assert (shown["status"], shown.get("signed_change")) == ("voided", "lapsed")
    amend(scenario)


def test_a_signer_who_now_reads_as_a_minor_still_reads_where_the_change_they_signed_stands(amend, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await switch_on(monkeypatch, db)
        await signed(db, draft, {"state": "mismatch"})
        await db.users.update_one({"id": "owner"}, {"$set": {"minor_status": "minor_13_to_17"}})
        assert (await card(as_, "owner", draft))["signed_change"] == "not_checked"
    amend(scenario)


def test_a_draft_voided_before_anyone_signed_says_nothing_of_a_signature(amend, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await switch_on(monkeypatch, db)
        assert (await void(as_)).status_code == 200
        shown = await card(as_, "owner", draft)
        assert shown["status"] == "voided" and "signed_change" not in shown, shown
    amend(scenario)


def test_a_change_in_effect_before_the_switch_says_nothing_on_the_signers_card(amend, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await signed(db, draft)
        in_effect(*await change(as_, db))
        await switch_on(monkeypatch, db)
        await db[REQUESTS].update_one({"id": draft}, {"$set": {copies.FIELD: {"state": "mismatch"}}})
        assert "signed_change" not in await card(as_, "owner", draft)
        assert (await change(as_, db))[0]["held"] is None
    amend(scenario)


def test_a_change_amended_since_isnt_ended(amend, monkeypatch):  # noqa: F811
    # Both were signed with the switch off, and nobody read the first before it went on. The newest signed agreement
    # rests on it, so it isn't staff's to end when its copy fails.
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await signed(db, draft, {"state": "mismatch"})
        row = await db[REQUESTS].find_one({"id": draft}, {"_id": 0})
        await db[REQUESTS].insert_one({**row, "id": "doc_req_next", "amends_request_id": draft,
                                       copies.FIELD: {"state": "verified"}})
        await switch_on(monkeypatch, db)
        refused = await void(as_)
        assert refused.status_code == 409 and "that amendment is signed" in refused.json().get("detail"), refused.text
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "completed"
    amend(scenario)


FARRIER = adults.NEWER + "3. Farrier every six weeks.\n"


async def propose_further(as_, db):
    """A change signed while copies weren't being checked, whose copy didn't match, with a further change to it
    proposed and not yet answered: the change's id, its amendment routes for staff and for the signer, and the
    terms."""
    draft = await approved(as_, db)
    await send(as_, db, draft)
    await db[REQUESTS].update_one({"id": draft}, {"$set": {
        "status": "completed", "local_status": "completed", "provider_event_at": SIGNED_AT,
        copies.FIELD: {"state": "mismatch"}}})
    template = await db.document_templates.find_one({"id": "tpl-1"}, {"_id": 0})
    v3 = await texts.add_version(db, template=template, text=FARRIER, created_by="mgr", expected_latest_version=2)
    staff = f"/api/document-signatures/requests/{draft}/amendments"
    proposed = await (await as_("mgr")).post(staff, json={
        "text_version_id": v3["id"], "text_sha256": v3["sha256"], "effective_from": adults.LATER,
        "effects": adults.EFFECTS})
    assert proposed.status_code == 200, proposed.text
    signer = f"/api/owner-portal/documents/{draft}/amendment"
    return draft, staff, signer, (await (await as_("owner")).get(signer)).json()["terms_hash"]


@pytest.mark.parametrize("further", ["unsent", "not-written", "sent"])
def test_a_change_isnt_ended_while_a_further_change_to_it_could_still_be_signed(amend, monkeypatch, further):  # noqa: F811
    async def scenario(db, as_):
        draft, staff, signer, terms = await propose_further(as_, db)
        write = amendments._put_draft
        if further == "not-written":   # the approval is saved, and writing its draft fails
            async def fails(*_args, **_kwargs):
                raise pymongo.errors.PyMongoError("down")
            monkeypatch.setattr(amendments, "_put_draft", fails)
        said = await (await as_("owner")).post(f"{signer}/2/decision", json={"accept": True, "terms_hash": terms})
        assert said.status_code == 200, said.text
        monkeypatch.setattr(amendments, "_put_draft", write)
        next_id = said.json()["new_request_id"]
        assert await db[REQUESTS].count_documents({"id": next_id}) == (0 if further == "not-written" else 1)
        if further == "sent":
            await send(as_, db, next_id)
        await switch_on(monkeypatch, db)
        refused = await void(as_)
        assert (refused.status_code, refused.json().get("detail")) == (409, amendments.FURTHER_CHANGE_OPEN)
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "completed"
        if further == "sent":   # it ends through its envelope
            await db[REQUESTS].update_one({"id": next_id}, {"$set": {"status": "declined", "local_status": "declined"}})
        else:
            assert (await (await as_("mgr")).post(f"{staff}/2/void-draft")).status_code == 200
        ended = await void(as_)
        assert ended.status_code == 200, ended.text
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "voided"
    amend(scenario)


@pytest.mark.parametrize("answer", ["withdrawn", "declined"])
def test_a_change_isnt_ended_while_a_further_change_to_it_waits_for_a_decision(amend, monkeypatch, answer):  # noqa: F811
    # Its signer couldn't approve it any more, so staff withdraw it first, or its signer declines it.
    async def scenario(db, as_):
        draft, staff, signer, terms = await propose_further(as_, db)
        await switch_on(monkeypatch, db)
        refused = await void(as_)
        assert (refused.status_code, refused.json().get("detail")) == (409, amendments.FURTHER_CHANGE_PROPOSED)
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "completed"
        if answer == "withdrawn":
            done = await (await as_("mgr")).post(f"{staff}/2/withdraw")
        else:
            done = await (await as_("owner")).post(f"{signer}/2/decision", json={"accept": False, "terms_hash": terms})
        assert done.status_code == 200, done.text
        ended = await void(as_)
        assert ended.status_code == 200, ended.text
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "voided"
    amend(scenario)


@pytest.mark.parametrize("further", ["proposed", "approved", "none"])
def test_a_change_docusign_no_longer_has_isnt_voided_under_a_further_change_either(amend, monkeypatch, further):  # noqa: F811
    # Copies not being checked and the webhook gate off: after the change was signed, a status this app doesn't know is
    # written over "completed", which opens the void of a sent draft. DocuSign has no such envelope any more.
    adults._webhook_on(monkeypatch, "off")
    asked = []
    monkeypatch.setattr(envelopes, "void_envelope", lambda env, envelope_id, *, reason, timeout=15: asked.append(
        envelope_id) or "not_voidable")
    monkeypatch.setattr(envelopes, "envelope_status", lambda env, envelope_id, *, timeout=15: "missing")

    async def scenario(db, as_):
        draft, staff, signer, terms = await propose_further(as_, db)
        if further == "approved":
            said = await (await as_("owner")).post(f"{signer}/2/decision", json={"accept": True, "terms_hash": terms})
            assert said.status_code == 200, said.text
        at_docusign = (await db[REQUESTS].find_one({"id": draft}))["provider_envelope_id"]
        await event(db, at_docusign, "deleted")
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "provider_attention"
        end = f"{staff}/2/void-draft" if further == "approved" else f"{staff}/2/withdraw"
        if further != "none":
            refused = await void(as_)
            assert (refused.status_code, refused.json().get("detail")) == (
                409, amendments.FURTHER_CHANGE_OPEN if further == "approved" else amendments.FURTHER_CHANGE_PROPOSED)
            assert asked == [] and (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "provider_attention"
        done = await (await as_("mgr")).post(end)   # staff end it first
        assert done.status_code == 200, done.text
        ended = await void(as_)
        assert ended.status_code == 200, ended.text
        assert asked == [at_docusign] and (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "voided"
    amend(scenario)


def test_a_further_change_isnt_approved_once_the_change_it_amends_was_ended(amend, monkeypatch):  # noqa: F811
    # A second guard; the void's own refusal (above) is what protects the signer. The row is ended by hand: a row written
    # before this change, when a void didn't look for a further one. With the webhook gate off, a status this app doesn't
    # know moved a signed change to provider_attention, and a void of an envelope DocuSign no longer had ended it here.
    async def scenario(db, as_):
        draft, _staff, signer, terms = await propose_further(as_, db)
        await switch_on(monkeypatch, db)
        await db[REQUESTS].update_one({"id": draft}, {"$set": {"status": "voided", "local_status": "voided"}})
        owner = await as_("owner")
        for features in (ON, OFF):   # whether or not copies are still being checked
            monkeypatch.setenv("COMMS_FEATURES", features)
            refused = await owner.post(f"{signer}/2/decision", json={"accept": True, "terms_hash": terms})
            assert (refused.status_code, refused.json().get("detail")) == (409, amendments.DECISION_NOT_SAVED)
        assert await db[REQUESTS].count_documents({"amends_request_id": draft}) == 0
        declined = await owner.post(f"{signer}/2/decision", json={"accept": False, "terms_hash": terms})
        assert declined.status_code == 200, declined.text
    amend(scenario)


@pytest.mark.parametrize("late", ["sent", "delivered", "deleted"])
def test_with_the_webhook_gate_on_a_late_event_leaves_a_signed_change_as_it_was(amend, monkeypatch, late):  # noqa: F811
    # "delivered" reads viewed here, and "deleted" is a status this app doesn't know.
    adults._webhook_on(monkeypatch, "on")

    async def scenario(db, as_):
        draft = await approved(as_, db)
        await send(as_, db, draft)
        at_docusign = (await db[REQUESTS].find_one({"id": draft}))["provider_envelope_id"]
        await event(db, at_docusign, "completed", at=SIGNED_AT)
        read = await change(as_, db)
        assert read[0]["effective_from_actual"] == SIGNED_AT[:10], read
        row = await db[REQUESTS].find_one({"id": draft})
        assert row["local_status"] == "completed"
        await event(db, at_docusign, late, at=day(4) + "T10:00:00Z")
        assert await db[REQUESTS].find_one({"id": draft}) == row
        assert await change(as_, db) == read
    amend(scenario)


def test_a_change_is_approved_as_before_when_a_late_event_moved_the_agreements_status(amend, monkeypatch):  # noqa: F811
    # The webhook gate off, a status this app doesn't know is written over "completed". Only a voided agreement refuses.
    adults._webhook_on(monkeypatch, "off")

    async def scenario(db, as_):
        assert (await adults.propose(as_, db)).status_code == 200
        await event(db, (await db[REQUESTS].find_one({"id": "req-1"}))["provider_envelope_id"], "deleted")
        assert (await db[REQUESTS].find_one({"id": "req-1"}))["local_status"] == "provider_attention"
        owner = await as_("owner")
        terms = (await owner.get(adults.SIGNER)).json()["terms_hash"]
        said = await owner.post(f"{adults.SIGNER}/2/decision", json={"accept": True, "terms_hash": terms})
        assert said.status_code == 200, said.text
        assert (await db[REQUESTS].find_one({"id": said.json()["new_request_id"]}))["local_status"] == "draft"
    amend(scenario)


@pytest.mark.parametrize("copy, said", [({"state": "pending", "attempts": 1}, "COPY_BEING_CHECKED"),
                                        ({"state": "mismatch"}, "COPY_NOT_CHECKED")], ids=["pending", "mismatch"])
def test_a_signer_among_barn_staff_is_told_they_signed_it_not_where_its_copy_stands(
        amend, monkeypatch, copy, said):  # noqa: F811
    # Behind the routes, as test_the_signer_never_proposes_their_own_change: they never propose it, however it stands.
    async def scenario(db, as_):
        await switch_on(monkeypatch, db)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {copies.FIELD: copy}})
        doc = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        signer = await db.users.find_one({"id": "owner"}, {"_id": 0})
        assert await amendments.proposal_refusal(db, doc, signer) == (
            "You signed this agreement, so another manager proposes its changes.")
        assert await amendments.proposal_refusal(db, doc, adults.MANAGER) == getattr(amendments, said)
    amend(scenario)


def test_the_hourly_check_passes_over_a_change_staff_ended(amend, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await switch_on(monkeypatch, db)
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {f"{copies.FIELD}.{copies.FOLLOWED_UP}": SIGNED_AT}})
        await signed(db, draft, {"state": "mismatch"})
        assert (await void(as_)).status_code == 200
        assert (await copies.retry_due(db))["selected"] == 0
    amend(scenario)


# ------------------------------------------------------------------ the paperwork review

async def release_review(db):
    """What the paperwork review says of the owner's release: req-1 was signed over a year ago, so only a change of it
    that is in effect makes it a match."""
    kind = {"document_type": "media_photo_release"}
    await db.document_templates.update_one({"id": "tpl-1"}, {"$set": {
        **kind, "required_for_roles": ["horse_owner"], "expires_after_days": 365}})
    await db[REQUESTS].update_many({}, {"$set": kind})
    await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"provider_status_changed_at": day(-400) + "T09:00:00+00:00"}})
    await db[MEMBERSHIP_COLLECTION].update_one(
        {"user_id": "owner", "barn_id": adults.BARN},
        {"$set": {"membership_status": "active", "role": "horse_owner"}}, upsert=True)
    found = await paperwork_review.review(db, barn_id=adults.BARN, subject_user_id="owner")
    item = next(i for i in found["items"] if i["document_type"] == "media_photo_release")
    return item["finding"], item["reason"]


OLD, CURRENT = ("gap", "completed_request_older_than_template_term"), ("match", "completed_on_current_version")


@pytest.mark.parametrize("copy", NOT_VERIFIED, ids=NAMES)
def test_the_paperwork_review_counts_a_signed_change_only_once_its_copy_is_verified(amend, monkeypatch, copy):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await signed(db, draft, copy)
        assert await release_review(db) == CURRENT   # the switch off: signed is enough, as before
        await switch_on(monkeypatch, db)
        assert await release_review(db) == OLD
        await db[REQUESTS].update_one({"id": draft}, {"$set": {copies.FIELD: {"state": "verified"}}})
        assert await release_review(db) == CURRENT
    amend(scenario)


def test_the_paperwork_review_still_counts_a_change_in_effect_before_the_switch(amend, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        draft = await approved(as_, db)
        await signed(db, draft, {"state": "mismatch"})
        in_effect(*await change(as_, db))
        await switch_on(monkeypatch, db)
        assert await release_review(db) == CURRENT
    amend(scenario)


# ------------------------------------------------------------------ a minor's: the guardian copy that counts

MOMS = fanout.child_id("req-1", "mom")   # the copy a minor's req-1 rests on (the fixture signs and counts it)


async def guardians_change(as_, db):
    """A minor's change, approved by a guardian and sent to both: the id of its draft."""
    assert (await minors.propose(as_, db, effective_from=day(0))).status_code == 200
    draft = (await minors.decide(as_, "mom")).json()["new_request_id"]
    sent = await (await as_("mgr")).post(f"/api/document-signatures/requests/{draft}/docusign-send", json={})
    assert sent.status_code == 200, sent.text
    return draft


async def copy_stands(db, draft, guardian, copy):
    await db[REQUESTS].update_one({"id": fanout.child_id(draft, guardian)}, {"$set": {copies.FIELD: copy}})


async def dads_copy_ended(db, draft):
    """Mom's signature counted, so the app voided dad's open copy at DocuSign. It has ended only once DocuSign's own
    "voided" event says so."""
    dad = {"id": fanout.child_id(draft, "dad")}
    row = await db[REQUESTS].find_one(dad, {"_id": 0})
    assert (row["local_status"], row[fanout.VOID_FIELD]["state"]) == ("sent", "voided"), row
    await db[REQUESTS].update_one(dad, {"$set": {"status": "voided", "local_status": "voided",
                                                 "provider_status": "voided"}})


@pytest.mark.parametrize("copy", NOT_VERIFIED, ids=NAMES)
def test_a_minors_change_signed_before_the_switch_and_read_after_waits_for_the_counted_copy(
        minor, monkeypatch, copy):  # noqa: F811
    # The consent was recorded on completion, with the switch off, and nobody read the change until it was on.
    async def scenario(db, as_):
        draft = await guardians_change(as_, db)
        await minors.sign_copy(db, draft, "mom", SIGNED_AT)
        assert (await db[REQUESTS].find_one({"id": draft}))["guardian_consent"]["guardian_user_id"] == "mom"
        await switch_on(monkeypatch, db, MOMS)
        if copy:
            await copy_stands(db, draft, "mom", copy)
        await copy_stands(db, draft, "dad", {"state": "verified"})   # not the copy that counts
        waits(*await change(as_, db))
        refused = await minors.propose(as_, db)
        ended = (copy or {}).get("state") in ("failed", "mismatch")
        assert refused.status_code == 409, refused.text
        assert refused.json().get("detail") == (amendments.CHANGE_NOT_CHECKED if ended else amendments.CHANGE_BEING_CHECKED)
        await copy_stands(db, draft, "mom", {"state": "verified"})
        in_effect(*await change(as_, db))
    minor(scenario)


def test_a_minors_change_signed_with_the_switch_on_waits_and_then_takes_effect(minor, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        draft = await guardians_change(as_, db)
        await switch_on(monkeypatch, db, MOMS)
        await minors.sign_copy(db, draft, "mom", SIGNED_AT)
        waits(*await change(as_, db))
        await copy_stands(db, draft, "mom", {"state": "verified"})
        child = await db[REQUESTS].find_one({"id": fanout.child_id(draft, "mom")}, {"_id": 0})
        await fanout.settle(db, collection=REQUESTS, child=child)   # as the check's follow-up does
        in_effect(*await change(as_, db))
    minor(scenario)


def test_a_minors_change_in_effect_is_dated_again_only_from_a_verified_copy(minor, monkeypatch):  # noqa: F811
    # Dad's copy counted and the change took effect. Mom's, completed earlier, was heard later and counts instead, but
    # nobody read the change until the switch was on: it stays in effect, dated as it was, until her copy is verified.
    async def scenario(db, as_):
        draft = await guardians_change(as_, db)
        later, earlier = day(5) + "T09:00:00+00:00", day(2) + "T09:00:00+00:00"
        await minors.sign_copy(db, draft, "dad", later)
        in_effect(*await change(as_, db), on=day(5), signed_at=later)
        await minors.sign_copy(db, draft, "mom", earlier)
        assert (await db[REQUESTS].find_one({"id": draft}))["guardian_consent"]["guardian_user_id"] == "mom"
        await switch_on(monkeypatch, db, MOMS)
        await copy_stands(db, draft, "mom", {"state": "pending", "attempts": 1})
        in_effect(*await change(as_, db), on=day(5), signed_at=later)
        # In effect, so it isn't waiting: the refusal is that a newer agreement is signed, not that one waits to be.
        refused = await minors.propose(as_, db)
        assert refused.status_code == 409 and "newest signed" in refused.text, refused.text
        await copy_stands(db, draft, "mom", {"state": "verified"})
        in_effect(*await change(as_, db), on=day(2), signed_at=earlier)
    minor(scenario)


@pytest.mark.parametrize("copy", NOT_VERIFIED, ids=NAMES)
def test_a_minors_agreement_is_amended_only_once_the_counted_copy_is_verified(minor, monkeypatch, copy):  # noqa: F811
    # Its consent counted with the switch off, so having one isn't enough.
    async def scenario(db, as_):
        monkeypatch.setenv("COMMS_FEATURES", ON)
        if copy:
            await copy_stands(db, "req-1", "mom", copy)
        await copy_stands(db, "req-1", "dad", {"state": "verified"})   # not the copy that counts
        ended = (copy or {}).get("state") in ("failed", "mismatch")
        refused = await minors.propose(as_, db)
        assert (refused.status_code, refused.json().get("detail")) == (
            409, amendments.COPY_NOT_CHECKED if ended else amendments.COPY_BEING_CHECKED)
        await switch_on(monkeypatch, db, MOMS)
        assert (await minors.propose(as_, db)).status_code == 200
    minor(scenario)


@pytest.mark.parametrize("copy", [c for c, _ in ENDED], ids=["failed", "mismatch"])
def test_staff_end_a_minors_change_whose_counted_copy_could_not_be_checked(minor, monkeypatch, copy):  # noqa: F811
    # Counted with the switch off, its consent never moves to a later copy, so it would wait for good.
    async def scenario(db, as_):
        draft = await guardians_change(as_, db)
        await minors.sign_copy(db, draft, "mom", SIGNED_AT)
        await switch_on(monkeypatch, db, MOMS)
        refused = await void(as_)   # still being checked
        assert (refused.status_code, refused.json().get("detail")) == (409, amendments.DRAFT_BEING_CHECKED)
        await copy_stands(db, draft, "mom", copy)
        assert (await card(as_, "mom", draft))["signed_change"] == "not_checked"
        await dads_copy_ended(db, draft)
        ended = await void(as_)
        assert ended.status_code == 200, ended.text
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "voided"
        shown, _ = await change(as_, db)
        assert (shown["status"], shown["lapsed_because"]) == ("lapsed", "voided"), shown
        assert (await card(as_, "mom", draft))["signed_change"] == "lapsed"
        # A later event for a copy doesn't bring it back.
        child = await db[REQUESTS].find_one({"id": fanout.child_id(draft, "mom")}, {"_id": 0})
        await fanout.settle(db, collection=REQUESTS, child=child)
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "voided"
        assert (await minors.propose(as_, db)).status_code == 200
    minor(scenario)


def test_a_minors_change_with_another_guardians_copy_still_out_isnt_ended(minor, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        draft = await guardians_change(as_, db)
        await minors.sign_copy(db, draft, "mom", SIGNED_AT)
        await switch_on(monkeypatch, db, MOMS)
        await copy_stands(db, draft, "mom", {"state": "mismatch"})
        # The app asked DocuSign to void dad's copy, and DocuSign hasn't said it is: a signature may still arrive.
        assert (await db[REQUESTS].find_one({"id": fanout.child_id(draft, "dad")}))["local_status"] == "sent"
        refused = await void(as_)
        assert (refused.status_code, refused.json().get("detail")) == (409, amendments.COPY_OUT)
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "completed"
    minor(scenario)


async def dad_signs_too(as_, db, monkeypatch, at, copy=None):
    """Mom's signature counted with the switch off and her copy doesn't match; dad's was made at ``at`` and heard after
    hers, and its copy stands as ``copy`` (verified, unless said). The draft's id, and dad's copy as it is stored."""
    draft = await guardians_change(as_, db)
    await minors.sign_copy(db, draft, "mom", SIGNED_AT)
    await switch_on(monkeypatch, db, MOMS)
    await copy_stands(db, draft, "mom", {"state": "mismatch"})
    await minors.sign_copy(db, draft, "dad", at)
    await copy_stands(db, draft, "dad", copy or {"state": "verified"})
    return draft, await db[REQUESTS].find_one({"id": fanout.child_id(draft, "dad")})


def test_a_minors_change_is_ended_only_while_the_same_copy_counts(minor, monkeypatch):  # noqa: F811
    # The void judged mom's copy, which doesn't match. Before it writes, dad's earlier signature is verified and counts
    # instead: the change rests on a verified copy now, so nothing is ended.
    async def scenario(db, as_):
        earlier = day(2) + "T09:00:00+00:00"
        draft, dads = await dad_signs_too(as_, db, monkeypatch, earlier, {"state": "pending", "attempts": 1})
        ended = amendments._require_copies_ended

        async def dads_counts_meanwhile(*args):
            await copy_stands(db, draft, "dad", {"state": "verified"})
            await copies._follow_up(db, dads)
            await ended(*args)
        monkeypatch.setattr(amendments, "_require_copies_ended", dads_counts_meanwhile)
        refused = await void(as_)
        assert refused.status_code == 409 and "changed while it was being ended" in refused.text, refused.text
        kept = await db[REQUESTS].find_one({"id": draft})
        assert (kept["local_status"], kept["guardian_consent"]["guardian_user_id"]) == ("completed", "dad")
        in_effect(*await change(as_, db), on=day(2), signed_at=earlier)
    minor(scenario)


def test_a_minors_change_isnt_ended_while_an_earlier_signature_is_still_being_checked(minor, monkeypatch):  # noqa: F811
    # Mom's was counted with the switch off and doesn't match. Dad signed before her and was heard later: verified, his
    # is the one that counts, so staff can't end the change while it is being checked.
    async def scenario(db, as_):
        draft = await guardians_change(as_, db)
        await minors.sign_copy(db, draft, "mom", SIGNED_AT)
        await switch_on(monkeypatch, db, MOMS)
        await copy_stands(db, draft, "mom", {"state": "mismatch"})
        earlier = day(2) + "T09:00:00+00:00"
        await minors.sign_copy(db, draft, "dad", earlier)
        refused = await void(as_)
        assert (refused.status_code, refused.json().get("detail")) == (409, amendments.SIGNATURE_BEING_CHECKED)
        await copy_stands(db, draft, "dad", {"state": "verified"})
        child = await db[REQUESTS].find_one({"id": fanout.child_id(draft, "dad")}, {"_id": 0})
        await fanout.settle(db, collection=REQUESTS, child=child)
        in_effect(*await change(as_, db), on=day(2), signed_at=earlier)
    minor(scenario)


def test_a_minors_change_isnt_ended_before_an_earlier_verified_signature_is_settled(minor, monkeypatch):  # noqa: F811
    # Verified, dad's counts once its follow-up has run. A void before that would lose a signature that counts.
    async def scenario(db, as_):
        earlier = day(2) + "T09:00:00+00:00"
        draft, dads = await dad_signs_too(as_, db, monkeypatch, earlier)
        refused = await void(as_)
        assert (refused.status_code, refused.json().get("detail")) == (409, amendments.SIGNATURE_BEING_CHECKED)
        await copies._follow_up(db, dads)
        assert (await db[REQUESTS].find_one({"id": draft}))["guardian_consent"]["guardian_user_id"] == "dad"
        in_effect(*await change(as_, db), on=day(2), signed_at=earlier)
    minor(scenario)


def test_a_minors_change_isnt_ended_before_a_failed_copy_ahead_of_a_verified_one_is_settled(minor, monkeypatch):  # noqa: F811
    # Mom's was counted with the switch off and doesn't match. Dad signed first, then the aunt, and both were heard
    # later. Only the first in order can count, so hers waits behind his: his failed, it counts once his is settled.
    async def scenario(db, as_):
        await minors.link(db, "aunt")
        first, second = day(2) + "T09:00:00+00:00", day(2) + "T10:00:00+00:00"
        draft, dads = await dad_signs_too(as_, db, monkeypatch, first, {"state": "pending", "attempts": 1})
        await minors.sign_copy(db, draft, "aunt", second)
        await copy_stands(db, draft, "aunt", {"state": "verified"})
        aunts = await db[REQUESTS].find_one({"id": fanout.child_id(draft, "aunt")}, {"_id": 0})
        await copies._follow_up(db, aunts)
        assert (await db[REQUESTS].find_one({"id": aunts["id"]}))[copies.FIELD][copies.FOLLOWED_UP]
        assert (await db[REQUESTS].find_one({"id": draft}))["guardian_consent"]["guardian_user_id"] == "mom"
        await copy_stands(db, draft, "dad", {"state": "failed"})
        refused = await void(as_)
        assert (refused.status_code, refused.json().get("detail")) == (409, amendments.SIGNATURE_BEING_CHECKED)
        await copies._follow_up(db, dads)
        assert (await db[REQUESTS].find_one({"id": draft}))["guardian_consent"]["guardian_user_id"] == "aunt"
        in_effect(*await change(as_, db), on=day(2), signed_at=second)
    minor(scenario)


def test_a_failed_copy_once_settled_doesnt_hold_a_minors_change(minor, monkeypatch):  # noqa: F811
    # Dad signed before mom, and his copy failed with no verified one behind it: once settled, staff can end the change.
    async def scenario(db, as_):
        draft, dads = await dad_signs_too(as_, db, monkeypatch, day(2) + "T09:00:00+00:00", {"state": "failed"})
        await copies._follow_up(db, dads)
        assert (await db[REQUESTS].find_one({"id": draft}))["guardian_consent"]["guardian_user_id"] == "mom"
        ended = await void(as_)
        assert ended.status_code == 200, ended.text
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "voided"
    minor(scenario)


def test_a_later_signature_once_settled_doesnt_hold_a_minors_change(minor, monkeypatch):  # noqa: F811
    # Dad signed after mom, so his never counts instead of hers: once that is settled, staff can end the change.
    async def scenario(db, as_):
        draft, dads = await dad_signs_too(as_, db, monkeypatch, day(5) + "T09:00:00+00:00")
        await copies._follow_up(db, dads)
        assert (await db[REQUESTS].find_one({"id": draft}))["guardian_consent"]["guardian_user_id"] == "mom"
        ended = await void(as_)
        assert ended.status_code == 200, ended.text
        assert (await db[REQUESTS].find_one({"id": draft}))["local_status"] == "voided"
    minor(scenario)


def test_a_minors_change_isnt_ended_while_an_earlier_signature_waits_to_be_settled_again(minor, monkeypatch):  # noqa: F811
    # The reports of who is withheld couldn't be read when dad's was followed up, so no signature counted then: his is
    # settled again once they can be.
    async def scenario(db, as_):
        earlier = day(2) + "T09:00:00+00:00"
        draft, dads = await dad_signs_too(as_, db, monkeypatch, earlier)
        real = safeguarding.guardian_notice_exception_periods

        async def unreadable(*_args, **_kwargs):
            raise pymongo.errors.PyMongoError("the reports couldn't be read")
        monkeypatch.setattr(safeguarding, "guardian_notice_exception_periods", unreadable)
        await copies._follow_up(db, dads)
        dads = await db[REQUESTS].find_one({"id": dads["id"]}, {"_id": 0})
        assert dads[copies.FIELD][copies.FOLLOWED_UP] and dads[fanout.WITHHELD_CHECK]["state"] == "unread", dads
        refused = await void(as_)
        assert (refused.status_code, refused.json().get("detail")) == (409, amendments.SIGNATURE_BEING_CHECKED)
        monkeypatch.setattr(safeguarding, "guardian_notice_exception_periods", real)
        await fanout.settle(db, collection=REQUESTS, child=dads)
        assert (await db[REQUESTS].find_one({"id": draft}))["guardian_consent"]["guardian_user_id"] == "dad"
        in_effect(*await change(as_, db), on=day(2), signed_at=earlier)
    minor(scenario)


def test_a_signature_that_arrives_while_staff_end_a_change_isnt_lost(minor, monkeypatch):  # noqa: F811
    # Signed with the switch on: mom's copy doesn't match, so no signature counts yet. The void has read that when dad's
    # signature arrives: his may be the one that counts, so it is checked first and the change isn't ended.
    async def scenario(db, as_):
        later = day(5) + "T09:00:00+00:00"
        draft = await guardians_change(as_, db)
        await switch_on(monkeypatch, db, MOMS)
        await minors.sign_copy(db, draft, "mom", SIGNED_AT)
        await copy_stands(db, draft, "mom", {"state": "mismatch"})
        ended = amendments._require_copies_ended

        async def dad_signs_meanwhile(*args):
            await minors.sign_copy(db, draft, "dad", later)
            await ended(*args)
        monkeypatch.setattr(amendments, "_require_copies_ended", dad_signs_meanwhile)
        refused = await void(as_)
        assert (refused.status_code, refused.json().get("detail")) == (409, amendments.SIGNATURE_BEING_CHECKED)
        await copy_stands(db, draft, "dad", {"state": "verified"})
        child = await db[REQUESTS].find_one({"id": fanout.child_id(draft, "dad")}, {"_id": 0})
        await fanout.settle(db, collection=REQUESTS, child=child)
        assert (await db[REQUESTS].find_one({"id": draft}))["guardian_consent"]["guardian_user_id"] == "dad"
        in_effect(*await change(as_, db), on=day(5), signed_at=later)
    minor(scenario)


@pytest.mark.parametrize("copy", NOT_VERIFIED, ids=NAMES)
def test_a_guardian_reads_why_a_change_proposed_before_the_switch_isnt_approved(minor, monkeypatch, copy):  # noqa: F811
    async def scenario(db, as_):
        assert (await minors.propose(as_, db)).status_code == 200
        monkeypatch.setenv("COMMS_FEATURES", ON)
        if copy:
            await copy_stands(db, "req-1", "mom", copy)
        refused = await minors.decide(as_, "dad")
        assert (refused.status_code, refused.json().get("detail")) == (409, why_not_amended(copy))
        assert await db[REQUESTS].count_documents({"amends_request_id": "req-1"}) == 0
        await copy_stands(db, "req-1", "mom", {"state": "verified"})
        assert (await minors.decide(as_, "dad")).status_code == 200
    minor(scenario)


@pytest.mark.parametrize("copy, said", [({"state": "pending", "attempts": 1}, "COPY_BEING_CHECKED"),
                                        ({"state": "mismatch"}, "COPY_NOT_CHECKED")], ids=["pending", "mismatch"])
def test_a_manager_who_is_a_verified_guardian_reads_that_another_manager_proposes(
        minor, monkeypatch, copy, said):  # noqa: F811
    async def scenario(db, as_):
        await minors.link(db, "mgr2")
        await switch_on(monkeypatch, db, MOMS)
        await copy_stands(db, "req-1", "mom", copy)
        assert await why_not(as_, "mgr2") == amendments.DECIDER_PROPOSES
        assert await why_not(as_, "mgr") == getattr(amendments, said)
    minor(scenario)


@pytest.mark.parametrize("copy, said", [({"state": "pending", "attempts": 1}, "COPY_BEING_CHECKED"),
                                        ({"state": "mismatch"}, "COPY_NOT_CHECKED")], ids=["pending", "mismatch"])
def test_a_manager_linked_to_the_student_reads_the_staff_line(minor, monkeypatch, copy, said):  # noqa: F811
    async def scenario(db, as_):
        await minors.link(db, "mgr2", consent=False)
        await switch_on(monkeypatch, db, MOMS)
        await copy_stands(db, "req-1", "mom", copy)
        assert await why_not(as_, "mgr2") == getattr(amendments, said)
    minor(scenario)


def test_staff_read_where_a_minors_signed_change_stands_before_any_signature_counts(minor, monkeypatch):  # noqa: F811
    # Signed with the switch on: no consent is recorded until a copy is verified, and staff read what the guardians do.
    async def scenario(db, as_):
        draft = await guardians_change(as_, db)
        await switch_on(monkeypatch, db, MOMS)
        await minors.sign_copy(db, draft, "mom", SIGNED_AT)
        assert "guardian_consent" not in await db[REQUESTS].find_one({"id": draft})
        assert (await change(as_, db))[0]["held"] == "checking"
        assert (await minors.propose(as_, db)).json().get("detail") == amendments.CHANGE_BEING_CHECKED
        refused = await void(as_)
        assert (refused.status_code, refused.json().get("detail")) == (409, amendments.DRAFT_BEING_CHECKED)
        await copy_stands(db, draft, "mom", {"state": "mismatch"})
        assert (await change(as_, db))[0]["held"] == "not_checked"
        assert (await minors.propose(as_, db)).json().get("detail") == amendments.CHANGE_NOT_CHECKED
        refused = await void(as_)   # dad's is still out, and may yet be signed
        assert (refused.status_code, refused.json().get("detail")) == (409, amendments.COPY_OUT)
        await db[REQUESTS].update_one({"id": fanout.child_id(draft, "dad")},
                                      {"$set": {"status": "declined", "local_status": "declined"}})
        child = await db[REQUESTS].find_one({"id": fanout.child_id(draft, "dad")}, {"_id": 0})
        await fanout.settle(db, collection=REQUESTS, child=child)
        assert (await void(as_)).status_code == 200
        assert (await change(as_, db))[0]["status"] == "lapsed"
        assert (await card(as_, "mom", draft))["signed_change"] == "lapsed"
    minor(scenario)


@pytest.mark.parametrize("who", ["mom", "dad"])
def test_a_guardian_reads_where_a_change_stands_while_their_link_is_current(minor, monkeypatch, who):  # noqa: F811
    # The link alone decides: not whose copy counted, and not whether this guardian would be asked to decide a change.
    async def scenario(db, as_):
        draft = await guardians_change(as_, db)
        await minors.sign_copy(db, draft, "mom", SIGNED_AT)
        await switch_on(monkeypatch, db, MOMS)
        await copy_stands(db, draft, "mom", {"state": "mismatch"})
        assert (await card(as_, who, draft))["signed_change"] == "not_checked"
        await minors.withhold(db, who)
        assert (await card(as_, who, draft)).get("signed_change") == "not_checked"
        await dads_copy_ended(db, draft)
        assert (await void(as_)).status_code == 200
        assert (await card(as_, who, draft))["signed_change"] == "lapsed"
        # A link with no barn of its own counts at this one; another barn's doesn't, nor does one that has ended: the
        # card as it was, and nothing new on it.
        for link, reads in (({"barn_id": None}, True), ({"barn_id": "barn-elsewhere"}, False),
                            ({"barn_id": adults.BARN}, True), ({"status": "revoked"}, False)):
            await db.guardian_links.update_one({"guardian_user_id": who}, {"$set": link})
            shown = await card(as_, who, draft)
            assert (shown["status"], shown.get("signed_change")) == ("voided", "lapsed" if reads else None), (link, shown)
    minor(scenario)


def test_the_student_reads_nothing_new_of_a_change_their_guardians_signed(minor, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"subject_user_id": "teen"}})
        draft = await guardians_change(as_, db)
        await minors.sign_copy(db, draft, "mom", SIGNED_AT)
        await switch_on(monkeypatch, db, MOMS)
        await copy_stands(db, draft, "mom", {"state": "mismatch"})
        # A link that names the student's own login makes them no guardian.
        await db.guardian_links.insert_one({"id": "gl-teen", "barn_id": adults.BARN, "student_profile_id": "sp-teen",
                                            "guardian_user_id": "teen", "status": "active"})
        shown = await card(as_, "teen", draft)
        assert shown["status"] == "completed" and "signed_change" not in shown, shown
        await dads_copy_ended(db, draft)
        assert (await void(as_)).status_code == 200
        shown = await card(as_, "teen", draft)
        assert shown["status"] == "voided" and "signed_change" not in shown, shown
    minor(scenario)


def test_a_guardian_reads_that_the_change_they_signed_isnt_in_effect_while_no_copy_counts(minor, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        draft = await guardians_change(as_, db)
        await switch_on(monkeypatch, db, MOMS)
        await minors.sign_copy(db, draft, "mom", SIGNED_AT)
        assert (await card(as_, "mom", draft)).get("signed_change") == "checking"
        await copy_stands(db, draft, "mom", {"state": "failed", "attempts": 5})
        child = await db[REQUESTS].find_one({"id": fanout.child_id(draft, "mom")}, {"_id": 0})
        await fanout.settle(db, collection=REQUESTS, child=child)
        assert (await card(as_, "mom", draft))["signed_change"] == "not_checked"
    minor(scenario)
