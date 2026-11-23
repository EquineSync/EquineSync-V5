"""FD-2026-09-09-08 — leasee grants with revocation and audit history.

Founder decision, 9 Sep 2026: the leasee grant and revocation model is
launch scope; owner or trainer invites remain allowed, owner oversight is
retained, revocation/audit history is built. These tests pin
core/leasee_grants.py and routes/leasee_grants.py through the real router,
and prove that an active grant reaches the owner-safe reads (owner updates
through its real router; the horse-ledger and owner-portal clause lists by
source) and leaves them again on revocation and expiry.

Fake DB (the launch-migrations harness), no Mongo, no network.
"""
from __future__ import annotations

import asyncio
import re
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_launch_migrations import NOW, _DB  # noqa: E402

from core import leasee_grants as lg  # noqa: E402
from routes.leasee_grants import build_router as build_leasee_router  # noqa: E402
from routes.owner_updates import build_router as build_owner_updates_router  # noqa: E402

OWNER = {"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1", "email": "olive@x.test", "full_name": "Olive"}
TRAINER = {"id": "trainer-1", "role": "trainer", "barn_id": "barn-1", "email": "t@x.test", "full_name": "Tess"}
OTHER_TRAINER = {"id": "trainer-2", "role": "trainer", "barn_id": "barn-1", "email": "t2@x.test"}
MANAGER = {"id": "mgr-1", "role": "barn_manager", "barn_id": "barn-1", "email": "m@x.test", "full_name": "Mo"}
LESSEE = {"id": "lessee-1", "role": "horse_owner", "barn_id": "barn-1", "email": "lee@x.test", "full_name": "Lee"}
# An adult rider: an unknown-age rider gets notices only through guardians (FF-04-R008, FF-07-R008).
RIDER = {"id": "rider-1", "role": "rider", "barn_id": "barn-1", "email": "r@x.test", "full_name": "Ria",
         "minor_status": "adult"}
GROOM = {"id": "groom-1", "role": "groom", "barn_id": "barn-1", "email": "g@x.test"}
FAR_OWNER = {"id": "far-1", "role": "horse_owner", "barn_id": "barn-2", "email": "far@x.test"}
BELLA = {"id": "h-bella", "barn_id": "barn-1", "name": "Bella", "primary_owner_id": "owner-1",
         "trainer_id": "trainer-1"}
DUKE = {"id": "h-duke", "barn_id": "barn-1", "name": "Duke", "owner_user_ids": ["owner-1"]}


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    captured = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


def _db() -> _DB:
    db = _DB()
    db.users.rows += [dict(u) for u in (OWNER, TRAINER, OTHER_TRAINER, MANAGER, LESSEE, RIDER, GROOM, FAR_OWNER)]
    db.horses.rows += [dict(BELLA), dict(DUKE)]
    return db


def _client(db: _DB, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_leasee_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _owner_updates_client(db: _DB, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)

    async def list_collection(name, query, sort_field=None, limit=500):
        rows = await db[name].find(query).to_list(limit)
        if sort_field:
            rows.sort(key=lambda r: r.get(sort_field) or "", reverse=True)
        return rows

    app = FastAPI()
    app.include_router(build_owner_updates_router(
        db=db, get_current_user=get_current_user, list_collection=list_collection,
        clean=lambda d: {k: v for k, v in d.items() if k != "_id"}, new_id=lg.new_id), prefix="/api")
    return TestClient(app)


def _grant(db, by, horse="h-bella", **body):
    return _client(db, by).post(f"/api/horses/{horse}/leasee-grants", json=body)


def _horse(db, horse_id="h-bella"):
    return next(h for h in db.horses.rows if h["id"] == horse_id)


def _grant_row(db, grant_id):
    return next(g for g in db.horse_access_grants.rows if g["id"] == grant_id)


# ---------------------------------------------------------------------------
# Who may grant, to whom
# ---------------------------------------------------------------------------

def test_owner_trainer_and_manager_may_grant_and_nobody_else(_quiet_audit):
    db = _db()
    r = _grant(db, OWNER, user_id="lessee-1", note="Summer lease")
    assert r.status_code == 200, r.text
    g = r.json()["grant"]
    assert g["status"] == "active" and g["granted_by_role"] == "owner" and g["scope"] == ["read", "request"]
    assert g["grantee_user_id"] == "lessee-1" and g["activated_at"] and g["ends_at"] is None
    assert g["history"][0]["event"] == "granted" and g["history"][0]["actor_user_id"] == "owner-1"
    assert _horse(db)["lessee_user_ids"] == ["lessee-1"]
    assert _quiet_audit[-1]["action"] == "leasee_grant.created"
    assert _quiet_audit[-1]["metadata"]["granted_by_role"] == "owner"
    assert "lee@x.test" not in str(_quiet_audit[-1]["metadata"])  # email never audited whole
    note = next(n for n in db.notifications.rows if n["user_id"] == "lessee-1")
    assert note["event_type"] == "leasee_grant.granted" and note["category"] == "leasee_access"

    # The assigned trainer may grant on Bella but not on Duke; another trainer on neither.
    assert _grant(db, TRAINER, user_id="rider-1").status_code == 200
    assert _grant_row(db, _client(db, OWNER).get("/api/horses/h-bella/leasee-grants").json()["items"][0]["id"])
    assert _grant(db, TRAINER, horse="h-duke", user_id="rider-1").status_code == 403
    assert _grant(db, OTHER_TRAINER, user_id="rider-1").status_code == 403
    # Oversight roles may grant; a lessee, a groom, and the far owner may not.
    assert _grant(db, MANAGER, horse="h-duke", user_id="rider-1").status_code == 200
    assert _grant(db, LESSEE, user_id="rider-1").status_code == 403
    assert _grant(db, GROOM, user_id="rider-1").status_code == 403
    assert _grant(db, FAR_OWNER, user_id="rider-1").status_code == 404  # cross-barn: no existence leak


def test_grantee_rules_same_barn_client_roles_only_no_owner_no_duplicates():
    db = _db()
    assert _grant(db, OWNER).status_code == 422  # user_id or email
    assert _grant(db, OWNER, user_id="nobody").status_code == 404
    assert _grant(db, OWNER, user_id="groom-1").status_code == 409  # staff are not lessees
    assert _grant(db, OWNER, user_id="far-1").status_code == 409  # other barn: invite first
    assert _grant(db, OWNER, user_id="owner-1").status_code == 409  # already the owner
    assert _grant(db, OWNER, user_id="lessee-1").status_code == 200
    assert _grant(db, OWNER, email="LEE@x.test").status_code == 409  # already active, matched by email
    assert _grant(db, OWNER, user_id="lessee-1", ends_at="not-a-date").status_code == 422
    assert _grant(db, OWNER, user_id="rider-1", ends_at=(NOW - timedelta(days=1)).isoformat()).status_code == 422
    assert len(db.horse_access_grants.rows) == 1


# ---------------------------------------------------------------------------
# Pending grants by email, activated by account creation or invite acceptance
# ---------------------------------------------------------------------------

def test_pending_email_grant_activates_when_the_account_joins_the_barn(_quiet_audit):
    db = _db()
    r = _grant(db, OWNER, email="New.Lessee@x.test ")
    assert r.status_code == 200, r.text
    g = r.json()["grant"]
    assert g["status"] == "pending" and g["grantee_user_id"] is None and g["grantee_email"] == "new.lessee@x.test"
    assert _horse(db).get("lessee_user_ids") in (None, [])
    assert _grant(db, OWNER, email="new.lessee@x.test").status_code == 409  # one pending grant per email

    # An account in another barn does not activate it; one in this barn does.
    elsewhere = {"id": "new-far", "role": "horse_owner", "barn_id": "barn-2", "email": "new.lessee@x.test"}
    assert asyncio.run(lg.activate_pending_grants(db, elsewhere)) == 0
    staff = {"id": "new-staff", "role": "groom", "barn_id": "barn-1", "email": "new.lessee@x.test"}
    assert asyncio.run(lg.activate_pending_grants(db, staff)) == 0
    joined = {"id": "new-1", "role": "horse_owner", "barn_id": "barn-1", "email": "new.lessee@x.test"}
    assert asyncio.run(lg.activate_pending_grants(db, joined)) == 1
    row = _grant_row(db, g["id"])
    assert row["status"] == "active" and row["grantee_user_id"] == "new-1" and row["activated_at"]
    assert [h["event"] for h in row["history"]] == ["granted", "activated"]
    assert _horse(db)["lessee_user_ids"] == ["new-1"]
    assert _quiet_audit[-1]["action"] == "leasee_grant.activated"
    assert asyncio.run(lg.activate_pending_grants(db, joined)) == 0  # nothing pending now


def test_verification_and_invite_acceptance_call_the_activation_hook():
    auth = (BACKEND / "routes" / "auth.py").read_text(encoding="utf-8")
    invites = (BACKEND / "routes" / "invites.py").read_text(encoding="utf-8")
    # Lead, 9 Nov 2026: a signup alone doesn't prove the inbox, so neither self-serve signup activates anything
    # addressed to its email. Verifying the email does, and so does accepting an emailed invite.
    verify = auth.index('@router.post("/auth/verify-email")')
    assert auth.count("await leasee_grants.activate_pending_grants(db, u)") == 1
    assert auth.index("await leasee_grants.activate_pending_grants(db, u)") > verify
    assert "leasee_grants.activate_pending_grants(db, user)" not in auth
    assert ('await leasee_grants.activate_pending_grants(db, {**accepted_user, "barn_id": invite_barn}, via_invite=True)'
            in invites)


# ---------------------------------------------------------------------------
# Owner oversight: view everything, revoke anything; trainers revoke their own
# ---------------------------------------------------------------------------

def test_a_lessee_is_named_without_their_home_role_or_barn(_quiet_audit):
    """The lead, 15 Nov: a lease row records no role for its lessee, so the listing names them alone, never with
    the role their account holds (Lee's is horse_owner) or their home barn."""
    db = _db()
    granted = _grant(db, OWNER, user_id="lessee-1")
    assert granted.status_code == 200, granted.text
    listing = _client(db, OWNER).get("/api/horses/h-bella/leasee-grants")
    assert listing.status_code == 200, listing.text
    assert [i["grantee"] for i in listing.json()["items"]] == [{"full_name": "Lee"}]


def test_owner_oversight_and_revocation_rules(_quiet_audit):
    db = _db()
    by_owner = _grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    by_trainer = _grant(db, TRAINER, user_id="rider-1").json()["grant"]["id"]
    assert sorted(_horse(db)["lessee_user_ids"]) == ["lessee-1", "rider-1"]

    listing = _client(db, OWNER).get("/api/horses/h-bella/leasee-grants").json()
    assert listing["count"] == 2 and listing["viewer_role"] == "owner"
    assert {i["granted_by_role"] for i in listing["items"]} == {"owner", "trainer"}
    assert {i["grantee"]["full_name"] for i in listing["items"]} == {"Lee", "Ria"}
    assert sorted(listing["active_lessee_user_ids"]) == ["lessee-1", "rider-1"]
    assert _client(db, LESSEE).get("/api/horses/h-bella/leasee-grants").status_code == 403
    assert _client(db, OTHER_TRAINER).get("/api/horses/h-bella/leasee-grants").status_code == 403
    assert _client(db, MANAGER).get("/api/horses/h-bella/leasee-grants").json()["viewer_role"] == "barn_manager"

    # The trainer may not revoke the owner's grant; the owner may revoke the trainer's.
    r = _client(db, TRAINER).post(f"/api/horses/h-bella/leasee-grants/{by_owner}/revoke", json={"reason": "not mine"})
    assert r.status_code == 403
    r = _client(db, OWNER).post(f"/api/horses/h-bella/leasee-grants/{by_trainer}/revoke",
                                json={"reason": "Lease ended early"})
    assert r.status_code == 200, r.text
    g = r.json()["grant"]
    assert g["status"] == "revoked" and g["revoked_by_user_id"] == "owner-1"
    assert g["revoke_reason"] == "Lease ended early"
    assert [h["event"] for h in g["history"]] == ["granted", "revoked"]
    assert g["history"][-1]["previous_status"] == "active"
    assert _horse(db)["lessee_user_ids"] == ["lessee-1"]
    assert _quiet_audit[-1]["action"] == "leasee_grant.revoked"
    assert _quiet_audit[-1]["metadata"]["reason"] == "Lease ended early"
    assert next(n for n in db.notifications.rows if n["event_type"] == "leasee_grant.revoked")["user_id"] == "rider-1"
    # Revoking again is a no-op; the trainer may revoke their own; a lessee may revoke nothing.
    again = _client(db, OWNER).post(f"/api/horses/h-bella/leasee-grants/{by_trainer}/revoke", json={"reason": "again"})
    assert again.json()["noop"] is True
    own = _grant(db, TRAINER, user_id="rider-1").json()["grant"]["id"]
    assert _client(db, TRAINER).post(f"/api/horses/h-bella/leasee-grants/{own}/revoke",
                                     json={"reason": "done"}).status_code == 200
    assert _client(db, LESSEE).post(f"/api/horses/h-bella/leasee-grants/{by_owner}/revoke",
                                    json={"reason": "not mine"}).status_code == 403
    missing = _client(db, OWNER).post("/api/horses/h-bella/leasee-grants/nope/revoke", json={"reason": "gone"})
    assert missing.status_code == 404


def test_expiry_is_read_lazily_and_made_durable_by_the_pass(monkeypatch, _quiet_audit):
    db = _db()
    monkeypatch.setattr("core.leasee_grants.now_utc", lambda: NOW)
    ends = (NOW + timedelta(days=30)).isoformat()
    gid = _grant(db, OWNER, user_id="lessee-1", ends_at=ends).json()["grant"]["id"]
    forever = _grant(db, OWNER, user_id="rider-1").json()["grant"]["id"]
    assert _client(db, LESSEE).get("/api/me/leasee-grants").json()["items"][0]["horse"]["name"] == "Bella"

    monkeypatch.setattr("core.leasee_grants.now_utc", lambda: NOW + timedelta(days=31))
    listing = _client(db, OWNER).get("/api/horses/h-bella/leasee-grants").json()
    assert {i["id"]: i["status"] for i in listing["items"]} == {gid: "expired", forever: "active"}
    assert _client(db, LESSEE).get("/api/me/leasee-grants").json()["count"] == 0
    assert sorted(_horse(db)["lessee_user_ids"]) == ["lessee-1", "rider-1"]  # not yet durable
    assert _client(db, LESSEE).post("/api/leasee-grants/expire-run").status_code == 403
    r = _client(db, MANAGER).post("/api/leasee-grants/expire-run")
    assert r.status_code == 200 and r.json() == {"ok": True, "scanned": 1, "expired": 1}
    assert _grant_row(db, gid)["status"] == "expired" and _grant_row(db, gid)["history"][-1]["event"] == "expired"
    assert _horse(db)["lessee_user_ids"] == ["rider-1"]
    assert _quiet_audit[-1]["action"] == "leasee_grant.expired"
    # A second pass finds nothing; the expired grant cannot be "revoked" into a new state.
    assert _client(db, MANAGER).post("/api/leasee-grants/expire-run").json()["expired"] == 0
    assert _client(db, OWNER).post(f"/api/horses/h-bella/leasee-grants/{gid}/revoke",
                                   json={"reason": "late"}).json()["noop"] is True


# ---------------------------------------------------------------------------
# The grant reaches the owner-safe reads, and leaves them again
# ---------------------------------------------------------------------------

def test_active_grant_reaches_owner_updates_and_revocation_removes_it():
    db = _db()
    db.owner_updates.rows += [
        {"id": "ou-1", "barn_id": "barn-1", "horse_id": "h-bella", "body": "Bella update", "status": "published",
         "visibility": "owner_facing", "kind": "routine", "created_at": "2026-09-01T00:00:00+00:00"},
        {"id": "ou-2", "barn_id": "barn-1", "horse_id": "h-duke", "body": "Duke update", "status": "published",
         "visibility": "owner_facing", "kind": "routine", "created_at": "2026-09-01T00:00:00+00:00"},
    ]
    lessee_reads = _owner_updates_client(db, LESSEE)
    assert lessee_reads.get("/api/owner-updates").json() == []
    gid = _grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    seen = lessee_reads.get("/api/owner-updates").json()
    assert [u["id"] for u in seen] == ["ou-1"]  # Bella only, never Duke
    _client(db, OWNER).post(f"/api/horses/h-bella/leasee-grants/{gid}/revoke", json={"reason": "ended"})
    assert lessee_reads.get("/api/owner-updates").json() == []
    # The owner's own view is unchanged throughout.
    assert {u["id"] for u in _owner_updates_client(db, OWNER).get("/api/owner-updates").json()} == {"ou-1", "ou-2"}


def test_owner_safe_clause_lists_and_request_contract_carry_the_lessee_through_the_lease():
    # FF-07-R004: these read through the lease (leased_horse_ids / is_active_lessee), not the horse's
    # lessee_user_ids alone, which kept an expired lease reading until the expiry pass ran.
    ledger = (BACKEND / "routes" / "horse_ledger.py").read_text(encoding="utf-8")
    backlog = (BACKEND / "routes" / "backlog.py").read_text(encoding="utf-8")
    updates = (BACKEND / "routes" / "owner_updates.py").read_text(encoding="utf-8")
    clauses = ledger.split("def _owner_safe_horse_clauses", 1)[1].split("async def _list_owner_safe_horses", 1)[0]
    assert "fd08.lessee_ids_clause(leased_ids)" in clauses and '{"owner_user_ids": uid}' in clauses
    assert '{"lessee_user_ids": uid}' not in clauses
    contract = ledger.split("def _can_use_owner_request_contract", 1)[1].split("def _owner_safe_horse_projection", 1)[0]
    assert "await is_active_lessee(db, user, horse)" in contract and "lessee_user_ids" not in contract
    owned = backlog.split("async def _owned_horse_ids_for_user", 1)[1].split("horse_docs = await db.horses.find(", 1)[0]
    assert "fd08.lessee_ids_clause(await fd08.leased_horse_ids(db, user))" in owned
    owner_ids = updates.split("async def _owner_horse_ids", 1)[1].split("return [h[\"id\"] for h in horses]", 1)[0]
    assert "fd08.lessee_ids_clause(await fd08.leased_horse_ids(db, user))" in owner_ids
    assert lg.lessee_clause({"id": "u"}) == {"lessee_user_ids": "u"}


def test_multiple_active_grants_keep_the_horse_field_until_the_last_ends(monkeypatch):
    db = _db()
    monkeypatch.setattr("core.leasee_grants.now_utc", lambda: NOW)
    first = _grant(db, OWNER, user_id="lessee-1", ends_at=(NOW + timedelta(days=5)).isoformat()).json()["grant"]["id"]
    # Same person, second (open-ended) grant from the trainer while the first still runs: refused as duplicate.
    assert _grant(db, TRAINER, user_id="lessee-1").status_code == 409
    monkeypatch.setattr("core.leasee_grants.now_utc", lambda: NOW + timedelta(days=6))
    assert _grant(db, TRAINER, user_id="lessee-1").status_code == 200  # first one expired, a new one is fine
    _client(db, MANAGER).post("/api/leasee-grants/expire-run")
    assert _grant_row(db, first)["status"] == "expired"
    assert _horse(db)["lessee_user_ids"] == ["lessee-1"]  # the trainer's active grant keeps it


def test_server_wiring_indexes_and_docs():
    server = (BACKEND / "server.py").read_text(encoding="utf-8")
    assert "from routes.leasee_grants import build_router as build_leasee_grants_router" in server
    block = server.split("# FD-08 — leasee access grants", 1)[1].split("\n\n", 1)[0]
    assert "build_leasee_grants_router(" in block and "dependencies=PRODUCT_FACILITY_DEPS)" in block
    lifespan = (BACKEND / "core" / "lifespan.py").read_text(encoding="utf-8")
    assert 'db.horse_access_grants.create_index([("grantee_email", 1), ("status", 1)])' in lifespan
    doc = (ROOT / "docs" / "LEASEE_ACCESS.md").read_text(encoding="utf-8")
    for needle in ("FD-2026-09-09-08", "owner keeps oversight", "lessee_user_ids", "/me/leasee-grants",
                   "does not grant billing visibility"):
        assert needle in doc, needle
    assert lg.STATUSES == ("pending", "active", "revoked", "expired")
    assert lg.LESSEE_ROLES == ("horse_owner", "parent", "rider")


def test_frontend_surfaces_use_the_grant_routes_and_keep_owner_oversight():
    """The owner's horse view, the staff horse profile, and the owner portal
    carry the leasee surfaces, all through the routes above; the owner-safe
    page keeps its private-term boundary."""
    panel = (ROOT / "frontend" / "src" / "components" / "LeaseeGrantsPanel.jsx").read_text(encoding="utf-8")
    for needle in ("`/horses/${horseId}/leasee-grants`", 'editor.execute("revoke", { grant_id: grant.id',
                   'api.get("/me/leasee-grants")', "The owner keeps oversight and may end any grant.",
                   'e?.response?.status === 403', "waits as pending and activates when that person joins the barn",
                   'data-testid="leasee-grants-panel"', "leasee-grant-revoke-", "leasee-grant-history-"):
        assert needle in panel, needle
    # Revoke is offered to the owner and oversight roles for any grant, and to the issuer of a grant.
    assert 'OVERSIGHT_ROLES = new Set(["owner", "admin", "barn_manager"])' in panel
    assert "grant.granted_by_user_id === user?.id" in panel
    owner_page = (ROOT / "frontend" / "src" / "pages" / "OwnerCareLedger.jsx").read_text(encoding="utf-8")
    assert 'data-testid="owner-leasee-access-section"' in owner_page
    assert "<LeaseeGrantsPanel horseId={horseId} />" in owner_page
    profile = (ROOT / "frontend" / "src" / "pages" / "HorseProfile.jsx").read_text(encoding="utf-8")
    assert '"Leasee access"' in profile and 'tab === "Leasee access" && canManage' in profile
    portal = (ROOT / "frontend" / "src" / "pages" / "OwnerPortal.jsx").read_text(encoding="utf-8")
    assert "usesOwnerSafeHorseList && <MyLeaseeAccessCard" in portal
    doc = (ROOT / "docs" / "LEASEE_ACCESS.md").read_text(encoding="utf-8")
    assert "LeaseeGrantsPanel.jsx" in doc

def test_a_standalone_owner_cannot_activate_an_unstamped_primary_lease():
    db = _db()
    horse = {"id": "legacy-horse"}
    db.horses.rows.append(horse)
    user = {**LESSEE, "barn_id": None, "email_verified": True}
    row = lg.new_grant(horse=horse, grantor=OWNER, grantor_kind="owner", grantee_user_id=None,
                       grantee_email=user["email"], ends_at=None, note=None, now=NOW)
    db.horse_access_grants.rows.append(row)
    assert asyncio.run(lg.activate_pending_grants(db, user)) == 0
    assert _grant_row(db, row["id"])["status"] == "pending"
    assert not horse.get(lg.HORSE_FIELD)
