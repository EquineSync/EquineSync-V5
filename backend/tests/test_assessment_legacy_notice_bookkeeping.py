"""Positive synthetic upgrade and completed-release bookkeeping."""
from datetime import datetime, timedelta, timezone
from functools import partial

import pytest

from core import rider_assessments as assessments
from core.db import db as app_store
import test_rider_assessment_family as fixtures
from test_assessment_correction_completion import GUARDIAN, MANAGER, correction, held, original, releases
from test_assessment_saved_receipt_bookkeeping import inbox
from test_rider_assessments import BARN, ok, rate, record
from test_safeguarding_decision_recovery import appoint, close, file_report, lift_link, restrict_link

db = fixtures.db
family = fixtures.family
_dates_now = fixtures._dates_now


def initial_link_and_assessment(client):
    link = ok(client.put("/api/rider-profile-links/r_unlinked", headers=fixtures.fh(MANAGER), json={
        "student_profile_id": "s_minor", "expected_version": 0, "request_id": "synthetic-initial-link"}))
    assert link["version"] == 1
    return ok(record(client, "synthetic-linked-assessment", rider="r_unlinked", user=MANAGER))


def pre_upgrade_version(store, signed):
    # Retain the actual signed instant in a different offset, as well as its stored version and lineage.
    stamp = datetime.fromisoformat(signed["signed_at"]).astimezone(timezone(-timedelta(hours=10)))
    key = {"id": signed["id"], "lineage_id": signed["lineage_id"], "version": signed["version"],
           "barn_id": BARN, "rider_id": signed["rider_id"]}
    store.rider_assessments.update_one(key, {"$unset": {"notice_student_profile_id": ""},
                                             "$set": {"signed_at": stamp.isoformat()}})
    assert "notice_student_profile_id" not in store.rider_assessments.find_one(key)


def sign_version(client, store, previous, key="synthetic-correction", rating="developing"):
    actor = store.users.find_one({"id": MANAGER}, {"_id": 0})
    body = {"request_id": key, "version": previous["version"], "reason": "Synthetic rating review",
            "ratings": rate(3, rating)}
    signed, fresh = client.portal.call(assessments.correct, app_store, actor, previous["id"], body)
    assert fresh
    return signed, partial(assessments.notify_guardians, app_store, actor, signed)


def test_initial_link_supports_pre_upgrade_unparked_replay_and_private_receipt_count(client, family):
    row = initial_link_and_assessment(client)
    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    fixed, _ = sign_version(client, family, row)
    pre_upgrade_version(family, fixed)
    assert inbox(family, fixed) == [] and held(family, fixed) is None
    assert correction(client, row)["id"] == fixed["id"]
    receipt, = inbox(family, fixed)
    assert receipt["user_id"] == GUARDIAN and held(family, fixed) is None
    restrict_link(client)
    for _ in range(2):
        assert correction(client, row)["id"] == fixed["id"]
        assert held(family, fixed)["release_receipt_checkpoint"]["student_profile_id"] == "s_minor"
        private, = releases(family, case, "safeguarding.guardian_notice_released")
        assert private["metadata"] == {"outcome": "sent", "guardians": 1} and private["actor_user_id"] is None
        assert releases(family, fixed["id"]) == [] and inbox(family, fixed) == [receipt]


@pytest.mark.parametrize("superseded", [False, True], ids=["parked", "superseding"])
def test_initial_link_releases_the_latest_pre_upgrade_version_once(client, family, superseded):
    row = initial_link_and_assessment(client)
    restrict_link(client)
    fixed = correction(client, row)
    pre_upgrade_version(family, fixed)
    latest = fixed
    if superseded:
        latest, _ = sign_version(client, family, fixed, key="synthetic-follow-up", rating="secure")
        pre_upgrade_version(family, latest)
    assert held(family, fixed)["released_at"] is None and inbox(family, fixed, latest) == []
    lift_link(client)
    for _ in range(2):
        ok(client.get("/api/riders/r_unlinked/assessments", headers=fixtures.fh(MANAGER)))
        outcome = "superseded" if superseded else "sent"
        assert held(family, fixed)["outcome"] == outcome
        receipt, = inbox(family, fixed, latest)
        assert (receipt["event_id"], receipt["user_id"]) == (latest["id"], GUARDIAN)
        entry, = releases(family, latest["id"])
        assert entry["metadata"] == {"rider_id": "r_unlinked", "outcome": outcome, "guardians": [GUARDIAN]}


@pytest.mark.parametrize("advance", [False, True], ids=["closed", "advanced"])
def test_fresh_skip_is_recorded_once_after_completed_delivery(client, family, advance):
    row = original(client)
    case = file_report(client)["id"]
    restrict_link(client)
    signed, notify = sign_version(client, family, row)
    client.portal.call(partial(notify, fresh=False))
    assert held(family, signed)["released_at"] is None
    other = "stranger_ra"
    appoint(client, other)
    assert held(family, signed)["outcome"] == "sent"
    receipt, = inbox(family, signed)
    assert receipt["user_id"] == other
    released, = releases(family, signed["id"])
    assert released["metadata"]["guardians"] == [other]

    if advance:
        link = family.guardian_links.find_one({"guardian_user_id": other, "student_profile_id": "s_minor"})
        ok(client.post(f"/api/student-profiles/s_minor/guardian-links/{link['id']}/restrict",
                       headers=fixtures.fh(MANAGER), json={"restricted_scopes": ["COMMUNICATION"],
                                                          "reason": "Synthetic temporary restriction"}))
        later, notify_later = sign_version(client, family, signed, key="synthetic-follow-up", rating="secure")
        client.portal.call(partial(notify_later, fresh=False))
        assert held(family, later)["released_at"] is None

    hold_query = {"_id": signed["lineage_id"]}
    stored = family.rider_assessment_held_notices.find_one(hold_query)
    action = "safeguarding.guardian_notice_held"
    client.portal.call(partial(notify, fresh=False))
    assert releases(family, case, action) == []
    for fresh in (True, False, True):
        client.portal.call(partial(notify, fresh=fresh))
        skipped, = releases(family, case, action)
        assert skipped["metadata"] == {"held": 1} and skipped["actor_user_id"] is None
        assert family.rider_assessment_held_notices.find_one(hold_query) == stored
        assert inbox(family, signed) == [receipt] and releases(family, signed["id"]) == [released]
