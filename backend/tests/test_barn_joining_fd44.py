"""FD-2026-10-02-44: a public signup creates its own barn or asks to join an
established one. It never lands in a barn shared with other signups."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")
BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_owner_sees_everything import _RichColl, _RichDB, _matches  # noqa: E402
from core import barn_joining as bj  # noqa: E402
from routes import barn_joining as routes_bj  # noqa: E402


def _signup(uid: str, role: str, **extra) -> Dict[str, Any]:
    user = {"id": uid, "role": role, "email": f"{uid}@x.test", "full_name": uid.title(), **extra}
    user.update(bj.signup_workspace_fields(user))
    return user


MANAGER = {"id": "mgr-1", "role": "barn_manager", "barn_id": "barn-est", "email": "m@x.test", "full_name": "Morgan"}
MIRRORED: list = []
GROOM = {"id": "groom-1", "role": "groom", "barn_id": "barn-est", "email": "g@x.test"}
OTHER_MANAGER = {"id": "mgr-2", "role": "barn_manager", "barn_id": "barn-other", "email": "m2@x.test"}


def _db(*signups) -> _RichDB:
    db = _RichDB()
    db.users.rows += [dict(u) for u in (MANAGER, GROOM, OTHER_MANAGER, *signups)]
    db.barns.rows += [
        {"id": "barn-est", "name": "Willow Creek Stables", "facility_type": "boarding", "status": "active", "address": "1 Private Lane", "contact_email": "office@x.test"},
        {"id": "barn-other", "name": "Willow Bend", "status": "active"},
        {"id": "barn-off", "name": "Willow Closed", "status": "disabled"},
        {"id": "acct_owner_abc", "name": "Willow Personal", "account_type": "individual_owner"},
    ]
    return db


def _client(db: _RichDB, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(next(u for u in db.users.rows if u["id"] == user["id"]))
    app = FastAPI()
    app.include_router(routes_bj.build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    async def record(**kwargs):
        return None

    async def no_grants(*_a, **_k):
        return 0
    async def mirror(_db, *, users=None, generated_at=None):
        MIRRORED.extend(dict(u) for u in users or [])
        return {}

    async def update_many(self, query, update, upsert=False):
        for row in self.rows:
            if _matches(row, query or {}):
                row.update((update or {}).get("$set", {}))
    MIRRORED.clear()
    monkeypatch.setattr(_RichColl, "update_many", update_many, raising=False)
    monkeypatch.setattr(bj, "backfill_account_memberships_from_users", mirror)
    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.leasee_grants.activate_pending_grants", no_grants)
    monkeypatch.setattr("core.horse_ledger_grants.activate_pending_grants", no_grants)


def _user(db, uid):
    return next(u for u in db.users.rows if u["id"] == uid)


def test_two_signups_never_share_a_workspace_and_neither_is_the_old_shared_barn():
    a, b = _signup("u-a", "horse_owner"), _signup("u-b", "horse_owner")
    assert a["barn_id"] != b["barn_id"] and a["workspace"] == "private"
    assert a["barn_id"].startswith("acct_owner_") and "primary" not in (a["barn_id"], b["barn_id"])
    assert bj.signup_workspace_fields({"id": "u-a"})["barn_id"] == a["barn_id"]  # derived from the id, stable
    src = (BACKEND / "routes" / "auth.py").read_text()
    assert '"barn_id": PRIMARY_BARN_ID' not in src
    assert src.count("user.update(barn_joining.signup_workspace_fields(user))") == 2


@pytest.mark.parametrize("sent, stored", [("America/Denver", "America/Denver"), ("  America/Denver  ", "America/Denver"), ("America/New_York", "America/New_York"),
                                          ("Not/AZone", None), ("America", None), ("", None), (None, None)])
def test_a_new_barn_takes_the_zone_its_creator_sent_and_stores_none_otherwise(sent, stored):
    owner = _signup("u-tz", "barn_owner", role_status="approved")
    db = _db(owner)
    r = _client(db, owner).post("/api/barn-access/create", json={"name": "Hollow Oak Farm", "timezone": sent})
    assert r.status_code == 201, r.text
    assert next(b for b in db.barns.rows if b["id"] == r.json()["barn"]["id"]).get("timezone") == stored


def test_a_signup_creates_its_own_barn_and_becomes_its_manager():
    owner = _signup("u-bo", "barn_owner", role_status="approved")
    db = _db(owner)
    c = _client(db, owner)
    access = c.get("/api/barn-access").json()
    assert access["workspace"] == "private" and access["can_create_barn"] is True and access["can_request_to_join"] is False
    r = c.post("/api/barn-access/create", json={"name": "Hollow Oak Farm", "facility_type": "training"})
    assert r.status_code == 201, r.text
    barn_id = r.json()["barn"]["id"]
    assert barn_id.startswith("barn_")
    moved = _user(db, "u-bo")
    assert (moved["barn_id"], moved["role"], moved["workspace"]) == (barn_id, "barn_manager", "barn")
    assert moved["previous_workspace_id"] == owner["barn_id"] and moved["created_barn_as_role"] == "barn_owner"
    barn = next(b for b in db.barns.rows if b["id"] == barn_id)
    assert barn["name"] == "Hollow Oak Farm" and barn["created_by"] == "u-bo" and barn["profile_in_barns"] is True
    # once in a barn, neither path is open again
    assert c.post("/api/barn-access/create", json={"name": "Second"}).status_code == 409
    assert c.post("/api/barn-access/requests", json={"barn_id": "barn-est"}).status_code == 409
    assert c.get("/api/barn-access").json()["barn"]["name"] == "Hollow Oak Farm"


def test_who_may_create_a_barn():
    for role, extra, code in (("rider", {}, 403), ("parent", {}, 403), ("service_provider", {}, 403),
                              ("horse_owner", {"minor_status": "minor_13_to_17"}, 403), ("trainer", {}, 201), ("horse_owner", {}, 201)):
        user = _signup(f"u-{role}-{code}-{len(extra)}", role, **extra)
        db = _db(user)
        assert _client(db, user).post("/api/barn-access/create", json={"name": "A Barn"}).status_code == code, (role, extra)
    assert _client(_db(), MANAGER).post("/api/barn-access/create", json={"name": "A Barn"}).status_code == 409


def test_the_barn_search_shows_names_only_and_only_real_open_barns():
    owner = _signup("u-o", "horse_owner")
    c = _client(_db(owner), owner)
    assert c.get("/api/barn-access/barns?q=wi").json() == []  # three letters at least
    found = c.get("/api/barn-access/barns?q=willow").json()
    assert sorted(b["id"] for b in found) == ["barn-est", "barn-other"]
    assert set(found[0]) == {"id", "name", "facility_type"}
    assert c.get("/api/barn-access/barns?q=.*").json() == []  # the text is matched literally


def test_a_request_to_join_changes_nothing_until_the_barns_management_approves():
    owner = _signup("u-o", "horse_owner")
    db = _db(owner)
    c = _client(db, owner)
    r = c.post("/api/barn-access/requests", json={"barn_id": "barn-est", "message": "I board Bella with you"})
    assert r.status_code == 201 and r.json()["status"] == "pending" and "requester_email" not in r.json()
    rid = r.json()["id"]
    assert _user(db, "u-o")["barn_id"] == owner["barn_id"]
    assert c.post("/api/barn-access/requests", json={"barn_id": "barn-est"}).status_code == 409
    for missing in ("barn-off", "acct_owner_abc", "no-such-barn"):
        assert c.post("/api/barn-access/requests", json={"barn_id": missing}).status_code == 404

    # only that barn's management sees or answers it
    assert _client(db, GROOM).get("/api/barn-join-requests").status_code == 403
    assert _client(db, owner).get("/api/barn-join-requests").status_code == 403
    assert _client(db, OTHER_MANAGER).get("/api/barn-join-requests").json()["pending"] == []
    assert _client(db, OTHER_MANAGER).post(f"/api/barn-join-requests/{rid}/approve").status_code == 404
    assert _client(db, GROOM).post(f"/api/barn-join-requests/{rid}/approve").status_code == 403
    mgr = _client(db, MANAGER)
    pending = mgr.get("/api/barn-join-requests").json()["pending"]
    assert [(p["id"], p["role"], p["requester_name"]) for p in pending] == [(rid, "horse_owner", "U-O")]

    assert mgr.post(f"/api/barn-join-requests/{rid}/approve").json()["status"] == "approved"
    moved = _user(db, "u-o")
    assert (moved["barn_id"], moved["role"], moved["workspace"]) == ("barn-est", "horse_owner", "barn")
    assert moved["previous_workspace_id"] == owner["barn_id"]
    assert [(m["id"], m["barn_id"]) for m in MIRRORED] == [("u-o", "barn-est")]  # the membership mirror follows
    assert mgr.post(f"/api/barn-join-requests/{rid}/approve").status_code == 409
    assert c.get("/api/barn-access").json()["barn"] == {"id": "barn-est", "name": "Willow Creek Stables", "facility_type": "boarding"}


def test_decline_and_withdraw_leave_the_account_where_it_is():
    rider = _signup("u-r", "rider")
    db = _db(rider)
    c, mgr = _client(db, rider), _client(db, MANAGER)
    rid = c.post("/api/barn-access/requests", json={"barn_id": "barn-est"}).json()["id"]
    declined = mgr.post(f"/api/barn-join-requests/{rid}/decline", json={"reason": "No lesson places"}).json()
    assert declined["status"] == "declined" and declined["decline_reason"] == "No lesson places"
    assert _user(db, "u-r")["workspace"] == "private"
    rid2 = c.post("/api/barn-access/requests", json={"barn_id": "barn-est"}).json()["id"]
    assert c.post(f"/api/barn-access/requests/{rid2}/withdraw").json()["status"] == "withdrawn"
    assert mgr.post(f"/api/barn-join-requests/{rid2}/approve").status_code == 409
    assert c.post(f"/api/barn-access/requests/{rid2}/withdraw").status_code == 409
    assert [r["status"] for r in c.get("/api/barn-access").json()["requests"]] == ["withdrawn", "declined"]


def test_staff_roles_and_trainers_join_by_invitation_and_an_approval_closes_other_open_requests():
    """Staff and providers join a barn by its invitation; since the founder's 21n (15 Nov 2026) so does a trainer. An
    approval still closes the person's other open requests (shown here with a rider, who may still ask)."""
    for uid, role in (("u-sp", "service_provider"), ("u-t", "trainer")):
        person = _signup(uid, role, role_status="approved")
        refused = _client(_db(person), person).post("/api/barn-access/requests", json={"barn_id": "barn-est"})
        assert (refused.status_code, refused.json()["detail"]) == (403, "This kind of account joins a barn by the barn's own invitation")
    rider = _signup("u-r", "rider")
    db = _db(rider)
    c = _client(db, rider)
    first = c.post("/api/barn-access/requests", json={"barn_id": "barn-est"}).json()["id"]
    second = c.post("/api/barn-access/requests", json={"barn_id": "barn-other"}).json()["id"]
    assert _client(db, MANAGER).post(f"/api/barn-join-requests/{first}/approve").status_code == 200
    assert next(r for r in db.barn_join_requests.rows if r["id"] == second)["status"] == "withdrawn"
    assert _client(db, OTHER_MANAGER).post(f"/api/barn-join-requests/{second}/approve").status_code == 409
    assert _user(db, "u-r")["barn_id"] == "barn-est" and _user(db, "u-r")["role"] == "rider"


def test_a_trainers_request_made_before_21n_cannot_be_approved_but_can_be_withdrawn():
    """A trainer's request written before 21n stays as it is (no row is rewritten). The barn sees it without an
    approve and with the words; approving is refused before anything is claimed; the person can withdraw it.
    Declining is sent as the screen sends it in tests/test_trainers_join_by_invitation.py."""
    trainer = _signup("u-t", "trainer", role_status="approved")
    db = _db(trainer)
    old = {"id": "bjr_old_trainer", "barn_id": "barn-est", "barn_name": "Established", "user_id": "u-t",
           "requester_name": "Trainer", "role": "trainer", "status": "pending", "created_at": "2026-11-10T00:00:00+00:00"}
    db.barn_join_requests.rows.append(dict(old))
    listed = _client(db, MANAGER).get("/api/barn-join-requests").json()["pending"]
    assert [(r["id"], r["approvable"], r["not_approvable_note"]) for r in listed] == [
        ("bjr_old_trainer", False, bj.APPROVE_REFUSED)]
    refused = _client(db, MANAGER).post("/api/barn-join-requests/bjr_old_trainer/approve")
    assert (refused.status_code, refused.json()["detail"]) == (409, bj.APPROVE_REFUSED)
    assert _user(db, "u-t")["barn_id"] != "barn-est"
    assert next(r for r in db.barn_join_requests.rows if r["id"] == "bjr_old_trainer")["status"] == "pending"
    mine = _client(db, trainer).get("/api/barn-access").json()
    assert mine["joins_by_invitation"] is True and mine["can_request_to_join"] is False
    assert (mine["requests"][0]["approvable"], mine["requests"][0]["not_approvable_note"]) == (False, bj.OLD_REQUEST)
    assert _client(db, trainer).post("/api/barn-access/requests/bjr_old_trainer/withdraw").status_code == 200


# ---- FD-2026-10-04-46: the accounts already in the old shared barn ----------

def _shared_db() -> _RichDB:
    db = _RichDB()
    db.users.rows += [
        {"id": "u-owner", "role": "horse_owner", "barn_id": "primary", "email": "o@x.test"},
        {"id": "u-super", "role": "horse_owner", "barn_id": "primary", "platform_role": "super_admin", "_privileged_session": proven_verdict(), "email": "s@x.test"},
        {"id": "u-nobarn", "role": "service_provider", "barn_id": None, "email": "n@x.test"},
        {"id": "u-suspended", "role": "horse_owner", "barn_id": "primary", "account_status": "suspended"},
        {"id": "u-staff", "role": "groom", "barn_id": "primary"},
        {"id": "u-elsewhere", "role": "horse_owner", "barn_id": "barn-est"},
        {"id": "u-new", "role": "rider", **bj.signup_workspace_fields({"id": "u-new"})},
    ]
    return db


def test_the_dry_run_lists_who_would_move_and_writes_nothing():
    import asyncio
    db = _shared_db()
    report = asyncio.run(bj.move_shared_barn_accounts(db, apply=False))
    assert sorted(m["user_id"] for m in report["moved"]) == ["u-nobarn", "u-owner", "u-super"]
    assert report["skipped_suspended"] == [{"user_id": "u-suspended", "role": "horse_owner"}]
    assert report["skipped_staff_role"] == [{"user_id": "u-staff", "role": "groom"}]
    assert next(m for m in report["moved"] if m["user_id"] == "u-super")["platform_role"] == "super_admin"
    assert all("email" not in m for m in report["moved"])
    assert _user(db, "u-owner")["barn_id"] == "primary" and db.audit_log.rows == []


def test_apply_moves_each_account_to_its_own_workspace_with_an_audit_row_and_is_idempotent():
    import asyncio
    db = _shared_db()
    report = asyncio.run(bj.move_shared_barn_accounts(db, apply=True))
    assert len(report["moved"]) == 3
    for uid in ("u-owner", "u-super", "u-nobarn"):
        moved = _user(db, uid)
        assert moved["barn_id"] == bj.private_workspace_id({"id": uid}) and moved["workspace"] == "private"
        assert moved["previous_workspace_id"] == "primary"
    assert _user(db, "u-super")["platform_role"] == "super_admin"  # the platform role is untouched
    assert len({_user(db, u)["barn_id"] for u in ("u-owner", "u-super", "u-nobarn")}) == 3
    for uid in ("u-suspended", "u-staff"):
        assert _user(db, uid)["barn_id"] == "primary"
    assert _user(db, "u-elsewhere")["barn_id"] == "barn-est"
    rows = {r["resource_id"]: r for r in db.audit_log.rows}
    assert set(rows) == {"u-owner", "u-super", "u-nobarn"}
    row = rows["u-nobarn"]
    assert row["action"] == "operator.user_moved_to_private_workspace" and row["actor_role"] == "(operator)"
    assert row["metadata"]["fields"]["barn_id"] == {"before": None, "after": bj.private_workspace_id({"id": "u-nobarn"})}
    assert sorted(m["id"] for m in MIRRORED) == ["u-nobarn", "u-owner", "u-super"]

    again = asyncio.run(bj.move_shared_barn_accounts(db, apply=True))
    assert again["moved"] == [] and len(db.audit_log.rows) == 3


def test_nobody_moves_while_the_shared_barn_holds_working_records():
    import asyncio
    db = _shared_db()
    db.horses.rows.append({"id": "h-1", "barn_id": "primary", "name": "Stray"})
    report = asyncio.run(bj.move_shared_barn_accounts(db, apply=True))
    assert report["blocked_by_barn_records"] == {"horses": 1} and report["moved"] == []
    assert _user(db, "u-owner")["barn_id"] == "primary" and db.audit_log.rows == []



def test_only_a_trainer_is_told_barns_add_trainers_by_invitation_never_a_new_barn_owner():
    """Review of #1479: a barn owner never could ask (20b-1 is unanswered), so their screen is unchanged."""
    for uid, role, note in (("u-bo", "barn_owner", None), ("u-t", "trainer", bj.JOIN_BY_INVITATION)):
        person = _signup(uid, role, role_status="approved")
        seen = _client(_db(person), person).get("/api/barn-access").json()
        assert (seen["joins_by_invitation"], seen["join_by_invitation_note"]) == (True, note), role


def test_a_request_made_as_a_rider_cannot_be_approved_once_the_person_is_a_trainer():
    """Review of #1479: approval moves the person under the role they hold now. A rider who asked and has since become
    a trainer (another barn's invitation, then that barn ended their staff place) joins by invitation too."""
    now_trainer = _signup("u-was-rider", "trainer", role_status="approved")
    db = _db(now_trainer)
    db.barn_join_requests.rows.append({"id": "bjr_as_rider", "barn_id": "barn-est", "barn_name": "Established",
                                       "user_id": "u-was-rider", "requester_name": "Was Rider", "role": "rider",
                                       "status": "pending", "created_at": "2026-11-10T00:00:00+00:00"})
    listed = _client(db, MANAGER).get("/api/barn-join-requests").json()["pending"]
    assert [(r["id"], r["approvable"]) for r in listed] == [("bjr_as_rider", False)]
    refused = _client(db, MANAGER).post("/api/barn-join-requests/bjr_as_rider/approve")
    assert (refused.status_code, refused.json()["detail"]) == (409, bj.APPROVE_REFUSED)
    assert _user(db, "u-was-rider")["barn_id"] != "barn-est"


@pytest.mark.parametrize("asked_as, barn_words, own_words", [
    ("rider", "This request can no longer be approved. Invite them by email instead.",
     "This barn can no longer approve this request. Ask them to invite you by email."),
    ("trainer", bj.APPROVE_REFUSED, bj.OLD_REQUEST),
])
def test_a_request_from_someone_now_neither_trainer_nor_able_to_ask_names_nothing_of_their_account(
        asked_as, barn_words, own_words):
    """Lead, 15 Nov 2026 (review of #1479): for someone who is now a groom the words name nothing about their account;
    the trainer words stay only when the request's role or the role now is one 21n took off. The barn's list, its
    refusal and the person's own screen follow the one rule."""
    groom = _signup("u-now-groom", "groom", role_status="approved")
    db = _db(groom)
    db.barn_join_requests.rows.append({"id": "bjr_groom", "barn_id": "barn-est", "barn_name": "Established",
                                       "user_id": "u-now-groom", "requester_name": "Now Groom", "role": asked_as,
                                       "status": "pending", "created_at": "2026-11-10T00:00:00+00:00"})
    assert bj.APPROVE_REFUSED_OTHER == "This request can no longer be approved. Invite them by email instead."
    assert bj.OLD_REQUEST_OTHER == "This barn can no longer approve this request. Ask them to invite you by email."
    [listed] = _client(db, MANAGER).get("/api/barn-join-requests").json()["pending"]
    assert (listed["approvable"], listed["not_approvable_note"]) == (False, barn_words)
    refused = _client(db, MANAGER).post("/api/barn-join-requests/bjr_groom/approve")
    assert (refused.status_code, refused.json()["detail"]) == (409, barn_words)
    assert _user(db, "u-now-groom")["barn_id"] != "barn-est"
    [mine] = _client(db, groom).get("/api/barn-access").json()["requests"]
    assert (mine["approvable"], mine["not_approvable_note"]) == (False, own_words)
