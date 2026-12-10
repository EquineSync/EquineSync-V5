"""Only the current staff member can reopen their completion queue key for the bound task."""
from test_input_recovery import client, config, open_draft


def test_task_completion_key_is_distinct_for_each_task_and_actor_and_requires_current_scope(config):
    app, db, actor = client()
    db.tasks.rows.extend([{"id": task, "barn_id": "barn", "tenant_id": "default"} for task in ("task-a", "task-b")])
    descriptor = {"adapter": "care_editor_task_completion_queue", "subject_id": "task-a",
                  "source_version": "everyday-editor:v1"}
    first = open_draft(app, **descriptor)
    assert open_draft(app, **descriptor, draft_id=first["draft_id"])["key_b64"] == first["key_b64"]
    other = open_draft(app, **{**descriptor, "subject_id": "task-b"})
    assert other["key_b64"] != first["key_b64"]
    actor["id"] = "staff-b"
    assert app.post("/api/recovery-drafts/open", json={**descriptor, "draft_id": first["draft_id"]}).status_code == 404
    actor["id"] = "manager"
    actor["barn_id"] = "other-barn"
    assert app.post("/api/recovery-drafts/open", json=descriptor).status_code == 404
    actor["barn_id"] = "barn"
    actor["role"] = "rider"
    assert app.post("/api/recovery-drafts/open", json=descriptor).status_code == 403
