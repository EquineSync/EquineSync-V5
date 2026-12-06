"""Positive synthetic upgrade and completed-release bookkeeping."""
from functools import partial
from unittest.mock import AsyncMock, patch

import pytest

from core import rider_assessments as assessments
from core.db import db as app_store
import test_rider_assessment_family as fixtures
from test_assessment_correction_completion import GUARDIAN, MANAGER, correction, held, original, releases
from test_assessment_saved_receipt_bookkeeping import inbox, saved_open_lineage
from test_rider_assessments import BARN, correct, ok, rate, record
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
    # A synthetic compatibility snapshot of the old storage shape, with the real version and signed instant.
    key = {"id": signed["id"], "lineage_id": signed["lineage_id"], "version": signed["version"],
           "barn_id": BARN, "rider_id": signed["rider_id"]}
    absent = {"notice_student_profile_id": "", "ordinary_notice_recipients": "", "notice_latest_only": "",
              "notice_callback_claimed": ""}
    store.rider_assessments.update_one(key, {"$unset": absent})
    assert absent.keys().isdisjoint(store.rider_assessments.find_one(key))


def sign_version(client, store, previous, key="synthetic-correction", rating="developing"):
    actor = store.users.find_one({"id": MANAGER}, {"_id": 0})
    body = {"request_id": key, "version": previous["version"], "reason": "Synthetic rating review",
            "ratings": rate(3, rating)}
    signed, fresh = client.portal.call(assessments.correct, app_store, actor, previous["id"], body)
    assert fresh
    return signed, partial(assessments.notify_guardians, app_store, actor, signed)


def deferred_eligibility_hook():
    """Arrange a committed link change before the ordinary callback under test gets its first turn."""
    return patch("routes.student_guardians._release_held_assessment_notices", new_callable=AsyncMock)


def test_initial_link_does_not_attribute_an_unmarked_signatures_receipt(client, family):
    row = initial_link_and_assessment(client)
    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    fixed = correction(client, row)
    receipt, = inbox(family, fixed)
    assert receipt["user_id"] == GUARDIAN
    pre_upgrade_version(family, fixed)
    rider = family.riders.find_one({"id": row["rider_id"], "barn_id": BARN})
    signed = family.rider_assessments.find_one({"id": fixed["id"]})
    resolve = partial(assessments._notice_student, app_store, rider, signed)
    assert client.portal.call(partial(resolve, None, for_delivery=True)) is None
    assert correction(client, row)["id"] == fixed["id"] and held(family, fixed) is None

    saved_open_lineage(family, fixed, receipt)
    parked = held(family, fixed)
    assert client.portal.call(resolve, parked) is None
    assert client.portal.call(partial(resolve, parked, for_delivery=True)) == "s_minor"
    for _ in range(2):
        ok(client.get("/api/riders/r_unlinked/assessments", headers=fixtures.fh(MANAGER)))
        count, = list(family.rider_assessment_unattributed_receipt_counts.find({"_id.assessment_id": fixed["id"]}))
        assert count["guardians"] == 1 and held(family, fixed)["outcome"] == "sent"
        assert releases(family, case, "safeguarding.guardian_notice_released") == []
        assert releases(family, fixed["id"]) == [] and inbox(family, fixed) == [receipt]


@pytest.mark.parametrize("superseded", [False, True], ids=["exact-parked-target", "marked-successor"])
def test_release_uses_the_exact_parked_target_or_a_bound_successor(client, family, superseded):
    row = initial_link_and_assessment(client)
    restrict_link(client)
    fixed = correction(client, row)
    pre_upgrade_version(family, fixed)
    latest = fixed
    if superseded:
        latest, _ = sign_version(client, family, fixed, key="synthetic-follow-up", rating="secure")
        signed = family.rider_assessments.find_one({"id": latest["id"]})
        assert signed["notice_student_profile_id"] == "s_minor"
        # Compare the old version shape at the resolver only. Keep the actually signed successor intact.
        del signed["notice_student_profile_id"]
        rider = family.riders.find_one({"id": row["rider_id"], "barn_id": BARN})
        resolve = partial(assessments._notice_student, app_store, rider, signed, held(family, fixed), for_delivery=True)
        assert client.portal.call(resolve) is None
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
    signed, notify = sign_version(client, family, row)
    assert not signed.get("guardian_link_lapsed")
    restrict_link(client)  # The link lapses after signing, so this replay can park without claiming fresh work.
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
        later, notify_later = sign_version(client, family, signed, key="synthetic-follow-up", rating="secure")
        assert not later.get("guardian_link_lapsed")
        link = family.guardian_links.find_one({"guardian_user_id": other, "student_profile_id": "s_minor"})
        ok(client.post(f"/api/student-profiles/s_minor/guardian-links/{link['id']}/restrict",
                       headers=fixtures.fh(MANAGER), json={"restricted_scopes": ["COMMUNICATION"],
                                                          "reason": "Synthetic temporary restriction"}))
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


@pytest.mark.parametrize("told", [GUARDIAN, "stranger_ra"], ids=["case-receipt", "ordinary-receipt"])
def test_fresh_unparked_skip_excludes_the_existing_inbox(client, family, told):
    row = original(client)
    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    appoint(client, "stranger_ra")
    skipped = "stranger_ra" if told == GUARDIAN else GUARDIAN
    family.users.update_one({"id": skipped}, {"$set": {"account_status": "suspended"}})
    signed, notify = sign_version(client, family, row)
    client.portal.call(partial(notify, fresh=False))
    receipt, = inbox(family, signed)
    assert receipt["user_id"] == told and held(family, signed) is None
    family.users.update_one({"id": told}, {"$set": {"account_status": "suspended"}})
    private = "safeguarding.guardian_notice_held"
    ordinary = "rider_assessment.guardian_notice_skipped"
    for fresh, expected in ((False, False), (True, True), (False, True), (True, True)):
        client.portal.call(partial(notify, fresh=fresh))
        claimed = family.rider_assessments.find_one({"id": signed["id"]}).get("notice_skips_recorded", False)
        assert claimed is expected
        expected_private = [{"held": 1}] if expected and skipped == GUARDIAN else []
        expected_ordinary = ([{"guardian_user_id": skipped, "reason": "account_unavailable"}]
                             if expected and skipped != GUARDIAN else [])
        assert [r["metadata"] for r in releases(family, case, private)] == expected_private
        assert [r["metadata"] for r in releases(family, signed["id"], ordinary)] == expected_ordinary
        assert inbox(family, signed) == [receipt] and held(family, signed) is None


def test_official_correction_insert_and_newest_release_use_the_rider_fence(client, family, monkeypatch):
    from core import student_contact_authority
    from motor.motor_asyncio import AsyncIOMotorCollection

    row = original(client)
    restrict_link(client)
    fence = student_contact_authority.fence
    insert = AsyncIOMotorCollection.insert_one
    update = AsyncIOMotorCollection.update_one
    rider_key = family.riders.find_one({"id": row["rider_id"]})["_id"]
    fenced, inserts, notices = [], [], []

    async def observe_fence(store, collection, source):
        await fence(store, collection, source)
        if collection == "riders" and source["_id"] == rider_key and store.session.in_transaction:
            fenced.append(store.session)

    async def observe_insert(collection, doc, *args, **kwargs):
        if collection.name == assessments.ASSESSMENTS and doc["lineage_id"] == row["id"]:
            inserts.append((doc["version"], kwargs.get("session") in fenced))
        return await insert(collection, doc, *args, **kwargs)

    async def observe_notice(collection, query, change, *args, **kwargs):
        notice = change.get("$setOnInsert", {}) if isinstance(change, dict) else {}
        if collection.name == "notifications" and notice.get("event_type") == "rider_assessment.corrected":
            notices.append((notice["event_id"], kwargs.get("session") in fenced))
        return await update(collection, query, change, *args, **kwargs)

    monkeypatch.setattr(student_contact_authority, "fence", observe_fence)
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", observe_insert)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", observe_notice)
    second = correction(client, row)
    third, _ = sign_version(client, family, second, key="synthetic-newest", rating="secure")
    lift_link(client)
    for _ in range(2):
        replay = ok(correct(client, second, "synthetic-newest", user=MANAGER, reason="Synthetic rating review",
                            ratings=rate(3, "secure")))
        assert replay == third
        assert held(family, second)["outcome"] == "superseded"
        receipt, = inbox(family, second, third)
        assert (receipt["event_id"], receipt["user_id"]) == (third["id"], GUARDIAN)
    stale = correct(client, second, "synthetic-new-request", user=MANAGER, reason="Synthetic rating review",
                    ratings=rate(3, "secure"))
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "assessment_changed"
    assert inserts == [(2, True), (3, True)] and notices == [(third["id"], True)]


def test_unmarked_exact_target_releases_after_return_to_the_same_student(client, family):
    from test_assessment_notice_origins import reassign

    row = original(client)
    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    signed = correction(client, row)
    first, = inbox(family, signed)
    assert first["user_id"] == GUARDIAN
    pre_upgrade_version(family, signed)
    saved_open_lineage(family, signed, first)
    parked = held(family, signed)

    other_student = "synthetic-other-student"
    family.student_profiles.insert_one({"id": other_student, "barn_id": BARN, "minor_status": "minor_13_to_17"})
    assert reassign(client, other_student, 0)["version"] == 1
    source = family.rider_assessments.find_one({"id": signed["id"]})
    rider_key = {"id": row["rider_id"], "barn_id": BARN}
    away = family.riders.find_one(rider_key)
    assert client.portal.call(partial(assessments._notice_student, app_store, away, source, parked,
                                      for_delivery=True)) is None
    appoint(client, "stranger_ra")  # A verified guardian of the recorded target student.
    assert reassign(client, "s_minor", 1)["version"] == 2
    current = family.riders.find_one(rider_key)
    assert client.portal.call(assessments._notice_student, app_store, current, source, parked) is None
    for _ in range(2):
        ok(client.get("/api/riders/r_minor/assessments", headers=fixtures.fh(MANAGER)))
        assert held(family, signed)["outcome"] == "sent"
        assert held(family, signed)["release_receipt_checkpoint"]["student_profile_id"] is None
        receipts = inbox(family, signed)
        assert first in receipts and sorted(r["user_id"] for r in receipts) == [GUARDIAN, "stranger_ra"]
        private, = list(family.rider_assessment_unattributed_receipt_counts.find({"_id.assessment_id": signed["id"]}))
        assert private["guardians"] == 1 and releases(family, case, "safeguarding.guardian_notice_released") == []
        actual, = releases(family, signed["id"])
        assert actual["metadata"] == {"rider_id": row["rider_id"], "outcome": "sent", "guardians": ["stranger_ra"]}


def test_release_completes_the_actual_version_using_ordinary_signing_receipts(client, family):
    from test_assessment_saved_receipt_bookkeeping import next_correction, waiting_second_version

    second = waiting_second_version(client, family)
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "active"}})
    middle = next_correction(client, second, "synthetic-intermediate", "secure")
    latest, fresh_callback = sign_version(client, family, middle, key="synthetic-latest")

    def replay_latest():
        return ok(correct(client, middle, "synthetic-latest", user=MANAGER, reason="Synthetic rating review",
                          ratings=rate(3, "developing")))

    assert replay_latest() == latest
    before = inbox(family, second, middle, latest)
    assert {(r["event_id"], r["user_id"]) for r in before} == {(v["id"], GUARDIAN) for v in (middle, latest)}
    assert len(before) == 2 and held(family, second)["released_at"] is None
    restrict_link(client)
    lift_link(client)
    closed = held(family, second)
    assert closed["outcome"] == "superseded" and closed["released_at"]
    assert closed["completed_notice"] == {"assessment_id": latest["id"], "version": latest["version"]}
    assert not closed.get("release_receipt_checkpoint") and releases(family, latest["id"]) == []

    restrict_link(client)
    for _ in range(2):
        assert replay_latest() == latest
        assert next_correction(client, second, "synthetic-intermediate", "secure") == middle
        assert held(family, second) == closed
        assert releases(family, middle["id"]) == releases(family, latest["id"]) == []
    # A new eligible guardian can read the assessment. An already settled notice stays settled.
    appoint(client, "stranger_ra")
    assert replay_latest() == latest
    client.portal.call(partial(fresh_callback, fresh=True))
    assert held(family, second) == closed and inbox(family, second, middle, latest) == before
    assert releases(family, latest["id"], "rider_assessment.guardian_notice_skipped") == []

    link = family.guardian_links.find_one({"student_profile_id": "s_minor", "guardian_user_id": "stranger_ra"})
    ok(client.post(f"/api/student-profiles/s_minor/guardian-links/{link['id']}/restrict", headers=fixtures.fh(MANAGER),
                   json={"restricted_scopes": ["COMMUNICATION"], "reason": "Synthetic notice review"}))
    for fresh in (True, False, True):
        client.portal.call(partial(fresh_callback, fresh=fresh))
        skipped, = releases(family, latest["id"], "rider_assessment.guardian_notice_skipped")
        assert skipped["metadata"]["guardian_user_id"] == "stranger_ra"
        assert held(family, second) == closed and inbox(family, second, middle, latest) == before
    later = next_correction(client, latest, "synthetic-follow-up-work", "secure")
    pending = held(family, later)
    assert pending["released_at"] is None and "completed_notice" not in pending
    lift_link(client)
    assert held(family, later)["completed_notice"] == {"assessment_id": later["id"], "version": later["version"]}
    receipt, = inbox(family, later)
    assert receipt["user_id"] == GUARDIAN


@pytest.mark.parametrize("fresh_first", [True, False], ids=["fresh-callback", "first-delivery-on-replay"])
def test_lapsed_at_signing_replays_an_ordinary_delivery_after_reinstatement(client, family, fresh_first):
    row = original(client)
    restrict_link(client)
    signed, notify = sign_version(client, family, row)
    assert signed["guardian_link_lapsed"] and held(family, signed) is None
    with deferred_eligibility_hook():
        lift_link(client)
    assert inbox(family, signed) == []
    if fresh_first:
        assert client.portal.call(partial(notify, fresh=True))["notified"] == [GUARDIAN]
    else:
        assert correction(client, row) == signed
    first, = inbox(family, signed)
    assert first["user_id"] == GUARDIAN and held(family, signed) is None
    for _ in range(2):
        assert correction(client, row) == signed
        assert inbox(family, signed) == [first] and held(family, signed) is None
        assert releases(family, signed["id"]) == []

    # The confirmed receipt survives a temporary account suspension while the link still stands.
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "suspended"}})
    assert correction(client, row) == signed and inbox(family, signed) == [first]
    assert held(family, signed) is None and releases(family, signed["id"]) == []
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "active"}})

    # A second verified parent is eligible on an ordinary replay of this same version.
    other = "stranger_ra"
    appoint(client, other)
    for _ in range(2):
        assert correction(client, row) == signed
        receipts = inbox(family, signed)
        assert first in receipts and sorted(r["user_id"] for r in receipts) == [GUARDIAN, other]
        assert held(family, signed) is None and releases(family, signed["id"]) == []

    # A later genuine park preserves the two ordinary signing receipts.
    restrict_link(client)
    link = family.guardian_links.find_one({"student_profile_id": "s_minor", "guardian_user_id": other})
    ok(client.post(f"/api/student-profiles/s_minor/guardian-links/{link['id']}/restrict",
                   headers=fixtures.fh(MANAGER), json={"restricted_scopes": ["COMMUNICATION"],
                                                       "reason": "Synthetic temporary restriction"}))
    for _ in range(2):
        assert correction(client, row) == signed and held(family, signed)["released_at"] is None
        assert releases(family, signed["id"]) == []
        assert inbox(family, signed) == receipts
    lift_link(client)
    assert held(family, signed)["completed_notice"] == {"assessment_id": signed["id"], "version": signed["version"]}
    assert correction(client, row) == signed
    assert releases(family, signed["id"]) == [] and inbox(family, signed) == receipts


@pytest.mark.parametrize("pending", [GUARDIAN, "stranger_ra"], ids=["private-release", "ordinary-release"])
def test_later_park_credits_only_the_previously_untold_guardian(client, family, pending):
    row = original(client)
    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    other = "stranger_ra"
    appoint(client, other)
    told = other if pending == GUARDIAN else GUARDIAN
    base = "/api/student-profiles/s_minor/guardian-links"
    links = {uid: family.guardian_links.find_one({"student_profile_id": "s_minor", "guardian_user_id": uid})["id"]
             for uid in (GUARDIAN, other)}

    def restrict(uid):
        ok(client.post(f"{base}/{links[uid]}/restrict", headers=fixtures.fh(MANAGER),
                       json={"restricted_scopes": ["COMMUNICATION"], "reason": "Synthetic temporary restriction"}))

    restrict(pending)
    signed = correction(client, row)
    assert not signed.get("guardian_link_lapsed") and held(family, signed) is None
    first, = inbox(family, signed)
    assert first["user_id"] == told
    assert correction(client, row) == signed and inbox(family, signed) == [first]
    restrict(told)
    for _ in range(2):
        assert correction(client, row) == signed
        assert held(family, signed)["released_at"] is None and inbox(family, signed) == [first]
        assert releases(family, signed["id"]) == releases(family, case, "safeguarding.guardian_notice_released") == []

    ok(client.post(f"{base}/{links[pending]}/restrict/lift", headers=fixtures.fh(MANAGER),
                   json={"reason": "Synthetic restriction resolved"}))
    receipts = inbox(family, signed)
    assert first in receipts and sorted(r["user_id"] for r in receipts) == [GUARDIAN, other]
    for _ in range(2):
        ok(client.get("/api/riders/r_minor/assessments", headers=fixtures.fh(MANAGER)))
        assert correction(client, row) == signed and inbox(family, signed) == receipts
        assert held(family, signed)["completed_notice"] == {"assessment_id": signed["id"], "version": signed["version"]}
        source = family.rider_assessments.find_one({"id": signed["id"]})
        assert source["ordinary_notice_recipients"] == [told]
        assert all("ordinary_notice_recipients" not in item for item in [signed, *receipts])
        private = releases(family, case, "safeguarding.guardian_notice_released")
        public = releases(family, signed["id"])
        if pending == GUARDIAN:
            entry, = private
            assert entry["actor_user_id"] is None and entry["metadata"] == {"outcome": "sent", "guardians": 1}
            assert public == []
        else:
            entry, = public
            assert entry["metadata"] == {"rider_id": row["rider_id"], "outcome": "sent", "guardians": [other]}
            assert private == []


def test_interrupted_lapsed_signature_parks_on_retry_and_releases_once(client, family):
    row = original(client)
    restrict_link(client)
    signed, _ = sign_version(client, family, row)
    assert signed["guardian_link_lapsed"] and held(family, signed) is None
    assert correction(client, row) == signed
    assert held(family, signed)["released_at"] is None and inbox(family, signed) == []
    lift_link(client)
    receipt, = inbox(family, signed)
    assert receipt["user_id"] == GUARDIAN
    for _ in range(2):
        assert correction(client, row) == signed and inbox(family, signed) == [receipt]
        assert held(family, signed)["outcome"] == "sent"
        entry, = releases(family, signed["id"])
        assert entry["metadata"]["guardians"] == [GUARDIAN]


@pytest.mark.parametrize("retry_while_suspended", [False, True], ids=["inbox-restored", "waiting-for-restoration"])
def test_unparked_callback_without_an_available_inbox_remains_recoverable(client, family, retry_while_suspended):
    row = original(client)
    restrict_link(client)
    signed, notify = sign_version(client, family, row)
    with deferred_eligibility_hook():
        lift_link(client)
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "suspended"}})
    result = client.portal.call(partial(notify, fresh=True))
    assert result["skipped"] == [GUARDIAN] and result["notified"] == []
    assert held(family, signed) is None and inbox(family, signed) == []
    if retry_while_suspended:
        assert correction(client, row) == signed
        pending = held(family, signed)
        assert pending["released_at"] is None and pending["state"] == assessments.WAITING_NO_GUARDIAN
        assert releases(family, signed["id"]) == [] and inbox(family, signed) == []
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "active"}})
    for _ in range(2):
        assert correction(client, row) == signed
        receipt, = inbox(family, signed)
        assert receipt["user_id"] == GUARDIAN
        if retry_while_suspended:
            assert held(family, signed)["outcome"] == "sent"
            release, = releases(family, signed["id"])
            assert release["metadata"]["guardians"] == [GUARDIAN]
        else:
            assert held(family, signed) is None and releases(family, signed["id"]) == []
