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

    def __init__(self, envelope_json=None, document=PDF, certificate=CERT, status=200):
        self.envelope_json = envelope_json if envelope_json is not None else envelope()
        self.document, self.certificate, self.status = document, certificate, status
        self.calls = []

    def __call__(self, env, path, *, params=None, kind="json"):
        self.calls.append(path)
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


def wire(monkeypatch, docusign=None, store=None):
    docusign = docusign or FakeDocuSign()
    store = store or FakeStore()
    monkeypatch.setattr(copies, "_fetch", docusign)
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
        assert signed["signers"] == [{"routing_order": 1, "signed_at": "2026-11-22T17:50:00Z"},
                                     {"routing_order": 2, "signed_at": "2026-11-22T17:59:00Z"}]
        assert signed["envelope_completed_at"] == "2026-11-22T17:59:00Z"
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
        {"recipientId": "2", "routingOrder": "2", "status": "completed"}]}}, "envelope_signer_not_completed")],
    ids=["status", "no-completion-time", "another-request", "no-request-field", "other-signers", "a-signer-not-done",
         "a-signer-with-no-signing-time"])
def test_an_envelope_that_does_not_check_out_is_never_verified(on_db, monkeypatch, case, over, code):
    docusign, store = wire(monkeypatch, FakeDocuSign(envelope_json=envelope(**over)))

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.MISMATCH
        row = await stored(db)
        assert row["signed_copy"]["state"] == "mismatch" and row["signed_copy"]["reason"] == code
        assert row["provider_attention"] is True and store.puts == []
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
        assert row["signed_copy"]["reason"] == code and row["provider_attention"] is True and store.puts == []
    on_db(scenario)


def test_a_check_that_finishes_after_another_verified_the_copy_changes_nothing(on_db, monkeypatch):
    calls = []

    def slow(env, path, *, params=None, kind="json"):
        calls.append(path)
        raise copies.Transient("docusign_unreachable")
    wire(monkeypatch, slow)

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        row = await stored(db)
        real = copies._check_and_store

        async def overtaken(row, *, env):
            # Another check verifies the copy while this one is still asking DocuSign.
            await db[REQUESTS].update_one({"id": row["id"]}, {"$set": {"signed_copy": {"state": "verified"}}})
            return await real(row, env=env)
        monkeypatch.setattr(copies, "_check_and_store", overtaken)
        assert await copies.fetch_and_verify(db, row, now=NOW) == copies.VERIFIED
        assert (await stored(db))["signed_copy"] == {"state": "verified"}   # the later pending write was refused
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
        assert row["provider_attention"] is True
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


def test_live_mode_is_recorded_as_live(on_db, monkeypatch):
    wire(monkeypatch)
    monkeypatch.setattr(copies, "_mode", lambda env=None: "live")

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        await copies.fetch_and_verify(db, request_row(), now=NOW)
        assert (await stored(db))["signed_copy"]["mode"] == "live"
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


def test_the_retry_takes_due_copies_oldest_first_and_at_most_its_limit(on_db, monkeypatch):
    docusign, _ = wire(monkeypatch)
    order = []
    real = copies.fetch_and_verify

    async def spy(db, doc, *, env=None, now=None):
        order.append(doc["id"])
        return await real(db, doc, env=env, now=now)
    monkeypatch.setattr(copies, "fetch_and_verify", spy)

    async def scenario(db):
        rows = [("late", NOW - timedelta(minutes=1)), ("early", NOW - timedelta(hours=3)),
                ("later", NOW - timedelta(minutes=30)), ("future", NOW + timedelta(minutes=5))]
        for rid, at in rows:
            pending = {"state": "pending", "attempts": 1, "next_at": at.isoformat()}
            await db[REQUESTS].insert_one(request_row(rid, signed_copy=pending))
        await db[REQUESTS].insert_one(request_row("done", signed_copy={"state": "verified"}))
        assert await copies.retry_due(db, now=NOW, limit=2) == 2
        assert order == ["early", "later"]
        assert await copies.retry_due(db, now=NOW) == 1 and order[-1] == "late"
    on_db(scenario)


def test_the_retry_reads_nothing_with_the_switch_off(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send")

    class NoDb:
        def __getitem__(self, name):
            raise AssertionError("the retry must not read the database with the switch off")
        __getattr__ = __getitem__
    assert asyncio.run(copies.retry_due(NoDb(), now=NOW)) == 0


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
    docusign, store = wire(monkeypatch)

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
