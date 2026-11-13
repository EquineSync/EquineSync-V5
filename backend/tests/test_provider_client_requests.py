"""FD-2026-09-28-38 item 3, Phase A: provider-initiated client access requests
(core/provider_client_requests.py, routes/provider_client_requests.py)."""
import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "equinesync_test")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import pytest  # noqa: E402

from core import provider_client_requests as pcr  # noqa: E402
from routes import provider_client_requests as route_module  # noqa: E402
from routes.provider_client_requests import build_router  # noqa: E402


@pytest.fixture(autouse=True)
def _deliver_inline(monkeypatch):
    """The delivery runs after the answer (P2); here it runs to completion inside the request, so a test can read
    the inbox row and the mail result. tests/test_provider_client_request_privacy.py drives the real scheduling."""
    async def inline(work):
        await work
    monkeypatch.setattr(route_module, "after_response", inline)


def _matches(row, query):
    for k, v in (query or {}).items():
        if k == "$or":
            if not any(_matches(row, sub) for sub in v):
                return False
        elif isinstance(v, dict) and "$exists" in v:
            if (k in row and row.get(k) is not None) != bool(v["$exists"]):
                return False
        elif row.get(k) != v:
            return False
    return True


class _Cursor:
    def __init__(self, rows): self.rows = rows
    def sort(self, *_): return self
    async def to_list(self, length=None): return [dict(r) for r in self.rows]


class _Coll:
    def __init__(self): self.rows: List[Dict[str, Any]] = []
    async def find_one(self, q, proj=None):
        for r in self.rows:
            if _matches(r, q): return dict(r)
        return None
    def find(self, q=None, proj=None): return _Cursor([r for r in self.rows if _matches(r, q or {})])
    async def insert_one(self, doc): self.rows.append(dict(doc))
    async def update_one(self, q, update, upsert=False):
        for r in self.rows:
            if _matches(r, q):
                r.update(update.get("$set", {}))
                for k, v in update.get("$addToSet", {}).items():
                    r.setdefault(k, [])
                    if v not in r[k]: r[k].append(v)
                return type("R", (), {"matched_count": 1})()
        return type("R", (), {"matched_count": 0})()
    async def count_documents(self, q): return len([r for r in self.rows if _matches(r, q)])


class _DB:
    def __init__(self): self._c = {}
    def __getattr__(self, name):
        if name.startswith("_"): raise AttributeError(name)
        return self._c.setdefault(name, _Coll())
    def __getitem__(self, name): return getattr(self, name)


PROVIDER = {"id": "vet-1", "email": "vet@example.com", "role": "veterinarian", "full_name": "Dr. Vet", "barn_id": "barn-1"}
OWNER = {"id": "owner-1", "email": "owner@example.com", "role": "horse_owner", "full_name": "Olive Owner", "barn_id": "barn-1"}


def _client(db, user):
    async def get_current_user(): return dict(user)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _db_with_premium_provider():
    db = _DB()
    db.users.rows += [dict(PROVIDER), dict(OWNER)]
    db.subscriptions.rows.append({"id": "sub-1", "owner_user_id": "vet-1", "plan_tier_code": "service_provider_premium", "status": "active"})
    db.horses.rows += [{"id": "h1", "name": "Bella", "barn_id": "barn-1", "owner_id": "owner-1"},
                       {"id": "h2", "name": "Comet", "barn_id": "barn-1", "owner_id": "owner-1"},
                       {"id": "h3", "name": "NotMine", "barn_id": "barn-1", "owner_id": "owner-2"}]
    return db


def test_provider_without_the_plan_is_refused(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _DB(); db.users.rows += [dict(PROVIDER), dict(OWNER)]
    r = _client(db, PROVIDER).post("/api/service-provider/client-requests", json={"email": "owner@example.com"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "premium_required"
    assert db.provider_client_requests.rows == []


def test_owner_role_cannot_use_the_provider_side(monkeypatch):
    db = _db_with_premium_provider()
    assert _client(db, OWNER).post("/api/service-provider/client-requests", json={"email": "vet@example.com"}).status_code == 403


def test_request_notifies_the_owner_and_records_mail(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db_with_premium_provider()
    r = _client(db, PROVIDER).post("/api/service-provider/client-requests", json={"email": "Owner@Example.com", "message": "I shod Bella last spring."})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "pending" and body["provider_category"] == "vet"
    assert not {"owner_user_id", "owner_name", "awaiting_signup", "mail"} & set(body)   # P2: never to the provider
    row = db.provider_client_requests.rows[0]
    assert row["owner_user_id"] == "owner-1"
    assert row["owner_email"] == "owner@example.com" and row["expires_at"] > row["created_at"]
    # The email went through the minor-safety chokepoint: one delivery to the
    # adult owner, nothing held, and the policy record kept beside the request.
    assert row["mail"]["deliveries"] == 1 and row["mail"]["held"] == 0
    assert row["mail"]["status"] in ("dev_logged", "sent")
    assert row["mail"]["delivery_recipient_policy"] is not None
    note = db.notifications.rows[0]
    assert note["user_id"] == "owner-1" and note["event_type"] == "provider_client_request.received"
    assert "Dr. Vet" in note["title"] and "nothing is shared until you approve" in note["summary"].lower()
    # A second pending request to the same client is refused.
    assert _client(db, PROVIDER).post("/api/service-provider/client-requests", json={"email": "owner@example.com"}).status_code == 409


def test_unknown_email_creates_a_waiting_request_with_a_signup_email(monkeypatch):
    """Phase B: the client is not on EquineSync yet; the request waits and the
    email carries a signup link with the address prefilled."""
    monkeypatch.setenv("RESEND_API_KEY", "")
    monkeypatch.setenv("APP_BASE_URL", "https://www.example.com")
    db = _db_with_premium_provider()
    r = _client(db, PROVIDER).post("/api/service-provider/client-requests", json={"email": "New.Owner@example.com"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "pending" and body["owner_email"] == "new.owner@example.com"
    assert db.notifications.rows == []  # nobody to notify in-app yet
    row = db.provider_client_requests.rows[0]
    assert row["owner_user_id"] is None and row["awaiting_signup"] is True
    assert row["mail"]["status"] in ("dev_logged", "sent", "error")
    # Duplicate waiting request to the same address is refused.
    assert _client(db, PROVIDER).post("/api/service-provider/client-requests", json={"email": "new.owner@example.com"}).status_code == 409


def test_waiting_request_attaches_when_the_client_signs_up_and_is_then_approvable(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db_with_premium_provider()
    created = _client(db, PROVIDER).post("/api/service-provider/client-requests", json={"email": "new.owner@example.com"}).json()

    import asyncio
    new_owner = {"id": "owner-9", "email": "New.Owner@example.com", "role": "horse_owner", "full_name": "Nina New"}
    db.users.rows.append(dict(new_owner))
    db.horses.rows.append({"id": "h9", "name": "Pip", "barn_id": "barn-1", "owner_id": "owner-9"})
    assert asyncio.run(pcr.attach_pending_requests(db, new_owner)) == 1
    row = db.provider_client_requests.rows[0]
    assert row["owner_user_id"] == "owner-9" and row["awaiting_signup"] is False and row["owner_name"] == "Nina New"
    # A second signup with the same email attaches nothing more.
    assert asyncio.run(pcr.attach_pending_requests(db, new_owner)) == 0

    owner = _client(db, new_owner)
    mine = owner.get("/api/me/client-requests").json()
    assert [r["id"] for r in mine["requests"]] == [created["id"]] and [h["id"] for h in mine["horses"]] == ["h9"]
    ok = owner.post(f"/api/me/client-requests/{created['id']}/approve", json={"horse_ids": ["h9"]})
    assert ok.status_code == 200 and len(db.horse_access_grants.rows) == 1
    assert db.horse_access_grants.rows[0]["grantee_user_id"] == "vet-1" and db.horse_access_grants.rows[0]["horse_id"] == "h9"


def test_expired_waiting_request_does_not_attach(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db_with_premium_provider()
    _client(db, PROVIDER).post("/api/service-provider/client-requests", json={"email": "late@example.com"})
    db.provider_client_requests.rows[0]["expires_at"] = "2020-01-01T00:00:00+00:00"
    import asyncio
    assert asyncio.run(pcr.attach_pending_requests(db, {"id": "owner-late", "email": "late@example.com"})) == 0
    assert db.provider_client_requests.rows[0]["owner_user_id"] is None


def test_verification_and_invite_acceptance_call_the_attach_hook():
    # Lead, 9 Nov 2026: attached when the email is verified, or on accepting an emailed invite; never at signup.
    here = os.path.dirname(__file__)
    auth_src = open(os.path.join(here, "..", "routes", "auth.py")).read()
    invites_src = open(os.path.join(here, "..", "routes", "invites.py")).read()
    assert "provider_client_requests.attach_pending_requests(db, user)" not in auth_src
    assert auth_src.index("provider_client_requests.attach_pending_requests(db, u)") > auth_src.index('@router.post("/auth/verify-email")')
    assert "provider_client_requests.attach_pending_requests(db, accepted_user, via_invite=True)" in invites_src


def test_owner_approves_choosing_horses_and_grants_are_created(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db_with_premium_provider()
    created = _client(db, PROVIDER).post("/api/service-provider/client-requests", json={"email": "owner@example.com"}).json()

    owner = _client(db, OWNER)
    mine = owner.get("/api/me/client-requests").json()
    assert [r["id"] for r in mine["requests"]] == [created["id"]]
    assert sorted(h["id"] for h in mine["horses"]) == ["h1", "h2"]   # only the owner's own horses are offered

    # A horse the owner does not own is refused and nothing is written.
    bad = owner.post(f"/api/me/client-requests/{created['id']}/approve", json={"horse_ids": ["h1", "h3"]})
    assert bad.status_code == 403
    assert db.horse_access_grants.rows == []

    ok = owner.post(f"/api/me/client-requests/{created['id']}/approve", json={"horse_ids": ["h1", "h2", "h1"]})
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "approved" and ok.json()["horse_ids"] == ["h1", "h2"]
    grants = db.horse_access_grants.rows
    assert len(grants) == 2
    for g in grants:
        assert g["category"] == "provider" and g["grantee_user_id"] == "vet-1" and g["status"] == "active"
        assert g["granted_by_user_id"] == "owner-1" and g["granted_by_role"] == "owner"
    assert sorted(g["horse_id"] for g in grants) == ["h1", "h2"]
    # The horses now list the provider as a ledger viewer.
    for h in db.horses.rows:
        if h["id"] in ("h1", "h2"):
            assert "vet-1" in h.get("ledger_viewer_user_ids", [])
    approved_note = next(n for n in db.notifications.rows if n["event_type"] == "provider_client_request.approved")
    assert approved_note["user_id"] == "vet-1" and "2 horses" in approved_note["summary"]
    # Approving twice is refused.
    assert owner.post(f"/api/me/client-requests/{created['id']}/approve", json={"horse_ids": ["h1"]}).status_code == 409


def test_owner_declines_and_provider_is_told(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db_with_premium_provider()
    created = _client(db, PROVIDER).post("/api/service-provider/client-requests", json={"email": "owner@example.com"}).json()
    r = _client(db, OWNER).post(f"/api/me/client-requests/{created['id']}/decline")
    assert r.status_code == 200 and r.json()["status"] == "declined"
    assert db.horse_access_grants.rows == []
    assert any(n["event_type"] == "provider_client_request.declined" and n["user_id"] == "vet-1" for n in db.notifications.rows)


def test_provider_can_cancel_and_list(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db_with_premium_provider()
    prov = _client(db, PROVIDER)
    created = prov.post("/api/service-provider/client-requests", json={"email": "owner@example.com"}).json()
    assert prov.get("/api/service-provider/client-requests").json()[0]["id"] == created["id"]
    assert prov.post(f"/api/service-provider/client-requests/{created['id']}/cancel").json()["status"] == "cancelled"
    assert _client(db, OWNER).post(f"/api/me/client-requests/{created['id']}/approve", json={"horse_ids": ["h1"]}).status_code == 409


def test_expired_requests_read_as_expired_and_cannot_be_approved(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db_with_premium_provider()
    created = _client(db, PROVIDER).post("/api/service-provider/client-requests", json={"email": "owner@example.com"}).json()
    row = db.provider_client_requests.rows[0]
    row["expires_at"] = "2020-01-01T00:00:00+00:00"
    owner = _client(db, OWNER)
    assert owner.get("/api/me/client-requests").json()["requests"][0]["status"] == "expired"
    assert owner.post(f"/api/me/client-requests/{created['id']}/approve", json={"horse_ids": ["h1"]}).status_code == 409


def test_another_user_cannot_see_or_decide_the_request(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db_with_premium_provider()
    created = _client(db, PROVIDER).post("/api/service-provider/client-requests", json={"email": "owner@example.com"}).json()
    stranger = _client(db, {"id": "owner-2", "email": "o2@example.com", "role": "horse_owner"})
    assert stranger.get("/api/me/client-requests").json()["requests"] == []
    assert stranger.post(f"/api/me/client-requests/{created['id']}/approve", json={"horse_ids": ["h3"]}).status_code == 404


def test_provider_category_follows_role_then_type():
    assert pcr.provider_category({"role": "veterinarian"}) == "vet"
    assert pcr.provider_category({"role": "farrier"}) == "farrier"
    assert pcr.provider_category({"role": "service_provider", "provider_type": "veterinarian"}) == "vet"
    assert pcr.provider_category({"role": "service_provider", "provider_type": "bodyworker"}) == "other"


def test_a_card_opened_before_a_merge_cannot_grant_on_the_merged_profile():
    import asyncio
    import pytest
    db = _DB()
    db.horses.rows.append({"id": "dup", "name": "Bella again", "barn_id": "barn-1", "owner_id": "owner-1",
                           "lifecycle_state": "merged"})
    db.users.rows.append({"id": "vet-1", "email": "vet@example.test", "role": "veterinarian", "full_name": "Vet"})
    with pytest.raises(ValueError, match="merged into another profile"):
        asyncio.run(pcr.approve(db, row={"id": "r1", "provider_user_id": "vet-1"}, owner={"id": "owner-1"}, horse_ids=["dup"]))
