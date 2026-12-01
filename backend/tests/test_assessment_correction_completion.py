"""Positive acceptance for synthetic family assessments and their stored notices."""
from core import rider_assessments as assessments
from core.recovery_care_editors import SOURCE_VERSION
import test_rider_assessment_family as fixtures
from test_rider_assessments import BARN, correct, ok, rate, record
from test_safeguarding_decision_recovery import close, deliveries, file_report, lift_link, restrict_link

db = fixtures.db
family = fixtures.family
_dates_now = fixtures._dates_now
MANAGER = "manager_ra"
GUARDIAN = "guardian_ra"


def original(client):
    return ok(record(client, "synthetic-original", rider="r_minor", user=MANAGER))


def correction(client, row):
    return ok(correct(client, row, "synthetic-correction", user=MANAGER,
                      reason="Synthetic rating review", ratings=rate(3, "developing")))


def held(store, fixed):
    return store.rider_assessment_held_notices.find_one({"_id": fixed["lineage_id"], "assessment_id": fixed["id"]})


def releases(store, resource, action="rider_assessment.guardian_notice_released"):
    return list(store.audit_log.find({"resource_id": resource, "action": action}))


def pre_upgrade_receipt_source(store, signed):
    """Model the saved version from before ordinary inbox writers recorded recipient provenance."""
    key = {"id": signed["id"], "barn_id": BARN, "rider_id": signed["rider_id"], "version": signed["version"]}
    store.rider_assessments.update_one(key, {"$unset": {"ordinary_notice_recipients": ""}})
    assert "ordinary_notice_recipients" not in store.rider_assessments.find_one(key)


def test_parked_correction_replay_uses_its_stored_lineage(client, family):
    row = original(client)
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "suspended"}})
    fixed = correction(client, row)
    assert not fixed.get("guardian_link_lapsed") and held(family, fixed) is None
    restrict_link(client)
    assert correction(client, row)["id"] == fixed["id"]
    assert held(family, fixed)["released_at"] is None
    lift_link(client)
    assert held(family, fixed)["state"] == assessments.WAITING_NO_GUARDIAN
    assert deliveries(family, fixed["id"]) == []

    # Synthetic ready snapshot for the authorized replay, independent of the reinstatement hook.
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "active"}})
    for _ in range(2):
        assert correction(client, row)["id"] == fixed["id"]
        assert deliveries(family, fixed["id"]) == [GUARDIAN]
        assert held(family, fixed)["released_at"]
        audit, = releases(family, fixed["id"])
        assert audit["metadata"]["guardians"] == [GUARDIAN]


def test_unparked_correction_replay_retains_one_normal_notice(client, family):
    row = original(client)
    fixed = correction(client, row)
    assert correction(client, row) == fixed
    assert held(family, fixed) is None
    assert deliveries(family, fixed["id"]) == [GUARDIAN]
    assert releases(family, fixed["id"]) == []


def test_case_party_classification_uses_matching_filings(client, family):
    from core.db import db as app_store

    def filing(key, reporter, subject, *, barn=BARN, student="s_minor", full=False):
        return {"id": key, "created_at": key, "reported_by_user_id": reporter, "about_user_id": subject,
                "student_profile_id": student, "barn_id": barn, "guardian_notice_exception": full}

    family.safeguarding_reports.insert_many([
        filing("01-other-case", "first_parent", "other_subject", full=True),
        filing("02-ordinary", "first_parent", GUARDIAN),
        filing("03-full", "second_parent", GUARDIAN, full=True),
        filing("04-other-profile", "other_parent", GUARDIAN, student="other_student"),
        filing("05-other-barn", "other_parent", GUARDIAN, barn="other_barn"),
    ])
    rider = {"barn_id": BARN, "student_profile_id": "s_minor"}
    subjects = {GUARDIAN: "03-full"}
    parties = client.portal.call(assessments._release_case_parties, app_store, rider, subjects,
                                 ["first_parent", "second_parent", "other_parent", GUARDIAN])
    assert parties == {GUARDIAN: "03-full", "first_parent": "03-full", "second_parent": "03-full"}


def test_registered_guardian_lift_releases_once_after_current_review(client, family):
    row = original(client)
    headers = fixtures.fh(MANAGER)
    adapter = "care_editor_access_guardian"
    root = "/api/student-profiles"
    command = f"{root}/editor-commands/{adapter}/lift"

    def reviewed_lift(key):
        source = ok(client.get(f"{root}/editor-sources/{adapter}", headers=headers, params={"subject_id": "s_minor"}))
        return {"request_id": key, "context": {"subject_id": "s_minor", "record_id": None,
                                               "source_version": SOURCE_VERSION}, "base_version": source["source_version"],
                "data": {"link_id": "gl", "reason": "Synthetic review completed"}}

    restrict_link(client)
    fixed = correction(client, row)
    stale = reviewed_lift("synthetic-prior-review")
    ok(client.post(f"{root}/s_minor/guardian-links/gl/restrict", headers=headers,
                   json={"restricted_scopes": ["LESSON_PARTICIPATION"], "reason": "Updated synthetic review"}))
    before = held(family, fixed)
    assert before and before["released_at"] is None
    refused = client.post(command, headers=headers, json=stale)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "editor_command_rejected"
    assert family.registered_editor_command_receipts.count_documents({"request_id": stale["request_id"]}) == 0
    assert held(family, fixed) == before and deliveries(family, fixed["id"]) == []

    body = reviewed_lift("synthetic-current-review")
    receipt = ok(client.post(command, headers=headers, json=body))
    assert receipt["state"] == "completed"
    assert held(family, fixed)["released_at"]
    assert ok(client.get(f"{command}/{body['request_id']}", headers=headers)) == receipt
    assert ok(client.post(command, headers=headers, json=body)) == receipt
    assert deliveries(family, fixed["id"]) == [GUARDIAN]
    assert len(releases(family, fixed["id"])) == 1


def test_parked_version_accounts_for_existing_receipt_without_new_recipients(client, family):
    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    row = original(client)
    fixed = correction(client, row)
    inbox = {"event_id": fixed["id"], "event_type": "rider_assessment.corrected"}
    receipt, = list(family.notifications.find(inbox))
    assert receipt["user_id"] == GUARDIAN
    pre_upgrade_receipt_source(family, fixed)
    # An ordinary replay confirms availability of this historical receipt without claiming its authorship.
    assert correction(client, row) == fixed and held(family, fixed) is None

    restrict_link(client)
    assert correction(client, row)["id"] == fixed["id"]
    assert held(family, fixed)["released_at"] is None
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "suspended"}})
    lift_link(client)
    for _ in range(2):
        assert correction(client, row)["id"] == fixed["id"]
        parked = held(family, fixed)
        assert parked["released_at"] is None and parked["state"] == assessments.WAITING_NO_GUARDIAN
        assert list(family.notifications.find(inbox)) == [receipt]
        case_row, = releases(family, case, "safeguarding.guardian_notice_released")
        assert case_row["metadata"] == {"outcome": "sent", "guardians": 1}
        assert releases(family, fixed["id"]) == []
