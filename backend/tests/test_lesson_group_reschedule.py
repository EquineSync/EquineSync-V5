"""R003 joined lessons keep their published group occurrence, through existing move APIs.

Real app/MongoDB. Ordinary imported group booleans do not identify
R003 membership and keep their existing individual reschedule behavior.
"""
from datetime import timedelta
import pytest
import test_lesson_group_openings as gt

db = gt.db
_dates_now = gt._dates_now


def _booked(client):
    opening = gt.ok(gt.make_group(client))
    joined = gt.ok(gt.join(client, opening, rid="fixed-group-join"))
    return opening, joined


def _snapshot(db, lesson_id):
    return (db.lessons.find_one({"id": lesson_id}),
            db.lesson_group_join_receipts.find_one({"request_id": "fixed-group-join"}))


def _unchanged(db, lesson_id, before):
    assert _snapshot(db, lesson_id) == before
    assert db.lessons.count_documents({}) == 1
    assert db.lesson_group_join_receipts.count_documents({}) == 1
    assert db.lesson_training_events.count_documents({"record_id": lesson_id, "event_type": "lesson.rescheduled"}) == 0
    assert db.audit_log.count_documents({"resource_id": lesson_id, "action": "lesson.rescheduled"}) == 0


@pytest.mark.parametrize("change", ["time", "date", "duration", "past"])
def test_a_joined_group_lesson_cannot_be_moved_individually(client, db, change):
    opening, joined = _booked(client)
    before = _snapshot(db, joined["lesson_id"])
    shown = gt.dates(client)
    day = gt.DAY3 + timedelta(weeks=1) if change == "date" else gt.DAY3
    if change == "past":
        day = gt.DAY3 - timedelta(weeks=1)
    body = {"start_time": gt.slot(day=day, at="12:00" if change == "time" else "10:00"),
            "duration_min": 30 if change == "duration" else 45,
            "reason": "Review regression"}
    response = client.post(f"/api/lessons/{joined['lesson_id']}/reschedule", headers=gt.h("trainer_g"), json=body)
    assert response.status_code == 409, response.text
    assert response.json().get("detail") == "This booking belongs to a group lesson and cannot be moved individually.", response.text
    _unchanged(db, joined["lesson_id"], before)
    assert gt.dates(client) == shown
    assert gt.ok(gt.join(client, opening, rid="fixed-group-join")) == joined


def test_a_joined_group_identity_stays_fixed_when_the_group_switch_is_off(client, db, monkeypatch):
    _, joined = _booked(client)
    before = _snapshot(db, joined["lesson_id"])
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    response = client.post(f"/api/lessons/{joined['lesson_id']}/reschedule", headers=gt.h("trainer_g"),
                           json={"start_time": gt.slot(at="12:00"), "duration_min": 45})
    assert response.status_code == 409 and response.json().get("detail") == "This booking belongs to a group lesson and cannot be moved individually.", response.text
    _unchanged(db, joined["lesson_id"], before)


def test_the_editor_rejects_a_group_move_without_leaving_a_pending_command(client, db):
    from core.editor_commands import COLLECTION
    _, joined = _booked(client)
    lesson_id = joined["lesson_id"]
    before = _snapshot(db, lesson_id)
    params = {"subject_id": lesson_id + ":reschedule", "record_id": lesson_id}
    source = gt.ok(client.get("/api/editor-sources/lesson_action", headers=gt.h("trainer_g"), params=params))
    response = client.post("/api/editor-commands/lesson_action/reschedule", headers=gt.h("trainer_g"), json={
        "request_id": "fixed-group-editor", "base_version": source["source_version"],
        "context": {**params, "source_version": "everyday-editor:v1"},
        "data": {"target_id": lesson_id, "payload": {"start_time": gt.slot(at="12:00"), "duration_min": 45,
                                                      "reason": "Review regression"}}})
    assert response.status_code == 409 and gt.code(response) == "editor_command_rejected", response.text
    assert "cannot be moved individually" in response.text
    assert (db[COLLECTION].find_one({"request_id": "fixed-group-editor"}) or {}).get("state") != "pending"
    _unchanged(db, lesson_id, before)


def test_an_import_style_group_boolean_without_r003_identity_keeps_private_move_behavior(client, db):
    made = gt.ok(client.post("/api/lessons", headers=gt.h("trainer_g"), json={
        "rider_id": "r_a", "trainer_id": "trainer_g", "start_time": gt.slot(), "duration_min": 45}))
    # Calendar import can record this legacy boolean without any R003 opening/date identity.
    db.lessons.update_one({"id": made["id"]}, {"$set": {"group": True}})
    response = client.post(f"/api/lessons/{made['id']}/reschedule", headers=gt.h("trainer_g"),
                           json={"start_time": gt.slot(at="12:00"), "duration_min": 45})
    assert response.status_code == 200, response.text
    stored = db.lessons.find_one({"id": made["id"]})
    assert stored["start_time"] == gt.slot(at="12:00") and stored["group"] is True
    assert "group_opening_id" not in stored and "group_date" not in stored
    assert db.lesson_group_join_receipts.count_documents({}) == 0



def test_an_ai_proposal_cannot_individually_move_a_joined_group_lesson_at_the_writer(client, db, monkeypatch):
    """The real AI apply callback skips the manual preflight and reaches the shared move writer."""
    monkeypatch.setenv("AI_FEATURES", "assistant_lesson_schedule")
    opening, joined = _booked(client)
    lesson_id = joined["lesson_id"]
    before = _snapshot(db, lesson_id)
    shown = gt.dates(client)
    # A retained synthetic extraction is fixture input, as in test_lesson_schedule_apply.setup.
    # No upload, extraction, model, provider or draft-generation endpoint is called.
    source_id, job_id = "fixed-group-ai-source", "fixed-group-ai-job"
    source_hash = "a" * 64
    db.ai_draft_sources.insert_one({
        "id": source_id, "user_id": "trainer_g", "barn_id": gt.BARN,
        "source_type": "lesson_schedule", "sha256": source_hash, "status": "uploaded"})
    db.ai_draft_jobs.insert_one({
        "id": job_id, "user_id": "trainer_g", "barn_id": gt.BARN,
        "source_type": "lesson_schedule", "source_id": source_id,
        "source_sha256": source_hash, "status": "draft_ready",
        "draft_result": {"draft_schedule_candidates": [
            {"date": gt.DAY3.isoformat(), "start_time": "12:00", "duration": 45}]}})
    selection = {
        "job_id": job_id, "lesson_id": lesson_id, "candidate_index": 0,
        "proposed_date": gt.DAY3.isoformat(), "proposed_time": "12:00", "duration_min": 45,
        "arena_name": "Indoor", "reason": "Review the individual move guard."}
    root = "/api/lesson-change-proposals"
    headers = gt.h("trainer_g")
    context = gt.ok(client.post(root + "/context", headers=headers, json=selection))
    assert context["blockers"] == ["scheduling_agreement_required"], context
    proposal = gt.ok(client.post(root + "/confirm", headers=headers, json={
        **selection, "request_id": "fixed-group-ai-move", "confirm_review": True,
        "expected_output_version": context["output_version"], "context_version": context["context_version"]}), 201)
    assert proposal["state"] == "held_for_agreement", proposal
    ready = gt.ok(client.get(f"{root}/{proposal['id']}/apply", headers=headers))
    # No upstream conflict refusal can masquerade as the defensive writer guard.
    # This preserves the deliberately limited proposal/context behavior for this slice.
    assert ready["can_apply"] is True and ready["blockers"] == [], ready
    refused = client.post(f"{root}/{proposal['id']}/apply", headers=headers,
                          json={"context_version": ready["context_version"], "confirm_apply": True})
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == "This booking belongs to a group lesson and cannot be moved individually.", refused.text
    _unchanged(db, lesson_id, before)
    assert gt.dates(client) == shown
    assert gt.ok(gt.join(client, opening, rid="fixed-group-join")) == joined
    receipt = gt.ok(client.get(root + "/receipts/fixed-group-ai-move", headers=headers))
    assert receipt["state"] == "held_for_agreement" and receipt["calendar_changed"] is False, receipt
    assert not receipt.get("applied_at") and not receipt.get("applied_start_time"), receipt
