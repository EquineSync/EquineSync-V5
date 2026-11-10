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
def audit_rows(monkeypatch):
    """Audit rows the routes wrote, in order (action, metadata)."""
    rows = []

    async def capture(**kwargs):
        rows.append((kwargs.get("action"), kwargs.get("metadata") or {}))
    monkeypatch.setattr("core.audit.record", capture)
    monkeypatch.setattr("core.audit.record_required", capture)
    monkeypatch.setattr("core.audit.record_denial", lambda *a, **k: None)
    monkeypatch.setattr(bg, "_indexed", set())
    return rows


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
    await db.horses.insert_many([{"id": "h-1", "barn_id": "barn-1", "name": "Synthetic One", "owner_id": "own-1",
                                  "status": "active", "medical_notes": "synthetic private note"},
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
        r = await _call(db, SUP, "GET", _q("/api/admin/portal/assist/accounts/own-1"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["break_glass_limited"] is True
        assert body["horses"]["owned"] == [{"id": "h-1", "name": "Synthetic One", "barn_id": "barn-1",
                                            "status": "active"}], "the lookup names the horse, not its record"
        assert "synthetic private note" not in r.text
    run_db(check)


def test_while_off_the_account_lookup_still_carries_the_full_horse_record(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)

    async def check(db):
        await _seed(db)
        body = (await _call(db, SUP, "GET", _q("/api/admin/portal/assist/accounts/own-1"))).json()
        assert "break_glass_limited" not in body
        assert body["horses"]["owned"][0]["medical_notes"] == "synthetic private note"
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


def test_a_grant_is_usable_only_after_its_opening_is_audited(on, audit_rows, monkeypatch):
    async def check(db):
        await _seed(db)
        grant = (await _open(db)).json()
        assert audit_rows[-1] == ("admin.break_glass.opened",
                                  {"grant_id": grant["id"], "reason": REASON, "expires_at": grant["expires_at"]})
        assert (await _call(db, SA, "GET", _q("/api/admin/portal/assist/horses/h-1"))).status_code == 200
        action, meta = audit_rows[-1]
        assert action == "admin.assist.read.horse" and meta["break_glass_grant_id"] == grant["id"]
        await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{grant['id']}/close")

        from core.audit import AuditUnavailable

        seen = {}

        async def unavailable_while_pending(**kwargs):
            action = kwargs.get("action") or ""
            if action.startswith("admin.assist.read."):
                # The read below records its outcome first (founder 14i). Accept that row and keep
                # what it says, so a pending grant that wrongly unlocked would show as "success".
                seen.setdefault("assist_rows", []).append((kwargs.get("outcome"), kwargs.get("status_code")))
                return {}
            # While the audit write is in flight the grant exists but unlocks nothing.
            seen["status"] = (await db.break_glass_grants.find_one({"barn_id": "barn-2"}))["status"]
            read = await _call(db, SA, "GET", _q("/api/admin/portal/assist/facilities/barn-2"))
            seen["read"] = read.status_code
            seen["disclosed"] = "members" in read.text or "horse_count" in read.text
            raise AuditUnavailable(action)
        monkeypatch.setattr("core.audit.record_required", unavailable_while_pending)
        r = await _open(db, barn="barn-2")
        assert r.status_code == 503, r.text
        # Not unlocked: refused with 403, its refusal recorded first, and nothing read through the grant.
        assert seen == {"status": "pending_audit", "read": 403, "disclosed": False,
                        "assist_rows": [("denied", 403)]}
        stored = await db.break_glass_grants.find_one({"barn_id": "barn-2"})
        assert stored["status"] == "closed" and stored["closed_reason"] == "open_not_audited"
        assert "open_key" not in stored and stored["notice_skipped"] == "never_active"
        assert not stored.get("reads"), "the pending grant unlocked a read"
        assert await db.notifications.count_documents({"event_id": stored["id"]}) == 0, "nothing was read"
    run_db(check)


def test_a_pending_grant_left_by_a_crash_is_abandoned_and_frees_the_operator(on):
    async def check(db):
        await _seed(db)
        from core.break_glass import open_grant
        row = await open_grant(db, SA, barn_id="barn-1", reason=REASON)
        assert (await _open(db, barn="barn-2")).status_code == 409, "the pending grant holds the operator's slot"
        past = (datetime.now(timezone.utc) - timedelta(minutes=bg.PENDING_ABANDON_MINUTES + 1)).isoformat()
        await db.break_glass_grants.update_one({"id": row["id"]}, {"$set": {"opened_at": past}})
        await bg.sweep(db)
        stored = await db.break_glass_grants.find_one({"id": row["id"]})
        assert stored["status"] == "closed" and stored["closed_reason"] == "abandoned_before_audit"
        assert (await _open(db, barn="barn-2")).status_code == 200
    run_db(check)


def test_a_session_without_an_id_cannot_open_a_grant(on):
    async def check(db):
        await _seed(db)
        no_sid = {**SA, "_privileged_session": {**proven_verdict(sid="sid-1"), "sid": None}}
        assert (await _open(db, no_sid)).status_code == 403
        assert await db.break_glass_grants.count_documents({}) == 0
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
    run_db(check)


def test_every_route_a_grant_unlocks_is_a_get():
    """Read-only by construction: each handler that consults a grant is a GET."""
    import ast
    import inspect
    from routes.admin_portal import assist as assist_routes
    tree = ast.parse(inspect.getsource(assist_routes))
    gated = []
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and "break_glass.require_grant" in ast.unparse(node):
            methods = {d.func.attr for d in node.decorator_list
                       if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)}
            gated.append((node.name, methods))
    assert {name for name, _m in gated} == {"assist_horse", "assist_facility"}
    assert all(methods == {"get"} for _n, methods in gated), gated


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


def test_a_notice_that_fails_before_sending_is_sent_on_the_next_pass(on, monkeypatch):
    real = bg._barn_management_ids
    calls = {"n": 0}

    async def flaky(db, barn_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("synthetic notice failure")
        return await real(db, barn_id)
    monkeypatch.setattr(bg, "_barn_management_ids", flaky)

    async def check(db):
        await _seed(db)
        grant = (await _open(db)).json()
        r = await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{grant['id']}/close")
        assert r.status_code == 200 and r.json()["status"] == "closed", "a failed notice does not fail the close"
        stored = await db.break_glass_grants.find_one({"id": grant["id"]})
        assert stored["owner_notified_at"] is None and stored["notice_claimed_at"] is None
        assert await db.notifications.count_documents({"event_type": "break_glass_used"}) == 0
        await bg.sweep(db)
        assert sorted(n["user_id"] for n in await db.notifications.find(
            {"event_type": "break_glass_used"}).to_list(10)) == ["mgr-1", "own-1"]
        await bg.sweep(db)
        assert await db.notifications.count_documents({"event_type": "break_glass_used"}) == 2
    run_db(check)


def test_the_recorded_owner_and_member_managers_are_told_and_an_empty_barn_is_marked(on):
    async def check(db):
        await _seed(db)
        await db.barns.insert_many([{"id": "barn-3", "name": "Third Barn", "owner_user_id": "rec-own"},
                                    {"id": "barn-4", "name": "Empty Barn"}])
        await db.users.insert_many([{"id": "rec-own", "barn_id": "barn-elsewhere", "role": "rider"},
                                    {"id": "mem-mgr", "barn_id": "barn-elsewhere", "role": "rider"}])
        await db.account_memberships.insert_one({"user_id": "mem-mgr", "barn_id": "barn-3", "role": "barn_manager",
                                                 "membership_status": "active", "account_type": "facility"})
        grant = (await _open(db, barn="barn-3")).json()
        await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{grant['id']}/close")
        told = await db.notifications.find({"event_id": grant["id"]}).to_list(10)
        assert sorted(n["user_id"] for n in told) == ["mem-mgr", "rec-own"]
        empty = (await _open(db, barn="barn-4")).json()
        await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{empty['id']}/close")
        stored = await db.break_glass_grants.find_one({"id": empty["id"]})
        assert stored["notice_gap"] is True and stored["notice_recipient_count"] == 0
    run_db(check)


def test_closing_early_and_the_review_rules(on, audit_rows):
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
        assert audit_rows[-1] == ("admin.break_glass.closed", {"grant_id": grant["id"]})
        assert await db.notifications.count_documents({"event_type": "break_glass_used"}) == 2
        assert (await _call(db, SA, "GET", _q("/api/admin/portal/assist/horses/h-1"))).status_code == 403
        r = await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{grant['id']}/review", {"summary": "short"})
        assert r.status_code == 422
        r = await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{grant['id']}/review",
                        {"summary": "Looked at the medication log for h-1 to answer ticket T-77."})
        assert r.status_code == 200 and r.json()["review_status"] == "reviewed", "the operator may review their own use"
        assert audit_rows[-1] == ("admin.break_glass.reviewed", {"grant_id": grant["id"], "self_review": True})
        again = await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{grant['id']}/review",
                            {"summary": "Looked at the medication log again."})
        assert again.status_code == 409
    run_db(check)


from core.notification_links import link_for  # noqa: E402

OVERDUE_LINK = "/admin/portal/emergency-access"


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
        assert flagged and all(link_for(n, SA)[0] == OVERDUE_LINK for n in flagged)   # the notice opens the screen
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


def test_a_notice_that_fails_part_way_is_completed_without_sending_twice(on, monkeypatch):
    real = bg._store_notice
    calls = {"n": 0}

    async def second_fails(db, grant_id, uid, summary, now, *rest):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("synthetic write failure")
        await real(db, grant_id, uid, summary, now, *rest)
    monkeypatch.setattr(bg, "_store_notice", second_fails)

    async def check(db):
        await _seed(db)
        grant = (await _open(db)).json()
        await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{grant['id']}/close")
        assert await db.notifications.count_documents({"event_id": grant["id"]}) == 1, "one stored before the failure"
        assert (await db.break_glass_grants.find_one({"id": grant["id"]}))["owner_notified_at"] is None
        await bg.sweep(db)
        told = await db.notifications.find({"event_id": grant["id"]}).to_list(10)
        assert sorted(n["user_id"] for n in told) == ["mgr-1", "own-1"], "the retry adds the missing one only"
        assert (await db.break_glass_grants.find_one({"id": grant["id"]}))["notice_recipient_count"] == 2
    run_db(check)


def test_a_live_notice_claim_blocks_a_second_pass_and_a_lapsed_or_missing_one_does_not(on):
    async def check(db):
        await _seed(db)
        grant = (await _open(db)).json()
        await db.break_glass_grants.update_one({"id": grant["id"]}, {"$set": {"notice_claimed_at": bg.iso(bg.now_utc())}})
        await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{grant['id']}/close")
        await bg.sweep(db)
        assert await db.notifications.count_documents({"event_id": grant["id"]}) == 0, "another pass holds the claim"
        lapsed = (datetime.now(timezone.utc) - timedelta(minutes=bg.NOTICE_LEASE_MINUTES + 1)).isoformat()
        await db.break_glass_grants.update_one({"id": grant["id"]}, {"$set": {"notice_claimed_at": lapsed}})
        await bg.sweep(db)
        assert await db.notifications.count_documents({"event_id": grant["id"]}) == 2

        other = (await _open(db, barn="barn-2")).json()
        await db.users.insert_one({"id": "own-2", "barn_id": "barn-2", "role": "barn_owner"})
        await db.break_glass_grants.update_one({"id": other["id"]}, {"$unset": {"notice_claimed_at": ""},
                                                                    "$set": {"notice_claimed_at_legacy": True}})
        await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{other['id']}/close")
        assert await db.notifications.count_documents({"event_id": other["id"]}) == 1, "a row without the field"
    run_db(check)


def test_a_sweep_with_a_failing_notice_finishes_the_pass_and_reports_failure(on, monkeypatch):
    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "own-2", "barn_id": "barn-2", "role": "barn_owner"})
        first = (await _open(db)).json()
        real = bg._store_notice

        async def barn_1_fails(db_, grant_id, uid, summary, now, *rest):
            if grant_id == first["id"]:
                raise RuntimeError("synthetic write failure")
            await real(db_, grant_id, uid, summary, now, *rest)
        monkeypatch.setattr(bg, "_store_notice", barn_1_fails)
        await db.break_glass_grants.update_one({"id": first["id"]}, {"$set": {"status": "closed",
                                                                            "closed_reason": "expired"},
                                                                    "$unset": {"open_key": ""}})
        second = (await _open(db, barn="barn-2")).json()
        await db.break_glass_grants.update_one({"id": second["id"]}, {"$set": {"status": "closed",
                                                                             "closed_reason": "expired"},
                                                                     "$unset": {"open_key": ""}})
        with pytest.raises(bg.NoticeFailures):
            await bg.sweep(db)
        assert await db.notifications.count_documents({"event_id": second["id"]}) == 1, "the other grant is not held up"
        monkeypatch.setattr(bg, "_store_notice", real)
        await bg.sweep(db)
        assert await db.notifications.count_documents({"event_id": first["id"]}) == 2
    run_db(check)


def test_the_operator_can_close_a_pending_grant_and_a_never_active_grant_needs_no_review(on):
    async def check(db):
        await _seed(db)
        from core.break_glass import open_grant
        row = await open_grant(db, SA, barn_id="barn-1", reason=REASON)
        r = await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{row['id']}/close")
        assert r.status_code == 200, r.text
        assert r.json()["closed_reason"] == "closed_by_operator_before_open"
        assert r.json()["review_status"] == "not_required"
        assert await db.notifications.count_documents({"event_id": row["id"]}) == 0
        assert (await _call(db, SA, "POST", f"/api/admin/break-glass/grants/{row['id']}/close")).status_code == 409
        past = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        await db.break_glass_grants.update_one({"id": row["id"]}, {"$set": {"review_due_at": past}})
        assert (await bg.sweep(db))["overdue"] == 0, "nothing to review for a grant that never unlocked anything"
        assert (await _open(db, barn="barn-2")).status_code == 200, "the slot is free"
    run_db(check)


def test_activation_loses_cleanly_to_an_abandoned_pending_grant(on):
    async def check(db):
        await _seed(db)
        from core.break_glass import open_grant
        row = await open_grant(db, SA, barn_id="barn-1", reason=REASON)
        assert await bg.abandon_pending(db, row["id"], reason="abandoned_before_audit")
        with pytest.raises(Exception) as exc:
            await bg.activate_grant(db, row["id"])
        assert getattr(exc.value, "status_code", None) == 409
        assert (await db.break_glass_grants.find_one({"id": row["id"]}))["status"] == "closed"
    run_db(check)


def test_indexes_built_for_another_database_do_not_count_for_this_one(on):
    # The session app's background sweep indexes its own database while a test
    # runs; that must not leave this database without bg_one_open_per_operator.
    async def check(db):
        other = db.client[db.name + "_other"]
        try:
            await bg.ensure_indexes(other)
            await _seed(db)
            assert (await _open(db)).status_code == 200
            assert "bg_one_open_per_operator" in await db.break_glass_grants.index_information()
            assert (await _open(db, barn="barn-2")).status_code == 409, "one open grant per operator"
        finally:
            await db.client.drop_database(other.name)
    run_db(check)


def test_a_second_open_is_refused_even_without_the_unique_index(on, monkeypatch):
    async def no_indexes(db):
        return None
    monkeypatch.setattr(bg, "ensure_indexes", no_indexes)

    async def check(db):
        await _seed(db)
        assert (await _open(db)).status_code == 200
        assert (await _open(db, barn="barn-2")).status_code == 409
        assert await db.break_glass_grants.count_documents({"operator_user_id": SA["id"]}) == 1
    run_db(check)


def test_the_overdue_notices_link_is_a_route_the_portal_has():
    from pathlib import Path
    app = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "App.js").read_text()
    portal = app[app.index('<Route path="/admin/portal" element={<AdminLayout />}>'):app.index('<Route path="/admin/portal/login"')]
    assert OVERDUE_LINK.startswith("/admin/portal/")
    assert f'<Route path="{OVERDUE_LINK.rsplit("/", 1)[1]}" element={{<AdminEmergencyAccess />}} />' in portal
