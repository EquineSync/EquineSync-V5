"""FF-42-R006: emergency (break-glass) access. Real MongoDB, in process.

Founder decisions, 27 Oct 2026: super_admin only, after step-up; a written
reason; one barn; read-only; 60-minute expiry; the barn's owner and managers
are told afterwards (with the reason, not the staff member's name); the use
is reviewed within 7 days, and the operator may review their own. Platform
assist's horse and barn views need an open grant for that barn while the
switch is on.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI

from privileged_session_support import proven_verdict
from test_care_editor_recovery import run_db
from core import break_glass as bg
from routes import break_glass as bg_routes
from routes.admin_portal import build_router as build_portal_router

SA = {"id": "sa-1", "role": "admin", "platform_role": "super_admin", "barn_id": "platform", "full_name": "Founder",
      "_privileged_session": proven_verdict(sid="sid-1")}
PA = {"id": "pa-1", "role": "admin", "platform_role": "platform_admin", "barn_id": "platform",
      "_privileged_session": proven_verdict(sid="sid-pa")}
SUP = {"id": "sup-1", "role": "admin", "platform_role": "support_admin", "barn_id": "platform",
       "_privileged_session": proven_verdict(sid="sid-sup")}
REASON = "Owner reported a missing medication record, ticket T-77"


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def noop(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", noop)
    monkeypatch.setattr("core.audit.record_required", noop)
    monkeypatch.setattr("core.audit.record_denial", lambda *a, **k: None)
    monkeypatch.setattr(bg, "_indexed", False)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "break_glass")


async def _call(db, user, method, path, body=None):
    app = FastAPI()

    async def get_user():
        return dict(user)
    app.include_router(bg_routes.build_router(db=db, get_current_user=get_user), prefix="/api")
    app.include_router(build_portal_router(db=db, get_current_user=get_user), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, json=body)


async def _seed(db):
    await db.barns.insert_many([{"id": "barn-1", "name": "Synthetic Barn", "status": "active"},
                                {"id": "barn-2", "name": "Other Barn", "status": "active"}])
    await db.users.insert_many([
        {"id": "own-1", "barn_id": "barn-1", "role": "barn_owner", "full_name": "Owner"},
        {"id": "mgr-1", "barn_id": "barn-1", "role": "barn_manager", "full_name": "Manager"},
        {"id": "groom-1", "barn_id": "barn-1", "role": "groom", "full_name": "Groom"},
        {"id": "gone-1", "barn_id": "barn-1", "role": "barn_manager", "account_status": "deleted"},
        {"id": "sa-1", "platform_role": "super_admin", "role": "admin", "barn_id": "platform"},
    ])
    await db.horses.insert_many([{"id": "h-1", "barn_id": "barn-1", "name": "Synthetic One", "owner_id": "own-1"},
                                 {"id": "h-2", "barn_id": "barn-2", "name": "Synthetic Two"}])


def _q(path):
    return f"{path}?reason=ticket%20T-77%20check"


async def _open(db, user=SA, barn="barn-1"):
    return await _call(db, user, "POST", "/api/admin/break-glass/grants", {"barn_id": barn, "reason": REASON})


def test_while_off_the_grant_routes_are_404_and_assist_is_unchanged(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)

    async def check(db):
        await _seed(db)
        assert (await _open(db)).status_code == 404
        assert (await _call(db, SA, "GET", "/api/admin/break-glass/grants")).status_code == 404
        assert (await _call(db, SUP, "GET", _q("/api/admin/portal/assist/horses/h-1"))).status_code == 200
        assert (await _call(db, SUP, "GET", _q("/api/admin/portal/assist/facilities/barn-1"))).status_code == 200
    run_db(check)


def test_with_the_switch_on_deep_reads_need_a_grant_but_account_lookups_stay(on):
    async def check(db):
        await _seed(db)
        for user in (SUP, PA, SA):
            for path in ("/api/admin/portal/assist/horses/h-1", "/api/admin/portal/assist/facilities/barn-1"):
                r = await _call(db, user, "GET", _q(path))
                assert r.status_code == 403 and "break_glass_required" in r.text, (user["id"], path, r.text)
        assert (await _call(db, SUP, "GET", _q("/api/admin/portal/assist/accounts/own-1"))).status_code == 200
    run_db(check)


def test_only_a_super_admin_with_a_fresh_step_up_and_a_reason_opens_a_grant(on):
    async def check(db):
        await _seed(db)
        assert (await _open(db, PA)).status_code == 403
        stale = {**SA, "_privileged_session": proven_verdict(sid="sid-1", step_up=False)}
        assert (await _open(db, stale)).status_code == 403
        r = await _call(db, SA, "POST", "/api/admin/break-glass/grants", {"barn_id": "barn-1", "reason": "x"})
        assert r.status_code == 422
        assert (await _open(db, barn="barn-missing")).status_code == 404
        r = await _open(db)
        assert r.status_code == 200, r.text
        grant = r.json()
        assert grant["barn_id"] == "barn-1" and grant["status"] == "open" and "sid" not in grant
        opened, expires = datetime.fromisoformat(grant["opened_at"]), datetime.fromisoformat(grant["expires_at"])
        assert expires - opened == timedelta(minutes=60)
        due = datetime.fromisoformat(grant["review_due_at"])
        assert due - opened == timedelta(days=7)
        assert (await _open(db, barn="barn-2")).status_code == 409, "one open grant per operator"
    run_db(check)


def test_a_grant_unlocks_one_barn_read_only_for_its_operator_and_session(on):
    async def check(db):
        await _seed(db)
        await _open(db)
        assert (await _call(db, SA, "GET", _q("/api/admin/portal/assist/facilities/barn-1"))).status_code == 200
        assert (await _call(db, SA, "GET", _q("/api/admin/portal/assist/horses/h-1"))).status_code == 200
        assert (await _call(db, SA, "GET", _q("/api/admin/portal/assist/facilities/barn-2"))).status_code == 403
        assert (await _call(db, SA, "GET", _q("/api/admin/portal/assist/horses/h-2"))).status_code == 403
        other_session = {**SA, "_privileged_session": proven_verdict(sid="sid-other")}
        assert (await _call(db, other_session, "GET", _q("/api/admin/portal/assist/horses/h-1"))).status_code == 403
        assert (await _call(db, SUP, "GET", _q("/api/admin/portal/assist/horses/h-1"))).status_code == 403
        grant = await db.break_glass_grants.find_one({"operator_user_id": "sa-1"})
        assert grant["reads"] == 2
        mounted = {(m, r.path) for r in bg_routes.build_router(db=db, get_current_user=None).routes for m in r.methods}
        assert not any(path.endswith("/write") for _m, path in mounted), "no route writes through a grant"
    run_db(check)


def test_an_expired_grant_stops_working_closes_and_tells_the_owner_and_managers(on):
    async def check(db):
        await _seed(db)
        grant = (await _open(db)).json()
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        await db.break_glass_grants.update_one({"id": grant["id"]}, {"$set": {"expires_at": past}})
        assert (await _call(db, SA, "GET", _q("/api/admin/portal/assist/horses/h-1"))).status_code == 403
        counts = await bg.sweep(db)
        assert counts["closed"] == 1
        stored = await db.break_glass_grants.find_one({"id": grant["id"]})
        assert stored["status"] == "closed" and stored["closed_reason"] == "expired" and "open_key" not in stored
        notices = await db.notifications.find({"event_type": "break_glass_used"}, {"_id": 0}).to_list(10)
        assert sorted(n["user_id"] for n in notices) == ["mgr-1", "own-1"], "owner and managers, current accounts only"
        assert REASON in notices[0]["summary"] and "Founder" not in notices[0]["summary"]
        assert stored["notice_recipient_count"] == 2
        await bg.sweep(db)
        assert await db.notifications.count_documents({"event_type": "break_glass_used"}) == 2, "told once"
        assert (await _open(db, barn="barn-2")).status_code == 200, "a closed grant frees the operator"
    run_db(check)


def test_closing_early_and_the_review_rules(on):
    async def check(db):
        await _seed(db)
        grant = (await _open(db)).json()
        r = await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{grant['id']}/review",
                        {"summary": "Looked at medication log only."})
        assert r.status_code == 409, "an open grant cannot be reviewed"
        other_sa = {**SA, "id": "sa-2", "_privileged_session": proven_verdict(sid="sid-2")}
        assert (await _call(db, other_sa, "POST", f"/api/admin/break-glass/grants/{grant['id']}/close")).status_code == 403
        r = await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{grant['id']}/close")
        assert r.status_code == 200 and r.json()["closed_reason"] == "closed_by_operator"
        assert await db.notifications.count_documents({"event_type": "break_glass_used"}) == 2
        assert (await _call(db, SA, "GET", _q("/api/admin/portal/assist/horses/h-1"))).status_code == 403
        r = await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{grant['id']}/review", {"summary": "short"})
        assert r.status_code == 422
        r = await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{grant['id']}/review",
                        {"summary": "Looked at the medication log for h-1 to answer ticket T-77."})
        assert r.status_code == 200 and r.json()["review_status"] == "reviewed", "the operator may review their own use"
        again = await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{grant['id']}/review",
                            {"summary": "Looked at the medication log again."})
        assert again.status_code == 409
    run_db(check)


def test_an_overdue_review_is_flagged_to_super_admins_once(on):
    async def check(db):
        await _seed(db)
        grant = (await _open(db)).json()
        await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{grant['id']}/close")
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        await db.break_glass_grants.update_one({"id": grant["id"]}, {"$set": {"review_due_at": past}})
        assert (await bg.sweep(db))["overdue"] == 1
        assert (await bg.sweep(db))["overdue"] == 0
        flagged = await db.notifications.find({"event_type": "break_glass_review_overdue"}, {"_id": 0}).to_list(10)
        assert [n["user_id"] for n in flagged] == ["sa-1"]
        listed = (await _call(db, SA, "GET", "/api/admin/break-glass/grants")).json()
        assert listed["count"] == 1 and "sid" not in listed["items"][0]
    run_db(check)


def test_the_routes_are_named_outside_the_p01e_wiring_and_open_steps_up_before_any_read():
    import inspect
    from core import audit_policy
    for method, path in (("GET", "/api/admin/break-glass/grants"), ("POST", "/api/admin/break-glass/grants"),
                         ("POST", "/api/admin/break-glass/grants/{grant_id}/close"),
                         ("POST", "/api/admin/break-glass/grants/{grant_id}/review")):
        assert audit_policy.classify(method, path) == "outside_p01e", (method, path)
    src = inspect.getsource(bg_routes.build_router)
    body = src[src.index("async def open_grant("):src.index("async def close(")]
    assert body.index("privileged_session.enforce_step_up(user)") < body.index("await ")
