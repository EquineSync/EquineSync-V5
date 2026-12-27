"""FD-2026-09-09-02 / -25 — launch migrations, backfills, and limited-trial enforcement.

Founder decision, 9 Sep 2026: every migration and backfill category RF18
listed is launch scope; the canonical systems supersede their feature-module
duplicates. These tests pin core/launch_migrations.py category by category
(dry run counts without writing; apply is idempotent and additive; unresolved
rows are listed, never guessed at), the limited-trial rule in
core/limited_trial.py through the real horses router and the sign-up route,
and the runner's payroll-retirement signal.

Fake DB (dotted paths, $exists/$in/$nin/$or/$regex, count_documents), no
Mongo, no network.
"""
from __future__ import annotations

import asyncio
import copy
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from _signup_fixtures import signup_fields  # noqa: E402

from core import launch_migrations as lm  # noqa: E402
from core import limited_trial as lt  # noqa: E402
from routes.auth import build_router as build_auth_router  # noqa: E402
from routes.horses import build_router as build_horses_router  # noqa: E402

NOW = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Fake Mongo
# ---------------------------------------------------------------------------

def _get(doc: Any, key: str):
    cur = doc
    for part in key.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _set_path(doc: Dict[str, Any], key: str, value: Any) -> None:
    parts = key.split(".")
    cur = doc
    for part in parts[:-1]:
        if not isinstance(cur.get(part), dict):
            cur[part] = {}
        cur = cur[part]
    cur[parts[-1]] = copy.deepcopy(value)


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
            elif op == "$regex":
                flags = re.I if "i" in (expected.get("$options") or "") else 0
                ok = isinstance(actual, str) and re.search(arg, actual, flags) is not None
            elif op == "$options":
                ok = True
            elif op in ("$gt", "$gte", "$lt", "$lte"):
                # Strings (ISO timestamps) and numbers compare the way Mongo does for the same type.
                ok = actual is not None and {
                    "$gt": actual > arg, "$gte": actual >= arg, "$lt": actual < arg, "$lte": actual <= arg}[op]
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
            if not any(_matches(doc, c) for c in expected):
                return False
            continue
        if key == "$and":
            if not all(_matches(doc, c) for c in expected):
                return False
            continue
        if not _match_value(_get(doc, key), expected):
            return False
    return True


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, field, direction=1):
        # As Motor: one key and its direction, or a list of (key, direction) pairs, the first deciding first.
        keys = field if isinstance(field, list) else [(field, direction)]
        for key, way in reversed(keys):
            self.rows.sort(key=lambda r, k=key: str(_get(r, k) or ""), reverse=way < 0)
        return self

    async def to_list(self, length=None):
        rows = self.rows if length is None else self.rows[:length]
        return [copy.deepcopy(r) for r in rows]


class _Coll:
    def __init__(self, name, db):
        self.name = name
        self.db = db
        self.rows: List[Dict[str, Any]] = []

    def find(self, query=None, projection=None):
        return _Cursor([r for r in self.rows if _matches(r, query or {})])

    async def find_one(self, query, projection=None):
        for r in self.rows:
            if _matches(r, query or {}):
                return copy.deepcopy(r)
        return None

    async def count_documents(self, query):
        return len([r for r in self.rows if _matches(r, query or {})])

    async def insert_one(self, doc):
        self.db.written.add(self.name)
        self.rows.append(copy.deepcopy(doc))

    async def update_one(self, query, update, upsert=False):
        self.db.written.add(self.name)
        for row in self.rows:
            if _matches(row, query or {}):
                for k, v in (update.get("$set") or {}).items():
                    _set_path(row, k, v)
                return
        raise AssertionError(f"update_one matched nothing: {query}")


class _DB:
    def __init__(self):
        object.__setattr__(self, "_colls", {})
        object.__setattr__(self, "written", set())

    def __getattr__(self, name):
        return self[name]

    def __getitem__(self, name):
        colls = object.__getattribute__(self, "_colls")
        if name not in colls:
            colls[name] = _Coll(name, self)
        return colls[name]


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    captured = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


def _run(coro):
    return asyncio.run(coro)


def _legacy(collection: str, barn: str = "barn-1", **data) -> Dict[str, Any]:
    ident = data.pop("id", f"{collection}-{len(data)}-{data.get('title') or data.get('name') or 'x'}")
    return {"id": ident, "barn_id": barn, "data": data, "created_at": "2026-08-01T10:00:00+00:00",
            "created_by": "mgr-1"}


def _seed_staff(db: _DB) -> None:
    db.users.rows += [
        {"id": "groom-1", "barn_id": "barn-1", "role": "groom", "full_name": "Sam Groom", "email": "sam@x.test"},
        {"id": "groom-2", "barn_id": "barn-1", "role": "groom", "full_name": "Pat Groom", "email": "pat@x.test"},
        {"id": "groom-3", "barn_id": "barn-1", "role": "groom", "full_name": "Pat Groom", "email": "pat2@x.test"},
        {"id": "owner-1", "barn_id": "barn-1", "role": "horse_owner", "full_name": "Olive Owner"},
        {"id": "groom-other", "barn_id": "barn-2", "role": "groom", "full_name": "Sam Groom"},
    ]


# ---------------------------------------------------------------------------
# 1. Staff task assignments -> Task Engine
# ---------------------------------------------------------------------------

def test_staff_tasks_migrate_to_task_engine_once_and_archive_the_legacy_row(_quiet_audit):
    db = _DB()
    db.staff_task_assignments.rows += [
        _legacy("sta", id="sta-1", title="Muck stalls 1-6", assigned_user_id="groom-1", assigned_to="Sam Groom",
                due_at="2026-09-11T08:00:00+00:00", status="open", handoff_notes="Bring the wheelbarrow"),
        _legacy("sta", id="sta-2", title="Blanket check", status="complete", completed_at="2026-09-01T18:00:00+00:00",
                completed_by_user_id="groom-1"),
        _legacy("sta", id="sta-3", title="", status="open"),
        {**_legacy("sta", id="sta-4", title="Already moved"), "migrated_to": {"collection": "tasks", "id": "t-old"}},
        {**_legacy("sta", id="sta-5", title="Archived before"), "archived_at": "2026-08-02T00:00:00+00:00"},
    ]
    dry = _run(lm.migrate_staff_tasks(db, dry_run=True, now=NOW))
    assert dry["scanned"] == 3 and dry["migrated"] == 2
    assert dry["unresolved"] == [{"id": "sta-3", "reason": "no_title"}]
    assert db.tasks.rows == [] and db.written == set() and _quiet_audit == []

    applied = _run(lm.migrate_staff_tasks(db, dry_run=False, now=NOW))
    assert applied["migrated"] == 2
    t1 = next(t for t in db.tasks.rows if t["payload"]["legacy_record_id"] == "sta-1")
    assert t1["category"] == "custom" and t1["title"] == "Muck stalls 1-6" and t1["status"] == "scheduled"
    assert t1["assignee_user_id"] == "groom-1" and t1["scheduled_at"] == "2026-09-11T08:00:00+00:00"
    assert t1["notes"] == "Bring the wheelbarrow" and t1["payload"]["legacy_status"] == "open"
    assert t1["tenant_id"] == "default" and t1["barn_id"] == "barn-1" and t1["template_id"] is None
    t2 = next(t for t in db.tasks.rows if t["payload"]["legacy_record_id"] == "sta-2")
    assert t2["status"] == "completed" and t2["completed_at"] == "2026-09-01T18:00:00+00:00"
    assert t2["completed_by_user_id"] == "groom-1"
    assert [e["event_type"] for e in db.task_events.rows] == ["task.created", "task.created"]
    assert db.task_events.rows[0]["actor_user_id"] == lm.ACTOR
    legacy = {r["id"]: r for r in db.staff_task_assignments.rows}
    assert legacy["sta-1"]["migrated_to"] == {"collection": "tasks", "id": t1["id"], "at": lm.iso(NOW)}
    assert legacy["sta-1"]["archived_at"] and legacy["sta-1"]["archived_reason"] == "migrated_to_canonical"
    assert "migrated_to" not in legacy["sta-3"] and "archived_at" not in legacy["sta-3"]
    assert legacy["sta-4"]["migrated_to"]["id"] == "t-old"  # untouched
    assert _quiet_audit[-1]["action"] == "launch_migration.staff_tasks"
    assert _quiet_audit[-1]["metadata"]["migrated"] == 2 and _quiet_audit[-1]["metadata"]["unresolved"] == 1

    # Idempotent: a second apply finds nothing pending except the unresolved row.
    again = _run(lm.migrate_staff_tasks(db, dry_run=False, now=NOW))
    assert again["scanned"] == 1 and again["migrated"] == 0 and len(db.tasks.rows) == 2


# ---------------------------------------------------------------------------
# 2. Supply inventory -> Inventory
# ---------------------------------------------------------------------------

def test_supply_inventory_migrates_to_inventory_with_canonical_categories():
    db = _DB()
    db.supply_inventory_items.rows += [
        _legacy("sup", id="sup-1", name="Timothy hay", category="hay", quantity="40", unit="bales", reorder_at=10,
                vendor="Valley Farm", location="Loft", status="low", notes="Second cutting"),
        _legacy("sup", id="sup-2", name="Electrolytes", category="grooming", quantity=None),
        _legacy("sup", id="sup-3", name=""),
    ]
    db.inventory.rows.append({"id": "inv-existing", "barn_id": "barn-1", "name": "Old", "legacy_record_id": "sup-2"})
    dry = _run(lm.migrate_supply_inventory(db, dry_run=True, now=NOW))
    assert dry["scanned"] == 3 and dry["migrated"] == 1 and dry["skipped_already"] == 1
    assert dry["unresolved"] == [{"id": "sup-3", "reason": "no_name"}]
    assert len(db.inventory.rows) == 1

    _run(lm.migrate_supply_inventory(db, dry_run=False, now=NOW))
    hay = next(i for i in db.inventory.rows if i.get("legacy_record_id") == "sup-1")
    assert hay["category"] == "hay" and hay["quantity"] == 40.0 and hay["unit"] == "bales"
    assert hay["reorder_at"] == 10.0 and hay["vendor"] == "Valley Farm" and hay["cost_per_unit"] is None
    assert hay["notes"] == "Second cutting\nLocation: Loft\nLegacy status: low"
    assert hay["legacy_source"] == "supply_inventory_items" and hay["created_at"] == "2026-08-01T10:00:00+00:00"
    legacy = {r["id"]: r for r in db.supply_inventory_items.rows}
    assert legacy["sup-1"]["migrated_to"]["id"] == hay["id"]
    assert legacy["sup-2"]["migrated_to"]["id"] == "inv-existing"  # archived against the existing canonical row
    assert "archived_at" not in legacy["sup-3"]
    assert len(db.inventory.rows) == 2


def test_supply_inventory_migration_keeps_an_unknown_count_unknown():
    db = _DB()
    db.supply_inventory_items.rows += [_legacy("sup", id="sup-u", name="Shavings", category="bedding", quantity="lots", reorder_at=None)]
    _run(lm.migrate_supply_inventory(db, dry_run=False, now=NOW))
    row = next(i for i in db.inventory.rows if i.get("legacy_record_id") == "sup-u")
    assert row["quantity"] is None and row["reorder_at"] is None


# ---------------------------------------------------------------------------
# 3. Owner media updates -> Owner Updates
# ---------------------------------------------------------------------------

def test_owner_media_updates_migrate_when_the_horse_resolves_uniquely():
    db = _DB()
    db.horses.rows += [
        {"id": "h-bella", "barn_id": "barn-1", "name": "Bella"},
        {"id": "h-twin-1", "barn_id": "barn-1", "name": "Comet"},
        {"id": "h-twin-2", "barn_id": "barn-1", "name": "comet"},
        {"id": "h-other-barn", "barn_id": "barn-2", "name": "Duke"},
    ]
    db.owner_media_updates.rows += [
        _legacy("omu", id="omu-1", horse_name="bella", owner_name="Olive", caption="Bath day!",
                media_url="https://cdn.example/bella.jpg", visibility="owner_only"),
        _legacy("omu", id="omu-2", horse_name="Comet", caption="Ambiguous"),
        _legacy("omu", id="omu-3", horse_name="Duke", caption="Wrong barn"),
        _legacy("omu", id="omu-4", horse_name="", caption="No name"),
        _legacy("omu", id="omu-5", horse_name="Bella", caption="", visibility="staff"),
    ]
    dry = _run(lm.migrate_owner_media_updates(db, dry_run=True, now=NOW))
    assert dry["scanned"] == 5 and dry["migrated"] == 2
    assert [(u["id"], u["reason"]) for u in dry["unresolved"]] == [
        ("omu-2", "horse_not_unique"), ("omu-3", "horse_not_unique"), ("omu-4", "no_horse_name")]
    assert db.owner_updates.rows == []

    _run(lm.migrate_owner_media_updates(db, dry_run=False, now=NOW))
    first = next(u for u in db.owner_updates.rows if u["legacy_record_id"] == "omu-1")
    assert first["horse_id"] == "h-bella" and first["status"] == "published" and first["kind"] == "routine"
    assert first["visibility"] == "owner_facing" and first["sensitive"] is False
    assert first["body"] == "Bath day!\nMedia: https://cdn.example/bella.jpg"
    assert first["author_user_id"] == "mgr-1" and first["published_at"] == "2026-08-01T10:00:00+00:00"
    assert first["legacy_media_url"] == "https://cdn.example/bella.jpg" and first["barn_id"] == "barn-1"
    second = next(u for u in db.owner_updates.rows if u["legacy_record_id"] == "omu-5")
    assert second["visibility"] == "internal" and second["body"] == "Photo/video update."
    legacy = {r["id"]: r for r in db.owner_media_updates.rows}
    assert legacy["omu-1"]["archived_at"] and "archived_at" not in legacy["omu-2"]
    # Unresolved rows stay pending until the founder fixes the source data.
    assert _run(lm.migrate_owner_media_updates(db, dry_run=True, now=NOW))["scanned"] == 3


# ---------------------------------------------------------------------------
# 4. Name-only staff rows -> stable ids
# ---------------------------------------------------------------------------

def test_staff_identity_backfill_resolves_unique_names_and_lists_the_rest():
    db = _DB()
    _seed_staff(db)
    db.staff_shifts.rows += [
        _legacy("shift", id="sh-1", staff_name="sam groom", shift_start="2026-09-11T06:00"),
        _legacy("shift", id="sh-2", staff_name="Pat Groom", shift_start="2026-09-11T06:00"),
        _legacy("shift", id="sh-3", staff_name="Sam Groom", staff_user_id="groom-1"),
        _legacy("shift", id="sh-4", staff_name="Olive Owner"),
    ]
    db.time_clock_entries.rows += [
        _legacy("tc", id="tc-1", staff_name="sam@x.test", clock_in="2026-09-11T06:00"),
        _legacy("tc", id="tc-2", staff_name="Nobody Here", clock_in="2026-09-11T06:00"),
    ]
    db.shift_handoff_reports.rows += [
        _legacy("ho", id="ho-1", outgoing_staff="Sam Groom", incoming_staff="Pat Groom", shift_date="2026-09-11"),
    ]
    db.staff_task_assignments.rows += [_legacy("sta", id="sta-9", title="x", assigned_to="Sam Groom")]

    dry = _run(lm.backfill_staff_identity(db, dry_run=True, now=NOW))
    assert dry["by_collection"]["staff_shifts"] == {"scanned": 3, "backfilled": 1, "unresolved": 2}
    assert dry["by_collection"]["time_clock_entries"] == {"scanned": 2, "backfilled": 1, "unresolved": 1}
    assert dry["by_collection"]["shift_handoff_reports"] == {"scanned": 2, "backfilled": 1, "unresolved": 1}
    assert dry["by_collection"]["staff_task_assignments"] == {"scanned": 1, "backfilled": 1, "unresolved": 0}
    assert {(u["id"], u["name"]) for u in dry["unresolved"]} == {
        ("sh-2", "Pat Groom"), ("sh-4", "Olive Owner"), ("tc-2", "Nobody Here"), ("ho-1", "Pat Groom")}
    assert db.written == set()

    _run(lm.backfill_staff_identity(db, dry_run=False, now=NOW))
    shifts = {r["id"]: r for r in db.staff_shifts.rows}
    assert shifts["sh-1"]["data"]["staff_user_id"] == "groom-1" and shifts["sh-1"]["data"]["staff_name"] == "Sam Groom"
    assert shifts["sh-1"]["staff_identity_backfilled_at"] == lm.iso(NOW)
    assert "staff_user_id" not in shifts["sh-2"]["data"]  # two Pat Grooms: never guessed
    assert "staff_user_id" not in shifts["sh-4"]["data"]  # an owner is not staff
    assert "staff_identity_backfilled_at" not in shifts["sh-3"]  # already had the id
    tc = {r["id"]: r for r in db.time_clock_entries.rows}
    assert tc["tc-1"]["data"]["staff_user_id"] == "groom-1"  # resolved by email
    ho = db.shift_handoff_reports.rows[0]["data"]
    assert ho["outgoing_staff_user_id"] == "groom-1" and "incoming_staff_user_id" not in ho
    assert db.staff_task_assignments.rows[0]["data"]["assigned_user_id"] == "groom-1"
    # The other barn's Sam Groom never matched: same-barn only.
    assert all(r["data"].get("staff_user_id") != "groom-other" for r in db.staff_shifts.rows)


# ---------------------------------------------------------------------------
# 5 and 6. Sizing, limited-trial stamping, the runner
# ---------------------------------------------------------------------------

def test_runner_orders_identity_before_tasks_and_reports_the_payroll_signal():
    db = _DB()
    _seed_staff(db)
    db.staff_task_assignments.rows += [_legacy("sta", id="sta-1", title="Feed", assigned_to="Sam Groom")]
    db.time_clock_entries.rows += [_legacy("tc", id="tc-1", staff_name="Sam Groom", clock_in="x")]
    db.users.rows += [
        {"id": "trial-1", "role": "horse_owner", "enrollment_path": lt.LIMITED_TRIAL_ENROLLMENT_PATH,
         "created_at": "2026-09-01T00:00:00+00:00", "profile": {"horse_relationship": "lessee"}},
        {"id": "trial-2", "role": "horse_owner", "enrollment_path": lt.LIMITED_TRIAL_ENROLLMENT_PATH,
         "created_at": (NOW - timedelta(days=1)).isoformat(), "limited_trial_expires_at": "already"},
        {"id": "owner-2", "role": "horse_owner", "enrollment_path": "individual_horse_owner"},
    ]
    with pytest.raises(ValueError):
        _run(lm.run(db, ["nope"], dry_run=True, now=NOW))

    dry = _run(lm.run(db, dry_run=True, now=NOW))
    assert list(dry["reports"]) == ["staff_identity", "staff_tasks", "supply_inventory", "owner_media_updates",
                                    "leasee_access", "limited_trial"]
    assert dry["dry_run"] is True and dry["payroll_name_filter_retirement_ready"] is True
    assert dry["reports"]["leasee_access"]["lessee_signups"] == 1 and dry["reports"]["leasee_access"]["migrated"] == 0
    assert dry["reports"]["limited_trial"] == {"category": "limited_trial", "scanned": 1, "migrated": 1,
                                               "skipped_already": 0, "unresolved": [], "already_expired": 1}
    assert db.written == set()

    applied = _run(lm.run(db, dry_run=False, now=NOW))
    # Identity ran first, so the migrated task carries the stable assignee id.
    assert db.tasks.rows[0]["assignee_user_id"] == "groom-1"
    trial = next(u for u in db.users.rows if u["id"] == "trial-1")
    assert trial["limited_trial_expires_at"] == "2026-09-08T00:00:00+00:00"
    assert next(u for u in db.users.rows if u["id"] == "trial-2")["limited_trial_expires_at"] == "already"
    assert "limited_trial_expires_at" not in next(u for u in db.users.rows if u["id"] == "owner-2")
    assert applied["payroll_name_filter_retirement_ready"] is True
    only = _run(lm.run(db, ["leasee_access"], dry_run=True, now=NOW))
    assert list(only["reports"]) == ["leasee_access"] and only["payroll_name_filter_retirement_ready"] is None


def test_payroll_signal_is_false_while_a_time_clock_row_stays_name_only():
    db = _DB()
    _seed_staff(db)
    db.time_clock_entries.rows += [_legacy("tc", id="tc-1", staff_name="Pat Groom", clock_in="x")]
    assert _run(lm.run(db, ["staff_identity"], dry_run=True, now=NOW))["payroll_name_filter_retirement_ready"] is False


# ---------------------------------------------------------------------------
# Limited-trial enforcement (core/limited_trial.py through the real routers)
# ---------------------------------------------------------------------------

TRIAL_USER = {"id": "trial-1", "role": "horse_owner", "barn_id": "primary", "email": "t@x.test",
              "enrollment_path": lt.LIMITED_TRIAL_ENROLLMENT_PATH, "created_at": NOW.isoformat(),
              "limited_trial_expires_at": (NOW + timedelta(days=7)).isoformat(), "membership_tier": "free",
              "subscription_status": "free"}


def _horses_client(db: _DB, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)

    async def list_collection(name, query):
        return await db[name].find(query).to_list(500)

    app = FastAPI()
    app.include_router(build_horses_router(db=db, get_current_user=get_current_user, list_collection=list_collection,
                                           clean=lambda d: {k: v for k, v in d.items() if k != "_id"},
                                           new_id=lm.new_id), prefix="/api")
    return TestClient(app)


def test_limited_trial_state_and_rule_as_data():
    assert lt.LIMITED_TRIAL_DAYS == 7 and lt.LIMITED_TRIAL_HORSE_CAP == 1
    assert lt.limited_trial_state({"role": "horse_owner", "enrollment_path": "individual_horse_owner"}, converted=False) is None
    assert lt.limited_trial_state({"role": "rider", "enrollment_path": lt.LIMITED_TRIAL_ENROLLMENT_PATH}, converted=False) is None
    active = lt.limited_trial_state(TRIAL_USER, NOW + timedelta(days=2), converted=False)
    assert active["expired"] is False and active["days_remaining"] == 5 and active["horse_cap"] == 1
    expired = lt.limited_trial_state(TRIAL_USER, NOW + timedelta(days=8), converted=False)
    assert expired["expired"] is True and expired["days_remaining"] == 0
    # Converted is what the caller read from the workspace's plan (core.paywall_gate.has_paid), and only that.
    converted = lt.limited_trial_state(TRIAL_USER, NOW + timedelta(days=8), converted=True)
    assert converted["expired"] is False and converted["converted"] is True
    # The user row is never the evidence (13 Nov 2026): one left at "active" on a paid tier is not converted.
    stale = {**TRIAL_USER, "subscription_status": "active", "membership_tier": "individual_owner"}
    assert lt.limited_trial_state(stale, NOW + timedelta(days=8), converted=False)["expired"] is True
    with pytest.raises(TypeError):   # no caller can leave the question unanswered
        lt.limited_trial_state(TRIAL_USER, NOW)
    # No stamp: the window is derived from created_at.
    unstamped = {k: v for k, v in TRIAL_USER.items() if k != "limited_trial_expires_at"}
    assert lt.limited_trial_state(unstamped, NOW, converted=False)["expires_at"] == (NOW + timedelta(days=7)).isoformat()
    doc = (ROOT / "docs" / "LAUNCH_MIGRATIONS.md").read_text(encoding="utf-8")
    assert "402 limited_trial_expired" in doc and "409 limited_trial_horse_cap" in doc


def test_limited_trial_caps_horses_at_one_then_refuses_writes_after_expiry(monkeypatch):
    db = _DB()
    monkeypatch.setattr("core.limited_trial.now_utc", lambda: NOW + timedelta(days=1))
    client = _horses_client(db, TRIAL_USER)
    r = client.post("/api/horses", json={"name": "Bella"})
    assert r.status_code == 200, r.text
    assert db.horses.rows[0]["owner_id"] == "trial-1"  # the trial account owns what it creates
    r = client.post("/api/horses", json={"name": "Second"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "limited_trial_horse_cap"
    assert len(db.horses.rows) == 1
    # Editing the one horse is fine while the window is open.
    assert client.patch(f"/api/horses/{db.horses.rows[0]['id']}", json={"color": "bay"}).status_code == 200

    monkeypatch.setattr("core.limited_trial.now_utc", lambda: NOW + timedelta(days=8))
    r = client.patch(f"/api/horses/{db.horses.rows[0]['id']}", json={"color": "grey"})
    assert r.status_code == 402 and r.json()["detail"]["code"] == "limited_trial_expired"
    assert client.post("/api/horses", json={"name": "Third"}).status_code == 402
    assert db.horses.rows[0]["color"] == "bay"  # nothing written after expiry
    assert client.get("/api/horses").status_code == 200  # reads continue

    # A user row left at "active" on a paid tier lifts nothing: there is no plan behind it.
    stale = _horses_client(db, {**TRIAL_USER, "subscription_status": "active", "membership_tier": "individual_owner"})
    assert stale.post("/api/horses", json={"name": "Second"}).status_code == 402

    # A paid plan on the account's own workspace lifts everything (the real read is pinned over MongoDB in
    # test_limited_trial_converted_by_plan.py; this store is a stand-in, so the answer is given here).
    async def paid(_db, _user):
        return True
    monkeypatch.setattr("core.paywall_gate.has_paid", paid)
    assert client.post("/api/horses", json={"name": "Second"}).status_code == 200


def test_ordinary_owners_and_the_shell_context(monkeypatch):
    db = _DB()
    owner = {**TRIAL_USER, "enrollment_path": "individual_horse_owner"}
    client = _horses_client(db, owner)
    assert client.post("/api/horses", json={"name": "A"}).status_code == 200
    assert client.post("/api/horses", json={"name": "B"}).status_code == 200
    assert db.horses.rows[0]["owner_id"] == owner["id"]  # FD-2026-10-02-43 item 1: an owner's horse is their own
    from routes.auth import user_safe_with_context
    monkeypatch.setattr("core.limited_trial.now_utc", lambda: NOW + timedelta(days=1))
    ctx = _run(user_safe_with_context(db, {**TRIAL_USER, "password_hash": "x"}))
    assert ctx["limited_trial"]["expired"] is False and ctx["limited_trial"]["horse_cap"] == 1
    assert "password_hash" not in ctx
    assert "limited_trial" not in _run(user_safe_with_context(db, {**owner, "password_hash": "x"}))


def test_signup_through_the_limited_trial_path_stamps_the_window(monkeypatch):
    from test_minor_account_policy import _Collection, _FakeDB

    class _AuthDB(_FakeDB):
        def __getattr__(self, name):
            coll = _Collection([])
            setattr(self, name, coll)
            return coll

    db = _AuthDB()
    app = FastAPI()
    app.include_router(build_auth_router(db), prefix="/api")
    client = TestClient(app)
    body = {"email": "g@example.com", "password": "longenough1", "full_name": "Guardian", "role": "horse_owner",
            **signup_fields("horse_owner", horse_relationship="guardian", facility_or_provider_name="Willow Barn"),
            "enrollment_path": lt.LIMITED_TRIAL_ENROLLMENT_PATH}
    assert client.post("/api/auth/signup", json=body).status_code == 200
    row = db.users.rows[0]
    assert row["limited_trial_expires_at"] and lt.is_limited_trial_account(row)
    delta = lm.parse_iso(row["limited_trial_expires_at"]) - lm.parse_iso(row["created_at"])
    assert timedelta(days=6, hours=23) < delta <= timedelta(days=7, seconds=5)
    plain = {**body, "email": "o@example.com", "enrollment_path": "individual_horse_owner"}
    assert client.post("/api/auth/signup", json=plain).status_code == 200
    assert db.users.rows[1]["limited_trial_expires_at"] is None


def test_sizing_script_and_runner_are_read_only_where_they_must_be():
    js = (ROOT / "scripts" / "launch_migration_sizing_audit.js").read_text(encoding="utf-8")
    for forbidden in ("updateOne", "updateMany", "insertOne", "deleteOne", "deleteMany", "drop("):
        assert forbidden not in js, forbidden
    for category in lm.CATEGORIES:
        assert f'category: "{category}"' in js, category
    runner = (BACKEND / "scripts" / "launch_migrations.py").read_text(encoding="utf-8")
    assert 'parser.add_argument("--apply", action="store_true"' in runner
    assert "dry_run=not args.apply" in runner
    lifespan = (BACKEND / "core" / "lifespan.py").read_text(encoding="utf-8")
    assert "launch_migrations" not in lifespan  # never runs at boot
    plan = (ROOT / "docs" / "V5_PRODUCTION_CUTOVER_PLAN.md").read_text(encoding="utf-8")
    assert "scripts/launch_migrations.py --apply" in plan and "launch_migration_sizing_audit.js" in plan
