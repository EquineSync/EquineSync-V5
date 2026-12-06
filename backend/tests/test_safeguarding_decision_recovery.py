"""#1813: recover only effects owed by an official close or restore, across request lifetimes."""
import ast
from contextlib import contextmanager
from pathlib import Path

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClientSession, AsyncIOMotorCollection
from pymongo.errors import OperationFailure
from pymongo.results import UpdateResult

import test_rider_assessment_family as assessment_family
from core import in_app_notices, safeguarding
from core.recovery_care_editors import SOURCE_VERSION
from test_rider_assessment_family import fh
from test_rider_assessments import BARN, correct, ok, rate, record

# Expose the same fixture chain and its per-test assessment dates in this module.
db = assessment_family.db
family = assessment_family.family
_dates_now = assessment_family._dates_now

REPORTS = "/api/safeguarding/reports"
ADAPTER = "care_editor_access_report_close"
LEAD = "platform_ra"
REPORTER = "manager_ra"
GUARDIAN = "guardian_ra"
DETAILS = "Synthetic private filing for the recovery test."
NOTE = "Synthetic private closing note for the recovery test."
ACTIONS = {"close": "safeguarding.report_closed", "restore": "safeguarding.guardian_restored"}


def file_report(client, reporter=REPORTER):
    return ok(client.post(REPORTS, headers=fh(reporter), json={
        "about_user_id": GUARDIAN, "student_profile_id": "s_minor", "anonymous": True, "details": DETAILS,
    }), 201)


def close(client, case, outcome, actor=LEAD):
    return client.post(f"{REPORTS}/{case}/close", headers=fh(actor), json={"outcome": outcome, "note": NOTE})


def prepare(client, case, action, registered, outcome="withdrawn"):
    """Prepare the original reviewed envelope once, before the fault."""
    if not registered:
        if action == "close":
            return lambda: close(client, case, outcome), None
        return lambda: client.post(f"{REPORTS}/{case}/restore-guardian", headers=fh(LEAD)), None
    source = ok(client.get("/api/editor-sources/" + ADAPTER, headers=fh(LEAD), params={"subject_id": case}))
    path = f"/api/editor-commands/{ADAPTER}/{action}"
    key = "recovery-1813-" + action
    body = {"request_id": key, "context": {"subject_id": case, "record_id": None, "source_version": SOURCE_VERSION},
            "base_version": source["source_version"], "data": {"outcome": outcome, "note": NOTE} if action == "close" else {}}

    def submit(**changes):
        return client.post(path, headers=fh(LEAD), json={**body, **changes})

    return submit, f"{path}/{key}"


@contextmanager
def transaction_fault(monkeypatch, mode):
    """Run the driver's real transaction. A callback failure rolls back its writes, even after its last write."""
    original = AsyncIOMotorClientSession.with_transaction
    attempts = []

    async def run(session, callback, **kwargs):
        if attempts:  # Leave any separate post-commit work on its own real transaction.
            return await original(session, callback, **kwargs)

        async def attempt(active_session):
            result = await callback(active_session)
            attempts.append(result["id"])
            if mode == "abort":
                raise OperationFailure("Synthetic callback interruption")
            if mode == "retry" and len(attempts) == 1:
                raise OperationFailure("Synthetic conflict", 112, {"errorLabels": ["TransientTransactionError"]})
            return result

        result = await original(session, attempt, **kwargs)
        if mode == "lost":
            raise OperationFailure("Synthetic reply loss after commit", 50, {"errorLabels": ["UnknownTransactionCommitResult"]})
        if mode == "interrupt":
            raise RuntimeError("Synthetic request interruption after the driver confirmed the commit")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorClientSession, "with_transaction", run)
        yield attempts


def sweep(client):
    # One production recovery pass on the app's Motor loop. It gets only the database:
    # no original actor, receipt, request, in-memory callback, or supplied report id.
    from core.db import db as app_db

    return client.portal.call(safeguarding.sweep_decision_effects, app_db)


def appoint(client, guardian):
    return ok(client.post("/api/student-profiles/s_minor/guardian-links", headers=fh(REPORTER),
                          json={"guardian_user_id": guardian, "relationship": "parent"}))


def park_correction(client, store, *, second_guardian=False, key="1813"):
    if second_guardian:
        appoint(client, "stranger_ra")
        store.users.update_one({"id": "stranger_ra"}, {"$set": {"account_status": "suspended"}})
    links = {"student_profile_id": "s_minor", "status": "active"}
    signed = ok(record(client, key + "-assessment", rider="r_minor", user=REPORTER))
    store.guardian_links.update_many(links, {"$set": {"consent_status": "pending"}})
    fixed = ok(correct(client, signed, key + "-correction", user=REPORTER, reason="Correcting a rating",
                       ratings=rate(3, "developing")))
    store.guardian_links.update_many(links, {"$set": {"consent_status": "granted"}})
    ok(client.get("/api/riders/r_minor/assessments", headers=fh(REPORTER)))
    held = store.rider_assessment_held_notices.find_one({"assessment_id": fixed["id"]})
    assert held["state"] == "waiting_no_guardian" and held["released_at"] is None
    assert deliveries(store, fixed["id"]) == []
    return fixed["id"]


def deliveries(store, assessment_id):
    rows = store.notifications.find({"event_type": "rider_assessment.corrected", "event_id": assessment_id})
    return sorted(row["user_id"] for row in rows)


def restrict_link(client):
    ok(client.post("/api/student-profiles/s_minor/guardian-links/gl/restrict", headers=fh(REPORTER),
                   json={"restricted_scopes": ["COMMUNICATION"], "reason": "Synthetic temporary restriction"}))


def lift_link(client):
    ok(client.post("/api/student-profiles/s_minor/guardian-links/gl/restrict/lift", headers=fh(REPORTER),
                   json={"reason": "Synthetic restriction resolved"}))


def audits(store, case, action):
    return list(store.audit_log.find({"resource_id": case, "action": ACTIONS[action]}))


def check_audit(store, case, action, actor=LEAD):
    rows = audits(store, case, action)
    assert len(rows) == 1
    row = rows[0]
    assert (row["barn_id"], row["resource_type"], row["actor_user_id"], row["outcome"]) == (
        BARN, "safeguarding_report", actor, "success")
    assert row["metadata"] == {}
    stamp = "closed_at" if action == "close" else "guardian_restored_at"
    assert row["ts"] == store.safeguarding_reports.find_one({"id": case})[stamp]
    assert all(value not in str(row) for value in (DETAILS, NOTE, GUARDIAN, "s_minor"))
    return row["id"]


def assert_reporter_privacy(client, case):
    audit = ok(client.get("/api/audit-logs", headers=fh(REPORTER), params={"limit": 200}))["items"]
    assert not [row for row in audit if row.get("resource_id") == case and row["action"].startswith("safeguarding.")]
    exported = ok(client.get("/api/account/export", headers=fh(REPORTER)))["audit_log_about_me"]
    assert [row["action"] for row in exported if row.get("resource_id") == case] == ["safeguarding.report_opened"]
    mine = ok(client.get(REPORTS + "?include_closed=true", headers=fh(REPORTER)))["mine"]
    report = next(row for row in mine if row["id"] == case)
    assert {"guardian_restored_at", "guardian_withheld", "guardian_notice_scope"}.isdisjoint(report)


@pytest.mark.parametrize("registered", [False, True], ids=["direct", "registered"])
@pytest.mark.parametrize("action", ["close", "restore"])
def test_lost_commit_reply_recovers_the_original_decision_and_parked_correction(client, family, monkeypatch, registered, action):
    case = file_report(client)["id"]
    fixed = park_correction(client, family)
    if action == "restore":
        ok(close(client, case, "substantiated"))
    submit, receipt = prepare(client, case, action, registered)
    with transaction_fault(monkeypatch, "lost") as attempts:
        unknown = submit()
    assert attempts == [case] and unknown.status_code == 503
    assert all(value not in unknown.text for value in (DETAILS, NOTE, GUARDIAN, "s_minor"))
    saved = family.safeguarding_reports.find_one({"id": case})
    by, at = ("closed_by_user_id", "closed_at") if action == "close" else ("guardian_restored_by_user_id", "guardian_restored_at")
    assert saved[by] == LEAD and saved[at]

    if registered:
        before = audits(family, case, action), deliveries(family, fixed)
        assert family.registered_editor_command_receipts.find_one({"request_id": "recovery-1813-" + action})["state"] == "pending"

        def get():
            return client.get(receipt, headers=fh(LEAD))

        callbacks = []

        async def unexpected_decision(*args, **kwargs):
            callbacks.append(action)
            raise AssertionError("Receipt lookup invoked the decision again")

        first, second = (get, submit) if action == "close" else (submit, get)
        with monkeypatch.context() as patch:
            patch.setattr(safeguarding, "close_report", unexpected_decision)
            patch.setattr(safeguarding, "restore_guardian_notices", unexpected_decision)
            recovered = ok(first())
            assert recovered == ok(second())
        assert callbacks == []
        assert recovered["state"] == "completed" and recovered["action"] == action
        assert recovered["result"] == {"ok": True, "id": case, "status": "closed", "student_profile_id": "s_minor",
                                       "guardian_notice_scope": "none", "guardian_withheld": False}
        mismatch = submit(base_version="another-reviewed-version")
        assert mismatch.status_code == 409 and mismatch.json()["detail"]["code"] == "editor_command_mismatch"
        assert (audits(family, case, action), deliveries(family, fixed)) == before
        denied = client.get(receipt, headers=fh(REPORTER))
        assert denied.status_code == 404 and DETAILS not in denied.text and NOTE not in denied.text

    sweep(client)
    original_audit = check_audit(family, case, action)
    assert deliveries(family, fixed) == [GUARDIAN]
    notice = family.notifications.find_one({"event_id": fixed, "user_id": GUARDIAN})
    assert all(private not in str(notice) for private in (case, DETAILS, NOTE, LEAD, REPORTER))
    released = family.audit_log.find_one({"resource_id": case, "action": "safeguarding.guardian_notice_released"})
    assert released and released["metadata"] == {"outcome": "sent", "guardians": 1} and not released.get("actor_user_id")
    if registered:
        assert ok(submit()) == recovered
    else:
        assert submit().status_code == 409
    sweep(client)
    assert check_audit(family, case, action) == original_audit and deliveries(family, fixed) == [GUARDIAN]
    assert family.safeguarding_reports.find_one({"id": case})[at] == saved[at]
    assert_reporter_privacy(client, case)


def test_interrupted_close_and_restore_of_one_report_each_retain_the_deciding_lead(client, family, monkeypatch):
    case = file_report(client, reporter="owner_ra")["id"]
    with transaction_fault(monkeypatch, "lost"):
        assert close(client, case, "referred_externally").status_code == 503
    with monkeypatch.context() as patch, transaction_fault(monkeypatch, "interrupt") as attempts:
        patch.setattr(client._transport, "raise_server_exceptions", False)
        interrupted = client.post(f"{REPORTS}/{case}/restore-guardian", headers=fh("manager_ra"))
    assert attempts == [case] and interrupted.status_code == 500
    row = family.safeguarding_reports.find_one({"id": case})
    assert (row["closed_by_user_id"], row["guardian_restored_by_user_id"]) == (LEAD, "manager_ra")
    sweep(client)
    sweep(client)
    close_id = check_audit(family, case, "close", actor=LEAD)
    assert check_audit(family, case, "restore", actor="manager_ra") != close_id


@pytest.mark.parametrize("action", ["close", "restore"])
def test_aborted_callback_cannot_be_completed_from_another_leads_decision(client, family, monkeypatch, action):
    case = file_report(client, reporter="owner_ra")["id"]
    fixed = park_correction(client, family)
    if action == "restore":
        prior_close, close_receipt = prepare(client, case, "close", registered=True, outcome="substantiated")
        committed_close = ok(prior_close())
    submit, receipt = prepare(client, case, action, registered=True)
    with transaction_fault(monkeypatch, "abort") as attempts:
        assert submit().status_code == 503
    assert attempts == [case]
    pending = ok(client.get(receipt, headers=fh(LEAD)))
    assert pending["state"] == "pending" and ok(submit()) == pending
    row = family.safeguarding_reports.find_one({"id": case})
    assert row["status"] == ("open" if action == "close" else "closed")
    assert row.get("guardian_restored_at") is None
    if action == "restore":
        assert ok(client.get(close_receipt, headers=fh(LEAD))) == ok(prior_close()) == committed_close
    sweep(client)
    assert audits(family, case, action) == [] and deliveries(family, fixed) == []
    if action == "close":
        ok(close(client, case, "withdrawn", actor="manager_ra"))
    else:
        ok(client.post(f"{REPORTS}/{case}/restore-guardian", headers=fh("manager_ra")))
    assert ok(submit()) == pending and ok(client.get(receipt, headers=fh(LEAD))) == pending
    sweep(client)
    check_audit(family, case, action, actor="manager_ra")
    assert deliveries(family, fixed) == [GUARDIAN]


@pytest.mark.parametrize(("action", "remaining"), [("restore", "second-report"), ("close", "communication-restriction")])
def test_recheck_uses_current_authority_after_commit(client, family, monkeypatch, action, remaining):
    case = file_report(client)["id"]
    fixed = park_correction(client, family, second_guardian=True)
    if action == "restore":
        ok(close(client, case, "substantiated"))
    submit, _ = prepare(client, case, action, registered=False)
    with transaction_fault(monkeypatch, "lost"):
        assert submit().status_code == 503
    if remaining == "second-report":
        assert file_report(client)["guardian_notice_exception"]
    else:
        ok(client.post("/api/student-profiles/s_minor/guardian-links/gl/restrict", headers=fh(REPORTER),
                       json={"restricted_scopes": ["COMMUNICATION"], "reason": "Synthetic restriction"}))
    # A second, currently verified guardian makes a completed recheck observable while the first is withheld.
    family.users.update_one({"id": "stranger_ra"}, {"$set": {"account_status": "active"}})
    sweep(client)
    assert deliveries(family, fixed) == ["stranger_ra"]
    check_audit(family, case, action)


@pytest.mark.parametrize("action", ["close", "restore"])
def test_later_only_restore_or_nonclearing_close_recovers_only_the_audit(client, family, monkeypatch, action):
    ok(client.post("/api/student-profiles/s_minor/guardian-links/gl/revoke", headers=fh(REPORTER)))
    report = file_report(client)
    assert report["guardian_notice_exception"] is False
    appoint(client, GUARDIAN)
    case = report["id"]
    if action == "restore":
        assert ok(close(client, case, "referred_externally"))["guardian_notice_scope"] == "rider_link"
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "suspended"}})
    fixed = park_correction(client, family)
    # Simulate recovery observing an active account without invoking the separate reinstatement hook.
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "active"}})
    submit, _ = prepare(client, case, action, registered=False, outcome="referred_externally")
    with transaction_fault(monkeypatch, "lost"):
        assert submit().status_code == 503
    sweep(client)
    check_audit(family, case, action)
    assert family.rider_assessment_held_notices.find_one({"assessment_id": fixed})["state"] == "waiting_no_guardian"
    assert deliveries(family, fixed) == []


def test_retried_transaction_callback_and_duplicate_direct_post_write_one_named_audit(client, family, monkeypatch):
    case = file_report(client)["id"]
    with transaction_fault(monkeypatch, "retry") as attempts:
        ok(close(client, case, "unsubstantiated"))
    assert attempts == [case, case]
    assert close(client, case, "unsubstantiated").status_code == 409
    check_audit(family, case, "close")


@pytest.mark.parametrize("landed", [False, True], ids=["audit-write-failed", "audit-reply-lost"])
def test_saved_restore_survives_an_interrupted_audit_write(client, family, monkeypatch, caplog, landed):
    case = file_report(client)["id"]
    ok(close(client, case, "substantiated"))
    insert = AsyncIOMotorCollection.insert_one
    update = AsyncIOMotorCollection.update_one
    interrupted = []

    def target(collection, entry):
        return collection.name == "audit_log" and entry.get("action") == ACTIONS["restore"] and entry.get("resource_id") == case

    async def write(method, collection, args, kwargs, entry):
        # An audit already in the original transaction is committed or rolled back with the decision.
        if not target(collection, entry) or kwargs.get("session") or interrupted:
            return await method(collection, *args, **kwargs)
        interrupted.append((args[0].get("_id", entry.get("_id")), entry["id"]))
        if landed:
            await method(collection, *args, **kwargs)
        raise OperationFailure("Synthetic driver detail containing " + NOTE)

    async def interrupt_insert(collection, entry, **kwargs):
        return await write(insert, collection, (entry,), kwargs, entry)

    async def interrupt_upsert(collection, query, change, **kwargs):
        return await write(update, collection, (query, change), kwargs, change.get("$setOnInsert", {}))

    caplog.clear()
    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorCollection, "insert_one", interrupt_insert)
        patch.setattr(AsyncIOMotorCollection, "update_one", interrupt_upsert)
        submit, _ = prepare(client, case, "restore", registered=False)
        ok(submit())
    assert family.safeguarding_reports.find_one({"id": case})["guardian_restored_by_user_id"] == LEAD
    assert NOTE not in caplog.text and DETAILS not in caplog.text
    # If the audit was written atomically the named row must already exist.
    if not interrupted:
        check_audit(family, case, "restore")
    before = audits(family, case, "restore")
    sweep(client)
    audit_id = check_audit(family, case, "restore")
    assert sweep(client) == {"checked": 0, "failed": 0}
    assert check_audit(family, case, "restore") == audit_id
    stored, = audits(family, case, "restore")
    if landed or not interrupted:
        assert before == [stored]
    if interrupted:
        assert interrupted == [(stored["_id"], audit_id)]
    assert isinstance(stored["_id"], ObjectId)
    assert isinstance(audit_id, str) and audit_id != str(stored["_id"])


@pytest.mark.parametrize("action", ["close", "restore"])
def test_named_decision_audit_opens_from_the_portal_list_only_for_a_nonparty(client, family, monkeypatch, action):
    from privileged_session_support import establish_privileged_session

    case = file_report(client)["id"]
    if action == "restore":
        ok(close(client, case, "substantiated"))
    submit, _ = prepare(client, case, action, registered=False)
    with transaction_fault(monkeypatch, "lost"):
        assert submit().status_code == 503
    sweep(client)
    row, = audits(family, case, action)

    # Both fixture parties may read platform audit logs. Their relationship to this case excludes its rows.
    family.users.update_many({"id": {"$in": [REPORTER, GUARDIAN]}}, {"$set": {"platform_role": "read_only_auditor"}})
    path = "/api/admin/portal/audit-logs"
    params = {"action_prefix": ACTIONS[action]}

    def session_headers(uid):
        return {"Authorization": "Bearer " + establish_privileged_session(family, uid, barn_id=BARN)}

    outsider = session_headers(LEAD)
    item, = ok(client.get(path, headers=outsider, params=params))["items"]
    detail_path = path + "/" + item["admin_ref"]
    detail = ok(client.get(detail_path, headers=outsider))["row"]
    assert detail == item
    assert detail["action"] == ACTIONS[action] and detail["ts"] == row["ts"] and detail["metadata"] == {}
    assert item["admin_ref"] == f"al_{row['_id']}"
    assert all(value not in str(detail) for value in (DETAILS, NOTE, GUARDIAN, "s_minor"))
    for uid in (REPORTER, GUARDIAN):
        party = session_headers(uid)
        assert ok(client.get(path, headers=party, params=params))["items"] == []
        assert client.get(detail_path, headers=party).status_code == 404


@pytest.mark.parametrize("failure", ["unreadable-holds", "partial-delivery", "lost-notice-reply"])
def test_failed_recheck_is_still_owed_after_the_request_returns(client, family, monkeypatch, failure):
    case = file_report(client)["id"]
    fixed = park_correction(client, family, second_guardian=True)
    family.users.update_one({"id": "stranger_ra"}, {"$set": {"account_status": "active"}})
    failed = []
    write = in_app_notices.update_one

    async def unreadable(*args, **kwargs):
        failed.append("read")
        raise OperationFailure("Synthetic protected-report read failure")

    async def interrupt_write(store, query, changes, **kwargs):
        notice = changes.get("$setOnInsert", {})
        if notice.get("event_id") == fixed and notice.get("user_id") == "stranger_ra":
            failed.append("write")
            if failure == "lost-notice-reply":
                await write(store, query, changes, **kwargs)
            raise OperationFailure("Synthetic interruption during notice delivery")
        return await write(store, query, changes, **kwargs)

    with monkeypatch.context() as patch:
        if failure == "unreadable-holds":
            patch.setattr(safeguarding, "notice_cases", unreadable)
        else:
            patch.setattr(in_app_notices, "update_one", interrupt_write)
        ok(close(client, case, "withdrawn"))
    assert failed
    expected = {"unreadable-holds": [], "partial-delivery": [GUARDIAN], "lost-notice-reply": [GUARDIAN, "stranger_ra"]}
    assert deliveries(family, fixed) == expected[failure]
    held = family.rider_assessment_held_notices.find_one({"assessment_id": fixed})
    if failure == "lost-notice-reply":
        assert held["released_at"] and held["completed_notice"] == {"assessment_id": fixed, "version": held["version"]}
    else:
        assert held["released_at"] is None and "completed_notice" not in held
        if failure == "partial-delivery":
            assert held.get("state") != "waiting_no_guardian"
    sweep(client)
    sweep(client)
    assert deliveries(family, fixed) == [GUARDIAN, "stranger_ra"]
    assert family.rider_assessment_held_notices.find_one({"assessment_id": fixed})["outcome"] == "sent"
    check_audit(family, case, "close")


def test_recovery_continues_past_a_failed_lineage(client, family, monkeypatch):
    from core import safeguarding_decision_effects

    case = file_report(client)["id"]
    parked = [park_correction(client, family, key=key) for key in ("first", "second")]
    held = list(family.rider_assessment_held_notices.find({"assessment_id": {"$in": parked}}).sort("_id", 1))
    first, second = [row["assessment_id"] for row in held]
    write = in_app_notices.update_one

    async def refuse_first(store, query, change, **kwargs):
        if change["$setOnInsert"]["event_id"] == first:
            raise OperationFailure("Synthetic interruption of the first lineage")
        return await write(store, query, change, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(safeguarding_decision_effects, "PAGE", 1)
        patch.setattr(in_app_notices, "update_one", refuse_first)
        ok(close(client, case, "withdrawn"))
        sweep(client)
        assert deliveries(family, first) == [] and deliveries(family, second) == [GUARDIAN]
    sweep(client)
    sweep(client)
    assert all(deliveries(family, item) == [GUARDIAN] for item in parked)
    check_audit(family, case, "close")


def test_inbox_writer_holds_a_guardian_without_releasing_the_correction(client, family, monkeypatch):
    case = file_report(client)["id"]
    fixed = park_correction(client, family)
    routed = []

    async def hold(store, notice, base):
        routed.append(notice["event_id"])
        return True, False, []

    with monkeypatch.context() as patch:
        patch.setattr(in_app_notices, "_in_effect", lambda: True)
        patch.setattr(in_app_notices, "_decide", hold)
        ok(close(client, case, "withdrawn"))
    assert routed == [fixed] and deliveries(family, fixed) == []
    sweep(client)
    held = family.rider_assessment_held_notices.find_one({"assessment_id": fixed})
    assert held["released_at"] is None and held["state"] == "waiting_no_guardian"
    assert deliveries(family, fixed) == []
    check_audit(family, case, "close")


@pytest.mark.parametrize("trigger", ["decision-sweep", "guardian-link"])
def test_assessment_release_uses_current_recipient_barn_memberships(client, family, monkeypatch, trigger):
    case = file_report(client)["id"]
    fixed = park_correction(client, family, second_guardian=True)
    guardians = [GUARDIAN, "stranger_ra"]
    family.users.update_many({"id": {"$in": guardians}}, {"$set": {"barn_id": "barn_ra_other", "account_status": "active"}})
    for uid in guardians:
        family.account_memberships.insert_one({
            "id": "am_" + uid, "compatibility_key": f"invite:{BARN}:{uid}:parent", "user_id": uid,
            "account_type": "facility", "source": "invite", "barn_id": BARN, "account_id": BARN,
            "role": "parent", "role_status": "active", "membership_status": "active", "is_primary": False,
        })
    if trigger == "guardian-link":
        restrict_link(client)
    with transaction_fault(monkeypatch, "lost"):
        assert close(client, case, "withdrawn").status_code == 503

    # Both accounts and both parent links still stand. Only one second-barn membership remains current.
    changed = family.account_memberships.update_one(
        {"id": "am_" + GUARDIAN, "membership_status": "active"}, {"$set": {"membership_status": "inactive"}})
    assert changed.modified_count == 1
    assert family.guardian_links.count_documents({"student_profile_id": "s_minor", "status": "active",
                                                 "guardian_user_id": {"$in": guardians}, "consent_status": "granted"}) == 2
    if trigger == "guardian-link":
        lift_link(client)
    else:
        sweep(client)
    assert deliveries(family, fixed) == ["stranger_ra"]
    assert family.rider_assessment_held_notices.find_one({"assessment_id": fixed})["outcome"] == "sent"
    sweep(client)
    assert deliveries(family, fixed) == ["stranger_ra"]
    assert not family.audit_log.find_one({"resource_id": case, "action": "safeguarding.guardian_notice_released"})


@pytest.mark.parametrize("routing", ["held", "redirect", "mixed"])
def test_competing_link_release_counts_only_actual_c47_recipients(client, family, monkeypatch, routing):
    case = file_report(client)["id"]
    fixed = park_correction(client, family, second_guardian=(routing == "mixed"))
    restrict_link(client)
    if routing == "mixed":
        family.users.update_one({"id": "stranger_ra"}, {"$set": {"account_status": "active"}})
    with transaction_fault(monkeypatch, "lost"):
        assert close(client, case, "withdrawn").status_code == 503

    attempted = []

    async def route(store, notice, base):
        if notice["event_id"] != fixed or notice["user_id"] != GUARDIAN:
            return False, True, []
        attempted.append(notice["id"])
        if routing == "redirect":
            copy_id = base + ":guardian:payer_ra"
            return True, False, [{**notice, "id": copy_id, "_id": copy_id, "user_id": "payer_ra"}]
        return True, False, []

    with monkeypatch.context() as patch:
        patch.setattr(in_app_notices, "_in_effect", lambda: True)
        patch.setattr(in_app_notices, "_decide", route)
        lift_link(client)
        assert attempted
        expected = ["stranger_ra"] if routing == "mixed" else []
        assert deliveries(family, fixed) == expected
        case_release = {"resource_id": case, "action": "safeguarding.guardian_notice_released"}
        ordinary_release = {"resource_id": fixed, "action": "rider_assessment.guardian_notice_released"}
        assert not family.audit_log.find_one(case_release)
        held = family.rider_assessment_held_notices.find_one({"assessment_id": fixed})
        if expected:
            assert held["released_at"] and held["outcome"] == "sent"
            ordinary, = family.audit_log.find(ordinary_release)
            assert ordinary["metadata"]["guardians"] == expected
        else:
            assert held["released_at"] is None and held.get("outcome") is None
            assert not family.audit_log.find_one(ordinary_release)
    # A pending decision still gets its own pass. A real prior release is not delivered twice.
    sweep(client)
    sweep(client)
    assert deliveries(family, fixed) == (expected or [GUARDIAN])
    assert family.audit_log.count_documents(case_release) == (0 if expected else 1)


@pytest.mark.parametrize("failure", ["missing-inbox-row", "driver-error"])
def test_competing_link_release_keeps_partial_delivery_retryable(client, family, monkeypatch, caplog, failure):
    case = file_report(client)["id"]
    fixed = park_correction(client, family, second_guardian=True)
    restrict_link(client)
    family.users.update_one({"id": "stranger_ra"}, {"$set": {"account_status": "active"}})
    with transaction_fault(monkeypatch, "lost"):
        assert close(client, case, "withdrawn").status_code == 503
    write = in_app_notices.update_one

    async def partial(store, query, change, **kwargs):
        notice = change["$setOnInsert"]
        if notice["event_id"] == fixed and notice["user_id"] == GUARDIAN:
            if failure == "driver-error":
                raise OperationFailure("Synthetic driver error: " + NOTE)
            # The writer reports a match, but this recipient has no inbox row for this assessment.
            return UpdateResult({"n": 1, "nModified": 0, "ok": 1}, acknowledged=True)
        return await write(store, query, change, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(in_app_notices, "update_one", partial)
        lift_link(client)
    assert NOTE not in caplog.text
    assert deliveries(family, fixed) == ["stranger_ra"]
    held = family.rider_assessment_held_notices.find_one({"assessment_id": fixed})
    assert held["released_at"] is None and held.get("outcome") is None
    case_release = {"resource_id": case, "action": "safeguarding.guardian_notice_released"}
    assert not family.audit_log.find_one(case_release)
    sweep(client)
    sweep(client)
    assert deliveries(family, fixed) == [GUARDIAN, "stranger_ra"]
    assert family.audit_log.count_documents(case_release) == 1
    assert family.rider_assessment_held_notices.find_one({"assessment_id": fixed})["outcome"] == "sent"


def test_startup_indexes_pending_decisions_in_sweep_order(app_database):
    indexes = app_database.safeguarding_decision_effects.index_information()
    assert [("attempt_at", 1), ("_id", 1)] in [spec["key"] for spec in indexes.values()]


def test_the_safeguarding_recovery_pass_is_wired_to_a_registered_job():
    """The same pass exercised above must be reachable after restart without a request."""
    from core.background_jobs import JOBS
    from conftest import TEST_ENV_DEFAULTS

    tree = ast.parse((Path(__file__).resolve().parents[1] / "core/lifespan.py").read_text())
    loops = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef)}
    for job in JOBS:
        loop = loops.get(job.loop)
        if loop is None:
            continue
        aliases = {"sweep_decision_effects"}
        for node in ast.walk(loop):
            if isinstance(node, ast.ImportFrom) and node.module == "core.safeguarding":
                aliases.update(item.asname or item.name for item in node.names if item.name == "sweep_decision_effects")
        for node in ast.walk(loop):
            if isinstance(node, ast.Await) and isinstance(node.value, ast.Call):
                call = node.value.func
                if getattr(call, "id", None) in aliases or getattr(call, "attr", None) == "sweep_decision_effects":
                    assert job.on_when_unset and TEST_ENV_DEFAULTS.get(job.switch) == "true"
                    return
    pytest.fail("No registered background job runs the safeguarding decision recovery pass")
