"""Correcting a recorded date of birth (lead, 9 Nov 2026 19:58Z), behind IDENTITY_FEATURES=birthdate_required.

EquineSync's platform admins (super_admin, platform_admin, support_admin) only, after a fresh step-up; a reason is
required, and a required intent row with the old and new date and who is written before anything changes; moving
someone from under 18 to 18 or over (as the app reads them) also needs a written evidence note; the account holder
and every guardian who may be told about them are told. Refused: your own account, an ended account, another platform
account unless super_admin, and an account whose age a barn record holds. Real MongoDB, in process; the clock is
pinned (minor_safety._today_utc).
"""
from __future__ import annotations

import inspect
from datetime import date

import httpx
import pytest
from fastapi import FastAPI

from privileged_session_support import proven_verdict
from test_care_editor_recovery import run_db
from routes import birthdate_corrections as routes
from routes.student_guardians import _default_authority_scopes

PA = {"id": "pa-1", "role": "admin", "platform_role": "platform_admin", "barn_id": "platform",
      "_privileged_session": proven_verdict()}
SA = {**PA, "id": "sa-1", "platform_role": "super_admin"}
OWNER = {"id": "own-1", "role": "barn_owner", "barn_id": "barn-1", "platform_role": None}
REASON = "Typed 2019 for 1979 at sign-in; support ticket S-12"
NOTE = "Passport seen on a video call, born 15 Aug 1979"
PATH = "/api/admin/identity/birthdate-corrections/{}"


@pytest.fixture(autouse=True)
def audit_rows(monkeypatch):
    rows = []

    async def capture(**kwargs):
        rows.append((kwargs.get("action"), kwargs.get("metadata") or {}))
        return "row"
    monkeypatch.setattr("core.audit.record", capture)
    monkeypatch.setattr("core.audit.record_required", capture)
    monkeypatch.setattr("core.audit.record_denial", lambda *a, **k: None)
    from core import minor_safety, minor_sender_policy
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: date(2026, 11, 9))
    monkeypatch.setattr(minor_sender_policy, "in_effect", lambda: False)
    return rows


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required")


def _intent(rows):
    return next(meta for action, meta in rows if action == "account.birthdate_corrected.intent")


async def _call(db, user, user_id, body):
    app = FastAPI()

    async def get_user():
        return dict(user)
    app.include_router(routes.build_router(db=db, get_current_user=get_user), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.post(PATH.format(user_id), json=body)


def _link(link_id, guardian, **extra):
    """A guardian link in the shape POST /student-profiles/{id}/guardian-links writes."""
    return {"id": link_id, "barn_id": "barn-1", "student_profile_id": "stu-1", "guardian_user_id": guardian,
            "relationship": "parent", "is_primary": False, "status": "active", "consent_status": "granted",
            "authority_scopes": _default_authority_scopes(), "restricted_scopes": [], "restricted_workflows": [],
            "disputed": False, "version": 1, **extra}


async def _seed(db, *, birthdate="2019-08-15", status="under_13"):
    await db.barns.insert_one({"id": "barn-1", "name": "Synthetic Barn", "status": "active"})
    await db.users.insert_many([
        {"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider", "birthdate": birthdate,
         "minor_status": status, "account_status": "active"},
        {"id": "par-1", "role": "parent", "barn_id": "barn-1", "full_name": "Pat Parent", "account_status": "active"},
        {"id": "par-2", "role": "parent", "barn_id": "barn-1", "full_name": "Old Parent", "account_status": "active"},
        {"id": "pa-2", "role": "admin", "platform_role": "platform_admin", "barn_id": "platform", "full_name": "Other PA",
         "birthdate": "1990-01-01", "minor_status": "adult", "account_status": "active"},
    ])
    # The barn's profile names the rider and holds no age of its own (so it does not speak for the age).
    await db.student_profiles.insert_one({"id": "stu-1", "barn_id": "barn-1", "linked_user_id": "kid-1",
                                          "status": "lesson_ready", "display_name": "Sam Rider"})
    await db.guardian_links.insert_many([_link("gl-1", "par-1"), _link("gl-2", "par-2", status="revoked")])


def test_switch_off_the_route_is_not_there():
    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 404
        assert (await db.users.find_one({"id": "kid-1"}))["birthdate"] == "2019-08-15"
    run_db(check)


@pytest.mark.parametrize("role", ["read_only_auditor", "billing_admin"])
def test_only_support_level_platform_roles_with_a_fresh_step_up_correct(on, role):
    async def check(db):
        await _seed(db)
        body = {"birthdate": "2018-08-15", "reason": REASON}
        assert (await _call(db, OWNER, "kid-1", body)).status_code == 403
        assert (await _call(db, {**PA, "platform_role": role}, "kid-1", body)).status_code == 403
        stale = {**PA, "_privileged_session": proven_verdict(step_up=False)}
        assert (await _call(db, stale, "kid-1", body)).status_code == 403
        assert (await db.users.find_one({"id": "kid-1"}))["birthdate"] == "2019-08-15"
        support = {**PA, "platform_role": "support_admin"}
        assert (await _call(db, support, "kid-1", body)).status_code == 200
    run_db(check)


def test_own_ended_and_other_platform_accounts_are_refused(on):
    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "pa-1", "role": "admin", "platform_role": "platform_admin", "barn_id": "platform",
                                   "birthdate": "1990-01-01", "minor_status": "adult", "account_status": "active"})
        await db.users.insert_one({"id": "gone-1", "role": "rider", "full_name": "Deleted User", "birthdate": "2019-01-01",
                                   "minor_status": "under_13", "account_status": "deleted"})
        body = {"birthdate": "1985-01-01", "reason": REASON, "evidence_note": NOTE}
        assert (await _call(db, PA, "pa-1", body)).status_code == 403          # your own
        assert (await _call(db, PA, "gone-1", body)).status_code == 404        # ended
        assert (await _call(db, PA, "pa-2", body)).status_code == 403          # another platform account
        assert (await _call(db, SA, "pa-2", body)).status_code == 200          # a super admin may
        assert (await db.users.find_one({"id": "gone-1"}))["birthdate"] == "2019-01-01"
    run_db(check)


def test_an_age_a_barn_record_holds_is_the_barns_to_correct(on):
    async def check(db):
        await _seed(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"birthdate": "2019-08-15", "minor_status": "under_13"}})
        resp = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 409 and "barn" in resp.json()["detail"]
        assert (await db.users.find_one({"id": "kid-1"}))["minor_status"] == "under_13"
        assert await db.notifications.count_documents({}) == 0
    run_db(check)


def test_a_reason_is_required_and_the_intent_is_audited_before_anything_changes(on, audit_rows):
    async def check(db):
        await _seed(db)
        short = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": "typo"})
        assert short.status_code == 422 and "why" in short.json()["detail"]
        for odd in ("20180815", "2018-W33-3"):
            assert (await _call(db, PA, "kid-1", {"birthdate": odd.ljust(10)[:10], "reason": REASON})).status_code == 422
        resp = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        assert resp.status_code == 200, resp.text
        row = await db.users.find_one({"id": "kid-1"})
        assert (row["birthdate"], row["minor_status"], row["minor_status_basis"]) == ("2018-08-15", "under_13", "birthdate")
        intent = _intent(audit_rows)
        assert {k: intent[k] for k in ("old_birthdate", "old_minor_status", "new_birthdate", "new_minor_status",
                                       "reason", "evidence_note", "to_adult")} == {
            "old_birthdate": "2019-08-15", "old_minor_status": "under_13", "new_birthdate": "2018-08-15",
            "new_minor_status": "under_13", "reason": REASON, "evidence_note": None, "to_adult": False}
    run_db(check)


def test_an_audit_outage_changes_nothing_and_tells_no_one(on, monkeypatch):
    from core.audit import AuditUnavailable

    async def down(**kwargs):
        raise AuditUnavailable(action=kwargs.get("action") or "account.birthdate_corrected.intent")
    monkeypatch.setattr("core.audit.record_required", down)

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        assert resp.status_code == 503
        row = await db.users.find_one({"id": "kid-1"})
        assert (row["birthdate"], row["minor_status"]) == ("2019-08-15", "under_13")
        assert await db.notifications.count_documents({}) == 0
    run_db(check)


@pytest.mark.parametrize("birthdate,status", [("2019-08-15", "under_13"), ("2012-01-01", "adult")],
                         ids=["under-13", "stale-adult-band-with-a-minor-date"])
def test_moving_someone_under_18_to_18_or_over_needs_a_written_evidence_note(on, audit_rows, birthdate, status):
    async def check(db):
        await _seed(db, birthdate=birthdate, status=status)
        without = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON})
        assert without.status_code == 422 and "evidence" in without.json()["detail"]
        assert (await db.users.find_one({"id": "kid-1"}))["birthdate"] == birthdate
        resp = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200, resp.text
        row = await db.users.find_one({"id": "kid-1"})
        assert (row["birthdate"], row["minor_status"]) == ("1979-08-15", "adult")
        assert "minor_status_basis" not in row
        assert _intent(audit_rows)["evidence_note"] == NOTE and _intent(audit_rows)["to_adult"] is True
    run_db(check)


def test_the_account_holder_and_each_guardian_who_stands_are_told(on):
    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        assert resp.json()["notified"] == 2
        rows = {n["user_id"]: n for n in await db.notifications.find({}, {"_id": 0}).to_list(10)}
        assert set(rows) == {"kid-1", "par-1"}                     # the revoked guardian is not told
        assert rows["kid-1"]["category"] == "account" and "2018-08-15" in rows["kid-1"]["summary"]
        assert rows["par-1"]["title"] == "Sam Rider's date of birth was corrected"
        assert "support@equine-sync.com" in rows["par-1"]["summary"]
    run_db(check)


@pytest.mark.parametrize("case", ["withheld-by-a-protected-report", "suspended-account", "disputed-link"])
def test_a_guardian_who_may_not_be_told_is_not(on, case):
    async def check(db):
        await _seed(db)
        if case == "withheld-by-a-protected-report":
            await db.safeguarding_reports.insert_one({"id": "rep-1", "student_profile_id": "stu-1", "about_user_id": "par-1",
                                                      "guardian_notice_exception": True, "status": "open"})
        elif case == "suspended-account":
            await db.users.update_one({"id": "par-1"}, {"$set": {"account_status": "suspended"}})
        else:
            await db.guardian_links.update_one({"id": "gl-1"}, {"$set": {"disputed": True}})
        resp = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        assert resp.status_code == 200, resp.text
        told = {n["user_id"] for n in await db.notifications.find({}, {"_id": 0}).to_list(10)}
        assert "par-1" not in told and "kid-1" in told
    run_db(check)


def test_a_guardian_withheld_for_one_linked_profile_is_told_through_no_other(on):
    """The account links two profiles the guardian stands for; a protected report withholds them on one. They are one
    person's profiles, so the guardian is told through neither (guardians_for_profile_ids, CodeRabbit on #1504)."""
    async def check(db):
        await _seed(db)
        await db.student_profiles.insert_one({"id": "stu-2", "barn_id": "barn-1", "linked_user_id": "kid-1",
                                              "status": "lesson_ready", "display_name": "Sam Rider"})
        await db.guardian_links.insert_one({**_link("gl-3", "par-1"), "student_profile_id": "stu-2"})
        await db.safeguarding_reports.insert_one({"id": "rep-1", "student_profile_id": "stu-1", "about_user_id": "par-1",
                                                  "guardian_notice_exception": True, "status": "open"})
        resp = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        assert resp.status_code == 200, resp.text
        told = {n["user_id"] for n in await db.notifications.find({}, {"_id": 0}).to_list(10)}
        assert told == {"kid-1"}
    run_db(check)


def test_with_the_minor_sender_policy_on_the_holders_notice_goes_through_its_routing(on, monkeypatch):
    from core import in_app_notices, minor_sender_policy
    monkeypatch.setattr(minor_sender_policy, "in_effect", lambda: True)
    calls = []

    async def capture(db, doc, *, already_routed=False, **kwargs):
        calls.append((doc["user_id"], already_routed))
    monkeypatch.setattr(in_app_notices, "insert_one", capture)

    async def check(db):
        await _seed(db)
        assert (await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})).status_code == 200
        # C47 routes the holder's row (guardian-only under 13, copies for 13 to 17); each checked guardian still gets
        # their own row, as an adult told about their ward.
        assert calls == [("kid-1", False), ("par-1", True)]
    run_db(check)


def test_one_notice_that_cannot_be_written_never_stops_the_others(on, monkeypatch):
    from core import in_app_notices
    real = in_app_notices.insert_one

    async def flaky(db, doc, **kwargs):
        if doc["user_id"] == "kid-1":
            raise RuntimeError("notice store hiccup")
        return await real(db, doc, **kwargs)
    monkeypatch.setattr(in_app_notices, "insert_one", flaky)

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        assert resp.status_code == 200 and resp.json()["notified"] == 1
        assert {n["user_id"] for n in await db.notifications.find({}, {"_id": 0}).to_list(10)} == {"par-1"}
    run_db(check)


def test_the_same_date_or_a_date_that_changed_meanwhile_is_refused(on, monkeypatch, audit_rows):
    async def check(db):
        await _seed(db)
        same = await _call(db, PA, "kid-1", {"birthdate": "2019-08-15", "reason": REASON})
        assert same.status_code == 409
        from core import birthdate_corrections
        real_plan = birthdate_corrections.plan
        moved = []

        def plan_then_someone_else_writes(target, **kwargs):
            change = real_plan(target, **kwargs)
            moved.append(target["id"])        # the real write below races this read
            return change
        monkeypatch.setattr(birthdate_corrections, "plan", plan_then_someone_else_writes)
        real_apply = birthdate_corrections.apply

        async def apply_after_a_concurrent_write(db_, target, change):
            await db_.users.update_one({"id": target["id"]}, {"$set": {"birthdate": "2017-01-01"}})
            return await real_apply(db_, target, change)   # the real compare-and-set, on the date that was read
        monkeypatch.setattr(birthdate_corrections, "apply", apply_after_a_concurrent_write)
        raced = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        assert raced.status_code == 409 and "meanwhile" in raced.json()["detail"] and moved == ["kid-1"]
        assert (await db.users.find_one({"id": "kid-1"}))["birthdate"] == "2017-01-01"
    run_db(check)


def test_the_step_up_comes_before_any_read_and_the_route_is_classified():
    src = inspect.getsource(routes.build_router)
    body = src[src.index("async def correct_birthdate("):]
    assert body.index("privileged_session.enforce_step_up(user)") < body.index("await ")
    from core import audit_policy
    assert audit_policy.classify("POST", "/api/admin/identity/birthdate-corrections/{user_id}") == "outside_p01e"


# ------------------------------------------------------------------ moving someone to adult: their 18th birthday

def test_switch_off_a_correction_to_adult_keeps_guardian_access_as_turning_18_does(on):
    """21 December 2026 (#1672): turning 18 ends no guardian link, so neither does a correction to 18 or over."""
    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200, resp.text
        link = await db.guardian_links.find_one({"id": "gl-1"})
        assert link["status"] == "active" and "revoked_reason" not in link
        assert (await db.student_profiles.find_one({"id": "stu-1"}))["minor_status"] == "adult"
        assert resp.json()["adulthood"] == [{"student_profile_id": "stu-1", "guardian_links_ended": 0}]
    run_db(check)


def test_with_the_adulthood_transition_on_a_correction_completes_it_today(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required, adulthood_transition")

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200, resp.text
        case = await db.adulthood_transitions.find_one({"student_profile_id": "stu-1"}, {"_id": 0})
        assert (case["status"], case["adult_on"]) == ("completed", "2026-11-09")
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        assert (await db.users.find_one({"id": "kid-1"}))["minor_status"] == "adult"
    run_db(check)


def test_with_the_adulthood_transition_on_a_guardians_stored_choice_changes_nothing(monkeypatch):
    """A choice to continue stored before 21 December 2026 isn't needed: the link stays as it is (#1672)."""
    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required, adulthood_transition")

    async def check(db):
        await _seed(db)
        await db.adulthood_transitions.insert_one({
            "id": "adt_1", "student_profile_id": "stu-1", "barn_id": "barn-1", "majority_age": 18,
            "threshold_version": "default", "adult_on": "2031-08-15", "status": "scheduled", "notices": {},
            "continuations": {"gl-1": {"billing": True, "horse_care": False}}, "history": []})
        resp = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200, resp.text
        case = await db.adulthood_transitions.find_one({"id": "adt_1"}, {"_id": 0})
        assert case["status"] == "completed" and any(h.get("action") == "brought_forward" for h in case["history"])
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
    run_db(check)


def test_a_correction_to_a_minor_leaves_guardian_links_as_they_are(on):
    async def check(db):
        await _seed(db, birthdate="2012-01-01", status="minor_13_to_17")
        resp = await _call(db, PA, "kid-1", {"birthdate": "2018-01-01", "reason": REASON})
        assert resp.status_code == 200 and resp.json()["adulthood"] == []
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
    run_db(check)


def test_a_notice_c47_holds_is_recorded_for_support(on, monkeypatch, audit_rows):
    from core import in_app_notices, minor_sender_policy
    monkeypatch.setattr(minor_sender_policy, "in_effect", lambda: True)

    class Held:
        held, guardian_only = True, False

    async def held(db, doc, **kwargs):
        return Held()
    monkeypatch.setattr(in_app_notices, "insert_one", held)

    async def check(db):
        await _seed(db, birthdate="2012-01-01", status="minor_13_to_17")
        resp = await _call(db, PA, "kid-1", {"birthdate": "2011-01-01", "reason": REASON})
        assert resp.status_code == 200 and resp.json()["notified"] == 1      # the guardian's own row
        held_rows = [meta for action, meta in audit_rows if action == "account.birthdate_corrected.notice_held"]
        assert held_rows and held_rows[0]["held_for"] == ["kid-1"] and "C47" in held_rows[0]["reason"]
    run_db(check)


def test_an_age_on_a_rider_row_behind_an_ageless_profile_is_still_the_barns(on):
    async def check(db):
        await _seed(db)
        await db.riders.insert_one({"id": "row-1", "barn_id": "barn-1", "user_id": "kid-1",
                                    "birthdate": "2019-08-15", "minor_status": "under_13"})
        resp = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 409 and "barn" in resp.json()["detail"]
        assert (await db.users.find_one({"id": "kid-1"}))["minor_status"] == "under_13"
    run_db(check)


@pytest.mark.parametrize("new_date,to_adult", [("2018-08-15", False), ("2012-08-15", False), ("1979-08-15", True)],
                         ids=["still-under-13", "now-13-to-17", "to-adult"])
def test_with_c47_on_the_real_writer_still_tells_each_guardian(on, monkeypatch, new_date, to_adult):
    """The real in-app writer, with C47 in effect: the holder's row is routed by C47 (it finds no guardian to copy for
    an account whose age its profile does not hold), and each checked guardian is told in their own row."""
    from core import minor_sender_policy
    monkeypatch.setattr(minor_sender_policy, "in_effect", lambda: True)

    async def check(db):
        await _seed(db)
        body = {"birthdate": new_date, "reason": REASON, **({"evidence_note": NOTE} if to_adult else {})}
        resp = await _call(db, PA, "kid-1", body)
        assert resp.status_code == 200, resp.text
        rows = await db.notifications.find({}, {"_id": 0, "user_id": 1, "title": 1}).to_list(10)
        users = [r["user_id"] for r in rows]
        assert users.count("par-1") == 1                            # told once, never twice
        assert resp.json()["notified"] == len(rows)                 # counts only rows that reached someone
    run_db(check)


def test_a_profile_whose_adulthood_fails_never_stops_the_notices_and_is_noted(on, monkeypatch, audit_rows):
    from core import birthdate_corrections

    async def broken(db_, profile_id, **kwargs):
        raise RuntimeError("adulthood store hiccup")
    monkeypatch.setattr(birthdate_corrections, "come_of_age_one", broken)

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200, resp.text
        assert resp.json()["adulthood"] == [{"student_profile_id": "stu-1", "error": "RuntimeError"}]
        assert {n["user_id"] for n in await db.notifications.find({}, {"_id": 0}).to_list(10)} == {"kid-1", "par-1"}
        noted = [meta for action, meta in audit_rows if meta.get("adulthood")]
        assert noted and noted[-1]["adulthood"] == [{"student_profile_id": "stu-1", "error": "RuntimeError"}]
    run_db(check)


@pytest.mark.parametrize("features", ["birthdate_required", "birthdate_required, adulthood_transition"],
                         ids=["adulthood-off", "adulthood-on"])
def test_support_may_correct_its_own_correction_again(monkeypatch, features):
    """The adult status a correction wrote on an ageless profile is support's own entry, not a barn record."""
    monkeypatch.setenv("IDENTITY_FEATURES", features)

    async def check(db):
        await _seed(db)
        # The barn's usual shape: a rider row naming the account and linking its profile (no age of its own).
        await db.riders.insert_one({"id": "row-1", "barn_id": "barn-1", "user_id": "kid-1", "student_profile_id": "stu-1"})
        first = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": NOTE})
        assert first.status_code == 200, first.text
        again = await _call(db, PA, "kid-1", {"birthdate": "1997-08-15", "reason": "Second typo: 1979 should be 1997"})
        assert again.status_code == 200, again.text
        assert (await db.users.find_one({"id": "kid-1"}))["birthdate"] == "1997-08-15"
    run_db(check)


def test_a_guardian_is_told_messages_no_longer_copy_them_when_the_rider_is_moved_to_adult(on):
    async def check(db):
        await _seed(db)
        await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": NOTE})
        notice = await db.notifications.find_one({"user_id": "par-1"}, {"_id": 0})
        assert "so messages to them no longer copy you. Your guardian access doesn't end at 18." in notice["summary"]
    run_db(check)


# ------------------------------------------------------------------ the lead's review of #1512

def test_support_never_corrects_someone_it_is_a_guardian_of(on):
    async def check(db):
        await _seed(db)
        await db.guardian_links.insert_one({**_link("gl-pa", "pa-1"), "status": "revoked"})   # any link at all
        resp = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        assert resp.status_code == 403 and resp.json()["detail"].startswith("Another member of EquineSync support corrects")
        assert (await db.users.find_one({"id": "kid-1"}))["birthdate"] == "2019-08-15"
    run_db(check)


def test_with_c47_on_a_copy_to_a_guardian_withheld_on_another_profile_is_dropped(on, monkeypatch, audit_rows):
    """The writer routes through one profile (stu-2 here) and checks withholding there only; the guardian is withheld
    on stu-1, the same person's other profile, so their copy is dropped and the holder's notice is recorded as held."""
    from core import minor_sender_policy
    monkeypatch.setattr(minor_sender_policy, "in_effect", lambda: True)

    async def check(db):
        await _seed(db)
        await db.users.update_one({"id": "kid-1"}, {"$set": {"student_profile_id": "stu-2"}})
        await db.student_profiles.insert_one({"id": "stu-2", "barn_id": "barn-1", "linked_user_id": "kid-1",
                                              "status": "lesson_ready", "display_name": "Sam Rider"})
        await db.guardian_links.insert_one({**_link("gl-3", "par-1"), "student_profile_id": "stu-2"})
        await db.safeguarding_reports.insert_one({"id": "rep-1", "student_profile_id": "stu-1", "about_user_id": "par-1",
                                                  "guardian_notice_exception": True, "status": "open"})
        resp = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        assert resp.status_code == 200, resp.text
        assert await db.notifications.count_documents({"user_id": "par-1"}) == 0
        assert any(action == "account.birthdate_corrected.notice_held" for action, _ in audit_rows)
    run_db(check)


def test_an_unknown_age_moved_to_adult_needs_the_evidence_note(on):
    async def check(db):
        await _seed(db)
        await db.users.update_one({"id": "kid-1"}, {"$unset": {"birthdate": "", "minor_status": ""}})
        resp = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON})
        assert resp.status_code == 422 and "evidence" in resp.json()["detail"]
    run_db(check)


def test_a_guardian_withheld_or_whose_link_lapsed_during_the_correction_is_not_told(on, monkeypatch):
    """CodeRabbit and the lead's review of #1512, the account route: the guardians read just after the write, checked
    again for withholding before the notice. par-3's link lapses during the write (neither read finds them); a report
    about par-1 opens after the second read (only the re-check leaves them out). Neither is told."""
    from core import birthdate_corrections as core_corrections
    real_apply, real_read = core_corrections.apply, core_corrections.guardians_who_may_be_told

    async def lapses_meanwhile(db_, target, change):
        await db_.guardian_links.update_one({"id": "gl-4"}, {"$set": {"status": "revoked"}})
        return await real_apply(db_, target, change)

    reads = []

    async def report_after_the_read(db_, target):   # the report opens after tell()'s own (second) read
        read = await real_read(db_, target)
        reads.append(read)
        assert "par-1" in read   # par-1 was still told-able at both reads
        if len(reads) == 1:
            return read
        await db_.safeguarding_reports.insert_one({"id": "rep-1", "student_profile_id": "stu-1", "about_user_id": "par-1",
                                                   "guardian_notice_exception": True, "status": "open"})
        return read
    monkeypatch.setattr(core_corrections, "apply", lapses_meanwhile)
    monkeypatch.setattr(core_corrections, "guardians_who_may_be_told", report_after_the_read)

    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "par-3", "role": "parent", "barn_id": "barn-1", "full_name": "Third Parent",
                                   "account_status": "active"})
        await db.guardian_links.insert_one(_link("gl-4", "par-3"))
        resp = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        assert resp.status_code == 200, resp.text
        told = {n["user_id"] for n in await db.notifications.find({}, {"_id": 0}).to_list(10)}
        assert told == {"kid-1"}
    run_db(check)


def test_a_guardian_whose_link_ends_between_the_two_reads_is_not_told_on_the_account_route(on, monkeypatch):
    """The lead's reviewer (4): the account route joins its two guardian reads too."""
    from core import birthdate_corrections as core_corrections
    real, reads = core_corrections.guardians_who_may_be_told, []

    async def revoked_after_the_first(db_, target):
        read = await real(db_, target)
        reads.append(read)
        if len(reads) == 1:
            assert "par-1" in read
            await db_.guardian_links.update_one({"id": "gl-1"}, {"$set": {"status": "revoked"}})
        return read
    monkeypatch.setattr(core_corrections, "guardians_who_may_be_told", revoked_after_the_first)

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        assert resp.status_code == 200, resp.text
        assert len(reads) == 2
        assert {n["user_id"] for n in await db.notifications.find({}, {"_id": 0}).to_list(10)} == {"kid-1"}
    run_db(check)


def _withholding_fails_on(monkeypatch, n):
    from core import birthdate_corrections as core_corrections
    real, calls = core_corrections.withheld_guardians, []

    async def fails(db_, profile_ids):
        calls.append(1)
        if len(calls) >= n:
            raise RuntimeError("synthetic withholding read failure")
        return await real(db_, profile_ids)
    monkeypatch.setattr(core_corrections, "withheld_guardians", fails)


def test_if_the_withholding_cannot_be_read_again_no_guardian_is_told(on, monkeypatch, audit_rows):
    """CodeRabbit on #1512: fail closed. Reads: before the change, after it, then the re-check (fails)."""
    _withholding_fails_on(monkeypatch, 3)

    async def check(db):
        await _seed(db)
        assert (await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})).status_code == 200
        assert {n["user_id"] for n in await db.notifications.find({}, {"_id": 0}).to_list(10)} == {"kid-1"}
        held = [meta for action, meta in audit_rows if action == "account.birthdate_corrected.notice_held"]
        assert held and "could not be read again" in held[0]["reason"]
    run_db(check)


def test_with_c47_on_a_withholding_read_that_fails_before_the_send_tells_nobody(on, monkeypatch, audit_rows):
    """CodeRabbit on #1512: the withheld set is read before the holder's notice is written, so no copy can reach a
    withheld guardian; if that read fails, nothing is sent. Reads: before the change, then before the send (fails)."""
    from core import minor_sender_policy
    monkeypatch.setattr(minor_sender_policy, "in_effect", lambda: True)
    _withholding_fails_on(monkeypatch, 2)

    async def check(db):
        await _seed(db)
        assert (await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})).status_code == 200
        assert await db.notifications.count_documents({}) == 0
        held = [meta for action, meta in audit_rows if action == "account.birthdate_corrected.notice_held"]
        assert held and "could not be read" in held[0]["reason"]
    run_db(check)



@pytest.mark.parametrize("row", [{"error": "RuntimeError"},
                                 {"outcome": "already_completing", "adulthood_case_id": "adt_synthetic"}])
def test_a_step_that_did_not_end_a_link_never_says_access_ends(on, monkeypatch, row):
    """S2 (the lead's reviewer on 11a72da0): the step failed, or met a case another run holds or already finished.
    Nobody's link ended in this correction, so no guardian is told it did."""
    from core import birthdate_corrections as core_corrections

    async def step(db_, target, **kw):
        return [{"student_profile_id": "stu-1", **row}]
    monkeypatch.setattr(core_corrections, "come_of_age", step)

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200, resp.text
        [n] = await db.notifications.find({"user_id": "par-1"}, {"_id": 0}).to_list(5)
        assert "no longer copy you" not in n["summary"], n["summary"]
    run_db(check)



def test_a_failed_second_guardian_read_on_the_account_route_still_tells_the_first(on, monkeypatch):
    """N5 (in round 5): the account route's second guardian read (inside tell(), after the correction committed) fails.
    That was a 500 after a committed correction; now the guardians read just after the write are told, as on the rider
    route."""
    from core import birthdate_corrections as core_corrections
    real, reads = core_corrections.guardians_who_may_be_told, []

    async def second_fails(db_, target):
        reads.append(1)
        if len(reads) > 1:
            raise RuntimeError("synthetic second guardian read failure")
        return await real(db_, target)
    monkeypatch.setattr(core_corrections, "guardians_who_may_be_told", second_fails)

    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        assert resp.status_code == 200, resp.text
        assert {n["user_id"] for n in await db.notifications.find({}, {"_id": 0}).to_list(10)} == {"kid-1", "par-1"}
    run_db(check)
