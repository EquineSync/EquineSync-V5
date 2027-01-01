"""FF-14-R002 round 1: counting agreement allowances (board #1610; design note agreed by the lead, 21 Nov 2026).

Founder rulings (verbatim):
- A1 "A1 they lapse" (18 Nov 2026 23:55:07Z)
- A2 "A2 the barn's time zone" (18 Nov 2026 23:55:11Z)
- GP5b "GP5b yes, a paid agreement goes first" (19 Nov 2026 10:39:21Z)
- EX5 "EX5 yes, as a completed lesson, but trainer may select for credits to be returned (this applies for any late
  cancel credit)." (21 Nov 2026 20:39:35Z)

The founder's answers to AQ1-AQ7 (22 Nov 2026, relayed by the lead) are quoted in core/lesson_allowance where each is
built: AQ1 "AQ1 no, it counts when completed", AQ2 "AQ2 yes, and the trainer can return it", AQ3 "AQ3 Monday, and the
calendar month", AQ4 "if an agreement begins mid way through the month, the partial month is pro-rated", AQ7 "Lessons
refer to rider and training sessions refer to horse only training". The lead's rulings: a period's count comes from
the version in force at its start, and each lesson is judged by the version in force on its own date (21 Nov); an
agreement's first and last periods are pro-rated by the days it is in force and rounded up (AQ4, AQ4a, AQ4b, 22 Nov);
with the switch on, a horse agreement is out of a lesson's coverage, and off, its refusal stands (22 Nov).

Real app and a MongoDB replica set (completion runs in a snapshot transaction). Lessons sit on fixed past dates inside
agreements on fixed dates, so nothing here reads today's date, except the late-cancel tests: a cancel must come before
its lesson, so those lessons start hours from now, under a contract-term allowance whose one period runs to 2099.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import bcrypt
import pytest

ZONE = "America/Chicago"
ON = "lessons,allowance_counting"
FAMILY_ON = "lessons,lesson_notices,client_cancel,allowance_counting"
USES = "lesson_allowance_uses"


def _started_with_counting_on(name):
    """The test process boots with the switch off, so startup made no allowance index (as on main). This is the start
    that turns counting on: core/lifespan's own step, with the switch on (set by ctx), on the app's database."""
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import lesson_allowance

    async def start():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await lesson_allowance.at_startup(motor[name])
        finally:
            motor.close()
    assert lesson_allowance.on()
    asyncio.run(start())


@pytest.fixture
def ctx(app_client, isolated_app_database, monkeypatch):
    import server
    assert not server.app.dependency_overrides
    # The operator declaration the package path needs (as test_pc05_coverage_safety); synthetic, not fleet evidence.
    monkeypatch.setenv("LESSON_COVERAGE_WRITERS_READY", "true")
    monkeypatch.setenv("TRAINING_FEATURES", ON)
    client, db = app_client, isolated_app_database
    key = "r002-" + uuid4().hex[:10]
    barn, trainer, payer, rider = key + "-barn", key + "-trainer", key + "-payer", key + "-rider"
    db.barns.insert_one({"id": barn, "status": "active", "timezone": ZONE, "profile_in_barns": True})
    headers = {}
    for uid, role in ((trainer, "trainer"), (payer, "rider")):
        password = secrets.token_urlsafe(24)
        db.users.insert_one({"id": uid, "email": uid + "@example.invalid", "full_name": "Synthetic " + role, "role": role,
                             "barn_id": barn, "minor_status": "adult", "email_verified": True, "account_status": "active",
                             "role_status": "active", "status": "active",
                             "password_hash": bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()})
        db.account_memberships.insert_one({"id": uid + "-membership", "user_id": uid, "account_type": "facility",
                                           "account_id": barn, "barn_id": barn, "role": role,
                                           "membership_status": "active", "role_status": "active"})
        response = client.post("/api/auth/login", json={"email": uid + "@example.invalid", "password": password})
        assert response.status_code == 200, response.text
        headers[role] = {"Authorization": "Bearer " + response.json()["token"], "X-Active-Barn": barn}
    db.riders.insert_one({"id": rider, "barn_id": barn, "full_name": "Synthetic adult", "minor_status": "adult", "age": 30,
                          "account_user_id": payer, "trainer_id": trainer, "status": "active"})
    _started_with_counting_on(db.name)

    def call(method, path, payload=None, role="trainer"):
        return client.request(method, "/api" + path, headers=headers[role], **({"json": payload} if payload is not None else {}))

    def proposal(count=2, period="weekly", start="2026-01-01", through="2026-12-31", beneficiary=None, **part_terms):
        return {"request_id": key + "-" + uuid4().hex, "program_name": "Synthetic contract", "payer_user_id": payer,
                 "beneficiary": beneficiary or {"kind": "rider", "id": rider}, "source_reference": "SYNTHETIC-R002",
                 "source_version": "1", "reviewed_terms": "Synthetic monthly price includes private lessons for this named rider.",
                 "price_cents": 30000, "currency": "USD", "cadence": "monthly", "allowance_count": count,
                 "allowance_unit": "private lessons", "allowance_period": period, "effective_from": start,
                 "effective_through": through, "issuer_review_confirmed": True, **part_terms}

    def agreement(**terms):
        response = call("POST", "/billing/trainer-bindings", proposal(**terms))
        assert response.status_code == 200, response.text
        row = response.json()
        response = call("POST", f"/billing/trainer-bindings/agreements/{row['agreement_id']}/respond",
                        {"version": row["version"], "accept": True, "confirmed": True}, role="rider")
        assert response.status_code == 200, response.text
        return row["agreement_id"]

    def amend(agreement_id, effective_from, **changes):
        """An accepted later version. The amendment writer only takes a current or future date, so a version that came
        into force on a fixed past date is written here as that writer leaves it once accepted (a reachable state)."""
        stored = db.trainer_billing_agreements.find_one({"id": agreement_id})
        first = stored["versions"][0]
        version = {**first, "version": len(stored["versions"]) + 1, "effective_from": effective_from, **changes}
        db.trainer_billing_agreements.update_one({"id": agreement_id}, {"$push": {"versions": version}})

    def package(credits=4):
        purchase = key + "-purchase-" + uuid4().hex[:6]
        db.trainer_package_purchases.insert_one({
            "id": purchase, "barn_id": barn, "rider_id": rider, "trainer_user_id": trainer, "purchased_by_user_id": payer,
            "package_name": "Synthetic settled-status fixture only", "status": "active", "settlement_status": "settled",
            "activated_at": "2026-01-01T00:00:00+00:00", "lesson_credits_total": credits, "lesson_credits_remaining": credits,
            "lesson_credit_events": [], "refunded_credits": 0, "financial_effect": None, "amount_cents": 20000})
        return purchase

    def lesson(start, **extra):
        response = call("POST", "/lessons", {"rider_id": rider, "trainer_id": trainer, "start_time": start, "duration_min": 45,
                                             "focus": "Synthetic lesson", **extra})
        assert response.status_code == 200, response.text
        return response.json()["id"]

    def complete(lesson_id):
        return call("POST", f"/lessons/{lesson_id}/complete", {})

    def stored(lesson_id):
        return db.lessons.find_one({"id": lesson_id}, {"_id": 0})

    def uses(**query):
        return list(db[USES].find({"barn_id": barn, **query}, {"_id": 0}))

    return SimpleNamespace(client=client, db=db, call=call, proposal=proposal, agreement=agreement, amend=amend, package=package, lesson=lesson,
                           complete=complete, stored=stored, uses=uses, headers=headers, barn=barn, trainer=trainer,
                           payer=payer, rider=rider, key=key)


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def refused(response, code, status=409):
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == code, response.text
    return response.json()["detail"]


def state(c, lesson_id):
    return c.stored(lesson_id).get("allowance_state")


def one_use(c, lesson_id):
    rows = c.uses(lesson_id=lesson_id, state="used")
    assert len(rows) == 1, rows
    return rows[0]


# ---------------- with the switch off, today exactly ----------------

@pytest.mark.parametrize("features", ["lessons", "allowance_counting"])
def test_switch_off_a_package_and_an_allowance_still_refuse(ctx, monkeypatch, features):
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", features)
    c.agreement()
    purchase = c.package()
    before = c.db.trainer_package_purchases.find_one({"id": purchase})
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    detail = refused(c.complete(lesson), "lesson_coverage_review_required")
    from core import lesson_coverage_safety as coverage
    assert detail["message"] == coverage.MESSAGE
    assert c.db.trainer_package_purchases.find_one({"id": purchase}) == before
    assert not c.stored(lesson).get("completed")
    assert c.db[USES].count_documents({}) == 0


@pytest.mark.parametrize("features", ["lessons", "allowance_counting"])
def test_switch_off_package_checks_refuse_in_todays_order(ctx, monkeypatch, features):
    """With the switch off, a held package and an agreement refuse as today, in today's order: the writers'
    declaration, then the package's hold, then needs_review. Nothing is counted."""
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", features)
    c.agreement(count=2, period="weekly")
    purchase = c.package()
    c.db.trainer_package_purchases.update_one({"id": purchase}, {"$set": {"lesson_credit_events": [{"unreadable": True}]}})
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    monkeypatch.delenv("LESSON_COVERAGE_WRITERS_READY")
    refused(c.complete(lesson), "lesson_coverage_protocol_unavailable")
    monkeypatch.setenv("LESSON_COVERAGE_WRITERS_READY", "true")
    refused(c.complete(lesson), "lesson_package_review_required")
    listed = {row["id"]: row for row in ok(c.call("GET", "/lessons"))}
    assert listed[lesson]["completion_review"]["code"] == "lesson_package_review_required"
    c.db.trainer_package_purchases.update_one({"id": purchase}, {"$set": {"lesson_credit_events": []}})
    refused(c.complete(lesson), "lesson_coverage_review_required")
    assert not c.stored(lesson).get("completed") and c.db[USES].count_documents({}) == 0


@pytest.mark.parametrize("features", ["lessons", "allowance_counting"])
def test_switch_off_an_allowance_alone_completes_with_nothing_counted(ctx, monkeypatch, features):
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", features)
    c.agreement(count=1)
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    ok(c.complete(lesson))
    row = c.stored(lesson)
    assert row["completed"] is True
    assert not {"allowance_use_id", "allowance_state", "allowance_returned_use_id"} & set(row)
    assert c.db[USES].count_documents({}) == 0
    ok(c.call("POST", f"/lessons/{lesson}/reopen", {}))
    assert not {"allowance_use_id", "allowance_state", "allowance_returned_use_id"} & set(c.stored(lesson))


# ---------------- counting ----------------

def _book_group_lessons(ctx, monkeypatch, quarters):
    covered = 4 // quarters
    agreement = ctx.agreement(count=1, period="monthly", allowance_unit="lesson units",
                              group_lesson_quarters=quarters,
                              reviewed_terms=f"One monthly lesson unit covers {covered} group lessons.")
    version = ctx.db.trainer_billing_agreements.find_one({"id": agreement})["versions"][0]
    assert version["status"] == "accepted" and version["group_lesson_quarters"] == quarters
    assert version["accepted_source_hash"] == version["source_hash"]
    return agreement, _join_group_lessons(ctx, monkeypatch, covered + 1)


def _join_group_lessons(ctx, monkeypatch, number):
    from core import lesson_openings

    monkeypatch.setenv("TRAINING_FEATURES", ON + ",group_lessons")
    monkeypatch.setattr(lesson_openings, "_now", lambda: datetime(2026, 3, 1, 12, tzinfo=timezone.utc))
    student = _student(ctx)
    ctx.db.student_profiles.update_one({"id": student}, {"$set": {"linked_user_id": ctx.payer}})
    opening = ok(ctx.call("POST", "/lesson-openings", {
        "request_id": ctx.key + "-opening", "weekday": 0, "start": "10:00", "duration_min": 45,
        "valid_from": "2026-03-01", "notice_hours": 0, "horizon_days": 40, "group": True,
        "capacity": 2, "eligible": [{"rider_id": ctx.rider, "starts_on": None}],
    }))
    lessons = []
    for index in range(number):
        day = date(2026, 3, 2) + timedelta(weeks=index)
        joined = ok(ctx.call("POST", "/my-lessons/group-lessons/join", {
            "opening_id": opening["id"], "date": day.isoformat(), "rider_id": ctx.rider,
            "request_id": f"{ctx.key}-join-{index}",
        }, role="rider"))
        lessons.append(joined["lesson_id"])
    return lessons


@pytest.mark.parametrize(("features", "offered"), [
    (ON + ",group_lessons", True), (ON, False), ("lessons,group_lessons", False), ("allowance_counting,group_lessons", False),
])
def test_the_trainer_form_offers_a_group_rate_only_while_it_can_be_counted(ctx, monkeypatch, features, offered):
    """FF-14-R002: the workspace says whether a group lesson rate can be set; it is a switch, never anyone's terms."""
    monkeypatch.setenv("TRAINING_FEATURES", features)
    assert ok(ctx.call("GET", "/billing/trainer-bindings"))["group_lesson_rates"] is offered
    assert ok(ctx.call("GET", "/billing/trainer-bindings", role="rider"))["group_lesson_rates"] is offered


@pytest.mark.parametrize(("original", "changes", "expected"), [
    pytest.param(2, {}, 2, id="price-only-half"),
    pytest.param(1, {}, 1, id="price-only-quarter"),
    pytest.param(2, {"group_lesson_quarters": 1}, 1, id="explicit-quarter"),
    pytest.param(2, {"group_lesson_quarters": None}, None, id="remove-group-only"),
    pytest.param(None, {}, None, id="historical-no-rate"),
    pytest.param(2, {"allowance_period": "not_included", "allowance_count": 0}, None, id="no-allowance"),
])
def test_group_rate_amendment_through_payer_acceptance_and_completion(ctx, monkeypatch, original, changes, expected):
    from core import trainer_billing_authority as authority

    class ProposalDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 3, 1)

    monkeypatch.setattr(authority, "date", ProposalDate)
    terms = dict(count=1, period="monthly", allowance_unit="lesson units",
                 reviewed_terms="Synthetic monthly lesson coverage for this rider.")
    group_terms = {} if original is None else {"group_lesson_quarters": original}
    agreement = ctx.agreement(**terms, **group_terms)
    first, second = _join_group_lessons(ctx, monkeypatch, 2)
    collection = ctx.db.trainer_billing_agreements
    before = collection.find_one({"id": agreement})
    path = "/billing/trainer-bindings"
    payload = ctx.proposal(**terms, start="2026-03-09", price_cents=31000,
                           program_id=before["program_id"], agreement_id=agreement, **changes)
    receipt = ok(ctx.call("POST", path, payload))
    assert receipt["version"] == 2
    assert ok(ctx.call("POST", path, payload)) == receipt
    assert ctx.call("POST", path, {**payload, "price_cents": 32000}).status_code == 409
    visible = ok(ctx.call("GET", path, role="rider"))["agreements"]
    pending = next(v for row in visible if row["id"] == agreement for v in row["versions"] if v["version"] == 2)
    answer = {"version": 2, "accept": True, "confirmed": True}
    accepted = ok(ctx.call("POST", f"{path}/agreements/{agreement}/respond", answer, role="rider"))
    assert accepted["status"] == "accepted"
    ok(ctx.complete(first))
    ok(ctx.complete(second))
    v1, v2 = collection.find_one({"id": agreement})["versions"]
    assert v1 == before["versions"][0]
    assert v2["effective_from"] == "2026-03-09" and v2["price_cents"] == 31000
    assert v2["accepted_source_hash"] == v2["source_hash"]
    assert ok(ctx.call("POST", path, payload)) == receipt
    assert (v2.get("group_lesson_quarters"), state(ctx, second)) == (expected, "used" if expected else None)
    assert pending["status"] == "pending" and pending.get("group_lesson_quarters") == expected
    effective = {k: v for k, v in payload.items() if k not in {"request_id", "issuer_review_confirmed"}}
    effective["pricing_disclosure"] = v2["pricing_disclosure"]
    effective.pop("group_lesson_quarters", None)
    if expected is not None:
        effective["group_lesson_quarters"] = expected
    encoded = json.dumps(effective, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(encoded).hexdigest() == pending["source_hash"] == v2["accepted_source_hash"]
    if expected is None:
        assert "group_lesson_quarters" not in v2 and not ctx.uses(lesson_id=second)
    else:
        use = one_use(ctx, second)
        assert (use["agreement_id"], use["version"], use["unit_quarters"]) == (agreement, 2, expected)
    if original:
        use = one_use(ctx, first)
        assert (use["version"], use["unit_quarters"]) == (1, original)
    else:
        assert not ctx.uses(lesson_id=first)

    if original and expected is None and payload["allowance_count"]:
        private = ctx.lesson("2026-04-06T10:00:00-05:00")
        ok(ctx.complete(private))
        use = one_use(ctx, private)
        assert (use["agreement_id"], use["version"], use["unit_quarters"]) == (agreement, 2, 4)
    if original and payload["allowance_count"] and changes.get("group_lesson_quarters") is None:
        alternate = dict(payload)
        if "group_lesson_quarters" in alternate:
            del alternate["group_lesson_quarters"]
        else:
            alternate["group_lesson_quarters"] = None
        assert ctx.call("POST", path, alternate).status_code == 409


@pytest.mark.parametrize(("quarters", "covered"), [(2, 2), (1, 4)], ids=["half", "quarter"])
def test_covered_group_lessons_spend_the_accepted_fraction(ctx, monkeypatch, quarters, covered):
    agreement, lessons = _book_group_lessons(ctx, monkeypatch, quarters)
    for index, lesson in enumerate(lessons):
        ok(ctx.complete(lesson))
        if index < covered:
            assert state(ctx, lesson) == "used"
            use = one_use(ctx, lesson)
            assert (use["agreement_id"], use["version"], use["unit_quarters"]) == (agreement, 1, quarters)
            if index == 0:
                private = ctx.lesson("2026-03-03T10:00:00-06:00")
                ok(ctx.complete(private))
                assert state(ctx, private) == "none_left" and not ctx.uses(lesson_id=private)
        else:
            assert state(ctx, lesson) == "none_left"
            assert not ctx.uses(lesson_id=lesson)


@pytest.mark.parametrize("quarters", [2, 1], ids=["half", "quarter"])
def test_exhausted_group_allowance_holds_an_ordinary_package(ctx, monkeypatch, quarters):
    _, lessons = _book_group_lessons(ctx, monkeypatch, quarters)
    purchase_id = ctx.package(credits=4)
    packages = ctx.db.trainer_package_purchases
    before = packages.find_one({"id": purchase_id})
    assert before["lesson_credits_remaining"] == 4 and before["lesson_credit_events"] == []
    for lesson in lessons[:-1]:
        ok(ctx.complete(lesson))
        assert one_use(ctx, lesson)["unit_quarters"] == quarters
    assert packages.find_one({"id": purchase_id}) == before

    last = lessons[-1]
    listed = next(row for row in ok(ctx.call("GET", "/lessons")) if row["id"] == last)
    result = ctx.complete(last)
    after = packages.find_one({"id": purchase_id})
    hold = "lesson_coverage_review_required"
    assert ((listed.get("completion_review") or {}).get("code"), result.status_code,
            after["lesson_credits_remaining"], len(after["lesson_credit_events"])) == (hold, 409, 4, 0)
    refused(result, hold)
    assert after == before
    assert not ctx.stored(last).get("completed") and not ctx.uses(lesson_id=last)


@pytest.mark.parametrize("quarters", [2, 1], ids=["half", "quarter"])
def test_reopening_group_lesson_restores_its_fraction_once(ctx, monkeypatch, quarters):
    agreement, lessons = _book_group_lessons(ctx, monkeypatch, quarters)
    first, replacement = lessons[0], lessons[-1]
    for lesson in lessons[:-1]:
        ok(ctx.complete(lesson))
    original = one_use(ctx, first)
    assert sum(row["unit_quarters"] for row in ctx.uses(agreement_id=agreement, state="used")) == 4

    request = {"request_id": ctx.key + "-reopen", "reason": "Correcting attendance"}
    ok(ctx.call("POST", f"/lessons/{first}/reopen", request))
    returned = ctx.uses(lesson_id=first)
    assert len(returned) == 1
    assert (returned[0]["id"], returned[0]["state"], returned[0]["unit_quarters"]) == (
        original["id"], "returned", quarters)
    assert sum(row["unit_quarters"] for row in ctx.uses(agreement_id=agreement, state="used")) == 4 - quarters
    ok(ctx.complete(replacement))
    assert one_use(ctx, replacement)["unit_quarters"] == quarters

    ok(ctx.call("POST", f"/lessons/{first}/reopen", request))
    assert ctx.uses(lesson_id=first) == returned
    ok(ctx.complete(first))
    assert state(ctx, first) == "none_left"
    assert sum(row["unit_quarters"] for row in ctx.uses(agreement_id=agreement, state="used")) == 4


def test_weekly_uses_are_counted_and_unused_units_lapse(ctx):
    """A1: a week's unused unit doesn't carry into the next week. The record names the period on the barn's clock."""
    c = ctx
    agreement_id = c.agreement(count=2, period="weekly")
    first_week = c.lesson("2026-03-02T10:00:00-06:00")  # Monday 2 March: one of two used, one lapses
    monday, tuesday, wednesday = (c.lesson(f"2026-03-{day:02d}T10:00:00-05:00") for day in (9, 10, 11))
    response = ok(c.complete(first_week))
    assert agreement_id not in str(response)  # operational users get no agreement id (as lesson_coverage_safety.review)
    assert state(c, first_week) == "used"
    for lesson in (monday, tuesday):
        ok(c.complete(lesson))
        assert state(c, lesson) == "used"
    ok(c.complete(wednesday))
    assert state(c, wednesday) == "none_left" and not c.stored(wednesday).get("allowance_use_id")
    assert c.uses(lesson_id=wednesday) == []
    use = one_use(c, monday)
    assert c.stored(monday)["allowance_use_id"] == use["id"]
    assert {k: use[k] for k in ("agreement_id", "version", "count_version", "beneficiary", "rider_id", "lesson_date", "period",
                                "period_start", "period_end", "zone", "count", "kind", "state", "used_by_user_id",
                                "returned_at", "returned_by_user_id", "return_reason")} == {
        "agreement_id": agreement_id, "version": 1, "count_version": 1, "beneficiary": {"kind": "rider", "id": c.rider},
        "rider_id": c.rider, "lesson_date": "2026-03-09", "period": "weekly", "period_start": "2026-03-09",
        "period_end": "2026-03-15", "zone": ZONE, "count": 2, "kind": "completed", "state": "used",
        "used_by_user_id": c.trainer, "returned_at": None, "returned_by_user_id": None, "return_reason": None}
    assert {u["period_start"] for u in c.uses()} == {"2026-03-02", "2026-03-09"}
    assert all(row["lesson_id"] != wednesday for row in c.uses())


@pytest.mark.parametrize("period,late,early,periods", [
    # Sunday 22 Feb 23:30 Central is Monday in UTC; Monday 23 Feb 00:30 Central starts the next week.
    ("weekly", "2026-02-23T05:30:00Z", "2026-02-23T06:30:00Z",
     [("2026-02-16", "2026-02-22"), ("2026-02-23", "2026-03-01")]),
    # Saturday 28 Feb 23:30 Central is 1 March in UTC; 1 March 00:30 Central starts the next month.
    ("monthly", "2026-03-01T05:30:00Z", "2026-03-01T06:30:00Z",
     [("2026-02-01", "2026-02-28"), ("2026-03-01", "2026-03-31")]),
])
def test_weeks_run_monday_to_sunday_and_months_by_the_calendar_on_the_barns_clock(ctx, period, late, early, periods):
    """A2 and AQ3: the lesson's start date at the barn decides its period, not the UTC date."""
    c = ctx
    c.agreement(count=1, period=period)
    before_midnight, after_midnight = c.lesson(late), c.lesson(early)
    ok(c.complete(before_midnight))
    ok(c.complete(after_midnight))
    assert state(c, before_midnight) == "used" and state(c, after_midnight) == "used"
    got = [(one_use(c, lesson)["period_start"], one_use(c, lesson)["period_end"]) for lesson in (before_midnight, after_midnight)]
    assert got == periods


def test_a_contract_term_is_one_period_and_nothing_counts_outside_it(ctx, monkeypatch):
    """A contract term is its own period. Its days are never walked one by one (a term can run for decades): the run
    of days an allowance holds is found from the versions' own change days."""
    c = ctx
    c.agreement(count=2, period="contract_term", start="2026-02-01", through="2026-04-30")
    from core import trainer_billing_authority
    looked_up = []
    original = trainer_billing_authority.version_at  # every lookup of the version on a day goes through it
    monkeypatch.setattr(trainer_billing_authority, "version_at", lambda *args: looked_up.append(args) or original(*args))
    lessons = [c.lesson(at) for at in ("2026-02-10T10:00:00-06:00", "2026-03-10T10:00:00-05:00",
                                       "2026-04-10T10:00:00-05:00", "2026-05-01T10:00:00-05:00")]
    for lesson in lessons:
        ok(c.complete(lesson))
    assert len(looked_up) <= 4 * len(lessons), len(looked_up)  # 89 days walked would be 89 lookups a lesson
    assert [state(c, lesson) for lesson in lessons] == ["used", "used", "none_left", None]
    assert {(u["period_start"], u["period_end"]) for u in c.uses()} == {("2026-02-01", "2026-04-30")}


def test_a_dated_term_cut_short_by_another_kind_is_pro_rated(ctx):
    """The lead, 22 Nov (A): "For a dated term: count x (days in force / the term's days), rounded up." Three for a
    June term, then three a month from 16 June: the term is 3 x 15/30 = 1.5, so 2, and June's month 3 x 15/30, so 2.
    The shares (2 + 2) come to more than either count alone, and each day counts once: 15 June in the term, 16 June in
    the month."""
    c = ctx
    agreement_id = c.agreement(count=3, period="contract_term", start="2026-06-01", through="2026-06-30")
    c.amend(agreement_id, "2026-06-16", allowance_period="monthly", allowance_count=3)
    term = [c.lesson(f"2026-06-{day:02d}T10:00:00-05:00") for day in (2, 3, 15)]
    assert _counts(c, term) == ["used", "used", "none_left"]
    month = [c.lesson(f"2026-06-{day:02d}T10:00:00-05:00") for day in (16, 17, 18)]
    assert _counts(c, month) == ["used", "used", "none_left"]
    assert {(u["period"], u["period_start"], u["count"]) for u in c.uses()} == {
        ("contract_term", "2026-06-01", 2), ("monthly", "2026-06-01", 2)}


def test_an_open_ended_term_cut_short_keeps_its_whole_count(ctx):
    """The lead, 22 Nov (A): "An open-ended term has no length to divide by, so it keeps its whole count." Two for a
    term from 1 June with no end, then three a month from 16 June: the term keeps 2, June's month is 3 x 15/30, so 2."""
    c = ctx
    agreement_id = c.agreement(count=2, period="contract_term", start="2026-06-01", through=None)
    c.amend(agreement_id, "2026-06-16", allowance_period="monthly", allowance_count=3)
    assert _counts(c, [c.lesson(f"2026-06-{day:02d}T10:00:00-05:00") for day in (2, 3, 15)]) == ["used", "used", "none_left"]
    assert _counts(c, [c.lesson(f"2026-06-{day:02d}T10:00:00-05:00") for day in (16, 17, 18)]) == ["used", "used", "none_left"]


def test_an_open_ended_terms_balance_ends_where_a_later_version_begins(ctx):
    """CodeRabbit on #1642: an open-ended term keeps its whole count, but its balance holds only its own days' uses: a
    use under a later version, recorded first, isn't counted against it. One for a term from 1 June with no end, then
    two a month from 16 June (2 x 15/30, so 1): the 17 June lesson uses the month's; the 2 June lesson still finds the
    term's one."""
    c = ctx
    agreement_id = c.agreement(count=1, period="contract_term", start="2026-06-01", through=None)
    c.amend(agreement_id, "2026-06-16", allowance_period="monthly", allowance_count=2)
    assert _counts(c, [c.lesson("2026-06-17T10:00:00-05:00")]) == ["used"]
    assert _counts(c, [c.lesson("2026-06-02T10:00:00-05:00")]) == ["used"]


def test_a_new_term_cuts_the_old_term_short(ctx):
    """Each dated term is its own period, so a later term version ends the old term the day before it, as a version of
    another kind does: otherwise both terms would keep their whole counts for the same days. Four for January to
    June, then a new term of two from 1 April: the old term is 4 x 90/181 = 1.99, so 2."""
    c = ctx
    agreement_id = c.agreement(count=4, period="contract_term", start="2026-01-01", through="2026-06-30")
    c.amend(agreement_id, "2026-04-01", allowance_count=2, effective_through="2026-06-30")
    assert _counts(c, [c.lesson(f"2026-02-{day:02d}T10:00:00-06:00") for day in (2, 3, 4)]) == ["used", "used", "none_left"]
    assert _counts(c, [c.lesson(f"2026-04-{day:02d}T10:00:00-05:00") for day in (2, 3, 6)]) == ["used", "used", "none_left"]


def test_a_new_term_with_a_repeated_number_still_cuts_the_old_term_short(ctx):
    """CodeRabbit on d4cc63c6: two accepted terms can share a version number when their starts differ, so a term is
    known by its start and number. As above: the old term keeps 2 of its 4 for January to March."""
    c = ctx
    agreement_id = c.agreement(count=4, period="contract_term", start="2026-01-01", through="2026-06-30")
    c.amend(agreement_id, "2026-04-01", version=1, allowance_count=2, effective_through="2026-06-30")
    assert _counts(c, [c.lesson(f"2026-02-{day:02d}T10:00:00-06:00") for day in (2, 3, 4)]) == ["used", "used", "none_left"]
    assert _counts(c, [c.lesson(f"2026-04-{day:02d}T10:00:00-05:00") for day in (2, 3, 6)]) == ["used", "used", "none_left"]


def test_the_version_that_gives_the_count_needs_its_acceptance_evidence_too(ctx):
    """CodeRabbit on d4cc63c6: a week's count comes from the version in force at its start; that version's acceptance
    is checked as the lesson day's is, so a count it can't vouch for is a review."""
    c = ctx
    agreement_id = c.agreement(count=2, period="weekly")
    c.amend(agreement_id, "2026-03-04", allowance_count=5)  # a Wednesday: the week of 2 March counts from version 1
    c.db.trainer_billing_agreements.update_one({"id": agreement_id}, {"$set": {"versions.0.accepted_source_hash": "not-it"}})
    lesson = c.lesson("2026-03-05T10:00:00-06:00")
    refused(c.complete(lesson), "lesson_coverage_review_required")
    assert c.db[USES].count_documents({}) == 0


def _counts(c, lessons):
    for lesson in lessons:
        ok(c.complete(lesson))
    return [state(c, lesson) for lesson in lessons]


def test_an_agreement_starting_on_the_periods_first_day_gets_the_full_count(ctx):
    c = ctx
    c.agreement(count=2, period="monthly", start="2026-03-01")
    assert _counts(c, [c.lesson(f"2026-03-{day:02d}T10:00:00-06:00") for day in (1, 2, 3)]) == ["used", "used", "none_left"]


def test_a_first_partial_month_is_pro_rated(ctx):
    """AQ4 "if an agreement begins mid way through the month, the partial month is pro-rated" (22 Nov 00:41:09Z). The
    lead's example: 4 a month from 16 Nov gives 4 x 15/30 = 2. December has the full 4."""
    c = ctx
    c.agreement(count=4, period="monthly", start="2025-11-16", through="2026-12-31")
    november = [c.lesson(f"2025-11-{day:02d}T10:00:00-06:00") for day in (16, 17, 18)]
    assert _counts(c, november) == ["used", "used", "none_left"]
    assert one_use(c, november[0])["count"] == 2
    december = [c.lesson(f"2025-12-{day:02d}T10:00:00-06:00") for day in (1, 2, 3, 4, 5)]
    assert _counts(c, december) == ["used", "used", "used", "used", "none_left"]
    assert one_use(c, december[0])["count"] == 4


def test_a_first_partial_week_is_pro_rated_by_day_and_rounded_up(ctx):
    """AQ4a, by day and always rounded up: three a week from Friday 6 March is 3 x 3/7 = 1.3, so 2. The next week has 3."""
    c = ctx
    c.agreement(count=3, period="weekly", start="2026-03-06")
    first_week = [c.lesson(f"2026-03-{day:02d}T10:00:00-06:00") for day in (6, 7)] + [c.lesson("2026-03-08T10:00:00-05:00")]
    assert _counts(c, first_week) == ["used", "used", "none_left"]
    next_week = [c.lesson(f"2026-03-{day:02d}T10:00:00-05:00") for day in (9, 10, 11, 12)]
    assert _counts(c, next_week) == ["used", "used", "used", "none_left"]


def test_an_agreement_starting_on_the_periods_last_day_gets_that_days_share(ctx):
    """Seven a week from Sunday 8 March: 1 of 7 days, so one lesson that Sunday."""
    c = ctx
    c.agreement(count=7, period="weekly", start="2026-03-08")
    assert _counts(c, [c.lesson("2026-03-08T09:00:00-05:00"), c.lesson("2026-03-08T15:00:00-05:00")]) == ["used", "none_left"]


def test_a_tiny_share_still_rounds_up_to_one(ctx):
    """One a month from 30 April, the last day of a 30-day month: 1 x 1/30 rounds up to 1, not 0."""
    c = ctx
    c.agreement(count=1, period="monthly", start="2026-04-30")
    assert _counts(c, [c.lesson("2026-04-30T09:00:00-05:00"), c.lesson("2026-04-30T15:00:00-05:00")]) == ["used", "none_left"]


def test_an_agreement_ending_mid_month_is_pro_rated_for_its_last_month(ctx):
    """AQ4b "AQ4b yes, worked out the same way" (22 Nov 02:38:16Z): four a month through 15 March is 4 x 15/31 = 1.9,
    so 2 in March; February has the full 4."""
    c = ctx
    c.agreement(count=4, period="monthly", start="2026-01-01", through="2026-03-15")
    february = [c.lesson(f"2026-02-{day:02d}T10:00:00-06:00") for day in (2, 3, 4, 5, 6)]
    assert _counts(c, february) == ["used", "used", "used", "used", "none_left"]
    march = [c.lesson(f"2026-03-{day:02d}T10:00:00-06:00") for day in (2, 3, 4)] + [c.lesson("2026-03-16T10:00:00-05:00")]
    assert _counts(c, march) == ["used", "used", "none_left", None]
    assert one_use(c, march[0])["count"] == 2


def test_an_agreement_starting_and_ending_in_one_month_is_pro_rated_once(ctx):
    """Eight a month from 10 to 19 April: 10 of 30 days, 8 x 10/30 = 2.7, so 3."""
    c = ctx
    c.agreement(count=8, period="monthly", start="2026-04-10", through="2026-04-19")
    lessons = [c.lesson(f"2026-04-{day:02d}T10:00:00-05:00") for day in (10, 11, 12, 13)]
    assert _counts(c, lessons) == ["used", "used", "used", "none_left"]


def test_a_weekly_agreement_ending_mid_week_is_pro_rated_for_its_last_week(ctx):
    """Three a week through Tuesday 3 March: Monday and Tuesday are 2 of 7 days, 3 x 2/7 = 0.9, so 1."""
    c = ctx
    c.agreement(count=3, period="weekly", start="2026-01-01", through="2026-03-03")
    assert _counts(c, [c.lesson(f"2026-03-{day:02d}T10:00:00-06:00") for day in (2, 3)]) == ["used", "none_left"]


def test_a_period_counts_from_the_version_in_force_at_its_start(ctx):
    """The lead, 21 Nov: version 2 (one a week) comes into force on Wednesday 4 March, inside a week version 1 (two a
    week) began. That week keeps version 1's count; each lesson is recorded against the version on its own date."""
    c = ctx
    agreement_id = c.agreement(count=2, period="weekly")
    c.amend(agreement_id, "2026-03-04", allowance_count=1)
    monday, thursday, friday = (c.lesson(f"2026-03-{day:02d}T10:00:00-06:00") for day in (2, 5, 6))
    next_monday, next_tuesday = (c.lesson(f"2026-03-{day:02d}T10:00:00-05:00") for day in (9, 10))
    for lesson in (monday, thursday, friday, next_monday, next_tuesday):
        ok(c.complete(lesson))
    assert [state(c, lesson) for lesson in (monday, thursday, friday)] == ["used", "used", "none_left"]
    assert [state(c, lesson) for lesson in (next_monday, next_tuesday)] == ["used", "none_left"]
    assert (one_use(c, monday)["version"], one_use(c, monday)["count_version"], one_use(c, monday)["count"]) == (1, 1, 2)
    assert (one_use(c, thursday)["version"], one_use(c, thursday)["count_version"], one_use(c, thursday)["count"]) == (2, 1, 2)
    assert (one_use(c, next_monday)["version"], one_use(c, next_monday)["count"]) == (2, 1)


def test_a_change_of_period_kind_ends_the_old_allowance_and_starts_the_new_one(ctx):
    """The lead, 22 Nov: the old allowance ends the day before the new version and the new one starts that day, each
    pro-rated by its own days in force, by day and rounded up. Eight a month, then two a week from Wednesday 25 June
    2025: June is 8 x 24/30 = 6.4, so 7; the week of 23 June is 2 x 5/7 = 1.4, so 2; from 30 June the weeks are whole.
    Each day belongs to one version's period: Monday 23 and Tuesday 24 count in June, not in that week. The two shares
    (7 + 2) come to more than either count alone, since both round up."""
    c = ctx
    agreement_id = c.agreement(count=8, period="monthly", start="2025-01-01")
    c.amend(agreement_id, "2025-06-25", allowance_period="weekly", allowance_count=2)
    june = [c.lesson(f"2025-06-{day:02d}T10:00:00-05:00") for day in (2, 3, 4, 5, 6, 9, 10, 11)]
    assert _counts(c, june) == ["used"] * 7 + ["none_left"]
    week = [c.lesson(f"2025-06-{day:02d}T10:00:00-05:00") for day in (25, 26, 27)]
    assert _counts(c, week) == ["used", "used", "none_left"]
    before_the_change = [c.lesson(f"2025-06-{day:02d}T10:00:00-05:00") for day in (23, 24)]
    assert _counts(c, before_the_change) == ["none_left", "none_left"]  # June's 7 are used
    whole_week = [c.lesson(at) for at in ("2025-06-30T10:00:00-05:00", "2025-07-01T10:00:00-05:00", "2025-07-02T10:00:00-05:00")]
    assert _counts(c, whole_week) == ["used", "used", "none_left"]
    assert {(u["period"], u["period_start"], u["period_end"], u["count"], u["version"], u["count_version"]) for u in c.uses()} == {
        ("monthly", "2025-06-01", "2025-06-30", 7, 1, 1), ("weekly", "2025-06-23", "2025-06-29", 2, 2, 2),
        ("weekly", "2025-06-30", "2025-07-06", 2, 2, 2)}
    assert len(c.uses(state="used")) == 7 + 2 + 2


def test_a_kind_that_resumes_inside_a_period_starts_a_new_allowance(ctx):
    """CodeRabbit on #1642, per the lead's ruling: seven a week, then four a month from Wednesday 4 March, then fourteen
    a week from Friday 6 March. Monday and Tuesday are their own allowance (7 x 2/7 = 2); Friday to Sunday a new one
    (14 x 3/7 = 6), its uses counted apart from Monday's."""
    c = ctx
    agreement_id = c.agreement(count=7, period="weekly")
    c.amend(agreement_id, "2026-03-04", allowance_period="monthly", allowance_count=4)
    c.amend(agreement_id, "2026-03-06", allowance_period="weekly", allowance_count=14)
    monday = [c.lesson(f"2026-03-02T{hour:02d}:00:00-06:00") for hour in (9, 11, 13)]
    assert _counts(c, monday) == ["used", "used", "none_left"]
    later = [c.lesson(f"2026-03-0{day}T{hour:02d}:00:00-0{5 if day == 8 else 6}:00") for day in (6, 7, 8) for hour in (9, 13)]
    later.append(c.lesson("2026-03-08T17:00:00-05:00"))
    assert _counts(c, later) == ["used"] * 6 + ["none_left"]
    assert {(u["segment_start"], u["count"], u["version"]) for u in c.uses()} == {("2026-03-02", 2, 1), ("2026-03-06", 6, 3)}


def test_a_use_counts_against_the_allowance_its_lessons_day_now_falls_in(ctx):
    """CodeRabbit on #1642: two a week, a Friday lesson used one, and then a version of one a month from that Friday is
    accepted. Each lesson is judged by the version in force on its own date (the lead, 21 Nov), so that Friday use now
    belongs to March's monthly allowance (1 x 26/31, rounded up, so 1): a second Friday lesson finds none left. Monday
    to Thursday stay the week's (2 x 4/7, so 2), and the Friday use isn't counted there."""
    c = ctx
    agreement_id = c.agreement(count=2, period="weekly")
    friday = c.lesson("2026-03-06T09:00:00-06:00")
    assert _counts(c, [friday]) == ["used"]
    assert one_use(c, friday)["period"] == "weekly"
    c.amend(agreement_id, "2026-03-06", allowance_period="monthly", allowance_count=1)
    assert _counts(c, [c.lesson("2026-03-06T15:00:00-06:00")]) == ["none_left"]
    assert _counts(c, [c.lesson(f"2026-03-0{day}T10:00:00-06:00") for day in (2, 3, 4)]) == ["used", "used", "none_left"]


def test_a_version_ending_on_the_last_date_there_is_still_counts(ctx):
    """CodeRabbit on #1642: an accepted version may end on 31 December 9999, and the day after it doesn't exist."""
    c = ctx
    c.agreement(count=1, period="weekly", start="2026-01-01", through="9999-12-31")
    lessons = [c.lesson("2026-03-02T10:00:00-06:00"), c.lesson("2026-03-03T10:00:00-06:00")]
    assert _counts(c, lessons) == ["used", "none_left"]


def test_an_allowance_added_where_none_was_starts_on_its_day(ctx):
    """None included, then two a week from Wednesday 4 March: Wednesday to Sunday is 5 of 7 days, 2 x 5/7 rounds up to 2.
    Monday's lesson, under the version with none, uses nothing."""
    c = ctx
    agreement_id = c.agreement(count=0, period="not_included")
    c.amend(agreement_id, "2026-03-04", allowance_period="weekly", allowance_count=2)
    monday = c.lesson("2026-03-02T10:00:00-06:00")
    assert _counts(c, [monday]) == [None]
    assert _counts(c, [c.lesson(f"2026-03-{day:02d}T10:00:00-06:00") for day in (5, 6, 7)]) == ["used", "used", "none_left"]


def test_an_allowance_ended_by_a_version_with_none_ends_the_day_before(ctx):
    """Three a week, then none included from Thursday 5 March: Monday to Wednesday is 3 of 7 days, 3 x 3/7 rounds up
    to 2; Thursday's lesson uses nothing."""
    c = ctx
    agreement_id = c.agreement(count=3, period="weekly")
    c.amend(agreement_id, "2026-03-05", allowance_period="not_included", allowance_count=0)
    lessons = [c.lesson(f"2026-03-{day:02d}T10:00:00-06:00") for day in (2, 3, 4, 5)]
    assert _counts(c, lessons) == ["used", "used", "none_left", None]


def test_reopen_after_the_switch_is_turned_off_still_returns_the_unit(ctx, monkeypatch):
    c = ctx
    c.agreement(count=1, period="weekly")
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    ok(c.complete(lesson))
    used_id = c.stored(lesson)["allowance_use_id"]
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    ok(c.call("POST", f"/lessons/{lesson}/reopen", {}))
    assert c.db[USES].find_one({"id": used_id})["state"] == "returned"
    assert (c.stored(lesson).get("allowance_use_id"), c.stored(lesson).get("allowance_state")) == (None, None)


def test_reopen_returns_the_unit_and_the_record_keeps_the_returned_use(ctx):
    c = ctx
    c.agreement(count=1, period="weekly")
    first, second = c.lesson("2026-03-02T10:00:00-06:00"), c.lesson("2026-03-03T10:00:00-06:00")
    ok(c.complete(first))
    ok(c.complete(second))
    assert (state(c, first), state(c, second)) == ("used", "none_left")
    used_id = c.stored(first)["allowance_use_id"]
    ok(c.call("POST", f"/lessons/{first}/reopen", {"reason": "Marked on the wrong lesson"}))
    returned = c.db[USES].find_one({"id": used_id}, {"_id": 0})
    assert (returned["state"], returned["return_reason"], returned["returned_by_user_id"]) == ("returned", "reopened", c.trainer)
    assert returned["returned_at"]
    row = c.stored(first)
    assert (row.get("allowance_use_id"), row.get("allowance_state")) == (None, None)
    ok(c.call("POST", f"/lessons/{second}/reopen", {}))
    assert c.stored(second).get("allowance_state") is None
    ok(c.complete(second))  # the returned unit is there again
    assert state(c, second) == "used"
    ok(c.complete(first))
    assert state(c, first) == "none_left"
    assert [u["state"] for u in c.uses(lesson_id=first)] == ["returned"]  # never deleted
    assert len(c.uses(state="used")) == 1


def test_a_unit_left_covers_the_lesson_before_a_package_credit(ctx):
    """GP5b's first step: the agreement's unit is used first; with none left, the package credit is used as before."""
    c = ctx
    c.agreement(count=1, period="weekly")
    purchase = c.package(credits=4)
    first, second, later = (c.lesson(f"2026-03-{day:02d}T10:00:00-06:00") for day in (2, 3, 4))
    listed = {row["id"]: row for row in ok(c.call("GET", "/lessons"))}
    assert "completion_review" not in listed[first]  # the list no longer shows today's refusal
    ok(c.complete(first))
    package = c.db.trainer_package_purchases.find_one({"id": purchase})
    assert package["lesson_credits_remaining"] == 4 and package["lesson_credit_events"] == []
    assert state(c, first) == "used" and not c.stored(first).get("package_credit_purchase_id")
    ok(c.complete(second))
    package = c.db.trainer_package_purchases.find_one({"id": purchase})
    assert package["lesson_credits_remaining"] == 3 and len(package["lesson_credit_events"]) == 1
    assert state(c, second) == "none_left" and c.stored(second)["package_credit_purchase_id"] == purchase
    ok(c.call("POST", f"/lessons/{first}/reopen", {}))
    assert c.db.trainer_package_purchases.find_one({"id": purchase})["lesson_credits_remaining"] == 3
    ok(c.complete(later))
    assert state(c, later) == "used"
    assert c.db.trainer_package_purchases.find_one({"id": purchase})["lesson_credits_remaining"] == 3


def _horse(c):
    horse = c.key + "-horse"
    c.db.horses.insert_one({"id": horse, "barn_id": c.barn, "name": "Synthetic horse", "status": "active"})
    c.agreement(count=2, period="weekly", beneficiary={"kind": "horse", "id": horse})
    return horse


@pytest.mark.parametrize("with_package", [True, False])
def test_switch_on_a_horse_agreement_is_out_of_a_lessons_coverage(ctx, with_package):
    """AQ7 "Lessons refer to rider and training sessions refer to horse only training"; the lead, 22 Nov: with the
    switch on, a horse agreement neither counts nor refuses a rider's lesson on that horse."""
    c = ctx
    horse = _horse(c)
    purchase = c.package() if with_package else None
    lesson = c.lesson("2026-03-02T10:00:00-06:00", horse_id=horse)
    listed = {row["id"]: row for row in ok(c.call("GET", "/lessons"))}
    assert "completion_review" not in listed[lesson]
    ok(c.complete(lesson))
    row = c.stored(lesson)
    assert not {"allowance_use_id", "allowance_state"} & set(row)
    if with_package:  # the package credit is used as for a lesson with no agreement
        assert row["package_credit_purchase_id"] == purchase
        assert c.db.trainer_package_purchases.find_one({"id": purchase})["lesson_credits_remaining"] == 3
    assert c.db[USES].count_documents({}) == 0


def test_switch_on_a_rider_agreement_still_counts_beside_a_horse_agreement(ctx):
    c = ctx
    horse = _horse(c)
    c.agreement(count=1, period="weekly")
    purchase = c.package(credits=4)
    first, second = (c.lesson(f"2026-03-{day:02d}T10:00:00-06:00", horse_id=horse) for day in (2, 3))
    ok(c.complete(first))
    ok(c.complete(second))
    assert (state(c, first), state(c, second)) == ("used", "none_left")
    assert one_use(c, first)["beneficiary"] == {"kind": "rider", "id": c.rider}
    assert c.db.trainer_package_purchases.find_one({"id": purchase})["lesson_credits_remaining"] == 3


def test_switch_on_a_horse_agreement_is_out_of_a_group_lessons_coverage_too(ctx):
    """The horse ruling is for every lesson: a group lesson on that horse completes on its package credit. (A rider
    agreement still leaves a group lesson as today: test_a_group_lesson_stays_as_today_in_round_one.)"""
    c = ctx
    horse = _horse(c)
    purchase = c.package()
    lesson = c.lesson("2026-03-02T10:00:00-06:00", horse_id=horse)
    c.db.lessons.update_one({"id": lesson}, {"$set": {"group_opening_id": c.key + "-opening", "group_date": "2026-03-02"}})
    ok(c.complete(lesson))
    assert c.stored(lesson)["package_credit_purchase_id"] == purchase and c.db[USES].count_documents({}) == 0


@pytest.mark.parametrize("features", ["lessons", "allowance_counting"])
def test_switch_off_a_horse_agreement_still_refuses(ctx, monkeypatch, features):
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", features)
    horse = _horse(c)
    purchase = c.package()
    before = c.db.trainer_package_purchases.find_one({"id": purchase})
    lesson = c.lesson("2026-03-02T10:00:00-06:00", horse_id=horse)
    listed = {row["id"]: row for row in ok(c.call("GET", "/lessons"))}
    assert listed[lesson]["completion_review"]["code"] == "lesson_coverage_review_required"
    from core import lesson_coverage_safety as coverage
    assert refused(c.complete(lesson), "lesson_coverage_review_required")["message"] == coverage.MESSAGE
    assert c.db.trainer_package_purchases.find_one({"id": purchase}) == before
    assert not c.stored(lesson).get("completed") and c.db[USES].count_documents({}) == 0


def _student(c):
    student = c.key + "-student"
    c.db.student_profiles.insert_one({"id": student, "barn_id": c.barn, "full_name": "Synthetic adult student",
                                      "minor_status": "adult", "status": "active"})
    c.db.riders.update_one({"id": c.rider}, {"$set": {"student_profile_id": student}})
    return student


def test_a_student_agreement_counts(ctx):
    c = ctx
    student = _student(c)
    c.agreement(count=1, period="weekly", beneficiary={"kind": "student", "id": student})
    first, second = c.lesson("2026-03-02T10:00:00-06:00"), c.lesson("2026-03-03T10:00:00-06:00")
    ok(c.complete(first))
    ok(c.complete(second))
    assert (state(c, first), state(c, second)) == ("used", "none_left")
    assert one_use(c, first)["beneficiary"] == {"kind": "student", "id": student}


def test_two_counting_agreements_for_one_lesson_need_review(ctx):
    c = ctx
    student = _student(c)
    c.agreement(count=1, period="weekly")
    c.agreement(count=1, period="weekly", beneficiary={"kind": "student", "id": student})
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    listed = {row["id"]: row for row in ok(c.call("GET", "/lessons"))}
    assert listed[lesson]["completion_review"]["code"] == "lesson_coverage_review_required"
    detail = refused(c.complete(lesson), "lesson_coverage_review_required")
    assert set(detail) == {"code", "message", "effect"} and detail["effect"] == "not_recorded"
    assert not c.stored(lesson).get("completed") and c.db[USES].count_documents({}) == 0


@pytest.mark.parametrize("with_package", [True, False])
def test_a_group_lesson_stays_as_today_in_round_one(ctx, with_package):
    """AQ6's default: a group lesson uses the trainer's fraction only where the version says it covers group lessons.
    No version says so yet, and the fraction is round 2, so a group lesson is decided as today."""
    c = ctx
    c.agreement(count=2, period="weekly")
    if with_package:
        c.package()
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    c.db.lessons.update_one({"id": lesson}, {"$set": {"group_opening_id": c.key + "-opening", "group_date": "2026-03-02"}})
    if with_package:
        refused(c.complete(lesson), "lesson_coverage_review_required")
    else:
        ok(c.complete(lesson))
        assert not {"allowance_use_id", "allowance_state"} & set(c.stored(lesson))
    assert c.db[USES].count_documents({}) == 0


@pytest.mark.parametrize("field", ["id", "kind"])
def test_a_beneficiary_id_that_is_not_text_needs_review(ctx, monkeypatch, field):
    """A stored id or kind that isn't a string (a legacy row) is a review, not an error: completion is refused, and a
    family's late cancel is recorded and marked for review."""
    from core import lesson_allowance
    c = ctx
    agreement_id = c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    value = [c.rider] if field == "id" else ["rider"]
    c.db.trainer_billing_agreements.update_one({"id": agreement_id}, {"$set": {f"versions.0.beneficiary.{field}": value}})
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    assert refused(c.complete(lesson), "lesson_coverage_review_required")["message"] == lesson_allowance.REVIEW_MESSAGE
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    late = c.lesson(_soon(2))
    assert ok(_family_cancel(c, late))["late"] is True
    assert state(c, late) == "review_required" and c.db[USES].count_documents({}) == 0


@pytest.mark.parametrize("shape", ["agreement status", "agreement id", "rider student", "rider id", "empty rider id"])
def test_a_malformed_row_is_a_review_on_completion_and_on_the_list(ctx, shape):
    """The independent review of bde0ecdf: an agreement status that isn't a string, a counted agreement with no id, or a
    rider's student id that isn't a string (legacy rows) is a review, not a 500 for the lesson or the trainer's list."""
    from core import lesson_allowance
    c = ctx
    agreement_id = c.agreement(count=2, period="weekly")
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    if shape == "agreement status":
        c.db.trainer_billing_agreements.update_one({"id": agreement_id}, {"$set": {"status": ["active"]}})
    elif shape == "agreement id":
        c.db.trainer_billing_agreements.update_one({"id": agreement_id}, {"$unset": {"id": ""}})
    elif shape == "rider student":
        c.db.riders.update_one({"id": c.rider}, {"$set": {"student_profile_id": [c.key + "-student"]}})
    elif shape == "rider id":  # a list id still matches the lesson's rider id in MongoDB
        c.db.riders.update_one({"id": c.rider}, {"$set": {"id": [c.rider]}})
    else:  # CodeRabbit on 32fa2d15: an empty id on both sides still matches, so it's a review too
        c.db.riders.update_one({"id": c.rider}, {"$set": {"id": ""}})
        c.db.lessons.update_one({"id": lesson}, {"$set": {"rider_id": ""}})
    listed = {row["id"]: row for row in ok(c.call("GET", "/lessons"))}
    # On the list, today's safety check refuses a rider with no id first; completion decides the allowance before it.
    expected = "lesson_safety_status_unavailable" if shape == "empty rider id" else "lesson_coverage_review_required"
    assert listed[lesson]["completion_review"]["code"] == expected
    assert refused(c.complete(lesson), "lesson_coverage_review_required")["message"] == lesson_allowance.REVIEW_MESSAGE
    assert not c.stored(lesson).get("completed") and c.db[USES].count_documents({}) == 0


def test_a_unit_left_covers_the_lesson_even_when_its_package_would_need_review(ctx, monkeypatch):
    """CodeRabbit on #1642: the package checks are for a package credit the lesson will use. With a unit left, the
    package isn't used, so neither its hold nor the writers' declaration refuses the lesson; with none left, they do."""
    c = ctx
    c.agreement(count=1, period="weekly")
    purchase = c.package(credits=4)
    c.db.trainer_package_purchases.update_one({"id": purchase}, {"$set": {"lesson_credit_events": [{"unreadable": True}]}})
    before = c.db.trainer_package_purchases.find_one({"id": purchase})
    monkeypatch.delenv("LESSON_COVERAGE_WRITERS_READY")
    first, second = c.lesson("2026-03-02T10:00:00-06:00"), c.lesson("2026-03-03T10:00:00-06:00")
    listed = {row["id"]: row for row in ok(c.call("GET", "/lessons"))}
    assert "completion_review" not in listed[first]
    ok(c.complete(first))
    assert state(c, first) == "used" and c.db.trainer_package_purchases.find_one({"id": purchase}) == before
    refused(c.complete(second), "lesson_coverage_protocol_unavailable")
    monkeypatch.setenv("LESSON_COVERAGE_WRITERS_READY", "true")
    refused(c.complete(second), "lesson_package_review_required")
    assert c.db.trainer_package_purchases.find_one({"id": purchase}) == before


def test_no_request_path_sets_up_the_allowance_indexes(ctx, monkeypatch):
    """CodeRabbit on #1642: the indexes are made at startup, never on a request, so with index setup failing a counted
    completion, its replay, a group lesson and an early and a late cancel all go through. The unique index is there
    before any use is written, made by the start with the switch on (ctx); the gate itself is the next test's."""
    from core import lesson_allowance

    def boom(*args, **kwargs):
        raise AssertionError("index setup on a request path")
    for name in ("ensure", "ensure_indexes"):
        monkeypatch.setattr(lesson_allowance, name, boom, raising=False)
    c = ctx
    assert "one_open_use_per_lesson" in c.db[USES].index_information()
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    lesson, early, late = c.lesson("2026-03-02T10:00:00-06:00"), c.lesson(_soon(72)), c.lesson(_soon(2))
    request = {"request_id": "complete-" + uuid4().hex}
    ok(c.call("POST", f"/lessons/{lesson}/complete", request))
    ok(c.call("POST", f"/lessons/{lesson}/complete", request))  # the replay answers as the lesson stands
    assert state(c, lesson) == "used" and len(c.uses(lesson_id=lesson)) == 1
    group = c.lesson("2026-03-03T10:00:00-06:00")
    c.db.lessons.update_one({"id": group}, {"$set": {"group_opening_id": c.key + "-opening", "group_date": "2026-03-03"}})
    ok(c.complete(group))
    assert ok(_family_cancel(c, early))["late"] is False
    assert ok(_family_cancel(c, late))["late"] is True and state(c, late) == "used"


def test_a_completion_that_fails_after_allocating_leaves_no_use(ctx, monkeypatch):
    """The use is written in the completion's own transaction: a later failure in it takes the use with it."""
    from fastapi import HTTPException
    from motor.motor_asyncio import AsyncIOMotorCollection
    c = ctx
    c.agreement(count=1, period="weekly")
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    original = AsyncIOMotorCollection.insert_one

    inserted, allocated_first = [], []

    async def fail_event(self, document, *args, **kwargs):
        if self.name == "lesson_training_events" and kwargs.get("session") is not None:
            # CodeRabbit on 9babfc8d: the use was written, in this very transaction, before the failure.
            allocated_first.append(any(name == USES and session is kwargs["session"] for name, session in inserted))
            raise HTTPException(409, "Synthetic failure after the allocation")
        result = await original(self, document, *args, **kwargs)
        inserted.append((self.name, kwargs.get("session")))
        return result
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", fail_event)
    failed = c.complete(lesson)
    assert failed.status_code == 409 and failed.json()["detail"] == "Synthetic failure after the allocation", failed.text
    assert allocated_first == [True]
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", original)
    assert c.db[USES].count_documents({}) == 0
    assert not c.stored(lesson).get("completed") and "allowance_state" not in c.stored(lesson)
    ok(c.complete(lesson))
    assert state(c, lesson) == "used"


def _count_fence_tries(monkeypatch):
    """Each attempt on the trainer's coverage fence inside a transaction (core.lesson_coverage_safety.transaction), so
    a race test can show the rival reached the fence while the first transaction held it, not merely that it started
    (CodeRabbit's note on #1642)."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    original = AsyncIOMotorCollection.update_one
    tries, watch = [], {}

    async def counting(self, query, change, *args, **kwargs):
        if self.name == "lesson_coverage_revisions" and "$inc" in change and kwargs.get("session") is not None:
            tries.append(time.monotonic())
            if "after" in watch and len(tries) > watch["after"]:
                watch["reached"].set()  # an attempt after the first transaction's own: the rival's
        return await original(self, query, change, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", counting)
    return tries, watch


async def _rival_reaches_the_fence(watch, tries, rival, tasks):
    """Start the rival, kept in ``tasks`` at once so _join_rival can stop it whatever happens next (CodeRabbit on
    #1642), and wait (at most 15 s) for its first attempt on the fence this transaction holds."""
    watch.update(after=len(tries), reached=asyncio.Event(), loop=asyncio.get_running_loop())
    task = watch["loop"].create_task(rival())
    tasks.append(task)
    try:
        await asyncio.wait_for(watch["reached"].wait(), timeout=15)
    except asyncio.TimeoutError:
        pass
    return task, watch["reached"].is_set()


def _join_rival(tasks, watch):
    """If a failure left the rival running, cancel it and wait for it, on the app's own loop (the test thread isn't
    that loop's), so it can't write after its test ends (CodeRabbit on #1642)."""
    if not tasks or tasks[0].done():
        return

    async def stop(task):
        task.cancel()
        try:
            await task
        except BaseException:  # noqa: BLE001 - its cancellation, or the failure it ended on
            pass
    asyncio.run_coroutine_threadsafe(stop(tasks[0]), watch["loop"]).result(timeout=30)


def test_two_completions_racing_for_the_last_unit_use_it_once(ctx, monkeypatch):
    """A rival completion starts while the first holds its transaction open, after the first has counted. The trainer's
    coverage fence makes the rival wait and count again, so the last unit is used once."""
    c = ctx
    c.agreement(count=1, period="weekly")
    first, rival = c.lesson("2026-03-02T10:00:00-06:00"), c.lesson("2026-03-03T10:00:00-06:00")
    _race_for_last_use(c, monkeypatch, first, rival)
    assert len(c.uses(state="used")) == 1


@pytest.mark.parametrize("quarters", [2, 1], ids=["half", "quarter"])
def test_competing_group_completions_spend_last_fraction_once(ctx, monkeypatch, quarters):
    agreement, lessons = _book_group_lessons(ctx, monkeypatch, quarters)
    for lesson in lessons[:-2]:
        ok(ctx.complete(lesson))
    def used_quarters():
        return sum(row["unit_quarters"] for row in ctx.uses(agreement_id=agreement, state="used"))

    assert used_quarters() == 4 - quarters
    first, rival = lessons[-2:]
    _race_for_last_use(ctx, monkeypatch, first, rival)
    assert one_use(ctx, first)["unit_quarters"] == quarters
    assert not ctx.uses(lesson_id=rival)
    assert used_quarters() == 4


def _race_for_last_use(c, monkeypatch, first, rival):
    import httpx
    import server
    from core import lesson_allowance
    original = lesson_allowance.open_uses
    results, tasks, started, held = [], [], [], []
    fence_tries, watch = _count_fence_tries(monkeypatch)

    async def rival_completion():
        started.append(True)
        transport = httpx.ASGITransport(app=server.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.post(f"/api/lessons/{rival}/complete", json={}, headers=c.headers["trainer"])
            results.append((response.status_code, response.text))

    async def counted_then_rival(*args, **kwargs):
        count = await original(*args, **kwargs)
        if not tasks:
            task, reached = await _rival_reaches_the_fence(watch, fence_tries, rival_completion, tasks)
            # The rival tried the fence while this transaction held it, and couldn't finish before this one commits.
            held.append((reached, not results))
        return count
    monkeypatch.setattr(lesson_allowance, "open_uses", counted_then_rival)
    try:
        ok(c.complete(first))
        assert held == [(True, True)]
        deadline = time.monotonic() + 60
        while not results and time.monotonic() < deadline:
            time.sleep(0.1)
        assert results and results[0][0] == 200, results
        assert (state(c, first), state(c, rival)) == ("used", "none_left")
    finally:
        _join_rival(tasks, watch)


def test_one_open_use_per_lesson_is_enforced_by_the_store(ctx):
    from pymongo.errors import DuplicateKeyError
    c = ctx
    c.agreement(count=2, period="weekly")
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    ok(c.complete(lesson))
    use = one_use(c, lesson)
    with pytest.raises(DuplicateKeyError):
        c.db[USES].insert_one({**use, "id": use["id"] + "-copy", "_id": use["id"] + "-copy"})


# ---------------- late cancels (AQ2, EX5) ----------------

def _soon(hours):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def _family_cancel(c, lesson):
    return c.call("POST", f"/my-lessons/{lesson}/cancel", {"request_id": "cancel-" + uuid4().hex}, role="rider")


@pytest.mark.parametrize("quarters", [2, 1], ids=["half", "quarter"])
def test_a_covered_group_late_cancel_uses_the_accepted_fraction(ctx, monkeypatch, quarters):
    from core import lesson_openings

    agreement, lessons = _book_group_lessons(ctx, monkeypatch, quarters)
    late, early = lessons[:2]
    package = ctx.package()
    packages = ctx.db.trainer_package_purchases
    package_before = packages.find_one({"id": package})
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON + ",group_lessons")
    monkeypatch.setattr(lesson_openings, "_now", lambda: datetime(2026, 3, 2, 14, tzinfo=timezone.utc))

    assert ok(_family_cancel(ctx, early))["late"] is False
    assert not ctx.uses(lesson_id=early)

    path = f"/my-lessons/{late}/cancel"
    request = {"request_id": f"{ctx.key}-group-late-cancel"}
    assert ok(ctx.call("POST", path, request, role="rider"))["late"] is True
    assert state(ctx, late) == "used"
    use = one_use(ctx, late)
    assert (use["agreement_id"], use["version"], use["kind"], use["unit_quarters"]) == (
        agreement, 1, "late_cancel", quarters)
    assert ok(ctx.call("POST", path, request, role="rider"))["late"] is True
    assert ctx.uses(lesson_id=late) == [use]

    return_path = f"/lessons/{late}/allowance-return"
    return_request = {"request_id": f"{ctx.key}-group-late-return"}
    assert ok(ctx.call("POST", return_path, return_request))["allowance_state"] == "returned"
    returned, = ctx.uses(lesson_id=late)
    assert (returned["id"], returned["state"], returned["unit_quarters"]) == (use["id"], "returned", quarters)
    assert ok(ctx.call("POST", return_path, return_request))["allowance_state"] == "returned"
    assert ctx.uses(lesson_id=late) == [returned]
    assert packages.find_one({"id": package}) == package_before


def test_family_balance_and_trainer_trace_follow_a_returned_group_allowance_use(ctx, monkeypatch):
    from core import lesson_openings, own_lessons

    current = datetime(2026, 3, 2, 1, tzinfo=timezone.utc)

    class WorkspaceDate(date):
        @classmethod
        def today(cls):
            return current.date()

    class WorkspaceDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return current.replace(tzinfo=None)
            return current.astimezone(tz)

    monkeypatch.setattr(own_lessons, "date", WorkspaceDate)
    monkeypatch.setattr(own_lessons, "datetime", WorkspaceDateTime)
    agreement = ctx.agreement(
        count=2, period="monthly", allowance_unit="lesson units", group_lesson_quarters=2,
        reviewed_terms="Two monthly lesson units, with half a unit used per covered group lesson.",
    )
    lesson, = _join_group_lessons(ctx, monkeypatch, 1)
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON + ",group_lessons")
    monkeypatch.setattr(lesson_openings, "_now", lambda: current)

    def family_period():
        workspace = ok(ctx.call("GET", "/my-lessons", role="rider"))
        allowance, = [row for row in workspace["allowances"]
                      if row["rider_id"] == ctx.rider and row["kind"] == "contract_allowance"]
        period = allowance.get("current_period")
        if period is None:
            return None
        fields = ("start", "end", "zone", "total_quarters", "used_quarters", "remaining_quarters")
        return {field: period[field] for field in fields}

    def trainer_uses():
        lessons = ok(ctx.call("GET", "/lessons"))
        row, = [row for row in lessons if row["id"] == lesson]
        uses = row.get("allowance_uses")
        if uses is None:
            return None
        fields = ("id", "lesson_id", "agreement_id", "version", "kind", "unit_quarters", "state")
        return [{field: use[field] for field in fields} for use in uses]

    periods = [family_period()]
    current = datetime(2026, 3, 2, 14, tzinfo=timezone.utc)
    path = f"/my-lessons/{lesson}/cancel"
    cancel = {"request_id": f"{ctx.key}-readback-cancel"}
    assert ok(ctx.call("POST", path, cancel, role="rider"))["late"] is True
    use = one_use(ctx, lesson)
    assert (use["agreement_id"], use["version"], use["unit_quarters"]) == (agreement, 1, 2)
    periods.append(family_period())
    used = trainer_uses()

    assert ok(ctx.call("POST", path, cancel, role="rider"))["late"] is True
    periods.append(family_period())
    used_after_retry = trainer_uses()
    assert ctx.uses(lesson_id=lesson) == [use]

    return_path = f"/lessons/{lesson}/allowance-return"
    command = {"request_id": f"{ctx.key}-readback-return"}
    assert ok(ctx.call("POST", return_path, command))["allowance_state"] == "returned"
    assert ok(ctx.call("POST", return_path, command))["allowance_state"] == "returned"
    returned_use, = ctx.uses(lesson_id=lesson)
    assert (returned_use["id"], returned_use["state"]) == (use["id"], "returned")
    current = datetime(2026, 4, 1, 1, tzinfo=timezone.utc)  # Still March on the barn clock.
    periods.append(family_period())
    returned = trainer_uses()

    expected_periods = [
        {"start": "2026-03-01", "end": "2026-03-31", "zone": ZONE,
         "total_quarters": 8, "used_quarters": used_quarters, "remaining_quarters": 8 - used_quarters}
        for used_quarters in (0, 2, 2, 0)
    ]
    trace = {"id": use["id"], "lesson_id": lesson, "agreement_id": agreement,
             "version": 1, "kind": "late_cancel", "unit_quarters": 2}
    assert (periods, used, used_after_retry, returned) == (
        expected_periods, [{**trace, "state": "used"}], [{**trace, "state": "used"}],
        [{**trace, "state": "returned"}],
    )


@pytest.mark.parametrize("changed_field", ["substitute_rider_id", "substitute_trainer_id"])
def test_trainer_allowance_trace_follows_current_assignment(ctx, changed_field):
    agreement = ctx.agreement(count=2, period="monthly")
    lesson = ctx.lesson("2026-03-02T10:00:00-06:00")
    ok(ctx.complete(lesson))

    def listed(role):
        return next(row for row in ok(ctx.call("GET", "/lessons", role=role)) if row["id"] == lesson)

    use, = listed("trainer")["allowance_uses"]
    assert use["agreement_id"] == agreement
    assert "allowance_uses" not in listed("rider")
    ctx.db.lessons.update_one({"id": lesson}, {"$set": {changed_field: ctx.key + "-other"}})
    assert not listed("trainer").get("allowance_uses")


@pytest.mark.parametrize("field", ["substitute_rider_id", "substitute_trainer_id"])
def test_trainer_history_rechecks_assignment_after_listing(ctx, monkeypatch, field):
    from core import lesson_coverage_safety as coverage

    ctx.agreement()
    lesson = ctx.lesson("2026-03-02T10:00:00-06:00")
    ok(ctx.complete(lesson))
    original = coverage.status

    async def reassign_during_status(db, user, row):
        status = await original(db, user, row)
        if row["id"] == lesson:
            await db.lessons.update_one({"id": lesson}, {"$set": {field: ctx.key + "-replacement"}})
        return status

    monkeypatch.setattr(coverage, "status", reassign_during_status)
    row, = [r for r in ok(ctx.call("GET", "/lessons")) if r["id"] == lesson]
    assert not row.get("allowance_uses")


def test_family_balance_withholds_period_when_barn_profile_read_fails(ctx, monkeypatch):
    from pymongo.errors import AutoReconnect
    from core import own_lessons, tenancy

    class BoundaryClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 4, 1, 4, 30, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(own_lessons, "datetime", BoundaryClock)
    ctx.agreement(count=2, period="monthly", through="2099-12-31")

    def allowance():
        workspace = ok(ctx.call("GET", "/my-lessons", role="rider"))
        row, = [r for r in workspace["allowances"] if r["kind"] == "contract_allowance"]
        return row

    assert allowance()["current_period"]["end"] == "2026-03-31"
    ctx.db.barns.update_one({"id": ctx.barn}, {"$unset": {"timezone": ""}})
    assert allowance()["current_period"]["end"] == "2026-04-30"
    ctx.db.barns.update_one({"id": ctx.barn}, {"$set": {"timezone": ZONE}})

    async def unavailable(*args, **kwargs):
        raise AutoReconnect("Synthetic profile read failure")

    monkeypatch.setattr(tenancy, "find_barn_doc", unavailable)
    assert "current_period" not in allowance()


@pytest.mark.parametrize("after_winner", ["authorized", "withdrawn", "different_rider"])
def test_group_late_cancel_replay_checks_current_family_authority(ctx, monkeypatch, after_winner):
    from core import lesson_client_cancel, lesson_openings

    _, lessons = _book_group_lessons(ctx, monkeypatch, 2)
    lesson = lessons[0]
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON + ",group_lessons")
    monkeypatch.setattr(lesson_openings, "_now", lambda: datetime(2026, 3, 2, 14, tzinfo=timezone.utc))
    original = lesson_client_cancel._counted_cancel
    committed = []

    async def interleaved_winner(db, user, row, op, request, *, group=False):
        assert group is True
        await original(db, user, row, op, request, group=group)
        committed.extend(await db[USES].find({"lesson_id": lesson}, {"_id": 0}).to_list(length=2))
        if after_winner == "withdrawn":
            rider = await db.riders.find_one({"id": ctx.rider})
            await db.riders.update_one({"id": ctx.rider}, {"$unset": {"account_user_id": ""}})
            await db.student_profiles.update_one({"id": rider["student_profile_id"]}, {"$unset": {"linked_user_id": ""}})
        elif after_winner == "different_rider":
            await db.lessons.update_one({"id": lesson}, {"$set": {"rider_id": ctx.key + "-different-rider"}})
        return await original(db, user, row, op, request, group=group)

    monkeypatch.setattr(lesson_client_cancel, "_counted_cancel", interleaved_winner)
    response = _family_cancel(ctx, lesson)
    if after_winner == "authorized":
        assert ok(response)["late"] is True
    elif after_winner == "withdrawn":
        assert response.status_code == 404, response.text
    else:
        refused(response, "lesson_changed")
    use, = committed
    assert (use["kind"], use["unit_quarters"]) == ("late_cancel", 2)
    assert ctx.uses(lesson_id=lesson) == committed


def test_reassignment_during_vacancy_reconciliation_refuses_cancel_receipt_and_retry(ctx, monkeypatch):
    from core import lesson_group_vacancies, lesson_openings

    agreement, lessons = _book_group_lessons(ctx, monkeypatch, 2)
    lesson = lessons[0]
    other = ctx.key + "-unrelated-rider"
    ctx.db.riders.insert_one({"barn_id": ctx.barn, "id": other, "full_name": "Other synthetic rider",
                              "status": "active", "minor_status": "adult"})
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON + ",group_lessons")
    monkeypatch.setattr(lesson_openings, "_now", lambda: datetime(2026, 3, 2, 14, tzinfo=timezone.utc))
    reconcile = lesson_group_vacancies.reconcile_safely

    async def reconcile_and_reassign(database, row, operations_router):
        await reconcile(database, row, operations_router)
        result = await database.lessons.update_one(
            {"id": lesson, "barn_id": ctx.barn, "rider_id": ctx.rider, "status": "cancelled"},
            {"$set": {"rider_id": other}},
        )
        assert result.modified_count == 1

    monkeypatch.setattr(lesson_group_vacancies, "reconcile_safely", reconcile_and_reassign)
    path = f"/my-lessons/{lesson}/cancel"
    request = {"request_id": ctx.key + "-reassigned-cancel"}
    event = {"barn_id": ctx.barn, "record_id": lesson, "event_type": "lesson.cancelled"}
    for _ in range(2):
        response = ctx.call("POST", path, request, role="rider")
        assert response.status_code == 404
        assert response.json() == {"detail": "Rider not found"}
        saved = ctx.stored(lesson)
        assert (saved["rider_id"], saved["status"], saved["cancelled_by_user_id"]) == (other, "cancelled", ctx.payer)
        history, = saved["actuals_history"]
        assert (history["request_id"], history["attendance"]) == (request["request_id"], "late_cancel")
        assert ctx.db.lesson_training_events.count_documents(event) == 1
        use, = ctx.uses(lesson_id=lesson)
        assert (use["id"], use["rider_id"], use["agreement_id"], use["version"], use["state"], use["unit_quarters"]) == (
            saved["allowance_use_id"], ctx.rider, agreement, 1, "used", 2,
        )


def test_a_group_late_cancel_uses_neither_private_allowance_nor_ordinary_package(ctx, monkeypatch):
    from core import lesson_openings

    agreement = ctx.agreement(count=1, period="monthly")
    lesson, = _join_group_lessons(ctx, monkeypatch, 1)
    package = ctx.package()
    packages = ctx.db.trainer_package_purchases
    package_before = packages.find_one({"id": package})
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON + ",group_lessons")
    monkeypatch.setattr(lesson_openings, "_now", lambda: datetime(2026, 3, 2, 14, tzinfo=timezone.utc))

    assert ok(_family_cancel(ctx, lesson))["late"] is True
    assert state(ctx, lesson) is None
    assert not ctx.uses(lesson_id=lesson)
    assert packages.find_one({"id": package}) == package_before
    private = ctx.lesson("2026-03-03T10:00:00-06:00")
    ok(ctx.complete(private))
    use = one_use(ctx, private)
    assert (use["agreement_id"], use["unit_quarters"]) == (agreement, 4)
    assert packages.find_one({"id": package}) == package_before


def test_a_late_cancel_uses_a_unit_and_the_trainer_can_return_it(ctx, monkeypatch):
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=1, period="contract_term", start="2026-01-01", through="2099-12-31")
    trainer_cancelled, early, late, later_late = (c.lesson(_soon(hours)) for hours in (2, 72, 3, 4))
    ok(c.call("POST", f"/lessons/{trainer_cancelled}/cancel", {"reason": "Trainer unwell"}))
    assert ok(_family_cancel(c, early))["late"] is False
    assert c.db[USES].count_documents({}) == 0  # a trainer's cancel and an ordinary cancel use nothing
    assert state(c, trainer_cancelled) is None and state(c, early) is None
    view = ok(_family_cancel(c, late))
    assert view["late"] is True and "allowance_state" not in view and "allowance_use_id" not in view
    use = one_use(c, late)
    assert (use["kind"], use["used_by_user_id"], state(c, late)) == ("late_cancel", c.payer, "used")
    assert ok(_family_cancel(c, later_late))["late"] is True
    assert state(c, later_late) == "none_left"
    request = {"request_id": "return-" + uuid4().hex, "reason": "Family emergency"}
    returned = ok(c.call("POST", f"/lessons/{late}/allowance-return", request))
    assert returned["allowance_state"] == "returned" and returned.get("allowance_use_id") is None
    row = c.db[USES].find_one({"id": use["id"]}, {"_id": 0})
    assert (row["state"], row["return_reason"], row["returned_by_user_id"], row["return_note"]) == (
        "returned", "trainer_returned", c.trainer, "Family emergency")
    replay = ok(c.call("POST", f"/lessons/{late}/allowance-return", request))
    assert replay["allowance_state"] == "returned"
    assert c.db[USES].find_one({"id": use["id"]}, {"_id": 0}) == row
    refused(c.call("POST", f"/lessons/{late}/allowance-return", {**request, "reason": "Something else"}), "request_id_reused")
    refused(c.call("POST", f"/lessons/{late}/allowance-return", {"request_id": "return-" + uuid4().hex}),
            "lesson_allowance_not_returnable")
    past = c.lesson("2026-03-02T10:00:00-06:00")
    ok(c.complete(past))
    assert state(c, past) == "used"  # the returned unit is there again


def test_only_a_late_cancels_use_is_returned_by_the_trainer(ctx, monkeypatch):
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=3, period="contract_term", start="2026-01-01", through="2099-12-31")
    completed, booked, late = c.lesson("2026-03-02T10:00:00-06:00"), c.lesson(_soon(48)), c.lesson(_soon(2))
    ok(c.complete(completed))
    body = lambda: {"request_id": "return-" + uuid4().hex}  # noqa: E731
    refused(c.call("POST", f"/lessons/{completed}/allowance-return", body()), "lesson_allowance_not_returnable")
    refused(c.call("POST", f"/lessons/{booked}/allowance-return", body()), "lesson_allowance_not_returnable")
    assert one_use(c, completed)["state"] == "used"
    ok(_family_cancel(c, late))
    assert c.call("POST", f"/lessons/{late}/allowance-return", body(), role="rider").status_code == 403
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,lesson_notices,client_cancel")
    assert c.call("POST", f"/lessons/{booked}/allowance-return", body()).status_code == 404  # off: as if no route
    use_id = one_use(c, late)["id"]
    ok(c.call("POST", f"/lessons/{late}/allowance-return", body()))  # a use written while on can still be returned
    assert c.db[USES].find_one({"id": use_id})["state"] == "returned"


def test_an_early_family_cancel_keeps_todays_path_with_the_switch_on(ctx, monkeypatch):
    """CodeRabbit on #1642: a cancel that isn't late uses no allowance, so it keeps today's ordinary path, outside the
    coverage transaction and its audit write."""
    from core import lesson_coverage_safety

    async def no_transaction(*args, **kwargs):
        raise AssertionError("an early cancel took the coverage transaction")
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    early = c.lesson(_soon(72))
    monkeypatch.setattr(lesson_coverage_safety, "transaction", no_transaction)
    assert ok(_family_cancel(c, early))["late"] is False
    assert state(c, early) is None and c.db[USES].count_documents({}) == 0


def test_a_cancel_that_turns_late_before_its_write_takes_the_fenced_path(ctx, monkeypatch):
    """Early when asked, late at the write: the ordinary path writes nothing and hands the cancel to the fenced path,
    which counts it as a late cancel."""
    from core import lesson_client_cancel
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    lesson = c.lesson(_soon(72))
    answers = iter([False])
    monkeypatch.setattr(lesson_client_cancel, "is_late", lambda start, now: next(answers, True))
    assert ok(_family_cancel(c, lesson))["late"] is True
    assert state(c, lesson) == "used" and one_use(c, lesson)["kind"] == "late_cancel"


@pytest.mark.parametrize("features", ["lessons", "allowance_counting"])
def test_switch_off_no_request_creates_the_allowance_collection(ctx, monkeypatch, features):
    """CodeRabbit on #1642: with the switch off, completion and undo neither make the allowance collection nor read or
    write it."""
    from motor.motor_asyncio import AsyncIOMotorDatabase
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", features)
    c.agreement(count=1, period="weekly")
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    made = []
    original = AsyncIOMotorDatabase.create_collection

    async def recording(self, name, *args, **kwargs):
        made.append(name)
        return await original(self, name, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorDatabase, "create_collection", recording)
    touched = []
    original_item = AsyncIOMotorDatabase.__getitem__

    def item(self, name):
        touched.append(name)
        return original_item(self, name)
    monkeypatch.setattr(AsyncIOMotorDatabase, "__getitem__", item)
    ok(c.complete(lesson))
    ok(c.call("POST", f"/lessons/{lesson}/reopen", {}))
    assert made and USES not in made
    assert touched and USES not in touched


def test_a_completion_replay_makes_no_collection_call(ctx, monkeypatch):
    """CodeRabbit on #1642: a retry of a completion already recorded writes no use, so it doesn't make the collection
    ahead either."""
    from motor.motor_asyncio import AsyncIOMotorDatabase
    c = ctx
    c.agreement(count=1, period="weekly")
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    request = {"request_id": "complete-" + uuid4().hex}
    ok(c.call("POST", f"/lessons/{lesson}/complete", request))
    made = []
    original = AsyncIOMotorDatabase.create_collection

    async def recording(self, name, *args, **kwargs):
        made.append(name)
        return await original(self, name, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorDatabase, "create_collection", recording)
    ok(c.call("POST", f"/lessons/{lesson}/complete", request))
    assert USES not in made and len(c.uses(lesson_id=lesson)) == 1


def test_a_failed_collection_check_does_not_refuse_a_counted_completion(ctx, monkeypatch):
    """With the switch on, the collection is made ahead where a use may be written, best-effort: the collection is
    already there from startup, so a failed check refuses nothing."""
    from motor.motor_asyncio import AsyncIOMotorDatabase
    from pymongo.errors import OperationFailure
    c = ctx
    c.agreement(count=1, period="weekly")
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    original = AsyncIOMotorDatabase.create_collection

    async def failing(self, name, *args, **kwargs):
        if name == USES:
            raise OperationFailure("Synthetic collection check failure", code=8000)
        return await original(self, name, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorDatabase, "create_collection", failing)
    ok(c.complete(lesson))
    assert state(c, lesson) == "used"


def test_a_family_link_revoked_after_admission_refuses_the_counted_cancel(ctx, monkeypatch):
    """CodeRabbit on #1642 (the lead's fifth point): the counted late cancel binds the family's authority inside its
    transaction, so a link revoked after the cancel was admitted refuses it, and no unit is used."""
    from core import lesson_client_cancel
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    lesson = c.lesson(_soon(2))
    original = lesson_client_cancel._family_lesson

    async def admitted_then_revoked(db, user, lesson_id):
        row = await original(db, user, lesson_id)
        await db.riders.update_one({"id": c.rider}, {"$set": {"account_user_id": c.key + "-someone-else"}})
        return row
    monkeypatch.setattr(lesson_client_cancel, "_family_lesson", admitted_then_revoked)
    response = _family_cancel(c, lesson)
    assert response.status_code == 404, response.text
    assert "joining" not in response.text and not c.stored(lesson).get("cancelled")
    assert c.db[USES].count_documents({}) == 0


def test_the_authority_fences_own_wording_never_reaches_a_cancelling_family(ctx, monkeypatch):
    """The family authority fence speaks of joining a group; a family cancelling a lesson reads the cancel's wording."""
    from core import lesson_group_bookings as groups
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    lesson = c.lesson(_soon(2))

    async def changed(*args, **kwargs):
        raise groups._changed("group_authority_changed", "The joining authority changed. Refresh and try again.")
    monkeypatch.setattr(groups, "_family_authority", changed)
    response = _family_cancel(c, lesson)
    assert response.status_code == 409 and response.json()["detail"] == {
        "code": "lesson_changed", "message": "This lesson changed. Refresh it before cancelling."}, response.text
    assert not c.stored(lesson).get("cancelled") and c.db[USES].count_documents({}) == 0


def test_a_lesson_moved_after_the_family_read_it_refuses_the_counted_cancel(ctx, monkeypatch):
    """CodeRabbit on d4cc63c6: the counted cancel holds the lesson to what the family read (the ordinary path's fence
    fields), so a move between that read and the transaction's is refused, as the ordinary path refuses it."""
    from core import lesson_client_cancel
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    lesson = c.lesson(_soon(2))
    original = lesson_client_cancel._family_lesson

    async def read_then_moved(db, user, lesson_id):
        row = await original(db, user, lesson_id)
        await db.lessons.update_one({"id": lesson_id}, {"$set": {"start_time": _soon(3)}})
        return row
    monkeypatch.setattr(lesson_client_cancel, "_family_lesson", read_then_moved)
    assert refused(_family_cancel(c, lesson), "lesson_changed")["message"] == "This lesson changed. Refresh it before cancelling."
    assert not c.stored(lesson).get("cancelled") and c.db[USES].count_documents({}) == 0


def test_a_retry_that_read_the_lesson_before_its_own_cancel_committed_is_a_replay(ctx, monkeypatch):
    """CodeRabbit on d26eda40: a retry that read the lesson before its own cancel committed finds it cancelled by that
    very request in the transaction, and is answered as that cancel, not as a lesson that changed. Another request on
    the same old read is still refused."""
    from core import lesson_client_cancel
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    lesson = c.lesson(_soon(2))
    original = lesson_client_cancel._family_lesson
    snapshot = c.stored(lesson)
    stale_admission = False

    async def old_read_on_retry(db, user, lesson_id):
        nonlocal stale_admission
        current = await original(db, user, lesson_id)
        if stale_admission:
            stale_admission = False
            return dict(snapshot)
        return current

    monkeypatch.setattr(lesson_client_cancel, "_family_lesson", old_read_on_retry)
    request = {"request_id": "cancel-" + uuid4().hex}
    assert ok(c.call("POST", f"/my-lessons/{lesson}/cancel", request, role="rider"))["late"] is True
    stale_admission = True
    assert ok(c.call("POST", f"/my-lessons/{lesson}/cancel", request, role="rider"))["late"] is True
    assert len(c.uses(lesson_id=lesson)) == 1
    stale_admission = True
    refused(c.call("POST", f"/my-lessons/{lesson}/cancel", {"request_id": "cancel-" + uuid4().hex}, role="rider"), "lesson_changed")


def test_a_lesson_that_has_started_is_refused_before_the_coverage_transaction(ctx, monkeypatch):
    """CodeRabbit on 9babfc8d: a lesson already started is refused as today (lesson_started), on the ordinary path,
    without the trainer's fence; only a future late cancel takes the fenced path."""
    from core import lesson_coverage_safety
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    lesson = c.lesson(_soon(2))
    c.db.lessons.update_one({"id": lesson}, {"$set": {"start_time": _soon(-0.05)}})  # three minutes ago

    async def no_transaction(*args, **kwargs):
        raise AssertionError("a started lesson took the coverage transaction")
    monkeypatch.setattr(lesson_coverage_safety, "transaction", no_transaction)
    refused(_family_cancel(c, lesson), "lesson_started")
    assert not c.stored(lesson).get("cancelled") and c.db[USES].count_documents({}) == 0


def test_an_unreadable_start_is_refused_before_the_coverage_transaction(ctx, monkeypatch):
    """CodeRabbit on d4cc63c6: a lesson whose start can't be read is refused as today, without the trainer's fence."""
    from core import lesson_coverage_safety
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    lesson = c.lesson(_soon(2))
    c.db.lessons.update_one({"id": lesson}, {"$set": {"start_time": "2026-12-01"}})  # a date alone is not a time

    async def no_transaction(*args, **kwargs):
        raise AssertionError("an unreadable start took the coverage transaction")
    monkeypatch.setattr(lesson_coverage_safety, "transaction", no_transaction)
    refused(_family_cancel(c, lesson), "start_unknown")
    assert not c.stored(lesson).get("cancelled")


def test_a_committed_return_is_answered_on_retry_without_the_transaction(ctx, monkeypatch):
    """CodeRabbit on d4cc63c6: a retry of a recorded return is answered from the lesson and its receipt before any
    write transaction; a different reason under the same request id is still refused."""
    from core import lesson_coverage_safety
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    lesson = c.lesson(_soon(2))
    assert ok(_family_cancel(c, lesson))["late"] is True
    request = {"request_id": "return-" + uuid4().hex, "reason": "Synthetic return"}
    assert ok(c.call("POST", f"/lessons/{lesson}/allowance-return", request))["allowance_state"] == "returned"

    async def no_transaction(*args, **kwargs):
        raise AssertionError("a recorded return's retry took the coverage transaction")
    monkeypatch.setattr(lesson_coverage_safety, "transaction", no_transaction)
    assert ok(c.call("POST", f"/lessons/{lesson}/allowance-return", request))["allowance_state"] == "returned"
    refused(c.call("POST", f"/lessons/{lesson}/allowance-return", {**request, "reason": "Something else"}), "request_id_reused")
    assert [use["state"] for use in c.uses(lesson_id=lesson)] == ["returned"]


def test_the_startup_step_makes_the_indexes_only_with_the_switch_on(ctx, monkeypatch):
    """CodeRabbit on d4cc63c6: with the switch off, startup leaves this module's collection alone, as on main, so an
    unreachable Mongo costs it no wait. The start that turns counting on makes both indexes (a change to the switch
    restarts the service). core/lifespan.py runs the step in its own try."""
    import os
    from pathlib import Path
    from core import lesson_allowance
    source = (Path(__file__).parents[1] / "core" / "lifespan.py").read_text()
    assert "            await lesson_allowance.at_startup(db)\n" in source
    name = "r002_start_" + uuid4().hex[:8]

    async def start():
        from motor.motor_asyncio import AsyncIOMotorClient
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await lesson_allowance.at_startup(motor[name])
        finally:
            motor.close()
    try:
        monkeypatch.setenv("TRAINING_FEATURES", "lessons")
        asyncio.run(start())
        assert USES not in ctx.db.client[name].list_collection_names()
        monkeypatch.setenv("TRAINING_FEATURES", ON)
        asyncio.run(start())
        assert {"one_open_use_per_lesson", "uses_by_lesson_date"} <= set(ctx.db.client[name][USES].index_information())
    finally:
        ctx.db.client.drop_database(name)


def test_a_counted_cancel_the_transaction_runs_again_is_recorded_once(ctx, monkeypatch):
    """The independent review of 055763d4: with_transaction runs the whole callback again after a transient error, so
    what an attempt gathered for after the commit is cleared at the next: one use, one audit entry. The error here
    comes once, after the cancel's callback has done its work."""
    from pymongo.errors import PyMongoError
    from core import lesson_coverage_safety
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    lesson = c.lesson(_soon(2))
    original, attempts = lesson_coverage_safety.transaction, []

    async def transient_once(db, user, trainer, callback, **kwargs):
        async def flaky(session):
            result = await callback(session)
            attempts.append(True)
            if len(attempts) == 1:
                error = PyMongoError("Synthetic transient error after the cancel's writes")
                error._add_error_label("TransientTransactionError")
                raise error
            return result
        return await original(db, user, trainer, flaky, **kwargs)
    monkeypatch.setattr(lesson_coverage_safety, "transaction", transient_once)
    assert ok(_family_cancel(c, lesson))["late"] is True
    assert len(attempts) == 2
    assert len(c.uses(lesson_id=lesson)) == 1
    assert c.db.audit_log.count_documents({"action": "lesson.cancelled_by_family", "resource_id": lesson}) == 1


def test_a_late_cancel_that_used_no_unit_survives_an_audit_failure(ctx, monkeypatch):
    """CodeRabbit on #1642: the audit entry is written after the cancel commits, fail-open, as on the ordinary path, so
    an audit failure never rolls back a cancel."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    lesson = c.lesson(_soon(2))  # no agreement: a late cancel that uses nothing
    original = AsyncIOMotorCollection.insert_one

    async def failing_audit(self, document, *args, **kwargs):
        if self.name == "audit_log":
            raise RuntimeError("Synthetic audit failure")
        return await original(self, document, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", failing_audit)
    assert ok(_family_cancel(c, lesson))["late"] is True
    assert c.stored(lesson)["cancelled"] is True and c.stored(lesson)["cancel_late"] is True


def test_a_committed_late_cancel_is_answered_on_retry_without_the_transaction(ctx, monkeypatch):
    """CodeRabbit on #1642: a retry of a committed cancel is answered from the lesson as it stands, before any write
    transaction, so a coverage failure then can't turn a done cancel into a 503."""
    from core import lesson_coverage_safety
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    lesson = c.lesson(_soon(2))
    request = {"request_id": "cancel-" + uuid4().hex}
    assert ok(c.call("POST", f"/my-lessons/{lesson}/cancel", request, role="rider"))["late"] is True

    async def no_transaction(*args, **kwargs):
        raise AssertionError("a committed cancel's retry took the coverage transaction")
    monkeypatch.setattr(lesson_coverage_safety, "transaction", no_transaction)
    assert ok(c.call("POST", f"/my-lessons/{lesson}/cancel", request, role="rider"))["late"] is True
    assert len(c.uses(lesson_id=lesson)) == 1


def test_a_fenced_cancel_rechecks_the_start_before_writing(ctx, monkeypatch):
    """CodeRabbit on #1642: if the allowance work took the fenced cancel past the lesson's start, it is refused and
    nothing from that attempt is written."""
    from core import lesson_client_cancel
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    lesson = c.lesson(_soon(2))
    real, calls = lesson_client_cancel._clock, []

    def clock():
        calls.append(True)
        return real() + (timedelta(hours=3) if len(calls) >= 3 else timedelta(0))  # the third read: after the start
    monkeypatch.setattr(lesson_client_cancel, "_clock", clock)
    assert refused(_family_cancel(c, lesson), "lesson_started")
    assert not c.stored(lesson).get("cancelled") and c.db[USES].count_documents({}) == 0


@pytest.mark.parametrize("with_package", [True, False])
def test_a_horse_agreement_without_an_id_is_still_out_of_coverage(ctx, with_package):
    """CodeRabbit on #1642: with the switch on, a horse version is out of a lesson's coverage whatever its id, so a
    missing id there isn't a review: not in the allowance (no package), nor in needs_review, which runs only when a
    package credit is used (the 063d7747 mutant run: without a package, nothing reached needs_review's skip)."""
    c = ctx
    horse = _horse(c)
    purchase = c.package(credits=4) if with_package else None
    c.db.trainer_billing_agreements.update_many({"versions.0.beneficiary.kind": "horse"}, {"$unset": {"versions.0.beneficiary.id": ""}})
    lesson = c.lesson("2026-03-02T10:00:00-06:00", horse_id=horse)
    assert "completion_review" not in {row["id"]: row for row in ok(c.call("GET", "/lessons"))}[lesson]
    ok(c.complete(lesson))
    assert not {"allowance_use_id", "allowance_state"} & set(c.stored(lesson))
    if purchase:
        assert c.db.trainer_package_purchases.find_one({"id": purchase})["lesson_credits_remaining"] == 3


def test_a_late_cancel_with_a_substitute_trainer_needs_review(ctx, monkeypatch):
    """CodeRabbit on #1642: a lesson another trainer has taken isn't the original trainer's agreement's to count, so a
    late cancel of it is marked for review and uses nothing (completion already refuses substituted parties)."""
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=2, period="contract_term", start="2026-01-01", through="2099-12-31")
    lesson = c.lesson(_soon(2))
    c.db.lessons.update_one({"id": lesson}, {"$set": {"substitute_trainer_id": c.key + "-other-trainer",
                                                      "substitution_state": "substituted"}})
    assert ok(_family_cancel(c, lesson))["late"] is True
    assert state(c, lesson) == "review_required" and c.db[USES].count_documents({}) == 0


def test_a_return_retried_after_the_switch_is_off_answers_as_it_stands(ctx, monkeypatch):
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=1, period="contract_term", start="2026-01-01", through="2099-12-31")
    late = c.lesson(_soon(2))
    ok(_family_cancel(c, late))
    request = {"request_id": "return-" + uuid4().hex, "reason": "Family emergency"}
    ok(c.call("POST", f"/lessons/{late}/allowance-return", request))
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,lesson_notices,client_cancel")
    assert ok(c.call("POST", f"/lessons/{late}/allowance-return", request))["allowance_state"] == "returned"
    refused(c.call("POST", f"/lessons/{late}/allowance-return", {"request_id": "return-" + uuid4().hex}),
            "lesson_allowance_not_returnable")


def test_a_late_cancel_racing_a_completion_for_the_last_unit_uses_it_once(ctx, monkeypatch):
    """The family's late cancel takes the trainer's coverage fence too: started while a completion holds the last
    unit open, it waits, counts again and finds none left."""
    import httpx
    import server
    from core import lesson_allowance
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON)
    c.agreement(count=1, period="contract_term", start="2026-01-01", through="2099-12-31")
    completed, cancelled = c.lesson("2026-03-02T10:00:00-06:00"), c.lesson(_soon(2))
    original = lesson_allowance.open_uses
    results, tasks, started, held = [], [], [], []
    fence_tries, watch = _count_fence_tries(monkeypatch)

    async def rival_cancel():
        started.append(True)
        transport = httpx.ASGITransport(app=server.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.post(f"/api/my-lessons/{cancelled}/cancel", json={"request_id": "race-" + uuid4().hex},
                                         headers=c.headers["rider"])
            results.append((response.status_code, response.text))

    async def counted_then_rival(*args, **kwargs):
        count = await original(*args, **kwargs)
        if not tasks:
            task, reached = await _rival_reaches_the_fence(watch, fence_tries, rival_cancel, tasks)
            held.append((reached, not results))
        return count
    monkeypatch.setattr(lesson_allowance, "open_uses", counted_then_rival)
    try:
        ok(c.complete(completed))
        assert held == [(True, True)]
        deadline = time.monotonic() + 60
        while not results and time.monotonic() < deadline:
            time.sleep(0.1)
        assert results and results[0][0] == 200, results
        assert (state(c, completed), state(c, cancelled)) == ("used", "none_left")
        assert c.stored(cancelled)["cancel_late"] is True and len(c.uses(state="used")) == 1
    finally:
        _join_rival(tasks, watch)


# ---------------- the period rules on their own (no database) ----------------

def test_period_bounds_and_the_lesson_day():
    from zoneinfo import ZoneInfo
    from core import lesson_allowance as allowance
    sunday, monday = date(2026, 2, 22), date(2026, 2, 23)
    assert allowance.period_bounds("weekly", sunday, {}) == (date(2026, 2, 16), date(2026, 2, 22))
    assert allowance.period_bounds("weekly", monday, {}) == (date(2026, 2, 23), date(2026, 3, 1))
    assert allowance.period_bounds("monthly", date(2028, 2, 29), {}) == (date(2028, 2, 1), date(2028, 2, 29))
    assert allowance.period_bounds("monthly", date(2026, 12, 31), {}) == (date(2026, 12, 1), date(2026, 12, 31))
    assert allowance.period_bounds("monthly", date(9999, 12, 15), {}) == (date(9999, 12, 1), date(9999, 12, 31))
    assert allowance.period_bounds("weekly", date(9999, 12, 31), {}) == (date(9999, 12, 27), date(9999, 12, 31))
    from zoneinfo import ZoneInfo  # the review of 055763d4: past the date range on the barn's clock is no day, not an error
    assert allowance.lesson_day("9999-12-31T23:00:00-05:00", ZoneInfo(ZONE)) is None
    assert allowance.lesson_day("0001-01-01T00:30:00+14:00", ZoneInfo(ZONE)) is None
    assert allowance.period_bounds("contract_term", monday, {"effective_from": "2026-02-01", "effective_through": None}) == (
        date(2026, 2, 1), None)
    chicago = ZoneInfo(ZONE)
    assert allowance.lesson_day("2026-02-23T05:30:00Z", chicago) == sunday
    assert allowance.lesson_day("2026-02-22T23:30:00-06:00", chicago) == sunday
    assert allowance.lesson_day("2026-02-22T23:30:00", chicago) == sunday  # a wall-clock start is the barn's
    assert allowance.lesson_day("not a time", chicago) is None and allowance.lesson_day(None, chicago) is None


def test_the_period_count_version_and_a_first_partial_period():
    from core import lesson_allowance as allowance
    v1 = {"version": 1, "status": "accepted", "effective_from": "2026-01-01", "effective_through": None,
          "allowance_period": "weekly", "allowance_count": 2}
    v2 = {"version": 2, "status": "accepted", "effective_from": "2026-03-04", "effective_through": None,
          "allowance_period": "weekly", "allowance_count": 1}
    monday, thursday, friday, sunday = date(2026, 3, 2), date(2026, 3, 5), date(2026, 3, 6), date(2026, 3, 8)
    assert allowance.segment([v1, v2], v2, monday, sunday, thursday) == (monday, sunday)  # a count change: one run
    counted, count, first, _ = allowance.period_count([v1, v2], v2, monday, sunday, thursday)
    assert (counted["version"], count, first) == (1, 2, monday)  # the count of the version at the run's start
    assert allowance.segment([v2], v2, monday, sunday, thursday) == (date(2026, 3, 4), sunday)  # began inside it
    ended = {**v1, "effective_through": "2026-03-03"}
    assert allowance.segment([ended], ended, monday, sunday, monday) == (monday, date(2026, 3, 3))
    assert allowance.segment([short := {**v2, "effective_through": "2026-03-06"}], short, monday, sunday, thursday) == (
        date(2026, 3, 4), friday)
    monthly = {**v2, "allowance_period": "monthly", "allowance_count": 4}  # a change of kind on 4 March
    assert allowance.segment([v1, monthly], v1, monday, sunday, monday) == (monday, date(2026, 3, 3))
    resumed = {**v1, "version": 3, "effective_from": "2026-03-06", "allowance_count": 14}  # weekly again from Friday
    assert allowance.segment([v1, monthly, resumed], resumed, monday, sunday, friday) == (friday, sunday)
    counted, count, first, _ = allowance.period_count([v1, monthly, resumed], resumed, monday, sunday, friday)
    assert (counted["version"], count, first) == (3, 6, friday)  # 14 x 3/7
    term = {"version": 1, "status": "accepted", "effective_from": "2026-01-01", "effective_through": "2026-06-30",
            "allowance_period": "contract_term", "allowance_count": 4}
    new_term = {**term, "version": 2, "effective_from": "2026-04-01"}  # a new term cuts the old one short
    assert allowance.segment([term, new_term], term, date(2026, 1, 1), date(2026, 6, 30), date(2026, 2, 2)) == (
        date(2026, 1, 1), date(2026, 3, 31))
    counted, count, first, _ = allowance.period_count([term, new_term], term, date(2026, 1, 1), date(2026, 6, 30), date(2026, 2, 2))
    assert (counted["version"], count) == (1, 2)  # 4 x 90/181, rounded up
    last_date = {**v1, "effective_through": "9999-12-31"}  # the day after it doesn't exist
    assert allowance.segment([last_date], last_date, monday, sunday, thursday) == (monday, sunday)
    open_term = {**term, "effective_through": None}
    assert allowance.period_count([open_term], open_term, date(2026, 1, 1), None, date(2026, 2, 2))[1] == 4  # whole
    assert allowance.proration_method(v1) == "by_day"
    def nov(n):
        return date(2026, 11, n)

    assert allowance.prorated_count(8, nov(10), nov(30), nov(1), nov(30), v1) == 6  # the lead's example: 8 a month from 10 Nov, 5.6 rounds up
    assert allowance.prorated_count(4, nov(1), nov(15), nov(1), nov(30), v1) == 2
    assert allowance.prorated_count(1, nov(1), nov(1), nov(1), nov(30), v1) == 1
    assert allowance.prorated_count(5, monday, sunday, monday, sunday, v1) == 5
    assert allowance.round_share(20, 7) == 3 and allowance.round_share(1, 30) == 1 and allowance.round_share(14, 7) == 2


@pytest.mark.parametrize(("terms", "expected"), [
    ({"proration_method": "by_week"}, 4),
    ({}, 2),
    ({"proration_method": "by_day"}, 2),
    ({"proration_method": "full"}, 8),
    ({"proration_method": "custom", "custom_count": 3}, 3),
    ({"proration_method": "custom", "custom_count": 0}, 0),
    ({"proration_method": "custom", "custom_count": 8}, 8),
], ids=["week", "legacy", "day", "full", "custom", "custom-zero", "custom-full"])
def test_accepted_part_period_terms_govern_the_first_and_last_month(ctx, terms, expected):
    agreement = ctx.agreement(count=8, period="monthly", start="2026-11-25", through="2027-01-06", **terms)
    version, = ctx.db.trainer_billing_agreements.find_one({"id": agreement})["versions"]
    assert version["status"] == "accepted" and version["source_hash"] == version["accepted_source_hash"]
    assert all(version.get(k) == v for k, v in terms.items())
    for day, quantity in [("2026-11-25", expected), ("2026-12-10", 8), ("2027-01-06", expected)]:
        lesson = ctx.lesson(day + "T10:00:00-06:00")
        ok(ctx.complete(lesson))
        if quantity:
            assert one_use(ctx, lesson)["count"] == quantity
        else:
            assert state(ctx, lesson) == "none_left" and not ctx.uses(lesson_id=lesson)


def test_invalid_custom_counts_never_create_a_proposal(ctx):
    for custom in (None, -1, 9, True, 2.5, "3"):
        body = ctx.proposal(count=8, period="monthly", proration_method="custom", custom_count=custom)
        assert ctx.call("POST", "/billing/trainer-bindings", body).status_code == 422
    body = ctx.proposal(count=8, period="monthly", proration_method="full", custom_count=3)
    assert ctx.call("POST", "/billing/trainer-bindings", body).status_code == 422
    assert ctx.db.trainer_billing_agreements.count_documents({"barn_id": ctx.barn}) == 0


def test_kind_change_uses_each_accepted_versions_own_method(ctx):
    from core import lesson_allowance
    # March 2099: a dated future amendment is reachable via the ordinary proposal route.
    first = ctx.agreement(count=8, period="monthly", start="2099-03-01", through="2099-03-31",
                          proration_method="custom", custom_count=3)
    row = ctx.db.trainer_billing_agreements.find_one({"id": first})
    ctx.agreement(count=6, period="weekly", start="2099-03-18", through="2099-03-31",
                  program_id=row["program_id"], agreement_id=first, proration_method="full")
    versions = ctx.db.trainer_billing_agreements.find_one({"id": first})["versions"]
    for day, version, quantity in [(date(2099, 3, 15), versions[0], 3), (date(2099, 3, 18), versions[1], 6)]:
        bounds = lesson_allowance.period_bounds(version["allowance_period"], day, version)
        counted, actual, _, _ = lesson_allowance.period_count(versions, version, *bounds, day)
        assert counted == version and actual == quantity


def test_by_week_rounds_once_and_caps_a_long_partial_month():
    from core import lesson_allowance as allowance
    for first, last, expected in [(25, 30, 3), (2, 30, 5)]:
        version = {"version": 1, "status": "accepted", "allowance_period": "monthly",
                   "allowance_count": 5, "proration_method": "by_week",
                   "effective_from": date(2026, 11, first).isoformat(),
                   "effective_through": date(2026, 11, last).isoformat()}
        day = date(2026, 11, first)
        bounds = allowance.period_bounds("monthly", day, version)
        assert allowance.period_count([version], version, *bounds, day)[1] == expected


def test_part_period_proposal_receipt_binds_the_terms(ctx):
    body = ctx.proposal(count=8, period="monthly")
    first = ok(ctx.call("POST", "/billing/trainer-bindings", body))
    explicit_default = {**body, "proration_method": "by_day"}
    assert ok(ctx.call("POST", "/billing/trainer-bindings", explicit_default))["agreement_id"] == first["agreement_id"]
    custom = {**body, "proration_method": "custom", "custom_count": 3}
    assert ctx.call("POST", "/billing/trainer-bindings", custom).status_code == 409
    custom["request_id"] += "-custom"
    result = ok(ctx.call("POST", "/billing/trainer-bindings", custom))
    visible = ok(ctx.call("GET", "/billing/trainer-bindings", role="rider"))["agreements"]
    pending, = next(row for row in visible if row["id"] == result["agreement_id"])["versions"]
    assert (pending["status"], pending["proration_method"], pending["custom_count"]) == ("pending", "custom", 3)
    assert ctx.call("POST", "/billing/trainer-bindings", {**custom, "custom_count": 4}).status_code == 409


def test_trainer_booking_review_changes_for_both_requests_when_allowance_runs_out(ctx, monkeypatch):
    """Necessary API distinction before a trainer can mark one lesson as a priced extra."""
    from core import lesson_allowance, lesson_booking_requests, own_lessons

    now = datetime(2026, 3, 4, 18, tzinfo=timezone.utc)

    class FamilyClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(own_lessons, "datetime", FamilyClock)
    monkeypatch.setattr(lesson_booking_requests, "_now", lambda: now)
    agreement = ctx.agreement(count=2, period="weekly")

    def remaining():
        family = ok(ctx.call("GET", "/my-lessons", role="rider"))
        row, = [row for row in family["allowances"] if row["id"] == "contract:" + agreement]
        return row["current_period"]["remaining_quarters"]

    def request(start):
        result = ok(ctx.call("POST", "/my-lessons/booking-requests", {
            "kind": "extra", "request_id": uuid4().hex, "rider_id": ctx.rider,
            "trainer_user_id": ctx.trainer, "start_time": start, "duration_min": 45,
        }, role="rider"))
        assert result["status"] == "pending"
        return result["id"]

    requests = [request("2026-03-05T10:00:00-06:00"), request("2026-03-06T10:00:00-06:00")]
    assert requests[0] != requests[1]

    def review():
        rows = ok(ctx.call("GET", "/lesson-booking-requests"))["requests"]
        found = {row["id"]: row for row in rows if row["id"] in requests}
        assert set(found) == set(requests)
        assert all(row["status"] == "pending" and row["lesson_id"] is None for row in found.values())
        return found

    def assert_preview(*, status, used, booked, remaining_quarters):
        expected = {
            "status": status, "period_start": "2026-03-02", "period_end": "2026-03-08",
            "timezone": ZONE, "total_quarters": 8, "used_quarters": used,
            "booked_quarters": booked, "remaining_quarters": remaining_quarters, "required_quarters": 4,
        }
        assert {rid: row.get("allowance_preview") for rid, row in review().items()} == {
            rid: expected for rid in requests
        }

    assert remaining() == 8
    assert_preview(status="available", used=0, booked=0, remaining_quarters=8)
    lessons = [ctx.lesson(start) for start in ("2026-03-02T10:00:00-06:00", "2026-03-03T10:00:00-06:00")]
    reads = []
    original_open_uses = lesson_allowance.open_uses
    original_period_uses = lesson_allowance.period_uses

    async def open_uses(db, user, agreement_id, first, last, session=None):
        reads.append(("count", agreement_id, first, last))
        return await original_open_uses(db, user, agreement_id, first, last, session)

    async def period_uses(db, user, agreement_id, first, last):
        reads.append(("history", agreement_id, first, last))
        return await original_period_uses(db, user, agreement_id, first, last)

    with monkeypatch.context() as scope:
        scope.setattr(lesson_allowance, "open_uses", open_uses)
        scope.setattr(lesson_allowance, "period_uses", period_uses)
        assert_preview(status="exhausted", used=0, booked=8, remaining_quarters=0)
        assert reads == [(kind, agreement, date(2026, 3, 2), date(2026, 3, 8))
                         for kind in ("count", "history")]
    assert ctx.uses(agreement_id=agreement) == []
    assert remaining() == 8

    ok(ctx.complete(lessons[0]))
    assert_preview(status="exhausted", used=4, booked=4, remaining_quarters=0)
    ok(ctx.complete(lessons[1]))
    uses = ctx.uses(agreement_id=agreement)
    assert len(uses) == 2
    assert remaining() == 0
    assert_preview(status="exhausted", used=8, booked=0, remaining_quarters=0)
    assert {u["id"]: u for u in ctx.uses(agreement_id=agreement)} == {u["id"]: u for u in uses}
    assert remaining() == 0

    next_week = request("2026-03-09T10:00:00-05:00")
    rows = ok(ctx.call("GET", "/lesson-booking-requests"))["requests"]
    following, = [row["allowance_preview"] for row in rows if row["id"] == next_week]
    assert following == {
        "status": "available", "period_start": "2026-03-09", "period_end": "2026-03-15",
        "timezone": ZONE, "total_quarters": 8, "used_quarters": 0,
        "booked_quarters": 0, "remaining_quarters": 8, "required_quarters": 4,
    }

    family = ok(ctx.call("GET", "/my-lessons/booking-requests", role="rider"))
    assert set(requests).issubset({row["id"] for row in family["requests"]})
    assert all("allowance_preview" not in row for row in family["requests"])
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    assert all("allowance_preview" not in row for row in review().values())


def test_trainer_booking_preview_keeps_two_riders_allowances_separate(ctx, monkeypatch):
    from core import lesson_booking_requests

    now = datetime(2026, 3, 4, 18, tzinfo=timezone.utc)
    monkeypatch.setattr(lesson_booking_requests, "_now", lambda: now)
    first_agreement = ctx.agreement(count=2, period="weekly")

    second_rider, second_payer = ctx.key + "-rider-b", ctx.key + "-payer-b"
    email, password = second_payer + "@example.invalid", secrets.token_urlsafe(24)
    ctx.db.users.insert_one({
        "id": second_payer, "email": email, "full_name": "Synthetic second payer",
        "role": "rider", "barn_id": ctx.barn, "minor_status": "adult",
        "email_verified": True, "account_status": "active", "role_status": "active", "status": "active",
        "password_hash": bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode(),
    })
    ctx.db.account_memberships.insert_one({
        "id": second_payer + "-membership", "user_id": second_payer, "account_type": "facility",
        "account_id": ctx.barn, "barn_id": ctx.barn, "role": "rider",
        "membership_status": "active", "role_status": "active",
    })
    ctx.db.riders.insert_one({
        "id": second_rider, "barn_id": ctx.barn, "full_name": "Synthetic second rider",
        "minor_status": "adult", "age": 30, "account_user_id": second_payer,
        "trainer_id": ctx.trainer, "status": "active",
    })
    login = ok(ctx.client.post("/api/auth/login", json={"email": email, "password": password}))
    ctx.headers["second_payer"] = {"Authorization": "Bearer " + login["token"], "X-Active-Barn": ctx.barn}
    proposal = ctx.proposal(count=3, period="weekly", beneficiary={"kind": "rider", "id": second_rider})
    proposal["payer_user_id"] = second_payer
    offer = ok(ctx.call("POST", "/billing/trainer-bindings", proposal))
    second_agreement = offer["agreement_id"]
    assert second_agreement != first_agreement
    ok(ctx.call("POST", f"/billing/trainer-bindings/agreements/{second_agreement}/respond",
                {"version": offer["version"], "accept": True, "confirmed": True}, role="second_payer"))

    completed = ctx.lesson("2026-03-02T10:00:00-06:00")
    ok(ctx.complete(completed))
    booked_first = ctx.lesson("2026-03-03T10:00:00-06:00")
    booked_second = ctx.lesson("2026-03-03T11:00:00-06:00", rider_id=second_rider)
    ledger = {use["id"]: use for use in ctx.uses()}
    assert [(use["agreement_id"], use["rider_id"], use["lesson_id"]) for use in ledger.values()] == [
        (first_agreement, ctx.rider, completed)
    ]

    def request(rider_id, role, start):
        row = ok(ctx.call("POST", "/my-lessons/booking-requests", {
            "kind": "extra", "request_id": uuid4().hex, "rider_id": rider_id,
            "trainer_user_id": ctx.trainer, "start_time": start, "duration_min": 45,
        }, role=role))
        assert row["status"] == "pending" and row["lesson_id"] is None
        return row["id"]

    # Put a row for the second rider between two rows for the first in the same list.
    first = request(ctx.rider, "rider", "2026-03-05T10:00:00-06:00")
    second = request(second_rider, "second_payer", "2026-03-05T11:00:00-06:00")
    first_again = request(ctx.rider, "rider", "2026-03-05T12:00:00-06:00")
    rows = ok(ctx.call("GET", "/lesson-booking-requests"))["requests"]
    assert [row["id"] for row in rows] == [first, second, first_again]
    common = {
        "period_start": "2026-03-02", "period_end": "2026-03-08",
        "timezone": ZONE, "required_quarters": 4,
    }
    exhausted = {**common, "status": "exhausted", "total_quarters": 8,
                 "used_quarters": 4, "booked_quarters": 4, "remaining_quarters": 0}
    available = {**common, "status": "available", "total_quarters": 12,
                 "used_quarters": 0, "booked_quarters": 4, "remaining_quarters": 8}
    assert {row["id"]: (row["rider_id"], row["allowance_preview"]) for row in rows} == {
        first: (ctx.rider, exhausted),
        second: (second_rider, available),
        first_again: (ctx.rider, exhausted),
    }
    assert {use["id"]: use for use in ctx.uses()} == ledger
    assert not ctx.stored(booked_first).get("completed")
    assert not ctx.stored(booked_second).get("completed")



def test_pending_booking_preview_and_payer_ending_review_share_committed_usage(ctx, monkeypatch):
    from core import lesson_booking_requests, trainer_ending_review

    now = datetime(2026, 3, 4, 18, tzinfo=timezone.utc)

    class EndingReviewClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setenv("TRAINING_FEATURES", "lessons,allowance_counting,agreement_changes")
    monkeypatch.setattr(lesson_booking_requests, "_now", lambda: now)
    monkeypatch.setattr(trainer_ending_review, "datetime", EndingReviewClock)
    agreement = ctx.agreement(count=2, period="contract_term", start="2026-03-01", through="2026-03-08")

    def pending(start):
        return ok(ctx.call("POST", "/my-lessons/booking-requests", {
            "kind": "extra", "request_id": uuid4().hex, "rider_id": ctx.rider,
            "trainer_user_id": ctx.trainer, "start_time": start, "duration_min": 45,
        }, role="rider"))["id"]

    last_day = pending("2026-03-08T10:00:00-05:00")
    after_end = pending("2026-03-09T10:00:00-05:00")
    completed = ctx.lesson("2026-03-02T10:00:00-06:00")
    ok(ctx.complete(completed))
    ctx.lesson("2026-03-09T11:00:00-05:00")
    uses = ctx.uses()
    assert [(use["agreement_id"], use["version"], use["lesson_id"]) for use in uses] == [
        (agreement, 1, completed)
    ]

    rows = {row["id"]: row for row in ok(ctx.call("GET", "/lesson-booking-requests"))["requests"]}
    assert rows[last_day]["allowance_preview"] == {
        "status": "available", "period_start": "2026-03-01", "period_end": "2026-03-08",
        "timezone": ZONE, "total_quarters": 8, "used_quarters": 4, "booked_quarters": 0,
        "remaining_quarters": 4, "required_quarters": 4,
    }
    assert "allowance_preview" not in rows[after_end]
    assert all(rows[key]["status"] == "pending" and rows[key]["lesson_id"] is None
               for key in (last_day, after_end))

    def agreement_for(role):
        workspace = ok(ctx.call("GET", "/billing/trainer-bindings", role=role))
        return next(row for row in workspace["agreements"] if row["id"] == agreement)

    assert agreement_for("rider")["ending_review"] == {
        "version": 1, "ends_on": "2026-03-08", "booked_after_end_count": 1,
        "remaining_allowance": {"start": "2026-03-01", "end": "2026-03-08", "remaining_quarters": 4},
    }
    assert "ending_review" not in agreement_for("trainer")
    assert ctx.uses() == uses



def test_student_booking_preview_counts_another_linked_riders_lesson(ctx, monkeypatch):
    from core import lesson_booking_requests

    now = datetime(2026, 3, 4, 18, tzinfo=timezone.utc)
    monkeypatch.setattr(lesson_booking_requests, "_now", lambda: now)
    student = _student(ctx)
    agreement = ctx.agreement(count=1, period="weekly", beneficiary={"kind": "student", "id": student})
    other = ctx.key + "-second-rider"
    ctx.db.riders.insert_one({
        "id": other, "barn_id": ctx.barn, "full_name": "Second linked rider",
        "minor_status": "adult", "age": 30, "trainer_id": ctx.trainer,
        "student_profile_id": student, "status": "active",
    })
    request = ok(ctx.call("POST", "/my-lessons/booking-requests", {
        "kind": "extra", "request_id": uuid4().hex, "rider_id": ctx.rider,
        "trainer_user_id": ctx.trainer, "start_time": "2026-03-05T10:00:00-06:00", "duration_min": 45,
    }, role="rider"))

    def preview():
        rows = ok(ctx.call("GET", "/lesson-booking-requests"))["requests"]
        row = next(item for item in rows if item["id"] == request["id"])
        assert row["status"] == "pending" and row["lesson_id"] is None
        value = row["allowance_preview"]
        assert (value["total_quarters"], value["required_quarters"]) == (4, 4)
        return value["status"], value["used_quarters"], value["booked_quarters"], value["remaining_quarters"]

    ctx.lesson("2026-03-10T10:00:00-05:00", rider_id=other)
    assert preview() == ("available", 0, 0, 4)
    booked = ctx.lesson("2026-03-03T10:00:00-06:00", rider_id=other)
    assert preview() == ("exhausted", 0, 4, 0)
    assert ctx.uses() == []
    ok(ctx.complete(booked))
    assert preview() == ("exhausted", 4, 0, 0)
    use, = ctx.uses()
    assert (use["agreement_id"], use["rider_id"], use["lesson_id"]) == (agreement, other, booked)



def test_trainer_cancellation_restores_shared_student_booking_preview_without_a_use(ctx, monkeypatch):
    from core import lesson_booking_requests

    now = datetime(2026, 3, 4, 18, tzinfo=timezone.utc)
    monkeypatch.setattr(lesson_booking_requests, "_now", lambda: now)
    student = _student(ctx)
    ctx.agreement(count=1, period="weekly", beneficiary={"kind": "student", "id": student})
    other = ctx.key + "-second-rider"
    ctx.db.riders.insert_one({
        "id": other, "barn_id": ctx.barn, "full_name": "Second linked rider",
        "minor_status": "adult", "age": 30, "trainer_id": ctx.trainer,
        "student_profile_id": student, "status": "active",
    })
    lesson = ctx.lesson("2026-03-05T09:00:00-06:00", rider_id=other)
    request = ok(ctx.call("POST", "/my-lessons/booking-requests", {
        "kind": "extra", "request_id": uuid4().hex, "rider_id": ctx.rider,
        "trainer_user_id": ctx.trainer, "start_time": "2026-03-05T10:00:00-06:00", "duration_min": 45,
    }, role="rider"))

    def preview():
        rows = ok(ctx.call("GET", "/lesson-booking-requests"))["requests"]
        row = next(item for item in rows if item["id"] == request["id"])
        assert row["status"] == "pending" and row["lesson_id"] is None
        return row["allowance_preview"]

    expected = {
        "period_start": "2026-03-02", "period_end": "2026-03-08", "timezone": ZONE,
        "total_quarters": 4, "used_quarters": 0, "required_quarters": 4,
    }
    assert preview() == {**expected, "status": "exhausted", "booked_quarters": 4, "remaining_quarters": 0}
    assert ctx.uses() == []

    ok(ctx.call("POST", f"/lessons/{lesson}/cancel", {"reason": "Synthetic trainer cancellation"}))
    assert ctx.stored(lesson)["cancelled"] is True
    assert preview() == {**expected, "status": "available", "booked_quarters": 0, "remaining_quarters": 4}
    assert ctx.uses() == []


def test_family_allowance_status_only_for_own_current_pending_request(ctx, monkeypatch):
    from core import lesson_booking_requests as requests

    monkeypatch.setenv("TRAINING_FEATURES", ON + ",lesson_extras")
    monkeypatch.setattr(requests, "_now", lambda: datetime(2026, 3, 4, 18, tzinfo=timezone.utc))
    ctx.agreement(count=1, period="weekly")
    route = "/my-lessons/booking-requests"
    row = ok(ctx.call("POST", route, {
        "kind": "extra", "request_id": uuid4().hex, "rider_id": ctx.rider,
        "trainer_user_id": ctx.trainer, "start_time": "2026-03-05T10:00:00-06:00", "duration_min": 45,
    }, role="rider"))
    key = {"id": row["id"], "barn_id": ctx.barn}
    original = ctx.db[requests.REQUESTS].find_one(key)

    def read():
        result, = [r for r in ok(ctx.call("GET", route, role="rider"))["requests"] if r["id"] == row["id"]]
        return result

    monkeypatch.setenv("TRAINING_FEATURES", ON)
    ordinary = read()
    assert "allowance_preview" not in ordinary and "allowance_status" not in ordinary
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",lesson_extras")
    assert read() == {**ordinary, "allowance_status": "available"}
    assert ctx.db[requests.REQUESTS].find_one(key) == original
    assert ctx.uses() == []

    ctx.db[requests.REQUESTS].update_one(key, {"$set": {"requested_by_user_id": "another-family-actor"}})
    assert read() == ordinary
    ctx.db[requests.REQUESTS].update_one(key, {"$set": {
        "requested_by_user_id": original["requested_by_user_id"], "status": "withdrawn", "version": 2}})
    assert read() == {**ordinary, "status": "withdrawn", "version": 2}


@pytest.mark.parametrize("selected", ["allowance", "package"])
def test_assigned_trainer_selects_current_source_before_completion(ctx, monkeypatch, selected):
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",lesson_extras")
    c.agreement(count=2)
    purchase = c.package(credits=2)
    lesson = c.lesson("2026-03-02T10:00:00-06:00")
    path = f"/lessons/{lesson}/coverage-choice"
    monkeypatch.setenv("TRAINING_FEATURES", ON)
    assert c.call("GET", path).status_code == 404
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",lesson_extras")
    choices = ok(c.call("GET", path))
    assert choices["selected"] is None
    options = {row["source"]: row["token"] for row in choices["options"]}
    assert list(options) == ["allowance", "package"]
    payload = {"revision": choices["revision"], "token": options[selected]}
    assert c.call("POST", path, payload, role="rider").status_code in (403, 404)
    ok(c.call("POST", path, payload))
    assert ok(c.call("GET", path))["selected"] == selected
    stale = {"revision": choices["revision"], "token": options["allowance" if selected == "package" else "package"]}
    assert c.call("POST", path, stale).status_code == 409
    assert ok(c.call("GET", path))["selected"] == selected
    assert not c.stored(lesson).get("completed")
    assert c.uses() == []
    packages = c.db.trainer_package_purchases
    assert packages.find_one({"id": purchase})["lesson_credits_remaining"] == 2

    command = {"request_id": "complete-" + c.key}
    for _ in range(2):
        result = ok(c.call("POST", f"/lessons/{lesson}/complete", command))
        assert result["completed"] is True
    spent = selected == "package"
    row = packages.find_one({"id": purchase})
    assert row["lesson_credits_remaining"] == 2 - int(spent)
    assert [e["lesson_id"] for e in row["lesson_credit_events"]] == ([lesson] if spent else [])
    assert len(c.uses(lesson_id=lesson)) == int(not spent)
    assert c.db.lesson_training_events.count_documents({"record_id": lesson, "event_type": "lesson.completed"}) == 1


def test_changed_package_cannot_replace_the_trainers_choice(ctx, monkeypatch):
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",lesson_extras")
    c.agreement(count=2)
    purchase = c.package(credits=1)
    lesson = c.lesson("2026-03-03T10:00:00-06:00")
    path = f"/lessons/{lesson}/coverage-choice"
    choices = ok(c.call("GET", path))
    token = next(o["token"] for o in choices["options"] if o["source"] == "package")
    ok(c.call("POST", path, {"token": token, "revision": choices["revision"]}))
    # Deplete the selected purchase and introduce another eligible purchase for this same rider.
    c.db.trainer_package_purchases.update_one({"id": purchase}, {"$set": {"status": "depleted", "lesson_credits_remaining": 0}})
    replacement = c.package(credits=2)
    assert c.complete(lesson).status_code == 409
    assert not c.stored(lesson).get("completed")
    assert c.uses() == []
    assert c.db.trainer_package_purchases.find_one({"id": replacement})["lesson_credits_remaining"] == 2
    current = ok(c.call("GET", path))
    assert current["selected"] is None
    assert ok(c.call("POST", path, {"revision": current["revision"], "token": current["options"][0]["token"]}))["selected"] == "allowance"
    ok(c.complete(lesson))
    assert one_use(c, lesson)["kind"] == "completed"


def test_next_booking_preview_follows_saved_source_through_package_completion(ctx, monkeypatch):
    from core import lesson_booking_requests as requests

    monkeypatch.setenv("TRAINING_FEATURES", ON + ",lesson_extras")
    monkeypatch.setattr(requests, "_now", lambda: datetime(2026, 3, 4, 18, tzinfo=timezone.utc))
    ctx.agreement(count=1, period="weekly")
    purchase = ctx.package(credits=2)
    lesson = ctx.lesson("2026-03-05T10:00:00-06:00")
    choice_path = f"/lessons/{lesson}/coverage-choice"
    family_path = "/my-lessons/booking-requests"
    pending = ok(ctx.call("POST", family_path, {
        "kind": "extra", "request_id": uuid4().hex, "rider_id": ctx.rider,
        "trainer_user_id": ctx.trainer, "start_time": "2026-03-06T10:00:00-06:00",
        "duration_min": 45,
    }, role="rider"))

    def choose(source):
        choices = ok(ctx.call("GET", choice_path))
        token = next(row["token"] for row in choices["options"] if row["source"] == source)
        result = ok(ctx.call("POST", choice_path, {"revision": choices["revision"], "token": token}))
        assert result["selected"] == source

    def check_preview(status, booked=None):
        def pending_row(path, role):
            rows = ok(ctx.call("GET", path, role=role))["requests"]
            row, = [row for row in rows if row["id"] == pending["id"]]
            assert row["version"] == pending["version"]
            return row

        estimate = pending_row("/lesson-booking-requests", "trainer")["allowance_preview"]
        assert estimate["status"] == status
        if booked is None:
            assert estimate == {"status": "unavailable"}
        else:
            assert (estimate["booked_quarters"], estimate["used_quarters"],
                    estimate["remaining_quarters"]) == (booked, 0, 4 - booked)
        family = pending_row(family_path, "rider")
        assert family["allowance_status"] == status and "allowance_preview" not in family

    purchases = ctx.db.trainer_package_purchases
    check_preview("exhausted", 4)
    choose("allowance")
    check_preview("exhausted", 4)
    choose("package")
    check_preview("available", 0)
    assert purchases.find_one({"id": purchase})["lesson_credit_events"] == []
    assert purchases.find_one({"id": purchase})["lesson_credits_remaining"] == 2
    assert ctx.uses() == []

    purchases.update_one({"id": purchase}, {"$set": {"status": "depleted", "lesson_credits_remaining": 0}})
    replacement = ctx.package(credits=2)
    check_preview("unavailable")
    assert ctx.complete(lesson).status_code == 409
    choose("package")
    check_preview("available", 0)
    assert purchases.find_one({"id": replacement})["lesson_credits_remaining"] == 2
    ok(ctx.complete(lesson))
    check_preview("available", 0)
    spent = purchases.find_one({"id": replacement})
    assert spent["lesson_credits_remaining"] == 1
    assert [entry["lesson_id"] for entry in spent["lesson_credit_events"]] == [lesson]
    assert purchases.find_one({"id": purchase})["lesson_credit_events"] == []
    assert ctx.uses() == []


def test_unreadable_saved_choice_is_scoped_to_its_booking_period(ctx, monkeypatch):
    from core import lesson_booking_requests as requests

    monkeypatch.setenv("TRAINING_FEATURES", ON + ",lesson_extras")
    monkeypatch.setattr(requests, "_now", lambda: datetime(2026, 3, 4, 18, tzinfo=timezone.utc))
    ctx.agreement(count=1, period="weekly")
    purchase = ctx.package(credits=2)
    lesson = ctx.lesson("2026-03-05T10:00:00-06:00")
    choice_path = f"/lessons/{lesson}/coverage-choice"
    choices = ok(ctx.call("GET", choice_path))
    credit = next(o for o in choices["options"] if o["source"] == "package")
    ok(ctx.call("POST", choice_path, {"revision": choices["revision"], "token": credit["token"]}))
    ref = ctx.stored(lesson)["coverage_choice_ref"]
    family = "/my-lessons/booking-requests"

    def extra(start):
        return ok(ctx.call("POST", family, {"kind": "extra", "request_id": uuid4().hex, "rider_id": ctx.rider,
            "trainer_user_id": ctx.trainer, "start_time": start, "duration_min": 45}, role="rider"))["id"]

    affected = extra("2026-03-06T10:00:00-06:00")
    independent = extra("2026-03-12T10:00:00-05:00")
    for malformed in ("unreadable", {"source": ["package"], "token": credit["token"]}):
        ctx.db.lesson_training_events.update_one({"id": ref}, {"$set": {"metadata": malformed}})
        staff = {r["id"]: r for r in ok(ctx.call("GET", "/lesson-booking-requests"))["requests"]}
        assert staff[affected]["allowance_preview"] == {"status": "unavailable"}
        assert staff[independent]["allowance_preview"]["status"] == "available"
        own = {r["id"]: r for r in ok(ctx.call("GET", family, role="rider"))["requests"]}
        assert own[affected]["allowance_status"] == "unavailable" and own[independent]["allowance_status"] == "available"
        assert all("allowance_preview" not in r for r in own.values())
        fresh = ok(ctx.call("GET", choice_path))
        assert fresh["selected"] is None and fresh["needs_review"]
        refused(ctx.complete(lesson), "lesson_coverage_choice_changed")
    assert not ctx.stored(lesson).get("completed")
    assert ctx.uses() == [] and ctx.db.trainer_package_purchases.find_one({"id": purchase})["lesson_credits_remaining"] == 2


@pytest.mark.parametrize("mode", ["shared", "per_rider"])
def test_named_version_usage_and_family_balance_for_two_riders(ctx, monkeypatch, mode):
    """Both riders have the same payer. The election determines whose weekly units are left."""
    from core import own_lessons
    from datetime import date

    class FamilyClock(datetime):
        @classmethod
        def now(cls, tz=None):
            instant = datetime(2026, 3, 4, 18, tzinfo=timezone.utc)
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    monkeypatch.setattr(own_lessons, "datetime", FamilyClock)
    monday = date(2026, 3, 2)
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",contract_parties")
    other = ctx.key + "-second"
    ctx.db.riders.insert_one({"id": other, "barn_id": ctx.barn, "account_user_id": ctx.payer,
                              "full_name": "Second synthetic adult", "trainer_id": ctx.trainer,
                              "status": "active", "minor_status": "adult", "age": 31})
    roster = {"kind": "named_riders", "rider_ids": [ctx.rider, other], "allowance_mode": mode}
    root = "/billing/trainer-bindings"
    created = ok(ctx.call("POST", root, ctx.proposal(count=2, start=monday.isoformat(), through=None,
                                                      beneficiary=roster)))
    identity = created["agreement_id"]
    path = root + "/agreements/" + identity
    disclosed = ok(ctx.call("GET", path + "/versions/1", role="rider"))
    assert disclosed["beneficiary"] == roster and disclosed["payer_user_id"] == ctx.payer
    ok(ctx.call("POST", path + "/respond", {"version": 1, "accept": True, "confirmed": True,
            "source_hash": disclosed["source_hash"]}, role="rider"))
    accepted = ok(ctx.call("GET", path + "/versions/1", role="rider"))
    assert accepted["accepted_source_hash"] == disclosed["source_hash"] and accepted["accepted_by"] == ctx.payer

    def check_balances(first, second):
        rows = ok(ctx.call("GET", "/my-lessons", role="rider"))["allowances"]
        named = [r for r in rows if r["id"] == "contract:" + identity]
        assert named
        if mode == "shared":
            assert {r["current_period"]["remaining_quarters"] for r in named} == {first}
        else:
            assert {r["rider_id"]: r["current_period"]["remaining_quarters"] for r in named} == {
                ctx.rider: first, other: second}

    monkeypatch.setenv("TRAINING_FEATURES", ON)
    assert all(r["id"] != "contract:" + identity for r in ok(ctx.call("GET", "/my-lessons", role="rider"))["allowances"])
    off_lesson = ctx.lesson("2026-03-02T08:00:00-06:00")
    ok(ctx.complete(off_lesson))
    assert not ctx.uses(lesson_id=off_lesson)
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",contract_parties")
    check_balances(8, 8)
    lessons = []
    for rider, hour in ((ctx.rider, 10), (other, 12)):
        lesson = ctx.lesson(f"{monday.isoformat()}T{hour}:00:00-06:00", rider_id=rider)
        command = {"request_id": "tr5-complete-" + lesson}
        for _ in range(2):
            ok(ctx.call("POST", f"/lessons/{lesson}/complete", command))
        assert ctx.db.lesson_training_events.count_documents({"event_type": "lesson.completed", "record_id": lesson}) == 1
        use = one_use(ctx, lesson)
        assert (use["agreement_id"], use["version"], use["rider_id"], use["unit_quarters"]) == (identity, 1, rider, 4)
        lessons.append(lesson)
        if len(lessons) == 1:
            check_balances(4, 8)
    check_balances(0 if mode == "shared" else 4, 4)
    assert len(ctx.uses(agreement_id=identity)) == 2

    ctx.db.riders.update_one({"barn_id": ctx.barn, "id": other}, {"$unset": {"account_user_id": ""}})
    visible = ok(ctx.call("GET", "/my-lessons", role="rider"))
    assert other not in str(visible) and lessons[1] not in str(visible)


def test_later_week_booking_preview_uses_amended_per_rider_election(ctx, monkeypatch):
    from zoneinfo import ZoneInfo

    monkeypatch.setenv("TRAINING_FEATURES", ON + ",contract_parties,lesson_extras")
    barn_zone = ZoneInfo(ZONE)
    today = datetime.now(barn_zone).date()
    start = today + timedelta(days=14 - today.weekday())  # future Monday for the amendment
    second = ctx.key + "-second"
    ctx.db.riders.insert_one({"id": second, "barn_id": ctx.barn, "account_user_id": ctx.payer,
                              "full_name": "Second synthetic adult", "trainer_id": ctx.trainer,
                              "status": "active", "minor_status": "adult", "age": 31})
    root = "/billing/trainer-bindings"
    receipt = None
    for number, mode, effective in ((1, "shared", start - timedelta(days=14)), (2, "per_rider", start)):
        roster = {"kind": "named_riders", "rider_ids": sorted([ctx.rider, second]), "allowance_mode": mode}
        terms = ctx.proposal(count=1, start=effective.isoformat(), through=None, beneficiary=roster)
        if receipt:
            terms.update({k: receipt[k] for k in ("program_id", "agreement_id")})
        receipt = ok(ctx.call("POST", root, terms))
        path = root + "/agreements/" + receipt["agreement_id"]
        version = ok(ctx.call("GET", f"{path}/versions/{number}", role="rider"))
        assert version["beneficiary"] == roster and version["payer_user_id"] == ctx.payer
        ok(ctx.call("POST", path + "/respond", {"version": number, "accept": True, "confirmed": True,
                "source_hash": version["source_hash"]}, role="rider"))

    def at(day, hour):
        return datetime.combine(day, datetime.min.time(), barn_zone).replace(hour=hour).isoformat()

    ctx.lesson(at(start, 9), rider_id=second)
    family_path = "/my-lessons/booking-requests"
    requests = {}
    for rider in (ctx.rider, second):
        row = ok(ctx.call("POST", family_path, {"kind": "extra", "request_id": uuid4().hex, "rider_id": rider,
                     "trainer_user_id": ctx.trainer, "start_time": at(start + timedelta(days=1), 10),
                     "duration_min": 45}, role="rider"))
        requests[rider] = row["id"]
    staff = {r["id"]: r for r in ok(ctx.call("GET", "/lesson-booking-requests"))["requests"]}
    family = {r["id"]: r for r in ok(ctx.call("GET", family_path, role="rider"))["requests"]}
    for rider, status, booked in ((ctx.rider, "available", 0), (second, "exhausted", 4)):
        key = requests[rider]
        assert staff[key]["allowance_preview"] == {
            "status": status, "period_start": start.isoformat(), "period_end": (start + timedelta(days=6)).isoformat(),
            "timezone": ZONE, "total_quarters": 4, "used_quarters": 0, "required_quarters": 4,
            "booked_quarters": booked, "remaining_quarters": 4 - booked}
        assert family[key]["allowance_status"] == status and "allowance_preview" not in family[key]
    assert ctx.uses() == []


def test_guardian_time_move_requires_new_package_choice_before_single_delivery(ctx, monkeypatch):
    from zoneinfo import ZoneInfo
    from core import own_lessons
    from core.auth import create_token
    from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope

    monkeypatch.setenv("TRAINING_FEATURES", ON + ",lesson_extras")
    student = ctx.key + "-student"
    ctx.db.student_profiles.insert_one({"id": student, "barn_id": ctx.barn, "minor_status": "minor_13_to_17"})
    ctx.db.riders.update_one({"id": ctx.rider}, {"$set": {
        "age": 14, "full_name": "Synthetic student", "minor_status": "minor_13_to_17",
        "student_profile_id": student}, "$unset": {"account_user_id": ""}})
    ctx.db.guardian_links.insert_one({"id": ctx.key + "-link", "barn_id": ctx.barn, "student_profile_id": student,
        "guardian_user_id": ctx.payer, "status": "active", "consent_status": "granted",
        "authority_scopes": ["LESSON_PARTICIPATION", "BILLING_PAYMENT"]})
    ctx.db.guardian_workflow_consents.insert_one({"id": ctx.key + "-v1", "barn_id": ctx.barn,
        "student_profile_id": student, "guardian_user_id": ctx.payer, "workflow": WORKFLOW_LESSON_READY,
        "scope_reference": student_workflow_scope(student, WORKFLOW_LESSON_READY),
        "policy_version": "lesson-ready-v1", "status": "granted", "version": 1})

    zone = ZoneInfo(ZONE)
    today = datetime.now(zone).date()
    day = today + timedelta(days=8 - today.weekday())  # Tuesday of the following barn week.
    original = datetime(day.year, day.month, day.day, 9, tzinfo=zone).isoformat()
    revised = datetime(day.year, day.month, day.day, 11, tzinfo=zone).isoformat()
    week = day - timedelta(days=day.weekday())
    # The family's current balance is read during the booking week; deadlines still use real time.
    class FamilyClock(datetime):
        @classmethod
        def now(cls, tz=None):
            instant = datetime.combine(day, datetime.min.time(), zone).replace(hour=12)
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    monkeypatch.setattr(own_lessons, "datetime", FamilyClock)
    agreement = ctx.agreement(count=2, start=(today - timedelta(days=7)).isoformat(),
                              through=(day + timedelta(days=14)).isoformat())
    purchase = ctx.package(credits=2)
    lesson = ctx.lesson(original)
    path = f"/lessons/{lesson}"
    choice_path = path + "/coverage-choice"
    review_path = path + "/guardian-time-review"
    move = {"start_time": revised, "duration_min": 45, "reason": "Synthetic guardian time comparison"}

    def choices():
        return ok(ctx.call("GET", choice_path))

    def select_package():
        options = choices()
        assert {item["source"] for item in options["options"]} == {"allowance", "package"}
        token = next(item["token"] for item in options["options"] if item["source"] == "package")
        assert ok(ctx.call("POST", choice_path, {"token": token, "revision": options["revision"]}))["selected"] == "package"
        return token

    requests = "/my-lessons/booking-requests"
    request = ok(ctx.call("POST", requests, {
        "kind": "extra", "request_id": uuid4().hex, "rider_id": ctx.rider, "trainer_user_id": ctx.trainer,
        "start_time": datetime.combine(day, datetime.min.time(), zone).replace(hour=14).isoformat(),
        "duration_min": 45}, role="rider"))
    assert request["status"] == "pending" and request["rider_id"] == ctx.rider

    def request_row(path, role):
        rows = ok(ctx.call("GET", path, role=role))["requests"]
        row, = [r for r in rows if r["id"] == request["id"]]
        assert row["version"] == request["version"]
        return row

    def check_estimates(status):
        staff = request_row("/lesson-booking-requests", "trainer")
        assert staff["requested_by_user_id"] == ctx.payer
        expected = {"status": status}
        if status == "available":
            expected.update(period_start=week.isoformat(), period_end=(week + timedelta(days=6)).isoformat(),
                            timezone=ZONE, total_quarters=8, used_quarters=0, required_quarters=4,
                            booked_quarters=0, remaining_quarters=8)
        assert staff["allowance_preview"] == expected
        assert request_row(requests, "rider") == {**request, "allowance_status": status}

    def committed_balance(package_remaining):
        workspace = ok(ctx.call("GET", "/my-lessons", role="rider"))
        assert [row["id"] for row in workspace["riders"]] == [ctx.rider]
        balances = {row["id"]: row for row in workspace["allowances"]}
        assert set(balances) == {"contract:" + agreement, "package:" + purchase}
        assert all(row["rider_id"] == ctx.rider for row in balances.values())
        assert balances["contract:" + agreement]["current_period"] == {
            "start": week.isoformat(), "end": (week + timedelta(days=6)).isoformat(), "zone": ZONE,
            "total_quarters": 8, "used_quarters": 0, "remaining_quarters": 8}
        assert balances["package:" + purchase]["remaining"] == package_remaining

    def family(start, decision):
        rows = ok(ctx.call("GET", "/lessons", role="rider"))
        row, = [entry for entry in rows if entry["id"] == lesson]
        assert row["rider_id"] == ctx.rider and row["start_time"] == start
        assert row["guardian_time_review"] == decision
        assert {"coverage_choice_ref", "editor_proofs", "allowance_preview"}.isdisjoint(row)

    def effects(spent):
        row = ctx.db.trainer_package_purchases.find_one({"id": purchase})
        assert row["lesson_credits_remaining"] == 2 - spent
        assert [event["lesson_id"] for event in row["lesson_credit_events"]] == [lesson] * spent
        assert not ctx.uses(lesson_id=lesson)
        assert ctx.db.lesson_training_events.count_documents({"record_id": lesson, "event_type": "lesson.completed"}) == spent

    old_token = select_package()
    check_estimates("available")
    committed_balance(2)
    assert ok(ctx.call("POST", path + "/reschedule", move))["state"] == "guardian_time_review_required"
    pending = ok(ctx.call("GET", review_path, role="rider"))
    assert pending["state"] == "pending" and pending["start_time"] == revised and pending["lesson_id"] == lesson
    family(original, pending)
    assert choices()["selected"] == "package"
    check_estimates("available")
    effects(0)
    approved = ok(ctx.call("POST", review_path, {
        "confirm": True, "version": pending["version"], "start_time": revised}, role="rider"))
    assert approved == {**pending, "state": "approved"}
    family(original, approved)
    assert choices()["selected"] == "package"
    check_estimates("available")
    effects(0)

    assert ok(ctx.call("POST", path + "/reschedule", move))["start_time"] == revised
    family(revised, approved)
    stale = choices()
    assert stale["selected"] is None and stale["needs_review"] is True
    check_estimates("unavailable")
    committed_balance(2)

    # A second current guardian sees this request for the child, without its requester-only estimate.
    other = ctx.key + "-other-guardian"
    ctx.db.users.insert_one({"id": other, "email": other + "@example.invalid", "role": "parent",
        "barn_id": ctx.barn, "status": "active", "account_status": "active", "role_status": "active",
        "email_verified": True, "minor_status": "adult"})
    ctx.db.guardian_links.insert_one({"id": other + "-link", "guardian_user_id": other, "barn_id": ctx.barn,
        "student_profile_id": student, "status": "active", "consent_status": "granted",
        "authority_scopes": ["LESSON_PARTICIPATION"]})
    ctx.headers["other"] = {"Authorization": "Bearer " + create_token(other, "parent", ctx.barn),
                            "X-Active-Barn": ctx.barn}
    assert request_row(requests, "other") == request
    refused(ctx.complete(lesson), "lesson_coverage_choice_changed")
    assert not ctx.stored(lesson).get("completed")
    effects(0)
    assert select_package() != old_token
    check_estimates("available")
    effects(0)
    command = {"request_id": "complete-" + ctx.key}
    for _ in range(2):
        assert ok(ctx.call("POST", path + "/complete", command))["completed"] is True
        effects(1)
        committed_balance(1)


def test_staff_package_choice_releases_named_rider_reservation_and_spends_once(ctx, monkeypatch):
    from core import lesson_booking_requests, own_lessons

    now = datetime(2026, 3, 4, 18, tzinfo=timezone.utc)

    class FamilyClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(own_lessons, "datetime", FamilyClock)
    monkeypatch.setattr(lesson_booking_requests, "_now", lambda: now)
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",contract_parties,lesson_extras")
    other = ctx.key + "-second"
    ctx.db.riders.insert_one({"id": other, "barn_id": ctx.barn, "account_user_id": ctx.payer,
                              "full_name": "Second synthetic adult", "trainer_id": ctx.trainer,
                              "status": "active", "minor_status": "adult", "age": 31})
    roster = {"kind": "named_riders", "rider_ids": sorted([ctx.rider, other]), "allowance_mode": "per_rider"}
    root = "/billing/trainer-bindings"
    terms = ctx.proposal(count=2, start="2026-03-02", through=None, beneficiary=roster)
    agreement = ok(ctx.call("POST", root, terms))["agreement_id"]
    path = root + "/agreements/" + agreement
    reviewed = ok(ctx.call("GET", path + "/versions/1", role="rider"))
    assert reviewed["beneficiary"] == roster and reviewed["payer_user_id"] == ctx.payer
    ok(ctx.call("POST", path + "/respond", {"version": 1, "accept": True, "confirmed": True,
            "source_hash": reviewed["source_hash"]}, role="rider"))
    purchase = ctx.package(credits=2)
    lesson = ctx.lesson("2026-03-05T10:00:00-06:00")
    draft = {"rider_id": ctx.rider, "trainer_id": ctx.trainer,
             "start_time": "2026-03-06T10:00:00-06:00", "duration_min": 45}
    pending = ok(ctx.call("POST", "/my-lessons/booking-requests", {
        "kind": "extra", "request_id": uuid4().hex, "rider_id": ctx.rider,
        "trainer_user_id": ctx.trainer, "start_time": draft["start_time"], "duration_min": 45,
    }, role="rider"))

    def check_staff_estimate(booked):
        assert ok(ctx.call("POST", "/lessons/allowance-preview", draft)) == {"allowance_preview": {"status": "available"}}
        rows = ok(ctx.call("GET", "/lesson-booking-requests"))["requests"]
        row, = [row for row in rows if row["id"] == pending["id"]]
        assert row["version"] == pending["version"]
        assert row["allowance_preview"] == {
            "period_start": "2026-03-02", "period_end": "2026-03-08", "timezone": ZONE,
            "status": "available", "total_quarters": 8, "required_quarters": 4,
            "used_quarters": 0, "booked_quarters": booked, "remaining_quarters": 8 - booked,
        }

    def check_family_balances(credits):
        rows = ok(ctx.call("GET", "/my-lessons", role="rider"))["allowances"]
        named = [row for row in rows if row["id"] == "contract:" + agreement]
        assert sorted(row["rider_id"] for row in named) == roster["rider_ids"]
        for row in named:
            period = row["current_period"]
            assert (period["start"], period["end"]) == ("2026-03-02", "2026-03-08")
            assert (period["used_quarters"], period["remaining_quarters"]) == (0, 8)
        package_row, = [row for row in rows if row["id"] == "package:" + purchase]
        assert (package_row["rider_id"], package_row["remaining"]) == (ctx.rider, credits)

    check_staff_estimate(4)
    check_family_balances(2)
    choice_path = f"/lessons/{lesson}/coverage-choice"
    offered = ok(ctx.call("GET", choice_path))
    options = {row["source"]: row["token"] for row in offered["options"]}
    assert offered["selected"] is None and set(options) == {"allowance", "package"}
    ok(ctx.call("POST", choice_path, {"revision": offered["revision"], "token": options["package"]}))
    assert ok(ctx.call("GET", choice_path))["selected"] == "package"
    assert not ctx.stored(lesson).get("completed")
    purchases = ctx.db.trainer_package_purchases
    saved = purchases.find_one({"id": purchase})
    assert (saved["lesson_credits_remaining"], saved["lesson_credit_events"]) == (2, [])
    assert not ctx.uses()
    check_staff_estimate(0)
    check_family_balances(2)

    command = {"request_id": "complete-" + ctx.key}
    for _ in range(2):
        assert ok(ctx.call("POST", f"/lessons/{lesson}/complete", command))["completed"] is True
        debited = purchases.find_one({"id": purchase})
        assert debited["lesson_credits_remaining"] == 1
        assert [event["lesson_id"] for event in debited["lesson_credit_events"]] == [lesson]
        assert ctx.db.lesson_training_events.count_documents({"record_id": lesson, "event_type": "lesson.completed"}) == 1
        assert not ctx.uses()
        check_family_balances(1)
