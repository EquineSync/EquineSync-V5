"""FD-2026-10-02-43: the founder's eight answers to the role-scoping audit.

1 who adds a horse and who owns it; 2 the safety stop list; 4 service
requests; 5 the barn's plan; 6 a trainer's invoice authority is granted;
7 the owner decides what fellow members see of a horse; 8 trainers cover
each other's lessons only by an accepted, revocable grant.
(3, open incident reporting, is unchanged.)
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")
BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_owner_sees_everything import _RichDB  # noqa: E402
from core import barn_grants, horse_sharing  # noqa: E402
from routes import barn_grants as barn_grants_routes  # noqa: E402
from routes import horses, operations, subscriptions  # noqa: E402


def _u(uid: str, role: str, **extra) -> Dict[str, Any]:
    return {"id": uid, "role": role, "barn_id": "barn-1", "email": f"{uid}@x.test", "full_name": uid, **extra}


OLIVE = _u("olive", "horse_owner")
OTTO = _u("otto", "horse_owner")
PARENT = _u("pat", "parent")
RIDER = _u("rider-acct", "rider")
GROOM = _u("groom-1", "groom")
TRAINER_A = _u("tr-a", "trainer")
TRAINER_B = _u("tr-b", "trainer")
MANAGER = _u("mgr-1", "barn_manager")


def _db() -> _RichDB:
    db = _RichDB()
    db.users.rows += [dict(u) for u in (OLIVE, OTTO, PARENT, RIDER, GROOM, TRAINER_A, TRAINER_B, MANAGER)]
    db.owners.rows.append({"id": "own-rec", "barn_id": "barn-1", "full_name": "Paper Owner"})
    db.horses.rows.append({
        "id": "h-olive", "barn_id": "barn-1", "name": "Bella", "breed": "TB", "color": "bay", "stall": "A-1", "status": "active",
        "owner_id": "olive", "primary_owner_id": "olive", "insurance": "policy 9", "allergies": ["bute"], "emergency_notes": "call first",
        "feed_plan": "2 flakes", "discipline": "jumper", "training_goals": "1.10m", "safety_stop_active": False, "internal_flag": "x",
    })
    db.lessons.rows += [
        {"id": "l-a", "barn_id": "barn-1", "rider_id": "r-1", "trainer_id": "tr-a", "start_time": "2026-10-03T10:00:00+00:00", "status": "scheduled"},
        {"id": "l-b", "barn_id": "barn-1", "rider_id": "r-1", "trainer_id": "tr-b", "start_time": "2026-10-03T11:00:00+00:00", "status": "scheduled"},
    ]
    db.safety_stops.rows.append({"id": "ss-1", "barn_id": "barn-1", "status": "active", "subject_name": "A Rider", "reason": "fall", "raised_at": "2026-10-01"})
    return db


def _client(db: _RichDB, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)

    def clean(doc):
        if doc:
            doc.pop("_id", None)
        return doc

    async def list_collection(coll, query=None, sort_field=None, limit=500):
        cursor = db[coll].find(query or {}, {"_id": 0})
        if sort_field:
            cursor = cursor.sort(sort_field, -1)
        return [clean(r) for r in await cursor.to_list(limit)]

    new_id = lambda: str(uuid.uuid4())  # noqa: E731
    kw = dict(db=db, get_current_user=get_current_user, list_collection=list_collection, clean=clean, new_id=new_id)
    app = FastAPI()
    app.include_router(horses.build_router(**kw), prefix="/api")
    app.include_router(operations.build_router(**kw), prefix="/api")
    app.include_router(barn_grants_routes.build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_denial", lambda *a, **k: None)


# ---- 1: adding a horse ------------------------------------------------------

def test_an_owners_new_horse_is_their_own_whatever_the_body_says():
    db = _db()
    r = _client(db, OTTO).post("/api/horses", json={"name": "Duke", "owner_id": "olive"})
    assert r.status_code == 200 and r.json()["owner_id"] == "otto"


@pytest.mark.parametrize("user", [MANAGER, TRAINER_A])
def test_management_and_trainers_name_the_owner_and_may_name_themselves(user):
    db = _db()
    c = _client(db, user)
    assert c.post("/api/horses", json={"name": "No Owner"}).status_code == 422
    assert c.post("/api/horses", json={"name": "Stranger", "owner_id": "not-in-barn"}).status_code == 422
    assert c.post("/api/horses", json={"name": "Clients", "owner_id": "olive"}).json()["owner_id"] == "olive"
    assert c.post("/api/horses", json={"name": "Mine", "owner_id": user["id"]}).json()["owner_id"] == user["id"]
    assert c.post("/api/horses", json={"name": "Paper", "owner_id": "own-rec"}).json()["owner_id"] == "own-rec"
    options = c.get("/api/horses/owner-options").json()
    assert options[0] == {"id": user["id"], "label": "Me"}
    assert {"olive", "groom-1", "own-rec"} <= {o["id"] for o in options}


@pytest.mark.parametrize("user", [RIDER, PARENT, GROOM])
def test_nobody_else_adds_a_horse(user):
    db = _db()
    c = _client(db, user)
    assert c.post("/api/horses", json={"name": "X", "owner_id": user["id"]}).status_code == 403
    assert c.get("/api/horses/owner-options").status_code == 403
    assert len(db.horses.rows) == 1


# ---- 2: safety stop list ------------------------------------------------------

def test_the_safety_stop_list_is_for_management_and_trainers():
    db = _db()
    for user in (OLIVE, PARENT, RIDER, GROOM):
        assert _client(db, user).get("/api/safety-stops").status_code == 403, user["role"]
    for user in (MANAGER, TRAINER_A):
        assert len(_client(db, user).get("/api/safety-stops").json()) == 1


# ---- 4: service requests ------------------------------------------------------

def test_a_non_staff_member_requests_a_service_only_for_their_own_horse():
    db = _db()
    body = {"horse_id": "h-olive", "type": "grooming", "details": "x"}
    assert _client(db, RIDER).post("/api/service-requests", json=body).status_code == 404
    assert _client(db, OTTO).post("/api/service-requests", json=body).status_code == 404
    assert _client(db, OLIVE).post("/api/service-requests", json=body).status_code == 200
    assert _client(db, GROOM).post("/api/service-requests", json=body).status_code == 200


# ---- 5: the barn's plan -------------------------------------------------------

def test_the_plan_reader_rule():
    """The barn's plan is management's. Everyone else reads their own account, never the barn's (13 Nov 2026: the rule
    lives in subscriptions._billing_account, which the plan, usage and portal routes all resolve through)."""
    import asyncio
    from core.billing_workspace import personal_workspace_id

    db = _db()
    db.barns.rows.append({"id": "barn-1", "name": "Barn", "subscription_id": "sub-barn", "stripe_customer_id": "cus-barn"})
    db.subscriptions.rows.append({"id": "sub-barn", "barn_id": "barn-1", "owner_user_id": "mgr-1",
                                  "plan_tier_code": "starter_barn", "status": "active"})

    def resolve(user, scope=None):
        return asyncio.run(subscriptions._billing_account(db, user, scope))

    for manager in (MANAGER, {**OTTO, "role": "barn_owner"}):
        row, plan, own = resolve(manager)
        assert row["id"] == "barn-1" and plan["id"] == "sub-barn" and own is False
    with pytest.raises(Exception) as ageless:                                 # a rider with no age on record
        resolve(RIDER)
    assert ageless.value.status_code == 403
    for user in (OTTO, {**RIDER, "minor_status": "adult"}, PARENT, GROOM, TRAINER_A):
        row, plan, own = resolve(user)
        assert own is True and row["id"] == personal_workspace_id(user) != "barn-1"
        assert plan is None and not row.get("stripe_customer_id")          # nothing of the barn's reaches them
    row, plan, own = resolve(MANAGER, "own")                                  # a manager's own account, on request
    assert own is True and row["id"] == personal_workspace_id(MANAGER) and plan is None
    with pytest.raises(Exception) as refused:
        resolve({**MANAGER, "minor_status": "minor_13_to_17"})
    assert refused.value.status_code == 403
    src = (BACKEND / "routes" / "subscriptions.py").read_text()
    # The plan, usage and the portal; and (#960) the reinstatement-fee checkout, which pays the debt the plan read shows.
    assert src.count("await _billing_account(db, user, ") == 4
    assert "barn, _subscription, _own = await _billing_account(db, user, body.scope)" in src
    # The scope is judged inside the resolver, after the minor refusal: a minor learns nothing from a mistyped scope.
    with pytest.raises(Exception) as mistyped:
        resolve(MANAGER, "barn")
    assert mistyped.value.status_code == 422
    with pytest.raises(Exception) as minor_first:
        resolve({**MANAGER, "minor_status": "minor_13_to_17"}, "barn")
    assert minor_first.value.status_code == 403


# ---- 6: invoice authority -----------------------------------------------------

def test_invoice_authority_is_granted_by_management_and_ends_when_revoked():
    db = _db()
    import asyncio
    run = asyncio.new_event_loop().run_until_complete
    assert run(barn_grants.has_invoice_authority(db, MANAGER)) is True
    assert run(barn_grants.has_invoice_authority(db, TRAINER_A)) is False
    assert _client(db, TRAINER_A).post("/api/barn-grants/invoice-authority", json={"trainer_user_id": "tr-a"}).status_code == 403
    assert _client(db, MANAGER).post("/api/barn-grants/invoice-authority", json={"trainer_user_id": "olive"}).status_code == 404
    grant = _client(db, MANAGER).post("/api/barn-grants/invoice-authority", json={"trainer_user_id": "tr-a"})
    assert grant.status_code == 201 and grant.json()["status"] == "active"
    assert run(barn_grants.has_invoice_authority(db, TRAINER_A)) is True
    assert run(barn_grants.has_invoice_authority(db, TRAINER_B)) is False
    assert _client(db, MANAGER).post("/api/barn-grants/invoice-authority", json={"trainer_user_id": "tr-a"}).status_code == 409
    gid = grant.json()["id"]
    assert _client(db, TRAINER_A).post(f"/api/barn-grants/{gid}/revoke").status_code == 403
    assert _client(db, MANAGER).post(f"/api/barn-grants/{gid}/revoke").json()["status"] == "revoked"
    assert run(barn_grants.has_invoice_authority(db, TRAINER_A)) is False
    src = (BACKEND / "routes" / "billing.py").read_text()
    assert src.count("barn_grants.require_invoice_authority(") == 5
    assert 'doc["created_by_user_id"] = user.get("id")' in src
    assert "if user.get(\"role\") not in _FINANCIAL_ROLES" not in src


def test_a_trainer_has_authority_over_their_own_program_and_named_staff_over_the_facilitys():
    """The founder's clarification: a trainer adjusts the invoices they raised
    without any grant; the facility's invoices need the facility to name them.
    The facility may name any staff member, not only a trainer."""
    import asyncio
    from fastapi import HTTPException
    db = _db()
    run = asyncio.new_event_loop().run_until_complete
    own, facility = {"id": "i-1", "created_by_user_id": "tr-a"}, {"id": "i-2", "created_by_user_id": "mgr-1"}
    run(barn_grants.require_invoice_authority(db, TRAINER_A, own))
    for user, invoice in ((TRAINER_A, facility), (TRAINER_A, {"id": "legacy"}), (TRAINER_B, own), (GROOM, own), (OLIVE, own)):
        with pytest.raises(HTTPException) as exc:
            run(barn_grants.require_invoice_authority(db, user, invoice))
        assert exc.value.status_code == 403
    run(barn_grants.require_invoice_authority(db, MANAGER, own))
    named = _client(db, MANAGER).post("/api/barn-grants/invoice-authority", json={"trainer_user_id": "groom-1"})
    assert named.status_code == 201
    run(barn_grants.require_invoice_authority(db, GROOM, facility))
    assert _client(db, MANAGER).post("/api/barn-grants/invoice-authority", json={"trainer_user_id": "rider-acct"}).status_code == 404
    listing = _client(db, MANAGER).get("/api/barn-grants").json()
    assert {"tr-a", "tr-b", "groom-1"} == {p["id"] for p in listing["staff"]}


# ---- 7: what fellow members see of a horse ------------------------------------

def test_a_fellow_member_sees_the_basics_until_the_owner_shares_more():
    db = _db()
    otto = _client(db, OTTO)
    seen = otto.get("/api/horses/h-olive").json()
    assert seen["name"] == "Bella" and seen["stall"] == "A-1" and seen["member_view"] is True
    for private in ("owner_id", "primary_owner_id", "insurance", "allergies", "emergency_notes", "feed_plan", "training_goals", "internal_flag", "member_sharing"):
        assert private not in seen, private
    assert "insurance" not in otto.get("/api/horses").json()[0]

    olive = _client(db, OLIVE)
    assert olive.get("/api/horses/h-olive").json()["insurance"] == "policy 9"
    assert [h["horse_id"] for h in olive.get("/api/horses/member-sharing").json()] == ["h-olive"]
    put = olive.put("/api/horses/h-olive/member-sharing", json={"health": True, "owner": True})
    assert put.status_code == 200
    assert {g["key"]: g["shared"] for g in put.json()["groups"]} == {"owner": True, "training": False, "care": False, "health": True, "insurance": False}
    seen = otto.get("/api/horses/h-olive").json()
    assert seen["allergies"] == ["bute"] and seen["owner_id"] == "olive"
    assert "insurance" not in seen and "feed_plan" not in seen and "internal_flag" not in seen
    assert olive.put("/api/horses/h-olive/member-sharing", json={"health": False}).status_code == 200
    assert "allergies" not in otto.get("/api/horses/h-olive").json()


def test_staff_see_the_whole_record_and_only_the_owner_changes_what_is_shared():
    db = _db()
    for staff in (GROOM, TRAINER_A, MANAGER):
        assert _client(db, staff).get("/api/horses/h-olive").json()["insurance"] == "policy 9"
    assert _client(db, OTTO).put("/api/horses/h-olive/member-sharing", json={"health": True}).status_code == 404
    assert _client(db, MANAGER).put("/api/horses/h-olive/member-sharing", json={"health": True}).status_code == 403
    assert _client(db, MANAGER).get("/api/horses/h-olive/member-sharing").status_code == 200
    assert _client(db, OLIVE).put("/api/horses/h-olive/member-sharing", json={"everything": True}).status_code == 422
    assert _client(db, OTTO).get("/api/horses/member-sharing").json() == []
    assert horse_sharing.settings_for(db.horses.rows[0]) == {k: False for k in horse_sharing.GROUPS}


# ---- 8: lesson cover ----------------------------------------------------------

def test_a_trainer_acts_only_on_their_own_lessons_until_cover_is_offered_and_accepted():
    db = _db()
    a, b = _client(db, TRAINER_A), _client(db, TRAINER_B)
    assert [l["id"] for l in b.get("/api/lessons").json()] == ["l-b"]
    assert b.post("/api/lessons/l-a/cancel", json={"reason": "cover"}).status_code == 404

    assert b.post("/api/barn-grants/lesson-cover", json={"trainer_user_id": "tr-b"}).status_code == 422
    assert _client(db, MANAGER).post("/api/barn-grants/lesson-cover", json={"trainer_user_id": "tr-b"}).status_code == 403
    offer = a.post("/api/barn-grants/lesson-cover", json={"trainer_user_id": "tr-b"})
    assert offer.status_code == 201 and offer.json()["status"] == "pending"
    gid = offer.json()["id"]
    # offered is not accepted: nothing changes, and the grantor cannot accept for them
    assert b.post("/api/lessons/l-a/cancel", json={"reason": "cover"}).status_code == 404
    assert a.post(f"/api/barn-grants/{gid}/accept").status_code == 404
    assert b.post(f"/api/barn-grants/{gid}/accept").json()["status"] == "active"
    assert sorted(l["id"] for l in b.get("/api/lessons").json()) == ["l-a", "l-b"]
    # cover runs one way only
    assert a.post("/api/lessons/l-b/cancel", json={"reason": "x"}).status_code == 404
    assert b.post("/api/lessons/l-a/cancel", json={"reason": "covering"}).status_code == 200


def test_cover_is_revocable_by_either_trainer_and_can_be_declined():
    db = _db()
    a, b = _client(db, TRAINER_A), _client(db, TRAINER_B)
    gid = a.post("/api/barn-grants/lesson-cover", json={"trainer_user_id": "tr-b"}).json()["id"]
    assert b.post(f"/api/barn-grants/{gid}/decline").json()["status"] == "declined"
    assert b.post(f"/api/barn-grants/{gid}/accept").status_code == 409
    gid = a.post("/api/barn-grants/lesson-cover", json={"trainer_user_id": "tr-b"}).json()["id"]
    b.post(f"/api/barn-grants/{gid}/accept")
    assert a.post(f"/api/barn-grants/{gid}/revoke").json()["status"] == "revoked"
    assert b.post("/api/lessons/l-a/cancel", json={"reason": "x"}).status_code == 404
    assert a.post(f"/api/barn-grants/{gid}/revoke").status_code == 409
    gid = a.post("/api/barn-grants/lesson-cover", json={"trainer_user_id": "tr-b"}).json()["id"]
    b.post(f"/api/barn-grants/{gid}/accept")
    assert b.post(f"/api/barn-grants/{gid}/revoke").json()["status"] == "revoked"


def test_who_sees_the_privileges_list():
    db = _db()
    a = _client(db, TRAINER_A)
    a.post("/api/barn-grants/lesson-cover", json={"trainer_user_id": "tr-b"})
    _client(db, MANAGER).post("/api/barn-grants/invoice-authority", json={"trainer_user_id": "tr-b"})
    mine = a.get("/api/barn-grants").json()
    assert len(mine["lesson_cover"]) == 1 and mine["invoice_authority"] == [] and mine["my_invoice_authority"] is False
    assert [t["id"] for t in mine["trainers"]] == ["tr-b"]
    everything = _client(db, MANAGER).get("/api/barn-grants").json()
    assert len(everything["lesson_cover"]) == 1 and len(everything["invoice_authority"]) == 1 and everything["can_grant_invoice_authority"] is True
    for user in (OLIVE, RIDER, GROOM):
        assert _client(db, user).get("/api/barn-grants").status_code == 403


def test_a_manager_still_acts_on_any_lesson_and_any_trainer_raises_a_safety_stop():
    db = _db()
    assert _client(db, MANAGER).post("/api/lessons/l-a/cancel", json={"reason": "weather"}).status_code == 200
    src = (BACKEND / "routes" / "operations.py").read_text()
    stop = src[src.index("async def raise_safety_stop"):]
    assert 'scope = barn_filter(user, {"id": lesson_id})' in stop[:stop.index("@router.")]
