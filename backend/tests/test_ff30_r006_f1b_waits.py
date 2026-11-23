"""FF-30-R006 F1b (lead FQ-1, 22 Nov 2026): with the signed-copies switch on, what a completed agreement starts waits
for its verified signed copy. Lease start waits; a guardian's copy counts as the minor's consent only once its own
copy is verified, the first in completion order; a copy that cannot be verified never counts and goes to staff; and
once a copy is verified, the check itself settles the guardian copies and starts the lease. Off, nothing changes.

Real Mongo. DocuSign and storage are the signed-copy tests' fakes; guardian copies are sent through the sending
tests' fakes."""
import pytest

from core import docusign_signed_copies as copies
from core import guardian_envelopes as fanout
from core import hlc_features, lease_agreements
from core import leasee_grants as lg
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from test_docusign_sending import ds, minor_setup, on_mongo, send  # noqa: F401 - ds and on_mongo are fixtures
from test_ff07_r002_docusign_lease_activation import WEBHOOK_ENV, _payload, _post, _seed  # noqa: E402
from test_ff30_r006_signed_copies import NOW, FakeDocuSign, envelope, wire  # noqa: E402
from test_guardian_envelopes import children, complete, voids  # noqa: F401 - voids is a fixture
from test_onboarding_recovery_commands import run_db  # noqa: E402

ON = "docusign_send,signature_webhook_gate,docusign_signed_copies"
SIGNERS = [{"role": "subject", "user_id": "lessee-1", "routing_order": 1},
           {"role": "countersigner", "user_id": "mgr", "routing_order": 2}]


@pytest.fixture
def leases(monkeypatch):
    async def quiet(**kwargs):
        return None
    from core import audit
    monkeypatch.setattr(audit, "record", quiet)
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.LEASE_AGREEMENT_ACTIVATION)
    for key, value in WEBHOOK_ENV.items():                 # the FF-07 tests' webhook settings
        monkeypatch.setenv(key, value)


def copies_on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    monkeypatch.setattr(copies, "_mode", lambda env=None: "sandbox")


async def lease_request(db, **fields):
    """The FF-07 lease request, completed and sent by EquineSync."""
    gid = await _seed(db)
    await db[REQUESTS].update_one({"id": "doc_req_lease"}, {"$set": {
        "status": "completed", "local_status": "completed",
        "docusign_send": {"state": "sent", "sent": {"signers": SIGNERS, "mode": "sandbox"}}, **fields}})
    return gid, await db[REQUESTS].find_one({"id": "doc_req_lease"}, {"_id": 0})


async def lease_status(db, gid):
    return (await db[lg.COLLECTION].find_one({"id": gid}, {"_id": 0}))["status"]


# ---------- lease start ----------

@pytest.mark.parametrize("signed", [None, {"state": "pending", "attempts": 1}, {"state": "failed", "attempts": 5},
                                    {"state": "mismatch", "reason": "envelope_signers_mismatch"}],
                         ids=["no-copy-yet", "pending", "failed", "mismatch"])
def test_a_lease_waits_for_its_verified_signed_copy(_require_mongo, monkeypatch, leases, signed):
    copies_on(monkeypatch)

    async def check(db):
        gid, row = await lease_request(db, **({"signed_copy": signed} if signed else {}))
        assert await lease_agreements.start_from_signed_request(db, row) is False
        assert await lease_status(db, gid) == "pending"
        await db[REQUESTS].update_one({"id": row["id"]}, {"$set": {"signed_copy": {"state": "verified"}}})
        assert await lease_agreements.start_from_signed_request(db, await db[REQUESTS].find_one(
            {"id": row["id"]}, {"_id": 0})) is True
        assert await lease_status(db, gid) == "active"
    run_db(check)


def test_with_the_switch_off_a_lease_starts_on_completion_as_before(_require_mongo, monkeypatch, leases):
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send,signature_webhook_gate")   # signed copies off

    async def check(db):
        gid, row = await lease_request(db)
        assert await lease_agreements.start_from_signed_request(db, row) is True
        assert await lease_status(db, gid) == "active"
    run_db(check)


def test_the_gated_webhook_leaves_the_lease_waiting_for_the_check(_require_mongo, monkeypatch, leases):
    copies_on(monkeypatch)
    checks = []
    monkeypatch.setattr(copies, "check_soon", lambda db, doc: checks.append(doc["id"]))

    async def check(db):
        gid, _ = await lease_request(db)
        await db[REQUESTS].update_one({"id": "doc_req_lease"}, {"$set": {"status": "sent", "local_status": "sent"}})
        done = await _post(db, _payload("env-lease-1", "completed"))
        assert done.status_code == 200, done.text
        assert await lease_status(db, gid) == "pending" and checks == ["doc_req_lease"]
        assert (await db[REQUESTS].find_one({"id": "doc_req_lease"}))["signed_copy"]["state"] == "pending"
    run_db(check)


def test_once_its_copy_is_verified_the_check_starts_the_lease(_require_mongo, monkeypatch, leases):
    copies_on(monkeypatch)
    wire(monkeypatch, FakeDocuSign(envelope_json=envelope("doc_req_lease")))

    async def check(db):
        gid, row = await lease_request(db)
        assert await copies.fetch_and_verify(db, row, now=NOW) == copies.VERIFIED
        assert await lease_status(db, gid) == "active"
    run_db(check)


def test_a_lease_whose_copy_cannot_be_verified_never_starts(_require_mongo, monkeypatch, leases):
    copies_on(monkeypatch)
    wire(monkeypatch, FakeDocuSign(envelope_json=envelope("doc_req_lease", status="sent")))

    async def check(db):
        gid, row = await lease_request(db)
        assert await copies.fetch_and_verify(db, row, now=NOW) == copies.MISMATCH
        assert await lease_status(db, gid) == "pending"
    run_db(check)


def test_the_linked_lease_start_lives_in_core_and_finds_a_guardian_copys_request(_require_mongo, monkeypatch, leases):
    # Moved from routes/document_signatures.py so the check can start a lease; unchanged with the switch off.
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send")

    async def check(db):
        gid, parent = await lease_request(db)
        child = fanout.child_row(parent, "guardian-1", ["guardian-1"])
        await db[REQUESTS].insert_one(dict(child))
        await lease_agreements.start_linked_lease(db, child["id"])
        assert await lease_status(db, gid) == "active"
    run_db(check)


# ---------- guardian consent ----------

async def mark(db, row, state):
    await db[REQUESTS].update_one({"id": row["id"]}, {"$set": {"signed_copy": {"state": state}}})
    return await db[REQUESTS].find_one({"id": row["id"]}, {"_id": 0})


def test_a_guardians_copy_counts_only_once_its_own_copy_is_verified(on_mongo, ds, voids, monkeypatch):
    copies_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        signed = await complete(db, mom, "2026-10-28T10:00:00Z")
        assert await fanout.settle(db, collection=REQUESTS, child=signed) is None       # still being checked
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert fanout.CONSENT_FIELD not in parent and parent["local_status"] != "completed" and voids.calls == []
        dad, mom = await children(db)
        assert mom[fanout.ROLE_FIELD] == fanout.OPEN                                    # no winner yet
        consent = await fanout.settle(db, collection=REQUESTS, child=await mark(db, mom, "verified"))
        assert consent["row_id"] == mom["id"] and voids.calls == [dad["provider_envelope_id"]]
    on_mongo(scenario)


def test_an_earlier_copy_still_being_checked_holds_back_a_later_verified_one(on_mongo, ds, voids, monkeypatch):
    # So the consent never moves to a later copy and then back.
    copies_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        await complete(db, mom, "2026-10-28T10:00:00Z")
        dad = await mark(db, await complete(db, dad, "2026-10-28T10:05:00Z"), "verified")
        assert await fanout.settle(db, collection=REQUESTS, child=dad) is None
        consent = await fanout.settle(db, collection=REQUESTS, child=await mark(db, mom, "verified"))
        assert consent["row_id"] == mom["id"]
        dad, mom = await children(db)
        assert (mom[fanout.ROLE_FIELD], dad[fanout.ROLE_FIELD]) == (fanout.COUNTED, fanout.SUPERSEDED)
    on_mongo(scenario)


@pytest.mark.parametrize("state", ["failed", "mismatch"])
def test_a_copy_that_cannot_be_verified_never_counts_and_its_guardian_is_not_told(on_mongo, ds, voids, monkeypatch,
                                                                                   state):
    copies_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        mom = await mark(db, await complete(db, mom, "2026-10-28T10:00:00Z"), state)
        dad = await mark(db, await complete(db, dad, "2026-10-28T10:05:00Z"), "verified")
        consent = await fanout.settle(db, collection=REQUESTS, child=dad)
        assert consent["row_id"] == dad["id"]                                           # the next in order counts
        dad, mom = await children(db)
        assert mom[fanout.ROLE_FIELD] == fanout.NOT_COUNTED
        not_counted = await db.notifications.count_documents(
            {"event_type": "document_request.guardian_signature_not_counted"})
        assert not_counted == 0                                                          # not the guardian's doing
    on_mongo(scenario)


def test_when_no_signed_copy_can_be_verified_the_request_goes_to_staff_never_declined(on_mongo, ds, voids,
                                                                                      monkeypatch):
    copies_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        await mark(db, await complete(db, mom, "2026-10-28T10:00:00Z"), "mismatch")
        await db[REQUESTS].update_one({"id": dad["id"]}, {"$set": {"local_status": "declined", "status": "declined"}})
        assert await fanout.settle(db, collection=REQUESTS, child=await db[REQUESTS].find_one(
            {"id": mom["id"]}, {"_id": 0})) is None
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent["guardian_attention"] == "signed_copy_not_verified"
        assert parent["local_status"] not in ("declined", "completed") and "provider_attention" not in parent
    on_mongo(scenario)


def test_a_copy_still_being_checked_keeps_the_request_open_when_the_other_guardian_declined(on_mongo, ds, voids,
                                                                                             monkeypatch):
    # Every copy has ended, but one signed copy may yet be verified: the request is neither declined nor completed.
    copies_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        mom = await complete(db, mom, "2026-10-28T10:00:00Z")
        await db[REQUESTS].update_one({"id": dad["id"]}, {"$set": {"local_status": "declined", "status": "declined"}})
        assert await fanout.settle(db, collection=REQUESTS, child=mom) is None
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent["local_status"] not in ("declined", "completed") and "guardian_attention" not in parent
        consent = await fanout.settle(db, collection=REQUESTS, child=await mark(db, mom, "verified"))
        assert consent["row_id"] == mom["id"]
    on_mongo(scenario)


def test_with_the_switch_off_the_first_completed_copy_counts_as_before(on_mongo, ds, voids, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send,signature_webhook_gate")

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        consent = await fanout.settle(db, collection=REQUESTS, child=await complete(db, mom, "2026-10-28T10:00:00Z"))
        assert consent["row_id"] == mom["id"]
    on_mongo(scenario)


def test_once_a_guardians_copy_is_verified_the_check_records_the_consent(on_mongo, ds, voids, monkeypatch):
    copies_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        mom = await complete(db, mom, "2026-10-28T10:00:00Z")
        signers = [{"recipientId": str(s["routing_order"]), "routingOrder": str(s["routing_order"]),
                    "status": "completed", "signedDateTime": "2026-10-28T10:00:00Z"}
                   for s in mom["docusign_send"]["sent"]["signers"]]
        wire(monkeypatch, FakeDocuSign(envelope_json=envelope(mom["id"], recipients={"signers": signers})))
        assert await copies.fetch_and_verify(db, mom, now=NOW) == copies.VERIFIED
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent[fanout.CONSENT_FIELD]["row_id"] == mom["id"] and parent["local_status"] == "completed"
        await fanout.drain()                                   # the other copy's void runs after the settle
    on_mongo(scenario)


# ---------- a completed row the retry never saw ----------

def test_the_retry_checks_a_completed_sent_row_that_was_never_marked(_require_mongo, monkeypatch, leases):
    # Its mark failed and DocuSign never sent the event again (review at 12b49a67).
    copies_on(monkeypatch)
    docusign, _ = wire(monkeypatch, FakeDocuSign(envelope_json=envelope("doc_req_lease")))

    async def check(db):
        gid, row = await lease_request(db)
        await db[REQUESTS].insert_one({"id": "not-sent", "barn_id": "barn-1", "local_status": "completed",
                                       "status": "completed", "provider_envelope_id": "env-x"})
        counts = await copies.retry_due(db, now=NOW)
        assert counts["selected"] == 1 and counts[copies.VERIFIED] == 1
        assert (await db[REQUESTS].find_one({"id": row["id"]}))["signed_copy"]["state"] == copies.VERIFIED
        assert await lease_status(db, gid) == "active"
        assert "signed_copy" not in (await db[REQUESTS].find_one({"id": "not-sent"}))
    run_db(check)


def test_the_retry_reads_nothing_unmarked_with_the_switch_off(_require_mongo, monkeypatch, leases):
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send,signature_webhook_gate")
    docusign, _ = wire(monkeypatch)

    async def check(db):
        await lease_request(db)
        assert (await copies.retry_due(db, now=NOW))["selected"] == 0 and docusign.calls == []
    run_db(check)
