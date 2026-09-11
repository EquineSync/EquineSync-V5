"""Tests for routes/account.py + core/account_lifecycle.py.

Covers the PIA-identified gap closure (FD-OPS-038): self-service export and
deletion, the minor-safeguarding self-delete block, guardian-assisted
deletion clearing that same block, and the two continuity protections (sole
active guardian, sole barn admin) that stay hard blocks regardless of who
initiates the request.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.account import build_router


def _value(doc: Dict[str, Any], key: str) -> Any:
    actual: Any = doc
    for part in key.split("."):
        if not isinstance(actual, dict):
            return None
        actual = actual.get(part)
    return actual


def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, expected in (query or {}).items():
        if key == "$or":
            if not any(_matches(doc, clause) for clause in expected):
                return False
            continue
        actual = _value(doc, key)
        if isinstance(expected, dict) and "$in" in expected:
            if actual not in expected["$in"]:
                return False
        elif isinstance(expected, dict) and "$nin" in expected:
            if actual in expected["$nin"]:
                return False
        elif isinstance(expected, dict) and "$ne" in expected:
            if actual == expected["$ne"]:
                return False
        elif actual != expected:
            return False
    return True


def _project(doc: Dict[str, Any], projection: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not projection:
        return dict(doc)
    included = {k for k, v in projection.items() if v and k != "_id"}
    if not included:
        return {k: v for k, v in doc.items() if k != "_id"}
    return {k: doc.get(k) for k in included if k in doc}


class _Cursor:
    def __init__(self, rows: List[Dict[str, Any]], projection=None):
        self.rows = rows
        self.projection = projection

    async def to_list(self, limit):
        return [_project(row, self.projection) for row in self.rows[:limit]]


class _Collection:
    def __init__(self, rows=None):
        self.rows: List[Dict[str, Any]] = list(rows or [])

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if _matches(row, query):
                return _project(row, projection)
        return None

    def find(self, query=None, projection=None):
        return _Cursor([row for row in self.rows if _matches(row, query or {})], projection)

    async def count_documents(self, query=None):
        return len([row for row in self.rows if _matches(row, query or {})])

    async def insert_one(self, doc):
        self.rows.append(dict(doc))

    async def update_one(self, query, update):
        for row in self.rows:
            if _matches(row, query):
                row.update(update.get("$set", {}))
                return
        raise AssertionError(f"update_one matched nothing: {query}")

    async def update_many(self, query, update):
        count = 0
        for row in self.rows:
            if _matches(row, query):
                row.update(update.get("$set", {}))
                count += 1
        return count


class _FakeDB:
    def __init__(self):
        self.users = _Collection([])
        self.student_profiles = _Collection([])
        self.riders = _Collection([])
        self.guardian_links = _Collection([])
        self.guardian_workflow_consents = _Collection([])
        self.owners = _Collection([])
        self.invoices = _Collection([])
        self.messages = _Collection([])
        self.incidents = _Collection([])
        self.horses = _Collection([])
        self.horse_provider_assignments = _Collection([])
        self.audit_log = _Collection([])
        self.refresh_tokens = _Collection([])
        self.subscriptions = _Collection([])
        self.store_billing_events = _Collection([])

    def __getitem__(self, name):
        return getattr(self, name)


def _client(db: _FakeDB, user: Dict[str, Any]):
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _adult(**overrides) -> Dict[str, Any]:
    base = {
        "id": "user-adult-1",
        "email": "adult@example.com",
        "full_name": "Adult One",
        "role": "horse_owner",
        "barn_id": "barn-1",
        "account_status": "active",
    }
    base.update(overrides)
    return base


def test_adult_self_delete_happy_path():
    db = _FakeDB()
    user = _adult()
    db.users.rows.append(dict(user))
    client = _client(db, user)

    resp = client.post("/api/account/delete", json={"confirm": True, "reason": "no longer needed"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["user_id"] == "user-adult-1"

    stored = db.users.rows[0]
    assert stored["account_status"] == "deleted"
    assert stored["email"] == "deleted-user-adult-1@deleted.equinesync.invalid"
    assert stored["full_name"] == "Deleted User"
    assert stored["password_hash"] != None and stored["password_hash"] != ""

    # Note: audit.record() writes to the shared core.db.db singleton, not the
    # fake db this router was built with — same pattern every other router in
    # this codebase uses (e.g. routes/auth.py's logout/logout_all never pass
    # `_db` either). It's fail-open by design, so it can't be asserted against
    # here without a real Mongo instance; that's out of scope for this suite.


def test_delete_requires_confirm_flag():
    db = _FakeDB()
    user = _adult()
    db.users.rows.append(dict(user))
    client = _client(db, user)

    resp = client.post("/api/account/delete", json={})
    assert resp.status_code == 422
    assert db.users.rows[0]["account_status"] == "active"


def test_minor_cannot_self_delete():
    db = _FakeDB()
    minor = _adult(id="user-minor-1", email="minor@example.com", role="rider")
    db.users.rows.append(dict(minor))
    db.student_profiles.rows.append({
        "id": "student-1",
        "linked_user_id": "user-minor-1",
        "barn_id": "barn-1",
        "birthdate": "2015-01-01",  # under 13 as of any reasonable "as_of" in this test suite's era
    })
    client = _client(db, minor)

    resp = client.post("/api/account/delete", json={"confirm": True})
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["code"] == "minor_requires_guardian_action"
    assert db.users.rows[0]["account_status"] == "active"


def test_guardian_assisted_deletion_of_linked_minor_succeeds():
    db = _FakeDB()
    guardian = _adult(id="user-guardian-1", email="guardian@example.com", role="parent")
    minor = _adult(id="user-minor-1", email="minor@example.com", role="rider")
    db.users.rows.extend([dict(guardian), dict(minor)])
    db.student_profiles.rows.append({
        "id": "student-1",
        "linked_user_id": "user-minor-1",
        "barn_id": "barn-1",
        "birthdate": "2012-01-01",
    })
    db.guardian_links.rows.append({
        "id": "link-1",
        "student_profile_id": "student-1",
        "guardian_user_id": "user-guardian-1",
        "barn_id": "barn-1",
        "status": "active",
    })
    client = _client(db, guardian)

    resp = client.post("/api/account/user-minor-1/delete", json={"confirm": True, "reason": "guardian request"})
    assert resp.status_code == 200, resp.text

    stored_minor = next(r for r in db.users.rows if r["id"] == "user-minor-1")
    assert stored_minor["account_status"] == "deleted"
    stored_guardian = next(r for r in db.users.rows if r["id"] == "user-guardian-1")
    assert stored_guardian["account_status"] == "active"  # only the target was deleted


def test_non_guardian_non_admin_cannot_delete_someone_else():
    db = _FakeDB()
    bystander = _adult(id="user-bystander-1", role="horse_owner")
    other = _adult(id="user-other-1", role="horse_owner")
    db.users.rows.extend([dict(bystander), dict(other)])
    client = _client(db, bystander)

    resp = client.post("/api/account/user-other-1/delete", json={"confirm": True})
    assert resp.status_code == 403
    assert db.users.rows[1]["account_status"] == "active"


def test_sole_active_guardian_cannot_self_delete():
    db = _FakeDB()
    guardian = _adult(id="user-guardian-1", role="parent")
    db.users.rows.append(dict(guardian))
    db.guardian_links.rows.append({
        "id": "link-1",
        "student_profile_id": "student-1",
        "guardian_user_id": "user-guardian-1",
        "status": "active",
    })
    client = _client(db, guardian)

    resp = client.post("/api/account/delete", json={"confirm": True})
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "sole_active_guardian"
    assert db.users.rows[0]["account_status"] == "active"


def test_guardian_with_coguardian_can_self_delete():
    db = _FakeDB()
    guardian = _adult(id="user-guardian-1", role="parent")
    db.users.rows.append(dict(guardian))
    db.guardian_links.rows.append({
        "id": "link-1", "student_profile_id": "student-1",
        "guardian_user_id": "user-guardian-1", "status": "active",
    })
    db.guardian_links.rows.append({
        "id": "link-2", "student_profile_id": "student-1",
        "guardian_user_id": "user-coguardian-2", "status": "active",
    })
    client = _client(db, guardian)

    resp = client.post("/api/account/delete", json={"confirm": True})
    assert resp.status_code == 200, resp.text
    assert db.users.rows[0]["account_status"] == "deleted"


def test_sole_barn_admin_cannot_self_delete():
    db = _FakeDB()
    admin = _adult(id="user-admin-1", role="admin")
    db.users.rows.append(dict(admin))
    client = _client(db, admin)

    resp = client.post("/api/account/delete", json={"confirm": True})
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "sole_barn_admin"


def test_barn_admin_with_co_admin_can_self_delete():
    db = _FakeDB()
    admin = _adult(id="user-admin-1", role="admin")
    co_admin = _adult(id="user-admin-2", role="admin")
    db.users.rows.extend([dict(admin), dict(co_admin)])
    client = _client(db, admin)

    resp = client.post("/api/account/delete", json={"confirm": True})
    assert resp.status_code == 200, resp.text


def test_export_excludes_password_hash_and_includes_account():
    db = _FakeDB()
    user = _adult(password_hash="super-secret-hash")
    db.users.rows.append(dict(user))
    client = _client(db, user)

    resp = client.get("/api/account/export")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "password_hash" not in body["account"]
    assert body["account"]["email"] == "adult@example.com"
    assert "generated_at" in body
    assert "note" in body
