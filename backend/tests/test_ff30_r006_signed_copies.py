"""FF-30-R006 F1a: a completed DocuSign agreement is checked against DocuSign and its signed copy and certificate are
kept privately, with their hashes (requirement: "When enabled, full execution requires validated signer
evidence/certificate/hash, not a local button or generic callback"). Dormant behind
COMMS_FEATURES=docusign_signed_copies together with signature_webhook_gate. Nothing waits on it yet (F1b).

DocuSign is replaced at ``docusign_signed_copies._fetch`` and storage at ``storage.get_provider``: no network."""
import asyncio
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import storage
from core import docusign_signed_copies as copies
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS

ON = "docusign_send,signature_webhook_gate,docusign_signed_copies"
BARN = "barn-1"
PDF = b"%PDF-1.7\n" + b"signed agreement body" * 40
CERT = b"%PDF-1.7\n" + b"certificate of completion" * 20
NOW = datetime(2026, 11, 22, 18, 0, tzinfo=timezone.utc)


def request_row(rid="req-1", **extra):
    row = {"id": rid, "barn_id": BARN, "provider": "docusign", "workflow_kind": "provider_signature",
           "provider_envelope_id": f"env-{rid}", "status": "completed", "local_status": "completed",
           "document_type": "boarding_facility_services_agreement",
           "docusign_send": {"state": "sent", "sent": {"signers": [
               {"role": "subject", "user_id": "owner", "routing_order": 1},
               {"role": "countersigner", "user_id": "mgr", "routing_order": 2}]}}}
    row.update(extra)
    return row


def envelope(rid="req-1", **over):
    env = {"envelopeId": f"env-{rid}", "status": "completed", "completedDateTime": "2026-11-22T17:59:00Z",
           "customFields": {"textCustomFields": [{"name": "equinesync_request_id", "value": rid},
                                                 {"name": "equinesync_attempt_id", "value": "a-1"}]},
           "recipients": {"signers": [
               {"recipientId": "1", "routingOrder": "1", "status": "completed", "signedDateTime": "2026-11-22T17:50:00Z"},
               {"recipientId": "2", "routingOrder": "2", "status": "completed", "signedDateTime": "2026-11-22T17:59:00Z"}]}}
    env.update(over)
    return env


class FakeDocuSign:
    """Answers the three GETs fetch_and_verify makes, and counts them."""

    def __init__(self, envelope_json=None, document=PDF, certificate=CERT, status=200, missing=False):
        self.envelope_json = envelope_json if envelope_json is not None else envelope()
        self.document, self.certificate, self.status, self.missing = document, certificate, status, missing
        self.calls, self.sessions = [], []

    def __call__(self, session, path, *, params=None, kind="json"):
        self.calls.append(path)
        self.sessions.append(session["base"])
        if self.missing:
            raise copies.Mismatch("envelope_not_found")
        if self.status != 200:
            raise copies.Transient("docusign_read_failed")
        if path.endswith("/documents/combined"):
            return self.document
        if path.endswith("/documents/certificate"):
            return self.certificate
        return self.envelope_json


class FakeStore(storage.StorageProvider):
    def __init__(self, fail=False):
        self.fail, self.puts = fail, []

    def name(self):
        return "fake"

    async def put_private(self, key, data, content_type):
        if self.fail:
            raise storage.StorageUnavailable("fake")
        self.puts.append((key, hashlib.sha256(data).hexdigest(), content_type))
        return key


@pytest.fixture
def on_db(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setenv("COMMS_FEATURES", ON)
    monkeypatch.setattr(copies, "_mode", lambda env=None: "sandbox")

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000)
            db = client["es_signed_copies_test_" + uuid.uuid4().hex]
            try:
                await scenario(db)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


_SESSION_REAL = copies._session    # before any test replaces it


def wire(monkeypatch, docusign=None, store=None):
    docusign = docusign or FakeDocuSign()
    store = store or FakeStore()
    monkeypatch.setattr(copies, "_fetch", docusign)
    monkeypatch.setattr(copies, "_session", lambda env: {"base": "https://docusign.test/accounts/a", "auth": "Bearer t"})
    monkeypatch.setattr(storage, "get_provider", lambda: store)
    return docusign, store


async def stored(db, rid="req-1"):
    return await db[REQUESTS].find_one({"id": rid}, {"_id": 0})


# ---------- storage.put_private ----------

def test_put_private_stores_with_its_type_and_no_acl_and_builds_no_url():
    sent = {}

    class Client:
        def put_object(self, **kw):
            sent.update(kw)

    s3 = object.__new__(storage.S3CompatibleStorage)
    s3._client, s3.bucket, s3.public_base_url = Client(), "bucket-x", "https://public.example"
    s3.endpoint_url = "https://account.r2.cloudflarestorage.com"
    s3.public_url_for = lambda key: (_ for _ in ()).throw(AssertionError("no public URL may be built"))
    key = asyncio.run(s3.put_private("barn-1/signed_agreement/req-1/abc.pdf", PDF, "application/pdf"))
    assert key == "barn-1/signed_agreement/req-1/abc.pdf"
    assert sent == {"Bucket": "bucket-x", "Key": key, "Body": PDF, "ContentType": "application/pdf"}   # no ACL


def test_a_store_that_cannot_write_says_so():
    with pytest.raises(storage.StorageUnavailable):
        asyncio.run(storage.LocalDevStorage().put_private("k", PDF, "application/pdf"))


# ---------- the switch ----------

@pytest.mark.parametrize("value,on", [
    ("docusign_signed_copies,signature_webhook_gate", True),
    ("docusign_signed_copies", False),          # without the gate nothing is checked, so nothing may wait on it later
    ("signature_webhook_gate", False),
    ("", False)], ids=["both", "signed-copies-alone", "gate-alone", "neither"])
def test_on_only_with_both_switches(value, on):
    assert copies.enabled({"COMMS_FEATURES": value}) is on


# ---------- verification ----------

def test_a_completed_envelope_that_checks_out_is_kept_with_its_hashes(on_db, monkeypatch):
    docusign, store = wire(monkeypatch)

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.VERIFIED
        row = await stored(db)
        signed = row["signed_copy"]
        doc_sha, cert_sha = hashlib.sha256(PDF).hexdigest(), hashlib.sha256(CERT).hexdigest()
        assert signed["state"] == "verified"
        assert (signed["document_sha256"], signed["certificate_sha256"]) == (doc_sha, cert_sha)
        assert (signed["document_bytes"], signed["certificate_bytes"]) == (len(PDF), len(CERT))
        assert signed["document_key"] == f"{BARN}/signed_agreement/req-1/{doc_sha}.pdf"
        assert signed["certificate_key"] == f"{BARN}/signed_agreement_certificate/req-1/{cert_sha}.pdf"
        assert signed["signers"] == [{"routing_order": 1, "signed_at": "2026-11-22T17:50:00+00:00"},
                                     {"routing_order": 2, "signed_at": "2026-11-22T17:59:00+00:00"}]
        assert signed["envelope_completed_at"] == "2026-11-22T17:59:00+00:00"   # parsed, never stored as sent
        assert signed["mode"] == "sandbox"
        assert row["provider_completion_evidence"] == "signed_copy_verified"
        assert store.puts == [(signed["document_key"], doc_sha, "application/pdf"),
                              (signed["certificate_key"], cert_sha, "application/pdf")]
        assert "provider_attention" not in row
    on_db(scenario)


def test_a_replay_changes_nothing_and_asks_docusign_nothing(on_db, monkeypatch):
    docusign, store = wire(monkeypatch)

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        await copies.fetch_and_verify(db, request_row(), now=NOW)
        first, calls = await stored(db), len(docusign.calls)
        assert await copies.fetch_and_verify(db, request_row(), now=NOW + timedelta(hours=1)) == copies.VERIFIED
        assert await stored(db) == first and len(docusign.calls) == calls and len(store.puts) == 2
    on_db(scenario)


@pytest.mark.parametrize("case,over,code", [
    ("status", {"status": "sent"}, "envelope_not_completed"),
    ("no completion time", {"completedDateTime": None}, "envelope_not_completed"),
    ("another request", {"customFields": {"textCustomFields": [{"name": "equinesync_request_id", "value": "req-9"}]}},
     "envelope_request_mismatch"),
    ("no request field", {"customFields": {"textCustomFields": []}}, "envelope_request_mismatch"),
    ("other signers", {"recipients": {"signers": [
        {"recipientId": "1", "routingOrder": "1", "status": "completed", "signedDateTime": "2026-11-22T17:50:00Z"},
        {"recipientId": "3", "routingOrder": "3", "status": "completed", "signedDateTime": "2026-11-22T17:59:00Z"}]}},
     "envelope_signers_mismatch"),
    ("a signer not done", {"recipients": {"signers": [
        {"recipientId": "1", "routingOrder": "1", "status": "completed", "signedDateTime": "2026-11-22T17:50:00Z"},
        {"recipientId": "2", "routingOrder": "2", "status": "delivered"}]}}, "envelope_signer_not_completed"),
    ("a signer with no signing time", {"recipients": {"signers": [
        {"recipientId": "1", "routingOrder": "1", "status": "completed", "signedDateTime": "2026-11-22T17:50:00Z"},
        {"recipientId": "2", "routingOrder": "2", "status": "completed"}]}}, "envelope_signer_not_completed"),
    ("a signer added", {"recipients": {"signers": [
        {"recipientId": str(n), "routingOrder": str(n), "status": "completed", "signedDateTime": "2026-11-22T17:50:00Z"}
        for n in (1, 2, 3)]}}, "envelope_signers_mismatch"),
    ("a signer missing", {"recipients": {"signers": [
        {"recipientId": "1", "routingOrder": "1", "status": "completed", "signedDateTime": "2026-11-22T17:50:00Z"}]}},
     "envelope_signers_mismatch"),
    ("an unreadable time", {"completedDateTime": "yesterday"}, "envelope_time_unreadable")],
    ids=["status", "no-completion-time", "another-request", "no-request-field", "other-signers", "a-signer-not-done",
         "a-signer-with-no-signing-time", "a-signer-added", "a-signer-missing", "an-unreadable-time"])
def test_an_envelope_that_does_not_check_out_is_never_verified(on_db, monkeypatch, case, over, code):
    docusign, store = wire(monkeypatch, FakeDocuSign(envelope_json=envelope(**over)))

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.MISMATCH
        row = await stored(db)
        assert row["signed_copy"]["state"] == "mismatch" and row["signed_copy"]["reason"] == code
        assert "provider_attention" not in row and store.puts == []   # for staff, never the signer's own page
        assert row.get("provider_completion_evidence") != "signed_copy_verified"
    on_db(scenario)


@pytest.mark.parametrize("which,data,code", [
    ("document", b"<html>not a pdf</html>", "document_not_pdf"),
    ("certificate", b"PK\x03\x04 a zip", "certificate_not_pdf"),
    ("document", b"%PDF-" + b"x" * (20 * 1024 * 1024), "document_too_large"),
    ("certificate", b"%PDF-" + b"x" * (20 * 1024 * 1024), "certificate_too_large")],
    ids=["document-not-pdf", "certificate-not-pdf", "document-too-large", "certificate-too-large"])
def test_a_copy_that_is_not_a_pdf_or_too_large_is_never_verified(on_db, monkeypatch, which, data, code):
    fake = FakeDocuSign(**{which: data})
    docusign, store = wire(monkeypatch, fake)

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.MISMATCH
        row = await stored(db)
        assert row["signed_copy"]["reason"] == code and "provider_attention" not in row and store.puts == []
    on_db(scenario)


def test_a_check_that_finishes_after_another_verified_the_copy_changes_nothing(on_db, monkeypatch):
    # Its own answer is final too (a mismatch), and the claim it holds still matches: only the final-state guard
    # stops it. Real writers always drop the claim; this pins the guard as defence in depth.
    wire(monkeypatch, FakeDocuSign(envelope_json=envelope(status="sent")))

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        row = await stored(db)
        real = copies._check_and_store

        async def overtaken(row, *, env):
            # A final state lands while this check is still asking DocuSign, and (unlike any real writer) leaves this
            # check's claim in place, so the claim check passes: only the final-state guard refuses the mismatch.
            claim = (await stored(db))["signed_copy"]["claimed_until"]
            await db[REQUESTS].update_one({"id": row["id"]},
                                          {"$set": {"signed_copy": {"state": "verified", "claimed_until": claim}}})
            return await real(row, env=env)
        monkeypatch.setattr(copies, "_check_and_store", overtaken)
        assert await copies.fetch_and_verify(db, row, now=NOW) == copies.VERIFIED
        assert (await stored(db))["signed_copy"]["state"] == "verified"      # the later mismatch was refused
    on_db(scenario)


def test_twenty_megabytes_exactly_is_kept():
    copies.check_pdf(b"%PDF-" + b"x" * (20 * 1024 * 1024 - 5), "document")   # no exception


def test_a_store_that_cannot_write_retries_with_backoff_then_fails_and_flags_staff(on_db, monkeypatch):
    wire(monkeypatch, store=FakeStore(fail=True))

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        at, gaps = NOW, []
        for attempt in range(1, 5):
            assert await copies.fetch_and_verify(db, await stored(db), now=at) == copies.PENDING
            signed = (await stored(db))["signed_copy"]
            assert signed["attempts"] == attempt and signed["last_error"] == "storage_unavailable"
            nxt = datetime.fromisoformat(signed["next_at"])
            gaps.append(nxt - at)
            at = nxt
        assert gaps == [timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=2), timedelta(hours=6)]
        assert await copies.fetch_and_verify(db, await stored(db), now=at) == copies.FAILED
        row = await stored(db)
        assert row["signed_copy"]["state"] == "failed" and row["signed_copy"]["attempts"] == 5
        assert "provider_attention" not in row
    on_db(scenario)


def test_a_pending_copy_is_not_asked_again_before_its_time(on_db, monkeypatch):
    docusign, _ = wire(monkeypatch, store=FakeStore(fail=True))

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        await copies.fetch_and_verify(db, await stored(db), now=NOW)
        calls = len(docusign.calls)
        assert await copies.fetch_and_verify(db, await stored(db), now=NOW + timedelta(minutes=4)) == copies.PENDING
        assert len(docusign.calls) == calls                     # a replayed event waits for the backoff
    on_db(scenario)


def test_a_docusign_error_is_pending_and_records_only_its_code(on_db, monkeypatch):
    wire(monkeypatch, FakeDocuSign(status=500))

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.PENDING
        signed = (await stored(db))["signed_copy"]
        assert signed["last_error"] == "docusign_read_failed"
        assert set(signed) == {"state", "attempts", "next_at", "last_error", "last_attempt_at"}
    on_db(scenario)


def test_an_unexpected_error_is_pending_and_never_raises(on_db, monkeypatch):
    def broken(env, path, *, params=None, kind="json"):
        raise KeyError("provider value that must not be recorded")
    wire(monkeypatch, broken)

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.PENDING
        signed = (await stored(db))["signed_copy"]
        assert signed["last_error"] == "unexpected" and "provider value" not in str(signed)
    on_db(scenario)


@pytest.mark.parametrize("over", [{"docusign_send": {"state": "sending"}}, {"local_status": "sent"},
                                  {"provider_envelope_id": None}], ids=["not-sent-by-equinesync", "not-completed",
                                                                        "no-envelope"])
def test_only_a_completed_envelope_equinesync_sent_is_checked(on_db, monkeypatch, over):
    docusign, store = wire(monkeypatch)

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row(**over))
        assert await copies.fetch_and_verify(db, request_row(**over), now=NOW) is None
        assert docusign.calls == [] and "signed_copy" not in await stored(db)
    on_db(scenario)


def test_with_the_switch_off_nothing_is_checked(on_db, monkeypatch):
    docusign, _ = wire(monkeypatch)
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send,signature_webhook_gate")

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) is None
        assert docusign.calls == [] and "signed_copy" not in await stored(db)
    on_db(scenario)


def test_the_mode_recorded_is_the_one_the_envelope_was_sent_in(on_db, monkeypatch):
    wire(monkeypatch)                                  # this deployment answers "sandbox" (on_db)

    async def scenario(db):
        live = request_row()
        live["docusign_send"]["sent"]["mode"] = "live"
        await db[REQUESTS].insert_many([live, request_row("req-2")])
        monkeypatch.setattr(copies, "_mode", lambda env=None: "live")
        await copies.fetch_and_verify(db, live, now=NOW)
        monkeypatch.setattr(copies, "_mode", lambda env=None: "sandbox")
        wire(monkeypatch, FakeDocuSign(envelope_json=envelope("req-2")))
        await copies.fetch_and_verify(db, request_row("req-2"), now=NOW)
        assert (await stored(db))["signed_copy"]["mode"] == "live"
        assert (await stored(db, "req-2"))["signed_copy"]["mode"] == "sandbox"   # none recorded: this deployment's
    on_db(scenario)


# ---------- the webhook's first step and the hourly retry ----------

def test_a_completed_event_marks_the_copy_pending_before_it_is_checked(on_db, monkeypatch):
    docusign, _ = wire(monkeypatch)

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        await copies.mark_pending(db, request_row(), now=NOW)
        signed = (await stored(db))["signed_copy"]
        assert signed == {"state": "pending", "attempts": 0, "next_at": NOW.isoformat()}
        await copies.mark_pending(db, await stored(db), now=NOW + timedelta(hours=1))   # once
        assert (await stored(db))["signed_copy"]["next_at"] == NOW.isoformat() and docusign.calls == []
    on_db(scenario)


def test_a_resent_event_marks_a_copy_a_dead_check_had_only_claimed(on_db, monkeypatch):
    docusign, _ = wire(monkeypatch)

    async def scenario(db):
        claim = (NOW - timedelta(minutes=1)).isoformat()
        await db[REQUESTS].insert_one(request_row(signed_copy={"claimed_until": claim}))
        await copies.mark_pending(db, await stored(db), now=NOW)
        signed = (await stored(db))["signed_copy"]
        assert signed["state"] == "pending" and signed["next_at"] == NOW.isoformat()   # the retry can find it now
    on_db(scenario)


def test_the_retry_takes_due_copies_oldest_first_and_at_most_its_limit(on_db, monkeypatch):
    docusign, _ = wire(monkeypatch)
    order = []
    real = copies.fetch_and_verify

    async def spy(db, doc, *, env=None, now=None, report=None):
        order.append(doc["id"])
        return await real(db, doc, env=env, now=now, report=report)
    monkeypatch.setattr(copies, "fetch_and_verify", spy)

    async def scenario(db):
        rows = [("late", NOW - timedelta(minutes=1)), ("early", NOW - timedelta(hours=3)),
                ("later", NOW - timedelta(minutes=30)), ("future", NOW + timedelta(minutes=5))]
        for rid, at in rows:
            pending = {"state": "pending", "attempts": 1, "next_at": at.isoformat()}
            await db[REQUESTS].insert_one(request_row(rid, signed_copy=pending))
        await db[REQUESTS].insert_one(request_row("done", signed_copy={"state": "verified",       # and followed up (F1b)
                                                                  "followed_up_at": NOW.isoformat()}))
        first = await copies.retry_due(db, now=NOW, limit=2)
        assert (first["selected"], first["ran"]) == (2, 2) and order == ["early", "later"]
        again = await copies.retry_due(db, now=NOW)
        assert again["selected"] == 1 and order[-1] == "late"
    on_db(scenario)


def test_the_retry_reads_nothing_with_the_switch_off(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send")

    class NoDb:
        def __getitem__(self, name):
            raise AssertionError("the retry must not read the database with the switch off")
        __getattr__ = __getitem__
    assert asyncio.run(copies.retry_due(NoDb(), now=NOW))["selected"] == 0


from test_signature_webhook_gate import event as gate_event, on_mongo, request_row as gate_row  # noqa: E402,F401


def _sent(row):
    return {**row, "docusign_send": {"state": "sent", "sent": {"signers": [
        {"role": "subject", "user_id": "owner", "routing_order": 1},
        {"role": "countersigner", "user_id": "mgr", "routing_order": 2}]}}}


async def gate_stored(db):
    return await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})


def test_a_completed_event_through_the_gated_webhook_keeps_the_signed_copy(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "signature_webhook_gate,docusign_signed_copies")
    monkeypatch.setattr(copies, "_mode", lambda env=None: "sandbox")
    docusign, store = wire(monkeypatch, FakeDocuSign(envelope(envelopeId=gate_row()["provider_envelope_id"])))

    async def scenario(db, send, audits):
        await send(gate_event("delivered", "2026-10-27T11:00:00Z"))
        assert "signed_copy" not in await gate_stored(db) and docusign.calls == []   # only a completion is checked
        r = await send(gate_event("completed", "2026-10-27T12:00:00Z"))
        assert r.json()["status"] == "completed"
        await copies.drain()
        row = await gate_stored(db)
        assert row["signed_copy"]["state"] == "verified" and len(store.puts) == 2
        assert row["provider_completion_evidence"] == "signed_copy_verified"
    on_mongo(scenario, rows=[_sent(gate_row())])


def test_the_gated_webhook_marks_the_copy_pending_before_the_check_runs(on_mongo, monkeypatch):
    # If the check after the answer never runs (the process stops), the hourly retry still finds the copy.
    monkeypatch.setenv("COMMS_FEATURES", "signature_webhook_gate,docusign_signed_copies")
    docusign, _ = wire(monkeypatch)
    monkeypatch.setattr(copies, "check_soon", lambda db, doc: None)

    async def scenario(db, send, audits):
        await send(gate_event("completed", "2026-10-27T12:00:00Z"))
        signed = (await gate_stored(db))["signed_copy"]
        assert signed["state"] == "pending" and signed["attempts"] == 0 and docusign.calls == []
    on_mongo(scenario, rows=[_sent(gate_row())])


def test_a_mark_that_fails_still_lets_settling_and_lease_start_run_before_the_webhook_fails(on_mongo, monkeypatch):
    # Review at a541dc25: marked first (so a lease start that keeps failing never leaves the copy unmarked), and a
    # mark that fails holds up neither guardian settlement nor lease start.
    monkeypatch.setenv("COMMS_FEATURES", "signature_webhook_gate,docusign_signed_copies")
    docusign, _ = wire(monkeypatch)
    steps = []

    async def failing_mark(db, doc, *, now=None):
        steps.append("mark")
        raise RuntimeError("database down")

    async def settle(db, doc):
        steps.append("settle")

    async def lease(db, stored):
        steps.append("lease")
        return False
    monkeypatch.setattr(copies, "mark_pending", failing_mark)
    monkeypatch.setattr("routes.document_signatures.guardian_envelopes.settle_after_status", settle)
    monkeypatch.setattr("core.lease_agreements.start_from_signed_request", lease)
    monkeypatch.setattr(copies, "check_soon", lambda db, doc: steps.append("check"))

    async def scenario(db, send, audits):
        with pytest.raises(RuntimeError, match="database down"):
            await send(gate_event("completed", "2026-10-27T12:00:00Z"))
        assert steps == ["mark", "settle", "lease"]                    # and no check started from a failed mark
    on_mongo(scenario, rows=[_sent(gate_row(leasee_grant_id="grant-1"))])


def test_with_signed_copies_off_the_gated_webhook_asks_docusign_nothing(on_mongo, monkeypatch):
    docusign, store = wire(monkeypatch)            # COMMS_FEATURES is signature_webhook_gate alone here

    async def scenario(db, send, audits):
        await send(gate_event("completed", "2026-10-27T12:00:00Z"))
        await copies.drain()
        row = await gate_stored(db)
        assert "signed_copy" not in row and docusign.calls == [] and store.puts == []
        assert row["provider_completion_evidence"] == "callback_only"
    on_mongo(scenario, rows=[_sent(gate_row())])


def test_the_retry_is_a_registered_hourly_job_that_can_be_turned_off():
    from core import background_jobs, runtime_state
    spec = next(j for j in background_jobs.JOBS if j.name == "docusign_signed_copy_retry")
    assert spec.switch == "DISABLE_DOCUSIGN_SIGNED_COPY_RETRY" and spec.on_when_unset is True
    assert "docusign_signed_copy_retry" in runtime_state.JOB_NAMES


# ---------- review at 7c0ce538 ----------

def test_the_signed_copy_record_is_private_to_the_backend():
    from core.document_workflows import PRIVATE_DOCUMENT_FIELDS, project_document_record
    row = request_row(signed_copy={"state": "verified", "document_key": "barn-1/signed_agreement/req-1/x.pdf"})
    assert "signed_copy" in PRIVATE_DOCUMENT_FIELDS
    assert "signed_copy" not in project_document_record(row)            # the managers' request list


def test_an_envelope_sent_without_its_signers_recorded_is_never_verified(on_db, monkeypatch):
    wire(monkeypatch)                                # an adopted earlier envelope records no signers

    async def scenario(db):
        row = request_row()
        row["docusign_send"]["sent"]["signers"] = None
        await db[REQUESTS].insert_one(row)
        assert await copies.fetch_and_verify(db, row, now=NOW) == copies.MISMATCH
        assert (await stored(db))["signed_copy"]["reason"] == "envelope_signers_unknown"
    on_db(scenario)


def test_an_envelope_answer_that_is_not_an_object_is_tried_again(on_db, monkeypatch):
    wire(monkeypatch, FakeDocuSign(envelope_json=["not", "an", "envelope"]))

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.PENDING
        assert (await stored(db))["signed_copy"]["last_error"] == "docusign_read_failed"
    on_db(scenario)


def test_two_checks_at_once_ask_docusign_once(on_db, monkeypatch):
    import threading
    entered, release = threading.Event(), threading.Event()

    class Held(FakeDocuSign):
        def __call__(self, session, path, *, params=None, kind="json"):
            if not entered.is_set():
                entered.set()
                release.wait(5)                      # the first check waits, holding its claim
            return super().__call__(session, path, params=params, kind=kind)
    docusign, store = wire(monkeypatch, Held())

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        first = asyncio.create_task(copies.fetch_and_verify(db, request_row(), now=NOW))
        assert await asyncio.to_thread(entered.wait, 5)               # the first check holds the claim now
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.PENDING   # the second runs none
        release.set()
        assert await first == copies.VERIFIED
        assert len(docusign.calls) == 3 and len(store.puts) == 2
    on_db(scenario)


def test_a_check_that_died_is_taken_over_after_its_claim_runs_out(on_db, monkeypatch):
    docusign, _ = wire(monkeypatch)

    async def scenario(db):
        held = {"state": "pending", "attempts": 1, "next_at": (NOW - timedelta(hours=1)).isoformat(),
                "claimed_until": (NOW + timedelta(minutes=3)).isoformat()}
        await db[REQUESTS].insert_one(request_row(signed_copy=held))
        assert await copies.fetch_and_verify(db, await stored(db), now=NOW) == copies.PENDING
        assert docusign.calls == []                                 # still claimed by a check that may be running
        later = NOW + copies.CLAIM
        assert await copies.fetch_and_verify(db, await stored(db), now=later) == copies.VERIFIED
    on_db(scenario)


def test_one_sign_in_serves_a_whole_check(on_db, monkeypatch):
    wire(monkeypatch)
    sign_ins = []
    monkeypatch.setattr(copies, "_session", lambda env: sign_ins.append(1) or {"base": "b", "auth": "a"})

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.VERIFIED
        assert len(sign_ins) == 1
    on_db(scenario)


def test_a_mark_that_failed_fails_the_webhook_so_docusign_resends_and_the_resend_marks_it(on_mongo, monkeypatch):
    # Review at 23fae1cd: a swallowed failure would answer 200, so DocuSign would never resend and nothing would
    # record the copy for the retry to find.
    monkeypatch.setenv("COMMS_FEATURES", "signature_webhook_gate,docusign_signed_copies")
    docusign, store = wire(monkeypatch, FakeDocuSign(envelope(envelopeId=gate_row()["provider_envelope_id"])))
    real, failures = copies.mark_pending, []

    async def flaky(db, doc, *, now=None):
        if not failures:
            failures.append(1)
            raise RuntimeError("database down")
        return await real(db, doc, now=now)
    monkeypatch.setattr(copies, "mark_pending", flaky)

    async def scenario(db, send, audits):
        with pytest.raises(RuntimeError):
            await send(gate_event("completed", "2026-10-27T12:00:00Z"))
        assert "signed_copy" not in await gate_stored(db) and docusign.calls == []
        await send(gate_event("completed", "2026-10-27T12:00:00Z"))       # DocuSign sends it again
        await copies.drain()
        assert (await gate_stored(db))["signed_copy"]["state"] == "verified"
    on_mongo(scenario, rows=[_sent(gate_row())])


def test_a_completed_event_replayed_through_the_webhook_checks_nothing_again(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "signature_webhook_gate,docusign_signed_copies")
    docusign, store = wire(monkeypatch, FakeDocuSign(envelope(envelopeId=gate_row()["provider_envelope_id"])))

    async def scenario(db, send, audits):
        await send(gate_event("completed", "2026-10-27T12:00:00Z"))
        await copies.drain()
        await send(gate_event("completed", "2026-10-27T12:00:00Z"))       # DocuSign retries the same event
        await copies.drain()
        assert len(docusign.calls) == 3 and len(store.puts) == 2
    on_mongo(scenario, rows=[_sent(gate_row())])


# ---------- _fetch, against a fake requests ----------

class Response:
    def __init__(self, status=200, body=None, chunks=(), bad_json=False):
        import json
        if not chunks:
            chunks = [b"{not json"] if bad_json else [json.dumps(body).encode()] if body is not None else []
        self.status_code, self.chunks = status, list(chunks)
        self.closed, self.read = False, 0

    def iter_content(self, chunk_size):
        for chunk in self.chunks:
            self.read += 1
            yield chunk

    def close(self):
        self.closed = True


SESSION = {"base": "https://docusign.test/accounts/a", "auth": "Bearer t"}


def _get(monkeypatch, response=None, raises=None):
    import requests
    seen = {}

    def get(self, url, **kw):
        seen.update(url=url, **kw)
        if raises:
            raise raises
        return response
    monkeypatch.setattr(requests.Session, "get", get)     # each read is its own session, with its own adapter
    return seen


def test_fetch_reads_json_with_the_session_and_closes(monkeypatch):
    r = Response(body={"status": "completed"})
    seen = _get(monkeypatch, r)
    assert copies._fetch(SESSION, "/envelopes/e", params={"include": "recipients"}) == {"status": "completed"}
    assert seen["url"] == "https://docusign.test/accounts/a/envelopes/e"
    assert seen["headers"] == {"Authorization": "Bearer t"} and seen["timeout"] == 30 and r.closed
    assert seen["stream"] is True                                     # read within the total deadline


@pytest.mark.parametrize("kind,code", [("json", "envelope_not_found"), ("document", "document_not_found"),
                                       ("certificate", "certificate_not_found")], ids=["envelope", "document",
                                                                                     "certificate"])
def test_fetch_a_404_is_a_mismatch_not_a_retry(monkeypatch, kind, code):
    r = Response(status=404)
    _get(monkeypatch, r)
    with pytest.raises(copies.Mismatch) as caught:
        copies._fetch(SESSION, "/envelopes/e", kind=kind)
    assert caught.value.args[0] == code and r.closed


@pytest.mark.parametrize("response", [Response(status=500), Response(bad_json=True)], ids=["server-error", "bad-json"])
def test_fetch_another_failure_is_tried_again_and_closes(monkeypatch, response):
    _get(monkeypatch, response)
    with pytest.raises(copies.Transient) as caught:
        copies._fetch(SESSION, "/envelopes/e")
    assert caught.value.args[0] == "docusign_read_failed" and response.closed


def test_fetch_unreachable_is_tried_again(monkeypatch):
    # Raised through requests.exceptions, not the requests alias: the live-test audit (_ci_classification) reads any
    # requests.* call as a network test.
    from requests.exceptions import ConnectionError as Down
    _get(monkeypatch, raises=Down("down"))
    with pytest.raises(copies.Transient) as caught:
        copies._fetch(SESSION, "/envelopes/e")
    assert caught.value.args[0] == "docusign_unreachable"


def test_fetch_stops_reading_just_past_the_bound(monkeypatch):
    eight = b"x" * (8 * 1024 * 1024)
    r = Response(chunks=[eight] * 5)
    seen = _get(monkeypatch, r)
    data = copies._fetch(SESSION, "/envelopes/e/documents/combined", kind="document")
    assert copies.MAX_BYTES < len(data) <= copies.MAX_BYTES + len(eight)
    assert r.read == 3 and r.closed and seen["stream"] is True


def test_a_sign_in_that_fails_is_tried_again(monkeypatch):
    from core import docusign_envelopes

    def refuse(env):
        raise RuntimeError("secret detail")
    monkeypatch.setattr(docusign_envelopes, "_session", refuse)
    with pytest.raises(copies.Transient) as caught:
        copies._session({})
    assert caught.value.args[0] == "docusign_sign_in_failed"


# ---------- review at 23fae1cd ----------

@pytest.mark.parametrize("kind,body,raised,code", [
    ("json", {"errorCode": "ENVELOPE_DOES_NOT_EXIST"}, copies.Mismatch, "envelope_not_found"),
    ("document", {"errorCode": "ENVELOPE_DOES_NOT_EXIST"}, copies.Mismatch, "document_not_found"),
    ("json", {"errorCode": "INVALID_REQUEST_PARAMETER"}, copies.Transient, "docusign_read_failed"),
    ("json", None, copies.Transient, "docusign_read_failed")],
    ids=["not-in-account", "document-not-in-account", "other-400", "no-body"])
def test_fetch_docusigns_400_for_an_unknown_envelope_is_a_mismatch(monkeypatch, kind, body, raised, code):
    r = Response(status=400, body=body, bad_json=body is None)
    _get(monkeypatch, r)
    with pytest.raises(raised) as caught:
        copies._fetch(SESSION, "/envelopes/e", kind=kind)
    assert caught.value.args[0] == code and r.closed


def test_marking_a_copy_pending_raises_when_it_cannot_be_written():
    # Review at 06257c6d: the webhook must fail so DocuSign sends the event again; a swallowed failure answers 200.
    import os

    class Broken:
        def __getitem__(self, name):
            return self

        async def update_one(self, *a, **k):
            raise RuntimeError("database down")
    old = os.environ.get("COMMS_FEATURES")
    os.environ["COMMS_FEATURES"] = ON
    try:
        with pytest.raises(RuntimeError, match="database down"):
            asyncio.run(copies.mark_pending(Broken(), request_row(), now=NOW))
    finally:
        if old is None:
            os.environ.pop("COMMS_FEATURES", None)
        else:
            os.environ["COMMS_FEATURES"] = old


def test_a_docusign_time_with_seven_fraction_digits_is_read(on_db, monkeypatch):
    wire(monkeypatch, FakeDocuSign(envelope_json=envelope(completedDateTime="2026-11-22T17:59:00.1230000Z")))

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.VERIFIED
        assert (await stored(db))["signed_copy"]["envelope_completed_at"] == "2026-11-22T17:59:00.123000+00:00"
    on_db(scenario)


def test_each_retried_copy_is_checked_at_its_own_time(on_db, monkeypatch):
    wire(monkeypatch)
    seen = []
    real = copies.fetch_and_verify

    async def spy(db, doc, *, env=None, now=None, report=None):
        seen.append(now)
        return await real(db, doc, env=env, now=now, report=report)
    monkeypatch.setattr(copies, "fetch_and_verify", spy)

    async def scenario(db):
        due = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        await db[REQUESTS].insert_one(request_row(signed_copy={"state": "pending", "attempts": 1, "next_at": due}))
        assert (await copies.retry_due(db))["selected"] == 1
        assert seen == [None]                        # not the time the pass began
    on_db(scenario)


class StaleRead:
    """The database, except that the request reads as it was before another check moved it on."""

    def __init__(self, db, stale):
        self.db, self.stale = db, stale

    def __getitem__(self, name):
        coll, stale = self.db[name], self.stale

        class Coll:
            async def find_one(self, *a, **k):
                return dict(stale)

            def __getattr__(self, attr):
                return getattr(coll, attr)
        return Coll()


def test_a_check_that_read_the_copy_before_another_moved_it_on_does_not_run(on_db, monkeypatch):
    docusign, _ = wire(monkeypatch)

    async def scenario(db):
        past = (NOW - timedelta(minutes=1)).isoformat()
        stale = request_row(signed_copy={"state": "pending", "attempts": 1, "next_at": past})
        moved = {"state": "pending", "attempts": 2, "next_at": past}       # another check tried meanwhile
        await db[REQUESTS].insert_one(request_row(signed_copy=moved))
        assert await copies.fetch_and_verify(StaleRead(db, stale), stale, now=NOW) == copies.PENDING
        assert docusign.calls == [] and (await stored(db))["signed_copy"] == moved
    on_db(scenario)


def test_a_check_whose_claim_was_taken_over_writes_nothing(on_db, monkeypatch):
    wire(monkeypatch)

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        other = (NOW + timedelta(hours=1)).isoformat()

        async def taken_over(row, *, env):
            # This check outlived its claim; another took it over, then this one's try came to nothing.
            await db[REQUESTS].update_one({"id": row["id"]}, {"$set": {"signed_copy.claimed_until": other}})
            raise copies.Transient("docusign_unreachable")
        monkeypatch.setattr(copies, "_check_and_store", taken_over)
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.PENDING
        signed = (await stored(db))["signed_copy"]
        assert signed == {"claimed_until": other}       # its pending write was refused; the holder's stays to come
    on_db(scenario)


# ---------- CodeRabbit on #1668 ----------

def test_fetch_gives_up_a_read_that_runs_past_its_total_deadline(monkeypatch):
    ticks = iter([0, 10, 60, copies.READ_DEADLINE + 1, copies.READ_DEADLINE + 2])
    monkeypatch.setattr(copies, "_clock", lambda: next(ticks))
    r = Response(chunks=[b"%PDF-" + b"x" * 1024] * 10)          # a slow trickle: each piece within the socket timeout
    _get(monkeypatch, r)
    with pytest.raises(copies.Transient) as caught:
        copies._fetch(SESSION, "/envelopes/e/documents/combined", kind="document")
    assert caught.value.args[0] == "docusign_read_timeout" and r.closed and r.read < 10


@pytest.mark.parametrize("base,ok", [
    ("https://demo.docusign.net/restapi/v2.1/accounts/a", True),
    ("https://na4.docusign.net/restapi/v2.1/accounts/a", True),
    ("http://demo.docusign.net/restapi/v2.1/accounts/a", False),
    ("https://docusign.net.attacker.example/restapi", False),
    ("https://attacker.example/restapi", False),
    ("https://attacker.example\\@demo.docusign.net/restapi", False),
    ("https://user@demo.docusign.net/restapi", False)],
    ids=["demo", "live", "plain-http", "lookalike", "other-host", "backslash", "userinfo"])
def test_the_token_goes_only_to_docusign_over_https(monkeypatch, base, ok):
    from core import docusign_envelopes
    monkeypatch.setattr(docusign_envelopes, "_session", lambda env: {"base": base, "auth": "Bearer t"})
    if ok:
        assert copies._session({})["base"] == base
    else:
        with pytest.raises(copies.Transient) as caught:
            copies._session({})
        assert caught.value.args[0] == "docusign_host_refused"


def test_a_copy_sent_in_the_other_mode_waits_and_is_never_finalized(on_db, monkeypatch):
    docusign, _ = wire(monkeypatch)                  # this deployment is in sandbox mode (on_db)

    async def scenario(db):
        live = request_row()
        live["docusign_send"]["sent"]["mode"] = "live"
        await db[REQUESTS].insert_one(live)
        assert await copies.fetch_and_verify(db, live, now=NOW) == copies.PENDING
        signed = (await stored(db))["signed_copy"]
        assert docusign.calls == [] and signed["attempts"] == 0 and signed["last_error"] == "docusign_mode_changed"
        assert signed["next_at"] == (NOW + copies.HOLD).isoformat()
        monkeypatch.setattr(copies, "_mode", lambda env=None: "live")    # back in the mode it was sent in
        assert await copies.fetch_and_verify(db, await stored(db), now=NOW + copies.HOLD) == copies.VERIFIED
    on_db(scenario)


def test_a_check_whose_claim_was_taken_over_records_nothing_it_found(on_db, monkeypatch):
    wire(monkeypatch)

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        other = (NOW + timedelta(hours=1)).isoformat()
        real = copies._check_and_store

        async def taken_over(row, *, env):
            kept = await real(row, env=env)
            # This check outlived its claim, and another took it over before this one wrote what it found.
            await db[REQUESTS].update_one({"id": row["id"]}, {"$set": {"signed_copy.claimed_until": other}})
            return kept
        monkeypatch.setattr(copies, "_check_and_store", taken_over)
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.PENDING
        assert (await stored(db))["signed_copy"] == {"claimed_until": other}   # the holder records the result
    on_db(scenario)


def test_the_claim_runs_from_when_it_is_made(on_db, monkeypatch):
    wire(monkeypatch)
    late = NOW + timedelta(minutes=20)                 # the row was read; the claim is made twenty minutes later
    times = iter([NOW, late])
    monkeypatch.setattr(copies, "_now", lambda now=None: next(times, late))
    seen = {}

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())

        async def look(row, *, env):
            seen["claimed_until"] = (await stored(db))["signed_copy"]["claimed_until"]
            raise copies.Transient("docusign_unreachable")
        monkeypatch.setattr(copies, "_check_and_store", look)
        await copies.fetch_and_verify(db, request_row())
        assert seen["claimed_until"] == (late + copies.CLAIM).isoformat()
    on_db(scenario)


def test_the_retry_reports_a_copy_another_check_holds_as_selected_not_checked(on_db, monkeypatch):
    docusign, _ = wire(monkeypatch)

    async def scenario(db):
        held = {"state": "pending", "attempts": 1, "next_at": (NOW - timedelta(minutes=5)).isoformat(),
                "claimed_until": (NOW + timedelta(minutes=5)).isoformat()}
        await db[REQUESTS].insert_one(request_row(signed_copy=held))
        counts = await copies.retry_due(db, now=NOW)
        assert (counts["selected"], counts["ran"], counts["unrecorded"]) == (1, 0, 0) and docusign.calls == []
    on_db(scenario)


def test_a_storage_endpoint_that_is_not_https_stores_nothing():
    sent = []

    class Client:
        def put_object(self, **kw):
            sent.append(kw)
    s3 = object.__new__(storage.S3CompatibleStorage)
    s3._client, s3.bucket, s3.endpoint_url = Client(), "bucket-x", "http://minio.local:9000"
    with pytest.raises(storage.StorageUnavailable):
        asyncio.run(s3.put_private("barn-1/signed_agreement/req-1/abc.pdf", PDF, "application/pdf"))
    assert sent == []


def test_a_mark_that_fails_is_logged_with_its_type_only(on_mongo, monkeypatch, caplog):
    # Review at fe4fa2dd: the log line names the request and the error's type, never its text.
    monkeypatch.setenv("COMMS_FEATURES", "signature_webhook_gate,docusign_signed_copies")
    wire(monkeypatch)

    async def failing_mark(db, doc, *, now=None):
        raise RuntimeError("private detail that must not be logged")
    monkeypatch.setattr(copies, "mark_pending", failing_mark)

    async def scenario(db, send, audits):
        with caplog.at_level("WARNING"):
            with pytest.raises(RuntimeError):
                await send(gate_event("completed", "2026-10-27T12:00:00Z"))
        logged = [r.getMessage() for r in caplog.records if "not marked" in r.getMessage()]
        assert logged == ["signed copy for document request req-1 not marked: RuntimeError"]
        assert "private detail" not in caplog.text
    on_mongo(scenario, rows=[_sent(gate_row())])


# ---------- CodeRabbit (account) and the review at 1afb5aea ----------

def test_a_copy_sent_from_another_account_waits_and_a_check_reads_from_its_own(on_db, monkeypatch):
    # Review at e72ca729: the real _session runs (only the token is replaced), so the base read is the account's own.
    from core import docusign_envelopes
    docusign, _ = wire(monkeypatch)
    monkeypatch.setattr(copies, "_session", _SESSION_REAL)
    monkeypatch.setattr(docusign_envelopes, "access_token", lambda env, timeout=15: "token")
    monkeypatch.delenv("DOCUSIGN_BASE_URL", raising=False)          # the demo server, which is trusted

    async def scenario(db):
        row = request_row()
        row["docusign_send"]["sent"]["account_id"] = "Acct-A"
        await db[REQUESTS].insert_one(row)
        monkeypatch.setenv("DOCUSIGN_ACCOUNT_ID", "acct-B")
        assert await copies.fetch_and_verify(db, row, now=NOW) == copies.PENDING
        signed = (await stored(db))["signed_copy"]
        assert signed["last_error"] == "docusign_account_changed" and signed["attempts"] == 0 and docusign.calls == []
        monkeypatch.setenv("DOCUSIGN_ACCOUNT_ID", "ACCT-A")                # the same account, another case
        assert await copies.fetch_and_verify(db, await stored(db), now=NOW + copies.HOLD) == copies.VERIFIED
        assert docusign.sessions and all(b.endswith("/v2.1/accounts/ACCT-A") for b in docusign.sessions)
    on_db(scenario)


def test_not_found_with_no_account_recorded_is_tried_again_never_a_mismatch(on_db, monkeypatch):
    wire(monkeypatch, FakeDocuSign(missing=True))

    async def scenario(db):
        unknown, known = request_row(), request_row("req-2")
        known["docusign_send"]["sent"]["account_id"] = "acct-A"
        await db[REQUESTS].insert_many([unknown, known])
        monkeypatch.setenv("DOCUSIGN_ACCOUNT_ID", "acct-A")
        assert await copies.fetch_and_verify(db, unknown, now=NOW) == copies.PENDING
        assert (await stored(db))["signed_copy"]["last_error"] == "docusign_not_found_account_unknown"
        assert await copies.fetch_and_verify(db, known, now=NOW) == copies.MISMATCH       # its own account said so
        assert (await stored(db, "req-2"))["signed_copy"]["reason"] == "envelope_not_found"
    on_db(scenario)


def test_a_copy_waits_while_docusign_is_not_configured_here(on_db, monkeypatch):
    docusign, _ = wire(monkeypatch)
    monkeypatch.setattr(copies, "_mode", lambda env=None: "off")

    async def scenario(db):
        row = request_row()
        row["docusign_send"]["sent"]["mode"] = "sandbox"
        await db[REQUESTS].insert_one(row)
        assert await copies.fetch_and_verify(db, row, now=NOW) == copies.PENDING
        assert (await stored(db))["signed_copy"]["last_error"] == "docusign_not_configured" and docusign.calls == []
    on_db(scenario)


class Raw:
    def __init__(self, chunks):
        self.chunks, self.calls = list(chunks), 0

    def read1(self, amt, decode_content=True):
        self.calls += 1
        return self.chunks.pop(0) if self.chunks else b""


def test_fetch_reads_one_receive_at_a_time_within_the_deadline(monkeypatch):
    # The clock: the deadline, the watchdog's timer, then one reading after each receive.
    ticks = iter([0, 0, 10, 20, copies.READ_DEADLINE + 1, copies.READ_DEADLINE + 2])
    monkeypatch.setattr(copies, "_clock", lambda: next(ticks))
    r = Response()
    r.raw = Raw([b"%PDF-" + b"x" * 100] * 10)             # each receive a few bytes: a trickle
    _get(monkeypatch, r)
    with pytest.raises(copies.Transient) as caught:
        copies._fetch(SESSION, "/envelopes/e/documents/combined", kind="document")
    assert caught.value.args[0] == "docusign_read_timeout" and r.raw.calls == 3 and r.closed


@pytest.mark.parametrize("raw", ["read1", "iter_content"])
def test_fetch_a_connection_dropped_mid_body_is_tried_again(monkeypatch, raw):
    # Review at e72ca729: raw.read1 raises urllib3's errors, not requests' (iter_content wrapped them).
    from requests.exceptions import ConnectionError as Reset    # not requests.*: see the unreachable test
    from urllib3.exceptions import ProtocolError

    class Dropping(Response):
        def iter_content(self, chunk_size):
            yield b"%PDF-"
            raise Reset("reset")
    r = Dropping()
    if raw == "read1":
        class Raw:
            calls = 0

            def read1(self, amt, decode_content=True):
                Raw.calls += 1
                if Raw.calls > 1:
                    raise ProtocolError("Connection broken: IncompleteRead")
                return b"%PDF-"
        r.raw = Raw()
    _get(monkeypatch, r)
    with pytest.raises(copies.Transient) as caught:
        copies._fetch(SESSION, "/envelopes/e/documents/combined", kind="document")
    assert caught.value.args[0] == "docusign_read_failed" and r.closed


def _trickle_server(head, pieces, every=0.05, lasts=4):
    """A local server that sends ``head`` and then each of ``pieces`` ``every`` seconds, for ``lasts`` seconds at most,
    so a regression fails instead of hanging."""
    import socket
    import threading
    import time as clock
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def serve():
        try:
            conn, _ = server.accept()
        except OSError:
            return
        conn.recv(65536)
        ends = clock.monotonic() + lasts
        try:
            conn.sendall(head)
            for piece in pieces:
                if clock.monotonic() > ends:
                    break
                conn.sendall(piece)
                clock.sleep(every)
        except OSError:
            pass
        conn.close()
    threading.Thread(target=serve, daemon=True).start()
    return server, f"http://127.0.0.1:{server.getsockname()[1]}"


def _no_proxies(monkeypatch):
    # NO_PROXY too: one naming 127.0.0.1 would let the proxy test pass with proxies on (CodeRabbit on #1668).
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy",
                "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(key, raising=False)


def _forever(piece):
    while True:
        yield piece


def _gzip_pieces():
    import gzip
    body = gzip.compress(b"%PDF-" + bytes(range(256)) * 4000)
    return [body[i:i + 8] for i in range(0, len(body), 8)]


@pytest.mark.parametrize("framing", ["plain", "chunked", "gzip"])
def test_fetch_gives_up_a_real_trickling_download_at_its_deadline(monkeypatch, framing):
    # CodeRabbit on #1668: real transports, not a fake that yields chunks: plain one byte at a time, chunked framing,
    # and gzip. Each is given up within its deadline. (A receive that blocks outright is the watchdog's case, below.)
    import time as clock
    _no_proxies(monkeypatch)
    if framing == "plain":
        head = b"HTTP/1.1 200 OK\r\nContent-Type: application/pdf\r\nContent-Length: 1000000\r\n\r\n%PDF-"
        pieces = _forever(b"x")
    elif framing == "chunked":
        head = b"HTTP/1.1 200 OK\r\nContent-Type: application/pdf\r\nTransfer-Encoding: chunked\r\n\r\n5\r\n%PDF-\r\n"
        pieces = _forever(b"1\r\nx\r\n")
    else:
        body = _gzip_pieces()
        head = (b"HTTP/1.1 200 OK\r\nContent-Type: application/pdf\r\nContent-Encoding: gzip\r\n"
                b"Content-Length: " + str(sum(map(len, body))).encode() + b"\r\n\r\n")
        pieces = iter(body)
    server, base = _trickle_server(head, pieces)
    monkeypatch.setattr(copies, "READ_DEADLINE", 1)
    started = clock.monotonic()
    try:
        with pytest.raises(copies.Transient) as caught:
            copies._fetch({"base": base, "auth": "Bearer t"}, "/documents/combined", kind="document")
    finally:
        server.close()
    assert caught.value.args[0] == "docusign_read_timeout"
    assert clock.monotonic() - started < 3


def test_a_check_stops_waiting_for_headers_that_trickle_in(monkeypatch):
    # CodeRabbit on #1668: the deadline covers the response's headers too, at the check's level.
    import time as clock
    _no_proxies(monkeypatch)
    server, base = _trickle_server(b"HTTP/1.1 200 OK\r\n", _forever(b"X"))     # a header that never ends
    monkeypatch.setattr(copies, "READ_DEADLINE", 1)
    monkeypatch.setattr(copies, "WAIT_MARGIN", 0.5)

    async def check():
        started = clock.monotonic()
        with pytest.raises(copies.Transient) as caught:
            await copies._fetch_within({"base": base, "auth": "Bearer t"}, "/envelopes/e")
        return caught.value.args[0], clock.monotonic() - started   # timed in the check, which is what this bounds
    try:
        code, took = asyncio.run(check())
    finally:
        server.close()
    assert code == "docusign_read_timeout" and took < 3


def test_the_watchdog_wakes_a_receive_that_blocks_and_what_it_read_is_refused(monkeypatch):
    # CodeRabbit on #1668: a single receive can wait longer than the deadline (decoding or framing may need several
    # reads); only shutting the socket down wakes it. Without the watchdog this waits the full five seconds.
    import threading
    import time as clock
    from urllib3.exceptions import ProtocolError
    woken = threading.Event()

    class Sock:
        def shutdown(self, how):
            woken.set()

    class Conn:
        sock = Sock()

    class Raw:
        connection = Conn()

        def read1(self, amt, decode_content=True):
            if woken.wait(5):
                raise ProtocolError("Connection broken: the socket was shut down")
            return b"%PDF-" + b"x" * 64

    r = Response()
    r.raw = Raw()
    _get(monkeypatch, r)
    monkeypatch.setattr(copies, "READ_DEADLINE", 0.5)
    started = clock.monotonic()
    with pytest.raises(copies.Transient) as caught:
        copies._fetch(SESSION, "/envelopes/e/documents/combined", kind="document")
    assert caught.value.args[0] == "docusign_read_timeout" and clock.monotonic() - started < 2 and r.closed


def test_a_hold_never_takes_away_a_claim_another_deployment_is_using(on_db, monkeypatch):
    # CodeRabbit on #1668: a deployment in another mode holds the copy only when no check holds a live claim on it.
    docusign, _ = wire(monkeypatch)                  # this deployment is in sandbox mode (on_db)

    async def scenario(db):
        row = request_row()
        row["docusign_send"]["sent"]["mode"] = "live"
        claimed = {"state": "pending", "attempts": 1, "next_at": (NOW - timedelta(minutes=1)).isoformat(),
                   "claimed_until": (NOW + timedelta(minutes=5)).isoformat()}
        row["signed_copy"] = claimed
        await db[REQUESTS].insert_one(row)
        assert await copies.fetch_and_verify(db, row, now=NOW) == copies.PENDING
        assert (await stored(db))["signed_copy"] == claimed and docusign.calls == []    # the live check keeps it
        later = NOW + timedelta(minutes=6)                                               # once the claim has run out
        assert await copies.fetch_and_verify(db, await stored(db), now=later) == copies.PENDING
        assert (await stored(db))["signed_copy"]["last_error"] == "docusign_mode_changed"
    on_db(scenario)


def test_what_is_read_once_the_watchdog_fired_is_refused(monkeypatch):
    # Review at 4c22f533: a receive the watchdog wakes may simply end the body early; that is never a whole one.
    # A fake response holds no socket of the watch's, so it is shut down through urllib3.
    import threading
    import time as clock
    woken = threading.Event()

    class Raw:
        def shutdown(self):
            woken.set()

        def read1(self, amt, decode_content=True):
            woken.wait(5)
            return b""                                      # woken: the body ends here, short

    r = Response()
    r.raw = Raw()
    _get(monkeypatch, r)
    monkeypatch.setattr(copies, "READ_DEADLINE", 0.5)
    started = clock.monotonic()
    with pytest.raises(copies.Transient) as caught:
        copies._fetch(SESSION, "/envelopes/e/documents/combined", kind="document")
    # Woken by the watchdog, not by the read's own five seconds (review at e353a6ed).
    assert caught.value.args[0] == "docusign_read_timeout" and r.closed and clock.monotonic() - started < 2


def test_the_watchdog_ends_a_read_on_a_connection_that_closes_after_its_answer(monkeypatch):
    # Review at 4c22f533: with "Connection: close" http.client lets the connection's socket go; the watchdog
    # shuts down the duplicate the read's watch holds. A gzip header whose comment never ends: decoding never
    # yields, read1 never returns, and only the watchdog can end the read.
    import time as clock
    _no_proxies(monkeypatch)
    head = (b"HTTP/1.1 200 OK\r\nContent-Type: application/pdf\r\nContent-Encoding: gzip\r\n"
            b"Connection: close\r\n\r\n" + b"\x1f\x8b\x08\x10" + b"\x00\x00\x00\x00\x00\xff")   # FCOMMENT set
    server, base = _trickle_server(head, _forever(b"c"), lasts=6)
    monkeypatch.setattr(copies, "READ_DEADLINE", 1)
    started = clock.monotonic()
    try:
        with pytest.raises(copies.Transient) as caught:
            copies._fetch({"base": base, "auth": "Bearer t"}, "/documents/combined", kind="document")
    finally:
        server.close()
    assert caught.value.args[0] == "docusign_read_timeout"
    assert clock.monotonic() - started < 3


# ---------- CodeRabbit on #1668 at e353a6ed: the worker itself ends, and the shared session's host ----------

def test_the_worker_itself_gives_up_headers_that_never_end(monkeypatch):
    # The read's own thread returns at the deadline, not only the check that waits for it: the watchdog holds the
    # socket from the moment it connects, so it can shut it down while the headers are still arriving.
    import time as clock
    _no_proxies(monkeypatch)
    server, base = _trickle_server(b"HTTP/1.1 200 OK\r\n", _forever(b"X"), lasts=6)     # a header that never ends
    monkeypatch.setattr(copies, "READ_DEADLINE", 1)
    started = clock.monotonic()
    try:
        with pytest.raises(copies.Transient) as caught:
            copies._fetch({"base": base, "auth": "Bearer t"}, "/envelopes/e")
    finally:
        server.close()
    assert caught.value.args[0] == "docusign_read_timeout" and clock.monotonic() - started < 3


def test_the_worker_gives_up_a_tls_handshake_that_never_answers(monkeypatch):
    # The socket is held before TLS wraps it, so a server that accepts and never answers the handshake is given up
    # at the deadline too, not after the 30-second wait for each receive.
    import time as clock
    _no_proxies(monkeypatch)
    server, base = _trickle_server(b"", _forever(b""), lasts=6)                        # silent after accepting
    monkeypatch.setattr(copies, "READ_DEADLINE", 1)
    started = clock.monotonic()
    try:
        with pytest.raises(copies.Transient) as caught:
            copies._fetch({"base": base.replace("http://", "https://"), "auth": "Bearer t"}, "/envelopes/e")
    finally:
        server.close()
    assert caught.value.args[0] == "docusign_read_timeout" and clock.monotonic() - started < 3


def test_reads_run_on_docusigns_own_workers(monkeypatch):
    # A read that is stuck (a name lookup, say, which no socket deadline covers) holds one of these workers, never
    # one the rest of the backend shares through asyncio.to_thread.
    import threading
    monkeypatch.setattr(copies, "_fetch", lambda session, path, **kw: threading.current_thread().name)
    assert asyncio.run(copies._fetch_within(SESSION, "/envelopes/e")).startswith("docusign-read")


def test_a_sign_in_that_never_returns_is_given_up_on_docusigns_own_workers(monkeypatch):
    import threading
    import time as clock
    release, ran_on = threading.Event(), []

    def stuck(env):
        ran_on.append(threading.current_thread().name)
        release.wait(5)
        return {"base": "https://demo.docusign.net/restapi/v2.1/accounts/a", "auth": "Bearer t"}
    monkeypatch.setattr(copies, "_session", stuck)
    monkeypatch.setattr(copies, "READ_DEADLINE", 0.5)
    monkeypatch.setattr(copies, "WAIT_MARGIN", 0.1)

    async def check():
        started = clock.monotonic()
        with pytest.raises(copies.Transient) as caught:
            await copies._check_and_store(request_row(), env={})
        return caught.value.args[0], clock.monotonic() - started
    try:
        code, took = asyncio.run(check())
    finally:
        release.set()
    assert code == "docusign_sign_in_failed" and took < 2 and ran_on[0].startswith("docusign-read")


@pytest.mark.parametrize("base", [
    "http://demo.docusign.net/restapi", "https://docusign.net.attacker.example/restapi",
    "https://attacker.example/restapi", "https://attacker.example\\@demo.docusign.net/restapi",
    "https://user@demo.docusign.net/restapi"], ids=["plain-http", "lookalike", "other-host", "backslash", "userinfo"])
def test_a_check_signs_in_nowhere_when_the_base_is_not_docusign(monkeypatch, base):
    # The shared envelope session refuses the base before it signs in, so not even the sign-in request is sent.
    import requests
    from core import docusign_envelopes
    sent = []
    for verb in ("get", "post", "put"):
        monkeypatch.setattr(requests, verb, lambda *a, _verb=verb, **k: sent.append(_verb))
    with pytest.raises(copies.Transient) as caught:
        _SESSION_REAL({"DOCUSIGN_BASE_URL": base, "DOCUSIGN_ACCOUNT_ID": "a"})
    assert caught.value.args[0] == "docusign_host_refused" and sent == []
    assert docusign_envelopes.trusted_base(base) is False


def test_a_deadline_that_passes_while_the_name_is_looked_up_still_ends_the_read(monkeypatch):
    # The watchdog fires before any socket exists; the socket is shut down as soon as it connects, so the headers
    # that follow are not waited for.
    import socket as sockets
    import time as clock
    _no_proxies(monkeypatch)
    lookup = sockets.getaddrinfo

    def slow(*args, **kwargs):
        clock.sleep(1.5)
        return lookup(*args, **kwargs)
    server, base = _trickle_server(b"HTTP/1.1 200 OK\r\n", _forever(b"X"), lasts=6)
    monkeypatch.setattr(copies, "READ_DEADLINE", 1)
    monkeypatch.setattr(sockets, "getaddrinfo", slow)
    started = clock.monotonic()
    try:
        with pytest.raises(copies.Transient) as caught:
            copies._fetch({"base": base, "auth": "Bearer t"}, "/envelopes/e")
    finally:
        server.close()
    assert caught.value.args[0] == "docusign_read_timeout" and clock.monotonic() - started < 3.5


def test_a_read_closes_the_sockets_its_watch_held(monkeypatch):
    # The duplicates the watch held are closed when the read ends, not left to the collector (a cancelled timer can
    # still hold the watch for a while).
    import socket as sockets
    _no_proxies(monkeypatch)
    made, dup = [], sockets.socket.dup

    def recorded(self):
        made.append(dup(self))
        return made[-1]
    monkeypatch.setattr(sockets.socket, "dup", recorded)
    server, base = _trickle_server(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}",
                                   [])
    try:
        assert copies._fetch({"base": base, "auth": "Bearer t"}, "/envelopes/e") == {}
    finally:
        server.close()
    assert made and [held.fileno() for held in made] == [-1] * len(made)


@pytest.mark.parametrize("late", [False, True], ids=["in-time", "too-slow"])
def test_a_claim_recorded_too_late_for_a_whole_check_starts_none(on_db, monkeypatch, late):
    # CodeRabbit on #1668: claimed_until is set before the claim's update runs. An update so slow that the claim no
    # longer covers a whole check (its sign-in, three reads and two writes, each to its deadline) starts none, since
    # another check could take the copy over halfway and repeat DocuSign's and the store's work. No try is counted; the
    # claim runs out on its own. The room is worked out here, not taken from the module.
    docusign, store = wire(monkeypatch)
    whole = 4 * (copies.READ_DEADLINE + copies.WAIT_MARGIN) + 2 * copies.STORE_DEADLINE
    room = copies.CLAIM.total_seconds() - whole
    readings = [0.0, room + (1 if late else -1)]                 # before the claim's update, then after it
    monkeypatch.setattr(copies, "_clock", lambda: readings.pop(0) if readings else 0.0)

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        state = await copies.fetch_and_verify(db, request_row(), now=NOW)
        signed = (await stored(db))["signed_copy"]
        if late:
            assert state == copies.PENDING and docusign.calls == [] and store.puts == []
            assert signed == {"claimed_until": (NOW + copies.CLAIM).isoformat()}       # no try counted
        else:
            assert state == copies.VERIFIED and len(docusign.calls) == 3
    on_db(scenario)


@pytest.mark.parametrize("woken", [True, False], ids=["after-the-deadline", "before-it"])
def test_an_odd_error_from_a_read_the_watchdog_woke_is_the_deadline(monkeypatch, woken):
    # Review at 4c22f533: a TLS read whose socket is shut down under it can raise an SSL error, neither a requests
    # nor a urllib3 one; once the watchdog has fired, that is the deadline. Before it fires, the error is the read's.
    import ssl
    import threading
    shut = threading.Event()

    class Raw:
        def shutdown(self):
            shut.set()

        def read1(self, amt, decode_content=True):
            if woken:
                shut.wait(5)
            raise ssl.SSLError("bad record mac")

    r = Response()
    r.raw = Raw()
    _get(monkeypatch, r)
    monkeypatch.setattr(copies, "READ_DEADLINE", 0.5)
    if woken:
        with pytest.raises(copies.Transient) as caught:
            copies._fetch(SESSION, "/envelopes/e/documents/combined", kind="document")
        assert caught.value.args[0] == "docusign_read_timeout" and r.closed
    else:
        with pytest.raises(ssl.SSLError):
            copies._fetch(SESSION, "/envelopes/e/documents/combined", kind="document")
        assert r.closed


# ---------- CodeRabbit and the review at 0763a87b: the store's time, proxies, a worker never free ----------

def test_a_claim_leaves_room_for_a_whole_check():
    # Review at 0763a87b: were a deadline raised past what the claim covers, every check would stop before it starts.
    whole = 4 * (copies.READ_DEADLINE + copies.WAIT_MARGIN) + 2 * copies.STORE_DEADLINE
    assert copies._whole_check() == whole
    assert copies.CLAIM.total_seconds() - whole >= 60


@pytest.mark.parametrize("slow", [copies.DOCUMENT_KIND, copies.CERTIFICATE_KIND], ids=["document", "certificate"])
def test_a_store_that_does_not_answer_is_given_up_and_tried_again(on_db, monkeypatch, slow):
    # CodeRabbit on #1668: each private write has its own deadline, which the claim's length counts. Either may be
    # the slow one (review at 8a08740d).
    import time as clock

    class Silent(FakeStore):
        async def put_private(self, key, data, content_type):
            if key.split("/")[1] == slow:
                await asyncio.sleep(5)
            return await super().put_private(key, data, content_type)
    docusign, _ = wire(monkeypatch, store=Silent())
    monkeypatch.setattr(copies, "STORE_DEADLINE", 0.2)

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        started = clock.monotonic()
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.PENDING
        took = clock.monotonic() - started
        signed = (await stored(db))["signed_copy"]
        assert signed["last_error"] == "storage_write_timeout" and signed["attempts"] == 1 and took < 2
    on_db(scenario)


def test_reads_never_go_through_a_proxy(monkeypatch):
    # CodeRabbit on #1668: a proxy's pool would connect unwatched, so a DocuSign read uses none, whatever the
    # environment says, and its worker ends at the deadline. The proxy here never answers and notes any connection.
    import socket as sockets
    import threading
    import time as clock
    _no_proxies(monkeypatch)
    proxy, reached = sockets.socket(), threading.Event()
    proxy.bind(("127.0.0.1", 0))
    proxy.listen(1)
    proxy.settimeout(8)       # closing the socket does not wake accept() on Linux; this ends the thread (review at 460b6703)

    def note():
        try:
            conn, _ = proxy.accept()
        except OSError:
            return
        reached.set()
        clock.sleep(6)
        conn.close()
    threading.Thread(target=note, daemon=True).start()
    proxy_base = f"http://127.0.0.1:{proxy.getsockname()[1]}"
    server, base = _trickle_server(b"HTTP/1.1 200 OK\r\n", _forever(b"X"), lasts=6)     # a header that never ends
    for key in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(key, proxy_base)
    monkeypatch.setattr(copies, "READ_DEADLINE", 1)
    started = clock.monotonic()
    try:
        with pytest.raises(copies.Transient) as caught:
            copies._fetch({"base": base, "auth": "Bearer t"}, "/envelopes/e")
    finally:
        server.close()
        proxy.close()
    assert caught.value.args[0] == "docusign_read_timeout" and clock.monotonic() - started < 3
    assert not reached.is_set()                                   # nothing went to the proxy


def test_a_read_that_never_got_a_worker_is_busy_not_a_docusign_timeout(monkeypatch):
    # Review at 0763a87b: with every one of DocuSign's workers taken, a call that never started was never sent.
    import threading
    from concurrent.futures import ThreadPoolExecutor
    release = threading.Event()
    one = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docusign-read")
    monkeypatch.setattr(copies, "_READS", one)
    monkeypatch.setattr(copies, "READ_DEADLINE", 0.3)
    monkeypatch.setattr(copies, "WAIT_MARGIN", 0.1)

    async def check():
        stuck = asyncio.ensure_future(copies._within("docusign_read_timeout", release.wait, 5))
        await asyncio.sleep(0.05)                                   # the one worker is now taken
        with pytest.raises(copies.Transient) as queued:
            await copies._within("docusign_read_timeout", lambda: "never")
        with pytest.raises(copies.Transient) as running:
            await stuck
        return queued.value.args[0], running.value.args[0]
    try:
        assert asyncio.run(check()) == ("docusign_busy", "docusign_read_timeout")
    finally:
        release.set()
        one.shutdown(wait=True)


def test_a_check_waits_on_no_shared_worker(on_db, monkeypatch):
    # CodeRabbit on #1668: each PDF is read, checked and hashed on the read's own worker, so a check's DocuSign steps
    # wait on no shared worker (asyncio.to_thread's): with those all taken, a check still finishes well within its
    # claim, asking DocuSign once. This store uses no worker; the real store's writes are bounded by STORE_DEADLINE
    # and have their own test (review at 460b6703).
    import threading
    import time as clock
    from concurrent.futures import ThreadPoolExecutor
    docusign, store = wire(monkeypatch)
    release = threading.Event()

    async def scenario(db):
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        taken = loop.run_in_executor(None, release.wait, 5)          # the one shared worker is now taken
        await db[REQUESTS].insert_one(request_row())
        started = clock.monotonic()
        try:
            state = await copies.fetch_and_verify(db, request_row(), now=NOW)
            took = clock.monotonic() - started
        finally:
            release.set()
            await taken
        assert state == copies.VERIFIED and took < 2 and len(docusign.calls) == 3 and len(store.puts) == 2
    on_db(scenario)


def test_a_retry_pass_ends_at_a_store_that_does_not_answer(on_db, monkeypatch):
    # Review at 8a08740d: a write still running past its deadline holds one of the shared workers the store writes
    # on, so a pass stops at the first such copy rather than piling more up; the rest stay due for the next pass.
    class Silent(FakeStore):
        async def put_private(self, key, data, content_type):
            await asyncio.sleep(5)
            return key
    wire(monkeypatch, store=Silent())
    monkeypatch.setattr(copies, "STORE_DEADLINE", 0.2)

    async def scenario(db):
        first = {"state": "pending", "attempts": 0, "next_at": (NOW - timedelta(minutes=5)).isoformat()}
        second = {**first, "next_at": (NOW - timedelta(minutes=4)).isoformat()}
        await db[REQUESTS].insert_many([request_row("req-1", signed_copy=first), request_row("req-2", signed_copy=second)])
        counts = await copies.retry_due(db, now=NOW)
        assert (counts["selected"], counts["ran"], counts["deferred"]) == (2, 1, 1)
        assert (await stored(db, "req-1"))["signed_copy"]["last_error"] == "storage_write_timeout"
        assert (await stored(db, "req-2"))["signed_copy"] == second                  # untouched, still due
    on_db(scenario)


def test_a_write_queued_behind_busy_shared_workers_is_given_up_and_never_runs_late(on_db, monkeypatch):
    # CodeRabbit on #1668: the S3 store writes on asyncio.to_thread's shared workers. With them all taken, the check
    # waits only its write's deadline; the queued write is cancelled, never run once a worker frees, so no late write
    # overlaps the next check; the copy stays pending, and the next check stores each file once and verifies it.
    import threading
    from concurrent.futures import ThreadPoolExecutor
    puts = []

    class Client:
        def put_object(self, **kw):
            puts.append(kw["Key"])
    s3 = object.__new__(storage.S3CompatibleStorage)
    s3._client, s3.bucket, s3.endpoint_url = Client(), "bucket-x", "https://store.example"
    docusign, _ = wire(monkeypatch)
    monkeypatch.setattr(storage, "get_provider", lambda: s3)
    monkeypatch.setattr(copies, "STORE_DEADLINE", 0.3)
    release = threading.Event()

    async def scenario(db):
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        taken = loop.run_in_executor(None, release.wait, 5)          # the one shared worker is now taken
        await db[REQUESTS].insert_one(request_row())
        try:
            assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.PENDING
        finally:
            release.set()
            await taken
        await asyncio.sleep(0.3)                                      # a queued write would run now
        assert (await stored(db))["signed_copy"]["last_error"] == "storage_write_timeout" and puts == []
        assert await copies.fetch_and_verify(db, await stored(db), now=NOW + copies.BACKOFF[0]) == copies.VERIFIED
        assert [key.split("/")[1] for key in puts] == [copies.DOCUMENT_KIND, copies.CERTIFICATE_KIND]
    on_db(scenario)


def test_retry_counts_unique_copies_when_pending_finishes_during_selection(on_db, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCursor

    provider = FakeDocuSign()
    wire(monkeypatch, provider)
    check = copies.fetch_and_verify
    to_list = AsyncIOMotorCursor.to_list
    selected = []

    async def observe_check(db, doc, **kwargs):
        selected.append(doc["id"])
        return await check(db, doc, **kwargs)

    async def scenario(db):
        pending = {"state": "pending", "attempts": 0, "next_at": NOW.isoformat()}
        await db[REQUESTS].insert_many([request_row(signed_copy=pending), request_row("req-2")])
        interleaved = False

        async def hold_follow_up(*_args, **_kwargs):
            # The other worker has stored its verified copy. Leave its
            # normal follow-up for the retry to pick up.
            return None

        async def finish_after_read(cursor, length=None):
            nonlocal interleaved
            rows = await to_list(cursor, length)
            if not interleaved and [row.get("id") for row in rows] == ["req-1"]:
                interleaved = True
                with monkeypatch.context() as worker:
                    worker.setattr(copies, "_follow_up", hold_follow_up)
                    assert await check(db, rows[0], now=NOW) == copies.VERIFIED
                provider.envelope_json = envelope("req-2")
            return rows

        monkeypatch.setattr(AsyncIOMotorCursor, "to_list", finish_after_read)
        monkeypatch.setattr(copies, "fetch_and_verify", observe_check)
        counts = await copies.retry_due(db, now=NOW, limit=2)
        assert interleaved and counts["selected"] == 2
        assert selected == ["req-1", "req-2"]
        assert counts["ran"] == 1
        assert (await stored(db, "req-2"))["signed_copy"]["state"] == copies.VERIFIED
        assert provider.calls.count("/envelopes/env-req-1/documents/combined") == 1

    on_db(scenario)
