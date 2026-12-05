"""An earlier protected report is evaluated for the currently eligible rider-link recipient."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from test_lesson_booking_requests import BARN, db, ok
from test_rider_profile_links import KIND, headers, link, notices, setup_links
from test_student_profile_tie_writes import tie_db

REPORTS = "/api/safeguarding/reports"
SUBJECT = "guardian_br"
OTHER = {"guardian-a", "guardian-both"}


def file_report(client, *, reporter="trainer_br", child="child-a"):
    return ok(client.post(REPORTS, headers=headers(reporter), json={
        "about_user_id": SUBJECT, "student_profile_id": child,
        "details": "Synthetic protected report for a future notice decision.", "anonymous": True}), 201)


def appoint(client, child="child-a"):
    made = ok(client.post(f"/api/student-profiles/{child}/guardian-links", headers=headers("manager_br"),
                          json={"guardian_user_id": SUBJECT, "relationship": "parent"}))
    assert (made["guardian_user_id"], made["status"]) == (SUBJECT, "active")


def close_case(client, case, outcome):
    return ok(client.post(f"{REPORTS}/{case}/close", headers=headers("admin_t"),
                          json={"outcome": outcome, "note": "The synthetic review is complete."}))


def restore(client, case, who="manager_br"):
    return client.post(f"{REPORTS}/{case}/restore-guardian", headers=headers(who))


def lead_holds(client, who="manager_br"):
    return [r["id"] for r in ok(client.get(REPORTS, headers=headers(who)))["withholding"]]


def test_report_before_appointment_withholds_only_current_subjects_future_notices(client, setup_links):
    db = setup_links
    opened = file_report(client)
    assert opened["guardian_notice_exception"] is False
    assert db.student_guardian_admission_fences.count_documents({}) == 0
    ok(link(client, "child-a"))  # a notice that predates appointment never gains another recipient
    appoint(client)
    ok(link(client, "child-a"))
    ok(link(client, None, key="remove-after-appointment", version=1))
    assert set(notices(db)) == OTHER
    assert db.notifications.count_documents({"event_type": KIND}) == 4
    assert ok(client.get(REPORTS, headers=headers(SUBJECT))) == {
        "is_lead": False, "reports": [], "mine": [], "withholding": []}


@pytest.mark.parametrize("outcome,held", [
    ("substantiated", True), ("referred_externally", True), ("withdrawn", False), ("unsubstantiated", False)])
def test_old_closed_report_can_clear_or_be_restored_by_an_authorized_lead(client, setup_links, outcome, held):
    db = setup_links
    opened = file_report(client, reporter="manager_br")
    case = opened["id"]
    close_case(client, case, outcome)
    assert lead_holds(client, "admin_t") == []
    assert restore(client, case, "admin_t").status_code == 409
    # A record saved before this feature, including one without an at-filing marker.
    db.safeguarding_reports.update_one({"id": case}, {"$unset": {"guardian_notice_exception": ""}})
    appoint(client)
    assert lead_holds(client, "admin_t") == ([case] if held else [])
    assert lead_holds(client, "manager_br") == []  # reporter cannot restore
    ok(link(client, "child-a"))
    expected = OTHER if held else OTHER | {SUBJECT}
    assert set(notices(db)) == expected
    if held:
        assert restore(client, case, "manager_br").status_code == 409
        assert restore(client, case, SUBJECT).status_code == 403
        result = ok(restore(client, case, "admin_t"))
        assert result["guardian_withheld"] is False and result["guardian_restored_at"]
        assert lead_holds(client, "admin_t") == []
        assert db.notifications.count_documents({"user_id": SUBJECT, "event_type": KIND}) == 0
        ok(link(client, "child-a"))
        assert db.notifications.count_documents({"user_id": SUBJECT, "event_type": KIND}) == 0
        ok(link(client, None, key="fresh-after-restoration", version=1))
        assert set(notices(db)) == OTHER | {SUBJECT}
    else:
        assert restore(client, case, "admin_t").status_code == 409


def test_every_case_must_clear_and_other_children_remain_separate(client, setup_links):
    first = file_report(client)["id"]
    second = file_report(client)["id"]
    file_report(client, child="child-b")
    appoint(client)
    for case in (first, second):
        close_case(client, case, "substantiated")
    assert ok(restore(client, first))["guardian_withheld"] is True
    ok(link(client, "child-a"))
    assert set(notices(setup_links)) == OTHER
    assert ok(restore(client, second))["guardian_withheld"] is False
    ok(link(client, None, key="another-change", version=1))
    assert set(notices(setup_links)) == OTHER | {SUBJECT}


def test_initially_unflagged_report_committing_before_the_notice_is_rechecked(client, setup_links, monkeypatch):
    from core import rider_profile_links
    from motor.motor_asyncio import AsyncIOMotorCollection

    report_checked, finish_report = Event(), Event()
    notice_started, finish_notice = Event(), Event()
    original_read = AsyncIOMotorCollection.find_one
    original_notify = rider_profile_links._notices

    async def pause_report(collection, query, *args, **kwargs):
        result = await original_read(collection, query, *args, **kwargs)
        if (collection.name == "guardian_links" and kwargs.get("session") and not report_checked.is_set()
                and query == {"student_profile_id": "child-a", "guardian_user_id": SUBJECT, "status": "active"}
                and result is None):
            report_checked.set()
            assert await asyncio.to_thread(finish_report.wait, 12)
        return result

    async def pause_notice(*args, **kwargs):
        if not notice_started.is_set():
            notice_started.set()
            assert await asyncio.to_thread(finish_notice.wait, 12)
        return await original_notify(*args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", pause_report)
    monkeypatch.setattr(rider_profile_links, "_notices", pause_notice)
    with ThreadPoolExecutor(max_workers=2) as pool:
        report = pool.submit(file_report, client)
        try:
            assert report_checked.wait(12)
            appoint(client)
            change = pool.submit(link, client, "child-a")
            assert notice_started.wait(12)
            finish_report.set()
            assert report.result(timeout=12)["guardian_notice_exception"] is False
        finally:
            finish_notice.set()
            finish_report.set()
        ok(change.result(timeout=12))
    assert set(notices(setup_links)) == OTHER


def restore_with_editor(client, case, key):
    from core.recovery_care_editors import SOURCE_VERSION

    adapter = "care_editor_access_report_close"
    source = ok(client.get("/api/editor-sources/" + adapter, headers=headers("manager_br"), params={"subject_id": case}))
    path = f"/api/editor-commands/{adapter}/restore"
    body = {"request_id": key, "context": {"subject_id": case, "record_id": None, "source_version": SOURCE_VERSION},
            "base_version": source["source_version"], "data": {}}
    command = ok(client.post(path, headers=headers("manager_br"), json=body))
    assert command["state"] == "completed"
    receipt = ok(client.get(f"{path}/{key}", headers=headers("manager_br")))
    assert receipt["result"] == command["result"]
    assert "Synthetic protected report" not in str(receipt)
    return command["result"]


@pytest.mark.parametrize("first_scope", ["rider_link", "all"])
def test_lead_sees_each_scope_and_editor_receipts_report_remaining_holds(client, setup_links, first_scope):
    later = file_report(client)["id"]
    appoint(client)
    full = file_report(client)["id"]
    ids = {"rider_link": later, "all": full}
    views = ok(client.get(REPORTS, headers=headers("manager_br")))["reports"]
    assert {r["id"]: r.get("guardian_notice_scope") for r in views} == {later: "rider_link", full: "all"}
    own = ok(client.get(REPORTS, headers=headers("trainer_br")))["mine"]
    assert all("guardian_notice_scope" not in r and "guardian_withheld" not in r for r in own)
    for case in (later, full):
        close_case(client, case, "substantiated")
    held = ok(client.get(REPORTS, headers=headers("manager_br")))["withholding"]
    assert {r["id"]: r.get("guardian_notice_scope") for r in held} == {later: "rider_link", full: "all"}
    other_scope = "all" if first_scope == "rider_link" else "rider_link"
    first = restore_with_editor(client, ids[first_scope], "restore-first-case")
    assert (first.get("guardian_notice_scope"), first.get("guardian_withheld")) == (other_scope, True)
    last = restore_with_editor(client, ids[other_scope], "restore-last-case")
    assert (last.get("guardian_notice_scope"), last.get("guardian_withheld")) == ("none", False)


@pytest.mark.parametrize("at_filing", [False, True])
def test_only_full_restore_rechecks_parked_assessment_notices(client, setup_links, monkeypatch, at_filing):
    from core import rider_assessments

    if at_filing:
        appoint(client)
    case = file_report(client)["id"]
    if not at_filing:
        appoint(client)
    close_case(client, case, "referred_externally")
    rechecked = []

    read_page = rider_assessments.decision_recheck_page

    async def observe(store, barn_id, student_id, after, size):
        rechecked.append((barn_id, student_id))
        return await read_page(store, barn_id, student_id, after, size)

    monkeypatch.setattr(rider_assessments, "decision_recheck_page", observe)
    ok(restore(client, case))
    assert rechecked == ([(BARN, "child-a")] if at_filing else [])
