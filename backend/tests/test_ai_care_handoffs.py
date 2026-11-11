"""Actual owning route/command execution with transactional in-memory storage.

No server, MongoDB, provider, audio capture or end-to-end acceptance execution.
"""
import base64
import asyncio
from copy import deepcopy
import hashlib
import json
import socket

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import ai_care_handoffs as handoff, input_recovery
from core.ai_original_sources import seal
from routes.horse_ledger import build_router
from services.ai_draft_extractor import normalize_draft_payload
from test_ai_care_checklists import DB


@pytest.fixture
def setup(monkeypatch):
    connect = socket.socket.connect
    def deny_network(sock, address):
        if sock.family in {socket.AF_INET, socket.AF_INET6}:
            raise AssertionError("This care handoff unit fixture must not use network or MongoDB.")
        return connect(sock, address)
    monkeypatch.setattr(socket.socket, "connect", deny_network)
    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
    monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "unit")
    monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", "test-only-not-production-authority")
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"unit": base64.b64encode(bytes(32)).decode()}))
    db = DB(); user = {"id": "reviewer", "barn_id": "barn", "role": "barn_manager", "email_verified": True}
    db.users.rows = [deepcopy(user)]; db.barns.rows = [{"id": "barn", "status": "active"}]
    db.horses.rows = [{"id": "valencia", "name": "Valencia", "barn_id": "barn", "feed_plan": "2 flakes at morning feed"},
                      {"id": "clover", "name": "Clover", "barn_id": "barn"}]
    db.horse_care_profiles.rows = [{"horse_id": "valencia", "barn_id": "barn", "feeding": {"amount_value": 2, "amount_unit": "flakes"}}]
    text = "Fed Valencia and noticed missing blanket for Clover. Gave medication to Valencia."
    digest = hashlib.sha256(text.encode()).hexdigest()
    source = {"id": "source", "user_id": user["id"], "barn_id": "barn", "source_type": "voice_transcript", "mime_type": "text/plain",
              "sha256": digest, "byte_size": len(text.encode()), "status": "inline_ready"}
    source["inline_original"] = seal(source, "job", text); db.ai_draft_sources.rows = [source]
    db.ai_draft_jobs.rows = [{"id": "job", "user_id": user["id"], "barn_id": "barn", "source_id": "source", "source_sha256": digest,
        "source_type": "voice_transcript", "status": "draft_ready", "review_status": "pending_review",
        "draft_result": normalize_draft_payload({"draft_care_candidates": [
            {"kind": "feed_completed", "horse_name": "Valencia", "source_quote": "Fed Valencia"},
            {"kind": "observation", "horse_name": "Clover", "source_quote": "noticed missing blanket for Clover"},
            {"kind": "medication", "horse_name": "Valencia", "source_quote": "Gave medication to Valencia"}]}, source_type="voice_transcript")}]
    app = FastAPI()
    async def current(): return user
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    return db, user, TestClient(app)


def preview(client, index=0, horse="valencia"):
    response = client.get("/api/ai/care-handoffs/job"); assert response.status_code == 200, response.text
    item = response.json()["candidates"][index]
    response = client.get(f'/api/ai/care-handoffs/job/{item["candidate_id"]}/{horse}')
    assert response.status_code == 200, response.text
    return response.json()


def command(view, request_id="care-command-1", **data):
    return {"request_id": request_id, "base_version": view["source_version"],
            "context": {"subject_id": view["horse"]["id"], "record_id": "job~" + view["candidate"]["candidate_id"], "source_version": handoff.SCHEMA},
            "data": {"expected_output_version": view["output_version"], "confirm_exact_item": True, **data}}


PATH = "/api/editor-commands/ai_care_handoff/record"


def test_two_items_independent_owning_care_and_original_snapshots(setup):
    db, user, client = setup
    feed = preview(client); observation = preview(client, 1, "clover")
    assert not db.horse_daily_check_logs.rows
    first = client.post(PATH, json=command(feed)); assert first.status_code == 200, first.text
    assert first.json()["state"] == "completed"
    assert len(db.horse_daily_check_logs.rows) == 1
    saved = db.horse_daily_check_logs.rows[0]
    assert saved["horse_id"] == "valencia" and saved["payload"] == {"feed": {"given": True}}
    assert saved["task_id"] is None
    assert saved["ai_care_review"]["planned_snapshot"]["feeding"]["amount_value"] == 2
    assert saved["ai_care_review"]["actual_snapshot"]["payload"] == {"feed": {"given": True}}
    assert saved["ai_care_review"]["medication_administered"] is False
    second = client.post(PATH, json=command(observation, "care-command-2")); assert second.status_code == 200, second.text
    obs = db.horse_daily_check_logs.rows[1]
    assert obs["horse_id"] == "clover" and obs["check_type"] == "general" and obs["status"] == "needs_attention"
    assert len(db.horse_ledger_alerts.rows) == 1
    assert len(db.horse_ledger_audit.rows) == 2
    for collection in ("tasks", "medication_logs", "horse_medications", "notifications", "invoices"):
        assert not db[collection].rows
    response = client.patch(f'/api/horse-ledger/valencia/daily-checks/{saved["id"]}', json={"notes": "Amended by author"})
    assert response.status_code == 200, response.text
    assert db.horse_daily_check_logs.rows[0]["ai_care_review"]["actual_snapshot"]["notes"] == "Fed Valencia"
    tamper = client.patch(f'/api/horse-ledger/valencia/daily-checks/{saved["id"]}', json={"ai_care_review": {"planned_snapshot": {}}})
    assert tamper.status_code == 422


def test_no_group_or_medication_confirmation(setup):
    db, _, client = setup; view = preview(client)
    for extra in ({"confirm_exact_item": False}, {"confirm_exact_item": "true"}, {"medication_qualified": True}, {"items": [1, 2]}):
        response = client.post(PATH, json=command(view, **extra)); assert response.status_code == 422, response.text
    item = client.get("/api/ai/care-handoffs/job").json()["candidates"][2]
    assert item["kind"] == "unsupported"
    assert client.get(f'/api/ai/care-handoffs/job/{item["candidate_id"]}/valencia').status_code == 422
    assert not db.horse_daily_check_logs.rows


@pytest.mark.parametrize("change", ["output", "plan", "role", "removed", "other_barn", "other_author", "source", "revoked_session", "rejected"])
def test_stale_or_revoked_review_never_writes_care(setup, change):
    db, user, client = setup; view = preview(client)
    if change == "output": db.ai_draft_jobs.rows[0]["draft_result"]["other"] = "changed"
    elif change == "plan": db.horse_care_profiles.rows[0]["feeding"]["amount_value"] = 3
    elif change == "role": db.users.rows[0]["role"] = "horse_owner"
    elif change == "removed": db.horses.rows[0]["removed_custodian_user_ids"] = [user["id"]]
    elif change == "other_barn": db.horses.rows[0]["barn_id"] = "elsewhere"
    elif change == "other_author": db.ai_draft_jobs.rows[0]["user_id"] = "other"
    elif change == "source": db.ai_draft_sources.rows[0]["sha256"] = "0" * 64
    elif change == "revoked_session": db.users.rows[0]["session_version"] = 2
    elif change == "rejected": db.ai_draft_jobs.rows[0]["review_status"] = "rejected"
    response = client.post(PATH, json=command(view)); assert response.status_code in {401, 403, 404, 409}, response.text
    assert not db.horse_daily_check_logs.rows and not db.horse_ledger_audit.rows


def test_experience_gate_and_candidate_cannot_invent_source(setup):
    db, user, client = setup
    user["role"] = db.users.rows[0]["role"] = "groom"
    db.horse_care_profiles.rows[0]["handling_behavior"] = {"required_staff_experience_level": "advanced"}
    item = client.get("/api/ai/care-handoffs/job").json()["candidates"][0]
    assert client.get(f'/api/ai/care-handoffs/job/{item["candidate_id"]}/valencia').status_code == 403
    preview(client, 1, "clover")  # observation remains governed by its ordinary gate
    user["role"] = db.users.rows[0]["role"] = "barn_manager"
    db.ai_draft_jobs.rows[0]["draft_result"]["draft_care_candidates"][0]["source_quote"] = "Invented feed report"
    item = client.get("/api/ai/care-handoffs/job").json()["candidates"][0]
    assert client.get(f'/api/ai/care-handoffs/job/{item["candidate_id"]}/valencia').status_code == 422
    assert not db.horse_daily_check_logs.rows


def test_replay_and_new_command_id_cannot_duplicate_or_move_candidate(setup):
    db, _, client = setup; view = preview(client); body = command(view)
    first = client.post(PATH, json=body); assert first.status_code == 200, first.text
    assert client.post(PATH, json=body).json() == first.json()
    assert client.post(PATH, json=command(view, "another-command")).json()["result"]["duplicate"] is True
    wrong = preview(client, 0, "clover")
    assert wrong["already_recorded"]["horse_id"] == "valencia"
    assert client.post(PATH, json=command(wrong, "wrong-horse-command")).status_code == 409
    assert len(db.horse_daily_check_logs.rows) == 1


def test_failed_audit_rolls_back_owning_effect_and_receipt_stays_pending(setup, monkeypatch):
    db, _, client = setup; view = preview(client)
    async def fail(*args, **kwargs): raise RuntimeError("injected audit persistence failure")
    monkeypatch.setattr(db.horse_ledger_audit, "insert_one", fail)
    with pytest.raises(RuntimeError): client.post(PATH, json=command(view))
    assert not db.horse_daily_check_logs.rows
    receipt = client.get(PATH + "/care-command-1"); assert receipt.json()["state"] == "pending"
    assert client.post(PATH, json=command(view)).json()["state"] == "pending"


def test_lost_outer_ack_reconciles_owning_row_without_repeat(setup, monkeypatch):
    db, _, client = setup; view = preview(client)
    rows = db.registered_editor_command_receipts; original = rows.update_one
    async def fail_completed(query, update, **kwargs):
        if update.get("$set", {}).get("state") == "completed": raise RuntimeError("receipt persistence reply lost")
        return await original(query, update, **kwargs)
    monkeypatch.setattr(rows, "update_one", fail_completed)
    with pytest.raises(RuntimeError): client.post(PATH, json=command(view))
    assert len(db.horse_daily_check_logs.rows) == 1
    monkeypatch.setattr(rows, "update_one", original)
    result = client.get(PATH + "/care-command-1"); assert result.status_code == 200 and result.json()["state"] == "completed", result.text
    assert len(db.horse_daily_check_logs.rows) == 1


def test_recovery_never_retains_approval_or_unregistered_input(setup):
    value = {"form": {"reviewedOutputVersion": "a" * 64}, "baseVersion": "b" * 64,
             "pendingCreate": {"action": "record", "state": "unknown", "request_id": "original-command"}}
    input_recovery.validate_payload("ai_care_handoff", value)
    for bad in ({**value, "confirmed": True}, {**value, "form": {"consent": True}}, {**value, "pendingCreate": {"action": "medicate", "state": "unknown", "request_id": "original-command"}}):
        with pytest.raises(Exception): input_recovery.validate_payload("ai_care_handoff", bad)


def test_manual_daily_checks_still_use_same_owned_record_and_alert_path(setup):
    db, _, client = setup
    body = {"check_type": "feed", "status": "ok", "notes": "Manual feed", "payload": {"feed": {"given": True, "amount_value": 2, "amount_unit": "flakes"}}, "client_write_id": "manual-feed-001", "checked_at": "2026-10-17T08:00:00Z"}
    response = client.post("/api/horse-ledger/valencia/daily-checks", json=body); assert response.status_code == 200, response.text
    saved = db.horse_daily_check_logs.rows[0]
    assert saved["checked_at"] == body["checked_at"] and saved["payload"] == body["payload"]
    assert "ai_care_review" not in saved
    assert client.post("/api/horse-ledger/valencia/daily-checks", json=body).json()["duplicate"] is True
    assert len(db.horse_daily_check_logs.rows) == 1 and len(db.horse_ledger_audit.rows) == 1
    observation = client.post("/api/horse-ledger/clover/daily-checks", json={"check_type": "general", "status": "needs_attention", "payload": {"general": {"observation": "Blanket unavailable"}}})
    assert observation.status_code == 200 and len(db.horse_ledger_alerts.rows) == 1
    assert not db.tasks.rows


def test_source_changes_after_claim_are_held_without_care_write(setup, monkeypatch):
    db, _, client = setup; view = preview(client)
    receipts = db.registered_editor_command_receipts; insert = receipts.insert_one
    async def change_after_claim(row, **kwargs):
        result = await insert(row, **kwargs)
        db.horse_care_profiles.rows[0]["feeding"]["amount_value"] = 4
        return result
    monkeypatch.setattr(receipts, "insert_one", change_after_claim)
    result = client.post(PATH, json=command(view)); assert result.status_code == 409, result.text
    assert not db.horse_daily_check_logs.rows
    assert client.get(PATH + "/care-command-1").json()["state"] == "pending"


def test_active_membership_is_revalidated_and_fenced_in_owning_transaction(setup):
    db, _, client = setup
    db.users.rows[0].update(barn_id="home", role="horse_owner")
    db.account_memberships.rows = [{"id": "membership", "account_type": "facility", "barn_id": "barn", "user_id": "reviewer", "role": "trainer", "membership_status": "active"}]
    view = preview(client)
    response = client.post(PATH, json=command(view)); assert response.status_code == 200, response.text
    assert db.account_memberships.rows[0]["_care_handoff_revision"] == 1
    db.account_memberships.rows[0]["membership_status"] = "inactive"
    assert client.get(PATH + "/care-command-1").status_code == 403
    assert len(db.horse_daily_check_logs.rows) == 1


def test_owner_and_granted_daily_read_get_the_check_but_never_its_ai_review(setup):
    """Lead, 1 Nov 2026: the owner and a grant recipient read the recorded check; the AI review behind it (the
    bounded planned snapshot, the actual snapshot, the source ids) is staff working material and stays off their
    paths. Staff still read it."""
    db, user, client = setup
    db.horse_care_profiles.rows[0]["feeding"].update(staff_only_warnings="private-warning", unknown_private="hidden",
        schedule=[{"time": "08:00", "label": "Morning", "amount": 2, "staff_note": "private-schedule"}])
    db.horse_care_profiles.rows[0]["turnout"] = {"required_apparel": ["light blanket"], "staff_only_warnings": "private-turnout"}
    view = preview(client)
    response = client.post(PATH, json=command(view)); assert response.status_code == 200, response.text
    staff = client.get("/api/horse-ledger/valencia/daily-checks").json()["items"][0]
    assert staff["ai_care_review"]["occurred_at"] is None  # staff keep the bounded review record
    assert staff["ai_care_review"]["time_basis"] == "recorded_at_confirmation_actual_time_unspecified"
    staff_encoded = json.dumps(staff["ai_care_review"])
    assert "private-warning" not in staff_encoded and "private-schedule" not in staff_encoded and "hidden" not in staff_encoded
    assert "private-turnout" not in staff_encoded
    user.update(id="owner", role="horse_owner"); db.horses.rows[0]["owner_id"] = "owner"
    response = client.get("/api/horse-ledger/valencia/daily-checks"); assert response.status_code == 200, response.text
    encoded = json.dumps(response.json())
    assert "private-warning" not in encoded and "private-schedule" not in encoded and "private-turnout" not in encoded and "hidden" not in encoded
    row = response.json()["items"][0]
    assert row["id"] == staff["id"] and row["check_type"] == staff["check_type"] and "ai_care_review" not in row
    from core.horse_ledger_grants import compose_granted_view
    granted = asyncio.run(compose_granted_view(db, db.horses.rows[0], {"id": "grant", "category": "provider"}))
    assert granted["daily_checks"][0]["id"] == staff["id"] and "ai_care_review" not in granted["daily_checks"][0]


@pytest.mark.parametrize("change", ["source_removed", "workflow_rejected"])
def test_a_removed_source_or_rejected_workflow_output_is_not_readable_here_either(setup, change):
    """FF-38-R014: the care-handoff view reads the transcript quotes, so it follows the same
    removed-output rule as the draft-job read and the workflow view."""
    db, _, client = setup
    if change == "source_removed":
        db.ai_draft_sources.rows[0]["deleted_at"] = "2026-10-31T00:00:00+00:00"
    else:
        db.ai_draft_jobs.rows[0].update(workflow_id="wf-1", review_status="rejected")
    response = client.get("/api/ai/care-handoffs/job")
    assert response.status_code == 404 and "Fed Valencia" not in response.text



def test_a_named_young_rider_never_reaches_the_check(setup):
    """Lead, 1 Nov 2026: names are withheld on AI paths (founder B21). The quote is verified against the retained
    transcript as dictated, then stored with every young rider's name withheld, in the notes, the observation and
    the review's actual snapshot alike, because the owner and a grant recipient read a confirmed check's notes."""
    db, user, client = setup
    text = "Mia Lowe left the blanket off Clover again. Dana Adult checked his water."
    source, job = db.ai_draft_sources.rows[0], db.ai_draft_jobs.rows[0]
    digest = hashlib.sha256(text.encode()).hexdigest()
    source.update(sha256=digest, byte_size=len(text.encode()))
    source["inline_original"] = seal(source, "job", text)
    job["source_sha256"] = digest
    job["draft_result"] = normalize_draft_payload({"draft_care_candidates": [
        {"kind": "observation", "horse_name": "Clover", "source_quote": "Mia Lowe left the blanket off Clover again"},
        {"kind": "observation", "horse_name": "Clover", "source_quote": "Dana Adult checked his water"}]},
        source_type="voice_transcript")
    db.riders.rows = [{"id": "r-mia", "barn_id": "barn", "full_name": "Mia Lowe", "age": 11},
                      {"id": "r-adult", "barn_id": "barn", "full_name": "Dana Adult", "minor_status": "adult",
                       "birthdate": "1990-01-01"}]
    for index, request_id in ((0, "care-command-minor"), (1, "care-command-adult")):
        view = preview(client, index, "clover")
        response = client.post(PATH, json=command(view, request_id=request_id))
        assert response.status_code == 200, response.text
    minor, adult = sorted(db.horse_daily_check_logs.rows, key=lambda r: "Dana" in str(r))
    assert "Mia" not in str(minor) and "Lowe" not in str(minor)  # notes, observation, actual_snapshot
    assert "the rider" in minor["notes"] and minor["payload"]["general"]["observation"] == minor["notes"]
    assert minor["ai_care_review"]["actual_snapshot"]["notes"] == minor["notes"]
    assert adult["notes"] == "Dana Adult checked his water"  # an adult's name is not withheld



def test_a_barn_too_large_to_check_names_is_refused_before_any_receipt(setup, monkeypatch):
    """The name check refuses a barn with more riders than it can cover (core.ai_minor_names.MAX_RIDERS). That
    refusal comes in preflight, before the receipt is claimed, so nothing is left pending and nothing is written."""
    from core import ai_minor_names
    db, user, client = setup
    monkeypatch.setattr(ai_minor_names, "MAX_RIDERS", 1)
    db.riders.rows = [{"id": f"r{i}", "barn_id": "barn", "full_name": f"Rider {i}", "age": 10} for i in range(2)]
    response = client.post(PATH, json=command(preview(client)))
    assert response.status_code == 422, response.text
    assert not db.registered_editor_command_receipts.rows and not db.horse_daily_check_logs.rows
    monkeypatch.setattr(ai_minor_names, "MAX_RIDERS", 5000)  # back within the limit, the same request records
    assert client.post(PATH, json=command(preview(client))).status_code == 200
