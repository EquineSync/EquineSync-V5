"""Synthetic #1813 regression cases for ordinary releases competing with decision recovery."""
import asyncio
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest
from motor.motor_asyncio import AsyncIOMotorClientSession
from pymongo.errors import OperationFailure

import test_safeguarding_decision_recovery as recovery
from core import in_app_notices, tenancy
from core.auth import create_token
from privileged_session_support import establish_privileged_session
from test_rider_assessments import BARN, correct, ok, rate, record
from test_safeguarding_decision_recovery import (
    DETAILS, GUARDIAN, LEAD, NOTE, REPORTER, REPORTS, appoint, close, deliveries, fh,
    file_report, lift_link, restrict_link, sweep, transaction_fault,
)

db = recovery.db
family = recovery.family
_dates_now = recovery._dates_now
SECOND = "stranger_ra"
FAMILY_GET = "/api/my-assessments/r_minor"
LIFT = "/api/student-profiles/s_minor/guardian-links/gl/restrict/lift"


def held(store, fixed):
    row = store.rider_assessment_held_notices.find_one({"assessment_id": fixed})
    assert row is not None
    return row


def held_correction(client, store):
    """Sign while a link stands, then use management's lapsed-link correction allowance."""
    signed = ok(record(client, "ordering-sign", rider="r_minor", user=REPORTER))
    restrict_link(client)
    fixed = ok(correct(client, signed, "ordering-correct", user=REPORTER,
                       reason="Synthetic rating correction", ratings=rate(3, "developing")))
    assert fixed["guardian_link_lapsed"] and fixed["version"] == 2
    assert held(store, fixed["id"])["released_at"] is None
    assert deliveries(store, fixed["id"]) == []
    return fixed["id"]


def full_case(client, store):
    case = file_report(client)["id"]
    assert store.safeguarding_reports.find_one({"id": case})["guardian_notice_exception"] is True
    return case


def check_release_evidence(store, fixed, case, *, case_count, others):
    private = list(store.audit_log.find({"resource_id": case, "action": "safeguarding.guardian_notice_released"}))
    assert len(private) == int(bool(case_count))
    if private:
        assert private[0]["metadata"] == {"outcome": "sent", "guardians": case_count}
        assert not private[0].get("actor_user_id")
        assert all(value not in str(private[0]) for value in (GUARDIAN, SECOND, REPORTER, fixed, DETAILS, NOTE))
    ordinary = list(store.audit_log.find({"resource_id": fixed, "action": "rider_assessment.guardian_notice_released"}))
    assert len(ordinary) == int(bool(others))
    if ordinary:
        assert ordinary[0]["metadata"]["guardians"] == others
        assert all(value not in str(ordinary[0]) for value in (GUARDIAN, case, DETAILS, NOTE))


@contextmanager
def paused_release(monkeypatch, fixed, recipient, operation, *, after_write=False):
    """Pause the first actual assessment inbox upsert, on the application's own loop."""
    write = in_app_notices.update_one
    reached, resume, timed_out = Event(), Event(), Event()
    uncoordinated = Event()

    async def pause():
        reached.set()
        if not await asyncio.to_thread(resume.wait, 30):
            timed_out.set()
            raise AssertionError("Competing operation did not finish at the inbox barrier")

    async def intercept(store, query, change, **kwargs):
        notice = change.get("$setOnInsert", {})
        if reached.is_set() or (notice.get("event_id"), notice.get("user_id")) != (fixed, recipient):
            return await write(store, query, change, **kwargs)
        # Stop at the writer boundary if the ordinary release has no transaction.
        # Run the scheduled contenders only when the delivery can be ordered with the decision.
        from core.student_contact_authority import Store
        session = store.session if isinstance(store, Store) else kwargs.get("session")
        if session is None or not session.in_transaction:
            uncoordinated.set()
            reached.set()
            raise RuntimeError("Synthetic release lacks its owning transaction")
        if not after_write:
            await pause()
        result = await write(store, query, change, **kwargs)
        if after_write:
            await pause()
        return result

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
        patch.setattr(in_app_notices, "update_one", intercept)
        future = pool.submit(operation)
        try:
            assert reached.wait(30), "Ordinary release did not reach the expected inbox write"
            assert not uncoordinated.is_set(), "Ordinary release reached the inbox without its owning transaction"
            yield
        finally:
            resume.set()
            future.result(timeout=30)
            assert not timed_out.is_set()


@contextmanager
def competing_transaction(monkeypatch, *, lose_reply=False):
    """Allow one real commit or observe its actual write conflict while the ordinary release is paused.

    Stop a conflicted callback before Motor retries. The test retries that route after the ordinary
    release finishes. A lost close reply leaves the independent sweep to do the committed work.
    """
    original = AsyncIOMotorClientSession.with_transaction
    outcome = []

    async def once(session, callback, **kwargs):
        async def attempt(active):
            try:
                return await callback(active)
            except OperationFailure as exc:
                if exc.code not in (24, 112) or not exc.has_error_label("TransientTransactionError"):
                    raise
                outcome.append("conflict")
                raise OperationFailure("Synthetic interruption after real write conflict") from None

        result = await original(session, attempt, **kwargs)
        outcome.append("committed")
        if lose_reply:
            raise OperationFailure("Synthetic lost close reply", 50, {"errorLabels": ["UnknownTransactionCommitResult"]})
        return result

    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorClientSession, "with_transaction", once)
        yield outcome
    assert outcome in (["conflict"], ["committed"])


def test_full_hold_orders_with_ordinary_inbox_write(client, family, monkeypatch):
    # A prior, cleared report also establishes the real student's admission fence before either contender.
    prior = full_case(client, family)
    ok(close(client, prior, "withdrawn"))
    fixed = held_correction(client, family)
    open_hold = {"about_user_id": GUARDIAN, "student_profile_id": "s_minor", "status": "open",
                 "guardian_notice_exception": True}

    with paused_release(monkeypatch, fixed, GUARDIAN, lambda: lift_link(client)):
        assert deliveries(family, fixed) == [] and held(family, fixed)["released_at"] is None
        with competing_transaction(monkeypatch) as order:
            filing = client.post(REPORTS, headers=fh(REPORTER), json={
                "about_user_id": GUARDIAN, "student_profile_id": "s_minor", "anonymous": True, "details": DETAILS,
            })
        hold_first = order == ["committed"]
        assert filing.status_code == (201 if hold_first else 503)
        assert family.safeguarding_reports.count_documents(open_hold) == int(hold_first)

    if not hold_first:
        full_case(client, family)
    assert family.safeguarding_reports.count_documents(open_hold) == 1
    for _ in range(2):
        sweep(client)
        assert deliveries(family, fixed) == ([] if hold_first else [GUARDIAN])
        row = held(family, fixed)
        if hold_first:
            assert row["released_at"] is None and row.get("outcome") is None
        else:
            assert row["released_at"] and row["outcome"] == "sent"
    check_release_evidence(family, fixed, prior, case_count=int(not hold_first), others=[])
    assert family.safeguarding_decision_effects.count_documents({}) == 0


def test_clearing_decision_orders_with_ordinary_lineage_close(client, family, monkeypatch):
    case = full_case(client, family)
    fixed = held_correction(client, family)
    lift_link(client)
    assert held(family, fixed)["released_at"] is None and deliveries(family, fixed) == []

    # Appointment is committed before its post-commit hook reaches the inbox. At this point only SECOND
    # can be told. Stop after its real upsert but before the ordinary hook can close the held lineage.
    with paused_release(monkeypatch, fixed, SECOND, lambda: appoint(client, SECOND), after_write=True):
        assert held(family, fixed)["released_at"] is None
        with competing_transaction(monkeypatch, lose_reply=True) as order:
            assert close(client, case, "withdrawn").status_code == 503
        clear_first = order == ["committed"]
        status = family.safeguarding_reports.find_one({"id": case})["status"]
        assert status == ("closed" if clear_first else "open")
    if not clear_first:
        ok(close(client, case, "withdrawn"))

    expected = [GUARDIAN, SECOND] if clear_first else [SECOND]
    for _ in range(2):
        sweep(client)
        assert deliveries(family, fixed) == expected
        row = held(family, fixed)
        assert row["released_at"] and row["outcome"] == "sent"
    recovery.check_audit(family, case, "close")
    check_release_evidence(family, fixed, case, case_count=int(clear_first), others=[SECOND])
    assert family.safeguarding_decision_effects.count_documents({}) == 0


@pytest.mark.parametrize("decision", ["file", "clear"])
def test_committed_decision_precedes_ordinary_release_transaction(client, family, monkeypatch, decision):
    from routes import student_guardians

    case = full_case(client, family) if decision == "clear" else None
    fixed = held_correction(client, family)
    if case:
        lift_link(client)  # The open case still withholds the only guardian.
    hook = student_guardians._release_held_assessment_notices
    entered, resume = Event(), Event()

    async def after_link_commit(*args, **kwargs):
        entered.set()
        assert await asyncio.to_thread(resume.wait, 30)
        return await hook(*args, **kwargs)

    monkeypatch.setattr(student_guardians, "_release_held_assessment_notices", after_link_commit)
    with ThreadPoolExecutor(max_workers=1) as pool:
        ordinary = pool.submit(appoint, client, SECOND) if case else pool.submit(lift_link, client)
        try:
            assert entered.wait(30)
            assert deliveries(family, fixed) == [] and held(family, fixed)["released_at"] is None
            if case:
                with transaction_fault(monkeypatch, "lost"):
                    assert close(client, case, "withdrawn").status_code == 503
                assert family.safeguarding_reports.find_one({"id": case})["status"] == "closed"
                assert family.safeguarding_decision_effects.count_documents({"kind": "assessments"}) == 1
            else:
                case = full_case(client, family)
            assert deliveries(family, fixed) == []
        finally:
            resume.set()
        ordinary.result(timeout=30)

    cleared = decision == "clear"
    for _ in range(2):
        assert deliveries(family, fixed) == ([GUARDIAN, SECOND] if cleared else [])
        row = held(family, fixed)
        assert bool(row["released_at"]) == cleared
        assert row.get("outcome") == ("sent" if cleared else None)
        check_release_evidence(family, fixed, case, case_count=int(cleared), others=[SECOND] if cleared else [])
        sweep(client)
    assert family.safeguarding_decision_effects.count_documents({}) == 0
    if cleared:
        recovery.check_audit(family, case, "close")
    recovery.assert_reporter_privacy(client, case)


def test_partial_case_delivery_survives_suspension_in_release_audit(client, family, monkeypatch):
    case = full_case(client, family)
    fixed = held_correction(client, family)
    lift_link(client)
    write = in_app_notices.update_one
    interrupted = []

    async def fail_second(store, query, change, **kwargs):
        notice = change.get("$setOnInsert", {})
        if (notice.get("event_id"), notice.get("user_id")) == (fixed, SECOND):
            interrupted.append(SECOND)
            raise OperationFailure("Synthetic second inbox unavailable")
        return await write(store, query, change, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(in_app_notices, "update_one", fail_second)
        appoint(client, SECOND)
        assert interrupted and deliveries(family, fixed) == []
        interrupted.clear()
        ok(close(client, case, "withdrawn"))
        assert interrupted and deliveries(family, fixed) == [GUARDIAN]
    assert held(family, fixed)["released_at"] is None
    first = family.notifications.find_one({"event_id": fixed, "user_id": GUARDIAN})
    headers = {"Authorization": "Bearer " + establish_privileged_session(family, LEAD, barn_id=BARN)}
    # G6: the suspension runs under the action runner, which needs the action's own key
    ok(client.post(f"/api/admin/portal/users/{GUARDIAN}/suspend",
                   headers={**headers, "Idempotency-Key": "release-suspend-" + uuid.uuid4().hex[:12]}))
    assert family.users.find_one({"id": GUARDIAN})["account_status"] == "suspended"

    for _ in range(2):
        sweep(client)
        assert deliveries(family, fixed) == [GUARDIAN, SECOND]
        assert family.notifications.find_one({"_id": first["_id"]}) == first
    assert held(family, fixed)["outcome"] == "sent"
    ordinary, = family.audit_log.find({"action": "rider_assessment.guardian_notice_released", "resource_id": fixed})
    assert ordinary["metadata"]["guardians"] == [SECOND]
    assert all(value not in str(ordinary) for value in (GUARDIAN, case, DETAILS, NOTE))
    case_rows = list(family.audit_log.find({"action": "safeguarding.guardian_notice_released", "resource_id": case}))
    assert len(case_rows) == 1, "The original case must account once for the guardian already told"
    private = case_rows[0]
    assert private["resource_type"] == "safeguarding_report" and private["barn_id"] == BARN
    assert not private.get("actor_user_id") and private["metadata"] == {"outcome": "sent", "guardians": 1}
    assert all(value not in str(private) for value in (GUARDIAN, SECOND, REPORTER, LEAD, "r_minor", "s_minor", fixed, DETAILS, NOTE))
    for notice in family.notifications.find({"event_id": fixed}):
        assert all(value not in str(notice) for value in (case, REPORTER, LEAD, DETAILS, NOTE))
    recovery.assert_reporter_privacy(client, case)


def test_replayed_parked_correction_accounts_for_both_case_parties(client, family, monkeypatch):
    case = file_report(client, reporter=SECOND)["id"]
    fixed = held_correction(client, family)
    lift_link(client)
    # The link mutation commits, but its post-commit hook is interrupted. The signed request itself
    # is now the ordinary retry, after a separately committed clearing decision lost its reply.
    from routes import student_guardians

    async def interrupted_hook(*args, **kwargs):
        return None

    with monkeypatch.context() as patch:
        patch.setattr(student_guardians, "_release_held_assessment_notices", interrupted_hook)
        appoint(client, SECOND)
    with transaction_fault(monkeypatch, "lost"):
        assert close(client, case, "withdrawn").status_code == 503
    assert held(family, fixed)["released_at"] is None and deliveries(family, fixed) == []
    signed = family.rider_assessments.find_one({"id": held(family, fixed)["_id"]})
    for _ in range(2):
        replay = ok(correct(client, signed, "ordering-correct", user=REPORTER,
                            reason="Synthetic rating correction", ratings=rate(3, "developing")))
        assert replay["id"] == fixed and held(family, fixed)["outcome"] == "sent"
        assert deliveries(family, fixed) == [GUARDIAN, SECOND]
        check_release_evidence(family, fixed, case, case_count=2, others=[])
        sweep(client)
    for uid in (GUARDIAN, SECOND):
        rows = ok(client.get("/api/account/export", headers=fh(uid)))["audit_log_about_me"]
        assert not any(r["action"] == "safeguarding.guardian_notice_released" for r in rows)


@pytest.mark.parametrize("trigger", ["decision", "guardian-link"])
@pytest.mark.parametrize(("mode", "role", "status"), [
    pytest.param("off", "parent", 404, id="assessments-off"),
    pytest.param("day60", "parent", 403, id="day60-parent"),
    pytest.param("day60", "horse_owner", 200, id="day60-horse-owner"),
    pytest.param("read-only", "parent", 200, id="read-only-parent"),
])
def test_held_delivery_matches_mounted_family_get(client, family, monkeypatch, trigger, mode, role, status):
    family.users.update_one({"id": GUARDIAN}, {"$set": {"role": role}})
    headers = {"Authorization": "Bearer " + create_token(GUARDIAN, role, BARN)}
    assert ok(client.get(FAMILY_GET, headers=headers))["reader"] == "guardian"
    case = full_case(client, family) if trigger == "decision" else None
    fixed = held_correction(client, family)
    if case:
        lift_link(client)
        with transaction_fault(monkeypatch, "lost"):
            assert close(client, case, "withdrawn").status_code == 503
    assert deliveries(family, fixed) == []
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only" if mode == "read-only" else "")
    if mode == "off":
        monkeypatch.setenv("TRAINING_FEATURES", "")
    else:
        family.barns.update_one({"id": BARN}, {"$set": {
            "dunning_restricted": True, "dunning_read_only": mode == "read-only",
        }})
    if case:
        sweep(client)
    else:
        # The synthetic platform lead can perform the link change even when a facility parent is blocked.
        lead_headers = {"Authorization": "Bearer " + establish_privileged_session(family, LEAD, barn_id=BARN)}
        ok(client.post(LIFT, headers=lead_headers, json={"reason": "Synthetic restriction resolved"}))

    read = client.get(FAMILY_GET, headers=headers)
    assert read.status_code == status, read.text
    if status == 200:
        assert read.json()["reader"] == "guardian"
        assert fixed in {item["id"] for item in read.json()["assessments"]}
    expected = [GUARDIAN] if status == 200 else []
    for retry in (False, True):
        if retry:
            sweep(client)
        assert deliveries(family, fixed) == expected
        row = held(family, fixed)
        if expected:
            assert row["released_at"] and row["outcome"] == "sent"
        else:
            assert row["released_at"] is None and row.get("outcome") is None

    if status != 200:
        # After the gate reopens, the normal link hook can still complete this exact parked version.
        monkeypatch.setenv("TRAINING_FEATURES", "assessments")
        family.barns.update_one({"id": BARN}, {"$unset": {"dunning_restricted": "", "dunning_read_only": ""}})
        restrict_link(client)
        lift_link(client)
        assert ok(client.get(FAMILY_GET, headers=headers))["reader"] == "guardian"
        sweep(client)
        assert deliveries(family, fixed) == [GUARDIAN] and held(family, fixed)["outcome"] == "sent"


def test_optional_barn_name_failure_preserves_ordinary_notice_privately(client, family, monkeypatch, caplog):
    # A second-barn parent must pass the actual new-link admission and the family route in that barn.
    home = "barn_ra_other"
    family.users.update_one({"id": SECOND}, {"$set": {"barn_id": home}})
    family.account_memberships.insert_one({
        "id": "fixture-secondary-parent", "compatibility_key": f"invite:{BARN}:{SECOND}:parent",
        "user_id": SECOND, "account_type": "facility", "source": "invite", "barn_id": BARN, "account_id": BARN,
        "role": "parent", "role_status": "active", "membership_status": "active", "is_primary": False,
    })
    appoint(client, SECOND)
    headers = {"Authorization": "Bearer " + create_token(SECOND, "parent", home), "X-Active-Barn": BARN}
    assert ok(client.get(FAMILY_GET, headers=headers))["reader"] == "guardian"
    find_barn = tenancy.find_barn_doc
    failures = []
    marker = "synthetic-private-barn-driver-detail"

    async def fail_label(store, barn_id, projection=None):
        if barn_id == BARN and projection == {"_id": 0, "name": 1}:
            failures.append(barn_id)
            raise OperationFailure(marker)
        return await find_barn(store, barn_id, projection)

    caplog.clear()
    with monkeypatch.context() as patch, caplog.at_level(logging.WARNING, logger=in_app_notices.__name__):
        patch.setattr(tenancy, "find_barn_doc", fail_label)
        signed = ok(record(client, "ordering-optional-label", rider="r_minor", user=REPORTER))
    assert failures
    rows = list(family.notifications.find({"event_type": "rider_assessment.signed", "event_id": signed["id"]}))
    assert sorted(row["user_id"] for row in rows) == [GUARDIAN, SECOND]
    notice = next(row for row in rows if row["user_id"] == SECOND)
    assert (notice["title"], notice["summary"], notice["link"]) == (
        "An assessment of Tia was signed", "Review it in EquineSync.", "/my-assessments/r_minor")
    records = [entry for entry in caplog.records if entry.name == in_app_notices.__name__]
    assert all(value not in caplog.text for value in (SECOND, marker))
    assert records and all(entry.levelno == logging.WARNING and entry.exc_info is None for entry in records)
