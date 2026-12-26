"""Synthetic saved-state acceptance. All inbox receipts come from normal authorized signatures."""
from functools import partial

import pytest

from core import audit, in_app_notices, rider_assessments as assessments
from test_assessment_correction_completion import GUARDIAN, MANAGER, correction, held, original, pre_upgrade_receipt_source, releases
import test_rider_assessment_family as fixtures
from test_rider_assessments import BARN, correct, ok, rate
from test_safeguarding_decision_recovery import close, file_report, restrict_link

db = fixtures.db
family = fixtures.family
_dates_now = fixtures._dates_now

CASE_RELEASE = "safeguarding.guardian_notice_released"


def saved_open_lineage(store, signed, receipt):
    """Saved open hold with a null predecessor marker, predating ordinary writer provenance."""
    assert receipt["event_id"] == signed["id"]
    pre_upgrade_receipt_source(store, signed)
    lineage = signed["lineage_id"]
    store.rider_assessment_held_notices.insert_one({
        "_id": lineage, "id": lineage, "barn_id": BARN, "rider_id": signed["rider_id"],
        "student_profile_id": "s_minor", "assessment_id": signed["id"], "version": signed["version"],
        "held_at": receipt["created_at"], "released_at": None, "legacy_receipt_source": None,
    })


def inbox(store, *versions):
    return list(store.notifications.find({"barn_id": BARN, "event_type": "rider_assessment.corrected",
                                          "event_id": {"$in": [row["id"] for row in versions]}}).sort("_id", 1))


def next_correction(client, previous, key, rating):
    return ok(correct(client, previous, key, user=MANAGER, reason="Synthetic follow-up rating", ratings=rate(3, rating)))


def test_mapped_reporter_failure_builds_a_count_only_system_audit():
    cases = {"synthetic-subject": "synthetic-case", "synthetic-earlier-reporter": "synthetic-case"}
    entry = assessments._failed_notice_audit(
        {"id": "synthetic-signer"}, None, {"barn_id": BARN}, "synthetic-version", "synthetic-earlier-reporter", cases)
    row = audit.build_entry(**entry)
    assert (row["action"], row["resource_type"], row["resource_id"], row["barn_id"]) == (
        "safeguarding.guardian_notice_failed", "safeguarding_report", "synthetic-case", BARN)
    assert row["metadata"] == {"failed": 1}
    assert all(row[key] is None for key in ("actor_user_id", "actor_email", "actor_role", "ip", "user_agent"))


def test_saved_receipt_and_current_inbox_availability_are_accounted_separately(client, family, monkeypatch):
    from core.db import db as app_store

    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    row = original(client)
    fixed = correction(client, row)
    receipt, = inbox(family, fixed)
    assert receipt["user_id"] == GUARDIAN
    saved_open_lineage(family, fixed, receipt)

    # Current synthetic records: the family link stands, but the recipient's own
    # age is unknown and no guardian is recorded for their own inbox.
    family.users.update_one({"id": GUARDIAN}, {"$set": {"minor_status": "unknown"}})
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    rider = family.riders.find_one({"id": fixed["rider_id"], "barn_id": BARN})
    audience = client.portal.call(partial(assessments.guardian_audience, app_store, rider, assessment=True))
    assert audience["reasons"] == {GUARDIAN: None}
    assert in_app_notices._in_effect()
    assert client.portal.call(in_app_notices._decide, app_store, receipt, receipt["id"]) == (True, False, [])
    routing = {"action": "minor_communication.in_app_notice_routed"}
    prior_routing = list(family.audit_log.find(routing))
    for _ in range(2):
        assert correction(client, row)["id"] == fixed["id"]
        parked = held(family, fixed)
        assert parked["released_at"] is None and parked["state"] == assessments.WAITING_NO_GUARDIAN
        assert "completed_notice" not in parked
        assert inbox(family, fixed) == [receipt]
        private, = releases(family, case, CASE_RELEASE)
        assert private["metadata"] == {"outcome": "sent", "guardians": 1}
        assert releases(family, fixed["id"]) == []
        assert list(family.audit_log.find(routing)) == prior_routing


@pytest.mark.parametrize("previously_closed", [False, True], ids=["current-open", "already-closed"])
def test_replacing_a_current_hold_preserves_its_receipt_count_once(client, family, previously_closed):
    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    row = original(client)
    second = correction(client, row)
    receipt, = inbox(family, second)
    assert receipt["user_id"] == GUARDIAN
    saved_open_lineage(family, second, receipt)
    previous = None
    if previously_closed:
        assert correction(client, row)["id"] == second["id"]
        assert held(family, second)["released_at"]
        previous, = releases(family, case, CASE_RELEASE)
    else:
        assert releases(family, case, CASE_RELEASE) == []

    restrict_link(client)
    third = next_correction(client, second, "synthetic-third", "secure")
    fourth = next_correction(client, third, "synthetic-fourth", "developing")
    for _ in range(2):
        assert next_correction(client, third, "synthetic-fourth", "developing")["id"] == fourth["id"]
        assert held(family, fourth)["released_at"] is None
        assert inbox(family, second, third, fourth) == [receipt]
        private, = releases(family, case, CASE_RELEASE)
        assert private["metadata"] == {"outcome": "sent", "guardians": 1}
        assert private["actor_user_id"] is None and releases(family, second["id"]) == []
        if previous is not None:
            assert private == previous
        previous = private


def test_adult_closure_does_not_attribute_an_ordinary_later_signature_to_release(client, family):
    row = original(client)
    second = correction(client, row)
    third = next_correction(client, second, "synthetic-third", "secure")
    receipts = inbox(family, second, third)
    assert sorted((r["event_id"], r["user_id"]) for r in receipts) == sorted(
        [(second["id"], GUARDIAN), (third["id"], GUARDIAN)])
    # Historical snapshot: the open source is v2. The latest signed v3 and its
    # actual inbox receipt survive independently of the held row.
    saved_open_lineage(family, second, next(r for r in receipts if r["event_id"] == second["id"]))
    family.riders.update_one({"id": "r_minor"}, {"$set": {"minor_status": "adult"}})
    family.student_profiles.update_one({"id": "s_minor"}, {"$set": {"minor_status": "adult"}})
    fixtures._tia_pays(family, "minor_ra")  # and takes over the billing: their guardians stop

    prior = None
    for _ in range(2):
        ok(client.get("/api/riders/r_minor/assessments", headers=fixtures.fh(MANAGER)))
        assert held(family, second)["outcome"] == "rider_adult"
        saved = [releases(family, version["id"]) for version in (second, third)]
        assert [uid for entry in saved[0] for uid in entry["metadata"]["guardians"]] == [GUARDIAN]
        # The later inbox row was written by ordinary signing before this hold existed.
        assert saved[1] == []
        assert sum(entry["metadata"]["outcome"] == "rider_adult" for rows in saved for entry in rows) == 1
        assert inbox(family, second, third) == receipts
        if prior is not None:
            assert saved == prior
        prior = saved


@pytest.mark.parametrize("outcome", ["held", "failed"])
def test_corrected_notice_uses_whole_case_system_audit(client, family, monkeypatch, outcome):
    from test_safeguarding_decision_recovery import appoint

    row = original(client)
    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    reporter, nonparty = "stranger_ra", "payer_ra"
    for uid in (reporter, nonparty):
        appoint(client, uid)
    family.safeguarding_reports.insert_one({
        "id": "synthetic-earlier-filing", "barn_id": BARN, "student_profile_id": "s_minor",
        "about_user_id": GUARDIAN, "reported_by_user_id": reporter, "guardian_notice_exception": False,
        "status": "closed", "outcome": "withdrawn", "created_at": "2025-01-01T00:00:00Z"})
    family.users.update_one({"id": nonparty}, {"$set": {"account_status": "suspended"}})
    if outcome == "held":
        family.users.update_one({"id": reporter}, {"$set": {"account_status": "suspended"}})
    else:
        deliver = assessments._deliver_assessment_notice

        async def synthetic_inbox(store, notice):
            if notice["user_id"] == reporter:
                raise RuntimeError("Synthetic inbox unavailable")
            return await deliver(store, notice)

        monkeypatch.setattr(assessments, "_deliver_assessment_notice", synthetic_inbox)

    write = audit.record
    private_action = "safeguarding.guardian_notice_" + outcome
    ordinary_action = "rider_assessment.guardian_notice_skipped"

    async def checked_write(**entry):
        if "guardian_notice_" in entry["action"]:
            # Only these two projections are approved for this invented fixture.
            assert not entry.get("user") and not entry.get("request")
            if entry["action"] == private_action:
                assert entry["resource_id"] == case and entry["metadata"] == {outcome: 1}
            else:
                assert entry["action"] == ordinary_action
                assert entry["metadata"] == {"guardian_user_id": nonparty, "reason": "account_unavailable"}
        await write(**entry)

    monkeypatch.setattr(audit, "record", checked_write)
    fixed = correction(client, row)
    private, = releases(family, case, private_action)
    other, = releases(family, fixed["id"], ordinary_action)
    assert private["metadata"] == {outcome: 1} and private["actor_user_id"] is None
    assert other["metadata"]["guardian_user_id"] == nonparty and other["actor_user_id"] is None
    signed, = releases(family, fixed["id"], "rider_assessment.corrected")
    assert signed["actor_user_id"] == MANAGER
    # Both the skip and the partial write failure preserve the one successful ordinary delivery.
    receipt, = inbox(family, fixed)
    assert receipt["user_id"] == GUARDIAN
    assert family.rider_assessments.find_one({"id": fixed["id"]})["ordinary_notice_recipients"] == [GUARDIAN]


def waiting_second_version(client, family):
    from test_safeguarding_decision_recovery import lift_link
    row = original(client)
    restrict_link(client)
    second = correction(client, row)
    assert held(family, second)["released_at"] is None
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "suspended"}})
    lift_link(client)
    assert held(family, second)["state"] == assessments.WAITING_NO_GUARDIAN
    return second


def test_superseding_release_counts_only_the_recipient_it_reached(client, family):
    from test_safeguarding_decision_recovery import appoint

    second = waiting_second_version(client, family)
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "active"}})
    third = next_correction(client, second, "synthetic-third", "secure")
    signed_receipt, = inbox(family, third)
    assert signed_receipt["user_id"] == GUARDIAN
    assert held(family, second)["released_at"] is None and releases(family, third["id"]) == []
    appoint(client, "stranger_ra")
    receipts = inbox(family, third)
    assert signed_receipt in receipts and sorted(row["user_id"] for row in receipts) == [GUARDIAN, "stranger_ra"]
    released, = releases(family, third["id"])
    assert released["metadata"] == {"rider_id": "r_minor", "outcome": "superseded", "guardians": ["stranger_ra"]}
    assert held(family, second)["outcome"] == "superseded"


def test_adulthood_preserves_an_actual_superseding_release(client, family, monkeypatch):
    from core.db import db as app_store
    from test_safeguarding_decision_recovery import appoint

    second = waiting_second_version(client, family)
    third = next_correction(client, second, "synthetic-later-version", "secure")
    assert inbox(family, second, third) == []

    other = "stranger_ra"
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "active"}})
    write = in_app_notices.update_one

    async def one_available_inbox(store, query, update, **options):
        notice = update.get("$setOnInsert", {})
        if (notice.get("user_id"), notice.get("event_id")) == (other, third["id"]):
            raise RuntimeError("Synthetic inbox unavailable")
        return await write(store, query, update, **options)

    with monkeypatch.context() as patch:
        patch.setattr(in_app_notices, "update_one", one_available_inbox)
        appoint(client, other)  # The postcommit release now has two eligible recipients.
    receipt, = inbox(family, second, third)
    assert (receipt["event_id"], receipt["user_id"]) == (third["id"], GUARDIAN)
    assert held(family, second)["released_at"] is None
    assert "completed_notice" not in held(family, second)
    actual, = releases(family, third["id"])
    assert actual["metadata"] == {"rider_id": "r_minor", "outcome": "superseded", "guardians": [GUARDIAN]}

    family.riders.update_one({"id": "r_minor"}, {"$set": {"minor_status": "adult"}})
    family.student_profiles.update_one({"id": "s_minor"}, {"$set": {"minor_status": "adult"}})
    fixtures._tia_pays(family, "minor_ra")  # and takes over the billing: their guardians stop
    actor = family.users.find_one({"id": MANAGER}, {"_id": 0})
    for expected in (1, 0):
        assert client.portal.call(assessments.release_held_notices_for_guardian, app_store, actor, GUARDIAN) == expected
        ok(client.get("/api/riders/r_minor/assessments", headers=fixtures.fh(MANAGER)))
        assert held(family, second)["outcome"] == "rider_adult"
        assert "completed_notice" not in held(family, second)
        assert releases(family, third["id"]) == [actual] and inbox(family, second, third) == [receipt]
        closure, = releases(family, second["id"])
        assert closure["metadata"] == {"rider_id": "r_minor", "outcome": "rider_adult", "guardians": []}
