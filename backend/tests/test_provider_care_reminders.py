"""FD-2026-09-28-38 item 4: care schedules and reminders under the provider's name."""
import pytest
import asyncio
import os
import sys
from datetime import date
from typing import Any, Dict, List

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "equinesync_test")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from core import provider_care_reminders as pcr  # noqa: E402
from routes.provider_care_reminders import build_router  # noqa: E402
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)


def _matches(row, query):
    for k, v in (query or {}).items():
        if k == "$or":
            if not any(_matches(row, sub) for sub in v):
                return False
        elif isinstance(v, dict) and "$ne" in v:
            if row.get(k) == v["$ne"]:
                return False
        elif isinstance(v, dict) and "$exists" in v:
            if (k in row and row.get(k) is not None) != bool(v["$exists"]):
                return False
        elif isinstance(row.get(k), list) and not isinstance(v, (list, dict)):
            if v not in row.get(k):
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
                for k, v in update.get("$set", {}).items():
                    if "." in k:
                        top, sub = k.split(".", 1)
                        r.setdefault(top, {})[sub] = v
                    else:
                        r[k] = v
                return type("R", (), {"matched_count": 1})()
        return type("R", (), {"matched_count": 0})()
    async def count_documents(self, q): return len([r for r in self.rows if _matches(r, q)])


class _DB:
    def __init__(self): self._c = {}
    def __getattr__(self, name):
        if name.startswith("_"): raise AttributeError(name)
        return self._c.setdefault(name, _Coll())
    def __getitem__(self, name): return getattr(self, name)


PROVIDER = {"id": "far-1", "email": "farrier@example.com", "role": "farrier", "full_name": "Fay Farrier", "barn_id": "barn-1"}
OWNER = {"id": "owner-1", "email": "owner@example.com", "role": "horse_owner", "full_name": "Olive Owner", "barn_id": "barn-1"}


def _client(db, user):
    async def get_current_user(): return dict(user)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _db():
    db = _DB()
    db.users.rows += [dict(PROVIDER), dict(OWNER)]
    db.subscriptions.rows.append({"id": "sub-1", "owner_user_id": "far-1", "plan_tier_code": "service_provider_premium", "status": "active"})
    db.horses.rows += [{"id": "h1", "name": "Bella", "barn_id": "barn-1", "owner_id": "owner-1"},
                       {"id": "h9", "name": "Stranger", "barn_id": "barn-1", "owner_id": "owner-2"}]
    # The farrier holds a provider grant on Bella only (RF10 assignment).
    db.horse_provider_assignments.rows.append({"id": "hpa-1", "horse_id": "h1", "barn_id": "barn-1", "provider_user_id": "far-1", "category": "farrier", "status": "active"})
    return db


def test_next_due_and_reminder_windows():
    assert pcr.compute_next_due(date(2026, 9, 1), 42) == date(2026, 10, 13)
    sched = {"active": True, "next_due_date": "2026-10-13", "remind_days_before": 7, "reminders_sent": {}}
    assert pcr.reminders_due(sched, date(2026, 10, 5)) == []
    assert pcr.reminders_due(sched, date(2026, 10, 6)) == ["soon"]
    assert pcr.reminders_due(sched, date(2026, 10, 13)) == ["due"]   # on the day only the due reminder fires; never two in one day
    sched["reminders_sent"] = {"2026-10-13": {"soon_at": "x"}}
    assert pcr.reminders_due(sched, date(2026, 10, 14)) == ["due"]
    sched["reminders_sent"] = {"2026-10-13": {"soon_at": "x", "due_at": "y"}}
    assert pcr.reminders_due(sched, date(2026, 10, 20)) == []
    assert pcr.reminders_due({**sched, "reminders_sent": {}, "muted_by_owner": True}, date(2026, 10, 13)) == []
    assert pcr.reminders_due({**sched, "reminders_sent": {}, "active": False}, date(2026, 10, 13)) == []
    assert pcr.reminders_due({"active": True, "next_due_date": None}, date(2026, 10, 13)) == []


def test_reminder_text_names_the_provider_and_the_horse():
    sched = {"provider_name": "Fay Farrier", "horse_name": "Bella", "label": "farrier visit", "next_due_date": "2026-10-13"}
    soon = pcr.reminder_text(sched, "soon", date(2026, 10, 6))
    assert soon["title"] == "Bella's farrier visit is due in 7 days" and soon["summary"].startswith("Fay Farrier:")
    assert pcr.reminder_text(sched, "due", date(2026, 10, 13))["title"] == "Bella's farrier visit is due today"
    assert pcr.reminder_text(sched, "due", date(2026, 10, 15))["title"] == "Bella's farrier visit is 2 days overdue"


def test_provider_without_the_plan_is_refused():
    db = _DB(); db.users.rows += [dict(PROVIDER)]
    r = _client(db, PROVIDER).post("/api/service-provider/care-schedules", json={"horse_id": "h1", "kind": "farrier", "interval_days": 42})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "premium_required"


def test_schedule_requires_a_grant_on_the_horse_and_computes_next_due():
    db = _db()
    prov = _client(db, PROVIDER)
    assert prov.post("/api/service-provider/care-schedules", json={"horse_id": "h9", "kind": "farrier", "interval_days": 42}).status_code == 404
    r = prov.post("/api/service-provider/care-schedules", json={"horse_id": "h1", "kind": "farrier", "interval_days": 42, "last_service_date": "2026-09-01"})
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["next_due_date"] == "2026-10-13" and row["owner_user_ids"] == ["owner-1"] and row["label"] == "farrier visit"
    assert row["horse_name"] == "Bella" and row["provider_name"] == "Fay Farrier"
    # One active schedule per horse and kind.
    assert prov.post("/api/service-provider/care-schedules", json={"horse_id": "h1", "kind": "farrier", "interval_days": 42}).status_code == 409
    assert prov.post("/api/service-provider/care-schedules", json={"horse_id": "h1", "kind": "farrier", "interval_days": 42, "last_service_date": "yesterday"}).status_code == 422
    assert [s["id"] for s in prov.get("/api/service-provider/care-schedules").json()] == [row["id"]]


def test_serviced_moves_the_due_date_and_patch_recomputes():
    db = _db()
    prov = _client(db, PROVIDER)
    row = prov.post("/api/service-provider/care-schedules", json={"horse_id": "h1", "kind": "farrier", "interval_days": 42, "last_service_date": "2026-09-01"}).json()
    done = prov.post(f"/api/service-provider/care-schedules/{row['id']}/serviced", json={"on": "2026-10-10"}).json()
    assert done["last_service_date"] == "2026-10-10" and done["next_due_date"] == "2026-11-21"
    patched = prov.patch(f"/api/service-provider/care-schedules/{row['id']}", json={"interval_days": 35}).json()
    assert patched["next_due_date"] == "2026-11-14"
    assert prov.delete(f"/api/service-provider/care-schedules/{row['id']}").json() == {"ok": True}
    assert db.provider_care_schedules.rows[0]["active"] is False


def test_owner_sees_and_mutes_and_a_stranger_cannot():
    db = _db()
    row = _client(db, PROVIDER).post("/api/service-provider/care-schedules", json={"horse_id": "h1", "kind": "vaccine", "interval_days": 365, "last_service_date": "2026-01-15"}).json()
    owner = _client(db, OWNER)
    mine = owner.get("/api/me/care-reminders").json()["schedules"]
    assert [s["id"] for s in mine] == [row["id"]] and "reminders_sent" not in mine[0]
    assert owner.post(f"/api/me/care-reminders/{row['id']}/mute").json()["muted_by_owner"] is True
    assert db.provider_care_schedules.rows[0]["muted_by_owner"] is True
    assert owner.post(f"/api/me/care-reminders/{row['id']}/unmute").json()["muted_by_owner"] is False
    stranger = _client(db, {"id": "owner-2", "role": "horse_owner", "email": "o2@example.com"})
    assert stranger.get("/api/me/care-reminders").json()["schedules"] == []
    assert stranger.post(f"/api/me/care-reminders/{row['id']}/mute").status_code == 404


def test_daily_pass_sends_each_reminder_once_and_respects_mute(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db()
    _client(db, PROVIDER).post("/api/service-provider/care-schedules", json={"horse_id": "h1", "kind": "farrier", "interval_days": 42, "last_service_date": "2026-09-01"})
    from routes.provider_care_reminders import build_router as br
    async def gcu(): return None
    deliver = br(db=db, get_current_user=gcu).deliver

    too_early = asyncio.run(pcr.run_reminder_pass(db, today=date(2026, 10, 5), deliver=deliver))
    assert too_early["sent"] == 0 and db.notifications.rows == []

    soon = asyncio.run(pcr.run_reminder_pass(db, today=date(2026, 10, 6), deliver=deliver))
    assert soon["sent"] == 1
    note = db.notifications.rows[0]
    assert note["user_id"] == "owner-1" and note["event_type"] == "care_reminder.soon"
    assert note["title"] == "Bella's farrier visit is due in 7 days" and note["summary"].startswith("Fay Farrier:")
    # Same day again: nothing new.
    assert asyncio.run(pcr.run_reminder_pass(db, today=date(2026, 10, 7), deliver=deliver))["sent"] == 0

    due = asyncio.run(pcr.run_reminder_pass(db, today=date(2026, 10, 13), deliver=deliver))
    assert due["sent"] == 1 and db.notifications.rows[1]["event_type"] == "care_reminder.due"
    stamps = db.provider_care_schedules.rows[0]["reminders_sent"]["2026-10-13"]
    assert "soon_at" in stamps and "due_at" in stamps

    # Muted: the next cycle sends nothing.
    db.provider_care_schedules.rows[0]["muted_by_owner"] = True
    db.provider_care_schedules.rows[0]["next_due_date"] = "2026-11-24"
    assert asyncio.run(pcr.run_reminder_pass(db, today=date(2026, 11, 24), deliver=deliver))["sent"] == 0
    assert len(db.notifications.rows) == 2


def test_operator_run_requires_platform_authority():
    db = _db()
    assert _client(db, OWNER).post("/api/admin/care-reminders/run").status_code == 403
    admin = {"id": "adm", "role": "admin", "platform_role": "billing_admin", "_privileged_session": proven_verdict(), "email": "b@example.com"}
    r = _client(db, admin).post("/api/admin/care-reminders/run")
    assert r.status_code == 200 and r.json()["sent"] == 0


# P01-E (ADM-005, D-08): the fail-closed audit tier (Assist reads; money,
# messaging and critical actions) refuses unless the store acknowledges the
# row. Give it an in-memory acknowledging store; nothing here asserts on it.
@pytest.fixture(autouse=True)
def _p01e_audit_store(monkeypatch):
    from audit_test_support import fake_audit_store
    fake_audit_store(monkeypatch)
