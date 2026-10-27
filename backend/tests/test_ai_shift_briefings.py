"""FF-22-R006: the optional AI shift briefing (FACILITY_FEATURES=shift_briefing).
Actual routes and parser with the in-memory DB used by the care checklist tests."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import pytest
from fastapi.testclient import TestClient

from services.ai_draft_extractor import normalize_draft_payload
from test_ai_care_checklists import DB, environment  # noqa: F401  (shared in-memory DB and key setup)
from test_ai_draft_pipeline import app_for

ROOT = "/api/ai/shift-briefings"
TODAY = datetime.now(timezone.utc).date().isoformat()
OLD = (datetime.now(timezone.utc) - timedelta(days=10)).date().isoformat()


class Extractor:
    def __init__(self):
        self.calls = []
        self.points = None

    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        points = self.points or [
            {"source_ids": ["handoff:h1", "task:t1"], "text": "Cedar's water trough still leaks; the repair task is open."},
            {"source_ids": ["invented"], "text": "A point with no real source."},
            {"source_ids": [], "text": "Uncited."},
        ]
        return normalize_draft_payload({"shift_briefing": {"points": points, "tasks_changed": True, "message_sent": True}},
                                       source_type="shift_briefing")


def setup(role="barn_manager"):
    db = DB()
    actor = {"id": "manager", "barn_id": "barn", "role": role, "email_verified": True}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.shift_handoff_reports.rows = [
        {"id": "h1", "barn_id": "barn", "data": {"shift_date": TODAY, "summary": "Trough leaking in row B", "open_items": "Call plumber",
                                                  "linked_task_ids": "t1, t2, t3, t4", "signoff_user_ids": "private-ids"}},
        {"id": "h-old", "barn_id": "barn", "data": {"shift_date": OLD, "summary": "Old"}},
        {"id": "h-other", "barn_id": "elsewhere", "data": {"shift_date": TODAY, "summary": "Another barn"}},
    ]
    db.tasks.rows = [{"id": "t1", "barn_id": "barn", "title": "Fix trough", "status": "scheduled", "notes": "excluded"},
                     {"id": "t2", "barn_id": "barn", "title": "Done already", "status": "completed"}]
    db.staff_task_assignments.rows = [{"id": "t3", "barn_id": "barn", "data": {"title": "Order shavings", "status": "open", "handoff_notes": "excluded"}},
                                      {"id": "t4", "barn_id": "barn", "data": {"title": "Old", "status": "complete"}}]
    extractor = Extractor()
    return db, actor, extractor, TestClient(app_for(db, actor, extractor=extractor))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "shift_briefing")


def prepare(client, **changes):
    ctx = client.get(ROOT + "/context")
    assert ctx.status_code == 200, ctx.text
    body = {"request_id": "brief-request-one", "source_version": ctx.json()["source_version"],
            "source_ids": ["handoff:h1", "task:t1"], **changes}
    made = client.post(ROOT + "/prepare", json=body)
    assert made.status_code == 201, made.text
    view = client.get(ROOT + "/create-receipts/" + body["request_id"])
    assert view.status_code == 200, view.text
    return made.json()["job"], view.json()


def test_switch_off_answers_not_found():
    _, _, _, client = setup()
    assert client.get(ROOT + "/context").status_code == 404


def test_sources_are_recent_handoffs_and_their_open_tasks_only(on):
    _, _, _, client = setup()
    ctx = client.get(ROOT + "/context").json()
    assert [s["id"] for s in ctx["sources"]] == ["handoff:h1", "task:t1", "task:t3"]
    assert "private-ids" not in json.dumps(ctx) and "excluded" not in json.dumps(ctx)
    assert ctx["effect"] == "private_review_only"


def test_a_briefing_cites_its_sources_and_changes_nothing(on):
    db, _, extractor, client = setup()
    before = deepcopy(db.tasks.rows + db.shift_handoff_reports.rows)
    job, view = prepare(client)
    assert extractor.calls[0]["source_type"] == "shift_briefing"
    original = json.loads(extractor.calls[0]["text"])
    assert [s["id"] for s in original["sources"]] == ["handoff:h1", "task:t1"]
    briefing = view["briefing"]
    assert [p["text"] for p in briefing["points"]] == ["Cedar's water trough still leaks; the repair task is open."]
    assert briefing["dropped_uncited_points"] == 2
    assert briefing["tasks_changed"] is False and briefing["message_sent"] is False
    assert [s["label"] for s in briefing["points"][0]["sources"]] == [f"Handoff {TODAY}", "Fix trough"]
    assert view["source_current"] is True
    assert db.tasks.rows + db.shift_handoff_reports.rows == before
    assert not db.notifications.rows
    assert client.get(ROOT + "/jobs/" + job["id"]).headers["cache-control"] == "private, no-store"
    db.shift_handoff_reports.rows[0]["data"]["summary"] = "Fixed"
    assert client.get(ROOT + "/jobs/" + job["id"]).json()["source_current"] is False


def test_stale_or_unselected_sources_are_refused(on):
    _, _, _, client = setup()
    version = client.get(ROOT + "/context").json()["source_version"]
    stale = client.post(ROOT + "/prepare", json={"request_id": "brief-request-two", "source_version": "0" * 64, "source_ids": ["handoff:h1"]})
    assert stale.status_code == 409
    unknown = client.post(ROOT + "/prepare", json={"request_id": "brief-request-three", "source_version": version,
                                                   "source_ids": ["handoff:h-other"]})
    assert unknown.status_code == 422


def test_only_handoff_readers_may_ask_and_the_generic_ai_routes_hide_briefings(on):
    _, _, _, groom = setup(role="groom")
    assert groom.get(ROOT + "/context").status_code == 403
    db, _, _, client = setup()
    job, view = prepare(client)
    generic = "/api/ai/draft-jobs"
    listed = client.get(generic)
    assert listed.status_code == 200 and all(j["id"] != job["id"] for j in listed.json()["jobs"])
    version = view["job"]["output_version"]
    checks = [
        ("get", f"{generic}/{job['id']}", None),
        ("get", f"{generic}/create-receipts/brief-request-one", None),
        ("post", f"{generic}/{job['id']}/review", {"action": "approved_no_save", "expected_output_version": version}),
        ("post", f"{generic}/{job['id']}/official-save", {"expected_output_version": version, "idempotency_key": "no-briefing-save",
                                                         "lane": "inventory_supply", "items": [{"name": "Feed", "quantity": 2, "unit": "bag",
                                                         "category": "Feed", "review_status": "reviewed"}]}),
        ("post", f"{generic}/{job['id']}/provider-file-cleanup", {"request_id": "cleanup-request-1"}),
    ]
    for method, path, body in checks:
        response = client.post(path, json=body) if method == "post" else client.get(path)
        assert response.status_code == 404, (path, response.status_code, response.text)
    assert not db.inventory.rows
    from core import input_recovery
    with pytest.raises(Exception):
        import asyncio
        asyncio.run(input_recovery.authorize(db, db.users.rows[0], {"adapter": "ai_review", "record_id": job["id"], "source_version": version}))
    direct = client.post(generic, json={"source_type": "shift_briefing", "requested_output": "private_shift_briefing",
                                        "source_text": "{}", "prompt": "x"})
    assert direct.status_code == 403
    # Only cited points leave the server: the raw model output is not in any briefing response.
    assert "draft_result" not in view["job"] and "no real source" not in client.get(ROOT + "/jobs/" + job["id"]).text


def test_a_resend_returns_the_first_briefing_even_after_a_handoff_changed(on):
    db, _, extractor, client = setup()
    ctx = client.get(ROOT + "/context").json()
    body = {"request_id": "brief-request-resend", "source_version": ctx["source_version"], "source_ids": ["handoff:h1"]}
    first = client.post(ROOT + "/prepare", json=body)
    assert first.status_code == 201, first.text
    db.shift_handoff_reports.rows[0]["data"]["summary"] = "Changed after the lost answer"
    again = client.post(ROOT + "/prepare", json=body)
    assert again.status_code == 201 and again.json()["job"]["id"] == first.json()["job"]["id"] and len(extractor.calls) == 1
    other = client.post(ROOT + "/prepare", json={**body, "source_ids": ["handoff:h1", "task:t1"]})
    assert other.status_code == 409


def test_switch_off_refuses_every_briefing_route():
    _, _, _, client = setup()
    assert client.post(ROOT + "/prepare", json={"request_id": "brief-request-off", "source_version": "0" * 64,
                                                "source_ids": ["handoff:h1"]}).status_code == 404
    assert client.get(ROOT + "/jobs").status_code == 404
    assert client.get(ROOT + "/create-receipts/brief-request-off").status_code == 404
