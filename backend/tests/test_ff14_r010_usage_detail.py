"""FF-14-R010 (a): My Lessons lists each use of a package credit or of an agreement's allowance, named by its lesson,
with its source. The source opens only for the person who pays for it, and the list adds up to the count shown.

Uses the allowance counting tests' app, logins and records (test_ff14_r002_allowance_counting)."""
from __future__ import annotations

import secrets
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock

import bcrypt

from test_ff14_r002_allowance_counting import ON, ctx, ok  # noqa: F401  (ctx is that file's fixture)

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

    response = c.call("GET", "/my-lessons", role="rider")
    row = allowance(c, "contract_allowance")
    assert row["current_period"]["used_quarters"] == 8
    assert [(u["lesson"]["id"], u["quarters"], u["returned"]) for u in row["uses"]] == [(mine, 4, False)]
    assert row["other_riders_quarters"] == 4  # the one given back is in neither
    assert sum(u["quarters"] for u in row["uses"] if not u["returned"]) + row["other_riders_quarters"] == 8
    assert all(set(u) == AGREEMENT_USE for u in row["uses"])
    starts = [c.stored(lesson)["start_time"] for lesson in theirs]
    for hidden in (*theirs, other, "Synthetic other rider", c.key + "-someone-else", *starts, "T13:00", "T14:00"):
        assert hidden not in response.text
