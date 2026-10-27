"""FF-02-R008: controlled duplicate-identity review. Real MongoDB, in process.

A case names candidate accounts, lists shared details as signals (never
evidence) and conflicting facts, previews what refers to each account, and
records a decision that can be challenged, upheld or reversed. No route
changes an account.
"""
from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from privileged_session_support import proven_verdict
from test_care_editor_recovery import run_db
from core import audit
from routes import identity_duplicates

BASE = "/api/admin/identity/duplicate-cases"
SA = {"id": "plat-sa", "role": "admin", "platform_role": "super_admin", "barn_id": "platform",
      "_privileged_session": proven_verdict()}
SUP = {**SA, "id": "plat-sup", "platform_role": "support_admin", "_privileged_session": proven_verdict()}
MANAGER = {"id": "bm-1", "role": "barn_manager", "barn_id": "barn-1"}


@pytest.fixture(autouse=True)
def _on_and_quiet(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "duplicate_review")

    async def noop(**kwargs):
        return None
    monkeypatch.setattr(audit, "record", noop)


async def _call(db, user, method, path, body=None):
    app = FastAPI()

    async def get_user():
        return dict(user)
    app.include_router(identity_duplicates.build_router(db=db, get_current_user=get_user), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, json=body)


async def _seed(db):
    await db.users.insert_many([
        {"id": "u-a", "email": "Pat@Example.com", "full_name": "Pat Rider", "role": "horse_owner",
         "barn_id": "barn-1", "workspace": "barn", "created_at": "2026-01-01", "password_hash": "x"},
        {"id": "u-b", "email": "pat@example.com ", "full_name": "Pat  Rider", "role": "rider",
         "barn_id": "acct_owner_b", "workspace": "private", "created_at": "2026-05-01", "password_hash": "y"},
        {"id": "u-c", "email": "other@example.com", "full_name": "Someone Else", "role": "rider",
         "barn_id": "barn-1", "workspace": "barn"},
    ])
    await db.horses.insert_many([{"id": "h1", "owner_id": "u-a"}, {"id": "h2", "owner_id": "u-a"},
                                 {"id": "h3", "owner_id": "u-b"}])


async def _open(db, ids=("u-a", "u-b"), user=SUP):
    r = await _call(db, user, "POST", BASE, {"candidate_user_ids": list(ids), "reason": "Support ticket 41"})
    assert r.status_code == 200, r.text
    return r.json()


async def _users(db):
    return await db.users.find({}, {"_id": 0}).sort("id", 1).to_list(None)


def test_every_route_is_404_while_the_switch_is_off(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)

    async def check(db):
        reason = {"reason": "r", "expected_revision": 0}
        for method, path, body in (
                ("GET", BASE, None), ("POST", BASE, {"candidate_user_ids": ["u-a", "u-b"], "reason": "r"}),
                ("GET", BASE + "/x", None),
                ("POST", BASE + "/x/evidence", {"kind": "other", "note": "n", "expected_revision": 0}),
                ("POST", BASE + "/x/decision", {"action": "keep_separate", **reason}),
                ("POST", BASE + "/x/challenge", reason), ("POST", BASE + "/x/withdraw", reason)):
            r = await _call(db, SA, method, path, body)
            assert r.status_code == 404, (method, path, r.status_code)
    run_db(check)


def test_a_barn_role_is_refused_and_support_cannot_decide():
    async def check(db):
        await _seed(db)
        r = await _call(db, MANAGER, "GET", BASE)
        assert r.status_code == 403
        case = await _open(db)
        r = await _call(db, SUP, "POST", f"{BASE}/{case['id']}/decision",
                        {"action": "keep_separate", "reason": "different people", "expected_revision": 0})
        assert r.status_code == 403
        assert (await db.identity_duplicate_cases.find_one({"id": case["id"]}))["status"] == "open"
    run_db(check)


def test_a_case_lists_shared_details_as_signals_and_conflicts_and_previews_impact():
    async def check(db):
        await _seed(db)
        case = await _open(db)
        assert case["status"] == "open" and case["revision"] == 0
        kinds = {s["kind"]: s for s in case["signals"]}
        assert set(kinds) == {"same_email", "same_name"}
        assert all(s["counts_as_evidence"] is False for s in case["signals"])
        conflicted = {c["field"] for c in case["conflicts"]}
        assert {"role", "barn_id", "workspace", "created_at"} <= conflicted
        assert all("password_hash" not in snap for snap in case["candidate_snapshots"])
        assert case["evidence"] == []
        detail = (await _call(db, SUP, "GET", f"{BASE}/{case['id']}")).json()
        horses = {uid: next(r["count"] for r in rows if r["collection"] == "horses")
                  for uid, rows in detail["impact"].items()}
        assert horses == {"u-a": 2, "u-b": 1}
    run_db(check)


@pytest.mark.parametrize("ids,status", [
    (["u-a"], 422), (["u-a", "u-a"], 422), (["u-a", "u-missing"], 404), (["plat-sup", "u-a"], 403),
])
def test_a_case_needs_two_to_five_real_other_accounts(ids, status):
    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "plat-sup", "role": "admin"})
        r = await _call(db, SUP, "POST", BASE, {"candidate_user_ids": ids, "reason": "check"})
        assert r.status_code == status, r.text
        assert await db.identity_duplicate_cases.count_documents({}) == 0
    run_db(check)


def test_one_active_case_per_set_of_accounts():
    async def check(db):
        await _seed(db)
        first = await _open(db)
        r = await _call(db, SUP, "POST", BASE, {"candidate_user_ids": ["u-b", "u-a"], "reason": "again"})
        assert r.status_code == 409 and first["id"] in r.text
        assert (await _open(db, ids=("u-a", "u-c")))["status"] == "open"
    run_db(check)


def test_a_shared_detail_is_refused_as_evidence_and_a_stale_revision_writes_nothing():
    async def check(db):
        await _seed(db)
        case = await _open(db)
        url = f"{BASE}/{case['id']}/evidence"
        for kind in ("same_email", "same_name", "same_phone"):
            r = await _call(db, SUP, "POST", url, {"kind": kind, "note": "match", "expected_revision": 0})
            assert r.status_code == 422 and "signal, not evidence" in r.text
        r = await _call(db, SUP, "POST", url, {"kind": "account_holder_statement", "note": "x", "expected_revision": 5})
        assert r.status_code == 409
        r = await _call(db, SUP, "POST", url, {"kind": "account_holder_statement",
                                               "note": "Pat confirmed both accounts by phone",
                                               "reference": "ticket 41", "expected_revision": 0})
        assert r.status_code == 200, r.text
        assert r.json()["revision"] == 1 and r.json()["evidence"][0]["kind"] == "account_holder_statement"
    run_db(check)


def test_an_alias_plan_needs_evidence_a_reviewed_impact_and_changes_no_account():
    async def check(db):
        await _seed(db)
        before = await _users(db)
        case = await _open(db)
        url = f"{BASE}/{case['id']}/decision"
        plan = {"action": "plan_alias", "reason": "same person", "survivor_user_id": "u-a",
                "alias_user_ids": ["u-b"], "impact_reviewed": True, "expected_revision": 0}
        r = await _call(db, SA, "POST", url, plan)
        assert r.status_code == 422 and "evidence" in r.text
        await _call(db, SUP, "POST", f"{BASE}/{case['id']}/evidence",
                    {"kind": "verified_email_control", "note": "proved both", "expected_revision": 0})
        for bad in ({"impact_reviewed": False}, {"survivor_user_id": "u-c"}, {"alias_user_ids": ["u-a"]},
                    {"alias_user_ids": []}, {"alias_user_ids": ["u-c"]}):
            r = await _call(db, SA, "POST", url, {**plan, **bad, "expected_revision": 1})
            assert r.status_code == 422, (bad, r.text)
        r = await _call(db, SA, "POST", url, {**plan, "expected_revision": 1})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "alias_planned"
        assert body["decision"]["execution"] == "not_available_in_product"
        assert body["decision"]["survivor_user_id"] == "u-a" and body["decision"]["alias_user_ids"] == ["u-b"]
        assert "u-a" in body["decision"]["impact_at_decision"]
        assert await _users(db) == before, "no account is changed by a decision"
    run_db(check)


def test_a_decision_can_be_challenged_upheld_or_reversed_and_history_keeps_it_all():
    async def check(db):
        await _seed(db)
        case = await _open(db)
        cid = case["id"]
        r = await _call(db, SA, "POST", f"{BASE}/{cid}/decision",
                        {"action": "keep_separate", "reason": "different birthdays", "expected_revision": 0})
        assert r.json()["status"] == "kept_separate"
        r = await _call(db, SA, "POST", f"{BASE}/{cid}/decision",
                        {"action": "keep_separate", "reason": "again", "expected_revision": 1})
        assert r.status_code == 409
        r = await _call(db, SUP, "POST", f"{BASE}/{cid}/challenge", {"reason": "Pat says same", "expected_revision": 1})
        assert r.json()["status"] == "challenged"
        r = await _call(db, SA, "POST", f"{BASE}/{cid}/decision",
                        {"action": "uphold", "reason": "rechecked", "expected_revision": 2})
        assert r.json()["status"] == "kept_separate"
        await _call(db, SUP, "POST", f"{BASE}/{cid}/challenge", {"reason": "new info", "expected_revision": 3})
        r = await _call(db, SA, "POST", f"{BASE}/{cid}/decision",
                        {"action": "reverse", "reason": "new info holds", "expected_revision": 4})
        body = r.json()
        assert body["status"] == "open" and body["decision"] is None
        assert body["reversed_decisions"][0]["action"] == "keep_separate"
        assert body["reversed_decisions"][0]["reversal_reason"] == "new info holds"
        actions = [h["action"] for h in body["history"]]
        assert actions == ["opened", "keep_separate", "challenged", "uphold", "challenged", "reverse"]
        r = await _call(db, SA, "POST", f"{BASE}/{cid}/decision",
                        {"action": "uphold", "reason": "x", "expected_revision": 5})
        assert r.status_code == 409
    run_db(check)


def test_a_reviewer_cannot_decide_about_their_own_account_and_a_stale_step_up_writes_nothing():
    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "plat-sa", "role": "admin", "platform_role": "super_admin"})
        case = await _open(db, ids=("plat-sa", "u-a"))
        decision = {"action": "keep_separate", "reason": "mine", "expected_revision": 0}
        r = await _call(db, SA, "POST", f"{BASE}/{case['id']}/decision", decision)
        assert r.status_code == 403
        other = await _open(db)
        stale = {**SA, "_privileged_session": proven_verdict(step_up=False)}
        r = await _call(db, stale, "POST", f"{BASE}/{other['id']}/decision", decision)
        assert r.status_code == 403, r.text
        assert (await db.identity_duplicate_cases.find_one({"id": other["id"]}))["revision"] == 0
    run_db(check)


def test_only_an_open_case_can_be_withdrawn():
    async def check(db):
        await _seed(db)
        case = await _open(db)
        body = {"reason": "raised in error", "expected_revision": 0}
        r = await _call(db, SUP, "POST", f"{BASE}/{case['id']}/withdraw", body)
        assert r.json()["status"] == "withdrawn"
        r = await _call(db, SUP, "POST", f"{BASE}/{case['id']}/withdraw", {"reason": "again", "expected_revision": 1})
        assert r.status_code == 409
        assert (await _open(db))["status"] == "open", "a withdrawn case does not block a new one"
    run_db(check)


def test_the_routes_are_named_as_outside_the_p01e_wiring_and_the_decision_steps_up_before_any_read():
    import inspect
    from core import audit_policy
    for method, path in (("GET", BASE), ("POST", BASE), ("GET", BASE + "/{case_id}"),
                         ("POST", BASE + "/{case_id}/evidence"), ("POST", BASE + "/{case_id}/decision"),
                         ("POST", BASE + "/{case_id}/challenge"), ("POST", BASE + "/{case_id}/withdraw")):
        assert audit_policy.classify(method, path) == "outside_p01e", (method, path)
    src = inspect.getsource(identity_duplicates.build_router)
    body = src[src.index("async def decide("):src.index("async def challenge(")]
    assert body.index("privileged_session.enforce_step_up(user)") < body.index("await ")
