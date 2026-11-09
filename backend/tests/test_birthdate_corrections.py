"""Correcting a recorded date of birth (lead, 9 Nov 2026 19:58Z), behind IDENTITY_FEATURES=birthdate_required.

Platform admins only, after a fresh step-up; a reason is required and audited with the old and new date and who
changed it; moving someone from under 18 to 18 or over also needs a written evidence note; the account holder and
every guardian whose link stands are told. Real MongoDB, in process; the clock is pinned (minor_safety._today_utc).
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

PA = {"id": "pa-1", "role": "admin", "platform_role": "platform_admin", "barn_id": "platform",
      "_privileged_session": proven_verdict()}
OWNER = {"id": "own-1", "role": "barn_owner", "barn_id": "barn-1", "platform_role": None}
REASON = "Typed 2019 for 1979 at sign-in; support ticket S-12"
PATH = "/api/admin/identity/birthdate-corrections/{}"


@pytest.fixture(autouse=True)
def audit_rows(monkeypatch):
    rows = []

    async def capture(**kwargs):
        rows.append((kwargs.get("action"), kwargs.get("metadata") or {}))
    monkeypatch.setattr("core.audit.record", capture)
    monkeypatch.setattr("core.audit.record_required", capture)
    monkeypatch.setattr("core.audit.record_denial", lambda *a, **k: None)
    from core import minor_safety
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: date(2026, 11, 9))
    return rows


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required")


async def _call(db, user, user_id, body):
    app = FastAPI()

    async def get_user():
        return dict(user)
    app.include_router(routes.build_router(db=db, get_current_user=get_user), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.post(PATH.format(user_id), json=body)


async def _seed(db, *, birthdate="2019-08-15", status="under_13", guardian=True):
    await db.users.insert_many([
        {"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider", "birthdate": birthdate,
         "minor_status": status},
        {"id": "par-1", "role": "parent", "barn_id": "barn-1", "full_name": "Pat Parent"},
        {"id": "par-2", "role": "parent", "barn_id": "barn-1", "full_name": "Old Parent"},
    ])
    await db.student_profiles.insert_one({"id": "stu-1", "barn_id": "barn-1", "linked_user_id": "kid-1"})
    if guardian:
        await db.guardian_links.insert_many([
            {"id": "gl-1", "student_profile_id": "stu-1", "guardian_user_id": "par-1", "status": "active"},
            {"id": "gl-2", "student_profile_id": "stu-1", "guardian_user_id": "par-2", "status": "revoked"},
        ])


def test_switch_off_the_route_is_not_there():
    async def check(db):
        await _seed(db)
        resp = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": "x" * 20})
        assert resp.status_code == 404
        assert (await db.users.find_one({"id": "kid-1"}))["birthdate"] == "2019-08-15"
    run_db(check)


def test_only_a_platform_admin_with_a_fresh_step_up_corrects(on):
    async def check(db):
        await _seed(db)
        body = {"birthdate": "2018-08-15", "reason": REASON}
        assert (await _call(db, OWNER, "kid-1", body)).status_code == 403
        stale = {**PA, "_privileged_session": proven_verdict(step_up=False)}
        assert (await _call(db, stale, "kid-1", body)).status_code == 403
        assert (await db.users.find_one({"id": "kid-1"}))["birthdate"] == "2019-08-15"
    run_db(check)


def test_a_reason_is_required_and_audited_with_the_old_and_new_date_and_who(on, audit_rows):
    async def check(db):
        await _seed(db)
        short = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": "typo"})
        assert short.status_code == 422 and "why" in short.json()["detail"]
        resp = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        assert resp.status_code == 200, resp.text
        row = await db.users.find_one({"id": "kid-1"})
        assert (row["birthdate"], row["minor_status"], row["minor_status_basis"]) == ("2018-08-15", "under_13", "birthdate")
        action, meta = audit_rows[-1]
        assert action == "account.birthdate_corrected"
        assert meta == {"old_birthdate": "2019-08-15", "old_minor_status": "under_13", "new_birthdate": "2018-08-15",
                        "new_minor_status": "under_13", "reason": REASON, "evidence_note": None, "to_adult": False}
    run_db(check)


def test_moving_someone_under_18_to_18_or_over_needs_a_written_evidence_note(on, audit_rows):
    async def check(db):
        await _seed(db)
        without = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON})
        assert without.status_code == 422 and "evidence" in without.json()["detail"]
        assert (await db.users.find_one({"id": "kid-1"}))["minor_status"] == "under_13"
        note = "Passport seen on video call, born 15 Aug 1979"
        resp = await _call(db, PA, "kid-1", {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": note})
        assert resp.status_code == 200, resp.text
        row = await db.users.find_one({"id": "kid-1"})
        assert (row["birthdate"], row["minor_status"]) == ("1979-08-15", "adult")
        assert "minor_status_basis" not in row
        assert audit_rows[-1][1]["evidence_note"] == note and audit_rows[-1][1]["to_adult"] is True
    run_db(check)


def test_the_account_holder_and_each_standing_guardian_are_told(on):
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


def test_a_correction_that_cannot_be_audited_does_not_stand(on, monkeypatch):
    async def fail(**kwargs):
        raise RuntimeError("audit store down")
    monkeypatch.setattr("core.audit.record_required", fail)

    async def check(db):
        await _seed(db)
        with pytest.raises(RuntimeError):
            await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        row = await db.users.find_one({"id": "kid-1"})
        assert (row["birthdate"], row["minor_status"]) == ("2019-08-15", "under_13")
        assert "minor_status_basis" not in row
        assert await db.notifications.count_documents({}) == 0
    run_db(check)


def test_the_same_date_or_a_date_that_changed_meanwhile_is_refused(on, monkeypatch):
    async def check(db):
        await _seed(db)
        same = await _call(db, PA, "kid-1", {"birthdate": "2019-08-15", "reason": REASON})
        assert same.status_code == 409
        from core import birthdate_corrections

        async def lost(db_, target, change):
            return False
        monkeypatch.setattr(birthdate_corrections, "apply", lost)
        raced = await _call(db, PA, "kid-1", {"birthdate": "2018-08-15", "reason": REASON})
        assert raced.status_code == 409 and "meanwhile" in raced.json()["detail"]
    run_db(check)


def test_the_step_up_comes_before_any_read_and_the_route_is_classified():
    src = inspect.getsource(routes.build_router)
    body = src[src.index("async def correct_birthdate("):]
    assert body.index("privileged_session.enforce_step_up(user)") < body.index("await ")
    from core import audit_policy
    assert audit_policy.classify("POST", "/api/admin/identity/birthdate-corrections/{user_id}") == "outside_p01e"
