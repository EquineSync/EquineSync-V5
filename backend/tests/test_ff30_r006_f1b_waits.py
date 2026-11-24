"""FF-30-R006 F1b (lead FQ-1, 22 Nov 2026): with the signed-copies switch on, what a completed agreement starts waits
for its verified signed copy. Lease start waits; a guardian's copy counts as the minor's consent only once its own
copy is verified, the first in completion order; a copy that cannot be verified never counts and goes to staff; and
once a copy is verified, the check itself settles the guardian copies and starts the lease. Off, nothing changes.

Real Mongo. DocuSign and storage are the signed-copy tests' fakes; guardian copies are sent through the sending
tests' fakes."""
from datetime import timedelta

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


async def lease_request(db, envelope="env-lease-1", **fields):
    """The FF-07 lease request, completed and sent by EquineSync (with no envelope of its own: a minor's, whose
    guardians each get a copy)."""
    gid = await _seed(db, envelope=envelope)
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


@pytest.mark.parametrize("counted", ["pending", "verified", "another-request", "another-barn"])
def test_a_minors_lease_starts_on_the_counted_guardian_copy_only_once_it_is_verified(_require_mongo, monkeypatch,
                                                                                      leases, counted):
    # The minor's agreement has no envelope of its own: its counted guardian copy carries the signed copy.
    copies_on(monkeypatch)

    async def check(db):
        gid, parent = await lease_request(db, envelope=None)
        child = fanout.child_row(parent, "guardian-1", ["guardian-1"])
        if counted == "another-request":
            child[fanout.PARENT_FIELD] = "someone-elses-request"        # a verified copy, but not this request's
        if counted == "another-barn":
            child["barn_id"] = "barn-2"                                 # this request's id, another barn's row
        child["signed_copy"] = {"state": "pending" if counted == "pending" else "verified"}
        await db[REQUESTS].insert_one(dict(child))
        await db[REQUESTS].update_one({"id": parent["id"]}, {"$set": {fanout.CONSENT_FIELD: {"row_id": child["id"]}}})
        parent = await db[REQUESTS].find_one({"id": parent["id"]}, {"_id": 0})
        assert await lease_agreements.start_from_signed_request(db, parent) is (counted == "verified")
        assert await lease_status(db, gid) == ("active" if counted == "verified" else "pending")
    run_db(check)


def test_what_waited_on_a_verified_copy_runs_again_until_it_has_run(_require_mongo, monkeypatch, leases):
    # Review at c74c9382: a lease start that fails after the copy is verified must not be lost. The copy stays
    # verified, is not marked followed up, and the next pass of the retry starts the lease and marks it.
    copies_on(monkeypatch)
    docusign, _ = wire(monkeypatch, FakeDocuSign(envelope_json=envelope("doc_req_lease")))
    real = lease_agreements.start_linked_lease

    async def broken(db, request_id):
        raise RuntimeError("lease store unavailable")
    monkeypatch.setattr(lease_agreements, "start_linked_lease", broken)

    async def check(db):
        gid, row = await lease_request(db)
        report = {}
        assert await copies.fetch_and_verify(db, row, now=NOW, report=report) == copies.VERIFIED
        signed = (await db[REQUESTS].find_one({"id": row["id"]}))["signed_copy"]
        assert signed["state"] == copies.VERIFIED and "followed_up_at" not in signed and "unrecorded" not in report
        assert await lease_status(db, gid) == "pending"
        monkeypatch.setattr(lease_agreements, "start_linked_lease", real)
        calls = len(docusign.calls)
        later = NOW + copies.BACKOFF[0]                                                  # past its backoff
        counts = await copies.retry_due(db, now=later)
        assert counts["selected"] == 1 and counts[copies.VERIFIED] == 1 and len(docusign.calls) == calls  # no re-read
        assert await lease_status(db, gid) == "active" and counts["followed_up"] == 1
        assert "followed_up_at" in (await db[REQUESTS].find_one({"id": row["id"]}))["signed_copy"]
        assert (await copies.retry_due(db, now=later))["selected"] == 0                # done: not picked again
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
        # FQ-1: the status still reads completed at once; only the consent waits for the copy. Its evidence is the
        # callback until then, as an adult's is, so paperwork review shows the uncertainty (review at 60bcb20d).
        assert fanout.CONSENT_FIELD not in parent and parent["local_status"] == "completed" and voids.calls == []
        assert parent["provider_completion_evidence"] == "callback_only"
        again = await send(api)                                     # a guardian signed: not "copies ended"
        assert again.status_code == 409 and again.json()["detail"]["code"] == "already_signed"
        dad, mom = await children(db)
        assert mom[fanout.ROLE_FIELD] == fanout.OPEN                                    # no winner yet
        consent = await fanout.settle(db, collection=REQUESTS, child=await mark(db, mom, "verified"))
        assert consent["row_id"] == mom["id"] and voids.calls == [dad["provider_envelope_id"]]
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent["provider_completion_evidence"] == "signed_copy_verified"       # not the callback alone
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
        assert parent["local_status"] == "completed" and "provider_attention" not in parent         # signed, never declined
        assert fanout.CONSENT_FIELD not in parent and parent["provider_completion_evidence"] == "callback_only"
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
        assert parent["local_status"] == "completed" and "guardian_attention" not in parent      # signed, never declined
        assert fanout.CONSENT_FIELD not in parent
        consent = await fanout.settle(db, collection=REQUESTS, child=await mark(db, mom, "verified"))
        assert consent["row_id"] == mom["id"]
    on_mongo(scenario)


def test_a_copy_signed_first_but_heard_of_later_takes_the_consent_once_it_too_is_verified(on_mongo, ds, voids,
                                                                                          monkeypatch):
    # HLC's edge (23 Nov): guardian A signs first, but A's event arrives after B's. B's verified copy counts (and may
    # start the lease); the consent moves to A only once A is verified, so each was verified when it counted.
    copies_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        dad = await mark(db, await complete(db, dad, "2026-10-28T10:05:00Z"), "verified")
        assert (await fanout.settle(db, collection=REQUESTS, child=dad))["row_id"] == dad["id"]
        mom = await complete(db, mom, "2026-10-28T10:00:00Z")                       # earlier, heard of later
        assert (await fanout.settle(db, collection=REQUESTS, child=mom))["row_id"] == dad["id"]     # still checking
        assert (await fanout.settle(db, collection=REQUESTS, child=await mark(db, mom, "verified")))["row_id"] == mom["id"]
    on_mongo(scenario)


def test_a_guardian_settlement_that_fails_after_verification_is_run_again(on_mongo, ds, voids, monkeypatch):
    # Review at c74c9382: the settlement is called directly, so its failure is seen and the copy is not marked
    # followed up; the retry settles it on its next pass.
    copies_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        mom = await mark(db, await complete(db, mom, "2026-10-28T10:00:00Z"), "verified")
        real = fanout.settle

        async def broken(*args, **kwargs):
            raise RuntimeError("database hiccup")
        monkeypatch.setattr(fanout, "settle", broken)
        assert await copies.fetch_and_verify(db, mom, now=NOW) == copies.VERIFIED        # a replay of the final copy
        assert fanout.CONSENT_FIELD not in await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert "followed_up_at" not in (await db[REQUESTS].find_one({"id": mom["id"]}))["signed_copy"]
        monkeypatch.setattr(fanout, "settle", real)
        assert (await copies.retry_due(db, now=NOW + copies.BACKOFF[0]))[copies.VERIFIED] == 1
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent[fanout.CONSENT_FIELD]["row_id"] == mom["id"]
        assert "followed_up_at" in (await db[REQUESTS].find_one({"id": mom["id"]}))["signed_copy"]
        await fanout.drain()
    on_mongo(scenario)


def child_envelope(row, **over):
    """DocuSign's envelope for a guardian's copy, completed by that copy's own signers."""
    signers = [{"recipientId": str(s["routing_order"]), "routingOrder": str(s["routing_order"]), "status": "completed",
                "signedDateTime": "2026-10-28T10:00:00Z"} for s in row["docusign_send"]["sent"]["signers"]]
    return envelope(row["id"], recipients={"signers": signers}, **over)


def test_the_next_copy_counts_once_an_earlier_one_ends_mismatched(on_mongo, ds, voids, monkeypatch):
    # Review at 75e707f3: dad's copy is verified while mom's earlier one is still being checked, so nothing counts and
    # dad is followed up; mom's check then ends mismatched, and that, too, settles the request, so dad counts.
    copies_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        mom = await complete(db, mom, "2026-10-28T10:00:00Z")
        dad = await complete(db, dad, "2026-10-28T10:05:00Z")
        wire(monkeypatch, FakeDocuSign(envelope_json=child_envelope(dad)))
        assert await copies.fetch_and_verify(db, dad, now=NOW) == copies.VERIFIED
        assert fanout.CONSENT_FIELD not in await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        wire(monkeypatch, FakeDocuSign(envelope_json=child_envelope(mom, status="sent")))      # not what was sent
        assert await copies.fetch_and_verify(db, mom, now=NOW) == copies.MISMATCH
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent[fanout.CONSENT_FIELD]["row_id"] == dad["id"]
        assert "followed_up_at" in (await db[REQUESTS].find_one({"id": mom["id"]}))["signed_copy"]
        await fanout.drain()
    on_mongo(scenario)


def test_a_copy_that_fails_after_the_other_guardian_declined_goes_to_staff(on_mongo, ds, voids, monkeypatch):
    # Review at 75e707f3: the last try fails, and settling then flags the request for staff.
    copies_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        await db[REQUESTS].update_one({"id": dad["id"]}, {"$set": {"local_status": "declined", "status": "declined"}})
        mom = await complete(db, mom, "2026-10-28T10:00:00Z")
        await db[REQUESTS].update_one({"id": mom["id"]}, {"$set": {"signed_copy": {
            "state": "pending", "attempts": copies.MAX_ATTEMPTS - 1, "next_at": NOW.isoformat()}}})
        assert await fanout.settle(db, collection=REQUESTS, child=mom) is None               # still being checked
        wire(monkeypatch, FakeDocuSign(status=500))
        assert await copies.fetch_and_verify(db, await db[REQUESTS].find_one({"id": mom["id"]}, {"_id": 0}),
                                             now=NOW) == copies.FAILED
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent["guardian_attention"] == "signed_copy_not_verified"
    on_mongo(scenario)


def test_a_mismatched_copys_failed_follow_up_is_run_again_so_the_next_copy_counts(on_mongo, ds, voids, monkeypatch):
    # Review at 75e707f3: the retry runs the follow-up of any final copy that lacks it, not only a verified one.
    copies_on(monkeypatch)

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        await mark(db, await complete(db, dad, "2026-10-28T10:05:00Z"), "verified")
        await db[REQUESTS].update_one({"id": dad["id"]}, {"$set": {"signed_copy.followed_up_at": NOW.isoformat()}})
        mom = await mark(db, await complete(db, mom, "2026-10-28T10:00:00Z"), "mismatch")
        real = fanout.settle

        async def broken(*args, **kwargs):
            raise RuntimeError("database hiccup")
        monkeypatch.setattr(fanout, "settle", broken)
        assert await copies.fetch_and_verify(db, mom, now=NOW) == copies.MISMATCH           # its follow-up fails
        assert fanout.CONSENT_FIELD not in await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        monkeypatch.setattr(fanout, "settle", real)
        counts = await copies.retry_due(db, now=NOW + copies.BACKOFF[0])
        assert counts[copies.MISMATCH] == 1 and counts["followed_up"] == 1
        assert (await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0}))[fanout.CONSENT_FIELD]["row_id"] == dad["id"]
        await fanout.drain()
    on_mongo(scenario)


def test_a_follow_up_that_keeps_failing_backs_off_and_marks_the_pass_failed(_require_mongo, monkeypatch, leases):
    # Review at 75e707f3: a follow-up that raises every time is retried with backoff, not at the head of every pass,
    # and the pass is reported failed.
    copies_on(monkeypatch)
    wire(monkeypatch)

    async def broken(db, request_id):
        raise RuntimeError("always")
    monkeypatch.setattr(lease_agreements, "start_linked_lease", broken)

    async def check(db):
        await lease_request(db, signed_copy={"state": "verified"})
        counts = await copies.retry_due(db, now=NOW)
        assert (counts["selected"], counts["follow_up_failed"], counts["followed_up"]) == (1, 1, 0)
        assert copies.pass_failed(counts) and not copies.pass_failed({"selected": 1})
        signed = (await db[REQUESTS].find_one({"id": "doc_req_lease"}))["signed_copy"]
        assert signed["follow_up_attempts"] == 1 and signed["follow_up_next_at"] == (NOW + copies.BACKOFF[0]).isoformat()
        assert (await copies.retry_due(db, now=NOW))["selected"] == 0                        # waits for its backoff
        assert (await copies.retry_due(db, now=NOW + copies.BACKOFF[0]))["selected"] == 1
    run_db(check)


def test_a_replay_of_a_final_copy_waits_for_its_follow_ups_backoff(_require_mongo, monkeypatch, leases):
    # CodeRabbit on #1690: a follow-up that failed is not tried again by a replay before its backoff is due.
    copies_on(monkeypatch)
    wire(monkeypatch)
    tries = []

    async def broken(db, request_id):
        tries.append(request_id)
        raise RuntimeError("lease store unavailable")
    monkeypatch.setattr(lease_agreements, "start_linked_lease", broken)

    async def check(db):
        _, row = await lease_request(db, signed_copy={"state": "verified"})
        assert await copies.fetch_and_verify(db, row, now=NOW) == copies.VERIFIED and len(tries) == 1
        stored = await db[REQUESTS].find_one({"id": row["id"]}, {"_id": 0})
        assert await copies.fetch_and_verify(db, stored, now=NOW) == copies.VERIFIED and len(tries) == 1   # waits
        assert await copies.fetch_and_verify(db, stored, now=NOW + copies.BACKOFF[0]) == copies.VERIFIED
        assert len(tries) == 2                                                          # due: tried again
    run_db(check)


def test_a_follow_ups_backoff_runs_from_when_it_failed(_require_mongo, monkeypatch, leases):
    # CodeRabbit on #1690: a check that took six minutes before its follow-up failed still waits the full backoff.
    copies_on(monkeypatch)
    wire(monkeypatch)
    late = NOW + timedelta(minutes=6)
    times = iter([NOW, late])                          # the check's own time, then when the follow-up failed
    monkeypatch.setattr(copies, "_now", lambda now=None: now or next(times, late))     # like _now: a given time wins

    async def broken(db, request_id):
        raise RuntimeError("lease store unavailable")
    monkeypatch.setattr(lease_agreements, "start_linked_lease", broken)

    async def check(db):
        _, row = await lease_request(db, signed_copy={"state": "verified"})
        assert await copies.fetch_and_verify(db, row) == copies.VERIFIED
        signed = (await db[REQUESTS].find_one({"id": row["id"]}))["signed_copy"]
        assert signed["follow_up_next_at"] == (late + copies.BACKOFF[0]).isoformat()
    run_db(check)


# ---------- two follow-ups at once (CodeRabbit's summary on #1690 at f27ce75b; lead's ruling, 24 Nov 2026) ----------

async def stopped_half_way(monkeypatch, start):
    """A lease start that puts the lease in effect and stops before its lessee is on the horse."""
    real = lg._add_to_horse

    async def stop(db, horse_id, user_id):
        raise RuntimeError("stopped between the two writes")
    monkeypatch.setattr(lg, "_add_to_horse", stop)
    with pytest.raises(RuntimeError):
        await start()
    monkeypatch.setattr(lg, "_add_to_horse", real)


async def lessees_on_the_horse(db):
    return ((await db.horses.find_one({"id": "h-bella"})) or {}).get(lg.HORSE_FIELD) or []


def test_a_follow_up_that_lost_the_lease_start_leaves_the_copy_for_the_retry(_require_mongo, monkeypatch, leases):
    # Two follow-ups overlap on one final copy. The other one wins the lease start and stops between putting the
    # lease in effect and adding the lessee to the horse. This one lost: it must not mark the copy followed up, or
    # the retry would never finish the start (only a later DocuSign event would, as before F1b).
    copies_on(monkeypatch)
    wire(monkeypatch)
    real = lg.mark_agreement_in_effect

    async def lost(db, **kwargs):
        await stopped_half_way(monkeypatch, lambda: real(db, **kwargs))      # the other start wins here, then stops
        return await real(db, **kwargs)                                      # this one lost: AgreementConflict
    monkeypatch.setattr(lg, "mark_agreement_in_effect", lost)

    async def check(db):
        gid, _ = await lease_request(db, signed_copy={"state": "verified"})
        counts = await copies.retry_due(db, now=NOW)
        assert (counts["selected"], counts["followed_up"], counts["follow_up_failed"]) == (1, 0, 1)
        assert copies.pass_failed(counts)
        signed = (await db[REQUESTS].find_one({"id": "doc_req_lease"}))["signed_copy"]
        assert "followed_up_at" not in signed and signed["follow_up_next_at"] == (NOW + copies.BACKOFF[0]).isoformat()
        assert await lease_status(db, gid) == "active" and "lessee-1" not in await lessees_on_the_horse(db)
        monkeypatch.setattr(lg, "mark_agreement_in_effect", real)
        counts = await copies.retry_due(db, now=NOW + copies.BACKOFF[0])               # the retry finishes the start
        assert (counts["selected"], counts["followed_up"], counts["follow_up_failed"]) == (1, 1, 0)
        assert "lessee-1" in await lessees_on_the_horse(db)
        assert "followed_up_at" in (await db[REQUESTS].find_one({"id": "doc_req_lease"}))["signed_copy"]
        assert (await copies.retry_due(db, now=NOW + copies.BACKOFF[0]))["selected"] == 0   # done: not picked again
    run_db(check)


def test_a_guardian_copys_follow_up_that_lost_the_lease_start_is_left_for_the_retry(
        _require_mongo, monkeypatch, leases):
    # A minor's request is never sent itself, so a minor's follow-up always runs on the counted guardian copy's row:
    # its settlement first, then the lease start through its request. The same overlap there (review of #1713).
    copies_on(monkeypatch)
    wire(monkeypatch)
    real = lg.mark_agreement_in_effect

    async def lost(db, **kwargs):
        await stopped_half_way(monkeypatch, lambda: real(db, **kwargs))      # the other start wins here, then stops
        return await real(db, **kwargs)                                      # this one lost: AgreementConflict
    monkeypatch.setattr(lg, "mark_agreement_in_effect", lost)

    async def check(db):
        gid = await _seed(db, envelope=None)
        # The FF-07 minor and their verified guardian (test_a_guardian_signed_copy_starts_the_minors_lease).
        await db.student_profiles.insert_one({"id": "sp-lee", "barn_id": "barn-1", "user_id": "lessee-1",
                                              "minor_status": "minor_13_to_17"})
        await db.guardian_links.insert_one({"id": "gl-1", "barn_id": "barn-1", "student_profile_id": "sp-lee",
                                            "guardian_user_id": "guardian-1", "status": "active", "version": 1,
                                            "authority_scopes": ["DOCUMENT_SIGNATURE"]})
        await db.guardian_workflow_consents.insert_one({
            "id": "c-1", "barn_id": "barn-1", "student_profile_id": "sp-lee", "guardian_user_id": "guardian-1",
            "workflow": "document_signature", "scope_reference": "document_template:tpl-lease:v1",
            "policy_version": "lease_agreement-v1", "status": "granted", "version": 1})
        await db[REQUESTS].update_one({"id": "doc_req_lease"}, {"$set": {
            "subject_student_profile_id": "sp-lee", "minor_status": "minor_13_to_17",
            "guardian_guard_workflow": "document_signature",
            "guardian_guard_scope_reference": "document_template:tpl-lease:v1",
            "guardian_guard_policy_version": "lease_agreement-v1"}})
        parent = await db[REQUESTS].find_one({"id": "doc_req_lease"}, {"_id": 0})
        copy = fanout.child_row(parent, "guardian-1", ["guardian-1"])
        copy.update(provider_envelope_id="env-guardian", status="completed", local_status="completed",
                    provider_status="completed", provider_status_changed_at="2026-10-28T10:00:00Z",
                    docusign_send={"state": "sent", "sent": {"mode": "sandbox", "signers": [
                        {"role": "guardian", "user_id": "guardian-1", "routing_order": 1}]}},
                    signed_copy={"state": "verified"})        # sent by EquineSync, signed, and its copy verified
        await db[REQUESTS].insert_one(dict(copy))
        counts = await copies.retry_due(db, now=NOW)
        assert (counts["selected"], counts["followed_up"], counts["follow_up_failed"]) == (1, 0, 1)
        parent = await db[REQUESTS].find_one({"id": "doc_req_lease"})
        assert parent[fanout.CONSENT_FIELD]["row_id"] == copy["id"]           # the settlement ran, then the start
        assert await lease_status(db, gid) == "active" and "lessee-1" not in await lessees_on_the_horse(db)
        signed = (await db[REQUESTS].find_one({"id": copy["id"]}))["signed_copy"]
        assert "followed_up_at" not in signed and signed["follow_up_next_at"] == (NOW + copies.BACKOFF[0]).isoformat()
        monkeypatch.setattr(lg, "mark_agreement_in_effect", real)
        counts = await copies.retry_due(db, now=NOW + copies.BACKOFF[0])               # the retry finishes the start
        assert (counts["selected"], counts["followed_up"], counts["follow_up_failed"]) == (1, 1, 0)
        assert "lessee-1" in await lessees_on_the_horse(db)
        assert "followed_up_at" in (await db[REQUESTS].find_one({"id": copy["id"]}))["signed_copy"]
    run_db(check)


def test_a_follow_up_that_lost_to_a_lease_start_that_finished_marks_the_copy(_require_mongo, monkeypatch, leases):
    # Losing the start is not itself a reason to wait: the other start finished, so nothing is left to do.
    copies_on(monkeypatch)
    wire(monkeypatch)
    real = lg.mark_agreement_in_effect

    async def lost(db, **kwargs):
        await real(db, **kwargs)                                             # the other start wins and finishes
        return await real(db, **kwargs)                                      # this one lost: AgreementConflict
    monkeypatch.setattr(lg, "mark_agreement_in_effect", lost)

    async def check(db):
        gid, _ = await lease_request(db, signed_copy={"state": "verified"})
        counts = await copies.retry_due(db, now=NOW)
        assert (counts["selected"], counts["followed_up"], counts["follow_up_failed"]) == (1, 1, 0)
        assert await lease_status(db, gid) == "active" and "lessee-1" in await lessees_on_the_horse(db)
        assert "followed_up_at" in (await db[REQUESTS].find_one({"id": "doc_req_lease"}))["signed_copy"]
    run_db(check)


def test_a_lease_that_cannot_start_is_still_followed_up(_require_mongo, monkeypatch, leases):
    # A signed agreement whose lease cannot start (its end date passed meanwhile) is recorded and done: nothing is
    # unfinished, so the copy is marked and not picked again.
    copies_on(monkeypatch)
    wire(monkeypatch)

    async def check(db):
        gid, _ = await lease_request(db, signed_copy={"state": "verified"})
        await db[lg.COLLECTION].update_one({"id": gid}, {"$set": {"ends_at": "2026-01-01T00:00:00+00:00"}})
        counts = await copies.retry_due(db, now=NOW)
        assert (counts["selected"], counts["followed_up"], counts["follow_up_failed"]) == (1, 1, 0)
        stored = await db[REQUESTS].find_one({"id": "doc_req_lease"})
        assert "lease_not_started_at" in stored and "followed_up_at" in stored["signed_copy"]
        assert await lease_status(db, gid) == "pending" and (await copies.retry_due(db, now=NOW))["selected"] == 0
    run_db(check)


UNFINISHED = [("awaiting", False), ("started", False), ("stopped-half-way", True), ("stopped-then-revoked", False),
              ("lessee-has-no-account-yet", False), ("an-uploaded-copy-stopped-half-way", False),
              ("a-signed-copy-agreement-naming-this-request", False), ("another-request-stopped-half-way", False),
              ("another-barn", False), ("asked-by-a-guardian-copy", True),
              ("asked-by-a-guardian-copy-of-another-barn", False), ("asked-by-a-request-with-no-lease", False),
              ("asked-by-an-unknown-request", False), ("request-no-longer-completed", False),
              ("request-of-another-document-type", False), ("signer-is-not-the-lessee", False), ("horse-gone", False)]


@pytest.mark.parametrize("state, unfinished", UNFINISHED, ids=[name for name, _ in UNFINISHED])
def test_a_lease_start_is_unfinished_only_while_this_agreements_lessee_is_missing_from_the_horse(
        _require_mongo, monkeypatch, leases, state, unfinished):
    # The states a lease start leaves, each reached through the real start. The check is true only where a retried
    # start would finish the lease (HLC's module-owner read, 24 Nov 2026), so some states pin it to that start's own
    # conditions and are not ones the product writes: a signed-copy agreement that names this request, the two
    # other-barn cases, and a request changed after it started its lease (no longer completed, another document
    # type, another signer).
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send")       # signed copies off: the lease start itself is under test

    async def check(db):
        gid, row = await lease_request(db)
        grant = await db[lg.COLLECTION].find_one({"id": gid}, {"_id": 0})
        ask = "doc_req_lease"

        def by(agreement):
            return lambda: lg.mark_agreement_in_effect(db, grant_row=grant, actor=None, agreement=agreement)
        if state == "started":
            assert await lease_agreements.start_from_signed_request(db, row) is True
        elif state == "lessee-has-no-account-yet":                        # in effect; starts when they join
            await db[lg.COLLECTION].update_one({"id": gid}, {"$set": {"grantee_user_id": None}})
            grant["grantee_user_id"] = None
            await by({"kind": "docusign", "request_id": "doc_req_lease"})()
        elif state == "an-uploaded-copy-stopped-half-way":
            await stopped_half_way(monkeypatch, by({"kind": "signed_copy", "document_id": "doc-1"}))
        elif state == "a-signed-copy-agreement-naming-this-request":
            await stopped_half_way(monkeypatch, by({"kind": "signed_copy", "document_id": "doc-1",
                                                    "request_id": "doc_req_lease"}))
        elif state == "another-request-stopped-half-way":
            await stopped_half_way(monkeypatch, by({"kind": "docusign", "request_id": "doc_req_other"}))
        elif state != "awaiting":
            await stopped_half_way(monkeypatch, lambda: lease_agreements.start_from_signed_request(db, row))
        if state == "stopped-then-revoked":                               # revoked after the interrupted start
            await db[lg.COLLECTION].update_one({"id": gid}, {"$set": {"status": lg.STATUS_REVOKED}})
        elif state == "another-barn":
            await db[REQUESTS].update_one({"id": "doc_req_lease"}, {"$set": {"barn_id": "barn-2"}})
        elif state.startswith("asked-by-a-guardian-copy"):
            barn = "barn-2" if state.endswith("another-barn") else "barn-1"
            await db[REQUESTS].insert_one({"id": "copy-1", "barn_id": barn, fanout.PARENT_FIELD: "doc_req_lease"})
            ask = "copy-1"
        elif state == "asked-by-a-request-with-no-lease":                 # a lease agreement linked to no lease
            await db[REQUESTS].insert_one({"id": "req-plain", "barn_id": "barn-1", "document_type": "lease_agreement",
                                           "status": "completed", "local_status": "completed",
                                           "subject_user_id": "lessee-1"})
            ask = "req-plain"
        elif state == "asked-by-an-unknown-request":
            ask = "req-none"
        elif state == "request-no-longer-completed":
            await db[REQUESTS].update_one({"id": "doc_req_lease"}, {"$set": {"status": "sent", "local_status": "sent"}})
        elif state == "request-of-another-document-type":
            await db[REQUESTS].update_one({"id": "doc_req_lease"}, {"$set": {"document_type": "general_liability_waiver"}})
        elif state == "signer-is-not-the-lessee":
            await db[REQUESTS].update_one({"id": "doc_req_lease"}, {"$set": {"subject_user_id": "someone-else"}})
        elif state == "horse-gone":
            await db.horses.delete_one({"id": "h-bella"})
        assert await lease_agreements.lease_start_unfinished(db, ask) is unfinished
        if state != "awaiting":                                           # there, a start would be the first one
            # The check is true only where a retried start would finish the lease (HLC, 24 Nov 2026): that start
            # changes the horse's lessees exactly when the check said unfinished. This pins the request-side
            # conditions, which the check repeats, to the start's own.
            before = await lessees_on_the_horse(db)
            await lease_agreements.start_linked_lease(db, ask)
            assert (await lessees_on_the_horse(db) != before) is unfinished
    run_db(check)


def test_a_retried_start_finishes_a_lease_stopped_half_way(_require_mongo, monkeypatch, leases):
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send")       # signed copies off: the lease start itself is under test

    async def check(db):
        _, row = await lease_request(db)
        await stopped_half_way(monkeypatch, lambda: lease_agreements.start_from_signed_request(db, row))
        assert await lease_agreements.lease_start_unfinished(db, "doc_req_lease") is True
        await lease_agreements.start_linked_lease(db, "doc_req_lease")          # the retried start
        assert await lease_agreements.lease_start_unfinished(db, "doc_req_lease") is False
        assert "lessee-1" in await lessees_on_the_horse(db)
    run_db(check)


MISSING = [("active-and-not-on-the-horse", True), ("active-and-on-the-horse", False),
           ("active-on-a-horse-with-another-lessee", True), ("revoked", False), ("pending", False),
           ("active-with-no-lessee", False), ("horse-gone", False)]


@pytest.mark.parametrize("state, missing", MISSING, ids=[name for name, _ in MISSING])
def test_a_lessee_is_missing_from_the_horse_exactly_when_a_retried_start_would_add_them(
        _require_mongo, leases, state, missing):
    # leasee_grants.lessee_missing_from_horse sits beside ensure_lessee_on_horse and is true exactly when that would
    # put someone on a horse that exists (HLC's module-owner read, 24 Nov 2026).
    async def check(db):
        gid = await _seed(db)                                      # the FF-07 horse and its lease
        grant = {**(await db[lg.COLLECTION].find_one({"id": gid}, {"_id": 0})), "status": lg.STATUS_ACTIVE}
        if state == "active-and-on-the-horse":
            await db.horses.update_one({"id": "h-bella"}, {"$set": {lg.HORSE_FIELD: ["lessee-1"]}})
        elif state == "active-on-a-horse-with-another-lessee":
            await db.horses.update_one({"id": "h-bella"}, {"$set": {lg.HORSE_FIELD: ["someone-else"]}})
        elif state in ("revoked", "pending"):
            grant["status"] = state
        elif state == "active-with-no-lessee":
            grant["grantee_user_id"] = None
        elif state == "horse-gone":
            await db.horses.delete_one({"id": "h-bella"})
        assert await lg.lessee_missing_from_horse(db, grant) is missing
        if state == "horse-gone":
            return
        await lg.ensure_lessee_on_horse(db, grant)                 # adds the lessee exactly when they were missing
        assert ("lessee-1" in await lessees_on_the_horse(db)) is (missing or state == "active-and-on-the-horse")
        assert await lg.lessee_missing_from_horse(db, grant) is False
    run_db(check)


def test_a_consent_counted_before_switch_on_gets_verified_evidence_once_its_copy_is(on_mongo, ds, voids, monkeypatch):
    # CodeRabbit on #1690: the same winner verified later carries signed_copy_verified, not callback_only; the consent
    # itself is unchanged.
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send,signature_webhook_gate")         # switched off at first

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        mom = await complete(db, mom, "2026-10-28T10:00:00Z")
        before = await fanout.settle(db, collection=REQUESTS, child=mom)
        assert (await db[REQUESTS].find_one({"id": "req-1"}))["provider_completion_evidence"] == "callback_only"
        copies_on(monkeypatch)                                                           # switched on later
        await fanout.settle(db, collection=REQUESTS, child=await mark(db, mom, "pending"))
        assert (await db[REQUESTS].find_one({"id": "req-1"}))["provider_completion_evidence"] == "callback_only"
        after = await fanout.settle(db, collection=REQUESTS, child=await mark(db, mom, "verified"))
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent["provider_completion_evidence"] == "signed_copy_verified" and after == before
        await fanout.drain()
    on_mongo(scenario)


def test_a_counted_copy_verified_while_an_earlier_one_is_checked_gets_verified_evidence(on_mongo, ds, voids,
                                                                                         monkeypatch):
    # CodeRabbit on #1690: dad counted before switch-on; mom's earlier completion arrives later and is still being
    # checked when dad's copy is verified. Nothing new counts, but dad's consent now rests on a verified copy.
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send,signature_webhook_gate")         # switched off at first

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        dad = await complete(db, dad, "2026-10-28T10:05:00Z")
        assert (await fanout.settle(db, collection=REQUESTS, child=dad))["row_id"] == dad["id"]
        copies_on(monkeypatch)                                                           # switched on later
        await complete(db, mom, "2026-10-28T10:00:00Z")                                 # earlier, still checking
        consent = await fanout.settle(db, collection=REQUESTS, child=await mark(db, dad, "verified"))
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert consent["row_id"] == dad["id"] and parent["provider_completion_evidence"] == "signed_copy_verified"
        await fanout.drain()
    on_mongo(scenario)


def test_a_send_still_going_out_leaves_a_signed_request_completed(on_mongo, ds, voids, monkeypatch):
    # CodeRabbit on #1690: a guardian signs while the other copies are still being sent; the send's last write keeps
    # its bookkeeping but never sets the request back to sent.
    copies_on(monkeypatch)
    from core import docusign_envelopes as envelopes
    real_send, sends = envelopes.send, []

    async def scenario(db, api):
        await minor_setup(db)

        async def sending(*args, **kwargs):
            result = await real_send(*args, **kwargs)
            sends.append(kwargs["doc"]["id"])
            if len(sends) == 1:                       # the first copy went, and its guardian signs straight away
                first = await complete(db, await db[REQUESTS].find_one({"id": sends[0]}, {"_id": 0}),
                                       "2026-10-28T10:00:00Z")
                await fanout.settle(db, collection=REQUESTS, child=first)
                assert (await db[REQUESTS].find_one({"id": "req-1"}))["local_status"] == "completed"
            return result
        monkeypatch.setattr(envelopes, "send", sending)
        sent = await send(api)
        assert sent.status_code == 200, sent.text
        parent = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        assert parent["local_status"] == "completed" and len(parent[fanout.FANOUT_FIELD]["sent_user_ids"]) == 2
    on_mongo(scenario)


def test_with_the_switch_off_the_first_completed_copy_counts_as_before(on_mongo, ds, voids, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send,signature_webhook_gate")

    async def scenario(db, api):
        await minor_setup(db)
        await send(api)
        dad, mom = await children(db)
        consent = await fanout.settle(db, collection=REQUESTS, child=await complete(db, mom, "2026-10-28T10:00:00Z"))
        assert consent["row_id"] == mom["id"]
        assert (await db[REQUESTS].find_one({"id": "req-1"}))["provider_completion_evidence"] == "callback_only"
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
        sent = {"state": "sent", "sent": {"signers": SIGNERS, "mode": "sandbox"}}
        await db[REQUESTS].insert_many([
            {"id": "already-verified", "barn_id": "barn-1", "local_status": "completed", "status": "completed",
             "provider_envelope_id": "env-y", "docusign_send": sent,
             "signed_copy": {"state": "verified", "followed_up_at": NOW.isoformat()}},
            {"id": "no-envelope", "barn_id": "barn-1", "local_status": "completed", "status": "completed",
             "provider_envelope_id": None, "docusign_send": sent}])
        counts = await copies.retry_due(db, now=NOW)
        assert counts["selected"] == 1 and counts[copies.VERIFIED] == 1
        assert (await db[REQUESTS].find_one({"id": row["id"]}))["signed_copy"]["state"] == copies.VERIFIED
        assert await lease_status(db, gid) == "active"
        assert "signed_copy" not in (await db[REQUESTS].find_one({"id": "not-sent"}))
        assert "signed_copy" not in (await db[REQUESTS].find_one({"id": "no-envelope"}))
    run_db(check)


def test_the_retry_takes_a_due_copy_before_an_old_unmarked_one(_require_mongo, monkeypatch, leases):
    # Review at c74c9382: completed envelopes sent before the switch went on are checked too, but never ahead of a
    # copy whose retry is due.
    copies_on(monkeypatch)
    docusign, _ = wire(monkeypatch, FakeDocuSign(envelope_json=envelope("doc_req_lease")))

    async def check(db):
        await lease_request(db, signed_copy={"state": "pending", "attempts": 1,
                                             "next_at": (NOW - timedelta(minutes=1)).isoformat()})
        await db[REQUESTS].insert_one({"id": "old", "barn_id": "barn-1", "local_status": "completed",
                                       "status": "completed", "provider_envelope_id": "env-old",
                                       "updated_at": "2026-10-28T00:00:00+00:00",
                                       "docusign_send": {"state": "sent", "sent": {"signers": SIGNERS}}})
        counts = await copies.retry_due(db, now=NOW, limit=1)
        assert counts["selected"] == 1 and counts[copies.VERIFIED] == 1
        assert "signed_copy" not in (await db[REQUESTS].find_one({"id": "old"}))
    run_db(check)


def test_the_retry_reads_nothing_unmarked_with_the_switch_off(_require_mongo, monkeypatch, leases):
    monkeypatch.setenv("COMMS_FEATURES", "docusign_send,signature_webhook_gate")
    docusign, _ = wire(monkeypatch)

    async def check(db):
        await lease_request(db)
        assert (await copies.retry_due(db, now=NOW))["selected"] == 0 and docusign.calls == []
    run_db(check)
