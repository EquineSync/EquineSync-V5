"""Role-scoping audit, batch 3 (2 Oct 2026): the task engine routes.

None of them checked a role. The task board is the staff's; templates,
reassignment and materialising are management's or a trainer's; a horse's
timeline is the owner view of your own horse for anyone who is not staff.
"""
from __future__ import annotations

import ast
import os
import sys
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
import task_engine  # noqa: E402


def _u(uid: str, role: str) -> Dict[str, Any]:
    return {"id": uid, "role": role, "barn_id": "barn-1", "email": f"{uid}@x.test", "full_name": uid}


OLIVE, OTTO, RIDER, PARENT = _u("olive", "horse_owner"), _u("otto", "horse_owner"), _u("rider-acct", "rider"), _u("pat", "parent")
GROOM, TRAINER, MANAGER = _u("groom-1", "groom"), _u("tr-1", "trainer"), _u("mgr-1", "barn_manager")


def _db() -> _RichDB:
    db = _RichDB()
    db.horses.rows.append({"id": "h-olive", "barn_id": "barn-1", "name": "Bella", "owner_id": "olive", "primary_owner_id": "olive"})
    db.task_events.rows += [
        {"id": "e-staff", "tenant_id": task_engine.DEFAULT_TENANT_ID, "barn_id": "barn-1", "subject_horse_ids": ["h-olive"],
         "event_type": "internal.note", "category": "internal", "actor_user_id": "groom-1", "occurred_at": "2026-10-01T09:00:00+00:00"},
    ]
    return db


def _client(db: _RichDB, user: Dict[str, Any], monkeypatch) -> TestClient:
    async def get_current_user():
        return dict(user)

    async def barn(_db, _user, account_id=None):
        return "barn-1"
    monkeypatch.setattr(task_engine, "resolve_read_facility_barn_id", barn)
    app = FastAPI()
    app.include_router(task_engine.build_router(db, get_current_user), prefix="/api")
    return TestClient(app)


READS = [
    "/api/tasks", "/api/tasks/today", "/api/tasks/conflicts",
    "/api/task-templates", "/api/tasks/analytics/summary",
    "/api/tasks/t-1/completion-receipts/receipt-1",
    "/api/tasks/t-1/void-receipts/operation-1",
]


@pytest.mark.parametrize("user", [OLIVE, RIDER, PARENT])
def test_the_task_board_is_refused_to_anyone_who_is_not_staff(user, monkeypatch):
    c = _client(_db(), user, monkeypatch)
    for path in READS:
        assert c.get(path).status_code == 403, path
    assert c.post("/api/tasks/t-1/complete", json={"client_completion_id": "completion-1"}).status_code == 403
    assert c.post("/api/tasks/t-1/skip", json={"client_completion_id": "completion-2"}).status_code == 403
    assert c.post("/api/tasks/t-1/void", json={"reason": "x"}).status_code == 403
    assert c.post("/api/tasks/bulk-complete", json={"items": []}).status_code == 403
    assert c.post("/api/tasks/materialize").status_code == 403
    assert c.delete("/api/task-templates/tpl-1").status_code == 403
    assert c.get("/api/staff/groom-1/activity").status_code == 403


def test_templates_reassignment_and_materialising_are_for_management_or_a_trainer(monkeypatch):
    groom = _client(_db(), GROOM, monkeypatch)
    assert groom.delete("/api/task-templates/tpl-1").status_code == 403
    assert groom.post("/api/tasks/t-1/reassign", json={"assignee_user_id": "groom-1"}).status_code == 403
    assert groom.post("/api/tasks/materialize").status_code == 403
    assert groom.get("/api/staff/tr-1/activity").status_code == 403
    assert groom.get("/api/staff/groom-1/activity").status_code == 200
    assert _client(_db(), MANAGER, monkeypatch).get("/api/staff/groom-1/activity").status_code == 200


def test_a_horse_timeline_is_the_owner_view_of_your_own_horse(monkeypatch):
    db = _db()
    for stranger in (OTTO, RIDER, PARENT):
        assert _client(db, stranger, monkeypatch).get("/api/horses/h-olive/timeline").status_code == 404
    assert _client(db, OLIVE, monkeypatch).get("/api/horses/h-olive/timeline").json() == {"items": []}
    assert len(_client(db, GROOM, monkeypatch).get("/api/horses/h-olive/timeline").json()["items"]) == 1


def test_every_task_route_carries_a_gate():
    module = ast.parse((BACKEND / "task_engine.py").read_text())
    router = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "build_router")
    handlers = [node for node in router.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
        isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
        and isinstance(decorator.func.value, ast.Name) and decorator.func.value.id == "router"
        for decorator in node.decorator_list
    )]
    # Every handler must carry its own gate. A second gate on one route cannot
    # compensate for a missing gate elsewhere; adding a guarded route is valid.
    assert handlers, "The task router must expose guarded handlers"
    ungated = [handler.name for handler in handlers if not any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name) and node.func.value.id == "barn_scope"
        and node.func.attr in {"require_barn_staff", "require_barn_lead", "is_barn_staff"}
        for node in ast.walk(handler)
    )]
    assert not ungated, f"Task routes without explicit role gates: {ungated}"
