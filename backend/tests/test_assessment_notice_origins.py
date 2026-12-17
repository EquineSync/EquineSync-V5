"""Positive, synthetic assessment notice origin and transaction bookkeeping."""
from functools import partial

from core import rider_assessments as assessments
from core.db import db as app_store
from test_assessment_correction_completion import GUARDIAN, MANAGER, correction, original, releases
from test_assessment_saved_receipt_bookkeeping import inbox, next_correction
import test_rider_assessment_family as fixtures
from test_rider_assessments import BARN, ok, rate
from test_safeguarding_decision_recovery import file_report, restrict_link

db = fixtures.db
family = fixtures.family
_dates_now = fixtures._dates_now


def reassign(client, student, revision):
    return ok(client.put("/api/rider-profile-links/r_minor", headers=fixtures.fh(MANAGER), json={
        "student_profile_id": student, "expected_version": revision, "request_id": f"synthetic-reassignment-{revision}"}))


def test_correction_origin_survives_profile_changes_without_entering_public_rows(client, family):
    row = original(client)
    fixed = correction(client, row)
    receipt, = inbox(family, fixed)
    family.student_profiles.insert_one({"id": "synthetic-student", "barn_id": BARN, "minor_status": "minor_13_to_17"})
    for revision, student in enumerate(("synthetic-student", "s_minor")):
        reassign(client, student, revision)
        source = family.rider_assessments.find_one({"id": fixed["id"]})
        assert source["notice_student_profile_id"] == "s_minor"
    assert "notice_student_profile_id" not in fixed and "notice_student_profile_id" not in receipt
    assert inbox(family, fixed) == [receipt]


def test_new_students_held_version_completes_for_its_verified_guardian(client, family):
    row = original(client)
    restrict_link(client)
    old = correction(client, row)
    old_hold = family.rider_assessment_held_notices.find_one({"assessment_id": old["id"]})
    assert old_hold["student_profile_id"] == "s_minor" and old_hold["released_at"] is None
    student = "synthetic-student"
    family.student_profiles.insert_one({"id": student, "barn_id": BARN, "minor_status": "minor_13_to_17"})
    reassign(client, student, 0)
    new = next_correction(client, old, "synthetic-new-student-version", "secure")
    query = {"assessment_id": new["id"], "barn_id": BARN, "rider_id": "r_minor", "student_profile_id": student}
    assert family.rider_assessment_held_notices.count_documents({**query, "released_at": None}) == 1
    assert inbox(family, old, new) == []
    ok(client.post(f"/api/student-profiles/{student}/guardian-links", headers=fixtures.fh(MANAGER),
                   json={"guardian_user_id": "stranger_ra", "relationship": "parent"}))
    assert family.rider_assessment_held_notices.find_one(query)["released_at"]
    receipt, = inbox(family, old, new)
    assert (receipt["event_id"], receipt["user_id"]) == (new["id"], "stranger_ra")
    assert next_correction(client, old, "synthetic-new-student-version", "secure") == new
    assert inbox(family, old, new) == [receipt]


def test_current_c47_age_source_is_fenced_for_a_new_correction(client, family, monkeypatch):
    from core import student_contact_authority as authority

    row = original(client)
    family.riders.insert_one({"id": "synthetic-recipient-rider", "user_id": GUARDIAN, "barn_id": BARN,
                              "minor_status": "adult"})
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    observed = []
    fence = authority.fence

    async def observe(store, collection, source):
        if collection == "riders" and source["id"] == "synthetic-recipient-rider":
            observed.append(store.session.in_transaction)
        await fence(store, collection, source)

    monkeypatch.setattr(authority, "fence", observe)
    fixed = correction(client, row)
    assert observed == [True]
    receipt, = inbox(family, fixed)
    assert receipt["user_id"] == GUARDIAN


def test_fresh_notice_accounts_for_skips_on_a_stored_open_hold(client, family):
    row = original(client)
    case = file_report(client)["id"]
    actor = family.users.find_one({"id": MANAGER}, {"_id": 0})
    body = {"request_id": "synthetic-stored-version", "version": row["version"],
            "reason": "Synthetic rating review", "ratings": rate(3, "developing")}
    signed, fresh = client.portal.call(assessments.correct, app_store, actor, row["id"], body)
    assert fresh and not signed.get("guardian_link_lapsed")
    restrict_link(client)  # This passive replay parks a genuine post-signature lapse.
    notify = partial(assessments.notify_guardians, app_store, actor, signed)
    client.portal.call(partial(notify, fresh=False))
    query = {"assessment_id": signed["id"], "released_at": None}
    assert family.rider_assessment_held_notices.count_documents(query) == 1
    action = "safeguarding.guardian_notice_held"
    assert releases(family, case, action) == []
    client.portal.call(partial(notify, fresh=True))
    client.portal.call(partial(notify, fresh=False))
    entry, = releases(family, case, action)
    assert entry["metadata"] == {"held": 1} and entry["actor_user_id"] is None
    assert family.rider_assessment_held_notices.count_documents(query) == 1
    assert inbox(family, signed) == []
