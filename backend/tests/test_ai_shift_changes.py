"""FF-38-R011, Barn Operations B4: feed and turnout changes since yesterday (AI_FEATURES=assistant_shift_changes).

Actual routes and parser with the in-memory DB of the day-plan tests; no provider, network or Mongo.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import pytest
from fastapi.testclient import TestClient

from services.ai_draft_extractor import normalize_draft_payload
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_day_plan import DB
from test_ai_draft_pipeline import app_for

ROOT = "/api/ai/summaries/shift-changes"


class Extractor:
    def __init__(self):
        self.calls = []

    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        points = [{"source_ids": ["care_plan_change:c1"], "text": "June's grain went from 2 lb to 3 lb."},
                  {"source_ids": ["turnout_plan:e1"], "text": "The north paddock group changed."},
                  {"source_ids": [], "text": "Feed June more."}]
        return normalize_draft_payload({"cited_summary": {"points": points}}, source_type="cited_summary")


def setup(role="barn_manager"):
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(hours=2)).isoformat()
    old = (now - timedelta(days=3)).isoformat()
    db = DB()
    actor = {"id": "mgr", "barn_id": "barn", "role": role, "email_verified": True, "full_name": "Pat Manager"}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.horses.rows = [{"id": "h1", "barn_id": "barn", "name": "Juniper", "barn_name": "June"}]
    db.riders.rows = [{"id": "r-mia", "barn_id": "barn", "full_name": "Mia Lowe", "age": 11}]
    db.care_plan_changes.rows = [
        {"id": "c1", "barn_id": "barn", "horse_id": "h1", "created_at": recent, "created_by_name": "Pat Manager",
         "effective_date": recent[:10], "reason": "Mia said June looked lean",
         "sections": {"feeding": {"grain": "3 lb", "meds_with_feed": "bute"}},
         "previous": {"feeding": {"grain": "2 lb", "meds_with_feed": None}}, "changed_paths": ["feeding.grain"]},
        {"id": "c-old", "barn_id": "barn", "horse_id": "h1", "created_at": old,
         "sections": {"feeding": {"grain": "1 lb"}}, "previous": {}},
        {"id": "c-other", "barn_id": "elsewhere", "horse_id": "h9", "created_at": recent,
         "sections": {"feeding": {"grain": "9 lb"}}, "previous": {}},
        {"id": "c-bedding", "barn_id": "barn", "horse_id": "h1", "created_at": recent,
         "sections": {"stall_bedding": {"type": "shavings"}}, "previous": {}},
    ]
    db.horse_ledger_audit.rows = [
        {"id": "a1", "barn_id": "barn", "horse_id": "h1", "ts": recent, "section": "feeding", "action": "updated",
         "actor_role": "barn_manager", "field_paths": ["feeding.hay", "feeding.meds_with_feed"]},
        {"id": "a-meds", "barn_id": "barn", "horse_id": "h1", "ts": recent, "section": "feeding", "action": "updated",
         "actor_role": "barn_manager", "field_paths": ["feeding.meds_with_feed"]},
    ]
    db.audit_log.rows = [{"id": "l1", "barn_id": "barn", "ts": recent, "action": "horse.feed_schedule.on",
                          "actor_role": "barn_manager", "resource_id": "h1", "metadata": {"meal": "evening"},
                          "actor_email": "pat@example.test"}]
    pasture = {"pasture": "North", "group_name": "Mares", "horse_names": ["June"], "start_time": "07:00",
               "end_time": "16:00", "weather_rule": "none", "status": "planned"}
    db.backlog_audit_events.rows = [
        {"id": "e1", "barn_id": "barn", "module_key": "pasture-schedule", "action": "record_updated", "created_at": recent,
         "actor_name": "Pat Manager", "actor_role": "barn_manager",
         "before": {"data": pasture}, "after": {"data": {**pasture, "group_name": "Geldings"}}},
        {"id": "e-status", "barn_id": "barn", "module_key": "pasture-schedule", "action": "record_updated", "created_at": recent,
         "actor_role": "groom", "before": {"data": pasture}, "after": {"data": {**pasture, "status": "active"}}},
        {"id": "e-other-module", "barn_id": "barn", "module_key": "tack-room", "action": "record_updated", "created_at": recent,
         "before": {"data": {}}, "after": {"data": {"x": 1}}},
    ]
    extractor = Extractor()
    return db, extractor, TestClient(app_for(db, actor, extractor=extractor))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_shift_changes")


def test_switch_off_is_not_found():
    _, _, client = setup()
    assert client.get(ROOT + "/offered").status_code == 404


@pytest.mark.parametrize("role", ["groom", "trainer", "barn_owner", "horse_owner"])
def test_only_barn_managers_may_ask(on, role):
    _, _, client = setup(role=role)
    assert client.get(ROOT + "/offered").status_code == 403


def test_the_recorded_changes_since_yesterday_and_nothing_else(on):
    _, _, client = setup()
    ctx = client.get(ROOT + "/context").json()
    by_id = {s["id"]: s for s in ctx["sources"]}
    assert set(by_id) == {"care_plan_change:c1", "profile_edit:a1", "meal:l1", "turnout_plan:e1"}
    change = by_id["care_plan_change:c1"]["values"]
    assert "3 lb" in change["feeding_now"] and "2 lb" in change["feeding_before"]
    assert by_id["profile_edit:a1"]["values"]["fields"] == ["feeding.hay"] and by_id["profile_edit:a1"]["values"]["values_recorded"] is False
    assert by_id["meal:l1"]["values"]["switched"] == "on"
    turnout = by_id["turnout_plan:e1"]["values"]
    assert (turnout["group_name_before"], turnout["group_name_now"]) == ("Mares", "Geldings")
    text = json.dumps(ctx)
    for hidden in ("bute", "meds_with_feed", "Pat Manager", "pat@example.test", "Mia", "9 lb", "1 lb", "shavings"):
        assert hidden not in text, hidden  # clinical, names, other barn, before the window, other sections
    assert ctx["notice"].startswith("This lists only changes EquineSync keeps a record of")
    assert ctx["scope"]["timezone"] == "UTC" and ctx["scope"]["since"] <= datetime.now(timezone.utc).isoformat()


def test_a_summary_cites_its_records_and_changes_nothing(on):
    db, extractor, client = setup()
    before = deepcopy([db.care_plan_changes.rows, db.backlog_audit_events.rows, db.horses.rows])
    ctx = client.get(ROOT + "/context").json()
    made = client.post(ROOT + "/prepare", json={"request_id": "shift-request-1", "source_version": ctx["source_version"]})
    assert made.status_code == 201, made.text
    view = client.get(ROOT + "/create-receipts/shift-request-1").json()
    assert [p["text"] for p in view["summary"]["points"]] == ["June's grain went from 2 lb to 3 lb.", "The north paddock group changed."]
    assert view["summary"]["dropped_uncited_points"] == 1
    assert "Mia" not in extractor.calls[0]["text"] and "bute" not in extractor.calls[0]["text"]
    assert [db.care_plan_changes.rows, db.backlog_audit_events.rows, db.horses.rows] == before
