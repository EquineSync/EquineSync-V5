"""FF-14-R010 (a): My Lessons lists each use of a package credit or of an agreement's allowance, named by its lesson,
with its source. The source opens only for the person who pays for it, and the list adds up to the count shown.

Uses the allowance counting tests' app, logins and records (test_ff14_r002_allowance_counting)."""
from __future__ import annotations

import asyncio
import os
import secrets
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock

import bcrypt
import pytest

from test_ff14_r002_allowance_counting import ON, _book_group_lessons, ctx, ok  # noqa: F401  (ctx is that file's fixture)

AGREEMENT_USE = {"kind", "returned", "quarters", "version", "lesson"}
CREDIT_USE = {"kind", "returned", "returned_to", "credits", "lesson"}
LESSON = {"id", "start_time", "trainer_name"}


def on_day(monkeypatch, moment):
    """My Lessons reads the current period on this day, as the counting tests pin it."""
    from core import own_lessons

    class Day(date):
        @classmethod
        def today(cls):
            return moment.date()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.replace(tzinfo=None) if tz is None else moment.astimezone(tz)

    monkeypatch.setattr(own_lessons, "date", Day)
    monkeypatch.setattr(own_lessons, "datetime", Clock)


def login(c, name, role):
    uid = f"{c.key}-{name}"
    password = secrets.token_urlsafe(24)
    c.db.users.insert_one({"id": uid, "email": uid + "@example.invalid", "full_name": "Synthetic " + name, "role": role,
                           "barn_id": c.barn, "minor_status": "adult", "email_verified": True, "account_status": "active",
                           "role_status": "active", "status": "active",
                           "password_hash": bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()})
    c.db.account_memberships.insert_one({"id": uid + "-membership", "user_id": uid, "account_type": "facility",
                                         "account_id": c.barn, "barn_id": c.barn, "role": role,
                                         "membership_status": "active", "role_status": "active"})
    response = c.client.post("/api/auth/login", json={"email": uid + "@example.invalid", "password": password})
    assert response.status_code == 200, response.text
    c.headers[name] = {"Authorization": "Bearer " + response.json()["token"], "X-Active-Barn": c.barn}
    return uid


def workspace(c):
    return ok(c.call("GET", "/my-lessons", role="rider"))


def allowance(c, kind, row_id=None):
    rows = [r for r in workspace(c)["allowances"] if r["kind"] == kind and (row_id is None or r["id"] == row_id)]
    assert len(rows) == 1, rows
    return rows[0]


def test_each_use_of_an_allowance_is_named_by_its_lesson_and_the_uses_add_up_to_the_count(ctx, monkeypatch):
    c = ctx
    on_day(monkeypatch, datetime(2026, 3, 4, 18, tzinfo=timezone.utc))  # Wednesday 4 March on the barn's clock
    agreement_id = c.agreement(count=2, period="weekly")
    week_before = c.lesson("2026-02-24T10:00:00-06:00")
    monday, tuesday, wednesday = (c.lesson(f"2026-03-0{day}T10:00:00-06:00") for day in (2, 3, 4))
    for lesson in (week_before, monday, tuesday):
        ok(c.complete(lesson))
    ok(c.call("POST", f"/lessons/{tuesday}/reopen", {"reason": "Marked on the wrong lesson"}))
    ok(c.complete(wednesday))

    row = allowance(c, "contract_allowance")
    period = row["current_period"]
    assert (period["start"], period["end"], period["used_quarters"], period["remaining_quarters"]) == (
        "2026-03-02", "2026-03-08", 8, 0)
    # This week's three uses, oldest lesson first; the one given back is still listed, and last week's isn't.
    assert [(u["lesson"]["id"], u["kind"], u["quarters"], u["returned"], u["version"]) for u in row["uses"]] == [
        (monday, "lesson", 4, False, 1), (tuesday, "lesson", 4, True, 1), (wednesday, "lesson", 4, False, 1)]
    assert sum(u["quarters"] for u in row["uses"] if not u["returned"]) == period["used_quarters"]
    # Only what it was, its units and whether it was given back: no notes, amounts, payer or invoice.
    assert all(set(u) == AGREEMENT_USE and set(u["lesson"]) == LESSON for u in row["uses"])
    # Each lesson in the same words as the schedule on that page.
    schedule = {lesson["id"]: lesson for lesson in workspace(c)["lessons"]}
    for use in row["uses"]:
        shown = schedule[use["lesson"]["id"]]
        assert (use["lesson"]["start_time"], use["lesson"]["trainer_name"]) == (shown["start_time"], shown["trainer_name"])
    program = c.db.trainer_billing_programs.find_one({"id": c.db.trainer_billing_agreements.find_one(
        {"id": agreement_id})["program_id"]})
    assert row["source"] == {"kind": "agreement", "name": program["name"], "can_open": True}  # the reader pays for it


def test_each_package_credit_used_is_named_by_its_lesson_and_one_given_back_is_shown_as_given_back(ctx, monkeypatch):
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",packages")
    purchase = c.package(credits=4)
    first, second = c.lesson("2026-03-02T10:00:00-06:00"), c.lesson("2026-03-03T10:00:00-06:00")
    ok(c.complete(first))
    ok(c.complete(second))
    ok(c.call("POST", f"/lessons/{second}/reopen", {}))

    row = allowance(c, "package_credits", "package:" + purchase)
    assert row["remaining"] == 3
    assert [(u["lesson"]["id"], u["kind"], u["credits"], u["returned"], u["returned_to"]) for u in row["uses"]] == [
        (first, "lesson", 1, False, None), (second, "lesson", 1, True, "balance")]
    assert sum(u["credits"] for u in row["uses"] if not u["returned"]) == row["total"] - row["remaining"]
    assert all(set(u) == CREDIT_USE and set(u["lesson"]) == LESSON for u in row["uses"])
    stored = c.db.trainer_package_purchases.find_one({"id": purchase})
    assert row["source"] == {"kind": "purchase", "name": stored["package_name"], "can_open": True, "purchase_id": purchase}


def test_a_reader_who_does_not_pay_sees_each_source_by_name_and_another_payers_invoice_stays_closed(ctx, monkeypatch):
    """The rider's own account reads My Lessons. The barn manager bought the package and another adult pays the
    agreement, so neither source opens here, and that payer's invoice stays closed to this reader."""
    c = ctx
    on_day(monkeypatch, datetime(2026, 3, 4, 18, tzinfo=timezone.utc))
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",packages")
    manager, other = login(c, "manager", "barn_manager"), login(c, "other", "parent")
    binding = ok(c.call("POST", "/billing/trainer-bindings", c.proposal(count=1, period="weekly", payer_user_id=other)))
    ok(c.call("POST", f"/billing/trainer-bindings/agreements/{binding['agreement_id']}/respond",
              {"version": binding["version"], "accept": True, "confirmed": True}, role="other"))
    purchase = c.package(credits=2)
    c.db.trainer_package_purchases.update_one({"id": purchase}, {"$set": {"purchased_by_user_id": manager}})
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    ok(c.complete(lesson))

    c.db.users.update_one({"id": c.trainer}, {"$set": {"stripe_connect_account_id": "acct_trainer"}})
    notice = AsyncMock(return_value={"inbox": True, "email": {"status": "disabled"}})
    monkeypatch.setattr("routes.billing.notify_owner_billing", notice)
    invoice = ok(c.call("POST", "/billing/trainer-invoices", {
        "request_id": c.key + "-invoice", "program_id": binding["program_id"], "agreement_id": binding["agreement_id"],
        "agreement_version": 1, "service_from": "2026-03-01", "service_through": "2026-03-31",
        "due_date": "2026-03-15", "confirmed": True}))["id"]
    assert invoice in {row["id"] for row in ok(c.call("GET", "/billing/trainer-invoices", role="other"))}

    response = c.call("GET", "/my-lessons", role="rider")
    contract = allowance(c, "contract_allowance")
    assert [u["lesson"]["id"] for u in contract["uses"]] == [lesson]
    assert contract["source"]["can_open"] is False and contract["source"]["kind"] == "agreement"
    package = allowance(c, "package_credits", "package:" + purchase)
    assert package["uses"] == []  # the agreement covered the lesson
    assert package["source"] == {"kind": "purchase", "name": package["label"], "can_open": False}  # no purchase id
    assert invoice not in response.text and other not in response.text and manager not in response.text
    # Neither payer's record opens for this reader.
    assert invoice not in {row["id"] for row in ok(c.call("GET", "/billing/trainer-invoices", role="rider"))}
    assert purchase not in {row["id"] for row in ok(c.call("GET", "/trainer-package-purchases", role="rider"))}
    assert purchase in {row["id"] for row in ok(c.call("GET", "/trainer-package-purchases", role="manager"))}


def test_without_the_switches_there_is_no_list_of_uses(ctx, monkeypatch):
    c = ctx
    on_day(monkeypatch, datetime(2026, 3, 4, 18, tzinfo=timezone.utc))
    c.agreement(count=2, period="weekly")
    purchase = c.package(credits=4)
    ok(c.complete(c.lesson("2026-03-02T10:00:00-06:00")))
    # Counting on but packages off: the agreement's uses, and nothing new on the package.
    package = allowance(c, "package_credits", "package:" + purchase)
    assert "uses" not in package and "source" not in package
    assert len(allowance(c, "contract_allowance")["uses"]) == 1
    # Counting off too: no current period, so no list either.
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    contract = allowance(c, "contract_allowance")
    assert "current_period" not in contract and "uses" not in contract and "source" not in contract


def test_uses_for_a_rider_the_reader_does_not_follow_are_only_added_up(ctx, monkeypatch):
    """A student agreement counts the lessons of every rider record with that student profile. The reader follows one
    of two such riders: the other's uses are in the count and in one total, and nothing of their lessons is shown."""
    c = ctx
    on_day(monkeypatch, datetime(2026, 3, 4, 18, tzinfo=timezone.utc))
    student, other = c.key + "-student", c.key + "-other-rider"
    c.db.student_profiles.insert_one({"id": student, "barn_id": c.barn, "full_name": "Synthetic adult student",
                                      "minor_status": "adult", "status": "active"})
    c.db.riders.update_one({"id": c.rider}, {"$set": {"student_profile_id": student}})
    c.db.riders.insert_one({"id": other, "barn_id": c.barn, "full_name": "Synthetic other rider", "minor_status": "adult",
                            "age": 30, "account_user_id": c.key + "-someone-else", "trainer_id": c.trainer,
                            "status": "active", "student_profile_id": student})
    c.agreement(count=3, period="weekly", beneficiary={"kind": "student", "id": student})
    mine = c.lesson("2026-03-02T10:00:00-06:00")
    theirs = [c.lesson(f"2026-03-0{day}T1{day}:00:00-06:00", rider_id=other) for day in (3, 4)]
    for lesson in (mine, *theirs):
        ok(c.complete(lesson))
    ok(c.call("POST", f"/lessons/{theirs[1]}/reopen", {"reason": "Marked on the wrong lesson"}))
    assert {u["rider_id"] for u in c.uses(state="used")} == {c.rider, other}  # both riders' lessons count here

    from core import own_lessons
    named, real = [], own_lessons._lesson_names

    async def recording(*args):
        found = await real(*args)
        named.extend(found)
        return found
    monkeypatch.setattr(own_lessons, "_lesson_names", recording)
    response = c.call("GET", "/my-lessons", role="rider")
    assert mine in named and not set(theirs) & set(named)  # their lessons' times and trainers are never even read
    row = allowance(c, "contract_allowance")
    assert row["current_period"]["used_quarters"] == 8
    assert [(u["lesson"]["id"], u["quarters"], u["returned"]) for u in row["uses"]] == [(mine, 4, False)]
    assert row["other_riders_quarters"] == 4  # the one given back is in neither
    assert sum(u["quarters"] for u in row["uses"] if not u["returned"]) + row["other_riders_quarters"] == 8
    assert all(set(u) == AGREEMENT_USE for u in row["uses"])
    starts = [c.stored(lesson)["start_time"] for lesson in theirs]
    for hidden in (*theirs, other, "Synthetic other rider", c.key + "-someone-else", *starts, "T13:00", "T14:00"):
        assert hidden not in response.text


def test_another_rider_record_the_reader_follows_is_their_own_never_another_riders(ctx, monkeypatch):
    """One student profile can have two rider records, and this reader follows both: a use under either is theirs."""
    c = ctx
    on_day(monkeypatch, datetime(2026, 3, 4, 18, tzinfo=timezone.utc))
    student, second = c.key + "-student", c.key + "-second-record"
    c.db.student_profiles.insert_one({"id": student, "barn_id": c.barn, "full_name": "Synthetic adult student",
                                      "minor_status": "adult", "status": "active"})
    c.db.riders.update_one({"id": c.rider}, {"$set": {"student_profile_id": student}})
    c.db.riders.insert_one({"id": second, "barn_id": c.barn, "full_name": "Synthetic adult", "minor_status": "adult",
                            "age": 30, "account_user_id": c.payer, "trainer_id": c.trainer, "status": "active",
                            "student_profile_id": student})
    c.agreement(count=3, period="weekly", beneficiary={"kind": "student", "id": student})
    lessons = [c.lesson("2026-03-02T10:00:00-06:00"), c.lesson("2026-03-03T10:00:00-06:00", rider_id=second)]
    for lesson in lessons:
        ok(c.complete(lesson))
    row = allowance(c, "contract_allowance")
    assert [(u["lesson"]["id"], u["quarters"]) for u in row["uses"]] == [(lessons[0], 4), (lessons[1], 4)]
    assert "other_riders_quarters" not in row


def _loses_a_rider_while_lessons_are_read(c, monkeypatch, rider):
    """The reader stops being this rider's account while the used lessons' times and trainers are being read."""
    from core import own_lessons
    read, real = [], own_lessons._lesson_names

    async def then_unlinked(*args):
        found = await real(*args)
        read.extend(found)
        c.db.riders.update_one({"id": rider}, {"$set": {"account_user_id": c.key + "-someone-else"}})
        return found
    monkeypatch.setattr(own_lessons, "_lesson_names", then_unlinked)
    return read


def test_a_rider_lost_while_their_used_lessons_are_read_releases_none_of_them(ctx, monkeypatch):
    c = ctx
    on_day(monkeypatch, datetime(2026, 3, 4, 18, tzinfo=timezone.utc))
    c.agreement(count=2, period="weekly")
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    ok(c.complete(lesson))
    assert allowance(c, "contract_allowance")["uses"][0]["lesson"]["id"] == lesson
    read = _loses_a_rider_while_lessons_are_read(c, monkeypatch, c.rider)
    response = c.call("GET", "/my-lessons", role="rider")
    body = ok(response)
    assert read == [lesson]  # its time and trainer were read before the link was gone
    assert (body["riders"], body["lessons"], body["allowances"]) == ([], [], [])
    assert lesson not in response.text


def test_losing_one_of_two_riders_on_an_agreement_lists_no_uses_rather_than_theirs(ctx, monkeypatch):
    c = ctx
    on_day(monkeypatch, datetime(2026, 3, 4, 18, tzinfo=timezone.utc))
    student, second = c.key + "-student", c.key + "-second-record"
    reader = c.db.riders.find_one({"id": c.rider})["account_user_id"]
    c.db.student_profiles.insert_one({"id": student, "barn_id": c.barn, "full_name": "Synthetic adult student",
                                      "minor_status": "adult", "status": "active"})
    c.db.riders.update_one({"id": c.rider}, {"$set": {"student_profile_id": student}})
    c.db.riders.insert_one({"id": second, "barn_id": c.barn, "full_name": "Synthetic second record", "minor_status": "adult",
                            "age": 30, "account_user_id": reader, "trainer_id": c.trainer, "status": "active",
                            "student_profile_id": student})
    c.agreement(count=3, period="weekly", beneficiary={"kind": "student", "id": student})
    first, theirs = c.lesson("2026-03-02T10:00:00-06:00"), c.lesson("2026-03-03T13:00:00-06:00", rider_id=second)
    for lesson in (first, theirs):
        ok(c.complete(lesson))
    before = allowance(c, "contract_allowance")
    assert {u["lesson"]["id"] for u in before["uses"]} == {first, theirs}
    lost, kept = (second, c.rider) if before["rider_id"] == c.rider else (c.rider, second)
    _loses_a_rider_while_lessons_are_read(c, monkeypatch, lost)
    response = c.call("GET", "/my-lessons", role="rider")
    body = ok(response)
    assert [r["id"] for r in body["riders"]] == [kept]
    row, = body["allowances"]
    assert row["uses"] is None  # the screen says the list couldn't be loaded, and the count stands
    assert row["current_period"]["used_quarters"] == before["current_period"]["used_quarters"] == 8
    assert (theirs if lost == second else first) not in response.text


def test_credits_spent_before_uses_were_listed_are_one_line_so_the_list_still_adds_up(ctx, monkeypatch):
    """A purchase older than the per-lesson record (each credit's lesson is recorded from 14 Oct 2026) spent credits
    with no use listed. The list shows the uses it has, and the rest as one number."""
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",packages")
    older = c.package(credits=10)
    c.db.trainer_package_purchases.update_one({"id": older}, {"$set": {"lesson_credits_remaining": 7}})
    row = allowance(c, "package_credits", "package:" + older)
    assert (row["remaining"], row["uses"], row.get("unlisted_credits")) == (7, [], 3)  # .get: a missing one fails here
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    ok(c.complete(lesson))  # one more, recorded with its lesson
    row = allowance(c, "package_credits", "package:" + older)
    assert ([u["lesson"]["id"] for u in row["uses"]], row.get("unlisted_credits")) == ([lesson], 3)
    assert sum(u["credits"] for u in row["uses"] if not u["returned"]) + row["unlisted_credits"] == row["total"] - row["remaining"]
    current = c.package(credits=4)
    assert "unlisted_credits" not in allowance(c, "package_credits", "package:" + current)


def test_a_package_list_with_more_uses_than_credits_spent_is_not_shown(monkeypatch):
    from core import own_lessons
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",packages")
    row = {"id": "p", "rider_id": "r", "status": "active", "lesson_credits_total": 4, "lesson_credits_remaining": 4,
           "package_name": "Four",
           "lesson_credit_events": [{"lesson_id": "l", "completed_at": "2026-03-02T17:00:00+00:00", "restored": False}]}
    assert own_lessons._package_uses({"id": "u"}, row)["uses"] is None  # the screen says the list couldn't be loaded


class _NoLessons:
    """The purchase lists read each use's lesson start; these rows' lessons are not stored."""
    class lessons:
        @staticmethod
        def find(*_args, **_kwargs):
            class Cursor:
                async def to_list(self, length=None):
                    return []
            return Cursor()


def _used(lesson, returned=False):
    return {"lesson_id": lesson, "completed_at": "2026-03-02T17:00:00+00:00", "restored": returned}


@pytest.mark.parametrize("counts", [
    pytest.param({"lesson_credits_remaining": 7, "lesson_credit_events": [_used("l-1")]}, id="spent_before_listing"),
    pytest.param({"status": "depleted", "lesson_credits_remaining": 0,
                  "lesson_credit_events": [_used("l-1"), _used("l-2", returned=True)]}, id="depleted"),
    pytest.param({"status": "refunded", "lesson_credits_remaining": 0, "refunded_credits": 6,
                  "lesson_credit_events": [_used("l-1")]}, id="refunded"),
    pytest.param({"lesson_credits_remaining": 2, "forfeited_credits": 3, "refund_due_credits": 1},
                 id="taken_out_at_expiry"),
    pytest.param({"lesson_credits_remaining": None}, id="credits_left_unreadable"),
    pytest.param({"status": "pending", "lesson_credits_remaining": 0}, id="pending"),
    pytest.param({"lesson_credits_remaining": 10, "lesson_credit_events": [_used("l-1")]}, id="more_uses_than_spent"),
])
def test_my_lessons_counts_unlisted_credits_as_the_purchase_lists_do(monkeypatch, counts):
    """One rule for every list of a purchase's uses (FF-14-R007 (a)): My Lessons and the purchase lists agree on
    whether the list is shown and on the credits spent with no use listed."""
    from core import own_lessons, package_credit_history as history
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",packages")
    row = {"id": "p", "rider_id": "r", "barn_id": "b", "status": "active", "lesson_credits_total": 10,
           "package_name": "Ten", **counts}
    mine = own_lessons._package_uses({"id": "u"}, row)
    theirs, = asyncio.run(history.with_credit_uses(_NoLessons, [dict(row)]))
    assert (mine.get("uses") is None, mine.get("unlisted_credits")) == (
        theirs.get("credit_uses") is None, theirs.get("unlisted_credits"))


def test_a_pending_purchase_has_no_credits_spent_on_either_list(monkeypatch):
    """A purchase is stored with no credits while its payment is pending; it has spent none."""
    from core import own_lessons, package_credit_history as history
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",packages")
    row = {"id": "p", "rider_id": "r", "barn_id": "b", "status": "pending", "lesson_credits_total": 10,
           "lesson_credits_remaining": 0, "package_name": "Ten"}
    mine = own_lessons._package_uses({"id": "u"}, row)
    theirs, = asyncio.run(history.with_credit_uses(_NoLessons, [dict(row)]))
    assert (mine.get("uses"), mine.get("unlisted_credits")) == ([], None)
    assert (theirs.get("credit_uses"), theirs.get("unlisted_credits")) == ([], None)


def test_a_credit_forfeited_after_the_credits_expired_is_listed_as_forfeited(ctx, monkeypatch):
    """The same lesson reopened after its package's credits expired: the credit follows the expiry terms."""
    from core import trainer_package_expiry as package_expiry
    from motor.motor_asyncio import AsyncIOMotorClient
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",packages,credit_expiry")
    purchase = c.package(credits=2)
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    ok(c.complete(lesson))
    c.db.trainer_package_purchases.update_one({"id": purchase}, {"$set": {
        "credit_expires_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
        "credit_expiry": {"expires": True, "expires_after_days": 30, "at_expiry": "forfeit", "refund_form": None,
                          "terms_version": 1}}})

    async def expire():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await package_expiry.apply_expiry(client[c.db.name], purchase)
        finally:
            client.close()
    assert asyncio.run(expire())["outcome"] == "forfeited"
    ok(c.call("POST", f"/lessons/{lesson}/reopen", {"reason": "Marked on the wrong lesson"}))
    row = allowance(c, "package_credits", "package:" + purchase)
    assert [(u["lesson"]["id"], u["returned"], u["returned_to"]) for u in row["uses"]] == [(lesson, True, "forfeited")]
    assert "unlisted_credits" not in row  # forfeited credits are neither used nor unlisted


def test_a_group_lesson_switched_off_during_the_read_is_not_called_one_in_its_uses(ctx, monkeypatch):
    from core import own_lessons
    c = ctx
    on_day(monkeypatch, datetime(2026, 3, 4, 18, tzinfo=timezone.utc))
    _, lessons = _book_group_lessons(c, monkeypatch, 2)
    ok(c.complete(lessons[0]))
    assert allowance(c, "contract_allowance")["uses"][0]["lesson"]["group"] is True
    real = own_lessons._name_used_lessons

    async def then_switch_off(*args):
        await real(*args)
        monkeypatch.setenv("TRAINING_FEATURES", ON)  # group lessons switched off while the read is under way
    monkeypatch.setattr(own_lessons, "_name_used_lessons", then_switch_off)
    view = workspace(c)
    [use] = next(r for r in view["allowances"] if r["kind"] == "contract_allowance")["uses"]
    assert "group" not in use["lesson"] and all("group" not in lesson for lesson in view["lessons"])
