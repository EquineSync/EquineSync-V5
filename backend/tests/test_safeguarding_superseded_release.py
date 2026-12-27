"""A later signed correction cannot erase the release evidence for a partially delivered version."""
import uuid

from pymongo.errors import OperationFailure

import test_safeguarding_release_ordering as ordering
from core import in_app_notices
from privileged_session_support import establish_privileged_session
from test_rider_assessments import BARN, correct, ok, rate
from test_safeguarding_decision_recovery import (
    DETAILS, GUARDIAN, LEAD, NOTE, REPORTER, appoint, assert_reporter_privacy, check_audit,
    close, deliveries, lift_link, sweep,
)

db = ordering.db
family = ordering.family
_dates_now = ordering._dates_now
SECOND = ordering.SECOND


def test_superseded_partial_release_keeps_the_original_case_count(client, family, monkeypatch):
    case = ordering.full_case(client, family)
    v2_id = ordering.held_correction(client, family)
    v2 = family.rider_assessments.find_one({"id": v2_id})
    v1 = family.rider_assessments.find_one({"id": v2["corrects_id"]})
    assert v2["version"] == 2 and v2["lineage_id"] == v1["id"]
    lift_link(client)

    write = in_app_notices.update_one
    failed_versions = set()

    async def fail_second_inbox(store, query, changes, **kwargs):
        notice = changes.get("$setOnInsert", {})
        if (notice.get("user_id"), notice.get("event_type"), notice.get("link")) == (
            SECOND, "rider_assessment.corrected", "/my-assessments/r_minor"
        ):
            failed_versions.add(notice["event_id"])
            raise OperationFailure("Synthetic second inbox unavailable")
        return await write(store, query, changes, **kwargs)

    def sign_third():
        return ok(correct(client, v2, "superseded-third", user=REPORTER,
                          reason="Synthetic reassessment of the rating", ratings=rate(3, "secure")))

    private_query = {"action": "safeguarding.guardian_notice_released", "resource_id": case}
    with monkeypatch.context() as patch:
        patch.setattr(in_app_notices, "update_one", fail_second_inbox)
        appoint(client, SECOND)
        assert deliveries(family, v2_id) == [] and not family.audit_log.find_one(private_query)
        ok(close(client, case, "withdrawn"))
        assert deliveries(family, v2_id) == [GUARDIAN]
        assert ordering.held(family, v2_id)["released_at"] is None
        first_receipt = family.notifications.find_one({"event_id": v2_id, "user_id": GUARDIAN})
        headers = {"Authorization": "Bearer " + establish_privileged_session(family, LEAD, barn_id=BARN)}
        # G6: the suspension runs under the action runner, which needs the action's own key
        ok(client.post(f"/api/admin/portal/users/{GUARDIAN}/suspend",
                       headers={**headers, "Idempotency-Key": "superseded-suspend-" + uuid.uuid4().hex[:12]}))
        assert family.users.find_one({"id": GUARDIAN})["account_status"] == "suspended"

        # The same inbox remains unavailable through signing. A stored v3 receipt after the sweep
        # therefore proves actual release delivery, even though signing also has a notification path.
        v3 = sign_third()
        assert failed_versions == {v2_id, v3["id"]}
        assert deliveries(family, v3["id"]) == [] and deliveries(family, v2_id) == [GUARDIAN]
    assert (v3["corrects_id"], v3["lineage_id"], v3["version"]) == (v2_id, v1["id"], 3)
    assert v3["assessor_basis"] == "management" and not v3.get("guardian_link_lapsed")
    assert sweep(client)["failed"] == 0
    assert family.rider_assessment_held_notices.find_one({"_id": v1["id"]})["outcome"] == "superseded"

    versions = [v2_id, v3["id"]]
    signing_query = {"action": "rider_assessment.corrected", "resource_id": {"$in": versions}}
    ordinary_query = {"action": "rider_assessment.guardian_notice_released", "resource_id": {"$in": versions}}
    evidence = {"$or": [signing_query, ordinary_query, private_query]}
    audits_before_replay = list(family.audit_log.find(evidence).sort("_id", 1))
    close_audit = check_audit(family, case, "close")

    def inbox():
        return list(family.notifications.find({"event_id": {"$in": [v1["id"], *versions]}}).sort("_id", 1))

    receipts = inbox()
    assert sorted((n["event_id"], n["user_id"]) for n in receipts) == sorted([(v2_id, GUARDIAN), (v3["id"], SECOND)])
    assert first_receipt in receipts
    assert all(n["barn_id"] == BARN and n["event_type"] == "rider_assessment.corrected"
               and n["link"] == "/my-assessments/r_minor" for n in receipts)
    assert all(value not in str(receipts) for value in (case, DETAILS, NOTE, LEAD, REPORTER))

    # Replay both original manager requests and let independent recovery run again.
    again = ok(correct(client, v1, v2["create_request_id"], user=REPORTER,
                       reason=v2["correction_reason"], ratings=rate(3, "developing")))
    assert again["id"] == v2_id and sign_third()["id"] == v3["id"]
    for _ in range(2):
        assert sweep(client)["failed"] == 0
        assert inbox() == receipts and list(family.audit_log.find(evidence).sort("_id", 1)) == audits_before_replay
    assert check_audit(family, case, "close") == close_audit
    assert_reporter_privacy(client, case)

    # The manager signed twice. Only the newest version reached SECOND on this lineage.
    signed = list(family.audit_log.find(signing_query).sort("metadata.version", 1))
    assert [(a["resource_id"], a["metadata"]["version"], a["actor_user_id"]) for a in signed] == [
        (v2_id, 2, REPORTER), (v3["id"], 3, REPORTER)]
    ordinary, = family.audit_log.find(ordinary_query)
    assert ordinary["resource_id"] == v3["id"]
    assert ordinary["metadata"] == {"rider_id": "r_minor", "outcome": "superseded", "guardians": [SECOND]}
    assert all(value not in str(ordinary) for value in (GUARDIAN, case, DETAILS, NOTE))

    # GUARDIAN's only actual receipt was v2. The private row may have been written by any release
    # attempt, including the partial one. Its public fields must never identify the assessment or recipient.
    private = list(family.audit_log.find(private_query))
    assert len(private) == 1, "Missing or repeated private release count for the delivered version 2 receipt"
    row = private[0]
    assert row["barn_id"] == BARN and row["resource_type"] == "safeguarding_report"
    assert not row.get("actor_user_id") and row["metadata"] == {"outcome": "sent", "guardians": 1}
    assert all(value not in str(row) for value in (
        GUARDIAN, SECOND, REPORTER, LEAD, "s_minor", "r_minor", v1["id"], *versions, DETAILS, NOTE))
