"""Community help — founder decisions 4–5 Sep and 8 Sep 2026.

Pins, by name, the policy the founder set:

  * opt-in mode: a barn admin/manager enables it facility-wide, a trainer
    enables it independently for their own roster, and a rider / owner /
    guardian must opt in on top — nothing is visible until both are on;
  * routine husbandry only: medication, vet, farrier, and rehab tasks are
    never eligible, whatever the member does;
  * every report lands as "pending community review" on the task engine
    and touches no official record until a trainer / barn manager / barn
    admin approves it — and the approval writes the completion as the
    reviewer, through the ordinary task-engine path;
  * alerts go to the assigned trainer or the barn admin/manager's
    notification queue and review queue, require acknowledgement, and
    escalate to the barn admin/manager after 24 hours unacknowledged;
  * community help never creates a medication, health, or incident record;
  * the escalation loop is staged automation behind its own DISABLE flag.

Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import asyncio
import copy
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import community_help as ch  # noqa: E402
from routes.community_help import build_router  # noqa: E402
from task_engine import CompleteBody, TaskEngine  # noqa: E402

BARN = "barn-1"
# The board is a "today plus overdue carry-over" window on the wall clock, so
# seeded tasks are anchored to the real now, not a fixed date.
NOW = ch.now_utc()

# Collections that must never be written by community help.
FORBIDDEN_COLLECTIONS = {"medications", "medication_logs", "vet_records", "farrier_history",
                         "incidents", "health_records", "care_logs"}


# ---------------------------------------------------------------------------
# Fake Mongo — enough for core/community_help.py, the router, and
# TaskEngine.complete_task.
# ---------------------------------------------------------------------------

def _get(doc: Dict[str, Any], key: str):
    cur: Any = doc
    for part in key.split("."):
        if isinstance(cur, list) and part.isdigit():  # "items.0", as Mongo reads an array position
            cur = cur[int(part)] if int(part) < len(cur) else None
            continue
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _match_value(actual: Any, expected: Any) -> bool:
    if isinstance(expected, dict) and any(k.startswith("$") for k in expected):
        for op, arg in expected.items():
            if op == "$in":
                ok = any(a in arg for a in actual) if isinstance(actual, list) else actual in arg
            elif op == "$nin":
                ok = not (any(a in arg for a in actual) if isinstance(actual, list) else actual in arg)
            elif op == "$ne":
                ok = actual != arg
            elif op == "$exists":
                ok = (actual is not None) == bool(arg)
            elif op == "$lt":
                ok = actual is not None and actual < arg
            elif op == "$lte":
                ok = actual is not None and actual <= arg
            elif op == "$gt":
                ok = actual is not None and actual > arg
            elif op == "$gte":
                ok = actual is not None and actual >= arg
            elif op == "$regex":
                flags = re.IGNORECASE if "i" in str(expected.get("$options", "")) else 0
                ok = isinstance(actual, str) and re.search(arg, actual, flags) is not None
            elif op == "$options":
                ok = True  # read with $regex
            else:
                raise NotImplementedError(op)
            if not ok:
                return False
        return True
    if isinstance(actual, list) and not isinstance(expected, list):
        return expected in actual
    return actual == expected


def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, expected in (query or {}).items():
        if key == "$or":
            if not any(_matches(doc, clause) for clause in expected):
                return False
            continue
        if key == "$and":
            if not all(_matches(doc, clause) for clause in expected):
                return False
            continue
        if key == "$nor":
            if any(_matches(doc, clause) for clause in expected):
                return False
            continue
        if not _match_value(_get(doc, key), expected):
            return False
    return True


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, field, direction=1):
        """One field, as before; or, as Motor takes it, a list of (field, direction) pairs, the first deciding first.
        Each pass is a stable sort, so the later keys order only what the earlier ones tie."""
        for key, way in (reversed(field) if isinstance(field, list) else [(field, direction)]):
            self.rows.sort(key=lambda r, key=key: str(r.get(key) or ""), reverse=way < 0)
        return self

    def limit(self, n):
        self.rows = self.rows[:n]
        return self

    async def to_list(self, length=None):
        rows = self.rows if length is None else self.rows[:length]
        return [copy.deepcopy(r) for r in rows]


class _Coll:
    def __init__(self, name: str, db: "_DB", rows=None):
        self.name = name
        self.db = db
        self.rows: List[Dict[str, Any]] = [copy.deepcopy(r) for r in (rows or [])]

    def find(self, query=None, projection=None):
        return _Cursor([r for r in self.rows if _matches(r, query or {})])

    async def find_one(self, query, projection=None, **_options):  # sort= etc.: rows are already in insertion order
        for r in self.rows:
            if _matches(r, query or {}):
                return copy.deepcopy(r)
        return None

    async def count_documents(self, query):
        return len([r for r in self.rows if _matches(r, query or {})])

    async def distinct(self, key, query=None):   # flat keys, as Motor's distinct over top-level fields
        out = []
        for r in self.rows:
            if _matches(r, query or {}):
                value = r.get(key)
                for item in (value if isinstance(value, list) else [value]):
                    if item is not None and item not in out:
                        out.append(item)
        return out

    async def insert_one(self, doc, session=None):
        self.db.written.add(self.name)
        self.rows.append(copy.deepcopy(doc))

    async def insert_many(self, docs):
        for d in docs:
            await self.insert_one(d)

    def _apply(self, row: Dict[str, Any], update: Dict[str, Any]) -> None:
        for k, v in (update.get("$set") or {}).items():
            row[k] = copy.deepcopy(v)
        for k in (update.get("$unset") or {}):
            row.pop(k, None)
        for k, v in (update.get("$inc") or {}).items():
            row[k] = (row.get(k) or 0) + v
        for k, v in (update.get("$push") or {}).items():
            if isinstance(v, dict) and "$each" in v:   # $each, with an optional $slice, as Mongo applies them
                pushed = [*(row.get(k) or []), *copy.deepcopy(v["$each"])]
                cut = v.get("$slice")
                row[k] = pushed if cut is None else (pushed[cut:] if cut < 0 else pushed[:cut])
            else:
                row[k] = [*(row.get(k) or []), copy.deepcopy(v)]

    async def update_one(self, query, update, upsert=False, session=None):
        self.db.written.add(self.name)
        for row in self.rows:
            if _matches(row, query or {}):
                self._apply(row, update)
                return type("R", (), {"matched_count": 1, "modified_count": 1})()
        if upsert:
            row = {k: v for k, v in (query or {}).items() if not k.startswith("$") and not isinstance(v, dict)}
            self._apply(row, update)
            self.rows.append(row)
            return type("R", (), {"matched_count": 0, "modified_count": 0, "upserted_id": row.get("id")})()
        return type("R", (), {"matched_count": 0, "modified_count": 0})()

    async def update_many(self, query, update, session=None):
        self.db.written.add(self.name)
        n = 0
        for row in self.rows:
            if _matches(row, query or {}):
                self._apply(row, update)
                n += 1
        return type("R", (), {"matched_count": n, "modified_count": n})()

    async def delete_many(self, query):
        self.db.written.add(self.name)
        before = len(self.rows)
        self.rows = [r for r in self.rows if not _matches(r, query or {})]
        return type("R", (), {"deleted_count": before - len(self.rows)})()


class _Session:
    """As Motor's client session, for this in-memory store (FF-31-R012 PR 2: every send with a request id stores in a
    transaction): a write inside the transaction applies at once, and an abort puts every collection back as it was
    when the transaction started."""

    def __init__(self, db):
        self._db = db
        self._before = None
        self.delegate = self   # what core.provider_messaging ends the session through

    @property
    def in_transaction(self) -> bool:
        return self._before is not None

    def start_transaction(self, **_options) -> None:
        colls = object.__getattribute__(self._db, "_colls")
        self._before = {name: copy.deepcopy(coll.rows) for name, coll in colls.items()}

    async def commit_transaction(self) -> None:
        self._before = None

    async def abort_transaction(self) -> None:
        if self._before is None:
            return
        for name, coll in object.__getattribute__(self._db, "_colls").items():
            coll.rows[:] = self._before.get(name, [])
        self._before = None

    def end_session(self) -> None:
        self._before = None


class _Client:
    """One per store, as Motor's ``db.client`` is one client."""

    def __init__(self, db):
        self._db = db

    async def start_session(self, **_options) -> _Session:
        return _Session(self._db)


class _DB:
    """Collections are created lazily; every write records its collection
    name in ``written`` so a test can prove what community help touched."""

    def __init__(self):
        object.__setattr__(self, "_colls", {})
        object.__setattr__(self, "written", set())
        object.__setattr__(self, "client", _Client(self))

    def __getattr__(self, name):
        return self[name]

    def __getitem__(self, name):
        colls = object.__getattribute__(self, "_colls")
        if name not in colls:
            colls[name] = _Coll(name, self)
        return colls[name]

    def seed(self, name: str, rows: List[Dict[str, Any]]) -> None:
        self[name].rows.extend(copy.deepcopy(r) for r in rows)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _user(uid: str, role: str, **extra) -> Dict[str, Any]:
    row = {"id": uid, "role": role, "barn_id": BARN, "email": f"{uid}@example.test",
           "full_name": uid.replace("-", " ").title()}
    row.update(extra)
    return row


ADMIN = _user("admin-1", "admin")
MANAGER = _user("manager-1", "barn_manager")
TRAINER = _user("trainer-1", "trainer")
TRAINER_2 = _user("trainer-2", "trainer")
GROOM = _user("groom-1", "groom")
RIDER = _user("rider-1", "rider")
OWNER = _user("owner-1", "horse_owner")
PARENT = _user("parent-1", "parent")


def _task(tid: str, category: str, horse_ids: List[str], *, status: str = "scheduled",
          payload: Optional[Dict[str, Any]] = None, hours_ago: float = 2, **extra) -> Dict[str, Any]:
    sched = NOW - timedelta(hours=hours_ago)
    row = {
        "id": tid, "tenant_id": "default", "barn_id": BARN, "template_id": None,
        "category": category, "title": f"{category} {tid}", "linked_horse_ids": list(horse_ids),
        "linked_location_id": None, "assignee_user_id": None, "assignee_role": None,
        "scheduled_at": ch.iso(sched), "window_start": ch.iso(sched - timedelta(minutes=30)),
        "window_end": ch.iso(sched + timedelta(hours=2)), "priority": "standard", "status": status,
        "payload": dict(payload or {}), "notes": None, "client_completion_id": None,
        "created_at": ch.iso(sched), "updated_at": ch.iso(sched),
    }
    row.update(extra)
    return row


def _seeded_db() -> _DB:
    db = _DB()
    db.seed("users", [ADMIN, MANAGER, TRAINER, TRAINER_2, GROOM, RIDER, OWNER, PARENT,
                      _user("admin-other", "admin", barn_id="barn-2")])
    db.seed("barns", [{"id": BARN, "status": "active"}, {"id": "barn-2", "status": "active"}])
    db.seed("horses", [
        # Comet: ridden by rider-1, assigned to trainer-1.
        {"id": "horse-1", "barn_id": BARN, "name": "Comet", "rider_id": "rider-1", "trainer_id": "trainer-1"},
        # Bella: owned by owner-1, no trainer.
        {"id": "horse-2", "barn_id": BARN, "name": "Bella", "owner_id": "owner-1"},
        # Duke: nobody in this test's cast is connected to Duke; trainer-2's roster.
        {"id": "horse-3", "barn_id": BARN, "name": "Duke", "trainer_user_id": "trainer-2"},
    ])
    db.seed("tasks", [
        _task("task-feed", "feed", ["horse-1"]),
        _task("task-water", "custom", ["horse-2"], payload={"routine_care_type": "water_refill"}),
        _task("task-turnout", "turnout_out", ["horse-3"]),
        _task("task-med", "medication", ["horse-1"]),
        _task("task-vet", "vet", ["horse-2"]),
        _task("task-done", "stall_clean", ["horse-1"], status="completed"),
        _task("task-custom-plain", "custom", ["horse-1"]),
    ])
    return db


def _client(user: Dict[str, Any], db: _DB) -> TestClient:
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _capture_audit(monkeypatch) -> List[Dict[str, Any]]:
    captured: List[Dict[str, Any]] = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


def _actions(captured: List[Dict[str, Any]]) -> List[str]:
    return [c["action"] for c in captured]


def _enable_facility(db: _DB, actor=ADMIN) -> None:
    assert _client(actor, db).put("/api/community-help/settings/facility", json={"enabled": True}).status_code == 200


def _opt_in(db: _DB, member) -> Dict[str, Any]:
    r = _client(member, db).put("/api/community-help/membership", json={"opted_in": True})
    assert r.status_code == 200, r.text
    return r.json()


def _report(db: _DB, member, task_id: str, client_report_id: str = "report-000001", **body):
    payload = {"client_report_id": client_report_id, "outcome": "done", **body}
    return _client(member, db).post(f"/api/community-help/tasks/{task_id}/report", json=payload)


def _notified(db: _DB, user_id: str, event_type: Optional[str] = None) -> List[Dict[str, Any]]:
    rows = [n for n in db.notifications.rows if n["user_id"] == user_id]
    if event_type:
        rows = [n for n in rows if n["event_type"] == event_type]
    return rows


# ---------------------------------------------------------------------------
# Opt-in: facility-wide by admin/manager, per-roster by trainer, member on top
# ---------------------------------------------------------------------------

def test_nothing_is_visible_until_a_program_switch_and_the_member_opt_in_are_both_on(monkeypatch):
    """Required: an opt-in mode. Off → nothing; program on but member not
    opted in → nothing; both on → the board."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    rider = _client(RIDER, db)

    off = rider.get("/api/community-help/board").json()
    assert off["scope"]["mode"] == "off" and off["tasks"] == []
    assert _report(db, RIDER, "task-feed").status_code == 403

    _enable_facility(db)
    not_in = rider.get("/api/community-help/board").json()
    assert not_in["scope"]["mode"] == "not_opted_in" and not_in["tasks"] == []
    assert _report(db, RIDER, "task-feed").status_code == 403

    scope = _opt_in(db, RIDER)["scope"]
    assert scope["mode"] == "facility" and scope["horse_ids"] is None
    board = rider.get("/api/community-help/board").json()
    assert board["scope"]["mode"] == "facility"
    assert {t["id"] for t in board["tasks"]} == {"task-feed", "task-water", "task-turnout"}
    assert board["horses"] == {"horse-1": "Comet", "horse-2": "Bella", "horse-3": "Duke"}

    # Opting back out closes the board again.
    assert rider.put("/api/community-help/membership", json={"opted_in": False}).status_code == 200
    assert rider.get("/api/community-help/board").json()["tasks"] == []


def test_barn_admin_or_manager_enables_facility_wide_and_nobody_else_can(monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    for who in (TRAINER, RIDER, GROOM):
        r = _client(who, db).put("/api/community-help/settings/facility", json={"enabled": True})
        assert r.status_code == 403, (who["role"], r.text)
    assert db[ch.SETTINGS_COLLECTION].rows == []

    r = _client(MANAGER, db).put("/api/community-help/settings/facility", json={"enabled": True})
    assert r.status_code == 200 and r.json()["facility"]["enabled"] is True
    row = db[ch.SETTINGS_COLLECTION].rows[0]
    assert row["scope"] == "facility" and row["enabled"] is True and row["updated_by_user_id"] == "manager-1"
    assert row["history"][-1] == {"enabled": True, "at": row["updated_at"], "by_user_id": "manager-1",
                                  "by_role": "barn_manager"}
    assert "community_help.settings.facility_changed" in _actions(captured)

    # Re-sending the same value is a no-op: no history entry, no audit entry.
    before = len(captured)
    _client(ADMIN, db).put("/api/community-help/settings/facility", json={"enabled": True})
    assert len(db[ch.SETTINGS_COLLECTION].rows[0]["history"]) == 1 and len(captured) == before

    settings = _client(RIDER, db).get("/api/community-help/settings").json()
    assert settings["facility"]["enabled"] is True and settings["can_manage_facility"] is False
    assert settings["policy"]["creates_health_or_incident_records"] is False
    assert settings["policy"]["excluded_task_categories"] == ["farrier", "medication", "rehab", "vet"]


def test_trainer_enables_for_own_roster_only_and_members_outside_it_stay_off(monkeypatch):
    """Required: a trainer can independently enable it for their own roster.
    trainer-1's roster is Comet (assigned) plus Bella (on a lesson); rider-1
    rides Comet, so rider-1 sees roster tasks only; parent-1 has no roster
    horse, so community help stays off for them."""
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    db.seed("lessons", [{"id": "lesson-1", "barn_id": BARN, "trainer_id": "trainer-1",
                         "horse_id": "horse-2", "rider_id": "rider-1"}])

    assert _client(ADMIN, db).put("/api/community-help/settings/trainer", json={"enabled": True}).status_code == 403
    r = _client(TRAINER, db).put("/api/community-help/settings/trainer", json={"enabled": True})
    assert r.status_code == 200 and r.json()["my_trainer_program"]["enabled"] is True
    assert "community_help.settings.trainer_changed" in _actions(captured)

    scope = _opt_in(db, RIDER)["scope"]
    assert scope["mode"] == "trainer" and scope["horse_ids"] == ["horse-1", "horse-2"]
    board = _client(RIDER, db).get("/api/community-help/board").json()
    assert {t["id"] for t in board["tasks"]} == {"task-feed", "task-water"}  # Duke's turnout is not on the roster
    assert {h["id"] for h in board["alertable_horses"]} == {"horse-1", "horse-2"}
    # A roster task on Duke is not even findable from this scope.
    assert _report(db, RIDER, "task-turnout").status_code == 404

    _opt_in(db, PARENT)
    assert _client(PARENT, db).get("/api/community-help/board").json()["scope"]["mode"] == "off"

    settings = _client(OWNER, db).get("/api/community-help/settings").json()
    assert settings["trainer_programs"] == [{"trainer_user_id": "trainer-1", "trainer_name": "Trainer 1",
                                            "enabled": True, "updated_at": settings["trainer_programs"][0]["updated_at"]}]
    # Owner-1 owns Bella, which is on trainer-1's lesson: covered.
    assert _opt_in(db, OWNER)["scope"]["mode"] == "trainer"

    # Trainer switches off: the whole roster goes dark, member opt-in untouched.
    _client(TRAINER, db).put("/api/community-help/settings/trainer", json={"enabled": False})
    assert _client(RIDER, db).get("/api/community-help/board").json()["scope"]["mode"] == "off"
    assert db[ch.MEMBERS_COLLECTION].find_one is not None
    assert [m["opted_in"] for m in db[ch.MEMBERS_COLLECTION].rows if m["user_id"] == "rider-1"] == [True]


def test_only_rider_owner_and_guardian_accounts_can_opt_in(monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    for who in (GROOM, TRAINER, ADMIN):
        r = _client(who, db).put("/api/community-help/membership", json={"opted_in": True})
        assert r.status_code == 403, who["role"]
        assert _client(who, db).get("/api/community-help/board").json()["scope"]["mode"] == "not_eligible"
    assert db[ch.MEMBERS_COLLECTION].rows == []
    for who in (RIDER, OWNER, PARENT):
        assert _opt_in(db, who)["membership"]["opted_in"] is True
    assert _actions(captured).count("community_help.member.opted_in") == 3
    assert _actions(captured).count("community_help.denied") == 3


# ---------------------------------------------------------------------------
# Routine husbandry only
# ---------------------------------------------------------------------------

def test_only_routine_husbandry_is_community_eligible():
    """Required: water refills, mucking, turnout placement/return, blanketing,
    morning/evening feed, hay-net refills. Medication, health, and incident
    work stays out entirely."""
    eligible = ch.is_community_help_eligible
    for category in ("feed", "turnout_out", "turnout_in", "stall_clean"):
        assert eligible({"category": category}), category
    for routine in ("water_refill", "hay_net_refill", "blanketing", "mucking", "turnout_placement", "turnout_return"):
        assert eligible({"category": "custom", "payload": {"routine_care_type": routine}}), routine
    assert not eligible({"category": "custom"})
    assert not eligible({"category": "custom", "payload": {"routine_care_type": "wound_care"}})
    for category in ("medication", "vet", "farrier", "rehab"):
        assert not eligible({"category": category}), category
        # A routine payload never launders an excluded category in.
        assert not eligible({"category": category, "payload": {"routine_care_type": "water_refill"}}), category
    assert not eligible({"category": "feed", "community_help_excluded": True})
    assert not eligible({})
    assert ch.ROUTINE_TASK_CATEGORIES.isdisjoint(ch.EXCLUDED_TASK_CATEGORIES)


def test_board_never_lists_medication_health_or_closed_tasks(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, OWNER)
    board = _client(OWNER, db).get("/api/community-help/board").json()
    ids = {t["id"] for t in board["tasks"]}
    assert "task-med" not in ids and "task-vet" not in ids
    assert "task-done" not in ids and "task-custom-plain" not in ids
    assert ids == {"task-feed", "task-water", "task-turnout"}
    assert all(t["community_review_state"] is None for t in board["tasks"])


def test_member_cannot_report_a_medication_task_even_facility_wide(monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    for task_id in ("task-med", "task-vet"):
        r = _report(db, RIDER, task_id, client_report_id=f"report-{task_id}")
        assert r.status_code == 403, r.text
        assert "not routine husbandry" in r.json()["detail"]
    assert db[ch.REPORTS_COLLECTION].rows == []
    assert next(t for t in db.tasks.rows if t["id"] == "task-med").get("community_review_state") is None
    denials = [c for c in captured if c["action"] == "community_help.denied"]
    assert {d["metadata"]["category"] for d in denials} == {"medication", "vet"}


# ---------------------------------------------------------------------------
# Reports: pending community review, staff approval writes the record
# ---------------------------------------------------------------------------

def test_report_lands_as_pending_community_review_and_touches_no_official_record(monkeypatch):
    """Required: every reported action creates a "pending community review"
    state distinct from a staff completion, and does not touch the horse's
    official record until staff approve it."""
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    db.written.clear()

    r = _report(db, RIDER, "task-feed", notes="Fed 2 flakes")
    assert r.status_code == 200, r.text
    report = r.json()["report"]
    assert report["status"] == ch.REPORT_PENDING == "pending_community_review"
    assert report["reported_by_user_id"] == "rider-1" and report["outcome"] == "done"
    assert report["notes"] == "Fed 2 flakes" and report["completion_id"] is None

    task = next(t for t in db.tasks.rows if t["id"] == "task-feed")
    assert task["status"] == "scheduled"  # NOT completed
    assert task["community_review_state"] == "pending" and task["community_report_id"] == report["id"]
    assert db.task_completions.rows == [] and db.task_events.rows == [] and db.task_evidence.rows == []
    # The task's review slot (FF-23-R003) is bookkeeping, not an official record.
    assert db.written == {ch.REPORTS_COLLECTION, ch.SLOTS_COLLECTION, "tasks", "notifications"}
    assert db.written.isdisjoint(FORBIDDEN_COLLECTIONS)

    # Reviewers notified: admins, barn managers, and Comet's assigned trainer. Not the groom, not the member.
    notified = {n["user_id"] for n in db.notifications.rows if n["event_type"] == "community_help.report_submitted"}
    assert notified == {"admin-1", "manager-1", "trainer-1"}
    assert _actions(captured) == ["community_help.settings.facility_changed", "community_help.member.opted_in",
                                  "community_help.report.submitted"]
    assert captured[-1]["metadata"]["reviewers_notified"] == 3

    board = _client(RIDER, db).get("/api/community-help/board").json()
    pending = next(t for t in board["tasks"] if t["id"] == "task-feed")
    assert pending["community_review_state"] == "pending"
    assert board["my_reports"][0]["id"] == report["id"]


def test_report_is_idempotent_and_a_second_pending_report_on_the_same_task_is_refused(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    _opt_in(db, OWNER)
    first = _report(db, RIDER, "task-feed", client_report_id="report-abcdef").json()
    again = _report(db, RIDER, "task-feed", client_report_id="report-abcdef").json()
    assert again["deduped"] is True and again["report"]["id"] == first["report"]["id"]
    other = _report(db, OWNER, "task-feed", client_report_id="report-zzzzzz")
    assert other.status_code == 409
    assert other.json()["detail"]["code"] == "community_review_pending"
    assert len(db[ch.REPORTS_COLLECTION].rows) == 1
    # A closed task cannot be reported at all.
    assert _report(db, RIDER, "task-done", client_report_id="report-closed1").status_code == 409


def test_approval_by_staff_writes_the_official_completion_as_the_reviewer(monkeypatch):
    """Required: the report counts only once a trainer / barn manager / barn
    admin approves it. The approval runs the ordinary task-engine completion
    as the reviewer, so the official record is theirs, with the member's
    report carried inside it."""
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    report = _report(db, RIDER, "task-feed", notes="Fed 2 flakes").json()["report"]

    queue = _client(TRAINER, db).get("/api/community-help/review-queue").json()
    assert queue["counts"] == {"pending_reports": 1, "open_alerts": 0, "escalated_alerts": 0}
    assert queue["reports"][0]["id"] == report["id"] and queue["horses"] == {"horse-1": "Comet"}

    r = _client(TRAINER, db).post(f"/api/community-help/reports/{report['id']}/approve", json={"note": "Looks right"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["report"]["status"] == "approved" and body["report"]["reviewed_by_user_id"] == "trainer-1"
    assert body["task"]["status"] == "completed"

    assert len(db.task_completions.rows) == 1
    completion = db.task_completions.rows[0]
    assert completion["completed_by_user_id"] == "trainer-1"
    assert completion["client_completion_id"] == f"community-help:{report['id']}"
    assert completion["completed_at"] == report["reported_at"]
    assert completion["payload_actual"]["community_help"] == {
        "report_id": report["id"], "reported_by_user_id": "rider-1", "reported_by_name": "Rider 1",
        "reported_at": report["reported_at"], "approved_by_user_id": "trainer-1",
    }
    assert "reported by Rider 1 (rider)" in completion["notes"] and "Member note: Fed 2 flakes" in completion["notes"]
    assert "Reviewer note: Looks right" in completion["notes"]
    assert body["report"]["completion_id"] == completion["id"]

    task = next(t for t in db.tasks.rows if t["id"] == "task-feed")
    assert task["status"] == "completed" and task["community_review_state"] == "approved"
    events = [e for e in db.task_events.rows if e["event_type"] == "task.completed"]
    assert len(events) == 1 and events[0]["actor_user_id"] == "trainer-1"
    assert events[0]["payload_snapshot"]["completion_id"] == completion["id"]

    assert _notified(db, "rider-1", "community_help.report_approved")
    assert _actions(captured)[-1] == "community_help.report.approved"
    assert captured[-1]["metadata"]["completion_id"] == completion["id"]
    assert db.written.isdisjoint(FORBIDDEN_COLLECTIONS)

    # Approving twice is refused; the queue is empty; the decision is in history.
    assert _client(ADMIN, db).post(f"/api/community-help/reports/{report['id']}/approve").status_code == 409
    queue = _client(ADMIN, db).get("/api/community-help/review-queue").json()
    assert queue["reports"] == [] and queue["recent_decisions"][0]["status"] == "approved"


def test_rejection_returns_the_task_to_the_board_with_no_completion(monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, OWNER)
    report = _report(db, OWNER, "task-water").json()["report"]

    r = _client(MANAGER, db).post(f"/api/community-help/reports/{report['id']}/reject",
                                  json={"note": "Trough was still empty"})
    assert r.status_code == 200, r.text
    assert r.json()["report"]["status"] == "rejected" and r.json()["report"]["review_note"] == "Trough was still empty"

    task = next(t for t in db.tasks.rows if t["id"] == "task-water")
    assert task["status"] == "scheduled"
    assert "community_review_state" not in task and "community_report_id" not in task
    assert db.task_completions.rows == [] and db.task_events.rows == []
    note = _notified(db, "owner-1", "community_help.report_rejected")[0]
    assert "Trough was still empty" in note["summary"]
    assert _actions(captured)[-1] == "community_help.report.rejected"

    # Back on the board, and a fresh report is accepted.
    board = _client(OWNER, db).get("/api/community-help/board").json()
    assert next(t for t in board["tasks"] if t["id"] == "task-water")["community_review_state"] is None
    assert _report(db, OWNER, "task-water", client_report_id="report-second").status_code == 200


def test_only_a_trainer_barn_manager_or_barn_admin_can_review(monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    report = _report(db, RIDER, "task-feed").json()["report"]
    for who in (RIDER, OWNER, PARENT, GROOM):
        c = _client(who, db)
        assert c.get("/api/community-help/review-queue").status_code == 403, who["role"]
        assert c.post(f"/api/community-help/reports/{report['id']}/approve").status_code == 403, who["role"]
        assert c.post(f"/api/community-help/reports/{report['id']}/reject").status_code == 403, who["role"]
    assert db.task_completions.rows == []
    assert next(r for r in db[ch.REPORTS_COLLECTION].rows)["status"] == ch.REPORT_PENDING
    for who in (TRAINER, MANAGER, ADMIN):
        assert _client(who, db).get("/api/community-help/review-queue").status_code == 200
    assert _actions(captured).count("community_help.denied") == 12


def test_staff_completing_the_task_first_closes_the_members_report_as_superseded(monkeypatch):
    """FD-2026-10-09-52 (F-35-10, option A): a groom completes the task
    between the member's report and the review. The staff completion stands,
    the report closes as superseded with no credit, the member is told, no
    reviewer action is needed, and a later approve attempt is refused."""
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    report = _report(db, RIDER, "task-feed").json()["report"]
    assert db.tasks.rows[0]["community_review_state"] == "pending"

    staff = asyncio.run(TaskEngine(db).complete_task(
        "task-feed", CompleteBody(client_completion_id="groom-completion-1"), GROOM,
    ))
    canonical_id = staff["completion"]["id"]

    stored = next(x for x in db[ch.REPORTS_COLLECTION].rows if x["id"] == report["id"])
    assert stored["status"] == "superseded_by_staff"
    assert stored["superseded_by_user_id"] == "groom-1" and stored["completion_id"] == canonical_id
    assert stored["reviewed_by_user_id"] is None
    assert "community_review_state" not in db.tasks.rows[0]
    inbox = _notified(db, "rider-1", "community_help.report_superseded")
    assert len(inbox) == 1 and "recorded this as done" in inbox[0]["summary"]
    assert "community_help.report.superseded" in _actions(captured)
    live = [c for c in db.task_completions.rows if not c.get("voided")]
    assert [c["id"] for c in live] == [canonical_id]

    # Nothing left to review, and an approve attempt is refused as not pending.
    queue = _client(ADMIN, db).get("/api/community-help/review-queue").json()
    assert queue["reports"] == []
    r = _client(ADMIN, db).post(f"/api/community-help/reports/{report['id']}/approve")
    assert r.status_code == 409


def test_approving_a_report_never_supersedes_itself(monkeypatch):
    """The approval path completes through the engine under a community-help
    completion id; that completion is the report, not a staff completion."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    report = _report(db, RIDER, "task-feed").json()["report"]
    r = _client(ADMIN, db).post(f"/api/community-help/reports/{report['id']}/approve")
    assert r.status_code == 200, r.text
    stored = next(x for x in db[ch.REPORTS_COLLECTION].rows if x["id"] == report["id"])
    assert stored["status"] == "approved" and stored.get("superseded_at") is None
    assert _notified(db, "rider-1", "community_help.report_superseded") == []


def test_a_report_left_pending_on_a_task_staff_completed_earlier_closes_on_the_next_queue_read(monkeypatch):
    """Production's case (7 Oct): the manager completed the feed task from
    Today while the owner's report sat pending, before this rule existed.
    The next read of the queue or board applies the rule."""
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    report = _report(db, RIDER, "task-feed").json()["report"]
    # A completion that happened without the hook (as before the rule shipped).
    db.tasks.rows[0]["status"] = "completed"
    db.task_completions.rows.append({"id": "comp-old", "task_id": "task-feed", "completed_by_user_id": "manager-1",
                                     "completed_at": "2026-10-08T05:12:43Z", "client_completion_id": "today-swipe-1",
                                     "voided": False})

    queue = _client(ADMIN, db).get("/api/community-help/review-queue").json()

    assert queue["reports"] == []
    stored = next(x for x in db[ch.REPORTS_COLLECTION].rows if x["id"] == report["id"])
    assert stored["status"] == "superseded_by_staff" and stored["superseded_by_user_id"] == "manager-1"
    assert stored["completion_id"] == "comp-old"
    assert len(_notified(db, "rider-1", "community_help.report_superseded")) == 1
    assert _actions(captured).count("community_help.report.superseded") == 1
    # A second read changes nothing more.
    _client(ADMIN, db).get("/api/community-help/review-queue")
    assert _actions(captured).count("community_help.report.superseded") == 1


# ---------------------------------------------------------------------------
# Alerts: trainer or barn admin/manager queue, acknowledgement, 24h escalation
# ---------------------------------------------------------------------------

def test_alert_goes_to_the_assigned_trainer_queue_and_writes_no_health_or_incident_record(monkeypatch):
    """Required: alerts go to the assigned trainer's notification queue and
    review queue, and community help must not create medication, health,
    or incident records."""
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    db.written.clear()

    r = _client(RIDER, db).post("/api/community-help/alerts", json={
        "horse_id": "horse-1", "kind": "injury", "message": "Comet has a cut on the left hind, not weight-bearing well",
    })
    assert r.status_code == 200, r.text
    alert = r.json()["alert"]
    assert alert["status"] == "open" and alert["route"] == "trainer" and alert["recipient_user_ids"] == ["trainer-1"]
    assert alert["horse_name"] == "Comet" and alert["escalated_at"] is None

    assert db.written == {ch.ALERTS_COLLECTION, "notifications"}
    assert db.written.isdisjoint(FORBIDDEN_COLLECTIONS)
    for coll in FORBIDDEN_COLLECTIONS:
        assert db[coll].rows == [], coll
    assert db.task_completions.rows == [] and db.tasks.rows[0]["status"] == "scheduled"

    trainer_inbox = _notified(db, "trainer-1", "community_help.alert")
    assert len(trainer_inbox) == 1 and "acknowledge within 24h" in trainer_inbox[0]["summary"]
    assert trainer_inbox[0]["subject_horse_ids"] == ["horse-1"]
    assert _notified(db, "admin-1") == [] and _notified(db, "manager-1") == []

    queue = _client(TRAINER, db).get("/api/community-help/review-queue").json()
    assert queue["counts"]["open_alerts"] == 1 and queue["alerts"][0]["id"] == alert["id"]
    assert _actions(captured)[-1] == "community_help.alert.created"
    assert captured[-1]["metadata"] == {"horse_id": "horse-1", "kind": "injury", "route": "trainer", "recipients": 1}


def test_alert_without_an_assigned_trainer_goes_to_the_barn_admin_and_manager(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, OWNER)
    r = _client(OWNER, db).post("/api/community-help/alerts", json={
        "horse_id": "horse-2", "kind": "work_order", "message": "Bella's stall door latch is broken",
    })
    assert r.status_code == 200, r.text
    alert = r.json()["alert"]
    assert alert["route"] == "barn_admin" and sorted(alert["recipient_user_ids"]) == ["admin-1", "manager-1"]
    assert {n["user_id"] for n in db.notifications.rows} == {"admin-1", "manager-1"}

    # A stale trainer id on the horse (no such trainer in the barn) routes to admins too.
    db.horses.rows.append({"id": "horse-9", "barn_id": BARN, "name": "Ghost", "trainer_id": "trainer-gone"})
    r = _client(OWNER, db).post("/api/community-help/alerts", json={
        "horse_id": "horse-9", "kind": "issue", "message": "Ghost is pacing the fence line",
    })
    assert r.status_code == 200 and r.json()["alert"]["route"] == "barn_admin"


def test_alert_requires_acknowledgement_by_a_recipient(monkeypatch):
    """Required: alerts require acknowledgement."""
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    alert = _client(RIDER, db).post("/api/community-help/alerts", json={
        "horse_id": "horse-1", "kind": "issue", "message": "Comet's water bucket is cracked and leaking",
    }).json()["alert"]

    # The member, and a trainer it was not sent to, cannot acknowledge.
    assert _client(RIDER, db).post(f"/api/community-help/alerts/{alert['id']}/acknowledge").status_code == 403
    assert _client(TRAINER_2, db).post(f"/api/community-help/alerts/{alert['id']}/acknowledge").status_code == 403
    r = _client(TRAINER, db).post(f"/api/community-help/alerts/{alert['id']}/acknowledge")
    assert r.status_code == 200, r.text
    acked = r.json()["alert"]
    assert acked["status"] == "acknowledged" and acked["acknowledged_by_user_id"] == "trainer-1"
    assert _notified(db, "rider-1", "community_help.alert_acknowledged")
    assert _actions(captured)[-1] == "community_help.alert.acknowledged"
    assert captured[-1]["metadata"]["was_escalated"] is False
    assert _client(TRAINER, db).post(f"/api/community-help/alerts/{alert['id']}/acknowledge").status_code == 409

    # Barn admin/manager can always acknowledge, even when routed to a trainer.
    second = _client(RIDER, db).post("/api/community-help/alerts", json={
        "horse_id": "horse-1", "kind": "work_order", "message": "Comet's blanket strap is torn",
    }).json()["alert"]
    assert _client(MANAGER, db).post(f"/api/community-help/alerts/{second['id']}/acknowledge").status_code == 200
    queue = _client(ADMIN, db).get("/api/community-help/review-queue").json()
    assert queue["counts"]["open_alerts"] == 0
    assert [a["status"] for a in queue["alerts"]] == ["acknowledged", "acknowledged"]


def _editor_command(db: _DB, person, name: str, action: str, data: Dict[str, Any], request_id: str, subject: str = BARN):
    """A button on the page: the registered editor command, not the plain route behind it. The version is read now, as
    it is when the rows on screen are older than it."""
    from core.recovery_care_editors import SOURCE_VERSION
    client, editor = _client(person, db), f"care_editor_{name}"
    source = client.get(f"/api/community-help/editor-sources/{editor}", params={"subject_id": subject})
    assert source.status_code == 200, source.text
    return client.post(f"/api/community-help/editor-commands/{editor}/{action}", json={
        "request_id": request_id, "base_version": source.json()["source_version"], "data": data,
        "context": {"subject_id": subject, "record_id": None, "source_version": SOURCE_VERSION}})


def _review_command(db: _DB, reviewer, action: str, data: Dict[str, Any], request_id: str):
    return _editor_command(db, reviewer, "community_review", action, data, request_id)


def _refused(answer):
    return answer.status_code, answer.json()["detail"]["message"]


def _receipts(db: _DB):
    return [(r["request_id"], r["state"]) for r in db["registered_editor_command_receipts"].rows]


def test_acknowledging_an_alert_sent_to_someone_else_is_refused_before_anything_is_held(monkeypatch):
    # Every trainer sees the alert. A refusal after the receipt is claimed would leave the action unconfirmed, and the
    # whole review queue off for that trainer.
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    alert = _alert(db, RIDER, "horse-1").json()["alert"]
    assert alert["recipient_user_ids"] == ["trainer-1"]
    assert alert["id"] in {a["id"] for a in _client(TRAINER_2, db).get("/api/community-help/review-queue").json()["alerts"]}
    refused = _review_command(db, TRAINER_2, "acknowledge", {"record_id": alert["id"]}, "not-mine-000001")
    assert (refused.status_code, refused.json()["detail"]) == (
        403, {"code": "editor_command_rejected", "message": "This alert was not sent to you"})
    assert _receipts(db) == []
    denied = captured[-1]
    assert (denied["action"], denied["outcome"], denied["status_code"], denied["resource_id"], denied["user"]["id"]) == (
        "community_help.denied", "denied", 403, "alert.acknowledge", "trainer-2")
    assert denied["metadata"]["alert_id"] == alert["id"]
    assert db[ch.ALERTS_COLLECTION].rows[0]["status"] == ch.ALERT_OPEN
    # The one it was sent to, someone it escalated to, and a barn manager it was never sent to.
    assert _review_command(db, TRAINER, "acknowledge", {"record_id": alert["id"]}, "mine-000000001").json()["state"] == "completed"
    second, third = (_alert(db, RIDER, "horse-1").json()["alert"] for _ in range(2))
    next(a for a in db[ch.ALERTS_COLLECTION].rows if a["id"] == second["id"])["escalation_recipient_user_ids"] = ["trainer-2"]
    assert _review_command(db, TRAINER_2, "acknowledge", {"record_id": second["id"]}, "escalated-0001").json()["state"] == "completed"
    assert _review_command(db, MANAGER, "acknowledge", {"record_id": third["id"]}, "manager-000001").json()["state"] == "completed"
    assert _receipts(db) == [("mine-000000001", "completed"), ("escalated-0001", "completed"), ("manager-000001", "completed")]


def test_unacknowledged_alert_escalates_to_the_barn_admin_and_manager_after_24_hours(monkeypatch):
    """Required: if unacknowledged after 24 hours, escalate to the barn
    admin/manager. Exactly once; never for an acknowledged alert."""
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    alert = _client(RIDER, db).post("/api/community-help/alerts", json={
        "horse_id": "horse-1", "kind": "injury", "message": "Comet is favouring the right fore",
    }).json()["alert"]
    acked = _client(RIDER, db).post("/api/community-help/alerts", json={
        "horse_id": "horse-1", "kind": "issue", "message": "Fly mask missing",
    }).json()["alert"]
    assert _client(TRAINER, db).post(f"/api/community-help/alerts/{acked['id']}/acknowledge").status_code == 200
    created = ch.parse_iso(alert["created_at"])
    db.notifications.rows.clear()

    early = asyncio.run(ch.run_community_help_escalation_tick(db, now=created + timedelta(hours=23, minutes=59)))
    assert early["stats"] == {"scanned": 0, "escalated": 0}
    assert db.notifications.rows == []

    due = asyncio.run(ch.run_community_help_escalation_tick(db, now=created + timedelta(hours=24)))
    assert due["stats"] == {"scanned": 1, "escalated": 1}
    assert due["escalated"] == [{"alert_id": alert["id"], "barn_id": BARN, "escalated_to": ["admin-1", "manager-1"]}]
    row = next(a for a in db[ch.ALERTS_COLLECTION].rows if a["id"] == alert["id"])
    assert row["status"] == "open" and row["escalated_at"] == ch.iso(created + timedelta(hours=24))
    assert row["escalation_recipient_user_ids"] == ["admin-1", "manager-1"]
    assert sorted(row["recipient_user_ids"]) == ["admin-1", "manager-1", "trainer-1"]
    escalated_to = {n["user_id"] for n in db.notifications.rows if n["event_type"] == "community_help.alert_escalated"}
    assert escalated_to == {"admin-1", "manager-1"}
    esc = [c for c in captured if c["action"] == "community_help.alert.escalated"]
    assert len(esc) == 1
    assert esc[0]["metadata"] == {"hours": 24, "route": "trainer", "escalated_to": ["admin-1", "manager-1"]}
    assert db.written.isdisjoint(FORBIDDEN_COLLECTIONS)

    # Idempotent: a later tick does not escalate the same alert again, and
    # the acknowledged one is never touched.
    later = asyncio.run(ch.run_community_help_escalation_tick(db, now=created + timedelta(days=3)))
    assert later["stats"] == {"scanned": 0, "escalated": 0}
    assert next(a for a in db[ch.ALERTS_COLLECTION].rows if a["id"] == acked["id"])["escalated_at"] is None

    queue = _client(ADMIN, db).get("/api/community-help/review-queue").json()
    assert queue["counts"]["escalated_alerts"] == 1
    r = _client(ADMIN, db).post(f"/api/community-help/alerts/{alert['id']}/acknowledge")
    assert r.status_code == 200 and captured[-1]["metadata"]["was_escalated"] is True


def test_manual_escalation_run_is_barn_scoped_and_needs_barn_manage(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    old = ch.iso(ch.now_utc() - timedelta(hours=30))
    for barn, aid in ((BARN, "alert-here"), ("barn-2", "alert-there")):
        db[ch.ALERTS_COLLECTION].rows.append({
            "id": aid, "barn_id": barn, "horse_id": "h", "horse_name": "H", "kind": "issue", "message": "m",
            "reported_by_user_id": "someone", "status": "open", "route": "trainer",
            "recipient_user_ids": ["trainer-1"], "created_at": old, "updated_at": old,
            "acknowledged_at": None, "escalated_at": None, "escalation_recipient_user_ids": [],
        })
    assert _client(TRAINER, db).post("/api/community-help/escalations/run").status_code == 403
    r = _client(ADMIN, db).post("/api/community-help/escalations/run")
    assert r.status_code == 200, r.text
    assert r.json()["stats"] == {"scanned": 1, "escalated": 1}
    assert r.json()["escalated"][0]["alert_id"] == "alert-here"
    assert next(a for a in db[ch.ALERTS_COLLECTION].rows if a["id"] == "alert-there")["escalated_at"] is None


def test_alert_kind_scope_and_opt_in_are_enforced(monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    # Trainer-roster scope: rider-1 covers Comet only.
    _client(TRAINER, db).put("/api/community-help/settings/trainer", json={"enabled": True})
    c = _client(RIDER, db)
    not_in = c.post("/api/community-help/alerts", json={"horse_id": "horse-1", "kind": "issue", "message": "hello"})
    assert not_in.status_code == 403
    _opt_in(db, RIDER)

    def alert(horse_id: str, kind: str) -> int:
        return c.post("/api/community-help/alerts", json={"horse_id": horse_id, "kind": kind, "message": "hello"}).status_code

    assert alert("horse-1", "colic") == 422
    assert alert("horse-3", "issue") == 404  # Duke is not on trainer-1's roster
    assert alert("horse-1", "issue") == 200
    assert len(db[ch.ALERTS_COLLECTION].rows) == 1
    assert "community_help.denied" in _actions(captured)


# ---------------------------------------------------------------------------
# Structural pins: no health/incident writes, staged automation, wiring, UI
# ---------------------------------------------------------------------------

def test_community_help_never_writes_medication_health_or_incident_collections():
    """Required: community help must not create medication, health, or
    incident records unless that expanded safety workflow is separately
    approved, implemented, and tested."""
    assert ch.WRITE_COLLECTIONS.isdisjoint(FORBIDDEN_COLLECTIONS)
    for path in (BACKEND / "core" / "community_help.py", BACKEND / "routes" / "community_help.py"):
        src = path.read_text(encoding="utf-8")
        for coll in FORBIDDEN_COLLECTIONS:
            assert not re.search(rf"db(\.|\[[\"']){coll}\b", src), (path.name, coll)
        # Only the task engine's own completion path may write a task record,
        # and only from the approval route.
        assert "insert_one" not in src or path.name == "community_help.py"
    route_src = (BACKEND / "routes" / "community_help.py").read_text(encoding="utf-8")
    assert route_src.count("engine.complete_task(") == 1
    assert route_src.index("async def approve_report") < route_src.index("engine.complete_task(")


def test_escalation_loop_is_staged_automation_behind_its_own_disable_flag(monkeypatch):
    monkeypatch.delenv("DISABLE_COMMUNITY_HELP_ESCALATION", raising=False)
    assert ch.escalation_automation_enabled() is True
    monkeypatch.setenv("DISABLE_COMMUNITY_HELP_ESCALATION", "true")
    assert ch.escalation_automation_enabled() is False
    db = _seeded_db()
    assert asyncio.run(ch.run_community_help_escalation_tick(db))["automation_enabled"] is False

    lifespan = (BACKEND / "core" / "lifespan.py").read_text(encoding="utf-8")
    block = lifespan[lifespan.index("DISABLE_COMMUNITY_HELP_ESCALATION"):]
    assert "run_community_help_escalation_tick(db)" in block
    assert "_community_help_escalation_loop" in block
    assert "COMMUNITY_HELP_ESCALATION_INTERVAL_SECONDS" in block
    render = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert re.search(r"DISABLE_COMMUNITY_HELP_ESCALATION\n\s+value: \"true\"", render)
    plan = (ROOT / "docs" / "V5_PRODUCTION_CUTOVER_PLAN.md").read_text(encoding="utf-8")
    assert "`DISABLE_COMMUNITY_HELP_ESCALATION`" in plan
    assert (ROOT / "backend" / ".env.example").read_text(encoding="utf-8").count("DISABLE_COMMUNITY_HELP_ESCALATION") == 1


def test_router_is_registered_behind_the_facility_gate():
    server = (BACKEND / "server.py").read_text(encoding="utf-8")
    assert "from routes.community_help import build_router as build_community_help_router" in server
    section = server[server.index("build_community_help_router("):]
    section = section[:section.index("))") + 2]
    assert "dependencies=PRODUCT_FACILITY_DEPS" in section


def test_frontend_has_the_community_help_surface_with_a_visible_pending_state():
    """The founder's G3 note: the pending state must read clearly as
    not-yet-official. Pins the page, its route, and its navigation entries."""
    page = (ROOT / "frontend" / "src" / "pages" / "CommunityHelp.jsx").read_text(encoding="utf-8")
    for needle in ("/community-help/board", "/community-help/settings", "/community-help/review-queue",
                   "/community-help/alerts", "/report", "/approve", "/reject", "/acknowledge",
                   "Pending staff review", "not on the official record", "community-help-pending"):
        assert needle in page, needle
    app = (ROOT / "frontend" / "src" / "App.js").read_text(encoding="utf-8")
    assert 'path="/community-help"' in app and "CommunityHelp" in app
    nav = (ROOT / "frontend" / "src" / "lib" / "roleNavigation.js").read_text(encoding="utf-8")
    assert nav.count('item("/community-help", "Community Help"') >= 6


# --- Facilities FF-23 truth fixes (25 Oct 2026) -------------------------------

def test_a_second_report_cannot_take_a_held_review_slot():
    db = _DB()
    ch_now = ch.now_utc()
    _run = asyncio.run
    db.community_help_reports.rows.append({"id": "rep-held", "barn_id": "barn-1", "status": ch.REPORT_PENDING})
    assert _run(ch.claim_report_slot(db, barn_id="barn-1", task_id="t1", report_id="rep-held", now=ch_now)) is None
    assert _run(ch.claim_report_slot(db, barn_id="barn-1", task_id="t1", report_id="rep-new", now=ch_now)) == "rep-held"
    # Once the holder is no longer pending, the slot is taken over.
    db.community_help_reports.rows[0]["status"] = ch.REPORT_REJECTED
    assert _run(ch.claim_report_slot(db, barn_id="barn-1", task_id="t1", report_id="rep-new", now=ch_now)) is None
    # A slot naming a report that was never written is "in progress" for a minute, then taken over.
    assert _run(ch.claim_report_slot(db, barn_id="barn-1", task_id="t2", report_id="rep-ghost", now=ch_now)) is None
    assert _run(ch.claim_report_slot(db, barn_id="barn-1", task_id="t2", report_id="rep-x", now=ch_now)) == "in_progress"
    later = ch_now + timedelta(minutes=2)
    assert _run(ch.claim_report_slot(db, barn_id="barn-1", task_id="t2", report_id="rep-x", now=later)) is None


def test_a_rejection_must_say_why(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, OWNER)
    report = _report(db, OWNER, "task-water").json()["report"]
    for body in (None, {"note": "  "}):
        r = _client(MANAGER, db).post(f"/api/community-help/reports/{report['id']}/reject", json=body)
        assert r.status_code == 422
    assert next(r for r in db[ch.REPORTS_COLLECTION].rows)["status"] == ch.REPORT_PENDING


def test_supersession_never_overwrites_a_report_decided_first(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    db[ch.REPORTS_COLLECTION].rows.append({"id": "rep-1", "barn_id": "barn-1", "task_id": "t1", "status": ch.REPORT_PENDING,
                                           "reported_by_user_id": "owner-1", "task_title": "Water"})
    original = db[ch.REPORTS_COLLECTION].update_one

    async def approved_first(query, update, upsert=False):
        db[ch.REPORTS_COLLECTION].rows[0]["status"] = ch.REPORT_APPROVED  # an approval landed between read and write
        return await original(query, update, upsert)
    db[ch.REPORTS_COLLECTION].update_one = approved_first
    closed = asyncio.run(ch.supersede_pending_reports(db, task={"id": "t1", "barn_id": "barn-1", "status": "completed"},
                                                      completion={"id": "c1"}, actor={"id": "staff-1", "full_name": "Sam"}))
    assert closed == [] and db[ch.REPORTS_COLLECTION].rows[0]["status"] == ch.REPORT_APPROVED
    assert db.notifications.rows == []


def test_a_skipped_task_is_not_described_as_done(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    db[ch.REPORTS_COLLECTION].rows.append({"id": "rep-2", "barn_id": "barn-1", "task_id": "t2", "status": ch.REPORT_PENDING,
                                           "reported_by_user_id": "owner-1", "task_title": "Water"})
    asyncio.run(ch.supersede_pending_reports(db, task={"id": "t2", "barn_id": "barn-1", "status": "skipped"},
                                             completion={"id": "c2"}, actor={"id": "staff-1", "full_name": "Sam"}))
    note = db.notifications.rows[0]
    assert "marked this skipped" in note["summary"] and "as done" not in note["summary"]


def test_an_appeal_waits_while_another_report_holds_the_task(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, OWNER)
    _opt_in(db, RIDER)
    first = _report(db, OWNER, "task-water").json()["report"]
    assert _client(MANAGER, db).post(f"/api/community-help/reports/{first['id']}/reject", json={"note": "Trough still empty"}).status_code == 200
    second = _report(db, RIDER, "task-water", client_report_id="report-rider")
    assert second.status_code == 200, second.text
    appeal = _client(OWNER, db).post(f"/api/community-help/reports/{first['id']}/appeal", json={"note": "I filled it at 7"})
    assert appeal.status_code == 409 and appeal.json()["detail"]["report_id"] == second.json()["report"]["id"]
    pending = [r for r in db[ch.REPORTS_COLLECTION].rows if r["status"] == ch.REPORT_PENDING]
    assert len(pending) == 1


def test_an_appeal_waits_for_a_pending_report_filed_before_slots_existed(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, OWNER)
    first = _report(db, OWNER, "task-water").json()["report"]
    assert _client(MANAGER, db).post(f"/api/community-help/reports/{first['id']}/reject", json={"note": "Still empty"}).status_code == 200
    db[ch.REPORTS_COLLECTION].rows.append({"id": "rep-legacy", "barn_id": first["barn_id"], "task_id": "task-water",
                                           "status": ch.REPORT_PENDING, "reported_by_user_id": "rider-1"})
    db[ch.SLOTS_COLLECTION].rows.clear()
    appeal = _client(OWNER, db).post(f"/api/community-help/reports/{first['id']}/appeal", json={"note": "I filled it"})
    assert appeal.status_code == 409 and appeal.json()["detail"]["report_id"] == "rep-legacy"


import pytest  # noqa: E402


@pytest.mark.parametrize("field,value", [("primary_owner_id", "co-1"), ("owner_user_id", "co-1"),
                                         ("secondary_owner_ids", ["co-1"]), ("owner_user_ids", ["co-1"])])
def test_a_co_owner_is_covered_by_a_horse_they_own_and_a_name_on_another_field_is_not(field, value):
    # Founder C91: any field naming an owner connects them to the horse's trainer program.
    db = _seeded_db()
    co, stranger = _user("co-1", "horse_owner"), _user("stranger-1", "horse_owner")
    db.seed("users", [co, stranger])
    db.seed("horses", [{"id": "horse-4", "barn_id": BARN, "name": "Ivy", "owner_id": "owner-1", field: value},
                       {"id": "horse-5", "barn_id": BARN, "name": "Ash", "owner_id": "owner-1", "trainer_id": "stranger-1"}])
    db.seed("lessons", [{"id": "lesson-4", "barn_id": BARN, "trainer_id": "trainer-1", "horse_id": "horse-4", "rider_id": "rider-9"},
                        {"id": "lesson-5", "barn_id": BARN, "trainer_id": "trainer-1", "horse_id": "horse-5", "rider_id": "rider-9"}])
    assert _client(TRAINER, db).put("/api/community-help/settings/trainer", json={"enabled": True}).status_code == 200
    assert _opt_in(db, co)["scope"]["mode"] == "trainer"
    assert _opt_in(db, stranger)["scope"]["mode"] == "off"    # named on a roster horse as its trainer, not as an owner


NOT_YOURS = "This one isn't yours to report. Ask your guardian or the barn."


def _alert(db: _DB, member, horse_id: str):
    return _client(member, db).post("/api/community-help/alerts", json={"horse_id": horse_id, "kind": "injury", "message": "She is lame"})


def test_a_minor_owner_reads_the_board_and_does_not_report_alone(monkeypatch):
    # Founder C103: a minor reads as an owner; reporting or raising isn't theirs to do alone.
    db = _seeded_db()
    teen = _user("co-1", "horse_owner", minor_status="minor_13_to_17")
    db.seed("users", [teen])
    db.seed("horses", [{"id": "horse-4", "barn_id": BARN, "name": "Ivy", "owner_id": "co-1"}])
    db.seed("tasks", [_task("task-ivy", "feed", ["horse-4"])])
    db.seed("lessons", [{"id": "lesson-4", "barn_id": BARN, "trainer_id": "trainer-1", "horse_id": "horse-4", "rider_id": "rider-9"}])
    assert _client(TRAINER, db).put("/api/community-help/settings/trainer", json={"enabled": True}).status_code == 200
    assert _opt_in(db, teen)["scope"]["mode"] == "trainer"
    board = _client(teen, db).get("/api/community-help/board").json()
    assert "task-ivy" in [t["id"] for t in board["tasks"]]                         # the read stands
    assert board["report_task_ids"] == [] and board["can_alert"] is False and board["alertable_horses"] == []
    denied = _capture_audit(monkeypatch)
    report, alert = _report(db, teen, "task-ivy"), _alert(db, teen, "horse-4")
    # The program is on for them, so the refusal says what is true: the same words as the screen's own check.
    assert (report.status_code, report.json()["detail"]) == (403, NOT_YOURS)
    assert (alert.status_code, alert.json()["detail"]) == (403, NOT_YOURS)
    assert [e["outcome"] for e in denied] == ["denied", "denied"]
    assert not db[ch.REPORTS_COLLECTION].rows and not db[ch.ALERTS_COLLECTION].rows


def test_a_minor_covered_to_report_on_one_horse_is_told_why_not_on_another_they_only_own(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    teen = _user("co-1", "rider", minor_status="minor_13_to_17")
    db.seed("users", [teen])
    db.seed("horses", [{"id": "horse-4", "barn_id": BARN, "name": "Ivy", "owner_id": "owner-1", "rider_id": "co-1"},
                       {"id": "horse-5", "barn_id": BARN, "name": "Ash", "owner_id": "co-1"},
                       {"id": "horse-6", "barn_id": BARN, "name": "Elm", "owner_id": "owner-1"}])
    db.seed("tasks", [_task("task-ivy", "feed", ["horse-4"]), _task("task-ash", "feed", ["horse-5"]), _task("task-elm", "feed", ["horse-6"])])
    db.seed("lessons", [{"id": f"lesson-{n}", "barn_id": BARN, "trainer_id": trainer, "horse_id": f"horse-{n}", "rider_id": "rider-9"}
                        for n, trainer in ((4, "trainer-1"), (5, "trainer-2"))])
    for trainer in (TRAINER, TRAINER_2):
        assert _client(trainer, db).put("/api/community-help/settings/trainer", json={"enabled": True}).status_code == 200
    _opt_in(db, teen)
    board = _client(teen, db).get("/api/community-help/board").json()
    shown = {t["id"] for t in board["tasks"]}
    assert {"task-ash", "task-ivy"} <= shown and "task-elm" not in shown
    assert "task-ivy" in board["report_task_ids"] and "task-ash" not in board["report_task_ids"]
    for refused in (_report(db, teen, "task-ash"), _alert(db, teen, "horse-5")):
        assert (refused.status_code, refused.json()["detail"]) == (403, NOT_YOURS)
    # What they cannot read at all stays unknown to them.
    assert (_report(db, teen, "task-elm").status_code, _report(db, teen, "no-such-task").status_code) == (404, 404)
    assert (_alert(db, teen, "horse-6").status_code, _alert(db, teen, "no-such-horse").status_code) == (404, 404)
    assert _report(db, teen, "task-ivy").status_code == 200 and _alert(db, teen, "horse-4").status_code == 200


def test_members_no_program_covers_or_who_have_not_opted_in_keep_their_own_refusals(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    for refused in (_report(db, OWNER, "task-water"), _alert(db, OWNER, "horse-1")):
        assert (refused.status_code, refused.json()["detail"]) == (403, "Community help is not enabled for you at this facility")
    _enable_facility(db)
    for refused in (_report(db, OWNER, "task-water"), _alert(db, OWNER, "horse-1")):
        assert (refused.status_code, refused.json()["detail"]) == (403, "Opt in to community help before reporting")


def test_the_board_names_the_tasks_where_the_waiting_report_is_the_members_own(monkeypatch):
    # The task's own fields say a report waits, not whose; an appealed report's task no longer names its report.
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, OWNER), _opt_in(db, RIDER)
    mine = _report(db, OWNER, "task-water").json()["report"]
    assert _report(db, RIDER, "task-feed").status_code == 200

    def own(member):
        return _client(member, db).get("/api/community-help/board").json()["my_pending_task_ids"]

    assert own(OWNER) == ["task-water"] and own(RIDER) == ["task-feed"]
    assert _client(MANAGER, db).post(f"/api/community-help/reports/{mine['id']}/reject", json={"note": "Still empty"}).status_code == 200
    assert own(OWNER) == []
    assert _client(OWNER, db).post(f"/api/community-help/reports/{mine['id']}/appeal", json={"note": "I filled it"}).status_code == 200
    assert own(OWNER) == ["task-water"]
    # Older than the history the board carries, and still theirs.
    db[ch.REPORTS_COLLECTION].rows += [{"id": f"rep-{n}", "barn_id": BARN, "task_id": f"past-{n}", "status": ch.REPORT_APPROVED,
        "reported_by_user_id": OWNER["id"], "created_at": f"2099-01-01T00:00:{n:02d}+00:00"} for n in range(55)]
    assert own(OWNER) == ["task-water"]


def test_a_minor_who_rides_the_horse_still_reports():
    db = _seeded_db()
    teen = _user("co-1", "rider", minor_status="minor_13_to_17")
    db.seed("users", [teen])
    db.seed("horses", [{"id": "horse-4", "barn_id": BARN, "name": "Ivy", "owner_id": "co-1", "rider_id": "co-1"}])
    db.seed("tasks", [_task("task-ivy", "feed", ["horse-4"])])
    db.seed("lessons", [{"id": "lesson-4", "barn_id": BARN, "trainer_id": "trainer-1", "horse_id": "horse-4", "rider_id": "rider-9"}])
    assert _client(TRAINER, db).put("/api/community-help/settings/trainer", json={"enabled": True}).status_code == 200
    assert _opt_in(db, teen)["scope"]["mode"] == "trainer"
    board = _client(teen, db).get("/api/community-help/board").json()
    assert "task-ivy" in board["report_task_ids"] and board["can_alert"] is True
    assert _report(db, teen, "task-ivy").status_code in (200, 201)


# ---------------------------------------------------------------------------
# The board's day is the barn's own day (issue #1749 item 4)
# ---------------------------------------------------------------------------

# The barn's clock at the pinned moment: a fixed winter day and wall time, read in the barn's zone. At 7 pm in US
# Central the UTC day turned over an hour ago; at 8 am in Auckland (thirteen hours ahead) it is still the evening
# before on the UTC clock. A barn with no zone is on core.barn_clock's default, US Eastern, where 7 pm is midnight UTC.
# Each entry: the zone stored on the barn, the zone its clock is read in, and the hour of the pinned moment.
BOARD_DAY = (2031, 1, 15)
BOARD_BARNS = {
    "us_central_at_7pm": ("America/Chicago", "America/Chicago", 19),
    "auckland_at_8am": ("Pacific/Auckland", "Pacific/Auckland", 8),
    "utc_at_7pm": ("UTC", "UTC", 19),
    "no_zone_at_7pm_on_the_default_zones_clock": (None, "America/New_York", 19),
}


def _board_at(monkeypatch, barn: str, slots: Dict[str, tuple]) -> List[str]:
    """The ids on the rider's board, read through GET /community-help/board at one pinned instant. Each task is
    eligible feed work on the rider's horse at (days after the barn's own day, hour, minute) on the barn's clock,
    stored as the engine stores a task's time. The clock the module reads is pinned for the whole test, and the
    facility switches are unset, so the board is the plain one whatever the process sets."""
    stored_zone, zone, hour = BOARD_BARNS[barn]
    # A UTC instant, as the module's own clock gives: a moment carrying the barn's zone would hide the UTC day.
    now = datetime(*BOARD_DAY, hour, tzinfo=ZoneInfo(zone)).astimezone(timezone.utc)
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)
    monkeypatch.setattr(ch, "now_utc", lambda: now)
    _capture_audit(monkeypatch)
    db = _seeded_db()
    for row in db.barns.rows:
        if row["id"] == BARN and stored_zone:
            row["timezone"] = stored_zone
    db.tasks.rows.clear()
    for tid, (days, at_hour, minute) in slots.items():
        when = datetime(*BOARD_DAY, at_hour, minute, tzinfo=ZoneInfo(zone)) + timedelta(days=days)
        stamp = ch.iso(when)
        db.seed("tasks", [{"id": tid, "tenant_id": "default", "barn_id": BARN, "category": "feed",
                           "title": f"feed {tid}", "linked_horse_ids": ["horse-1"], "scheduled_at": stamp,
                           "window_start": stamp, "window_end": stamp, "priority": "standard", "status": "scheduled",
                           "payload": {}, "created_at": stamp, "updated_at": stamp}])
    _enable_facility(db)
    assert _opt_in(db, RIDER)["scope"]["mode"] == "facility"
    board = _client(RIDER, db).get("/api/community-help/board")
    assert board.status_code == 200, board.text[:300]
    return sorted(task["id"] for task in board.json()["tasks"])


def test_at_7pm_in_us_central_the_board_has_tonights_task_and_not_tomorrow_mornings(monkeypatch):
    """The lead (issue #1749 item 4, 28 Nov 2026): "The community help board still takes the UTC day." and "the same
    fix (`barn_zone`, `local_day_bounds`), the 7 pm US Central case and a barn ahead of UTC, and the docstring made
    true." By the UTC day the board ran to 6 pm tomorrow on this barn's clock, so tomorrow's work was on it a day
    early."""
    assert _board_at(monkeypatch, "us_central_at_7pm", {
        "this-morning": (0, 7, 0), "tonight": (0, 21, 0), "tomorrow-morning": (1, 7, 0),
        "tomorrow-afternoon": (1, 16, 0)}) == ["this-morning", "tonight"]


def test_at_8am_in_a_barn_ahead_of_utc_the_board_has_this_afternoons_task(monkeypatch):
    """The lead (issue #1749 item 4, 28 Nov 2026): "the 7 pm US Central case and a barn ahead of UTC". In Auckland at
    8 am the UTC day ends at 1 pm on the barn's clock, so by the UTC day this afternoon's work was missing."""
    assert _board_at(monkeypatch, "auckland_at_8am", {
        "this-morning": (0, 9, 0), "this-afternoon": (0, 16, 0), "tomorrow-morning": (1, 7, 0)}) == [
            "this-afternoon", "this-morning"]


@pytest.mark.parametrize("barn", sorted(BOARD_BARNS))
def test_the_board_ends_where_the_barns_own_day_ends(monkeypatch, barn):
    """The last minute of the barn's day is on the board and the first minute of the next is not, for a barn behind
    UTC, one ahead, one on UTC (which reads the UTC day as before) and one with no zone (the default zone's day, as
    GET /tasks/today reads it)."""
    assert _board_at(monkeypatch, barn, {
        "the-days-last-minute": (0, 23, 59), "the-next-days-first-minute": (1, 0, 0)}) == ["the-days-last-minute"]


@pytest.mark.parametrize("barn", sorted(BOARD_BARNS))
def test_overdue_work_from_an_earlier_day_stays_on_the_board(monkeypatch, barn):
    """A pin: the carry-over does not change. Work still to do from yesterday and from last week is on the board
    beside today's, wherever the barn is."""
    assert _board_at(monkeypatch, barn, {
        "last-week": (-7, 17, 0), "yesterday-evening": (-1, 17, 0), "today": (0, 12, 0)}) == [
            "last-week", "today", "yesterday-evening"]


@pytest.mark.parametrize("action", ["approve", "reject", "recuse"])
def test_a_review_note_that_is_too_long_is_refused_before_anything_is_held(monkeypatch, action):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    report = _report(db, RIDER, "task-water").json()["report"]
    refused = _review_command(db, MANAGER, action, {"record_id": report["id"], "note": "n" * 2001}, "long-note-0001")
    assert (refused.status_code, refused.json()["detail"]["message"]) == (422, "Keep the note to 2000 characters or fewer.")
    assert _receipts(db) == [] and db[ch.REPORTS_COLLECTION].rows[0]["status"] == ch.REPORT_PENDING
    kept = _review_command(db, MANAGER, action, {"record_id": report["id"], "note": "n" * 2000}, "fits-000000001")
    assert kept.status_code == 200 and _receipts(db) == [("fits-000000001", "completed")]


GONE = "This turnout can no longer be recorded for its horse. Do not approve the report; say why it is not approved instead."


@pytest.mark.parametrize("task_id, task, horse, code, words", [
    ("task-out", {"status": "cancelled"}, {}, 409, "This turnout task is already closed. Do not approve the report; say why it is not approved instead."),
    ("task-out", {}, {"barn_id": "barn-2"}, 404, GONE),
    ("task-out", {}, {"status": "archived"}, 404, GONE),
    ("no-such-task", {}, {}, 404, "Task not found"),
], ids=["closed", "horse-left", "horse-archived", "no-task"])
def test_a_report_whose_task_cannot_be_recorded_is_refused_before_anything_is_held(monkeypatch, task_id, task, horse, code, words):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    db.seed("tasks", [{**_task("task-out", "turnout_out", ["horse-1"]), **task}])
    next(h for h in db.horses.rows if h["id"] == "horse-1").update(horse)
    db.seed(ch.REPORTS_COLLECTION, [{"id": "rep-1", "barn_id": BARN, "task_id": task_id, "status": ch.REPORT_PENDING, "outcome": "done",
                                     "reported_by_user_id": RIDER["id"], "linked_horse_ids": ["horse-1"], "created_at": "2099-01-01T00:00:00+00:00"}])
    refused = _review_command(db, MANAGER, "approve", {"record_id": "rep-1"}, "approve-000001")
    assert (refused.status_code, refused.json()["detail"]["message"]) == (code, words)
    assert _receipts(db) == []
    # The way on that the words name.
    assert _review_command(db, MANAGER, "reject", {"record_id": "rep-1", "note": "Not needed today"}, "reject-0000001").status_code == 200
    assert _receipts(db) == [("reject-0000001", "completed")]


def test_a_review_note_that_is_not_text_is_refused_before_anything_is_held(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    report = _report(db, RIDER, "task-water").json()["report"]
    refused = _review_command(db, MANAGER, "approve", {"record_id": report["id"], "note": 5}, "not-text-00001")
    assert (refused.status_code, refused.json()["detail"]["message"], _receipts(db)) == (422, "The note must be text.", [])


def test_a_turnout_approval_that_already_went_through_may_be_asked_for_again():
    # The route answers the same approval again with the same result; its task is closed because of it.
    from core.care_editor_commands import validate_registered
    db = _seeded_db()
    db.seed("tasks", [{**_task("task-out", "turnout_out", ["horse-1"]), "status": "completed"}])
    db.seed(ch.REPORTS_COLLECTION, [{"id": "rep-1", "barn_id": BARN, "task_id": "task-out", "status": ch.REPORT_APPROVED,
                                     "reviewed_by_user_id": MANAGER["id"], "linked_horse_ids": ["horse-1"]}])
    asyncio.run(validate_registered(db, "community_review", "approve", {"record_id": "rep-1"}, MANAGER, {}))
    for reviewer, note in ((ADMIN, None), (MANAGER, "Another note")):   # someone else's, or not the same approval
        with pytest.raises(Exception) as decided:
            asyncio.run(validate_registered(db, "community_review", "approve", {"record_id": "rep-1", "note": note}, reviewer, {}))
        assert decided.value.status_code == 409


DECIDED = "This report is no longer waiting for review. Refresh to see what was decided."


@pytest.mark.parametrize("action", ["approve", "reject", "recuse"])
def test_a_report_someone_else_has_decided_is_refused_before_anything_is_held(monkeypatch, action):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    report = _report(db, RIDER, "task-water").json()["report"]
    assert _client(ADMIN, db).post(f"/api/community-help/reports/{report['id']}/approve", json={}).status_code == 200
    assert _refused(_review_command(db, MANAGER, action, {"record_id": report["id"], "note": "Looks fine"}, "too-late-00001")) == (409, DECIDED)
    assert _receipts(db) == []


@pytest.mark.parametrize("action", ["approve", "reject"])
@pytest.mark.parametrize("barred, words", [
    ({"recused_reviewer_ids": [MANAGER["id"]]}, "You recused yourself from this report"),
    ({"appeal": {"previous_reviewer_user_id": MANAGER["id"]}}, "An appeal is reviewed by someone other than the first reviewer"),
], ids=["recused", "appealed"])
def test_a_reviewer_who_may_not_decide_a_report_is_refused_before_anything_is_held(monkeypatch, action, barred, words):
    # The buttons are hidden once the rows say so. Rows that could not be read again still offer them.
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    report = _report(db, RIDER, "task-water").json()["report"]
    next(r for r in db[ch.REPORTS_COLLECTION].rows if r["id"] == report["id"]).update(barred)
    press = {"record_id": report["id"], "note": "Looks fine"}
    assert _refused(_review_command(db, MANAGER, action, press, "not-mine-00001")) == (409, words)
    assert _receipts(db) == []
    assert _review_command(db, ADMIN, action, press, "theirs-0000001").json()["state"] == "completed"


def test_ones_own_report_is_left_to_the_route_which_records_the_denial(monkeypatch):
    # A member who is now a reviewer. The page never offers it, so nobody's queue is held by it.
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    report = _report(db, RIDER, "task-water").json()["report"]
    next(r for r in db[ch.REPORTS_COLLECTION].rows if r["id"] == report["id"])["reported_by_user_id"] = MANAGER["id"]
    assert _review_command(db, MANAGER, "approve", {"record_id": report["id"]}, "my-own-000001").status_code >= 400
    assert db[ch.REPORTS_COLLECTION].rows[0]["status"] == ch.REPORT_PENDING
    denied = [c["metadata"]["message"] for c in captured if c["action"] == "community_help.denied"]
    assert denied == ["You cannot approve your own community report"]


def test_an_alert_someone_else_has_acknowledged_is_refused_before_anything_is_held(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    alert = _alert(db, RIDER, "horse-1").json()["alert"]
    assert _client(ADMIN, db).post(f"/api/community-help/alerts/{alert['id']}/acknowledge").status_code == 200
    assert _refused(_review_command(db, MANAGER, "acknowledge", {"record_id": alert["id"]}, "too-late-00001")) == (
        409, "This alert was already acknowledged. Refresh to see by whom.")
    assert _receipts(db) == []


def test_a_members_report_the_task_cannot_take_is_refused_before_anything_is_held(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, OWNER), _opt_in(db, RIDER)

    def send(member, request_id, client_report_id="my-report-0001"):
        return _editor_command(db, member, "community_task", "report", {"client_report_id": client_report_id, "outcome": "done"}, request_id, "task-water")

    assert send(RIDER, "first-00000001").json()["state"] == "completed"
    assert _refused(send(OWNER, "second-0000001", "their-report-1")) == (409, "A report on this task is already waiting for staff review")
    assert send(RIDER, "again-00000001").json()["state"] == "completed"   # the same report, sent again
    next(t for t in db.tasks.rows if t["id"] == "task-water")["status"] = "completed"
    for client_report_id in ("my-report-0001", "my-report-0002"):
        assert _refused(send(RIDER, "closed-0000001", client_report_id)) == (409, "This task is already closed")
    assert _receipts(db) == [("first-00000001", "completed"), ("again-00000001", "completed")]


def test_a_turnout_report_sent_again_after_its_task_closed_goes_to_the_route():
    # The route answers it with the report it already has; any other report on the closed task is refused.
    from core.care_editor_commands import validate_registered
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    db.seed("tasks", [{**_task("task-out", "turnout_out", ["horse-1"]), "status": "completed"}])
    db.seed(ch.REPORTS_COLLECTION, [{"id": "rep-1", "barn_id": BARN, "task_id": "task-out", "status": ch.REPORT_APPROVED,
                                     "client_report_id": "my-report-0001", "reported_by_user_id": RIDER["id"]}])

    def check(client_report_id):
        asyncio.run(validate_registered(db, "community_task", "report", {"client_report_id": client_report_id}, RIDER, {"subject_id": "task-out"}))

    check("my-report-0001")
    with pytest.raises(Exception) as closed:
        check("my-report-0002")
    assert closed.value.status_code == 409


def test_an_alert_about_a_horse_that_has_left_is_refused_before_anything_is_held(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    data = {"horse_id": "horse-1", "kind": "injury", "message": "She is lame"}
    assert _editor_command(db, RIDER, "community_alert", "alert", data, "here-000000001").json()["state"] == "completed"
    next(h for h in db.horses.rows if h["id"] == "horse-1")["barn_id"] = "barn-2"
    assert _refused(_editor_command(db, RIDER, "community_alert", "alert", data, "gone-000000001")) == (404, "Horse not found")
    assert _receipts(db) == [("here-000000001", "completed")]
