"""New holds and adulthood preserve the release evidence of a previously parked assessment."""
import pytest

import test_safeguarding_release_ordering as ordering
from core import audit, rider_assessments
from test_rider_assessments import BARN, correct, ok, rate
from test_safeguarding_decision_recovery import GUARDIAN, REPORTER, deliveries, fh

db = ordering.db
family = ordering.family
_dates_now = ordering._dates_now
ACTION = "rider_assessment.guardian_notice_released"


def saved_receipt(store, assessment_id):
    rider = store.riders.find_one({"id": "r_minor"})
    signed = store.rider_assessments.find_one({"id": assessment_id})
    notice = rider_assessments._assessment_notice(rider, signed, GUARDIAN, signed["signed_at"])
    notice["_id"] = notice["id"]
    store.notifications.insert_one(notice)
    return notice


def prior_audit(store, assessment_id):
    row = audit.build_entry(action=ACTION, barn_id=BARN, resource_type="rider_assessment", resource_id=assessment_id,
                            metadata={"rider_id": "r_minor", "outcome": "sent", "guardians": [GUARDIAN]})
    store.audit_log.insert_one(row)
    return row


def correction(client, row, key, rating):
    return ok(correct(client, row, key, user=REPORTER, reason="Synthetic recorded update", ratings=rate(3, rating)))


@pytest.mark.parametrize("was_closed", [False, True], ids=["previously-open", "previously-closed"])
def test_two_new_holds_preserve_only_an_open_legacy_receipt(client, family, was_closed):
    old_id = ordering.held_correction(client, family)
    held = ordering.held(family, old_id)
    notice = saved_receipt(family, old_id)
    previous = prior_audit(family, old_id) if was_closed else None
    fields = {"released_at": notice["created_at"], "outcome": "sent"} if was_closed else {"released_at": None}
    family.rider_assessment_held_notices.update_one({"_id": held["_id"]}, {
        "$set": fields, "$unset": {"release_receipt_checkpoint": "", "legacy_receipt_source": ""}})
    query = {"action": ACTION, "resource_id": old_id}
    assert list(family.audit_log.find(query)) == ([previous] if was_closed else [])

    old = family.rider_assessments.find_one({"id": old_id})
    third = correction(client, old, "continuity-third", "secure")
    fourth = correction(client, third, "continuity-fourth", "developing")
    assert (third["version"], fourth["version"]) == (3, 4)
    assert third["guardian_link_lapsed"] and fourth["guardian_link_lapsed"]
    # The same-version replay and the regular staff read both recheck this held lineage.
    for _ in range(2):
        assert correction(client, third, "continuity-fourth", "developing")["id"] == fourth["id"]
        ok(client.get("/api/riders/r_minor/assessments", headers=fh(REPORTER)))
        assert ordering.held(family, fourth["id"])["released_at"] is None
        assert family.notifications.find_one({"_id": notice["_id"]}) == notice
        assert deliveries(family, third["id"]) == deliveries(family, fourth["id"]) == []
        rows = list(family.audit_log.find(query))
        assert len(rows) == 1
        saved = rows[0]
        assert saved["metadata"] == {"rider_id": "r_minor", "outcome": "sent", "guardians": [GUARDIAN]}
        if previous is not None:
            assert saved == previous
        previous = saved


def test_adult_closure_after_every_saved_receipt_was_already_accounted(client, family):
    old_id = ordering.held_correction(client, family)
    held = ordering.held(family, old_id)
    notice = saved_receipt(family, old_id)
    previous = prior_audit(family, old_id)
    family.rider_assessment_held_notices.update_one({"_id": held["_id"]}, {"$set": {
        "release_receipt_checkpoint": {"assessment_id": old_id, "version": held["version"], "guardians": [GUARDIAN]}}})
    family.riders.update_one({"id": "r_minor"}, {"$set": {"minor_status": "adult"}})
    family.student_profiles.update_one({"id": "s_minor"}, {"$set": {"minor_status": "adult"}})
    for _ in range(2):
        ok(client.get("/api/riders/r_minor/assessments", headers=fh(REPORTER)))
        rows = list(family.audit_log.find({"action": ACTION, "resource_id": old_id}).sort("_id", 1))
        assert len(rows) == 2
        earlier, closure = rows
        assert earlier == previous
        assert closure["metadata"] == {"rider_id": "r_minor", "outcome": "rider_adult", "guardians": []}
        assert ordering.held(family, old_id)["outcome"] == "rider_adult"
        assert family.notifications.find_one({"_id": notice["_id"]}) == notice
        assert deliveries(family, old_id) == [GUARDIAN]
