"""FF-30-R006 F1a: the cases the mutation run at 460b6703 (f1a6) showed missing, F09, F35 and F42, and the order of
the two PDF reads (O01, review at 460b6703). In a file of their own, so the earlier file's catches still count (lead,
23 Nov 2026 00:42Z). Fixtures and fakes are the signed-copy tests' own; DocuSign and storage are faked there."""
import pytest

from core import docusign_signed_copies as copies
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from test_ff30_r006_signed_copies import (  # noqa: F401 - on_db is a fixture
    NOW, SESSION, FakeDocuSign, Response, _get, envelope, on_db, request_row, stored, wire)


def test_a_signer_with_a_signing_time_but_not_completed_is_never_verified(on_db, monkeypatch):
    # F09: DocuSign's "signed" (signed, not yet completed) carries a signing time, so the status alone says it is not
    # done (the earlier case had no signing time, so the time check refused it either way; review at 8f561987).
    signers = [
        {"recipientId": "1", "routingOrder": "1", "status": "completed", "signedDateTime": "2026-11-22T17:50:00Z"},
        {"recipientId": "2", "routingOrder": "2", "status": "signed", "signedDateTime": "2026-11-22T17:59:00Z"}]
    docusign, store = wire(monkeypatch, FakeDocuSign(envelope_json=envelope(recipients={"signers": signers})))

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
