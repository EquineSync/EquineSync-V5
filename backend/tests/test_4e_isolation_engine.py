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

from core.auth import create_token


def _iso_now():
    return datetime.now(timezone.utc).isoformat()


def _user_headers(db, *, barn_id, role="admin", email=None):
    user_id = f"phase4e_{barn_id}_{uuid.uuid4().hex}"
    db.users.insert_one(
        {
            "id": user_id,
            "email": email or f"{user_id}@example.test",
            "full_name": f"Phase 4E {barn_id}",
            "role": role,
            "barn_id": barn_id,
            "email_verified": True,
            "created_at": _iso_now(),
        }
    )
    return {"Authorization": f"Bearer {create_token(user_id, role, barn_id)}"}, user_id


def _headers(db, *, barn_id):
    headers, _user_id = _user_headers(db, barn_id=barn_id)
    return headers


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


def _insert_ci_horse_pair(db, *, owner_b_id=None):
    suffix = uuid.uuid4().hex
    a_id = f"phase4e_a_horse_{suffix}"
    b_id = f"phase4e_b_horse_{suffix}"
    db.horses.insert_many(
        [
            {
                "id": a_id,
                "barn_id": "primary",
                "name": f"Phase 4E A Horse {suffix}",
                "status": "active",
                "created_at": _iso_now(),
            },
            {
                "id": b_id,
                "barn_id": "phase4e_barn_b",
                "name": f"Phase 4E B Horse {suffix}",
                "status": "active",
                "owner_id": owner_b_id,
                "created_at": _iso_now(),
            },
        ]
    )
    return a_id, b_id


def _insert_ci_task_pair(db, *, a_horse=None, b_horse=None):
    suffix = uuid.uuid4().hex
    a_id = f"phase4e_a_task_{suffix}"
    b_id = f"phase4e_b_task_{suffix}"
    scheduled = datetime.now(timezone.utc).replace(
        hour=9, minute=0, second=0, microsecond=0
    )
    now = _iso_now()

    def task_doc(task_id, barn_id, title, horse_id=None):
        return {
            "id": task_id,
            "tenant_id": "default",
            "barn_id": barn_id,
            "template_id": None,
            "category": "custom",
            "title": title,
            "linked_horse_ids": [horse_id] if horse_id else [],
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
            task_doc(a_id, "primary", "Phase 4E A Task", a_horse),
            task_doc(b_id, "phase4e_barn_b", "Phase 4E B Task", b_horse),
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


def _insert_task_event(
    db, *, task_id, barn_id, event_type, horse_id, actor_user_id=None
):
    db.task_events.insert_one(
        {
            "id": f"phase4e_event_{uuid.uuid4().hex}",
            "tenant_id": "default",
            "barn_id": barn_id,
            "event_type": event_type,
            "task_id": task_id,
            "category": "vet",
            "actor_user_id": actor_user_id,
            "subject_horse_ids": [horse_id],
            "occurred_at": _iso_now(),
            "payload_snapshot": {"title": "Phase 4E event"},
        }
    )


# --------------------------------------------------------------------------
# Task templates
# --------------------------------------------------------------------------
def test_task_templates_list_isolation_both_directions(client, app_database):
    a_headers, b_headers = _ci_pair_headers(app_database)
    a_template, b_template = _insert_ci_template_pair(app_database)
    a_ids = {
        t["id"]
        for t in client.get("/api/task-templates", headers=a_headers).json()["items"]
    }
    b_ids = {
        t["id"]
        for t in client.get("/api/task-templates", headers=b_headers).json()["items"]
    }
    assert a_template in a_ids and b_template not in a_ids
    assert b_template in b_ids and a_template not in b_ids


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


def test_tasks_list_isolation_both_directions(client, app_database):
    a_headers, b_headers = _ci_pair_headers(app_database)
    a_task, b_task = _insert_ci_task_pair(app_database)
    # Scope to today's custom tasks so the unbounded list cap can't drop the
    # freshly-seeded task (cap is unrelated to barn isolation).
    s, e = _today_window()
    q = f"/api/tasks?category=custom&start={s}&end={e}&limit=1000"
    a_ids = {t["id"] for t in client.get(q, headers=a_headers).json()["items"]}
    b_ids = {t["id"] for t in client.get(q, headers=b_headers).json()["items"]}
    assert a_task in a_ids and b_task not in a_ids
    assert b_task in b_ids and a_task not in b_ids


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
def test_horse_timeline_cross_barn_returns_empty(client, app_database):
    a_headers, b_headers = _ci_pair_headers(app_database)
    a_horse, b_horse = _insert_ci_horse_pair(app_database)
    a_task, b_task = _insert_ci_task_pair(
        app_database, a_horse=a_horse, b_horse=b_horse
    )
    _insert_task_event(
        app_database,
        task_id=a_task,
        barn_id="primary",
        event_type="task.completed",
        horse_id=a_horse,
    )
    _insert_task_event(
        app_database,
        task_id=b_task,
        barn_id="phase4e_barn_b",
        event_type="task.completed",
        horse_id=b_horse,
    )
    # A querying B's horse timeline sees nothing (scoped to A's barn).
    assert (
        client.get(f"/api/horses/{b_horse}/timeline", headers=a_headers).json()["items"]
        == []
    )
    assert (
        client.get(f"/api/horses/{a_horse}/timeline", headers=b_headers).json()["items"]
        == []
    )


def test_staff_activity_cross_barn_returns_empty(client, app_database):
    a_headers = _headers(app_database, barn_id="primary")
    b_headers, b_user_id = _user_headers(app_database, barn_id="phase4e_barn_b")
    a_horse, b_horse = _insert_ci_horse_pair(app_database)
    a_task, b_task = _insert_ci_task_pair(
        app_database, a_horse=a_horse, b_horse=b_horse
    )
    _insert_task_event(
        app_database,
        task_id=b_task,
        barn_id="phase4e_barn_b",
        event_type="task.completed",
        horse_id=b_horse,
        actor_user_id=b_user_id,
    )
    _insert_task_event(
        app_database,
        task_id=a_task,
        barn_id="primary",
        event_type="task.completed",
        horse_id=a_horse,
        actor_user_id="phase4e_primary_actor",
    )
    # The B admin user (who acted in barn B during world build) has no events
    # in barn A's partition when queried by A's admin, and vice versa.
    assert (
        client.get(f"/api/staff/{b_user_id}/activity", headers=a_headers).json()[
            "items"
        ]
        == []
    )
    assert (
        client.get(
            "/api/staff/phase4e_primary_actor/activity", headers=b_headers
        ).json()["items"]
        == []
    )


# --------------------------------------------------------------------------
# Analytics rollup — completions counted per barn
# --------------------------------------------------------------------------
def test_analytics_summary_is_barn_scoped(client, app_database):
    a_headers, b_headers = _ci_pair_headers(app_database)
    a_task, b_task = _insert_ci_task_pair(app_database)
    # Compute the route's 7-day window before the calls so the DB equality check
    # matches the endpoint's `completed_at >= since` filter (default days=7).
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    a_an = client.get("/api/tasks/analytics/summary", headers=a_headers).json()
    b_an = client.get("/api/tasks/analytics/summary", headers=b_headers).json()

    def _expected(barn_id):
        return app_database.task_completions.count_documents(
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
    assert b_an["completions"] == _expected("phase4e_barn_b") >= 1


# --------------------------------------------------------------------------
# Owner digests — owner-keyed, must never surface another barn's horse
# --------------------------------------------------------------------------
def test_owner_digest_does_not_leak_other_barn_horse(client, app_database):
    b_owner_headers, b_owner_id = _user_headers(
        app_database,
        barn_id="phase4e_barn_b",
        role="horse_owner",
        email=f"phase4e_owner_{uuid.uuid4().hex}@example.test",
    )
    a_horse, b_horse = _insert_ci_horse_pair(app_database, owner_b_id=b_owner_id)
    a_task, b_task = _insert_ci_task_pair(
        app_database, a_horse=a_horse, b_horse=b_horse
    )
    a_horse_name = app_database.horses.find_one({"id": a_horse}, {"_id": 0, "name": 1})[
        "name"
    ]
    _insert_task_event(
        app_database,
        task_id=a_task,
        barn_id="primary",
        event_type="task.completed",
        horse_id=a_horse,
    )
    _insert_task_event(
        app_database,
        task_id=b_task,
        barn_id="phase4e_barn_b",
        event_type="task.completed",
        horse_id=b_horse,
    )
    r = client.post("/api/notifications/digest/preview", headers=b_owner_headers)
    assert r.status_code == 200
    # Whatever the B owner's digest contains, it must not mention an A horse.
    assert a_horse_name not in json.dumps(r.json())
