"""R2 (lead, 12 Nov 2026): the admin user rules and the review-queue effects, in process.

``test_admin_portal_admin3.py`` and ``test_review_queue_and_lifecycle.py`` are on ``live_test_allowlist.txt``: they need a
deployed, seeded API, so the gate deselects them, and in V5 nothing has ever run them. These run the real routers over
the shared fake database, so the gate does.

``test_admin_audit_durability_p01e.py`` already pins that a read-only auditor may not suspend (AD-15) and that a
platform admin's suspend writes an intent and an outcome row (AD-13); ``test_suspend_refresh_revocation.py`` pins that a
suspension ends sessions. This file adds the rest of ``_check_user_mutation_allowed`` (routes/admin_portal/users.py)
and what the review queue (routes/admin_review.py) does to an account.

The fake database ignores projections and has no ``skip``, so two live checks become checks of the projection itself:
what a user list may return, and nothing about paging.
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_admin_audit_durability_p01e import AUD, PA, SA, SUP, _app, _db, store  # noqa: F401  (store is a fixture)
from test_owner_sees_everything import _RichDB

BILL = {**SA, "id": "es-bill", "platform_role": "billing_admin", "email": "bill@equinesync.test"}
SA2 = {**SA, "id": "es-sa2", "email": "sa2@equinesync.test"}
BARN_ADMIN = {"id": "barn-admin", "role": "admin", "barn_id": "b1", "email": "ba@fixtures.equinesync.invalid"}
ACTORS = {"super_admin": SA, "platform_admin": PA, "support_admin": SUP, "billing_admin": BILL, "read_only_auditor": AUD}
ACTIONS = ("approve", "reject", "request-info", "suspend", "reactivate")


def _pending(uid="p1", **over):
    return {"id": uid, "role": "trainer", "email": f"{uid}@fixtures.equinesync.invalid", "account_status": "active",
            "role_status": "pending_review", "signup_source": "marketplace", "barn_id": "b1",
            "created_at": "2026-11-01T00:00:00+00:00", **over}


def _portal(*rows):
    db = _db()
    db.users.rows += [dict(BILL), dict(SA2), dict(BARN_ADMIN)] + [dict(r) for r in rows]
    return db


def _row(db, uid):
    return next(u for u in db.users.rows if u["id"] == uid)


def _act(db, actor, uid, action, json=None):
    body = json if json is not None else ({"review_note": "note"} if action in ("reject", "request-info") else {})
    return _app(db, actor, with_outside=False).post(f"/api/admin/portal/users/{uid}/{action}", json=body)


# ---------------------------------------------------------------- who may do what (admin3)

@pytest.mark.parametrize("role,can_mutate,can_request_info", [
    ("super_admin", True, True),
    ("platform_admin", True, True),
    ("support_admin", False, True),
    ("billing_admin", False, False),
    ("read_only_auditor", False, False),
])
def test_each_platform_role_mutates_only_as_the_matrix_says(store, role, can_mutate, can_request_info):
    for action in ACTIONS:
        start = {"account_status": "suspended"} if action == "reactivate" else {}
        db = _portal(_pending(**start))
        before = dict(_row(db, "p1"))
        allowed = can_request_info if action == "request-info" else can_mutate
        r = _act(db, ACTORS[role], "p1", action)
        assert r.status_code == (200 if allowed else 403), (role, action, r.text)
        if not allowed:
            assert _row(db, "p1") == before, (role, action)   # a refusal writes nothing


@pytest.mark.parametrize("actor", [SA, PA, SUP])
def test_no_admin_acts_on_their_own_account(store, actor):
    for action in ACTIONS:
        db = _portal()
        before = dict(_row(db, actor["id"]))
        r = _act(db, actor, actor["id"], action)
        assert r.status_code == 403, (actor["platform_role"], action, r.text)
        assert r.json()["detail"] == "Cannot perform admin actions on your own account."
        assert _row(db, actor["id"]) == before


def test_only_a_super_admin_mutates_a_super_admin(store):
    for action in ACTIONS:
        db = _portal()
        r = _act(db, PA, SA2["id"], action)
        assert r.status_code == 403, (action, r.text)
        assert r.json()["detail"] == "Only a super_admin may mutate another super_admin."
        assert _row(db, SA2["id"]).get("account_status") != "suspended"
    db = _portal()
    suspended = _act(db, SA, SA2["id"], "suspend")
    assert suspended.status_code == 200 and suspended.json()["account_status"] == "suspended"
    reactivated = _act(db, SA, SA2["id"], "reactivate")
    assert reactivated.status_code == 200 and reactivated.json()["account_status"] == "active"


def test_a_barn_admin_holds_no_portal_power(store):
    db = _portal(_pending())
    c = _app(db, BARN_ADMIN, with_outside=False)
    for path in ("/api/admin/portal/users", "/api/admin/portal/approvals", "/api/admin/portal/users/p1"):
        assert c.get(path).status_code == 403, path
    assert c.post("/api/admin/portal/users/p1/approve", json={}).status_code == 403
    assert _row(db, "p1")["role_status"] == "pending_review"


# ---------------------------------------------------------------- what each action does (admin3)

def test_approve_activates_once_and_a_repeat_is_a_no_op_audited_once(store):
    db = _portal(_pending())
    first = _act(db, PA, "p1", "approve")
    assert first.status_code == 200, first.text
    assert first.json()["role_status"] == "active" and _row(db, "p1")["review_decided_by"] == PA["id"]
    again = _act(db, PA, "p1", "approve")
    assert again.status_code == 200 and again.json().get("_noop") is True
    rows = store.by_action("admin.user.approve")
    assert len(rows) == 1
    meta = rows[0]["metadata"]
    assert meta["before"]["role_status"] == "pending_review" and meta["after"]["role_status"] == "active"
    assert "@" not in meta["target_email_masked"] and "note" not in meta and "review_note" not in meta


def test_approve_into_a_barn_that_does_not_exist_is_refused_and_writes_nothing(store):
    db = _portal(_pending())
    r = _act(db, PA, "p1", "approve", json={"barn_id": "no-such-barn"})
    assert r.status_code == 404
    assert _row(db, "p1")["role_status"] == "pending_review" and store.by_action("admin.user.approve") == []
    assert _act(db, PA, "p1", "approve", json={"barn_id": "b1"}).status_code == 200


def test_reject_stores_the_note_and_a_repeat_keeps_the_first(store):
    db = _portal(_pending())
    note = "Application missing trainer certification."
    r = _act(db, PA, "p1", "reject", json={"review_note": f"  {note}  "})
    assert r.status_code == 200 and r.json()["role_status"] == "rejected"
    assert _row(db, "p1")["review_note"] == note                     # trimmed
    again = _act(db, PA, "p1", "reject", json={"review_note": "a second note"})
    assert again.json().get("_noop") is True and _row(db, "p1")["review_note"] == note
    assert len(store.by_action("admin.user.reject")) == 1


def test_request_info_leaves_the_account_pending(store):
    db = _portal(_pending())
    r = _act(db, SUP, "p1", "request-info", json={"review_note": "Need additional documents."})
    assert r.status_code == 200, r.text
    row = _row(db, "p1")
    assert row["role_status"] == "pending_review" and row["info_requested_at"] and row["info_requested_by"] == SUP["id"]


def test_a_review_note_over_500_characters_is_refused(store):
    db = _portal(_pending())
    assert _act(db, PA, "p1", "reject", json={"review_note": "x" * 501}).status_code == 422
    assert _row(db, "p1")["role_status"] == "pending_review"
    assert _act(db, PA, "p1", "reject", json={"review_note": "x" * 500}).status_code == 200
    assert len(_row(db, "p1")["review_note"]) == 500


def test_the_approvals_list_shows_pending_accounts_only(store):
    db = _portal(_pending("p1"), _pending("p2", role_status="active"))
    r = _app(db, SUP, with_outside=False).get("/api/admin/portal/approvals")
    assert r.status_code == 200
    assert [u["id"] for u in r.json()["items"]] == ["p1"]


def test_user_reads_name_only_safe_fields():
    from core.helpers import USER_SECRET_FIELDS
    from routes.admin_portal.users import _USER_SAFE_FIELDS
    assert _USER_SAFE_FIELDS["_id"] == 0
    assert all(v == 1 for k, v in _USER_SAFE_FIELDS.items() if k != "_id")       # an allowlist, never a denylist
    assert not (set(_USER_SAFE_FIELDS) - {"_id"}) & set(USER_SECRET_FIELDS)
    assert not {k for k in _USER_SAFE_FIELDS if "password" in k or "token" in k or "secret" in k}


# ---------------------------------------------------------------- the review queue (review_queue_and_lifecycle)

def _queue(user, db):
    async def get_current_user():
        return dict(user)
    from routes import admin_review
    app = FastAPI()
    app.include_router(admin_review.build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app, raise_server_exceptions=False)


def _queue_db(*rows):
    db = _RichDB()
    db.users.rows += [dict(r) for r in rows]
    return db


@pytest.fixture
def quiet(monkeypatch):
    async def record(**_k):
        return None
    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_denial", lambda *a, **k: None)


def test_the_queue_lists_pending_accounts_to_platform_reviewers_only(quiet):
    db = _queue_db(_pending("p1"), _pending("p2", role_status="active"))
    r = _queue(SUP, db).get("/api/admin/review-queue")
    assert r.status_code == 200 and [u["id"] for u in r.json()["items"]] == ["p1"]
    for outsider in (BARN_ADMIN, BILL, AUD, {"id": "o", "role": "horse_owner", "barn_id": "b1"}):
        assert _queue(outsider, db).get("/api/admin/review-queue").status_code == 403, outsider["id"]
        assert _queue(outsider, db).post("/api/admin/review-queue/p1/approve").status_code == 403
    assert _row(db, "p1")["role_status"] == "pending_review"


def test_approving_unlocks_the_account_records_the_decision_and_refuses_a_repeat(quiet):
    from core.auth import PENDING_ROLE_STATUSES
    db = _queue_db(_pending("p1"))
    r = _queue(PA, db).post("/api/admin/review-queue/p1/approve")
    assert r.status_code == 200, r.text
    row = _row(db, "p1")
    assert row["role_status"] == "approved" and row["review_decided_by"] == PA["id"] and row["review_decided_at"]
    assert row["role_status"] not in PENDING_ROLE_STATUSES          # the account now holds its role's powers
    assert [(d["user_id"], d["decision"]) for d in db.review_decisions.rows] == [("p1", "approved")]
    assert _queue(PA, db).post("/api/admin/review-queue/p1/approve").status_code == 409
    assert len(db.review_decisions.rows) == 1


def test_rejecting_keeps_the_account_with_the_reason_and_lists_it_in_history(quiet):
    from core.auth import PENDING_ROLE_STATUSES
    db = _queue_db(_pending("p1"), _pending("p2"))
    c = _queue(SA, db)
    r = c.post("/api/admin/review-queue/p1/reject", json={"reason": "  Insufficient credentials "})
    assert r.status_code == 200, r.text
    row = _row(db, "p1")
    assert row["role_status"] == "rejected" and row["review_rejection_reason"] == "Insufficient credentials"
    assert row["role_status"] in PENDING_ROLE_STATUSES             # soft reject: the account stays, powerless
    assert db.review_decisions.rows[-1]["reason"] == "Insufficient credentials"
    assert c.post("/api/admin/review-queue/p2/approve").status_code == 200
    history = c.get("/api/admin/review-queue/history")
    assert history.status_code == 200 and {u["id"] for u in history.json()["items"]} == {"p1", "p2"}
    assert c.post("/api/admin/review-queue/p1/reject", json={"reason": "again"}).status_code == 409


def test_an_unknown_account_is_404_and_writes_nothing(quiet):
    db = _queue_db(_pending("p1"))
    for action in ("approve", "reject"):
        assert _queue(PA, db).post(f"/api/admin/review-queue/nope-nope/{action}", json={}).status_code == 404
    assert db.review_decisions.rows == [] and _row(db, "p1")["role_status"] == "pending_review"


def test_the_queue_reads_name_no_secret_field():
    from core.helpers import USER_SECRET_FIELDS
    from routes.admin_review import _SAFE_USER_PROJECTION
    assert all(_SAFE_USER_PROJECTION.get(field) == 0 for field in USER_SECRET_FIELDS)
