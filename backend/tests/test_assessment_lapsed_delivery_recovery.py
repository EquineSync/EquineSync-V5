"""Synthetic ordinary correction callbacks and independent recovery through a staff assessment read."""
from functools import partial

import pytest

from core import in_app_notices, rider_assessments as assessments
import test_rider_assessment_family as fixtures
from test_assessment_correction_completion import GUARDIAN, MANAGER, correction, held, original, releases
from test_assessment_legacy_notice_bookkeeping import deferred_eligibility_hook, sign_version
from test_assessment_saved_receipt_bookkeeping import CASE_RELEASE, inbox, next_correction, waiting_second_version
from test_rider_assessments import ok
from test_safeguarding_decision_recovery import appoint, close, file_report, lift_link, restrict_link

db = fixtures.db
family = fixtures.family
_dates_now = fixtures._dates_now
OTHER = "stranger_ra"


def ready_correction(client, family, *, lapsed=True):
    row = original(client)
    if lapsed:
        restrict_link(client)
    signed, notify = sign_version(client, family, row)
    assert bool(signed.get("guardian_link_lapsed")) == lapsed
    with deferred_eligibility_hook():
        if lapsed:
            lift_link(client)
        appoint(client, OTHER)
    assert held(family, signed) is None and inbox(family, signed) == []
    return row, signed, notify


def interrupt_writes(patch, signed, recipients, *, after_insert=False):
    write = in_app_notices.update_one
    attempts = []

    async def synthetic_writer(store, query, update, **options):
        notice = update.get("$setOnInsert", {})
        if notice.get("event_id") == signed["id"] and notice.get("user_id") in recipients:
            attempts.append(notice["user_id"])
            if after_insert:
                await write(store, query, update, **options)
            raise RuntimeError("Synthetic inbox interruption")
        return await write(store, query, update, **options)

    patch.setattr(in_app_notices, "update_one", synthetic_writer)
    return attempts


def signing_recipients(family, signed):
    source = family.rider_assessments.find_one({"id": signed["id"]})
    return set(source.get("ordinary_notice_recipients", []))


def staff_read(client):
    ok(client.get("/api/riders/r_minor/assessments", headers=fixtures.fh(MANAGER)))


@pytest.mark.parametrize(("fresh", "missing"), [
    (True, {GUARDIAN}), (False, {OTHER}), (True, {GUARDIAN, OTHER}),
], ids=["fresh-private", "retry-ordinary", "fresh-all-missing"])
def test_staff_read_recovers_missing_lapsed_deliveries(client, family, monkeypatch, fresh, missing):
    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    row, signed, notify = ready_correction(client, family)
    with monkeypatch.context() as patch:
        attempts = interrupt_writes(patch, signed, missing)
        if fresh:
            result = client.portal.call(partial(notify, fresh=True))
            assert set(result["failed"]) == missing
        else:
            assert correction(client, row) == signed
    assert sorted(attempts) == sorted(missing)
    first = inbox(family, signed)
    told = {GUARDIAN, OTHER} - missing
    assert [r["user_id"] for r in first] == sorted(told)
    assert signing_recipients(family, signed) == told
    pending = held(family, signed)
    assert pending and pending["released_at"] is None and pending["version"] == signed["version"]
    assert pending.get("state") != assessments.WAITING_NO_GUARDIAN and "completed_notice" not in pending
    assert releases(family, signed["id"]) == releases(family, case, CASE_RELEASE) == []

    staff_read(client)
    completed = held(family, signed)
    assert completed["released_at"] and completed["completed_notice"] == {
        "assessment_id": signed["id"], "version": signed["version"]}
    receipts = inbox(family, signed)
    assert [r["user_id"] for r in receipts] == sorted([GUARDIAN, OTHER])
    assert all(r in receipts for r in first)
    private = releases(family, case, CASE_RELEASE)
    assert [r["metadata"] for r in private] == ([{"outcome": "sent", "guardians": 1}] if GUARDIAN in missing else [])
    assert all(r["actor_user_id"] is None for r in private)
    ordinary = releases(family, signed["id"])
    assert [r["metadata"] for r in ordinary] == (
        [{"rider_id": signed["rider_id"], "outcome": "sent", "guardians": [OTHER]}] if OTHER in missing else [])
    staff_read(client)
    assert correction(client, row) == signed and held(family, signed) == completed
    assert inbox(family, signed) == receipts and signing_recipients(family, signed) == told
    assert releases(family, signed["id"]) == ordinary and releases(family, case, CASE_RELEASE) == private


@pytest.mark.parametrize("control", ["stored-before-interruption", "non-lapsed-failure", "policy-skip", "policy-reply-lost"])
def test_ordinary_outcomes_without_a_lapsed_write_obligation(client, family, monkeypatch, control):
    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    row, signed, notify = ready_correction(client, family, lapsed=control != "non-lapsed-failure")
    expected = {GUARDIAN, OTHER}
    if control in ("policy-skip", "policy-reply-lost"):
        monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
        family.users.update_one({"id": GUARDIAN}, {"$set": {"minor_status": "unknown"}})
        with monkeypatch.context() as patch:
            if control == "policy-reply-lost":
                attempts = interrupt_writes(patch, signed, {GUARDIAN}, after_insert=True)
            result = client.portal.call(partial(notify, fresh=True))
        if control == "policy-reply-lost":
            assert attempts == [GUARDIAN]
        assert result["skipped"] == [GUARDIAN] and result["failed"] == []
        expected = {OTHER}
    else:
        saved = control == "stored-before-interruption"
        affected = expected if saved else {GUARDIAN}
        with monkeypatch.context() as patch:
            attempts = interrupt_writes(patch, signed, affected, after_insert=saved)
            result = client.portal.call(partial(notify, fresh=True))
        assert sorted(attempts) == sorted(affected)
        assert result["failed"] == ([] if saved else [GUARDIAN]) and result["skipped"] == []
        if not saved:
            expected = {OTHER}
    assert sorted(result["notified"]) == sorted(expected)
    failed = releases(family, case, "safeguarding.guardian_notice_failed")
    assert [r["metadata"] for r in failed] == ([{"failed": 1}] if control == "non-lapsed-failure" else [])
    assert all(r["actor_user_id"] is None for r in failed)
    assert releases(family, signed["id"], "rider_assessment.guardian_notice_failed") == []
    first = inbox(family, signed)
    assert [r["user_id"] for r in first] == sorted(expected)
    assert signing_recipients(family, signed) == expected and held(family, signed) is None
    staff_read(client)
    assert inbox(family, signed) == first and releases(family, signed["id"]) == []
    assert correction(client, row) == signed and held(family, signed) is None
    if control == "non-lapsed-failure":
        expected.add(GUARDIAN)  # An ordinary client retry can finish the non-lapsed signature.
    final = inbox(family, signed)
    assert [r["user_id"] for r in final] == sorted(expected) and all(r in final for r in first)
    assert signing_recipients(family, signed) == expected and releases(family, signed["id"]) == []
    assert releases(family, case, "safeguarding.guardian_notice_failed") == failed


def test_mixed_ordinary_replies_book_only_the_missing_delivery(client, family, monkeypatch):
    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    row, signed, notify = ready_correction(client, family)
    with monkeypatch.context() as patch:
        saved = interrupt_writes(patch, signed, {GUARDIAN}, after_insert=True)
        missing = interrupt_writes(patch, signed, {OTHER})
        result = client.portal.call(partial(notify, fresh=True))
    assert saved == [GUARDIAN] and missing == [OTHER]
    assert result["notified"] == [GUARDIAN] and result["skipped"] == [] and result["failed"] == [OTHER]
    first, = inbox(family, signed)
    assert first["user_id"] == GUARDIAN and signing_recipients(family, signed) == {GUARDIAN}
    failed, = releases(family, signed["id"], "rider_assessment.guardian_notice_failed")
    assert failed["metadata"] == {"guardian_user_id": OTHER} and failed["actor_user_id"] is None
    assert releases(family, case, "safeguarding.guardian_notice_failed") == []
    pending = held(family, signed)
    assert pending["released_at"] is None and pending.get("state") != assessments.WAITING_NO_GUARDIAN
    staff_read(client)
    assert held(family, signed)["completed_notice"] == {"assessment_id": signed["id"], "version": signed["version"]}
    assert correction(client, row) == signed
    receipts = inbox(family, signed)
    assert first in receipts and [r["user_id"] for r in receipts] == sorted([GUARDIAN, OTHER])
    released, = releases(family, signed["id"])
    assert released["metadata"] == {"rider_id": signed["rider_id"], "outcome": "sent", "guardians": [OTHER]}
    assert releases(family, case, CASE_RELEASE) == [] and signing_recipients(family, signed) == {GUARDIAN}
    assert releases(family, signed["id"], "rider_assessment.guardian_notice_failed") == [failed]


@pytest.mark.parametrize("stored", [True, False], ids=["receipt-present", "receipt-missing"])
def test_uncertain_ordinary_inbox_decision_preserves_the_receipt_evidence(client, family, monkeypatch, stored):
    row, signed, notify = ready_correction(client, family)
    project = in_app_notices.direct_inbox_available

    async def unavailable(store, notice, **options):
        if notice["event_id"] == signed["id"] and notice["user_id"] == GUARDIAN:
            raise RuntimeError("Synthetic current inbox decision unavailable")
        return await project(store, notice, **options)

    with monkeypatch.context() as patch:
        patch.setattr(in_app_notices, "direct_inbox_available", unavailable)
        attempted = interrupt_writes(patch, signed, {GUARDIAN}, after_insert=stored)
        result = client.portal.call(partial(notify, fresh=True))
    assert attempted == [GUARDIAN]
    assert result["notified"] == [OTHER] and result["skipped"] == result["failed"] == []
    assert result["uncertain"] == [GUARDIAN]
    assert releases(family, signed["id"], "rider_assessment.guardian_notice_failed") == []
    expected = {GUARDIAN, OTHER} if stored else {OTHER}
    before = inbox(family, signed)
    assert [r["user_id"] for r in before] == sorted(expected) and signing_recipients(family, signed) == expected
    if stored:
        assert held(family, signed) is None
        # A saved receipt survives a later current denial, without confirming a new delivery.
        monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
        family.users.update_one({"id": GUARDIAN}, {"$set": {"minor_status": "unknown"}})
        replay = client.portal.call(partial(notify, fresh=False))
        assert replay["skipped"] == [GUARDIAN] and replay["notified"] == [OTHER] and replay["failed"] == []
        assert held(family, signed) is None and inbox(family, signed) == before
    else:
        pending = held(family, signed)
        assert pending["released_at"] is None and pending.get("state") != assessments.WAITING_NO_GUARDIAN
        staff_read(client)
        release, = releases(family, signed["id"])
        assert release["metadata"]["guardians"] == [GUARDIAN]
        assert correction(client, row) == signed and signing_recipients(family, signed) == expected


@pytest.mark.parametrize("interruption", ["partial", "all-missing", "replies-lost"])
def test_waiting_lineage_settles_eligible_release_receipts(client, family, monkeypatch, interruption):
    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    second = waiting_second_version(client, family)
    latest = next_correction(client, second, "synthetic-newest", "secure")
    assert held(family, second)["state"] == assessments.WAITING_NO_GUARDIAN
    assert inbox(family, second, latest) == []
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "active"}})
    everyone = {GUARDIAN, OTHER}
    interrupted = {OTHER} if interruption == "partial" else everyone
    stored = interruption == "replies-lost"
    with monkeypatch.context() as patch:
        attempts = interrupt_writes(patch, latest, interrupted, after_insert=stored)
        appoint(client, OTHER)
    assert sorted(attempts) == sorted(interrupted)
    missing = set() if stored else interrupted
    first = inbox(family, second, latest)
    assert [(r["event_id"], r["user_id"]) for r in first] == [
        (latest["id"], uid) for uid in sorted(everyone - missing)]

    def check_audits(delivered):
        private = releases(family, case, CASE_RELEASE)
        assert [r["metadata"] for r in private] == ([{"outcome": "superseded", "guardians": 1}]
                                                    if GUARDIAN in delivered else [])
        assert all(r["actor_user_id"] is None for r in private)
        ordinary = releases(family, latest["id"])
        assert [r["metadata"] for r in ordinary] == (
            [{"outcome": "superseded", "rider_id": latest["rider_id"], "guardians": [OTHER]}]
            if OTHER in delivered else [])
        assert releases(family, second["id"]) == []
        return private + ordinary

    first_audits = check_audits(everyone - missing)
    private_failed = releases(family, case, "safeguarding.guardian_notice_failed")
    ordinary_failed = releases(family, latest["id"], "rider_assessment.guardian_notice_failed")
    assert [r["metadata"] for r in private_failed] == ([{"failed": 1}] if GUARDIAN in missing else [])
    assert [r["metadata"] for r in ordinary_failed] == ([{"guardian_user_id": OTHER}] if OTHER in missing else [])
    settled = {"assessment_id": latest["id"], "version": latest["version"]}
    after_hook = held(family, second)
    if missing:
        assert after_hook["released_at"] is None and "completed_notice" not in after_hook
        assert after_hook.get("state") != assessments.WAITING_NO_GUARDIAN and "waiting_since" not in after_hook
    else:
        assert after_hook["released_at"] and after_hook["completed_notice"] == settled

    staff_read(client)
    closed = held(family, second)
    assert closed["released_at"] and closed["outcome"] == "superseded" and closed["completed_notice"] == settled
    receipts = inbox(family, second, latest)
    assert [(r["event_id"], r["user_id"]) for r in receipts] == [(latest["id"], uid) for uid in sorted(everyone)]
    assert all(r in receipts for r in first) and signing_recipients(family, latest) == set()
    final_audits = check_audits(everyone)
    assert all(r in final_audits for r in first_audits)
    staff_read(client)
    assert held(family, second) == closed and inbox(family, second, latest) == receipts
    assert check_audits(everyone) == final_audits
    assert releases(family, case, "safeguarding.guardian_notice_failed") == private_failed
    assert releases(family, latest["id"], "rider_assessment.guardian_notice_failed") == ordinary_failed


def test_interrupted_policy_hold_stays_waiting(client, family, monkeypatch):
    second = waiting_second_version(client, family)
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    family.users.update_one({"id": OTHER}, {"$set": {"minor_status": "unknown"}})
    with monkeypatch.context() as patch:
        # The real writer holds this synthetic recipient's own inbox; only its reply is lost.
        attempts = interrupt_writes(patch, second, {OTHER}, after_insert=True)
        appoint(client, OTHER)
    assert attempts == [OTHER]
    for _ in range(2):
        waiting = held(family, second)
        assert waiting["state"] == assessments.WAITING_NO_GUARDIAN and waiting["released_at"] is None
        assert "completed_notice" not in waiting and inbox(family, second) == []
        assert releases(family, second["id"]) == releases(family, second["id"], "rider_assessment.guardian_notice_failed") == []
        staff_read(client)


def test_staff_read_resumes_waiting_lineage_after_eligibility_check_aborts(client, family, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection

    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    second = waiting_second_version(client, family)
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "active"}})
    latest = next_correction(client, second, "synthetic-newest", "secure")
    signed_receipt, = inbox(family, second, latest)
    assert signed_receipt["user_id"] == GUARDIAN and signing_recipients(family, latest) == {GUARDIAN}
    waiting = held(family, second)
    assert waiting["state"] == assessments.WAITING_NO_GUARDIAN
    scopes, interrupted = [], []
    update = AsyncIOMotorCollection.update_one
    read = assessments._confirmed_recipients

    async def observe_booking(collection, query, changes, **options):
        if collection.name == assessments.HELD_NOTICES and options.get("session") is None:
            scopes.append(query)
        return await update(collection, query, changes, **options)

    async def interrupt_receipt_read(store, rider, signed_id):
        receipts = await read(store, rider, signed_id)
        if signed_id == latest["id"] and OTHER in receipts:
            interrupted.append(store.session.in_transaction)
            raise RuntimeError("Synthetic receipt read interrupted")
        return receipts

    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorCollection, "update_one", observe_booking)
        patch.setattr(assessments, "_confirmed_recipients", interrupt_receipt_read)
        appoint(client, OTHER)
    assert interrupted == [True]
    scope, = scopes
    for key in ("_id", "barn_id", "rider_id", "student_profile_id", "assessment_id", "version", "released_at", "state"):
        assert scope[key] == waiting[key]
    assert held(family, second)["released_at"] is None and inbox(family, second, latest) == [signed_receipt]
    assert releases(family, case, CASE_RELEASE) == releases(family, latest["id"]) == []
    staff_read(client)
    closed = held(family, second)
    assert closed["released_at"] and closed["outcome"] == "superseded"
    assert closed["completed_notice"] == {"assessment_id": latest["id"], "version": latest["version"]}
    receipts = inbox(family, second, latest)
    assert signed_receipt in receipts and [(r["event_id"], r["user_id"]) for r in receipts] == [
        (latest["id"], uid) for uid in sorted([GUARDIAN, OTHER])]
    released, = releases(family, latest["id"])
    assert released["metadata"] == {"outcome": "superseded", "rider_id": latest["rider_id"], "guardians": [OTHER]}
    staff_read(client)
    assert held(family, second) == closed and inbox(family, second, latest) == receipts
    assert signing_recipients(family, latest) == {GUARDIAN}
    assert releases(family, latest["id"]) == [released] and releases(family, case, CASE_RELEASE) == []


@pytest.mark.parametrize("no_link", [True, False], ids=["no-current-link", "account-still-suspended"])
def test_settled_eligibility_recheck_preserves_original_policy_wait(client, family, monkeypatch, no_link):
    second = waiting_second_version(client, family)
    waiting = held(family, second)
    if no_link:
        ok(client.post("/api/student-profiles/s_minor/guardian-links/gl/revoke", headers=fixtures.fh(MANAGER),
                       json={"reason": "Synthetic relationship ended"}))
    audits = {"resource_id": second["id"], "action": {"$regex": "^rider_assessment[.]guardian_notice_"}}
    before = list(family.audit_log.find(audits))
    read = assessments._confirmed_recipients
    checks = []

    async def observed(store, rider, signed_id):
        if signed_id == second["id"]:
            checks.append(signed_id)
        return await read(store, rider, signed_id)

    monkeypatch.setattr(assessments, "_confirmed_recipients", observed)
    for _ in range(2):
        checks.clear()
        ok(client.patch("/api/student-profiles/s_minor/status", headers=fixtures.fh(MANAGER),
                        json={"status": "guardian_pending"}))
        assert checks
        assert held(family, second) == waiting
        checks.clear()
        staff_read(client)
        assert checks == [] and inbox(family, second) == []
        assert list(family.audit_log.find(audits)) == before
