"""Ordinary trigger recovery for synthetic signed corrections."""
from functools import partial

import pytest

from core import rider_assessments as ra, safeguarding
from test_assessment_correction_completion import GUARDIAN, MANAGER, correction, held, original, releases
from test_assessment_lapsed_delivery_recovery import OTHER, signing_recipients, staff_read
from test_assessment_legacy_notice_bookkeeping import deferred_eligibility_hook, pre_upgrade_version, sign_version
from test_assessment_notice_origins import reassign
from test_assessment_saved_receipt_bookkeeping import CASE_RELEASE, inbox, saved_open_lineage
import test_rider_assessment_family as fixtures
from test_rider_assessments import BARN, correct, ok, rate, record
from test_safeguarding_decision_recovery import appoint, close, file_report, lift_link, restrict_link

db = fixtures.db
family = fixtures.family
_dates_now = fixtures._dates_now


@pytest.mark.parametrize("trigger", ["staff-read", "link-lift"])
def test_first_lapsed_callback_abort_is_recovered_as_ordinary_delivery(client, family, monkeypatch, trigger):
    row = original(client)
    restrict_link(client)
    signed, notify = sign_version(client, family, row)

    async def unavailable(*args):
        raise RuntimeError("Synthetic receipt refresh unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(ra, "_confirmed_recipients", unavailable)
        assert client.portal.call(partial(notify, fresh=True))["failed"] == ["*"]
    assert held(family, signed) is None and inbox(family, signed) == []
    if trigger == "staff-read":
        with deferred_eligibility_hook():
            lift_link(client)
        staff_read(client)
    else:
        lift_link(client)
    receipt, = inbox(family, signed)
    assert receipt["user_id"] == GUARDIAN and signing_recipients(family, signed) == {GUARDIAN}
    assert held(family, signed) is None and releases(family, signed["id"]) == []
    appoint(client, OTHER)
    staff_read(client)
    assert inbox(family, signed) == [receipt]  # A completed callback is never a standing mailing list.


def test_newer_signature_retires_unstarted_ordinary_delivery(client, family):
    row = original(client)
    restrict_link(client)
    older, _ = sign_version(client, family, row)
    latest, _ = sign_version(client, family, older, key="synthetic-revision", rating="secure")
    lift_link(client)
    staff_read(client)
    notice, = inbox(family, older, latest)
    assert (notice["event_id"], notice["user_id"]) == (latest["id"], GUARDIAN)
    assert signing_recipients(family, latest) == {GUARDIAN} and signing_recipients(family, older) == set()
    assert releases(family, latest["id"]) == releases(family, older["id"]) == []


@pytest.mark.parametrize("trigger", ["public-replay", "staff-after-supersession", "staff-after-clearance"])
def test_uncertain_case_skip_is_accounted_once_for_the_observed_version(client, family, monkeypatch, trigger):
    row = original(client)
    case = file_report(client)["id"]
    signed, notify = sign_version(client, family, row)

    async def unavailable(*args):
        raise RuntimeError("Synthetic protected report lookup unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(safeguarding, "notice_cases", unavailable)
        assert client.portal.call(partial(notify, fresh=True))["uncertain"]
    action = "safeguarding.guardian_notice_held"
    source = {"id": signed["id"]}
    assert not family.rider_assessments.find_one(source).get("notice_skips_recorded")
    assert releases(family, case, action) == [] and inbox(family, signed) == []
    if trigger == "staff-after-clearance":
        ok(close(client, case, "withdrawn"))
        for _ in range(2):
            staff_read(client)
            assert family.rider_assessments.find_one(source)["notice_skips_recorded"]
            assert releases(family, case, action) == [] and inbox(family, signed) == []
            assert releases(family, signed["id"], "rider_assessment.guardian_notice_skipped") == []
        return
    if trigger == "staff-after-supersession":
        later, _ = sign_version(client, family, signed, key="synthetic-next", rating="secure")
        staff_read(client)
        assert inbox(family, later) == []
    else:
        assert correction(client, row) == signed
    entry, = releases(family, case, action)
    assert entry["metadata"] == {"held": 1} and entry["actor_user_id"] is None
    assert family.rider_assessments.find_one(source)["notice_skips_recorded"]
    staff_read(client)
    assert releases(family, case, action) == [entry] and inbox(family, signed) == []
    assert releases(family, signed["id"], "rider_assessment.guardian_notice_skipped") == []


@pytest.mark.parametrize("bound", [True, False], ids=["known-old-student", "unattributed-legacy"])
def test_moved_rider_reloads_original_receipt_checkpoint(client, family, bound):
    case = file_report(client)["id"]
    ok(close(client, case, "withdrawn"))
    row = original(client)
    signed = correction(client, row)
    receipt, = inbox(family, signed)
    if not bound:
        pre_upgrade_version(family, signed)
    saved_open_lineage(family, signed, receipt)
    target = "synthetic-new-student"
    family.student_profiles.insert_one({"id": target, "barn_id": BARN, "minor_status": "minor_13_to_17"})
    reassign(client, target, 0)
    for _ in range(2):
        staff_read(client)
        assert correction(client, row) == signed
        checkpoint = held(family, signed)["release_receipt_checkpoint"]
        assert checkpoint == {"assessment_id": signed["id"], "version": signed["version"], "guardians": [GUARDIAN],
                              "student_profile_id": "s_minor" if bound else None}
        private = releases(family, case, CASE_RELEASE)
        assert [r["metadata"] for r in private] == ([{"outcome": "sent", "guardians": 1}] if bound else [])
        counts = list(family.rider_assessment_unattributed_receipt_counts.find({"_id.assessment_id": signed["id"]}))
        assert [r["guardians"] for r in counts] == ([] if bound else [1])
        assert releases(family, signed["id"]) == [] and inbox(family, signed) == [receipt]


def test_eligibility_trigger_visits_every_page_of_open_rider_work(client, family, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCursor

    fetch = AsyncIOMotorCursor.to_list

    async def one_held_row(cursor, length=None):
        if cursor.collection.name == ra.HELD_NOTICES:
            length = 1
        return await fetch(cursor, length)

    monkeypatch.setattr(AsyncIOMotorCursor, "to_list", one_held_row)
    originals = [ok(record(client, key, rider="r_minor", user=MANAGER)) for key in ("synthetic-a", "synthetic-b")]
    restrict_link(client)
    versions = [ok(correct(client, row, "review-" + row["id"], user=MANAGER, reason="Synthetic rating",
                           ratings=rate(3, "developing"))) for row in originals]
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "suspended"}})
    lift_link(client)
    assert all(held(family, v)["state"] == ra.WAITING_NO_GUARDIAN for v in versions)
    appoint(client, OTHER)
    for version in versions:
        receipt, = inbox(family, version)
        assert receipt["user_id"] == OTHER and held(family, version)["released_at"]
        release, = releases(family, version["id"])
        assert release["metadata"]["guardians"] == [OTHER]
