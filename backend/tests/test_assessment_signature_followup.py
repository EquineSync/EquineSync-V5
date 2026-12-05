"""Ordinary trigger recovery for synthetic signed corrections."""
from datetime import datetime, timezone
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
    appoint(client, OTHER)
    assert correction(client, row) == older
    staff_read(client)
    assert inbox(family, older, latest) == [notice] and held(family, older) is None and held(family, latest) is None
    assert not family.rider_assessments.count_documents({
        "id": {"$in": [older["id"], latest["id"]]}, "notice_work": {"$exists": True}})


def test_staff_read_finishes_first_callback_after_its_inbox_insert_rolls_back(client, family, monkeypatch):
    row = original(client)
    restrict_link(client)
    signed, notify = sign_version(client, family, row)
    assert signed["guardian_link_lapsed"]
    with deferred_eligibility_hook():
        lift_link(client)
    read_receipts = ra._confirmed_recipients
    observed = []

    async def interrupted_refresh(store, rider, signed_id):
        recipients = await read_receipts(store, rider, signed_id)
        if signed_id == signed["id"]:
            observed.append((store.session.in_transaction, recipients))
            if recipients:
                raise RuntimeError("Synthetic receipt refresh interrupted after insert")
        return recipients

    with monkeypatch.context() as patch:
        patch.setattr(ra, "_confirmed_recipients", interrupted_refresh)
        assert client.portal.call(partial(notify, fresh=True))["failed"] == ["*"]
    assert observed == [(True, []), (True, [GUARDIAN])]
    assert held(family, signed) is None and inbox(family, signed) == []
    assert signing_recipients(family, signed) == set()
    staff_read(client)
    receipt, = inbox(family, signed)
    assert (receipt["user_id"], receipt["occurred_at"]) == (GUARDIAN, signed["signed_at"])
    for _ in range(2):
        assert correction(client, row) == signed
        staff_read(client)
        assert signing_recipients(family, signed) == {GUARDIAN} and inbox(family, signed) == [receipt]
        assert held(family, signed) is None and releases(family, signed["id"]) == []
        assert "notice_work" not in family.rider_assessments.find_one({"id": signed["id"]})


@pytest.mark.parametrize("mixed", [False, True], ids=["still-lapsed", "eligible-and-case-excluded"])
def test_public_retry_claims_original_notice_effects_once(client, family, monkeypatch, mixed):
    row = original(client)
    case = file_report(client)["id"] if mixed else None
    restrict_link(client)

    async def unavailable(*args):
        raise RuntimeError("Synthetic first receipt read interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(ra, "_confirmed_recipients", unavailable)
        signed = correction(client, row)
    assert family.rider_assessments.find_one({"id": signed["id"]})["notice_work"] == "first_callback"
    assert held(family, signed) is None and inbox(family, signed) == []
    signature, = releases(family, signed["id"], "rider_assessment.corrected")
    if mixed:
        with deferred_eligibility_hook():
            appoint(client, OTHER)

    assert correction(client, row) == signed
    receipts = inbox(family, signed)
    assert [n["user_id"] for n in receipts] == ([OTHER] if mixed else [])
    assert all(n["occurred_at"] == signed["signed_at"] for n in receipts)
    assert signing_recipients(family, signed) == ({OTHER} if mixed else set())
    skip_action = "rider_assessment.guardian_notice_skipped"
    hold_action = "rider_assessment.guardian_notice_held"
    if mixed:
        private, = releases(family, case, "safeguarding.guardian_notice_held")
        assert private["metadata"] == {"held": 1} and private["actor_user_id"] is None
        assert releases(family, signed["id"], skip_action) == releases(family, signed["id"], hold_action) == []
        assert held(family, signed) is None
    else:
        skipped, = releases(family, signed["id"], skip_action)
        parked, = releases(family, signed["id"], hold_action)
        assert skipped["metadata"]["guardian_user_id"] == GUARDIAN
        assert parked["metadata"] == {"rider_id": signed["rider_id"], "lineage_id": signed["lineage_id"]}
        for entry in (skipped, parked):
            assert entry["actor_user_id"] == signature["actor_user_id"] == MANAGER
            assert entry["actor_role"] == signature["actor_role"]
            assert entry["ip"] is None and entry["user_agent"] is None
        assert held(family, signed)["released_at"] is None
    resources = [signed["id"], case] if mixed else [signed["id"]]
    query = {"resource_id": {"$in": resources}, "action": {"$in": [
        skip_action, hold_action, "safeguarding.guardian_notice_held", "rider_assessment.corrected",
        "rider_assessment.guardian_notice_released", CASE_RELEASE]}}
    before = list(family.audit_log.find(query).sort("_id", 1))
    assert correction(client, row) == signed
    staff_read(client)
    assert list(family.audit_log.find(query).sort("_id", 1)) == before
    assert inbox(family, signed) == receipts
    assert "notice_work" not in family.rider_assessments.find_one({"id": signed["id"]})


@pytest.mark.parametrize("claimant", ["public-retry", "staff-read"])
def test_recheck_claim_records_skip_and_keeps_waiting_for_a_usable_account(client, family, claimant):
    row = original(client)
    restrict_link(client)
    signed, _ = sign_version(client, family, row)
    with deferred_eligibility_hook():
        lift_link(client)
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "suspended"}})
    if claimant == "staff-read":
        ok(client.get("/api/riders/r_minor/assessments", headers=fixtures.fh("owner_ra")))
    else:
        assert correction(client, row) == signed
    skipped, = releases(family, signed["id"], "rider_assessment.guardian_notice_skipped")
    assert skipped["metadata"] == {"guardian_user_id": GUARDIAN, "reason": "account_unavailable"}
    assert (skipped["actor_user_id"], skipped["actor_role"]) == (MANAGER, "barn_manager")
    assert inbox(family, signed) == []
    assert held(family, signed)["state"] == ra.WAITING_NO_GUARDIAN
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "active"}})
    ok(client.patch("/api/student-profiles/s_minor/status", headers=fixtures.fh(MANAGER),
                    json={"status": "guardian_pending"}))
    receipt, = inbox(family, signed)
    assert receipt["user_id"] == GUARDIAN and signing_recipients(family, signed) == set()
    assert held(family, signed)["completed_notice"] == {"assessment_id": signed["id"], "version": signed["version"]}
    assert correction(client, row) == signed and inbox(family, signed) == [receipt]
    assert releases(family, signed["id"], "rider_assessment.guardian_notice_skipped") == [skipped]
    release, = releases(family, signed["id"])
    assert release["metadata"]["guardians"] == [GUARDIAN]


def observe_wait_writes(patch, user_key, lineage):
    """Record real writes for these two synthetic documents by transaction attempt."""
    from core.student_contact_authority import SERIAL
    from motor.motor_asyncio import AsyncIOMotorClientSession, AsyncIOMotorCollection

    events = []
    attempts = {}
    start = AsyncIOMotorClientSession.start_transaction

    def start_transaction(session, *args, **kwargs):
        attempt = start(session, *args, **kwargs)
        attempts[id(session)] = attempt
        return attempt

    patch.setattr(AsyncIOMotorClientSession, "start_transaction", start_transaction)

    def observe(method):
        async def write(collection, query, change, *args, **options):
            result = await method(collection, query, change, *args, **options)
            event = None
            if collection.name == "users" and query.get("_id") == user_key and change.get("$inc", {}).get(SERIAL):
                event = "account"
            elif collection.name == ra.HELD_NOTICES and query.get("_id") == lineage:
                state = change.get("$set", {}).get("state")
                if state in (ra.WAITING_NO_GUARDIAN, ra.RECHECK_WAITING):
                    event = state
            if event and result is not None and getattr(result, "matched_count", 1):
                session = options.get("session")
                attempt = attempts[id(session)] if session is not None and session.in_transaction else None
                events.append((event, attempt))
            return result
        return write

    for name in ("update_one", "find_one_and_update"):
        patch.setattr(AsyncIOMotorCollection, name, observe(getattr(AsyncIOMotorCollection, name)))
    return events


@pytest.mark.parametrize("path", ["first-claim", "already-waiting", "remaining-link-restriction"])
def test_suspended_account_fenced_with_policy_wait_and_reinstatement(client, family, monkeypatch, path):
    from test_reactivate_releases_held_notices import _operator, _reactivate

    row = original(client)
    restrict_link(client)
    signed, _ = sign_version(client, family, row)
    with deferred_eligibility_hook():
        lift_link(client)
    family.users.update_one({"id": GUARDIAN}, {"$set": {"account_status": "suspended"}})
    user_key = family.users.find_one({"id": GUARDIAN}, {"_id": 1})["_id"]
    if path != "first-claim":
        assert correction(client, row) == signed
        previous = held(family, signed)
        assert previous["state"] == ra.WAITING_NO_GUARDIAN

    with monkeypatch.context() as patch:
        events = observe_wait_writes(patch, user_key, signed["lineage_id"])
        if path == "first-claim":
            assert correction(client, row) == signed
        else:
            ok(client.patch("/api/student-profiles/s_minor/status", headers=fixtures.fh(MANAGER),
                            json={"status": "guardian_pending"}))
            assert (ra.RECHECK_WAITING, None) in events
    wait_attempts = [attempt for state, attempt in events if state == ra.WAITING_NO_GUARDIAN]
    assert wait_attempts
    for attempt in wait_attempts:
        assert attempt is not None
        assert ("account", attempt) in events[:events.index((ra.WAITING_NO_GUARDIAN, attempt))]
    waiting = held(family, signed)
    assert waiting["state"] == ra.WAITING_NO_GUARDIAN and waiting["released_at"] is None
    if path != "first-claim":
        assert waiting["waiting_since"] == previous["waiting_since"]
    skipped, = releases(family, signed["id"], "rider_assessment.guardian_notice_skipped")
    assert skipped["metadata"] == {"guardian_user_id": GUARDIAN, "reason": "account_unavailable"}
    assert skipped["actor_user_id"] == MANAGER and inbox(family, signed) == []
    assert releases(family, signed["id"]) == []

    if path == "remaining-link-restriction":
        restrict_link(client)
    operator = _operator(family)
    assert _reactivate(client, operator, GUARDIAN)["account_status"] == "active"
    if path == "remaining-link-restriction":
        staff_read(client)
        assert held(family, signed) == waiting and inbox(family, signed) == []
        assert releases(family, signed["id"]) == []
        lift_link(client)
    pending = held(family, signed)
    assert pending["released_at"] or pending.get("state") != ra.WAITING_NO_GUARDIAN
    staff_read(client)
    receipt, = inbox(family, signed)
    release, = releases(family, signed["id"])
    assert receipt["user_id"] == GUARDIAN and signing_recipients(family, signed) == set()
    assert release["metadata"] == {"guardians": [GUARDIAN], "rider_id": signed["rider_id"], "outcome": "sent"}
    completed = held(family, signed)
    assert completed["completed_notice"] == {"assessment_id": signed["id"], "version": signed["version"]}
    assert _reactivate(client, operator, GUARDIAN)["_noop"]
    staff_read(client)
    assert held(family, signed) == completed and inbox(family, signed) == [receipt]
    assert releases(family, signed["id"]) == [release]
    assert releases(family, signed["id"], "rider_assessment.guardian_notice_skipped") == [skipped]


def test_completed_first_claim_cannot_charge_a_later_exclusion_to_the_signer(client, family):
    row = original(client)
    restrict_link(client)
    signed, original_callback = sign_version(client, family, row)
    with deferred_eligibility_hook():
        lift_link(client)
    assert correction(client, row) == signed
    receipt, = inbox(family, signed)
    assert receipt["user_id"] == GUARDIAN
    appoint(client, OTHER)
    family.users.update_one({"id": OTHER}, {"$set": {"account_status": "suspended"}})
    assert correction(client, row) == signed
    action = "rider_assessment.guardian_notice_skipped"
    assert releases(family, signed["id"], action) == []
    # The original caller can also arrive after that public retry completed its work.
    client.portal.call(partial(original_callback, fresh=True))
    assert releases(family, signed["id"], action) == []
    assert held(family, signed) is None and inbox(family, signed) == [receipt]


@pytest.mark.parametrize("trigger", ["public-replay", "staff-after-supersession", "staff-after-clearance", "parked"])
def test_uncertain_case_skip_is_accounted_once_for_the_observed_version(client, family, monkeypatch, trigger):
    row = original(client)
    case = file_report(client)["id"]
    signed, notify = sign_version(client, family, row)
    if trigger == "parked":
        # A later link lapse parks a signature that had no saved first-callback obligation.
        restrict_link(client)
        assert not signed.get("guardian_link_lapsed")
        client.portal.call(partial(notify, fresh=False))
        assert held(family, signed)["released_at"] is None

    async def unavailable(*args):
        raise RuntimeError("Synthetic protected report lookup unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(safeguarding, "notice_cases", unavailable)
        result = client.portal.call(partial(notify, fresh=True))
        if trigger == "parked":
            assert result["failed"] == ["*"]
        else:
            assert result["uncertain"]
    action = "safeguarding.guardian_notice_held"
    source = {"id": signed["id"]}
    assert not family.rider_assessments.find_one(source).get("notice_skips_recorded")
    assert releases(family, case, action) == [] and inbox(family, signed) == []
    if trigger == "staff-after-clearance":
        ok(close(client, case, "withdrawn"))
        for _ in range(2):
            staff_read(client)
            settled = family.rider_assessments.find_one(source)
            assert settled["notice_skips_recorded"] and {"notice_work", "notice_skip_candidates"}.isdisjoint(settled)
            assert releases(family, case, action) == [] and inbox(family, signed) == []
            assert releases(family, signed["id"], "rider_assessment.guardian_notice_skipped") == []
        return
    if trigger == "staff-after-supersession":
        later, _ = sign_version(client, family, signed, key="synthetic-next", rating="secure")
        staff_read(client)
        assert inbox(family, later) == []
    elif trigger == "parked":
        staff_read(client)
        assert held(family, signed)["released_at"] is None
    else:
        assert correction(client, row) == signed
    entry, = releases(family, case, action)
    assert entry["metadata"] == {"held": 1} and entry["actor_user_id"] is None
    assert family.rider_assessments.find_one(source)["notice_skips_recorded"]
    staff_read(client)
    assert releases(family, case, action) == [entry] and inbox(family, signed) == []
    assert releases(family, signed["id"], "rider_assessment.guardian_notice_skipped") == []
    if trigger == "staff-after-supersession":
        appoint(client, OTHER)
        assert correction(client, row) == signed
        assert inbox(family, signed, later) == [] and releases(family, case, action) == [entry]
        assert "notice_work" not in family.rider_assessments.find_one(source)


def test_staff_route_accounts_only_observed_skips_using_the_later_case_and_check_time(client, family, monkeypatch):
    row = original(client)

    async def unavailable(*args):
        raise RuntimeError("Synthetic case lookup unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(safeguarding, "notice_cases", unavailable)
        signed = correction(client, row)
        page = ok(client.get("/api/riders/r_minor/assessments", headers=fixtures.fh(MANAGER)))
        visible, = [item for item in page["assessments"] if item["id"] == signed["id"]]
        assert {"notice_skip_candidates", "notice_work", "notice_latest_only"}.isdisjoint(visible)
    key = {"id": signed["id"]}
    assert family.rider_assessments.find_one(key).get("notice_skip_candidates") == [GUARDIAN]
    assert "notice_skip_candidates" not in signed and inbox(family, signed) == []
    case = file_report(client)["id"]  # This case did not exist at signature time.
    with deferred_eligibility_hook():
        appoint(client, OTHER)
    family.users.update_one({"id": OTHER}, {"$set": {"account_status": "suspended"}})
    action = "safeguarding.guardian_notice_held"
    assert releases(family, case, action) == []
    before = datetime.now(timezone.utc)
    staff_read(client)
    after = datetime.now(timezone.utc)
    entry, = releases(family, case, action)
    assert datetime.fromisoformat(signed["signed_at"]) <= before <= datetime.fromisoformat(entry["ts"]) <= after
    assert entry["resource_type"] == "safeguarding_report" and entry["metadata"] == {"held": 1}
    assert all(entry[field] is None for field in ("actor_user_id", "actor_role", "actor_email", "ip", "user_agent"))
    source = family.rider_assessments.find_one(key)
    assert source["notice_skips_recorded"] and {"notice_skip_candidates", "notice_work"}.isdisjoint(source)
    staff_read(client)
    assert releases(family, case, action) == [entry] and inbox(family, signed) == []
    assert releases(family, signed["id"], "rider_assessment.guardian_notice_skipped") == []
    latest, _ = sign_version(client, family, signed, key="synthetic-after-accounting", rating="secure")
    family.users.update_one({"id": OTHER}, {"$set": {"account_status": "active"}})
    assert correction(client, row) == signed
    assert inbox(family, signed, latest) == [] and releases(family, case, action) == [entry]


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
        checkpoint = held(family, signed)["release_receipt_checkpoint"]
        assert checkpoint == {"assessment_id": signed["id"], "version": signed["version"], "guardians": [GUARDIAN],
                              "student_profile_id": "s_minor" if bound else None}
        assert correction(client, row) == signed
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


def test_eligibility_selector_visits_101_waiting_lineages_in_one_rider_scope(client, family, monkeypatch):
    """Exercise the real page size and selector only. The two-page route test exercises delivery."""
    from test_assessment_saved_receipt_bookkeeping import waiting_second_version

    version = waiting_second_version(client, family)
    template = held(family, version)
    assert template["state"] == ra.WAITING_NO_GUARDIAN
    rows = []

    def add_lineage(label, **scope):
        lineage = f"synthetic-selector-{label}"
        rows.append({**template, **scope, "_id": lineage, "id": lineage, "assessment_id": f"{lineage}-v2"})
        return lineage

    expected = [template["_id"]] + [add_lineage(f"{i:03}") for i in range(100)]
    add_lineage("different-rider", rider_id="r_unlinked")
    add_lineage("different-barn", barn_id="barn_ra_other")
    family.rider_assessment_held_notices.insert_many(rows)
    visited = []

    async def select_only(db, query, rider, actor, request, *, include_waiting):
        assert include_waiting
        visited.append(query["_id"])
        return 0  # Earlier rows remain waiting and continue matching the selector.

    monkeypatch.setattr(ra, "_ordinary_release", select_only)
    appoint(client, OTHER)
    assert visited == sorted(expected)
    assert family.rider_assessment_held_notices.count_documents({
        "_id": {"$in": expected}, "state": ra.WAITING_NO_GUARDIAN, "released_at": None}) == 101
