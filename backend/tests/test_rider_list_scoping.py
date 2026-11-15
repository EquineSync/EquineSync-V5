"""Safeguarding, 2 Oct 2026: who may see rider records.

``GET /riders`` handed the barn's whole rider list (names, ages, birthdates,
emergency contacts, photos) to every barn member except care providers. The
barn's staff see the barn's riders; every other account sees only the riders
it may act for. Read/scoping tests use a fake DB; the transactional association case uses isolated Mongo.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict

from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_barn_invoice_payments import _FakeDB  # noqa: E402
from core.helpers import clean, new_id  # noqa: E402
from routes.care import build_router  # noqa: E402


async def _unused_list_collection(*_a, **_k):  # the riders routes read the router's db
    raise AssertionError("list_collection must not be used for riders")


def _client(user: Dict[str, Any], db: _FakeDB) -> TestClient:
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user,
                                    list_collection=_unused_list_collection, clean=clean, new_id=new_id), prefix="/api")
    return TestClient(app)


def _user(uid: str, role: str, **extra) -> Dict[str, Any]:
    return {"id": uid, "role": role, "barn_id": "barn-1", "email": f"{uid}@example.test", **extra}


def _db() -> _FakeDB:
    db = _FakeDB()
    db.student_profiles.rows.extend([
        {"id": "sp-kid", "barn_id": "barn-1", "minor_status": "minor_13_to_17"},
        {"id": "sp-self", "barn_id": "barn-1", "minor_status": "adult", "linked_user_id": "rider-acct"},
    ])
    db.guardian_links.rows.append({"id": "gl-1", "barn_id": "barn-1", "guardian_user_id": "parent-1",
                                   "student_profile_id": "sp-kid", "status": "active"})
    db.riders.rows.extend([
        {"id": "r-kid", "barn_id": "barn-1", "full_name": "Kit Kid", "age": 14, "student_profile_id": "sp-kid",
         "emergency_contact": "555-0100", "created_at": "2026-09-01T00:00:00+00:00"},
        {"id": "r-other-kid", "barn_id": "barn-1", "full_name": "Other Child", "age": 11,
         "emergency_contact": "555-0101", "account_user_id": "owner-1", "created_at": "2026-09-02T00:00:00+00:00"},
        {"id": "r-adult", "barn_id": "barn-1", "full_name": "Rian Ray", "age": 40, "account_user_id": "owner-1",
         "created_at": "2026-09-03T00:00:00+00:00"},
        {"id": "r-self", "barn_id": "barn-1", "full_name": "Rae Rider", "minor_status": "adult",
         "student_profile_id": "sp-self", "created_at": "2026-09-04T00:00:00+00:00"},
        {"id": "r-elsewhere", "barn_id": "barn-2", "full_name": "Another Barn", "age": 30,
         "account_user_id": "owner-1", "created_at": "2026-09-05T00:00:00+00:00"},
    ])
    db.users.rows.extend([
        _user("owner-1", "horse_owner"), _user("parent-1", "parent"), _user("groom-1", "groom"),
        _user("kid-owner", "horse_owner", minor_status="minor_13_to_17"),
    ])
    return db


def _ids(client: TestClient):
    r = client.get("/api/riders")
    assert r.status_code == 200, r.text
    return sorted(row["id"] for row in r.json())


def test_staff_see_the_barn_s_riders_and_no_other_barn_s():
    db = _db()
    for role in ("admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"):
        assert _ids(_client(_user(f"{role}-x", role), db)) == ["r-adult", "r-kid", "r-other-kid", "r-self"], role


def test_a_parent_sees_only_the_child_they_are_a_verified_guardian_of():
    db = _db()
    assert _ids(_client(_user("parent-1", "parent"), db)) == ["r-kid"]
    assert _ids(_client(_user("parent-2", "parent"), db)) == []


def test_a_paying_account_reaches_an_adult_rider_but_never_a_minor_through_that_link():
    db = _db()
    # owner-1 is the paying account on an adult rider and (bad data) on a minor
    # and on a rider in another barn: only the adult in this barn is returned.
    assert _ids(_client(_user("owner-1", "horse_owner"), db)) == ["r-adult"]


def test_a_rider_s_own_account_sees_itself_and_a_provider_sees_nothing():
    db = _db()
    assert _ids(_client(_user("rider-acct", "rider"), db)) == ["r-self"]
    assert _ids(_client(_user("stranger", "rider"), db)) == []
    assert _client(_user("vet-1", "veterinarian"), db).get("/api/riders").json() == []


def test_only_staff_create_rider_records():
    db = _db()
    body = {"full_name": "New Rider", "age": 9}
    for role in ("parent", "horse_owner", "rider", "groom"):
        assert _client(_user(f"{role}-c", role), db).post("/api/riders", json=body).status_code == 403, role
    r = _client(_user("mgr-1", "barn_manager"), db).post("/api/riders", json=body)
    assert r.status_code == 200, r.text
    created = next(row for row in db.riders.rows if row["full_name"] == "New Rider")
    assert (created["created_by"], created["barn_id"]) == ("mgr-1", "barn-1")


def test_staff_link_an_adult_rider_to_a_paying_account_and_never_a_minor(client, isolated_app_database):
    # Account association now owns a real transaction; use the assembled route
    # and a dedicated Mongo fixture instead of a nontransactional fake.
    from test_participant_inbox_reads import seed, headers, BARN
    db = seed(isolated_app_database)
    db.riders.insert_many([
        {"id": "r-kid", "barn_id": BARN, "age": 14},
        {"id": "r-self", "barn_id": BARN, "minor_status": "adult"},
        {"id": "r-elsewhere", "barn_id": "other-barn", "age": 30},
    ])
    db.users.insert_one({"id": "groom-1", "barn_id": BARN, "role": "groom"})
    db.users.insert_one({"id": "kid-owner", "barn_id": BARN, "role": "horse_owner", "minor_status": "minor_13_to_17"})
    def put(rider, account, actor=("trainer", "trainer")):
        return client.put(f"/api/riders/{rider}/account", headers=headers(*actor), json={"account_user_id": account})
    assert put("r-kid", "guardian").status_code == 409
    assert put("r-self", "groom-1").status_code == 404
    assert put("r-self", "kid-owner").status_code == 404
    assert put("r-self", "guardian").status_code == 200
    assert db.riders.find_one({"id": "r-self"})["account_user_id"] == "guardian"
    visible = client.get("/api/riders", headers=headers("guardian", "parent"))
    assert visible.status_code == 200 and {r["id"] for r in visible.json()} == {"r-self"}
    assert put("r-self", None).status_code == 200
    assert client.get("/api/riders", headers=headers("guardian", "parent")).json() == []
    assert put("r-self", "guardian", ("guardian", "parent")).status_code == 403
    assert put("r-elsewhere", "owner").status_code == 404


# ---------------------------------------------------------------- F-25-1: a rider record carries an age

def test_a_rider_cannot_be_created_without_an_age_or_birthdate_and_the_band_is_stored():
    db = _db()
    staff = _client(_user("mgr-1", "barn_manager"), db)
    r = staff.post("/api/riders", json={"full_name": "No Age"})
    assert r.status_code == 422 and "age or date of birth" in r.json()["detail"]
    assert staff.post("/api/riders", json={"full_name": "Bad Age", "age": 400}).status_code == 422
    for body, band in (({"full_name": "Adult", "age": 34}, "adult"),
                       ({"full_name": "Teen", "age": 15}, "minor_13_to_17"),
                       ({"full_name": "Child", "birthdate": "2019-05-01"}, "under_13")):
        assert staff.post("/api/riders", json=body).status_code == 200, body
        assert next(row for row in db.riders.rows if row["full_name"] == body["full_name"])["minor_status"] == band
    # a typed status cannot contradict the age
    staff.post("/api/riders", json={"full_name": "Claimed Adult", "age": 12, "minor_status": "adult"})
    assert next(row for row in db.riders.rows if row["full_name"] == "Claimed Adult")["minor_status"] == "under_13"


def test_older_records_without_an_age_are_flagged_and_staff_can_record_it(monkeypatch):
    db = _db()
    from core import audit
    monkeypatch.setattr(audit, "db", db)   # a correction's audit row is required (fail-closed), so it needs a store
    db.riders.rows.append({"id": "r-noage", "barn_id": "barn-1", "full_name": "Legacy Rider",
                           "account_user_id": "owner-1", "created_at": "2026-08-01T00:00:00+00:00"})
    staff = _client(_user("mgr-1", "barn_manager"), db)
    flags = {row["id"]: row["needs_age"] for row in staff.get("/api/riders").json()}
    assert flags["r-noage"] is True and flags["r-adult"] is False and flags["r-kid"] is False

    assert staff.put("/api/riders/r-noage/age", json={}).status_code == 422
    assert _client(_user("parent-1", "parent"), db).put("/api/riders/r-noage/age", json={"age": 30}).status_code == 403
    minor = staff.put("/api/riders/r-noage/age", json={"age": 16})
    assert minor.status_code == 200 and minor.json()["minor_status"] == "minor_13_to_17"
    # recorded as a minor: the paying-account link is removed
    assert next(r for r in db.riders.rows if r["id"] == "r-noage")["account_user_id"] is None
    # Founder answer 23: changing an age already on record is a correction and needs a reason; moving a minor to
    # adult is EquineSync support's (23-1, "Support only").
    assert staff.put("/api/riders/r-noage/age", json={"age": 15}).status_code == 422
    assert staff.put("/api/riders/r-noage/age", json={"age": 30, "reason": "Typed 16 for 30 by mistake"}).status_code == 403
    fixed = staff.put("/api/riders/r-noage/age", json={"age": 15, "reason": "Typed 16 for 15 by mistake"})
    assert fixed.json()["minor_status"] == "minor_13_to_17" and fixed.json()["needs_age"] is False
    assert any(r.get("action") == "rider.age_corrected.intent" for r in db.audit_log.rows)

