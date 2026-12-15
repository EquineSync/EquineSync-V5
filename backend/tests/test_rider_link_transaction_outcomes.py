"""A retry, audit and recovered editor receipt must describe the committed rider or report change."""
import asyncio

import pytest
from motor.motor_asyncio import AsyncIOMotorClientSession, AsyncIOMotorCursor
from pymongo.errors import OperationFailure

from core import quick_add_commands, rider_profile_links, safeguarding
from core.recovery_care_editors import SOURCE_VERSION
from test_lesson_booking_requests import db, ok
from test_rider_link_later_guardian import REPORTS, appoint, close_case, file_report, restore
from test_rider_profile_links import KIND, headers, setup_links
from test_student_profile_tie_writes import tie_db


def test_aborted_rider_insert_then_refused_retry_releases_the_original_quick_add(client, setup_links, monkeypatch):
    header = {**headers("manager_br"), "X-Editor-Request-ID": "aborted-rider-retry"}
    body = {"full_name": "Recoverable Riley", "age": 15, "student_profile_id": "child-a"}
    insert = quick_add_commands.insert_record
    notify = rider_profile_links._notices
    steps = []

    async def abort_after_insert(*args, **kwargs):
        await insert(*args, **kwargs)
        steps.append("insert")
        raise OperationFailure("Synthetic write conflict", 112, {"errorLabels": ["TransientTransactionError"]})

    async def refuse_second_attempt(*args, **kwargs):
        if steps:
            steps.append("refused")
            raise OperationFailure("Synthetic unavailable read before the new insert")
        return await notify(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(quick_add_commands, "insert_record", abort_after_insert)
        patch.setattr(rider_profile_links, "_notices", refuse_second_attempt)
        refused = client.post("/api/riders", headers=header, json=body)
    assert steps == ["insert", "refused"]
    assert refused.status_code == 503
    assert refused.json().get("code") == "quick_add_rejected"
    assert setup_links.quick_add_command_receipts.count_documents({"request_id": "aborted-rider-retry"}) == 0
    assert setup_links.riders.count_documents({"full_name": body["full_name"]}) == 0
    assert setup_links.notifications.count_documents({"event_type": KIND}) == 0
    ok(client.post("/api/riders", headers=header, json=body))
    assert setup_links.riders.count_documents({"full_name": body["full_name"]}) == 1
    assert setup_links.notifications.count_documents({"event_type": KIND}) == 2


def test_unconfirmed_commit_keeps_the_key_and_recovers_the_one_persisted_rider(client, setup_links, monkeypatch):
    original = AsyncIOMotorClientSession.with_transaction
    commits = []

    async def lose_reply(session, callback, **kwargs):
        result = await original(session, callback, **kwargs)
        commits.append(result["id"])
        raise OperationFailure("Synthetic unavailable final commit acknowledgement", 50,
                               {"errorLabels": ["UnknownTransactionCommitResult"]})

    hdr = {**headers("manager_br"), "X-Editor-Request-ID": "committed-rider-retry"}
    body = {"full_name": "Committed Riley", "age": 15, "student_profile_id": "child-a"}
    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorClientSession, "with_transaction", lose_reply)
        unknown = client.post("/api/riders", headers=hdr, json=body)
    assert len(commits) == 1 and unknown.status_code == 503
    assert unknown.json().get("code") != "quick_add_rejected"
    claim = setup_links.quick_add_command_receipts.find_one({"request_id": "committed-rider-retry"})
    assert claim["state"] == "pending"
    assert ok(client.post("/api/riders", headers=hdr, json=body))["id"] == commits[0]
    assert setup_links.quick_add_command_receipts.find_one({"_id": claim["_id"]})["reconciled_from_domain_proof"] is True
    assert setup_links.riders.count_documents({"full_name": body["full_name"]}) == 1
    assert setup_links.notifications.count_documents({"event_type": KIND}) == 2


@pytest.mark.parametrize("action", ["close", "restore"])
def test_scope_read_failure_leaves_the_report_retryable_with_one_audit(client, setup_links, monkeypatch, action):
    from core import rider_assessments

    later = file_report(client)["id"]
    appoint(client)
    case = later if action == "close" else file_report(client)["id"]
    if action == "restore":
        close_case(client, case, "substantiated")
    verb = "report_closed" if action == "close" else "guardian_restored"
    audit = {"action": "safeguarding." + verb, "resource_id": case}
    hits, assessment_checks = [], []
    current = safeguarding._later_guardians

    async def unavailable(store, barn_id, reports):
        if any(row["id"] == later for row in reports):
            hits.append(later)
            raise OperationFailure("Synthetic relationship lookup unavailable")
        return await current(store, barn_id, reports)

    read_page = rider_assessments.decision_recheck_page

    async def count_recheck(store, barn_id, student_id, after, size):
        assessment_checks.append((barn_id, student_id))
        return await read_page(store, barn_id, student_id, after, size)

    def perform():
        if action == "restore":
            return restore(client, case)
        return client.post(f"{REPORTS}/{case}/close", headers=headers("admin_t"),
                           json={"outcome": "substantiated", "note": "Synthetic review completed."})

    monkeypatch.setattr(rider_assessments, "decision_recheck_page", count_recheck)
    with monkeypatch.context() as patch:
        patch.setattr(safeguarding, "_later_guardians", unavailable)
        patch.setattr(client._transport, "raise_server_exceptions", False)
        refused = perform()
    assert hits == [later]
    assert refused.status_code == 503
    stored = setup_links.safeguarding_reports.find_one({"id": case})
    if action == "close":
        assert stored["status"] == "open"
    else:
        assert stored.get("guardian_restored_at") is None
    assert setup_links.audit_log.count_documents(audit) == 0
    assert assessment_checks == []
    result = ok(perform())
    assert result["guardian_notice_scope"] == "rider_link"
    assert setup_links.audit_log.count_documents(audit) == 1
    assert assessment_checks == ([(stored["barn_id"], "child-a")] if action == "restore" else [])
    assert perform().status_code == 409
    assert setup_links.audit_log.count_documents(audit) == 1


def test_restore_cannot_report_no_hold_during_a_continuously_held_handover(client, setup_links, monkeypatch):
    later = file_report(client)["id"]
    appoint(client)
    close_case(client, later, "substantiated")
    releasing = file_report(client)["id"]
    close_case(client, releasing, "substantiated")
    original = AsyncIOMotorCursor.to_list
    switched = []

    def replace_other_hold():
        # The new full hold starts before the older limited hold ends.
        full = file_report(client)["id"]
        ok(restore(client, later))
        standing = setup_links.guardian_links.find_one({"student_profile_id": "child-a", "guardian_user_id": "guardian_br",
                                                       "status": "active"})
        ok(client.post(f"/api/student-profiles/child-a/guardian-links/{standing['id']}/revoke", headers=headers("manager_br")))
        return full

    async def switch_after_report_read(cursor, *args, **kwargs):
        rows = await original(cursor, *args, **kwargs)
        if cursor.collection.name == "safeguarding_reports" and not switched:
            switched.append(None)
            switched[0] = await asyncio.to_thread(replace_other_hold)
        return rows

    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorCursor, "to_list", switch_after_report_read)
        result = ok(restore(client, releasing))
    assert len(switched) == 1 and setup_links.safeguarding_reports.find_one({"id": switched[0]})["status"] == "open"
    assert result["guardian_notice_scope"] in {"rider_link", "all"}
    assert result["guardian_withheld"] is True


@pytest.mark.parametrize("action", ["close", "restore"])
def test_recovered_editor_result_preserves_confirmed_scope_and_only_safe_fields(client, setup_links, action):
    later = file_report(client)["id"]
    appoint(client)
    if action == "restore":
        case = file_report(client)["id"]
        close_case(client, case, "substantiated")
    else:
        case = later
    adapter = "care_editor_access_report_close"
    key = "editor-recover-scope-" + action
    path = f"/api/editor-commands/{adapter}/{action}"
    hdr = headers("manager_br")
    current = ok(client.get("/api/editor-sources/" + adapter, headers=hdr, params={"subject_id": case}))
    data = {} if action == "restore" else {"outcome": "substantiated", "note": "Synthetic confidential closing note."}
    body = {"request_id": key, "context": {"subject_id": case, "record_id": None, "source_version": SOURCE_VERSION},
            "base_version": current["source_version"], "data": data}
    confirmed = ok(client.post(path, headers=hdr, json=body))
    assert confirmed["result"]["guardian_notice_scope"] == "rider_link"
    # Model loss of the cached completion; recover using only the canonical report's domain proof.
    pending = setup_links.registered_editor_command_receipts.update_one({"request_id": key}, {
        "$set": {"state": "pending"}, "$unset": {"result": "", "completed_at": ""}})
    assert pending.modified_count == 1
    recovered = ok(client.get(path + "/" + key, headers=hdr))
    assert recovered["state"] == "completed"
    assert recovered["result"] == confirmed["result"]
    assert set(recovered["result"]) == {"ok", "id", "status", "student_profile_id", "guardian_withheld", "guardian_notice_scope"}
    assert recovered["result"]["guardian_withheld"] is True
