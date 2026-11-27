"""FF-30-R006 F1a: the cases the mutation run at 460b6703 (f1a6) showed missing, F09, F35 and F42, and the order of
the two PDF reads (O01, review at 460b6703). In a file of their own, so the earlier file's catches still count (lead,
23 Nov 2026 00:42Z). Fixtures and fakes are the signed-copy tests' own; DocuSign and storage are faked there.

F1b: the two cases the mutation run at 57c7d73e (f1b2) showed missing, G12 and K08, are here for the same reason: no
F1b mutant's catching test is in this file, and no source changes. Their fixtures are the F1b tests' own."""
import pytest

from core import docusign_signed_copies as copies
from core import guardian_envelopes as fanout
from core import lease_agreements
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from test_docusign_sending import ds, minor_setup, on_mongo, send  # noqa: F401 - ds and on_mongo are fixtures
from test_ff30_r006_f1b_waits import (  # noqa: F401 - leases is a fixture
    copies_on, lease_request, lease_status, leases, mark)
from test_ff30_r006_signed_copies import (  # noqa: F401 - on_db is a fixture
    NOW, SESSION, FakeDocuSign, Response, _get, envelope, on_db, request_row, stored, wire)
from test_guardian_envelopes import children, complete, voids  # noqa: F401 - voids is a fixture
from test_onboarding_recovery_commands import run_db


def test_a_signer_with_a_signing_time_but_not_completed_is_never_verified(on_db, monkeypatch):
    # F09: DocuSign's "signed" (signed, not yet completed) carries a signing time, so the status alone says it is not
    # done (the earlier case had no signing time, so the time check refused it either way; review at 8f561987).
    signers = [
        {"recipientId": "1", "routingOrder": "1", "status": "completed", "signedDateTime": "2026-11-22T17:50:00Z"},
        {"recipientId": "2", "routingOrder": "2", "status": "signed", "signedDateTime": "2026-11-22T17:59:00Z"}]
    _, store = wire(monkeypatch, FakeDocuSign(envelope_json=envelope(recipients={"signers": signers})))

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.MISMATCH
        signed = (await stored(db))["signed_copy"]
        assert signed["reason"] == "envelope_signer_not_completed" and store.puts == []
    on_db(scenario)


def test_fetch_a_failure_whose_body_reads_as_an_envelope_is_tried_again(monkeypatch):
    # F35: the status decides, not whether the body parses (an empty 500 failed to parse either way).
    response = Response(status=500, body={"status": "completed", "envelopeId": "env-req-1"})
    _get(monkeypatch, response)
    with pytest.raises(copies.Transient) as caught:
        copies._fetch(SESSION, "/envelopes/env-req-1")
    assert caught.value.args[0] == "docusign_read_failed" and response.closed


def test_the_mode_recorded_is_the_envelopes_own_even_if_this_deployments_answer_changes(on_db, monkeypatch):
    # F42: the envelope's own mode, else this deployment's. A copy sent in another mode is held, and mode() reads only
    # the environment, so in production the two are always the same when a mode was recorded: this pins the rule as
    # written, with this deployment's answer made to change during the check (review at 8f561987). The earlier test
    # set both to "live", so it passed either way.
    wire(monkeypatch)
    answers = iter(["live"])                           # the hold's reading; every later answer says "sandbox"
    monkeypatch.setattr(copies, "_mode", lambda env=None: next(answers, "sandbox"))

    async def scenario(db):
        live = request_row()
        live["docusign_send"]["sent"]["mode"] = "live"
        await db[REQUESTS].insert_many([live, request_row("req-2")])
        assert await copies.fetch_and_verify(db, live, now=NOW) == copies.VERIFIED
        wire(monkeypatch, FakeDocuSign(envelope_json=envelope("req-2")))
        assert await copies.fetch_and_verify(db, request_row("req-2"), now=NOW) == copies.VERIFIED
        assert (await stored(db))["signed_copy"]["mode"] == "live"
        assert (await stored(db, "req-2"))["signed_copy"]["mode"] == "sandbox"     # none recorded: this deployment's
    on_db(scenario)


def test_the_document_is_checked_before_the_certificate_is_read(on_db, monkeypatch):
    # O01 (review at 460b6703): a document that fails its check ends the check before the certificate is downloaded.
    docusign, store = wire(monkeypatch, FakeDocuSign(document=b"<html>not a pdf</html>"))

    async def scenario(db):
        await db[REQUESTS].insert_one(request_row())
        assert await copies.fetch_and_verify(db, request_row(), now=NOW) == copies.MISMATCH
        assert (await stored(db))["signed_copy"]["reason"] == "document_not_pdf" and store.puts == []
        assert [path.rsplit("/", 1)[-1] for path in docusign.calls] == ["env-req-1", "combined"]
    on_db(scenario)


# ---------- F1b: the cases the run at 57c7d73e showed missing ----------

class _Between:
    """The database, with the minor's request read straight after every write to its collection: what a reader
    (paperwork review) finds between settle's writes."""

    def __init__(self, db, seen):
        self._db, self._seen = db, seen

    def __getitem__(self, name):
        return _BetweenCollection(self._db[name], self._seen) if name == REQUESTS else self._db[name]

    def __getattr__(self, name):
        return getattr(self._db, name)


class _BetweenCollection:
    def __init__(self, collection, seen):
        self._collection, self._seen = collection, seen

    async def update_one(self, *args, **kwargs):
        result = await self._collection.update_one(*args, **kwargs)
        parent = await self._collection.find_one({"id": "req-1"}, {"_id": 0}) or {}
        if parent.get(fanout.CONSENT_FIELD):
            self._seen.append(parent.get("provider_completion_evidence"))
        return result

    def __getattr__(self, name):
        return getattr(self._collection, name)


def test_a_consent_counted_on_a_verified_copy_reads_verified_from_its_first_write(on_mongo, ds, voids, monkeypatch):
    # G12: since 57c7d73e the counted copy's evidence is also upgraded after the winner is read, so the end state is
    # the same whichever write sets it (the earlier test read only the end state). What the consent's own write
    # keeps: with the switch on, no reader finds a counted consent resting on the callback alone, even between
    # settle's writes.
    copies_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        signed = await mark(db, await complete(db, mom, "2026-10-28T10:00:00Z"), "verified")
        seen = []
        consent = await fanout.settle(_Between(db, seen), collection=REQUESTS, child=signed)
        assert consent["row_id"] == mom["id"]
        assert seen and set(seen) == {"signed_copy_verified"}            # every read once the consent exists
    on_mongo(scenario)


def test_a_follow_up_another_pass_marked_first_is_not_counted_again(_require_mongo, monkeypatch, leases):
    # K08: two passes can follow up the same final copy (the hourly retry and a webhook replay). Both run what waited
    # on it, which changes nothing the second time, and only the pass whose marker lands counts it. The earlier test
    # made the follow-up fail, so it never reached the marker.
    copies_on(monkeypatch)
    wire(monkeypatch)
    real, other = lease_agreements.start_linked_lease, "2026-11-22T18:00:00+00:00"

    async def raced(db, request_id):
        started = await real(db, request_id)       # the other pass marks the copy here, before this one's marker
        await db[REQUESTS].update_one({"id": request_id}, {"$set": {"signed_copy.followed_up_at": other}})
        return started
    monkeypatch.setattr(lease_agreements, "start_linked_lease", raced)

    async def check(db):
        gid, _ = await lease_request(db, signed_copy={"state": "verified"})
        counts = await copies.retry_due(db, now=NOW)
        assert (counts["selected"], counts["followed_up"], counts["follow_up_failed"]) == (1, 0, 0)
        assert not copies.pass_failed(counts) and await lease_status(db, gid) == "active"
        signed = (await db[REQUESTS].find_one({"id": "doc_req_lease"}))["signed_copy"]
        assert signed["followed_up_at"] == other and "follow_up_attempts" not in signed
        assert (await copies.retry_due(db, now=NOW))["selected"] == 0                        # done: not picked again
    run_db(check)
