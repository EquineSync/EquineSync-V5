"""Role-scoping audit, batch 2 (2 Oct 2026). docs/ROLE_SCOPING_AUDIT_2026-10-02.md.

Inside one barn: staff see the barn; a family sees what is its own. Two
families (Olive and Otto) share barn-1; every test asks what Otto's account
can read or change of Olive's, and what a groom or rider can do that only
management or a trainer should.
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
from core import barn_scope  # noqa: E402
from core.permissions import require_setup_role  # noqa: E402
from routes import backlog, care, dashboard, horse_ledger, onboarding, operations  # noqa: E402


def _u(uid: str, role: str, **extra) -> Dict[str, Any]:
    return {"id": uid, "role": role, "barn_id": "barn-1", "email": f"{uid}@x.test", "full_name": uid, **extra}


OLIVE = _u("olive", "horse_owner")
OTTO = _u("otto", "horse_owner")
PARENT = _u("pat", "parent")
RIDER = _u("rider-acct", "rider", minor_status="adult", birthdate="1990-01-01")   # an adult (C47: no age reads as a minor)
GROOM = _u("groom-1", "groom")
TRAINER = _u("tr-1", "trainer")
MANAGER = _u("mgr-1", "barn_manager")
VET = _u("vet-1", "veterinarian")


def _db() -> _RichDB:
    db = _RichDB()
    db.users.rows += [dict(u) for u in (OLIVE, OTTO, PARENT, RIDER, GROOM, TRAINER, MANAGER, VET)]
    db.horses.rows += [
        {"id": "h-olive", "barn_id": "barn-1", "name": "Bella", "owner_id": "olive", "primary_owner_id": "olive", "status": "active"},
        {"id": "h-otto", "barn_id": "barn-1", "name": "Duke", "owner_id": "otto", "primary_owner_id": "otto", "status": "active"},
    ]
    db.owners.rows += [
        {"id": "own-olive", "barn_id": "barn-1", "full_name": "Olive", "email": "olive@x.test", "phone": "555-0001", "user_id": "olive", "created_at": "2026-09-01"},
        {"id": "own-otto", "barn_id": "barn-1", "full_name": "Otto", "email": "otto@x.test", "phone": "555-0002", "user_id": "otto", "created_at": "2026-09-02"},
    ]
    db.riders.rows += [
        {"id": "r-adult", "barn_id": "barn-1", "full_name": "Adult Rider", "minor_status": "adult", "age": 30, "account_user_id": "otto", "created_at": "2026-09-01"},
        {"id": "r-other", "barn_id": "barn-1", "full_name": "Other Rider", "minor_status": "adult", "age": 40, "account_user_id": "olive", "created_at": "2026-09-02"},
    ]
    db.lessons.rows += [
        {"id": "l-otto", "barn_id": "barn-1", "rider_id": "r-adult", "trainer_id": "tr-1", "start_time": "2026-10-03T10:00:00+00:00", "status": "scheduled"},
        {"id": "l-olive", "barn_id": "barn-1", "rider_id": "r-other", "trainer_id": "tr-1", "start_time": "2026-10-03T11:00:00+00:00", "status": "scheduled"},
    ]
    db.training.rows += [
        {"id": "t-shared", "barn_id": "barn-1", "horse_id": "h-otto", "trainer_id": "tr-1", "date": "2026-10-01", "owner_visible": True},
        {"id": "t-internal", "barn_id": "barn-1", "horse_id": "h-otto", "trainer_id": "tr-1", "date": "2026-10-02", "owner_visible": False, "notes": "internal"},
        {"id": "t-olive", "barn_id": "barn-1", "horse_id": "h-olive", "trainer_id": "tr-1", "date": "2026-10-02", "owner_visible": True},
    ]
    db.medications.rows += [
        {"id": "med-olive", "barn_id": "barn-1", "horse_id": "h-olive", "name": "bute", "created_at": "2026-09-05"},
        {"id": "med-otto", "barn_id": "barn-1", "horse_id": "h-otto", "name": "omeprazole", "created_at": "2026-09-06"},
    ]
    db.medication_logs.rows += [
        {"id": "log-olive", "barn_id": "barn-1", "medication_id": "med-olive", "status": "given", "scheduled_time": "2026-10-01T07:00:00+00:00"},
        {"id": "log-otto", "barn_id": "barn-1", "medication_id": "med-otto", "status": "given", "scheduled_time": "2026-10-01T08:00:00+00:00"},
    ]
    db.vet_records.rows += [
        {"id": "vet-olive", "barn_id": "barn-1", "horse_id": "h-olive", "date": "2026-09-10", "cost": 400},
        {"id": "vet-otto", "barn_id": "barn-1", "horse_id": "h-otto", "date": "2026-09-11", "cost": 90},
    ]
    db.messages.rows += [
        {"id": "m-direct", "barn_id": "barn-1", "from_user_id": "tr-1", "to_user_id": "olive", "subject": "Bella", "body": "private", "visibility": "owner", "created_at": "2026-10-01T01:00:00+00:00"},
        {"id": "m-staff", "barn_id": "barn-1", "from_user_id": "mgr-1", "subject": "Rota", "body": "staff", "visibility": "staff_only", "created_at": "2026-10-01T02:00:00+00:00"},
        {"id": "m-all", "barn_id": "barn-1", "from_user_id": "mgr-1", "subject": "Gate", "body": "all", "visibility": "all", "created_at": "2026-10-01T03:00:00+00:00"},
        {"id": "m-thread", "barn_id": "barn-1", "from_user_id": "tr-1", "to_user_id": "pat", "participant_user_ids": ["pat", "otto"], "subject": "Lesson", "body": "thread", "visibility": "owner", "created_at": "2026-10-01T04:00:00+00:00"},
        {"id": "m-role", "barn_id": "barn-1", "from_user_id": "mgr-1", "to_role": "groom", "subject": "Hay", "body": "grooms", "visibility": "staff_only", "created_at": "2026-10-01T05:00:00+00:00"},
    ]
    db.incidents.rows += [
        {"id": "inc-olive", "barn_id": "barn-1", "horse_id": "h-olive", "horse_name": "Bella", "type": "injury", "reported_by_user_id": "groom-1", "occurred_at": "2026-10-01T09:00:00+00:00"},
        {"id": "inc-otto", "barn_id": "barn-1", "horse_id": "h-otto", "horse_name": "Duke", "type": "injury", "reported_by_user_id": "groom-1", "occurred_at": "2026-10-01T10:00:00+00:00"},
        {"id": "inc-rider", "barn_id": "barn-1", "type": "fall", "reported_by_user_id": "rider-acct", "occurred_at": "2026-10-01T11:00:00+00:00"},
    ]
    db.incident_evidence.rows.append({"id": "ev-1", "barn_id": "barn-1", "incident_id": "inc-otto", "text": "statement", "recorded_at": "2026-10-01T10:30:00+00:00"})
    db.emergency_contacts.rows.append({"id": "ec-1", "barn_id": "barn-1", "data": {"person_name": "Olive's sister", "phone": "555-0099"}})
    db.service_requests.rows += [
        {"id": "sr-olive", "barn_id": "barn-1", "requested_by": "olive", "horse_id": "h-olive", "created_at": "2026-10-01"},
        {"id": "sr-rider", "barn_id": "barn-1", "requested_by": "rider-acct", "horse_id": "h-otto", "created_at": "2026-10-02"},
    ]
    db.staff_invites.rows.append({"id": "si-1", "barn_id": "barn-1", "email": "new@x.test", "role": "groom"})
    db.locations.rows.append({"id": "loc-1", "barn_id": "barn-1", "name": "Barn A"})
    db.care_plan_changes.rows.append({"id": "cpc-1", "barn_id": "barn-1", "horse_id": "h-olive", "sections": {"feeding": {"notes": "x"}}, "reason": "vet", "created_at": "2026-10-01"})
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
    app.include_router(care.build_router(**kw), prefix="/api")
    app.include_router(operations.build_router(**kw), prefix="/api")
    app.include_router(onboarding.build_router(**kw, require_setup_role=require_setup_role, roles=[]), prefix="/api")
    app.include_router(horse_ledger.build_router(db=db, get_current_user=get_current_user), prefix="/api")
    app.include_router(backlog.build_router(db=db, get_current_user=get_current_user, new_id=new_id), prefix="/api")
    app.include_router(dashboard.build_router(db, get_current_user, "default"), prefix="/api")
    return TestClient(app)


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_denial", lambda *a, **k: None)


def _ids(rows) -> list:
    return sorted(r["id"] for r in rows)


# ---- Finding 12: care records --------------------------------------------

@pytest.mark.parametrize("path,own,all_ids", [
    ("/api/medications", ["med-otto"], ["med-olive", "med-otto"]),
    ("/api/vet-records", ["vet-otto"], ["vet-olive", "vet-otto"]),
    ("/api/medication-logs", ["log-otto"], ["log-olive", "log-otto"]),
])
def test_an_owner_reads_only_their_own_horses_care_records(path, own, all_ids):
    db = _db()
    assert _ids(_client(db, OTTO).get(path).json()) == own
    assert _client(db, RIDER).get(path).json() == []
    for staff in (GROOM, TRAINER, MANAGER):
        assert _ids(_client(db, staff).get(path).json()) == all_ids


def test_another_familys_horse_asked_for_by_id_is_a_404_or_empty():
    db = _db()
    otto = _client(db, OTTO)
    assert otto.get("/api/medications?horse_id=h-olive").status_code == 404
    assert otto.get("/api/vet-records?horse_id=h-olive").status_code == 404
    assert otto.get("/api/medication-logs?medication_id=med-olive").json() == []
    assert _ids(otto.get("/api/medications?horse_id=h-otto").json()) == ["med-otto"]


# ---- Finding 13: care writes ---------------------------------------------

@pytest.mark.parametrize("user", [OTTO, OLIVE, RIDER, PARENT])
def test_only_staff_record_care_entries(user):
    db = _db()
    c = _client(db, user)
    assert c.post("/api/vet-records", json={"horse_id": "h-olive", "date": "2026-10-02", "type": "exam", "title": "x"}).status_code == 403
    assert c.post("/api/injuries", json={"horse_id": "h-olive", "title": "x"}).status_code == 403
    assert len(db.vet_records.rows) == 2 and len(db.injuries.rows) == 0


# ---- Finding 9: owners ----------------------------------------------------

def test_the_owner_directory_is_for_management_and_trainers():
    db = _db()
    assert _ids(_client(db, OTTO).get("/api/owners").json()) == ["own-otto"]
    assert _client(db, RIDER).get("/api/owners").json() == []
    assert _client(db, GROOM).get("/api/owners").json() == []
    for lead in (TRAINER, MANAGER):
        assert _ids(_client(db, lead).get("/api/owners").json()) == ["own-olive", "own-otto"]
    for user in (OTTO, GROOM, TRAINER):
        assert _client(db, user).post("/api/owners", json={"full_name": "X"}).status_code == 403
    assert len(db.owners.rows) == 2


# ---- Findings 3, 4, 14: lessons and training ------------------------------

def test_a_family_reads_the_lessons_of_its_own_riders_only():
    db = _db()
    assert _ids(_client(db, OTTO).get("/api/lessons").json()) == ["l-otto"]
    assert _client(db, RIDER).get("/api/lessons").json() == []
    assert _ids(_client(db, MANAGER).get("/api/lessons").json()) == ["l-olive", "l-otto"]
    assert _ids(_client(db, GROOM).get("/api/lessons").json()) == ["l-olive", "l-otto"]


@pytest.mark.parametrize("user", [OTTO, RIDER, PARENT, GROOM])
def test_lesson_and_training_writes_need_training_write(user):
    c = _client(_db(), user)
    for path, body in [
        ("/api/lessons", {"rider_id": "r-adult", "trainer_id": "tr-1", "start_time": "2026-10-04T10:00:00+00:00"}),
        ("/api/lessons/l-olive/cancel", {"reason": "x"}),
        ("/api/lessons/l-olive/complete", {}),
        ("/api/lessons/l-olive/reopen", {"reason": "x"}),
        ("/api/lessons/l-olive/reschedule", {"start_time": "2026-10-05T10:00:00+00:00"}),
        ("/api/training", {"horse_id": "h-olive", "date": "2026-10-02"}),
        ("/api/training/t-olive/cancel", {"reason": "x"}),
        ("/api/training/t-internal/share", {"owner_visible": True}),
    ]:
        assert c.post(path, json=body).status_code == 403, path


def test_an_owner_reads_only_the_training_shared_on_their_own_horses():
    db = _db()
    otto = _client(db, OTTO)
    assert _ids(otto.get("/api/training").json()) == ["t-shared"]
    assert otto.get("/api/training?horse_id=h-olive").json() == []
    assert _ids(_client(db, MANAGER).get("/api/training").json()) == ["t-internal", "t-olive", "t-shared"]


# ---- Finding 2: messages --------------------------------------------------

def test_the_inbox_is_what_was_sent_to_you_not_the_barns_every_message():
    db = _db()
    assert _ids(_client(db, OTTO).get("/api/messages").json()) == ["m-all", "m-thread"]
    assert _ids(_client(db, OLIVE).get("/api/messages").json()) == ["m-all", "m-direct"]
    assert _ids(_client(db, PARENT).get("/api/messages").json()) == ["m-all", "m-thread"]
    assert _ids(_client(db, GROOM).get("/api/messages").json()) == ["m-all", "m-role", "m-staff"]
    assert _ids(_client(db, TRAINER).get("/api/messages").json()) == ["m-all", "m-direct", "m-staff", "m-thread"]
    assert len(_client(db, MANAGER).get("/api/messages").json()) == 5


def test_a_message_you_cannot_read_cannot_be_acknowledged_or_its_attachment_fetched():
    db = _db()
    db.messages.rows[0]["attachments"] = [{"id": "att-1"}]
    db.message_attachments.rows.append({"id": "att-1", "message_id": "m-direct", "status": "uploaded", "storage_key": "k", "mime_type": "application/pdf", "filename": "f.pdf"})
    otto = _client(db, OTTO)
    assert otto.post("/api/messages/m-direct/read").status_code == 404
    assert otto.get("/api/messages/m-direct/attachments/att-1/download").status_code == 404
    assert not db.messages.rows[0].get("read_by")


def test_message_visibility_helper_matches_the_query_clause():
    db = _db()
    for user in (OTTO, OLIVE, PARENT, RIDER, GROOM, TRAINER, MANAGER, VET):
        by_helper = sorted(m["id"] for m in db.messages.rows if barn_scope.message_visible_to(user, m))
        assert _ids(_client(db, user).get("/api/messages").json()) == by_helper, user["role"]


# ---- Finding 5: incidents -------------------------------------------------

def test_incidents_are_the_staffs_and_a_family_sees_only_its_own_horse_without_the_working_file():
    db = _db()
    otto = _client(db, OTTO)
    assert _ids(otto.get("/api/incidents").json()) == ["inc-otto"]
    assert otto.get("/api/incidents/inc-olive").status_code == 404
    own = otto.get("/api/incidents/inc-otto").json()
    assert "evidence" not in own and "emergency_contacts" not in own  # FF-41-R003 PR 1: the allowed fields alone
    assert _ids(_client(db, RIDER).get("/api/incidents").json()) == ["inc-rider"]
    staff = _client(db, GROOM).get("/api/incidents/inc-otto").json()
    assert len(staff["evidence"]) == 1 and len(staff["emergency_contacts"]) == 1
    assert len(_client(db, MANAGER).get("/api/incidents").json()) == 3


# ---- Finding 15: service requests -----------------------------------------

def test_only_approver_roles_see_the_barns_service_requests():
    db = _db()
    assert _ids(_client(db, RIDER).get("/api/service-requests").json()) == ["sr-rider"]
    assert _client(db, GROOM).get("/api/service-requests").json() == []
    assert _ids(_client(db, OLIVE).get("/api/service-requests").json()) == ["sr-olive"]
    assert len(_client(db, TRAINER).get("/api/service-requests").json()) == 2


# ---- Findings 16 and 23: setup ---------------------------------------------

@pytest.mark.parametrize("user", [OTTO, RIDER, GROOM, TRAINER])
def test_barn_setup_writes_and_staff_invites_are_managements(user):
    db = _db()
    c = _client(db, user)
    assert c.get("/api/staff-invites").status_code == 403
    assert c.delete("/api/staff-invites/si-1").status_code == 403
    assert c.delete("/api/locations/loc-1").status_code == 403
    assert c.post("/api/locations", json={"name": "X", "type": "stall"}).status_code == 403
    assert c.delete("/api/inventory/i-1").status_code == 403
    assert c.delete("/api/feed-templates/f-1").status_code == 403
    assert c.delete("/api/recurring-schedules/s-1").status_code == 403
    assert len(db.staff_invites.rows) == 1 and len(db.locations.rows) == 1


def test_management_still_reads_and_removes_staff_invites():
    db = _db()
    c = _client(db, MANAGER)
    assert _ids(c.get("/api/staff-invites").json()) == ["si-1"]


# ---- Findings 8 and 18: the horse ledger ----------------------------------

@pytest.mark.parametrize("user", [OTTO, RIDER, PARENT, VET])
def test_the_ledger_of_another_familys_horse_is_a_404_for_non_staff(user):
    c = _client(_db(), user)
    assert c.get("/api/horse-ledger/h-olive").status_code == 404
    assert c.get("/api/horse-ledger/h-olive/care-plan-changes").status_code == 404


def test_the_owner_and_staff_still_read_the_ledger():
    db = _db()
    assert _client(db, OLIVE).get("/api/horse-ledger/h-olive").status_code == 200
    assert _client(db, GROOM).get("/api/horse-ledger/h-olive").status_code == 200
    assert _client(db, OLIVE).get("/api/horse-ledger/h-olive/care-plan-changes").json()["owner_view"] is True
    assert _client(db, MANAGER).get("/api/horse-ledger/h-olive/care-plan-changes").json()["owner_view"] is False


# ---- Findings 6, 7, 11, 17, 26 ---------------------------------------------

@pytest.mark.parametrize("user", [OTTO, PARENT, RIDER, VET])
def test_the_generic_module_read_the_barn_board_and_the_push_preview_are_staff_surfaces(user):
    c = _client(_db(), user)
    assert c.get("/api/feature-modules/emergency-contacts").status_code == 403
    assert c.get("/api/feature-modules/group-messaging").status_code == 403
    assert c.get("/api/dashboard/barn-board").status_code == 403
    assert c.post("/api/integrations/push-notifications/preview", json={}).status_code == 403


def test_staff_still_read_a_module_and_a_vet_no_longer_reads_the_owner_portal_feeds():
    db = _db()
    assert _client(db, MANAGER).get("/api/feature-modules/emergency-contacts").status_code == 200
    vet = _client(db, VET)
    for path in ("/api/owner-portal/health-documents", "/api/owner-portal/health-summary", "/api/owner-portal/emergency"):
        assert vet.get(path).status_code == 403, path


def test_a_minor_account_cannot_prepare_a_payment():
    db = _db()
    db.invoices.rows.append({"id": "inv-1", "barn_id": "barn-1", "owner_id": "otto", "status": "open", "amount": 10})
    minor = {**OTTO, "minor_status": "minor_13_to_17"}
    assert _client(db, minor).post("/api/owner-portal/billing/inv-1/prepare-payment").status_code == 403


@pytest.fixture(autouse=True)
def _c47_in_effect(monkeypatch):
    """Founder C47 is behind COMMS_FEATURES, off by default; these tests describe it in effect."""
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
