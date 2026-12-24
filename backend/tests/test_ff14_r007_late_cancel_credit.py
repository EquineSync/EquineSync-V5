"""FF-14-R007-b part 1 (EX5, TR-8): a family's late cancel of a lesson uses a package credit when no agreement unit
covers it, as the completed lesson would have, and the trainer can return the credit. With allowance_counting and
packages both on. The fixture is test_ff14_r002_allowance_counting's: the real app on a real database."""
from __future__ import annotations

from uuid import uuid4

import pytest

from test_ff14_r002_allowance_counting import FAMILY_ON, _family_cancel, _soon, _student, ctx, ok, refused, state  # noqa: F401

ON = FAMILY_ON + ",packages"
PACKAGE_FIELDS = ("package_credit_purchase_id", "package_credit_event_id", "package_allocation_state",
                  "package_allocation_reason", "lesson_credits_remaining", "package_return")


@pytest.fixture
def on(ctx, monkeypatch):  # noqa: F811 (the shared fixture)
    monkeypatch.setenv("TRAINING_FEATURES", ON)
    return ctx


def purchase(c, purchase_id):
    return c.db.trainer_package_purchases.find_one({"id": purchase_id}, {"_id": 0})


def give_back(c, lesson, request_id=None, reason="Family emergency", role="trainer"):
    return c.call("POST", f"/lessons/{lesson}/allowance-return",
                  {"request_id": request_id or "return-" + uuid4().hex, "reason": reason}, role=role)


def billing_flags(row):
    """What an invoice draft (core/ai_invoice_drafts) reads for a stored lesson, run on that module's own test harness.
    The row is moved into the harness's payer, horse and period; its package fields stay as stored."""
    import asyncio

    import test_ai_invoice_draft_bridge as harness  # the module, so its tests aren't collected here again
    from core import ai_invoice_drafts

    case = harness.BridgeTests("test_recorded_package_use_and_partial_month_remain_unresolved")
    lesson = {**row, "id": "late-cancel", "barn_id": "barn", "horse_id": "horse", "rider_id": None,
              "student_profile_id": None, "start_time": "2026-10-05T12:00:00Z"}

    async def read():
        await case.asyncSetUp()
        try:
            case.db.lessons.rows = [lesson]
            scope = ai_invoice_drafts.Scope(**case.scope).model_dump()
            return (await case.bridge.evidence(case.user, scope, "lesson", "late-cancel"))["flags"]
        finally:
            await case.asyncTearDown()
    return asyncio.run(read())


def family_row(c, lesson):
    rows = [row for row in ok(c.call("GET", "/my-lessons", role="rider"))["lessons"] if row["id"] == lesson]
    assert len(rows) == 1, rows
    return rows[0]


def test_a_late_cancel_with_no_unit_uses_one_package_credit(on):
    c = on
    package = c.package(credits=2)
    late, other = c.lesson(_soon(3)), c.lesson(_soon(4))
    request = {"request_id": "cancel-" + uuid4().hex}
    view = ok(c.call("POST", f"/my-lessons/{late}/cancel", request, role="rider"))
    assert view["late"] is True and not set(PACKAGE_FIELDS) & set(view)
    row = purchase(c, package)
    event, = row["lesson_credit_events"]
    assert (row["lesson_credits_remaining"], row["status"]) == (1, "active")
    assert (event["lesson_id"], event["kind"], event["restored"]) == (late, "late_cancel", False)
    assert isinstance(event["cancelled_at"], str) and event["completed_at"] == event["cancelled_at"]
    stored = c.stored(late)
    assert (stored["package_credit_purchase_id"], stored["package_credit_event_id"], stored["package_allocation_state"],
            stored["lesson_credits_remaining"]) == (package, event["id"], "late_cancel", 1)
    cancelled, = c.db.lesson_training_events.find({"record_id": late, "event_type": "lesson.cancelled"}, {"_id": 0})
    assert (cancelled["metadata"]["trainer_package_purchase_id"], cancelled["metadata"]["package_credit_event_id"]) == (
        package, event["id"])
    assert not set(PACKAGE_FIELDS) & set(family_row(c, late))
    # The same request again writes nothing, and the cancelled lesson can't be completed into a second credit.
    ok(c.call("POST", f"/my-lessons/{late}/cancel", request, role="rider"))
    completed = c.complete(late)
    assert completed.status_code == 409 and "Cancelled lessons" in completed.text
    assert purchase(c, package)["lesson_credit_events"] == row["lesson_credit_events"]
    ok(_family_cancel(c, other))
    row = purchase(c, package)
    assert (row["lesson_credits_remaining"], row["status"], len(row["lesson_credit_events"])) == (0, "depleted", 2)


def test_an_agreement_unit_covers_a_late_cancel_before_a_package_credit(on):
    c = on
    c.agreement(count=1, period="contract_term", start="2026-01-01", through="2099-12-31")
    package = c.package(credits=2)
    first, second = c.lesson(_soon(3)), c.lesson(_soon(4))
    ok(_family_cancel(c, first))
    assert state(c, first) == "used" and purchase(c, package)["lesson_credit_events"] == []
    assert not set(PACKAGE_FIELDS) & set(c.stored(first))
    ok(_family_cancel(c, second))
    assert state(c, second) == "none_left" and c.stored(second)["package_allocation_state"] == "late_cancel"
    assert purchase(c, package)["lesson_credits_remaining"] == 1


def test_an_early_cancel_and_a_trainers_cancel_use_no_credit(on):
    c = on
    package = c.package(credits=2)
    before = purchase(c, package)
    early, trainer_cancelled = c.lesson(_soon(72)), c.lesson(_soon(3))
    assert ok(_family_cancel(c, early))["late"] is False
    ok(c.call("POST", f"/lessons/{trainer_cancelled}/cancel", {"reason": "Trainer unwell"}))
    assert purchase(c, package) == before
    assert not set(PACKAGE_FIELDS) & (set(c.stored(early)) | set(c.stored(trainer_cancelled)))


@pytest.mark.parametrize("features", [FAMILY_ON, "lessons,lesson_notices,client_cancel,packages"],
                         ids=["packages_off", "allowance_counting_off"])
def test_without_both_switches_a_late_cancel_uses_no_credit(ctx, monkeypatch, features):  # noqa: F811
    monkeypatch.setenv("TRAINING_FEATURES", features)
    package = ctx.package(credits=2)
    before = purchase(ctx, package)
    late = ctx.lesson(_soon(3))
    row = family_row(ctx, late)
    # With counting on and packages off a late cancel still uses an agreement's unit (FF-14-R002): the family is told
    # that, and nothing about a credit.
    assert row.get("late_cancel_counts") is (True if features == FAMILY_ON else None) and "late_cancel_credits" not in row
    assert ok(_family_cancel(ctx, late))["late"] is True
    assert purchase(ctx, package) == before and not set(PACKAGE_FIELDS) & set(ctx.stored(late))


def test_the_family_is_told_before_a_cancel_that_counts(on):
    lesson = on.lesson(_soon(48))
    row = family_row(on, lesson)
    assert row["late_cancel_counts"] is True and row["late_cancel_credits"] is True


def _refund_claimed(c, package):
    c.db.trainer_package_purchases.update_one({"id": package}, {"$set": {"financial_effect": {"kind": "refund", "state": "claimed"}}})


def _agreement_undecided(c, package):
    """Two agreements could count the lesson, and which goes first isn't decided: the allowance's decision is review
    (as test_two_counting_agreements_for_one_lesson_need_review). Unlike a claimed refund, nothing on the purchase
    itself refuses the credit's write, so only the review check holds it."""
    student = _student(c)
    c.agreement(count=1, period="weekly", start="2026-01-01", through="2099-12-31")
    c.agreement(count=1, period="weekly", start="2026-01-01", through="2099-12-31",
                beneficiary={"kind": "student", "id": student})


@pytest.mark.parametrize("why", [_refund_claimed, _agreement_undecided], ids=["refund_claimed", "agreement_undecided"])
def test_a_late_cancel_while_the_package_needs_review_uses_no_credit_and_the_cancel_still_stands(on, why):
    """No credit is used, then or later: the lesson keeps no allocation state, only the reason for the trainer's
    sentence. So nothing reads it as a use still to be resolved: an invoice draft doesn't flag it, and the undo answers
    as for any cancelled lesson."""
    c = on
    package = c.package(credits=2)
    why(c, package)
    before = purchase(c, package)
    late = c.lesson(_soon(3))
    assert ok(_family_cancel(c, late))["late"] is True
    stored = c.stored(late)
    assert stored["cancelled"] is True and stored["attendance"] == "late_cancel"
    assert (stored.get("package_allocation_state"), stored.get("package_allocation_reason")) == (
        None, "late_cancel_review")
    assert not stored.get("package_credit_event_id") and purchase(c, package) == before
    assert refused(give_back(c, late), "lesson_allowance_not_returnable")["message"] == (
        "Nothing to return. Only a lesson cancelled late, with an allowance unit or a package credit used, "
        "can have it returned here.")
    flags = billing_flags(stored)
    assert not {"included_service", "included_service_unresolved"} & set(flags), flags
    assert "included_service_unresolved" in billing_flags({**stored, "package_allocation_state": "held"})  # the control
    undo = c.call("POST", f"/lessons/{late}/reopen", {"reason": "Marked on the wrong lesson"})
    assert undo.status_code == 409 and "Lesson is not marked complete" in undo.text and "review" not in undo.text, undo.text
    assert purchase(c, package) == before


def test_a_late_cancel_credit_returned_after_expiry_follows_the_terms_and_says_why(on, monkeypatch):
    """After expiry was applied a returned credit is an expired one: it follows the purchase's terms. It is recorded
    as a late cancel's return, never as a lesson reopened."""
    import asyncio
    import os
    from datetime import datetime, timedelta, timezone
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import trainer_package_expiry as package_expiry
    c = on
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",credit_expiry")
    package = c.package(credits=2)
    late = c.lesson(_soon(3))
    ok(_family_cancel(c, late))
    assert c.stored(late)["package_allocation_state"] == "late_cancel"  # the credit it used (package_late_cancel.USED)
    c.db.trainer_package_purchases.update_one({"id": package}, {"$set": {
        "credit_expires_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
        "credit_expiry": {"expires": True, "expires_after_days": 30, "at_expiry": "forfeit", "refund_form": None,
                          "terms_version": 1}}})

    async def expire():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await package_expiry.apply_expiry(client[c.db.name], package)
        finally:
            client.close()
    assert asyncio.run(expire())["outcome"] == "forfeited"
    ok(give_back(c, late))
    row = purchase(c, package)
    assert (row["lesson_credits_remaining"], row["forfeited_credits"]) == (0, 2)
    assert [(e.get("lesson_id"), e["actor"]) for e in row["credit_forfeits"]][1:] == [(late, "late_cancel_returned")]


def test_the_trainer_returns_a_late_cancel_credit_once(on):
    c = on
    package = c.package(credits=2)
    late = c.lesson(_soon(3))
    ok(_family_cancel(c, late))
    assert give_back(c, late, role="rider").status_code == 403
    request = "return-" + uuid4().hex
    returned = ok(give_back(c, late, request))
    assert returned["package_allocation_state"] == "returned"
    row = purchase(c, package)
    event, = row["lesson_credit_events"]
    assert (row["lesson_credits_remaining"], row["status"]) == (2, "active")
    assert (event["restored"], event["restored_reason"], event["restored_at"] is not None) == (True, "trainer_returned", True)
    record = c.stored(late)["package_return"]
    assert (record["request_id"], record["by_user_id"], record["note"]) == (request, c.trainer, "Family emergency")
    assert not set(PACKAGE_FIELDS) & set(family_row(c, late))
    # The same request answers as it stands; the same id with other words, or a new one, is refused.
    ok(give_back(c, late, request))
    assert purchase(c, package) == row
    refused(give_back(c, late, request, reason="Something else"), "request_id_reused")
    refused(give_back(c, late), "lesson_allowance_not_returnable")
    assert c.db.lesson_training_events.count_documents({"record_id": late, "event_type": "lesson.package_credit_returned"}) == 1


def test_a_credit_used_while_on_can_still_be_returned_after_the_switches_are_off(on, monkeypatch):
    c = on
    package = c.package(credits=2)
    late = c.lesson(_soon(3))
    ok(_family_cancel(c, late))
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,lesson_notices,client_cancel")
    ok(give_back(c, late))
    assert purchase(c, package)["lesson_credits_remaining"] == 2


def test_a_refund_in_progress_holds_the_return(on):
    c = on
    package = c.package(credits=2)
    late = c.lesson(_soon(3))
    ok(_family_cancel(c, late))
    # A refund claimed on the purchase since: no credit moves until it is confirmed.
    c.db.trainer_package_purchases.update_one({"id": package}, {"$set": {"financial_effect": {"kind": "refund", "state": "claimed"}}})
    before = purchase(c, package)
    refused(give_back(c, late), "lesson_package_review_required")
    assert purchase(c, package) == before and c.stored(late)["package_allocation_state"] == "late_cancel"


def test_a_staff_correction_of_the_late_mark_never_uses_a_second_credit(on):
    c = on
    package = c.package(credits=2)
    late = c.lesson(_soon(3))
    ok(_family_cancel(c, late))
    ok(c.call("POST", f"/lessons/{late}/actuals",
              {"request_id": "correct-" + uuid4().hex, "attendance": "not_recorded", "reason": "They told me a week ago"}))
    assert c.complete(late).status_code == 409
    assert len(purchase(c, package)["lesson_credit_events"]) == 1
    assert c.stored(late)["package_allocation_state"] == "late_cancel"  # the trainer returns it with the return action


def listed_state(c, lesson):
    return {row["id"]: row for row in ok(c.call("GET", "/lessons"))}[lesson]["completion_state"]


def test_the_trainers_list_says_which_late_cancel_used_a_credit(on):
    """A cancelled lesson is never completed, so the list reads the late cancel's credit: used, held for review, given
    back, or none (an early cancel)."""
    c = on
    package = c.package(credits=2)
    late, early = c.lesson(_soon(3)), c.lesson(_soon(72))
    ok(_family_cancel(c, late))
    ok(_family_cancel(c, early))
    assert listed_state(c, late) == {"delivery": "not_recorded", "allocation": "used_by_late_cancel"}
    assert listed_state(c, early) == {"delivery": "not_recorded", "allocation": "not_used"}
    # The purchase's own record decides: an event this lesson doesn't match is a review, not a use.
    events = purchase(c, package)["lesson_credit_events"]
    c.db.trainer_package_purchases.update_one({"id": package}, {"$set": {"lesson_credit_events.0.kind": "lesson"}})
    assert listed_state(c, late) == {"delivery": "not_recorded", "allocation": "review_required"}
    c.db.trainer_package_purchases.update_one({"id": package}, {"$set": {"lesson_credit_events": events}})
    ok(give_back(c, late))
    assert listed_state(c, late) == {"delivery": "not_recorded", "allocation": "not_used"}
    held = c.lesson(_soon(4))
    c.db.trainer_package_purchases.update_one({"id": package}, {"$set": {"financial_effect": {"kind": "refund", "state": "claimed"}}})
    before = purchase(c, package)
    ok(_family_cancel(c, held))
    # A late cancel while the package needs review uses no credit: the purchase and its events are unchanged.
    assert listed_state(c, held) == {"delivery": "not_recorded", "allocation": "not_used"}
    assert purchase(c, package) == before
    row = {r["id"]: r for r in ok(c.call("GET", "/lessons"))}[held]
    assert (row.get("package_allocation_state"), row.get("package_allocation_reason")) == (None, "late_cancel_review")


def test_undoing_a_completion_never_gives_back_a_credit_a_late_cancel_used(on):
    """Only the trainer's return gives back a late cancel's credit. A completed lesson whose recorded credit is a late
    cancel's (as a written record could read) is a review for the undo, and the purchase is unchanged."""
    c = on
    package = c.package(credits=2)
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    ok(c.complete(lesson))
    event_id = c.stored(lesson)["package_credit_event_id"]
    c.db.trainer_package_purchases.update_one({"id": package, "lesson_credit_events.id": event_id},
                                              {"$set": {"lesson_credit_events.$.kind": "late_cancel"}})
    before = purchase(c, package)
    undo = c.call("POST", f"/lessons/{lesson}/reopen", {"reason": "Marked on the wrong lesson"})
    assert undo.status_code == 409 and "lesson_restore_review_required" in undo.text, undo.text
    assert purchase(c, package) == before and c.stored(lesson)["completed"] is True
