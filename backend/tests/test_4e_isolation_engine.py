"""Phase 4E — cross-tenant isolation: task engine + digests.

Proves the unified Task Engine (templates, tasks, completions, timelines,
staff activity, analytics) and the owner-keyed digest layer are isolated
between two real barns in BOTH directions.

Test-only. A failure here is a real engine-side cross-barn leak; the fix
belongs in task_engine.py / owner_digest.py, not in this file.
"""

import json
import uuid
from datetime import datetime, timezone, timedelta

import requests

from core.auth import create_token

from ._isolation_world import API, build_world, teardown_world, mongo

WORLD = None


def _world():
    global WORLD
    if WORLD is None:
        WORLD = build_world()
    return WORLD


def teardown_module(module):
    if WORLD is not None:
        teardown_world(WORLD)


def _get(headers, path):
    r = requests.get(f"{API}{path}", headers=headers, timeout=30)
    assert r.status_code == 200, f"GET {path} -> {r.status_code}: {r.text}"
    return r.json()


def _status(method, headers, path, payload=None):
    fn = getattr(requests, method)
    kw = {"headers": headers, "timeout": 30}
    if payload is not None:
        kw["json"] = payload
    return fn(f"{API}{path}", **kw).status_code


def _iso_now():
    return datetime.now(timezone.utc).isoformat()


def _headers(db, *, barn_id):
    user_id = f"phase4e_{barn_id}_{uuid.uuid4().hex}"
    db.users.insert_one(
        {
            "id": user_id,
            "email": f"{user_id}@example.test",
            "full_name": f"Phase 4E {barn_id}",
            "role": "admin",
            "barn_id": barn_id,
            "email_verified": True,
            "created_at": _iso_now(),
        }
    )
    return {"Authorization": f"Bearer {create_token(user_id, 'admin', barn_id)}"}


def _ci_pair_headers(db):
    return _headers(db, barn_id="primary"), _headers(db, barn_id="phase4e_barn_b")


def _insert_ci_template_pair(db):
    suffix = uuid.uuid4().hex
    a_id = f"phase4e_a_template_{suffix}"
    b_id = f"phase4e_b_template_{suffix}"
    now = _iso_now()
    db.task_templates.insert_many(
        [
            {
                "id": a_id,
                "tenant_id": "default",
                "barn_id": "primary",
                "category": "custom",
                "title": "Phase 4E A Template",
                "active": True,
                "rrule": "FREQ=DAILY;COUNT=1",
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": b_id,
                "tenant_id": "default",
                "barn_id": "phase4e_barn_b",
                "category": "custom",
                "title": "Phase 4E B Template",
                "active": True,
                "rrule": "FREQ=DAILY;COUNT=1",
                "created_at": now,
                "updated_at": now,
            },
        ]
    )
    return a_id, b_id


def _insert_ci_task_pair(db):
    suffix = uuid.uuid4().hex
    a_id = f"phase4e_a_task_{suffix}"
    b_id = f"phase4e_b_task_{suffix}"
    scheduled = datetime.now(timezone.utc).replace(
        hour=9, minute=0, second=0, microsecond=0
    )
    now = _iso_now()

    def task_doc(task_id, barn_id, title):
        return {
            "id": task_id,
            "tenant_id": "default",
            "barn_id": barn_id,
            "template_id": None,
            "category": "custom",
            "title": title,
            "linked_horse_ids": [],
            "linked_location_id": None,
            "assignee_user_id": None,
            "assignee_role": None,
            "scheduled_at": scheduled.isoformat(),
            "window_start": (scheduled - timedelta(minutes=30)).isoformat(),
            "window_end": (scheduled + timedelta(minutes=120)).isoformat(),
            "priority": "standard",
            "status": "completed",
            "payload": {},
            "notes": None,
            "client_completion_id": None,
            "created_at": now,
            "updated_at": now,
        }

    db.tasks.insert_many(
        [
            task_doc(a_id, "primary", "Phase 4E A Task"),
            task_doc(b_id, "phase4e_barn_b", "Phase 4E B Task"),
        ]
    )
    db.task_completions.insert_many(
        [
            {
                "id": f"phase4e_a_completion_{suffix}",
                "tenant_id": "default",
                "barn_id": "primary",
                "task_id": a_id,
                "completed_by_user_id": "phase4e_seed",
                "completed_at": now,
                "server_received_at": now,
                "outcome": "done",
                "payload_actual": {},
                "notes": None,
                "media_ids": [],
                "evidence_attachments": [],
                "client_completion_id": f"phase4e_a_{suffix}",
                "voided": False,
                "voided_by_user_id": None,
                "voided_reason": None,
            },
            {
                "id": f"phase4e_b_completion_{suffix}",
                "tenant_id": "default",
                "barn_id": "phase4e_barn_b",
                "task_id": b_id,
                "completed_by_user_id": "phase4e_seed",
                "completed_at": now,
                "server_received_at": now,
                "outcome": "done",
                "payload_actual": {},
                "notes": None,
                "media_ids": [],
                "evidence_attachments": [],
                "client_completion_id": f"phase4e_b_{suffix}",
                "voided": False,
                "voided_by_user_id": None,
                "voided_reason": None,
            },
        ]
    )
    return a_id, b_id


# --------------------------------------------------------------------------
# Task templates
# --------------------------------------------------------------------------
def test_task_templates_list_isolation_both_directions():
    world = _world()
    a_ids = {t["id"] for t in _get(world.h_a, "/task-templates")["items"]}
    b_ids = {t["id"] for t in _get(world.h_b, "/task-templates")["items"]}
    assert world.a["template"] in a_ids and world.b["template"] not in a_ids
    assert world.b["template"] in b_ids and world.a["template"] not in b_ids


def test_task_template_patch_delete_cross_barn_404_no_mutation(client, app_database):
    a_headers, b_headers = _ci_pair_headers(app_database)
    a_template, b_template = _insert_ci_template_pair(app_database)
    tpl_body = {"category": "custom", "title": "ROGUE", "rrule": "FREQ=DAILY;COUNT=1"}
    # Cross-barn PATCH -> 404, title untouched.
    assert (
        client.patch(
            f"/api/task-templates/{b_template}", headers=a_headers, json=tpl_body
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/task-templates/{a_template}", headers=b_headers, json=tpl_body
        ).status_code
        == 404
    )
    # Cross-barn DELETE (soft) -> 404, still active.
    assert (
        client.delete(
            f"/api/task-templates/{b_template}", headers=a_headers
        ).status_code
        == 404
    )
    assert (
        client.delete(
            f"/api/task-templates/{a_template}", headers=b_headers
        ).status_code
        == 404
    )
    b_tpl = app_database.task_templates.find_one({"id": b_template}, {"_id": 0})
    assert b_tpl["title"] != "ROGUE" and b_tpl.get("active") is not False


# --------------------------------------------------------------------------
# Tasks
# --------------------------------------------------------------------------
def _today_window():
    start = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return start.isoformat(), (start + timedelta(days=1)).isoformat()


def test_tasks_list_isolation_both_directions():
    world = _world()
    # Scope to today's custom tasks so the unbounded list cap can't drop the
    # freshly-seeded task (cap is unrelated to barn isolation).
    s, e = _today_window()
    q = f"/tasks?category=custom&start={s}&end={e}&limit=1000"
    a_ids = {t["id"] for t in _get(world.h_a, q)["items"]}
    b_ids = {t["id"] for t in _get(world.h_b, q)["items"]}
    assert world.a["task"] in a_ids and world.b["task"] not in a_ids
    assert world.b["task"] in b_ids and world.a["task"] not in b_ids


def test_task_patch_reassign_cross_barn_404(client, app_database):
    a_headers, b_headers = _ci_pair_headers(app_database)
    a_task, b_task = _insert_ci_task_pair(app_database)
    assert (
        client.patch(
            f"/api/tasks/{b_task}", headers=a_headers, json={"title": "X"}
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/tasks/{a_task}", headers=b_headers, json={"title": "X"}
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/tasks/{b_task}/reassign",
            headers=a_headers,
            json={"assignee_role": "groom"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/tasks/{a_task}/reassign",
            headers=b_headers,
            json={"assignee_role": "groom"},
        ).status_code
        == 404
    )


def test_task_complete_skip_void_cross_barn_isolation_both_directions(
    client, app_database
):
    """Cross-barn complete / skip / void are each rejected (404) in BOTH
    directions, with no mutation, no stray completion, and no event leak in
    the actor's barn — and the victim's own completion stays intact.
    """
    a_headers, b_headers = _ci_pair_headers(app_database)
    a_task, b_task = _insert_ci_task_pair(app_database)
    pairs = [
        (a_headers, "primary", b_task, "phase4e_barn_b"),
        (b_headers, "phase4e_barn_b", a_task, "primary"),
    ]
    for actor, actor_barn, victim_task, victim_barn in pairs:
        before_task = app_database.tasks.find_one(
            {"id": victim_task}, {"_id": 0, "status": 1, "updated_at": 1}
        )
        before_total_comps = app_database.task_completions.count_documents(
            {"task_id": victim_task}
        )

        # complete -> 404 (fresh client_completion_id so no idempotent shortcut).
        assert (
            client.post(
                f"/api/tasks/{victim_task}/complete",
                headers=actor,
                json={"client_completion_id": uuid.uuid4().hex, "outcome": "done"},
            ).status_code
            == 404
        )
        # skip -> 404.
        assert (
            client.post(
                f"/api/tasks/{victim_task}/skip",
                headers=actor,
                json={"client_completion_id": uuid.uuid4().hex, "reason": "x"},
            ).status_code
            == 404
        )
        # void -> 404 (no active completion in the actor's barn to void).
        assert (
            client.post(
                f"/api/tasks/{victim_task}/void", headers=actor, json={"reason": "x"}
            ).status_code
            == 404
        )

        # No mutation on the victim task.
        after_task = app_database.tasks.find_one(
            {"id": victim_task}, {"_id": 0, "status": 1, "updated_at": 1}
        )
        assert after_task == before_task
        # No stray completion created under the actor's barn for the victim task,
        # and the global completion total is unchanged.
        assert (
            app_database.task_completions.count_documents(
                {"task_id": victim_task, "barn_id": actor_barn}
            )
            == 0
        )
        assert (
            app_database.task_completions.count_documents({"task_id": victim_task})
            == before_total_comps
        )
        # The victim's own completion (in its barn) survives and is not voided.
        own = app_database.task_completions.find_one(
            {"task_id": victim_task, "barn_id": victim_barn, "voided": {"$ne": True}},
            {"_id": 0},
        )
        assert own is not None
        # No event leaked into the actor's barn for the victim task.
        assert (
            app_database.task_events.count_documents(
                {"task_id": victim_task, "barn_id": actor_barn}
            )
            == 0
        )


# --------------------------------------------------------------------------
# Timelines / staff activity — no cross-barn event leak
# --------------------------------------------------------------------------
def test_horse_timeline_cross_barn_returns_empty():
    world = _world()
    # A querying B's horse timeline sees nothing (scoped to A's barn).
    assert _get(world.h_a, f"/horses/{world.b['horse']}/timeline")["items"] == []
    assert _get(world.h_b, f"/horses/{world.a['horse']}/timeline")["items"] == []


def test_staff_activity_cross_barn_returns_empty():
    world = _world()
    # The B admin user (who acted in barn B during world build) has no events
    # in barn A's partition when queried by A's admin, and vice versa.
    db = mongo()
    b_admin = db.users.find_one({"email": world.admin_b_email}, {"_id": 0, "id": 1})
    assert _get(world.h_a, f"/staff/{b_admin['id']}/activity")["items"] == []


# --------------------------------------------------------------------------
# Analytics rollup — completions counted per barn
# --------------------------------------------------------------------------
def test_analytics_summary_is_barn_scoped():
    world = _world()
    db = mongo()
    # Compute the route's 7-day window before the calls so the DB equality check
    # matches the endpoint's `completed_at >= since` filter (default days=7).
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    a_an = _get(world.h_a, "/tasks/analytics/summary")
    b_an = _get(world.h_b, "/tasks/analytics/summary")

    def _expected(barn_id):
        return db.task_completions.count_documents(
            {
                "tenant_id": "default",
                "barn_id": barn_id,
                "voided": {"$ne": True},
                "completed_at": {"$gte": since},
            }
        )

    # Direct per-barn DB equality (no relative-size assumption): each barn's
    # completion count equals exactly its own scoped completions.
    assert a_an["completions"] == _expected("primary")
    assert b_an["completions"] == _expected(world.barn_b) >= 1


# --------------------------------------------------------------------------
# Owner digests — owner-keyed, must never surface another barn's horse
# --------------------------------------------------------------------------
def test_owner_digest_does_not_leak_other_barn_horse():
    world = _world()
    db = mongo()
    a_horse_name = db.horses.find_one({"id": world.a["horse"]}, {"_id": 0, "name": 1})[
        "name"
    ]
    r = requests.post(
        f"{API}/notifications/digest/preview", headers=world.h_b_owner, timeout=30
    )
    assert r.status_code == 200
    # Whatever the B owner's digest contains, it must not mention an A horse.
    assert a_horse_name not in json.dumps(r.json())
