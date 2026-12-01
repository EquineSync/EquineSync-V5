"""Synthetic ordinary correction callbacks and independent recovery through a staff assessment read."""
from functools import partial

import pytest

from core import in_app_notices, rider_assessments as assessments
import test_rider_assessment_family as fixtures
from test_assessment_correction_completion import GUARDIAN, MANAGER, correction, held, original, releases
from test_assessment_legacy_notice_bookkeeping import sign_version
from test_assessment_saved_receipt_bookkeeping import CASE_RELEASE, inbox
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


@pytest.mark.parametrize("control", ["stored-before-interruption", "non-lapsed-failure", "policy-skip"])
def test_ordinary_outcomes_without_a_lapsed_write_obligation(client, family, monkeypatch, control):
    row, signed, notify = ready_correction(client, family, lapsed=control != "non-lapsed-failure")
    expected = {GUARDIAN, OTHER}
    if control == "policy-skip":
        monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
        family.users.update_one({"id": GUARDIAN}, {"$set": {"minor_status": "unknown"}})
        result = client.portal.call(partial(notify, fresh=True))
        assert result["skipped"] == [GUARDIAN] and result["failed"] == []
        expected = {OTHER}
    else:
        saved = control == "stored-before-interruption"
        affected = expected if saved else {GUARDIAN}
        with monkeypatch.context() as patch:
            attempts = interrupt_writes(patch, signed, affected, after_insert=saved)
            result = client.portal.call(partial(notify, fresh=True))
        assert sorted(attempts) == sorted(affected) and set(result["failed"]) == affected
        if not saved:
            expected = {OTHER}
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
