"""EquineSync support correcting a barn's rider record (founder 23-1, 15 Nov 2026: "Support only"; #1504's follow-up).

POST /api/admin/identity/birthdate-corrections/riders/{rider_id}. The barn's route refuses a looser band, or the next
birthday boundary brought within a year, with "Email support@equine-sync.com"; this is where support acts on it, with
the lead's rules for support's account route: super_admin, platform_admin or support_admin, a fresh step-up checked
before any read, a reason, a written evidence note for a change the barn may not make, a required intent row with the
old and new date and band before anything changes, and every guardian who may be told is told. Unswitched: the barn's
refusal sends people here today. Real MongoDB, in process; dates are relative to today (UTC), never in test ids.
"""
from __future__ import annotations

import inspect
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI

from core import barn_age_corrections as rider_ages
from privileged_session_support import proven_verdict
from routes import birthdate_corrections as routes
from test_birthdate_corrections import NOTE, OWNER, PA, REASON, SA, _link
from test_care_editor_recovery import run_db

PATH = "/api/admin/identity/birthdate-corrections/riders/{}"


def _today():
    return datetime.now(timezone.utc).date()


def _born(years: int, days: int = 0) -> str:
    return (rider_ages._plus_years(_today(), -years) - timedelta(days=days)).isoformat()


@pytest.fixture(autouse=True)
def audit_rows(monkeypatch):
    rows = []

    async def capture(**kwargs):
        rows.append((kwargs.get("action"), kwargs.get("metadata") or {}))
        return "row"
    monkeypatch.setattr("core.audit.record", capture)
    monkeypatch.setattr("core.audit.record_required", capture)
    monkeypatch.setattr("core.audit.record_denial", lambda *a, **k: None)
    from core import minor_sender_policy
    monkeypatch.setattr(minor_sender_policy, "in_effect", lambda: False)
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)   # unswitched: works with every switch off
    return rows


def _intent(rows):
    return next(meta for action, meta in rows if action == rider_ages.SUPPORT_AUDIT_ACTION + ".intent")


async def _call(db, user, rider_id, body):
    app = FastAPI()

    async def get_user():
        return dict(user)
    app.include_router(routes.build_router(db=db, get_current_user=get_user), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.post(PATH.format(rider_id), json=body)


async def _seed(db, *, years=15):
    """A barn rider record, a minor by date, linked to the barn's student profile; one guardian stands for it."""
    await db.barns.insert_one({"id": "barn-1", "name": "Synthetic Barn", "status": "active"})
    await db.users.insert_many([
        {"id": "par-1", "role": "parent", "barn_id": "barn-1", "full_name": "Pat Parent", "account_status": "active"},
        {"id": "adult-1", "role": "horse_owner", "barn_id": "barn-1", "full_name": "Payer", "minor_status": "adult",
         "account_status": "active"},
    ])
    await db.student_profiles.insert_one({"id": "stu-1", "barn_id": "barn-1", "display_name": "Sam Rider",
                                          "birthdate": _born(years), "status": "lesson_ready"})
    await db.guardian_links.insert_one(_link("gl-1", "par-1"))
    await db.riders.insert_one({"id": "rider-1", "barn_id": "barn-1", "full_name": "Sam Rider",
                                "student_profile_id": "stu-1", "birthdate": _born(years),
                                "minor_status": rider_ages.minor_status_from_birthdate(_born(years)),
                                "account_user_id": "adult-1", "created_at": "2026-09-01T00:00:00+00:00"})


def _row(db):
    return db.riders.find_one({"id": "rider-1"}, {"_id": 0})


# --- who ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("role", ["read_only_auditor", "billing_admin"])
def test_only_support_level_platform_roles_with_a_fresh_step_up_correct(role):
    async def check(db):
        await _seed(db)
        body = {"birthdate": _born(14), "reason": REASON}
        assert (await _call(db, OWNER, "rider-1", body)).status_code == 403
        assert (await _call(db, {**PA, "platform_role": role}, "rider-1", body)).status_code == 403
        stale = {**PA, "_privileged_session": proven_verdict(step_up=False)}
        assert (await _call(db, stale, "rider-1", body)).status_code == 403
        assert (await _row(db))["birthdate"] == _born(15)
        support = {**PA, "platform_role": "support_admin"}
        assert (await _call(db, support, "rider-1", body)).status_code == 200
        assert (await _row(db))["birthdate"] == _born(14)
    run_db(check)


def test_the_step_up_comes_before_any_read_and_the_route_is_classified():
    src = inspect.getsource(routes.build_router)
    body = src[src.index("async def correct_rider_birthdate("):]
    assert body.index("privileged_session.enforce_step_up(user)") < body.index("await ")
    from core import audit_policy
    assert audit_policy.classify("POST", "/api/admin/identity/birthdate-corrections/riders/{rider_id}") == "outside_p01e"


def test_an_unknown_rider_a_record_naming_your_own_account_or_a_platform_account_is_refused():
    async def check(db):
        await _seed(db)
        body = {"birthdate": _born(14), "reason": REASON}
        assert (await _call(db, PA, "rider-none", body)).status_code == 404
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "pa-1"}})
        own = await _call(db, PA, "rider-1", body)
        assert own.status_code == 403 and "your own" in own.json()["detail"]
        await db.users.insert_one({"id": "pa-2", "role": "admin", "platform_role": "platform_admin", "barn_id": "platform",
                                   "account_status": "active"})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "pa-2"}})
        assert (await _call(db, PA, "rider-1", body)).status_code == 403
        assert (await _row(db))["birthdate"] == _born(15)
        assert (await _call(db, SA, "rider-1", body)).status_code == 200          # a super admin may
    run_db(check)


# --- what -----------------------------------------------------------------------------------------------------------

def test_a_reason_is_required_and_the_intent_is_audited_before_anything_changes(audit_rows):
    async def check(db):
        await _seed(db)
        short = await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": "typo"})
        assert (short.status_code, short.json()["detail"]) == (422, "Say why the date is being corrected.")
        odd = await _call(db, PA, "rider-1", {"birthdate": "20111501xx", "reason": REASON})
        assert odd.status_code == 422
        same = await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})
        assert (same.status_code, same.json()["detail"]) == (409, "That is already the date on record.")
        assert audit_rows == []
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})
        assert resp.status_code == 200, resp.text
        row = await _row(db)
        assert (row["birthdate"], row["minor_status"], row["age"]) == (_born(14), "minor_13_to_17", None)
        intent = _intent(audit_rows)
        assert {k: intent[k] for k in ("barn_id", "old_birthdate", "old_minor_status", "new_birthdate",
                                       "new_minor_status", "reason", "evidence_note", "loosens")} == {
            "barn_id": "barn-1", "old_birthdate": _born(15), "old_minor_status": "minor_13_to_17",
            "new_birthdate": _born(14), "new_minor_status": "minor_13_to_17", "reason": REASON, "evidence_note": None,
            "loosens": False}
    run_db(check)


@pytest.mark.parametrize("years, new_years, new_days", [
    (15, 30, 0),     # 13-17 to 18 or over
    (10, 14, 0),     # under 13 to 13-17
    (15, 17, 300),   # within the band, but 18 brought within the year
])
def test_a_change_the_barn_may_not_make_needs_a_written_evidence_note(audit_rows, years, new_years, new_days):
    """Exactly the changes the barn's route refuses (refuse_support_only, from the band the app reads now)."""
    async def check(db):
        await _seed(db, years=years)
        new = _born(new_years, new_days)
        without = await _call(db, PA, "rider-1", {"birthdate": new, "reason": REASON})
        assert (without.status_code, without.json()["detail"]) == (422, rider_ages.EVIDENCE_MISSING)
        assert (await _row(db))["birthdate"] == _born(years) and audit_rows == []
        resp = await _call(db, PA, "rider-1", {"birthdate": new, "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200, resp.text
        assert (await _row(db))["birthdate"] == new
        assert _intent(audit_rows)["evidence_note"] == NOTE and _intent(audit_rows)["loosens"] is True
    run_db(check)


def test_a_minor_by_a_linked_record_needs_the_evidence_note_too(audit_rows):
    """The band is the strictest linked record's (before_for): a row with no age whose profile is 15 is a minor."""
    async def check(db):
        await _seed(db)
        await db.riders.update_one({"id": "rider-1"}, {"$unset": {"birthdate": "", "minor_status": ""}})
        r = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON})
        assert (r.status_code, r.json()["detail"]) == (422, rider_ages.EVIDENCE_MISSING)
    run_db(check)


def test_a_correction_to_a_minor_unlinks_the_paying_account_and_to_adult_keeps_it():
    async def check(db):
        await _seed(db, years=30)
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"student_profile_id": None}})
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(31), "reason": REASON})).status_code == 200
        assert (await _row(db))["account_user_id"] == "adult-1"
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(16), "reason": REASON})).status_code == 200
        assert (await _row(db))["account_user_id"] is None
    run_db(check)


# --- failures -------------------------------------------------------------------------------------------------------

def test_a_record_that_changed_meanwhile_is_refused_and_nothing_is_written(monkeypatch, audit_rows):
    real = rider_ages.apply_support

    async def moved(db_, rider, change):
        await db_.riders.update_one({"id": "rider-1"}, {"$set": {"trainer_id": "someone-else"}})
        return await real(db_, rider, change)
    monkeypatch.setattr(rider_ages, "apply_support", moved)

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})
        assert resp.status_code == 409, resp.text
        assert (await _row(db))["birthdate"] == _born(15)
        assert await db.notifications.count_documents({}) == 0
        [outcome] = [meta for action, meta in audit_rows
                     if action == rider_ages.SUPPORT_AUDIT_ACTION and meta.get("phase") == "outcome"]
        assert outcome["external_started_at"] is None   # effect started, then cleared: read as refused, not uncertain
    run_db(check)


def test_an_audit_outage_changes_nothing_and_tells_no_one(monkeypatch):
    from core.audit import AuditUnavailable

    async def down(**kwargs):
        raise AuditUnavailable(action=kwargs.get("action") or rider_ages.SUPPORT_AUDIT_ACTION)
    monkeypatch.setattr("core.audit.record_required", down)

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 503
        assert (await _row(db))["birthdate"] == _born(15)
        assert await db.notifications.count_documents({}) == 0
    run_db(check)


# --- told -----------------------------------------------------------------------------------------------------------

def test_each_guardian_who_may_be_told_is_told_with_no_link_and_never_the_old_date(audit_rows):
    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and resp.json()["notified"] == 1, resp.text
        [n] = await db.notifications.find({}, {"_id": 0}).to_list(10)
        assert n["user_id"] == "par-1" and n["event_type"] == rider_ages.SUPPORT_AUDIT_ACTION
        assert n["summary"] == ("EquineSync support corrected the age on Sam Rider's rider record at Synthetic Barn. "
                                "Sam Rider is now recorded as 18 or over, so messages to them no longer copy you. Your "
                                "guardian access doesn't end at 18. If this is wrong, contact support@equine-sync.com.")
        assert _born(15) not in n["summary"] and not any(k in n for k in ("url", "link", "href"))
        counts = next(meta for action, meta in audit_rows if action == rider_ages.SUPPORT_AUDIT_ACTION + ".notice")
        assert counts == {"guardians": 1, "told": 1}
    run_db(check)


def test_an_adult_before_and_after_tells_no_guardian():
    async def check(db):
        await _seed(db, years=30)
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(31), "reason": REASON})).status_code == 200
        assert await db.notifications.count_documents({}) == 0
    run_db(check)


def test_a_guardian_withheld_for_any_linked_profile_is_told_through_none():
    """The rider's account links a second profile the guardian also stands for; a protected report withholds them on
    the rider's own profile, so neither profile tells them."""
    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                   "account_status": "active"})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "kid-1"}})
        await db.student_profiles.insert_one({"id": "stu-2", "barn_id": "barn-1", "display_name": "Sam Rider",
                                              "linked_user_id": "kid-1", "birthdate": _born(15),
                                              "status": "lesson_ready"})
        await db.guardian_links.insert_one({**_link("gl-2", "par-1"), "student_profile_id": "stu-2"})
        await db.safeguarding_reports.insert_one({"id": "rep-1", "student_profile_id": "stu-1",
                                                  "about_user_id": "par-1", "guardian_notice_exception": True,
                                                  "status": "open"})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})
        assert resp.status_code == 200, resp.text
        assert await db.notifications.count_documents({"user_id": "par-1"}) == 0
    run_db(check)


def test_a_failed_guardian_read_after_the_change_still_tells_those_read_before(monkeypatch, audit_rows):
    real = rider_ages.guardians_for_rider
    calls = []

    async def second_fails(db_, rider):
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("synthetic guardian read failure")
        return await real(db_, rider)
    monkeypatch.setattr(rider_ages, "guardians_for_rider", second_fails)

    async def check(db):
        await _seed(db)
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})).status_code == 200
        assert await db.notifications.count_documents({"user_id": "par-1"}) == 1
        counts = next(meta for action, meta in audit_rows if action == rider_ages.SUPPORT_AUDIT_ACTION + ".notice")
        assert counts == {"guardians": 1, "told": 1, "failed": True}
    run_db(check)


# --- the lead's review of #1512 ---------------------------------------------------------------------------------------

def test_the_linked_profile_is_corrected_in_the_same_change_and_audited(audit_rows):
    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})
        assert resp.status_code == 200 and resp.json()["profile_corrected"] is True, resp.text
        prof = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        assert (prof["birthdate"], prof["minor_status"], prof["birthdate_set_by_support"]) == (
            _born(14), "minor_13_to_17", _born(14))
        intent = _intent(audit_rows)
        assert (intent["profile_id"], intent["old_profile_birthdate"], intent["old_profile_minor_status"]) == (
            "stu-1", _born(15), "minor_13_to_17")
    run_db(check)


def test_a_profile_that_changed_meanwhile_refuses_both_writes(monkeypatch):
    real = rider_ages.apply_support

    async def moved(db_, rider, change):
        await db_.student_profiles.update_one({"id": "stu-1"}, {"$set": {"birthdate": _born(16)}})
        return await real(db_, rider, change)
    monkeypatch.setattr(rider_ages, "apply_support", moved)

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})
        assert resp.status_code == 409, resp.text
        assert (await _row(db))["birthdate"] == _born(15)                       # the rider row is rolled back too
        assert (await db.student_profiles.find_one({"id": "stu-1"}))["birthdate"] == _born(16)
    run_db(check)


def test_when_another_record_still_disagrees_the_notice_says_so(audit_rows):
    """The rider's own account still holds 15: guardian access follows the stricter, so the words don't claim a change."""
    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                   "birthdate": _born(15), "minor_status": "minor_13_to_17", "account_status": "active"})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "kid-1"}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200, resp.text
        # The profile itself waits at its old band (the lead's reviewer on #1512), so it is listed with the account.
        assert resp.json()["linked_records_disagree"] == [
            {"kind": "student_profile", "id": "stu-1", "minor_status": "minor_13_to_17"},
            {"kind": "account", "id": "kid-1", "minor_status": "minor_13_to_17"}]
        [n] = await db.notifications.find({"user_id": "par-1"}, {"_id": 0}).to_list(5)
        assert n["summary"] == ("EquineSync support corrected the date of birth on Sam Rider's rider record at Synthetic "
                                "Barn. Another record still holds a different age, so messages to them still copy you "
                                "for now. If this is wrong, contact support@equine-sync.com.")
    run_db(check)


def test_after_a_rider_and_profile_correction_the_account_route_is_no_dead_end(monkeypatch):
    """The account route refused while the barn's records held the age; once support set them, the account is support's
    to correct, and its 409 says exactly where to go before that."""
    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required")

    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                   "birthdate": _born(15), "minor_status": "minor_13_to_17", "account_status": "active"})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "kid-1"}})
        account = "/api/admin/identity/birthdate-corrections/kid-1"
        app = FastAPI()

        async def get_user():
            return dict(PA)
        app.include_router(routes.build_router(db=db, get_current_user=get_user), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            first = await client.post(account, json={"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
            assert (first.status_code, first.json()["detail"]) == (
                409, "A barn record holds this person's age. Correct it on the rider's record (the barn, or support for "
                     "a change the barn may not make).")
            rider = await client.post(PATH.format("rider-1"),
                                      json={"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
            assert rider.status_code == 200, rider.text
            again = await client.post(account, json={"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
            assert again.status_code == 200, again.text
        assert (await db.users.find_one({"id": "kid-1"}))["birthdate"] == _born(30)
    run_db(check)


@pytest.mark.parametrize("link", ["guardian", "named"])
def test_support_never_corrects_someone_it_is_linked_to(link):
    async def check(db):
        await _seed(db)
        if link == "guardian":
            await db.guardian_links.insert_one({**_link("gl-pa", "pa-1"), "status": "revoked"})   # any link at all
        else:
            await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"linked_user_id": "pa-1"}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 403 and resp.json()["detail"].startswith("Another member of EquineSync support corrects")
        assert (await _row(db))["birthdate"] == _born(15)
    run_db(check)


def test_an_unknown_age_with_a_standing_guardian_is_a_minor_here(audit_rows):
    """Lead's review (4): no age anywhere, but a guardian's link stands for the profile, so moving the rider to adult
    needs the evidence note, and the guardian is told."""
    async def check(db):
        await _seed(db)
        await db.riders.update_one({"id": "rider-1"}, {"$unset": {"birthdate": "", "minor_status": ""}})
        await db.student_profiles.update_one({"id": "stu-1"}, {"$unset": {"birthdate": ""}})
        r = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON})
        assert (r.status_code, r.json()["detail"]) == (422, rider_ages.EVIDENCE_MISSING)
        ok = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        intent = _intent(audit_rows)
        assert ok.status_code == 200 and (intent["old_minor_status"], intent["linked_minor_status"]) == (
            None, "minor_13_to_17"), ok.text   # a first recording: no band of its own
        # The lead's reviewer (2): the row's profile holds no age, so it wasn't corrected, but the coming-of-age step
        # still runs for it: the guardian's link ends, and the words say so because it did.
        [step] = ok.json()["adulthood"]
        assert step["student_profile_id"] == "stu-1" and "error" not in step and "skipped" not in step, ok.text
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        [n] = await db.notifications.find({"user_id": "par-1"}, {"_id": 0}).to_list(5)
        assert "so messages to them no longer copy you" in n["summary"], n["summary"]
    run_db(check)


def test_an_ended_rider_record_is_refused():
    async def check(db):
        await _seed(db)
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"archived_at": "2026-10-01T00:00:00+00:00"}})
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})).status_code == 404
    run_db(check)


@pytest.mark.parametrize("who", ["own", "platform"])
def test_the_own_and_platform_refusals_read_the_paying_account_too(who):
    async def check(db):
        await _seed(db)
        if who == "own":
            await db.riders.update_one({"id": "rider-1"}, {"$set": {"account_user_id": "pa-1"}})
        else:
            await db.users.insert_one({"id": "pa-3", "role": "admin", "platform_role": "platform_admin",
                                       "barn_id": "platform", "account_status": "active"})
            await db.riders.update_one({"id": "rider-1"}, {"$set": {"account_user_id": "pa-3"}})
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})).status_code == 403
    run_db(check)


def test_an_evidence_note_under_ten_characters_is_refused_on_a_loosening_change():
    async def check(db):
        await _seed(db)
        r = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": "  seen it "})
        assert (r.status_code, r.json()["detail"]) == (422, rider_ages.EVIDENCE_MISSING)
    run_db(check)


def test_a_change_the_barn_may_make_near_the_line_needs_no_note(audit_rows):
    """17 and a half corrected younger: 18 moves later, so the barn may make it, and support needs no evidence."""
    async def check(db):
        await _seed(db)
        for coll in ("riders", "student_profiles"):
            await db[coll].update_one({"id": "rider-1" if coll == "riders" else "stu-1"},
                                      {"$set": {"birthdate": _born(17, 182)}})
        r = await _call(db, PA, "rider-1", {"birthdate": _born(17, 90), "reason": REASON})
        assert r.status_code == 200 and _intent(audit_rows)["loosens"] is False, r.text
    run_db(check)


def test_a_guardian_linked_while_the_correction_writes_is_told(monkeypatch):
    """The guardians are read before and after the change: one linked meanwhile is told too."""
    real = rider_ages.apply_support

    async def linked(db_, rider, change):
        await db_.users.insert_one({"id": "par-2", "role": "parent", "barn_id": "barn-1", "full_name": "New Parent",
                                    "account_status": "active"})
        await db_.guardian_links.insert_one(_link("gl-new", "par-2"))
        return await real(db_, rider, change)
    monkeypatch.setattr(rider_ages, "apply_support", linked)

    async def check(db):
        await _seed(db)
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})).status_code == 200
        assert await db.notifications.count_documents({"user_id": "par-2"}) == 1
    run_db(check)


def test_the_intent_keeps_the_old_age_and_whether_the_payer_was_unlinked(audit_rows):
    async def check(db):
        await _seed(db)
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"age": 15}})
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})).status_code == 200
        intent = _intent(audit_rows)
        assert (intent["old_age"], intent["account_unlinked"]) == (15, True)
        assert (await _row(db))["account_user_id"] is None
    run_db(check)


def test_a_guardian_withheld_or_whose_link_lapsed_during_the_correction_is_not_told(monkeypatch):
    """CodeRabbit and the lead's review of #1512: the guardians are read just after the write and again for the notice,
    then checked once more for withholding before it is sent. par-2's link lapses during the write, so neither read
    finds them; a report about par-1 opens after the second read, so only the re-check leaves them out. Neither is told."""
    real_apply, real_read = rider_ages.apply_support, rider_ages.guardians_for_rider

    async def lapses_meanwhile(db_, rider, change):
        await db_.guardian_links.update_one({"id": "gl-2"}, {"$set": {"status": "revoked"}})
        return await real_apply(db_, rider, change)

    reads = []

    async def report_after_the_read(db_, after_row):   # the report opens after the notice's own (second) read
        read = await real_read(db_, after_row)
        reads.append(read)
        assert "par-1" in read   # par-1 was still told-able at both reads
        if len(reads) == 1:
            return read
        await db_.safeguarding_reports.insert_one({"id": "rep-1", "student_profile_id": "stu-1", "about_user_id": "par-1",
                                                   "guardian_notice_exception": True, "status": "open"})
        return read
    monkeypatch.setattr(rider_ages, "apply_support", lapses_meanwhile)
    monkeypatch.setattr(rider_ages, "guardians_for_rider", report_after_the_read)

    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "par-2", "role": "parent", "barn_id": "barn-1", "full_name": "Second Parent",
                                   "account_status": "active"})
        await db.guardian_links.insert_one(_link("gl-2", "par-2"))
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})).status_code == 200
        assert await db.notifications.count_documents({}) == 0
        assert len(reads) == 2   # both reads found par-1: the re-check alone left them out
    run_db(check)


def test_if_the_withholding_cannot_be_read_again_no_guardian_is_told(monkeypatch, audit_rows):
    """CodeRabbit on #1512: fail closed. The third withholding read (the re-check before the notice) fails."""
    from core import birthdate_corrections as core_corrections
    real, calls = core_corrections.withheld_guardians, []

    async def third_fails(db_, profile_ids):
        calls.append(1)
        if len(calls) >= 3:
            raise RuntimeError("synthetic withholding read failure")
        return await real(db_, profile_ids)
    monkeypatch.setattr(core_corrections, "withheld_guardians", third_fails)

    async def check(db):
        await _seed(db)
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})).status_code == 200
        assert await db.notifications.count_documents({}) == 0
        counts = next(meta for action, meta in audit_rows if action == rider_ages.SUPPORT_AUDIT_ACTION + ".notice")
        assert counts == {"guardians": 0, "told": 0, "failed": True}
    run_db(check)


def test_a_rider_row_recorded_adult_whose_profile_is_a_minor_needs_the_evidence_note(audit_rows):
    """The row's own date says 30 (an older barn edit), but its profile says 15: the profile is corrected in the same
    change, so the band before is the stricter of the two, and moving them to adult is a change the barn may not make."""
    async def check(db):
        await _seed(db)
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"birthdate": _born(30), "minor_status": "adult"}})
        r = await _call(db, PA, "rider-1", {"birthdate": _born(31), "reason": REASON})
        assert (r.status_code, r.json()["detail"]) == (422, rider_ages.EVIDENCE_MISSING)
        ok = await _call(db, PA, "rider-1", {"birthdate": _born(31), "reason": REASON, "evidence_note": NOTE})
        assert ok.status_code == 200, ok.text
        intent = _intent(audit_rows)
        assert (intent["old_minor_status"], intent["loosens"]) == ("minor_13_to_17", True)
    run_db(check)



def test_a_correction_to_adult_does_what_an_18th_birthday_does_for_the_profile(audit_rows):
    """The lead's review of #1512: the profile's band is left for the coming-of-age step, which runs inside the
    correction (switch off here: the profile reads adult and its guardians' active links end, as at 18), is noted, and
    the guardian is told their access ends."""
    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200, resp.text
        [step] = resp.json()["adulthood"]
        assert step["student_profile_id"] == "stu-1" and "error" not in step
        prof = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        assert (prof["minor_status"], prof["minor_status_source"]) == ("adult", "birthdate_correction")
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        outcome = [meta for action, meta in audit_rows
                   if action == rider_ages.SUPPORT_AUDIT_ACTION and meta.get("phase") == "outcome"]
        assert outcome and outcome[0].get("adulthood") == [{k: v for k, v in step.items() if k != "outcome"}]
        [n] = await db.notifications.find({"user_id": "par-1"}, {"_id": 0}).to_list(5)
        assert "so messages to them no longer copy you." in n["summary"]
    run_db(check)


def test_a_stricter_linked_record_keeps_the_guardian_links_and_the_coming_of_age_step_waits(audit_rows):
    """CodeRabbit on #1512: the rider's own account still says 15, so the age readers keep 13 to 17. Ending the
    profile's guardian links now would contradict "messages to them still copy you for now", so the step waits: the
    links
    stay active, nothing is noted as done, and the cautious words are used."""
    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                   "birthdate": _born(15), "minor_status": "minor_13_to_17", "account_status": "active"})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "kid-1"}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and resp.json()["adulthood"] == [], resp.text
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        prof = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        assert prof.get("minor_status_source") != "birthdate_correction"
        # The profile keeps its own date, so nothing that reads it can take them for an adult before the step runs.
        assert prof["birthdate"] == _born(15) and prof.get("minor_status") != "adult"
        assert (resp.json()["adulthood_step"], resp.json()["profile_corrected"]) == ("waiting", False)
        outcome = [meta for action, meta in audit_rows
                   if action == rider_ages.SUPPORT_AUDIT_ACTION and meta.get("phase") == "outcome"]
        assert [w["id"] for w in outcome[0]["adulthood_waits_for"]] == ["kid-1"]
        [n] = await db.notifications.find({"user_id": "par-1"}, {"_id": 0}).to_list(5)
        assert "messages to them still copy you for now" in n["summary"] and "no longer copy you" not in n["summary"]
    run_db(check)


def test_an_unreadable_check_before_the_coming_of_age_step_waits_and_keeps_the_words_cautious(monkeypatch, audit_rows):
    """CodeRabbit on #1512: when the stricter-record check before the step can't be read, the step waits (the links
    stay), and although the read after the write finds nothing stricter, nobody is told their access ends."""
    real = rider_ages.records_that_disagree

    async def fails_before_the_step(db_, rider_after, new_status, **kw):
        if kw.get("skip_profile_ids"):
            raise RuntimeError("synthetic read failure before the step")
        return await real(db_, rider_after, new_status, **kw)
    monkeypatch.setattr(rider_ages, "records_that_disagree", fails_before_the_step)

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and resp.json()["adulthood"] == [], resp.text
        # Nothing else is stricter; the profile waiting at its old band is (the lead's reviewer on #1512).
        assert resp.json()["linked_records_disagree"] == [
            {"kind": "student_profile", "id": "stu-1", "minor_status": "minor_13_to_17"}], resp.text
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        outcome = [meta for action, meta in audit_rows
                   if action == rider_ages.SUPPORT_AUDIT_ACTION and meta.get("phase") == "outcome"]
        assert outcome[0]["adulthood_waits_for"] == "unread"
        [n] = await db.notifications.find({"user_id": "par-1"}, {"_id": 0}).to_list(5)
        assert "The change isn't finished yet." in n["summary"] and "no longer copy you" not in n["summary"]
    run_db(check)


def test_while_the_step_waits_a_guardian_read_of_the_profile_ends_no_link(audit_rows):
    """The lead's reviewer (1): student_guardians' read releases the links of a profile that reads adult
    (release_adult_guardian_links, on every read). While the step waits, the profile must not read adult."""
    from routes.student_guardians import _load_student_or_404

    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                   "birthdate": _born(15), "minor_status": "minor_13_to_17", "account_status": "active"})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "kid-1"}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and resp.json()["adulthood"] == [], resp.text
        await _load_student_or_404(db, {"id": "own-1", "role": "barn_owner", "barn_id": "barn-1"}, "stu-1")
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
    run_db(check)


def test_with_adulthood_on_the_sweep_leaves_a_waiting_step_until_the_stricter_record_agrees(monkeypatch, audit_rows):
    """The lead's reviewer (3): adulthood.sweep would finish the waiting step on its next run whatever the stricter
    record says. It skips the profile while the rider's account still says 15, and finishes once it says adult."""
    from core import adulthood
    monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")

    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                   "birthdate": _born(15), "minor_status": "minor_13_to_17", "account_status": "active"})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "kid-1"}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and resp.json()["adulthood"] == [], resp.text
        await adulthood.sweep(db)
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        assert await adulthood.case_for(db, "stu-1") is None
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(30), "minor_status": "adult"}})
        await adulthood.sweep(db)
        assert (await adulthood.case_for(db, "stu-1")) is not None
        prof = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        assert prof["minor_status"] == "adult" and "adulthood_waits_for" not in prof
    run_db(check)


def test_a_guardian_whose_link_ends_between_the_two_reads_is_not_told(monkeypatch):
    """The lead's reviewer (4): the two guardian reads are joined. A guardian in the first read whose link is revoked
    before the second is not told (only those still standing, or released by this correction's own step, are)."""
    real = rider_ages.guardians_for_rider
    reads = []

    async def revoked_after_the_first(db_, after_row):
        read = await real(db_, after_row)
        reads.append(read)
        if len(reads) == 1:
            assert "par-1" in read
            await db_.guardian_links.update_one({"id": "gl-1"}, {"$set": {"status": "revoked"}})
        return read
    monkeypatch.setattr(rider_ages, "guardians_for_rider", revoked_after_the_first)

    async def check(db):
        await _seed(db)
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})).status_code == 200
        assert len(reads) == 2 and await db.notifications.count_documents({"user_id": "par-1"}) == 0
    run_db(check)


def test_a_failed_step_for_an_ageless_profile_keeps_the_words_cautious(monkeypatch, audit_rows):
    """The lead's reviewer (2): the row's profile holds no age, so the readers see no stricter record after the write.
    If its coming-of-age step fails, nobody's access ended, so nobody is told it did; the outcome reads uncertain."""
    from core import birthdate_corrections as core_corrections

    async def fails(db_, profile_ids, **kw):
        return [{"student_profile_id": pid, "error": "RuntimeError"} for pid in profile_ids]
    monkeypatch.setattr(core_corrections, "come_of_age_profiles", fails)

    async def check(db):
        await _seed(db)
        await db.riders.update_one({"id": "rider-1"}, {"$unset": {"birthdate": "", "minor_status": ""}})
        await db.student_profiles.update_one({"id": "stu-1"}, {"$unset": {"birthdate": ""}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        # With its step failed, the ageless profile still has a standing guardian, so it still reads as a minor (B1(a)).
        assert resp.status_code == 200 and resp.json()["linked_records_disagree"] == [
            {"kind": "student_profile", "id": "stu-1", "minor_status": "minor_13_to_17"}], resp.text
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        [n] = await db.notifications.find({"user_id": "par-1"}, {"_id": 0}).to_list(5)
        assert "no longer copy you" not in n["summary"], n["summary"]
        assert "The change isn't finished yet." in n["summary"], n["summary"]
    run_db(check)


def test_supports_first_recording_near_the_line_needs_the_note_when_a_linked_record_holds_a_date(audit_rows):
    """The lead's review of #1512 (the blocker), on support's route: the row has no age and its profile stores 13 to 17
    beside a date that says adult. That date sets no old boundary, but it is a date, so this is no undated first
    recording: a first date a day from 18 is a change the barn may not make, and needs the written note."""
    async def check(db):
        await _seed(db)
        await db.riders.update_one({"id": "rider-1"}, {"$unset": {"birthdate": "", "minor_status": ""}})
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"birthdate": _born(18, days=30),
                                                                        "minor_status": "minor_13_to_17"}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(17, days=364), "reason": REASON})
        assert (resp.status_code, resp.json()["detail"]) == (422, rider_ages.EVIDENCE_MISSING), resp.text
    run_db(check)


def test_a_newer_correction_before_the_coming_of_age_step_stands(monkeypatch):
    """CodeRabbit on #1512: correction A (to adult) writes; correction B (back to 15) lands before A's coming-of-age
    step. The step is guarded on A's date, so B's band and the guardian links stand. A says it was replaced and tells no
    guardian: B tells them."""
    real = rider_ages.guardians_for_rider

    async def newer_correction_lands(db_, after_row):
        await db_.student_profiles.update_one({"id": "stu-1"}, {"$set": {"birthdate": _born(15),
                                                                          "minor_status": "minor_13_to_17"}})
        return await real(db_, after_row)
    monkeypatch.setattr(rider_ages, "guardians_for_rider", newer_correction_lands)

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200, resp.text
        assert resp.json()["adulthood"] == [{"student_profile_id": "stu-1", "skipped": "birthdate_changed_meanwhile"}]
        prof = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        assert (prof["birthdate"], prof["minor_status"]) == (_born(15), "minor_13_to_17")
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        assert resp.json()["adulthood_step"] == "replaced", resp.text
        assert await db.notifications.count_documents({"user_id": "par-1"}) == 0
    run_db(check)


def test_a_looser_linked_record_is_no_disagreement(audit_rows):
    """The lead's review of #1512: adult to 15 while the rider's account still says adult. The stricter band (the
    correction's) applies, so the notice says it is now recorded, not that guardian access hasn't changed."""
    async def check(db):
        await _seed(db, years=30)
        await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                   "birthdate": _born(30), "minor_status": "adult", "account_status": "active"})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "kid-1"}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})
        assert resp.status_code == 200 and resp.json()["linked_records_disagree"] == [], resp.text
        [n] = await db.notifications.find({"user_id": "par-1"}, {"_id": 0}).to_list(5)
        assert "is now recorded as 13 to 17" in n["summary"]
    run_db(check)


def test_if_the_linked_records_cannot_be_read_after_the_write_the_words_stay_cautious(monkeypatch):
    async def broken(db_, rider_after, new_status):
        raise RuntimeError("synthetic linked-record read failure")
    monkeypatch.setattr(rider_ages, "records_that_disagree", broken)

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})
        assert resp.status_code == 200 and resp.json()["linked_records_disagree"] is None, resp.text
        [n] = await db.notifications.find({"user_id": "par-1"}, {"_id": 0}).to_list(5)
        assert "messages to them still copy you for now" in n["summary"] and "now recorded as" not in n["summary"]
    run_db(check)


def test_a_first_recording_no_linked_record_dates_is_not_refused_near_the_line(audit_rows):
    """The lead's review of #1512: nothing was set, so a true 17-and-a-half year old's first date is recorded (a minor
    by a standing guardian, so the band before is 13-17, but no record holds a date to move)."""
    async def check(db):
        await _seed(db)
        await db.riders.update_one({"id": "rider-1"}, {"$unset": {"birthdate": "", "minor_status": ""}})
        await db.student_profiles.update_one({"id": "stu-1"}, {"$unset": {"birthdate": ""}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(17, 182), "reason": REASON})
        assert resp.status_code == 200, resp.text
        intent = _intent(audit_rows)
        assert (intent["old_minor_status"], intent["linked_minor_status"], intent["loosens"]) == (
            None, "minor_13_to_17", False)
    run_db(check)


@pytest.mark.parametrize("link", ["pending invite", "own profile"])
def test_support_never_corrects_someone_it_is_about_to_guard_or_is(link):
    async def check(db):
        await _seed(db)
        if link == "pending invite":
            await db.invites.insert_one({"id": "inv-1", "email": "pa1@example.test", "role": "parent", "status": "pending",
                                         "intended_student_profile_ids": ["stu-1"]})
            caller = {**PA, "email": "PA1@example.test"}
        else:
            await db.users.insert_one({"id": "pa-1", "role": "admin", "platform_role": "platform_admin",
                                       "barn_id": "platform", "student_profile_id": "stu-1", "account_status": "active"})
            caller = PA
        resp = await _call(db, caller, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 403 and resp.json()["detail"].startswith("Another member of EquineSync support corrects")
        assert (await _row(db))["birthdate"] == _born(15)
    run_db(check)


# --- the lead's reviewer on 11a72da0 -----------------------------------------------------------------------------------

async def _sibling(db, *, account_band=None, account_birthdate=None):
    """The rider's own account kid-1 (no age, unless given) links a second profile stu-2 with no age of its own; par-2's
    link stands on stu-2. The row's own profile stu-1 (15) has par-1."""
    await _seed(db)
    kid = {"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider", "account_status": "active"}
    if account_band:
        kid["minor_status"] = account_band
    if account_birthdate:
        kid["birthdate"] = account_birthdate
    await db.users.insert_many([kid, {"id": "par-2", "role": "parent", "barn_id": "barn-1", "full_name": "Second Parent",
                                      "account_status": "active"}])
    await db.student_profiles.insert_one({"id": "stu-2", "barn_id": "barn-1", "display_name": "Sam Rider",
                                          "linked_user_id": "kid-1", "status": "lesson_ready"})
    await db.guardian_links.insert_one({**_link("gl-2", "par-2"), "student_profile_id": "stu-2"})
    await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "kid-1"}})


def test_a_sibling_profile_of_unknown_age_with_a_standing_guardian_makes_the_step_wait(audit_rows):
    """B1(a): before_for reads such a profile as 13 to 17, so the stricter-record check does too: the step waits, both
    guardians keep their links, and nobody is told their access ends."""
    async def check(db):
        await _sibling(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and resp.json()["adulthood"] == [], resp.text
        for link in ("gl-1", "gl-2"):
            assert (await db.guardian_links.find_one({"id": link}))["status"] == "active", link
        for guardian in ("par-1", "par-2"):
            [n] = await db.notifications.find({"user_id": guardian}, {"_id": 0}).to_list(5)
            assert "no longer copy you" not in n["summary"], (guardian, n["summary"])
    run_db(check)


def test_only_a_guardian_the_step_released_is_told_their_access_ends(monkeypatch, audit_rows):
    """B1(b): with the stricter-record check made to find nothing, the step runs on the row's own profile and releases
    par-1 only. par-2, on the sibling profile, still stands, so they get the cautious words."""
    async def nothing_stricter(db_, rider_after, new_status, **kw):
        return []
    monkeypatch.setattr(rider_ages, "records_that_disagree", nothing_stricter)

    async def check(db):
        await _sibling(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and len(resp.json()["adulthood"]) == 1, resp.text
        assert (await db.guardian_links.find_one({"id": "gl-2"}))["status"] == "active"
        [one] = await db.notifications.find({"user_id": "par-1"}, {"_id": 0}).to_list(5)
        [two] = await db.notifications.find({"user_id": "par-2"}, {"_id": 0}).to_list(5)
        assert "so messages to them no longer copy you" in one["summary"], one["summary"]
        assert "no longer copy you" not in two["summary"] and "still copy you for now" in two["summary"], two["summary"]
    run_db(check)


async def _waiting(db):
    """stu-1 corrected to 30 while the rider's account still says 15: the step waits and the profile is marked."""
    await _seed(db)
    await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                               "birthdate": _born(15), "minor_status": "minor_13_to_17", "account_status": "active"})
    await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "kid-1"}})
    resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
    assert resp.status_code == 200 and resp.json()["adulthood"] == [], resp.text
    prof = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
    assert prof[rider_ages.WAITS_FIELD]["for_birthdate"] == _born(30), prof
    return prof


def test_the_waiting_mark_names_no_other_record(audit_rows):
    """N2: the mark carries the rider row, when, the date it waits for and the profile's own age it replaces, never
    another record's id or band (those stay in the audit row)."""
    from routes.student_guardians import _load_student_or_404

    async def check(db):
        await _waiting(db)
        doc = await _load_student_or_404(db, {"id": "own-1", "role": "barn_owner", "barn_id": "barn-1"}, "stu-1")
        assert set(doc[rider_ages.WAITS_FIELD]) == {"rider_id", "since", "for_birthdate", "over"}
        assert doc[rider_ages.WAITS_FIELD]["over"] == {"birthdate": doc["birthdate"], "minor_status": doc.get("minor_status")}
        assert "kid-1" not in str(doc[rider_ages.WAITS_FIELD])
        outcome = [meta for action, meta in audit_rows
                   if action == rider_ages.SUPPORT_AUDIT_ACTION and meta.get("phase") == "outcome"]
        assert [w["id"] for w in outcome[0]["adulthood_waits_for"]] == ["kid-1"]
    run_db(check)


def test_a_correction_back_to_a_minor_clears_the_waiting_mark(audit_rows):
    """B2(b): support corrects the profile back to 15; the mark is removed in the same write."""
    async def check(db):
        await _waiting(db)
        back = await _call(db, PA, "rider-1", {"birthdate": _born(15, days=10), "reason": REASON})
        assert back.status_code == 200, back.text
        prof = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        assert rider_ages.WAITS_FIELD not in prof and prof["birthdate"] == _born(15, days=10)
    run_db(check)


def test_with_adulthood_on_a_mark_for_another_date_is_dropped_and_the_case_opens(monkeypatch, audit_rows):
    """B2(a): the sweep honours the mark only while the profile's own age is the one the correction read."""
    from core import adulthood

    async def check(db):
        await _waiting(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"birthdate": _born(31)}})   # another date
        monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")
        await adulthood.sweep(db)
        prof = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        assert rider_ages.WAITS_FIELD not in prof
        assert await adulthood.case_for(db, "stu-1") is not None
    run_db(check)


def test_with_adulthood_on_an_account_whose_own_date_is_past_18_stops_the_wait(monkeypatch, audit_rows):
    """B2(c), narrowed by SF-3: the account is the profile's own rider account and keeps its stored 13 to 17 band, but
    its own readable date is now the adult date the wait is for: it agrees, and the case (which lifts its band) runs."""
    from core import adulthood

    async def check(db):
        await _waiting(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"linked_user_id": "kid-1"}})
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(30)}})   # band left as stored
        monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")
        await adulthood.sweep(db)
        assert await adulthood.case_for(db, "stu-1") is not None
    run_db(check)


def test_an_unreadable_profile_date_waits_as_it_is(audit_rows):
    """S1: the profile's date can't be read and it stores no band. While the step waits it stays exactly so, never
    beside the adult date (where it would read adult at once), so a guardian read ends no link."""
    from routes.student_guardians import _load_student_or_404

    async def check(db):
        await _seed(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"birthdate": "not-a-date"}})
        await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                   "birthdate": _born(15), "minor_status": "minor_13_to_17", "account_status": "active"})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "kid-1"}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and resp.json()["adulthood"] == [], resp.text
        prof = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        assert prof["birthdate"] == "not-a-date" and "minor_status" not in prof, prof
        await _load_student_or_404(db, {"id": "own-1", "role": "barn_owner", "barn_id": "barn-1"}, "stu-1")
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
    run_db(check)


# --- round 4: the lead's reviewer on 3b5a6179 -----------------------------------------------------------------------

def test_a_profile_that_already_reads_adult_stays_adult(monkeypatch, audit_rows):
    """BL-1: the profile's adulthood case completed (stored adult, an adult date) but the row still says 15, which the
    case leaves for staff review. Support's correction to adult keeps the profile adult: a completed case can't be
    claimed again, so a minor band written now would never lift."""
    from core import adulthood
    monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")

    async def check(db):
        await _seed(db)
        await db[adulthood.COLLECTION].insert_one({
            "id": "adt_done", "student_profile_id": "stu-1", "barn_id": "barn-1", "status": adulthood.COMPLETED,
            "adult_on": _born(0, days=10), "majority_age": 18, "threshold_version": "v1", "notices": {},
            "continuations": {}, "created_at": "2026-11-01T00:00:00+00:00", "history": []})
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {
            "birthdate": _born(18, days=10), "minor_status": "adult", "minor_status_source": "adulthood_transition"}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200, resp.text
        prof = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        assert (prof["birthdate"], prof["minor_status"]) == (_born(30), "adult"), prof
    run_db(check)


def test_a_guardian_the_step_released_is_told_access_ended_even_when_the_last_read_fails(monkeypatch, audit_rows):
    """SF-1: the step ran and ended par-1's link; the read after it failed, so the words are cautious for everyone
    else, but par-1, whose link this correction ended, is told it did."""
    real = rider_ages.records_that_disagree

    async def last_read_fails(db_, rider_after, new_status, **kw):
        if not kw.get("skip_profile_ids"):
            raise RuntimeError("synthetic read failure after the step")
        return await real(db_, rider_after, new_status, **kw)
    monkeypatch.setattr(rider_ages, "records_that_disagree", last_read_fails)

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and resp.json()["linked_records_disagree"] is None, resp.text
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        [n] = await db.notifications.find({"user_id": "par-1"}, {"_id": 0}).to_list(5)
        assert "so messages to them no longer copy you" in n["summary"], n["summary"]
    run_db(check)


async def _profiles_rider_account(db, *, linked):
    """kid-1 stores 13 to 17 but its own date is the correction's adult date. linked: the profile's own rider account
    (stu-1.linked_user_id), so the adulthood case lifts its band; else only named on the row."""
    await _seed(db)
    await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                               "birthdate": _born(30), "minor_status": "minor_13_to_17", "account_status": "active"})
    await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "kid-1"}})   # the row names the account either way
    if linked:
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"linked_user_id": "kid-1"}})


def test_with_adulthood_off_the_step_itself_lifts_the_profiles_own_account(audit_rows):
    """Round 5 (1), and the sixth round (F7): the account agrees by its date and only its stored band is behind. With
    the switch off no case lifts that band, and waiting for it would never end (the date is already right, so support
    has nothing to correct). The step lifts it: the link ends, the account reads adult, and no record disagrees."""
    async def check(db):
        await _profiles_rider_account(db, linked=True)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and resp.json()["adulthood_step"] == "done", resp.text
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        assert (await db.users.find_one({"id": "kid-1"}))["minor_status"] == "adult"
        assert resp.json()["linked_records_disagree"] == [], resp.text
        [row] = resp.json()["adulthood"]
        assert row["accounts_updated"] == [{"id": "kid-1", "old_minor_status": "minor_13_to_17"}]
        [lifted] = [m for action, m in audit_rows if action == "identity.adulthood.account_updated"]
        assert lifted["before"] == {"minor_status": "minor_13_to_17"} and lifted["student_profile_id"] == "stu-1"
    run_db(check)


def test_with_adulthood_on_the_profiles_own_account_agrees_and_the_case_lifts_it(monkeypatch, audit_rows):
    """SF-3 with the switch on: the account is the step profile's own rider account, stores 13 to 17, and its own date
    is the correction's. The case lifts its band, so it agrees: the step runs, the link ends, and the account reads
    adult afterwards."""
    monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")

    async def check(db):
        await _profiles_rider_account(db, linked=True)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and len(resp.json()["adulthood"]) == 1, resp.text
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        assert (await db.users.find_one({"id": "kid-1"}))["minor_status"] == "adult"
    run_db(check)


def test_the_profiles_own_account_with_a_different_adult_date_still_holds_the_step(monkeypatch, audit_rows):
    """SF-3: the profile's own rider account stores 13 to 17 and its own date says adult, but it isn't the date this
    correction records. The two records still disagree on the person's age, so it doesn't agree: the step waits (with
    adulthood on, where only the date decides)."""
    monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")

    async def check(db):
        await _profiles_rider_account(db, linked=True)
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(25)}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and resp.json()["adulthood"] == [], resp.text
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
    run_db(check)


def test_an_account_only_named_on_the_row_still_holds_the_step(audit_rows):
    """SF-3: the same account, but not the profile's own rider account: no case lifts its band, so it still disagrees
    and the step waits."""
    async def check(db):
        await _profiles_rider_account(db, linked=False)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and resp.json()["adulthood"] == [], resp.text
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
    run_db(check)


def test_with_adulthood_on_a_barns_back_correction_of_the_row_keeps_the_wait(monkeypatch, audit_rows):
    """SF-4: while the profile waits, the account comes to agree, but the barn corrects the row itself back to 15. The
    row is a record the age readers consult, so the wait holds and no case opens."""
    from core import adulthood

    async def check(db):
        await _waiting(db)
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(30), "minor_status": "adult"}})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"birthdate": _born(15), "minor_status": "minor_13_to_17"}})
        monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")
        await adulthood.sweep(db)
        assert await adulthood.case_for(db, "stu-1") is None
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
    run_db(check)


def test_with_adulthood_on_a_due_scheduled_case_waits_with_the_profile(monkeypatch, audit_rows):
    """Notes: a case scheduled before the correction is due now; the sweep's due-case pass must not complete it while
    the profile still waits."""
    from core import adulthood

    async def check(db):
        await _waiting(db)
        await db[adulthood.COLLECTION].insert_one({
            "id": "adt_due", "student_profile_id": "stu-1", "barn_id": "barn-1", "status": adulthood.SCHEDULED,
            "adult_on": _today().isoformat(), "majority_age": 18, "threshold_version": "v1", "notices": {},
            "continuations": {}, "created_at": "2026-11-01T00:00:00+00:00", "history": []})
        monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")
        await adulthood.sweep(db)
        assert (await db[adulthood.COLLECTION].find_one({"id": "adt_due"}))["status"] == adulthood.SCHEDULED
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
    run_db(check)


def test_with_adulthood_on_a_guardian_is_told_when_the_wait_ends(monkeypatch, audit_rows):
    """Notes: par-1 was told "messages to them still copy you for now". When the records come to agree, the sweep runs
    the
    case and ends their link; they are told so."""
    from core import adulthood

    async def check(db):
        await _waiting(db)
        await db.notifications.delete_many({})
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(30), "minor_status": "adult"}})
        monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")
        await adulthood.sweep(db)
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        notes = await db.notifications.find({"user_id": "par-1", "event_type": "adulthood_wait_ended"},
                                            {"_id": 0}).to_list(10)
        assert [n["summary"] for n in notes] == ["Sam Rider is now recorded as 18 or over, so messages to them no longer "
                                                 "copy you. Your guardian access doesn't end at 18."], notes
    run_db(check)


def test_the_sweep_drops_only_the_mark_it_read(audit_rows):
    """Notes: the sweep's removal of a stale mark is guarded on the profile as read, so a mark a newer correction wrote
    meanwhile stays."""
    from core import adulthood

    async def check(db):
        prof = await _waiting(db)
        newer = {**prof[rider_ages.WAITS_FIELD], "since": "2026-12-01T00:00:00+00:00"}
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {rider_ages.WAITS_FIELD: newer}})
        await adulthood.drop_waiting_mark(db, prof)
        assert (await db.student_profiles.find_one({"id": "stu-1"}))[rider_ages.WAITS_FIELD] == newer
        await adulthood.drop_waiting_mark(db, await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0}))
        assert rider_ages.WAITS_FIELD not in await db.student_profiles.find_one({"id": "stu-1"})
    run_db(check)


# --- round 5: the lead's reviewer on a7f8b6c4 -----------------------------------------------------------------------

def test_a_completed_case_keeps_the_profile_adult_after_a_correction_down_and_back_up(monkeypatch, audit_rows):
    """Round 5 (2): the adulthood case COMPLETED. Support corrects the date to 15 (the profile is written 13 to 17),
    then back to 30. Nothing can claim a completed case again, so the profile is written adult, not left at 13 to 17
    for good with every sweep getting nothing back from complete()."""
    from core import adulthood
    monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")

    async def check(db):
        await _seed(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {
            "birthdate": _born(18, days=10), "minor_status": "adult", "minor_status_source": "adulthood_transition"}})
        await db[adulthood.COLLECTION].insert_one({
            "id": "adt_done", "student_profile_id": "stu-1", "barn_id": "barn-1", "status": adulthood.COMPLETED,
            "adult_on": _born(0, days=10), "majority_age": 18, "threshold_version": "v1", "notices": {},
            "continuations": {}, "created_at": "2026-11-01T00:00:00+00:00", "history": []})
        down = await _call(db, PA, "rider-1", {"birthdate": _born(15, days=20), "reason": REASON})
        assert down.status_code == 200, down.text
        assert (await db.student_profiles.find_one({"id": "stu-1"}))["minor_status"] == "minor_13_to_17"
        up = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert up.status_code == 200, up.text
        assert (await db.student_profiles.find_one({"id": "stu-1"}))["minor_status"] == "adult"
    run_db(check)


def test_with_adulthood_on_a_continuing_guardian_is_not_told_their_access_ended(monkeypatch, audit_rows):
    """Round 5 (3): par-1 chose to continue for billing. When the wait ends and the case completes, their link moves to
    continuing, not ended: they get complete()'s own "continued access has started", never "access has ended"."""
    from core import adulthood

    async def check(db):
        await _waiting(db)
        await db[adulthood.COLLECTION].insert_one({
            "id": "adt_cont", "student_profile_id": "stu-1", "barn_id": "barn-1", "status": adulthood.SCHEDULED,
            "adult_on": _today().isoformat(), "majority_age": 18, "threshold_version": "v1", "notices": {},
            "continuations": {"gl-1": {"billing": True, "horse_care": False}},
            "created_at": "2026-11-01T00:00:00+00:00", "history": []})
        await db.notifications.delete_many({})
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(30), "minor_status": "adult"}})
        monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")
        await adulthood.sweep(db)
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"   # no choice is needed (#1672)
        notes = await db.notifications.find({"user_id": "par-1"}, {"_id": 0}).to_list(10)
        assert not any("guardian access has ended" in n.get("summary", "") for n in notes), notes
    run_db(check)


def test_the_steps_own_removal_of_the_mark_keeps_a_newer_one(monkeypatch, audit_rows):
    """Round 5 (4): the coming-of-age step finishes and removes a waiting mark only as it read it; a mark a newer
    correction wrote meanwhile stays, and so do the profile's date and the guardian's link."""
    from core import birthdate_corrections as core_corrections

    async def check(db):
        prof = await _waiting(db)
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(30), "minor_status": "adult"}})
        newer = {**prof[rider_ages.WAITS_FIELD], "since": "2026-12-01T00:00:00+00:00"}
        real, calls = core_corrections._active_guardian_ids, []

        async def newer_mark_lands(db_, profile_id):   # once, after the step read the profile (it reads links twice)
            calls.append(1)
            if len(calls) == 1:
                await db_.student_profiles.update_one({"id": profile_id}, {"$set": {rider_ages.WAITS_FIELD: newer}})
            return await real(db_, profile_id)
        monkeypatch.setattr(core_corrections, "_active_guardian_ids", newer_mark_lands)
        rows = await core_corrections.come_of_age_profiles(db, ["stu-1"])
        assert rows == [{"student_profile_id": "stu-1", "skipped": "birthdate_changed_meanwhile"}] and calls, rows
        after = await db.student_profiles.find_one({"id": "stu-1"})
        assert after[rider_ages.WAITS_FIELD] == newer and after["birthdate"] == _born(15)
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
    run_db(check)



def test_a_stricter_record_that_appears_before_the_step_makes_it_wait(monkeypatch, audit_rows):
    """N1 (in round 5): the step's first check found nothing stricter, but a stricter record appears before the case
    completes. The completion reads again once it holds the case, gives the case back and leaves the profile waiting."""
    from core import adulthood
    monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")
    real, calls = rider_ages.records_that_disagree, []

    async def appears_later(db_, rider_after, new_status, **kw):
        if kw.get("skip_profile_ids"):
            calls.append(1)
            if len(calls) == 1:
                return []   # the step's first check
            return [{"kind": "account", "id": "kid-1", "minor_status": "minor_13_to_17"}]
        return await real(db_, rider_after, new_status, **kw)
    monkeypatch.setattr(rider_ages, "records_that_disagree", appears_later)

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and resp.json()["adulthood_step"] == "waiting" and len(calls) == 2, resp.text
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        prof = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        assert prof[rider_ages.WAITS_FIELD]["for_birthdate"] == _born(30) and prof["birthdate"] == _born(15), prof
        assert (await adulthood.case_for(db, "stu-1"))["status"] == adulthood.SCHEDULED
    run_db(check)


def test_with_adulthood_on_an_account_carrying_the_profile_id_is_read_by_the_wait_check(monkeypatch, audit_rows):
    """N6 (in round 5): complete() lifts every account carrying the profile's id (adulthood.rider_user_ids), not only
    those named on the row. The wait check reads them too: kid-2 carries stu-1, stores 13 to 17 with a date of 15, and
    isn't named on the row, so the step waits rather than lift a 15-year-old's account to adult."""
    monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")

    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "kid-2", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                   "birthdate": _born(15), "minor_status": "minor_13_to_17", "account_status": "active",
                                   "student_profile_id": "stu-1"})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200 and resp.json()["adulthood"] == [], resp.text
        assert (await db.users.find_one({"id": "kid-2"}))["minor_status"] == "minor_13_to_17"
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
    run_db(check)
