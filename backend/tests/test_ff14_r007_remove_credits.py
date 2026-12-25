"""FF-14-R007 (b), part 2: a trainer removes lesson credits from a purchase, with a reason the buyer reads.

Removed credits are gone for good: only the purchase's own trainer may remove them, from an active purchase that is
not held, never below zero and never below the credits the rider's booked lessons will use
(core/package_credit_removal). Behind TRAINING_FEATURES ``packages``. The buyer is told in the app, once, through the
owed-notice list the account-credit notices use (core/trainer_credit_ledger).
"""
from __future__ import annotations

import asyncio
import os
from uuid import uuid4

import pytest

from core import package_credit_history as history

from test_ff14_r002_allowance_counting import ON as COUNTING_ON, ctx, ok, refused  # noqa: F401

ON = COUNTING_ON + ",packages"
REASON = "Lesson missed on 2 December; removed as agreed."


@pytest.fixture
def on(ctx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRAINING_FEATURES", ON)
    return ctx


def remove(c, purchase, credits=1, reason=REASON, seen=None, request_id=None, role="trainer"):
    seen = c.db.trainer_package_purchases.find_one({"id": purchase})["lesson_credits_remaining"] if seen is None else seen
    return c.call("POST", f"/trainer/package-purchases/{purchase}/remove-credits",
                  {"request_id": request_id or "rm-" + uuid4().hex, "credits": credits, "reason": reason,
                   "remaining_seen": seen}, role=role)


def stored(c, purchase):
    return c.db.trainer_package_purchases.find_one({"id": purchase}, {"_id": 0})


def family_row(c, purchase):
    return next(row for row in ok(c.call("GET", "/trainer-package-purchases", role="rider")) if row["id"] == purchase)


def test_the_trainer_removes_credits_and_the_buyer_reads_the_reason(on):
    purchase = on.package(credits=4)
    answer = ok(remove(on, purchase, credits=2, reason="  " + REASON + " "))
    assert (answer["lesson_credits_remaining"], answer["remaining_before"], answer["remaining_after"]) == (2, 4, 2)
    row = stored(on, purchase)
    assert (row["lesson_credits_remaining"], row["removed_credits"], row["status"]) == (2, 2, "active")
    [entry] = row["credit_corrections"]
    assert {k: entry[k] for k in ("kind", "credits", "reason", "by_user_id", "remaining_before", "remaining_after")} == {
        "kind": "removed", "credits": 2, "reason": REASON, "by_user_id": on.trainer, "remaining_before": 4,
        "remaining_after": 2}
    shown = [{"credits": 2, "reason": REASON, "at": entry["at"], "remaining_before": 4, "remaining_after": 2}]
    family = family_row(on, purchase)
    # The buyer reads the removal, never the raw record with the trainer's id and the request id.
    assert family["credit_removals"] == shown and "credit_corrections" not in family
    # A removed credit was taken out, so neither list counts it as used before uses were listed.
    assert (family["credit_uses"], family.get("unlisted_credits")) == ([], None)
    trainer_row = next(r for r in ok(on.call("GET", "/trainer/package-purchases")) if r["id"] == purchase)
    assert trainer_row["credit_removals"] == shown
    assert (trainer_row["credit_uses"], trainer_row.get("unlisted_credits")) == ([], None)
    [audit] = list(on.db.audit_log.find({"action": "trainer_package.credits_removed", "resource_id": purchase}))
    assert audit["metadata"]["remaining_after"] == 2


def my_lessons_row(c, purchase):
    """The purchase as the rider's My Lessons shows it, and the whole answer's text."""
    response = c.call("GET", "/my-lessons", role="rider")
    rows = [row for row in ok(response)["allowances"] if row["id"] == "package:" + purchase]
    assert len(rows) == 1, rows
    return rows[0], response.text


def test_my_lessons_says_how_many_credits_were_removed_and_never_why(on):
    purchase, untouched = on.package(credits=4), on.package(credits=4)
    ok(remove(on, purchase, credits=1))
    row, _text = my_lessons_row(on, purchase)
    assert (row["total"], row["remaining"], row["removed_credits"]) == (4, 3, 1)
    ok(remove(on, purchase, credits=2))
    row, text = my_lessons_row(on, purchase)
    assert (row["total"], row["remaining"], row["removed_credits"]) == (4, 1, 3)
    # Taken out, not used: no use is listed for them, and none is counted as one from before uses were listed.
    assert row["uses"] == [] and "unlisted_credits" not in row
    # The number alone: the reason is on the purchase, for its buyer.
    assert REASON not in text and "credit_corrections" not in text and "credit_removals" not in text
    assert "removed_credits" not in my_lessons_row(on, untouched)[0]


def test_a_reader_who_did_not_buy_the_package_reads_the_same_number_and_no_reason(on):
    purchase = on.package(credits=4)
    ok(remove(on, purchase, credits=2))
    on.db.trainer_package_purchases.update_one({"id": purchase}, {"$set": {"purchased_by_user_id": on.key + "-other"}})
    row, text = my_lessons_row(on, purchase)
    assert row["removed_credits"] == 2 and row["source"]["can_open"] is False
    assert REASON not in text


def test_a_used_credit_and_removed_ones_are_told_apart(on):
    purchase = on.package(credits=4)
    ok(on.complete(on.lesson("2026-03-02T10:00:00-06:00")))
    ok(remove(on, purchase, credits=2))
    row, _text = my_lessons_row(on, purchase)
    assert (row["remaining"], row["removed_credits"], [use["credits"] for use in row["uses"]]) == (1, 2, [1])


def test_my_lessons_still_says_it_when_every_credit_left_was_removed(on):
    purchase = on.package(credits=2)
    ok(remove(on, purchase, credits=2))
    row, _text = my_lessons_row(on, purchase)
    assert (row["remaining"], row["removed_credits"]) == (0, 2)


def test_my_lessons_says_nothing_of_removals_while_packages_are_off(on, monkeypatch):
    purchase = on.package(credits=4)
    ok(remove(on, purchase, credits=2))
    assert my_lessons_row(on, purchase)[0]["removed_credits"] == 2
    monkeypatch.setenv("TRAINING_FEATURES", COUNTING_ON)
    assert "removed_credits" not in my_lessons_row(on, purchase)[0]


@pytest.mark.parametrize("held", [0, None, -1, "2", True, 1.5])
def test_a_count_of_removals_that_is_not_a_number_of_credits_is_not_shown(on, held):
    purchase = on.package(credits=4)
    on.db.trainer_package_purchases.update_one({"id": purchase}, {"$set": {"removed_credits": held}})
    assert "removed_credits" not in my_lessons_row(on, purchase)[0]


@pytest.mark.parametrize("left, uses, unlisted", [(5, 2, 0), (4, 2, 1)], ids=["all_listed", "one_spent_before_listing"])
def test_removed_credits_are_taken_out_and_never_counted_as_used(left, uses, unlisted):
    # Ten credits, three removed by the trainer, two uses listed. Only one spent before uses were listed is unlisted.
    row = {"status": "active", "lesson_credits_total": 10, "lesson_credits_remaining": left, "removed_credits": 3}
    assert history.unlisted_credits(row, [{"returned": False}] * uses) == unlisted


def test_the_same_request_twice_removes_once_and_another_change_under_it_is_refused(on):
    purchase = on.package(credits=4)
    first = ok(remove(on, purchase, credits=1, request_id="rm-same-request"))
    # The answer was lost; the screen asks again with what it sent the first time.
    again = ok(remove(on, purchase, credits=1, seen=4, request_id="rm-same-request"))
    assert again["correction_id"] == first["correction_id"]
    assert stored(on, purchase)["lesson_credits_remaining"] == 3
    refused(remove(on, purchase, credits=2, seen=3, request_id="rm-same-request"), "request_id_reused")
    refused(remove(on, purchase, credits=1, reason="Another reason", seen=3, request_id="rm-same-request"), "request_id_reused")
    assert len(stored(on, purchase)["credit_corrections"]) == 1
    assert on.db.audit_log.count_documents({"action": "trainer_package.credits_removed", "resource_id": purchase}) == 1


def test_removing_every_credit_left_depletes_the_purchase(on):
    purchase = on.package(credits=2)
    ok(remove(on, purchase, credits=2))
    row = stored(on, purchase)
    assert (row["lesson_credits_remaining"], row["status"]) == (0, "depleted") and row["depleted_at"]
    refused(remove(on, purchase, credits=1, seen=0), "package_not_active")


@pytest.mark.parametrize("case", ["more_than_left", "stale_balance", "pending_payment", "failed_payment", "refund_claimed",
                                  "settlement_processing", "another_trainers_purchase", "no_buyer", "the_family",
                                  "switch_off", "blank_reason"])
def test_a_refused_removal_changes_nothing(on, monkeypatch, case):
    purchase = on.package(credits=3)
    status, code = 409, None
    if case == "more_than_left":
        response, code = remove(on, purchase, credits=4), "package_credits_short"
    elif case == "stale_balance":
        response, code = remove(on, purchase, seen=2), "package_balance_changed"
    elif case == "blank_reason":
        response, status, code = remove(on, purchase, reason="   "), 422, "reason_required"
    elif case == "the_family":
        response, status = remove(on, purchase, role="rider"), 403
    elif case == "switch_off":
        monkeypatch.setenv("TRAINING_FEATURES", COUNTING_ON)
        response, status = remove(on, purchase), 404
    else:
        change = {"pending_payment": {"status": "pending"}, "failed_payment": {"status": "failed"},
                  "no_buyer": {"purchased_by_user_id": None},
                  "refund_claimed": {"financial_effect": {"kind": "refund", "id": "effect-1"}},
                  "settlement_processing": {"settlement_status": "processing"},
                  "another_trainers_purchase": {"trainer_user_id": on.trainer + "-other"}}[case]
        on.db.trainer_package_purchases.update_one({"id": purchase}, {"$set": change})
        response = remove(on, purchase, seen=3)
        status, code = {"pending_payment": (409, "package_not_active"), "failed_payment": (409, "package_not_active"),
                        "another_trainers_purchase": (404, None)}.get(
            case, (409, "lesson_package_review_required"))
    if code:
        refused(response, code, status)
    else:
        assert response.status_code == status, response.text
    row = stored(on, purchase)
    assert row["lesson_credits_remaining"] == 3 and "credit_corrections" not in row and "removed_credits" not in row
    assert "account_credit_notices_owed" not in row and on.db.notifications.count_documents({}) == 0


def test_booked_lessons_keep_the_credits_they_will_use(on):
    purchase = on.package(credits=3)
    on.lesson("2027-03-01T10:00:00-06:00")
    on.lesson("2027-03-08T10:00:00-06:00")
    detail = refused(remove(on, purchase, credits=2), "package_credits_booked")
    assert detail["message"] == "Booked or requested lessons will use 2 credits from this purchase. You can remove up to 1."
    ok(remove(on, purchase, credits=1))
    refused(remove(on, purchase, credits=1), "package_credits_booked")
    assert stored(on, purchase)["lesson_credits_remaining"] == 2


def test_a_booked_group_lesson_keeps_its_credit_too(on):
    # With allowance counting off, completing a group lesson takes a package credit like any other.
    purchase = on.package(credits=1)
    lesson = on.lesson("2027-03-01T10:00:00-06:00")
    on.db.lessons.update_one({"id": lesson}, {"$set": {"group_opening_id": "grp-1", "group_date": "2027-03-01"}})
    detail = refused(remove(on, purchase), "package_credits_booked")
    assert detail["message"] == "Booked or requested lessons will use 1 credit from this purchase. None can be removed now."


def test_a_cancelled_lesson_keeps_no_credit(on):
    purchase = on.package(credits=1)
    lesson = on.lesson("2027-03-01T10:00:00-06:00")
    refused(remove(on, purchase), "package_credits_booked")
    on.db.lessons.update_one({"id": lesson}, {"$set": {"cancelled": True, "status": "cancelled"}})
    ok(remove(on, purchase))


def test_each_booked_lesson_keeps_a_credit_on_the_purchase_it_would_use(on):
    older, newer = on.package(credits=1), on.package(credits=2)
    on.db.trainer_package_purchases.update_one({"id": newer}, {"$set": {"activated_at": "2026-02-01T00:00:00+00:00"}})
    on.lesson("2027-03-01T10:00:00-06:00")
    # The one booked lesson would use the older purchase's credit, so the newer one's are free to remove.
    refused(remove(on, older), "package_credits_booked")
    on.lesson("2027-03-08T10:00:00-06:00")
    refused(remove(on, newer, credits=2), "package_credits_booked")
    ok(remove(on, newer, credits=1))


def test_a_balance_that_changes_during_the_removal_is_not_written_over(on, monkeypatch):
    from core import package_credit_removal as removal
    purchase = on.package(credits=3)
    counted = removal.booked_floor

    async def meanwhile(db, row, **kwargs):
        floor = await counted(db, row, **kwargs)
        # A lesson completed elsewhere between the read and the write uses a credit.
        on.db.trainer_package_purchases.update_one({"id": purchase}, {"$inc": {"lesson_credits_remaining": -1}})
        return floor

    monkeypatch.setattr(removal, "booked_floor", meanwhile)
    refused(remove(on, purchase, credits=1, seen=3), "package_balance_changed")
    row = stored(on, purchase)
    assert row["lesson_credits_remaining"] == 2 and "credit_corrections" not in row


def request(c, start, status="pending", kind="extra", **extra):
    """A lesson request as the family's ask stores it (core/lesson_booking_requests.create)."""
    rid = "lbr-" + uuid4().hex
    c.db.lesson_booking_requests.insert_one({
        "id": rid, "barn_id": c.barn, "version": 1, "status": status, "rider_id": c.rider, "kind": kind,
        "trainer_user_id": c.trainer, "start_time": start, "duration_min": 45, "created_at": "2026-12-01T00:00:00+00:00",
        **extra})
    return rid


def test_a_lesson_asked_for_and_not_yet_answered_keeps_its_credit_too(on):
    purchase = on.package(credits=2)
    asked = request(on, "2027-03-01T10:00:00-06:00")
    request(on, "2027-03-02T10:00:00-06:00", status="declined")
    request(on, "2027-03-03T10:00:00-06:00", status="withdrawn")
    # A request to move a booked lesson books no new one.
    request(on, "2027-03-04T10:00:00-06:00", kind="reschedule", move_lesson_id="lesson-elsewhere")
    detail = refused(remove(on, purchase, credits=2), "package_credits_booked")
    assert detail["message"] == "Booked or requested lessons will use 1 credit from this purchase. You can remove up to 1."
    on.db.lesson_booking_requests.update_one({"id": asked}, {"$set": {"status": "declined"}})
    ok(remove(on, purchase, credits=2))


def test_a_purchase_that_expires_before_a_booked_lesson_keeps_no_credit_for_it(on, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",credit_expiry")
    purchase = on.package(credits=1)  # the last credit, so a lesson that keeps one always refuses the removal
    on.db.trainer_package_purchases.update_one({"id": purchase}, {"$set": {
        "credit_expiry": {"expires": True, "expires_after_days": 30, "at_expiry": "forfeit", "refund_form": None,
                          "terms_version": 1},
        "credit_expires_at": "2098-02-01T00:00:00+00:00"}})  # far ahead: expired credits are never removed
    lesson = on.lesson("2098-01-15T10:00:00-06:00")
    refused(remove(on, purchase), "package_credits_booked")  # a lesson before the expiry keeps its credit
    on.db.lessons.update_one({"id": lesson}, {"$set": {"start_time": "2098-03-01T10:00:00-06:00"}})
    ok(remove(on, purchase))  # one after it can't use this purchase, so it keeps nothing here


def _expiring(on, purchase, at_expiry, expires_at):
    on.db.trainer_package_purchases.update_one({"id": purchase}, {"$set": {
        "credit_expiry": {"expires": True, "expires_after_days": 30, "at_expiry": at_expiry,
                          "refund_form": "account_credit" if at_expiry == "refund" else None, "terms_version": 1},
        "credit_expires_at": expires_at}})


@pytest.mark.parametrize("at_expiry", ["forfeit", "refund"])
def test_credits_that_have_expired_are_never_removed_before_the_expiry_is_applied(on, monkeypatch, at_expiry):
    # Under refund terms a removal here would take away a refund the buyer's terms promise; under forfeit terms the
    # credits are gone anyway. Either way the expiry, not the trainer, says what happens to them.
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",credit_expiry")
    purchase = on.package(credits=3)
    _expiring(on, purchase, at_expiry, "2026-01-01T00:00:00+00:00")
    before = on.db.trainer_package_purchases.find_one({"id": purchase}, {"_id": 0})
    detail = refused(remove(on, purchase, credits=1), "package_credits_expired")
    assert detail["message"] == ("These credits have expired, so none can be removed. "
                                 "The purchase's terms say what happens to them.")
    assert on.db.trainer_package_purchases.find_one({"id": purchase}, {"_id": 0}) == before


def test_a_purchase_whose_expiry_cannot_be_read_needs_review_before_any_removal(on, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",credit_expiry")
    purchase = on.package(credits=3)
    _expiring(on, purchase, "forfeit", "not a date")
    before = on.db.trainer_package_purchases.find_one({"id": purchase}, {"_id": 0})
    refused(remove(on, purchase, credits=1), "lesson_package_review_required")
    assert on.db.trainer_package_purchases.find_one({"id": purchase}, {"_id": 0}) == before


def _async_db(c):
    from motor.motor_asyncio import AsyncIOMotorClient
    client = AsyncIOMotorClient(os.environ["MONGO_URL"])
    return client, client[c.db.name]


def sweep(c):
    from core import package_expiry_sweep

    async def run():
        client, db = _async_db(c)
        try:
            return await package_expiry_sweep.sweep(db)
        finally:
            client.close()
    return asyncio.run(run())


def notices(c):
    return list(c.db.notifications.find({"event_type": "trainer_package.credits_removed"}, {"_id": 0}))


def test_the_buyer_is_told_in_their_notices_once(on):
    purchase = on.package(credits=4)
    answer = ok(remove(on, purchase, credits=2, request_id="rm-told-once"))
    assert answer["notice"] == "written"
    [note] = notices(on)
    assert {k: note[k] for k in ("id", "user_id", "title", "summary", "link", "link_label")} == {
        "id": f"trainer-package-credits-removed-{answer['correction_id']}", "user_id": on.payer,
        "title": "Lesson Credits Removed", "summary": f"2 lesson credits removed by your trainer. Reason: {REASON}",
        "link": f"/billing/trainer-packages/{purchase}", "link_label": "View purchase"}
    assert not stored(on, purchase).get("account_credit_notices_owed")
    again = ok(remove(on, purchase, credits=2, seen=4, request_id="rm-told-once"))
    assert again["notice"] == "written" and len(notices(on)) == 1
    assert ok(remove(on, purchase, credits=1))["notice"] == "written"
    assert sorted(n["summary"] for n in notices(on))[0] == f"1 lesson credit removed by your trainer. Reason: {REASON}"


def test_a_notice_that_could_not_be_written_is_owed_and_written_once_later(on, monkeypatch):
    from core import package_expiry_sweep, trainer_credit_ledger as ledger
    real, calls = ledger._write_notice, {"n": 0}

    async def lost_once(db, notice):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("notice store unavailable")
        return await real(db, notice)
    monkeypatch.setattr(ledger, "_write_notice", lost_once)
    purchase = on.package(credits=3)
    answer = ok(remove(on, purchase, credits=1, request_id="rm-owed-once"))
    assert answer["notice"] == "owed" and notices(on) == []
    held = stored(on, purchase)["account_credit_notices_owed"]
    assert len(held) == 1, held
    owed = held[0]
    assert owed == {"kind": "credits_removed", "correction_id": answer["correction_id"], "purchase_id": purchase,
                    "payer_user_id": on.payer, "credits": 1, "reason": REASON, "at": owed["at"]}
    counts = sweep(on)
    assert sum(counts.values()) == 1 and not package_expiry_sweep.failed(counts)
    assert len(notices(on)) == 1 and not stored(on, purchase).get("account_credit_notices_owed")
    assert sweep(on) == {}  # nothing left to select
    assert ok(remove(on, purchase, credits=1, seen=3, request_id="rm-owed-once"))["notice"] == "written"
    assert len(notices(on)) == 1


def test_a_notice_written_but_still_owed_is_not_written_twice(on, monkeypatch):
    from core import trainer_credit_ledger as ledger
    real, calls = ledger._pull_owed, {"n": 0}

    async def lost_once(db, purchase_id, owed):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("purchase store unavailable")
        return await real(db, purchase_id, owed)
    monkeypatch.setattr(ledger, "_pull_owed", lost_once)
    purchase = on.package(credits=3)
    answer = ok(remove(on, purchase, credits=1, request_id="rm-pull-lost"))
    assert answer["notice"] == "owed" and len(notices(on)) == 1
    # The screen asks again with the same request: the notice is found written, not written again, and pulled.
    assert ok(remove(on, purchase, credits=1, seen=3, request_id="rm-pull-lost"))["notice"] == "written"
    assert len(notices(on)) == 1 and not stored(on, purchase).get("account_credit_notices_owed")


async def _failing(db, notice):
    raise RuntimeError("notice store unavailable")


def test_an_account_credit_notice_owed_alongside_still_sends_and_an_unknown_kind_never_does(on, monkeypatch):
    from core import package_expiry_sweep, trainer_credit_ledger as ledger
    purchase = on.package(credits=3)
    credit = {"entry_id": "led-" + uuid4().hex, "purchase_id": purchase, "payer_user_id": on.payer, "credit_cents": 500,
              "credits": 1, "package_name": "Ten lessons", "at": "2026-12-01T00:00:00+00:00"}
    # Shaped as an account-credit record in every field but its kind, so only the kind keeps it from being sent as one.
    unknown = {**credit, "entry_id": "led-" + uuid4().hex, "kind": "credits_added"}
    on.db.trainer_package_purchases.update_one({"id": purchase}, {"$set": {ledger.NOTICES_OWED: [credit, unknown]}})
    with monkeypatch.context() as patch:
        patch.setattr(ledger, "_write_notice", _failing)
        answer = ok(remove(on, purchase, credits=1))
    assert answer["notice"] == "owed"
    counts = sweep(on)
    assert package_expiry_sweep.failed(counts) and counts.get(package_expiry_sweep.NOTICE_PENDING) == 1
    [paid] = list(on.db.notifications.find({"event_type": "trainer_package.account_credit"}))
    assert paid["id"] == f"trainer-package-account-credit-{credit['entry_id']}" and "$5.00" in paid["summary"]
    [removed] = notices(on)
    assert removed["id"] == f"trainer-package-credits-removed-{answer['correction_id']}"
    assert on.db.notifications.count_documents({}) == 2  # the unknown kind is never sent as either
    assert stored(on, purchase)[ledger.NOTICES_OWED] == [unknown]
