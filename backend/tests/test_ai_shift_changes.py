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


def _recent(**delta):
    return (datetime.now(timezone.utc) - timedelta(**delta)).isoformat()


def test_a_change_only_to_left_out_fields_is_not_shown_reason_included(on):
    db, _, client = setup()
    db.care_plan_changes.rows.append({"id": "c-meds", "barn_id": "barn", "horse_id": "h1", "created_at": _recent(hours=1),
                                      "reason": "Started bute 1g twice daily for the abscess",
                                      "sections": {"feeding": {"meds_with_feed": "bute 1g"}, "hay_access": {"allergy_restriction_notes": "dust"}},
                                      "previous": {"feeding": {"meds_with_feed": None}}})
    text = json.dumps(client.get(ROOT + "/context").json())
    assert "c-meds" not in text and "bute" not in text and "abscess" not in text and "dust" not in text


def test_a_young_riders_name_is_withheld_before_any_text_is_shortened(on):
    db, _, client = setup()
    db.riders.rows.append({"id": "r-k", "barn_id": "barn", "full_name": "Katherine Smythe", "age": 12})
    db.care_plan_changes.rows.append({"id": "c-frag", "barn_id": "barn", "horse_id": "h1", "created_at": _recent(hours=1),
                                      "reason": "x" * 495 + " Katherine", "sections": {"feeding": {"grain": "1"}}, "previous": {}})
    row = next(s for s in client.get(ROOT + "/context").json()["sources"] if s["id"] == "care_plan_change:c-frag")
    assert "Kath" not in row["values"]["reason"]


def test_status_updates_cannot_hide_a_plan_change_and_the_newest_come_first(on):
    db, _, client = setup()
    pasture = {"pasture": "North", "group_name": "Mares", "horse_names": ["June"], "status": "planned"}
    for i in range(600):
        db.backlog_audit_events.rows.append({"id": f"s{i:04}", "barn_id": "barn", "module_key": "pasture-schedule",
                                             "action": "record_updated", "created_at": _recent(hours=20, seconds=-i),
                                             "before": {"data": pasture}, "after": {"data": {**pasture, "status": "out" if i % 2 else "in"}}})
    db.backlog_audit_events.rows.append({"id": "newest", "barn_id": "barn", "module_key": "pasture-schedule",
                                         "action": "record_created", "created_at": _recent(minutes=1), "before": None,
                                         "after": {"data": {**pasture, "pasture": "South"}}})
    ctx = client.get(ROOT + "/context").json()
    ids = [s["id"] for s in ctx["sources"]]
    assert "turnout_plan:newest" in ids and "turnout_plan:e1" in ids and ids[0] == "turnout_plan:newest"
    assert not any(i.startswith("turnout_plan:s") for i in ids) and ctx["omitted"] == 0


def test_an_ended_plan_shows_what_it_was_never_as_current(on):
    db, _, client = setup()
    pasture = {"pasture": "North", "group_name": "Mares", "horse_names": ["June"], "status": "planned"}
    db.backlog_audit_events.rows.append({"id": "arch", "barn_id": "barn", "module_key": "pasture-schedule",
                                         "action": "record_archived", "created_at": _recent(hours=1),
                                         "before": {"data": pasture}, "after": {"data": pasture, "archived_at": _recent(hours=1)}})
    row = next(s for s in client.get(ROOT + "/context").json()["sources"] if s["id"] == "turnout_plan:arch")
    assert row["values"]["change"] == "ended" and row["values"]["pasture_before"] == "North"
    assert not any(k.endswith("_now") for k in row["values"])


def test_rows_that_show_nothing_never_take_a_slot(on):
    db, _, client = setup()
    for i in range(25):
        db.care_plan_changes.rows.append({"id": f"bed{i}", "barn_id": "barn", "horse_id": "h1", "created_at": _recent(minutes=i + 1),
                                          "sections": {"stall_bedding": {"type": "straw"}}, "previous": {}})
    ctx = client.get(ROOT + "/context").json()
    assert "care_plan_change:c1" in [s["id"] for s in ctx["sources"]] and ctx["omitted"] == 0


def test_a_reason_is_withheld_when_the_change_also_touched_a_left_out_field(on):
    db, _, client = setup()
    db.care_plan_changes.rows.append({"id": "c-mixed", "barn_id": "barn", "horse_id": "h1", "created_at": _recent(hours=1),
                                      "reason": "Started bute for the abscess; grain up",
                                      "sections": {"feeding": {"grain": "3 lb", "meds_with_feed": "bute"}},
                                      "previous": {"feeding": {"grain": "2 lb"}}})
    row = next(s for s in client.get(ROOT + "/context").json()["sources"] if s["id"] == "care_plan_change:c-mixed")
    assert row["values"]["reason"] is None and row["values"]["reason_withheld"] is True
    assert "bute" not in json.dumps(row) and "3 lb" in row["values"]["feeding_now"]


def test_a_reason_is_withheld_when_the_change_also_touched_a_section_never_shown(on):
    db, _, client = setup()
    db.care_plan_changes.rows.append({"id": "c-ride", "barn_id": "barn", "horse_id": "h1", "created_at": _recent(hours=1),
                                      "reason": "Lame left fore, on bute; cut grain while on stall rest",
                                      "sections": {"feeding": {"grain": "1 lb"}, "riding_training": {"exercise_restrictions": "no work"}},
                                      "previous": {"feeding": {"grain": "2 lb"}}})
    row = next(s for s in client.get(ROOT + "/context").json()["sources"] if s["id"] == "care_plan_change:c-ride")
    assert row["values"]["reason"] is None and row["values"]["reason_withheld"] is True
    text = json.dumps(row)
    assert "bute" not in text and "no work" not in text and "1 lb" in row["values"]["feeding_now"]


def test_a_removed_custodian_gets_no_change_to_that_horse(on):
    # FD-27 (lead, 3 Nov 2026): the owner removed the reader from Juniper (h1); Pip (h2) is not fenced.
    db, _, client = setup()
    recent = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    db.horses.rows[0]["removed_custodian_user_ids"] = ["mgr"]
    db.horses.rows.append({"id": "h2", "barn_id": "barn", "name": "Pip"})
    db.care_plan_changes.rows.append({"id": "c-pip", "barn_id": "barn", "horse_id": "h2", "created_at": recent,
                                      "effective_date": recent[:10], "reason": "More hay",
                                      "sections": {"feeding": {"grain": "4 lb"}}, "previous": {"feeding": {"grain": "3 lb"}}})
    db.horse_ledger_audit.rows.append({"id": "a-pip", "barn_id": "barn", "horse_id": "h2", "ts": recent, "section": "feeding",
                                       "action": "updated", "actor_role": "barn_manager", "field_paths": ["feeding.hay"]})
    db.audit_log.rows.append({"id": "l-pip", "barn_id": "barn", "ts": recent, "action": "horse.feed_schedule.off",
                              "actor_role": "barn_manager", "resource_id": "h2", "metadata": {"meal": "noon"}})
    ctx = client.get(ROOT + "/context").json()
    # The pasture plan e1 names June (Juniper's barn name): left out too, by name, as plans carry no horse id.
    assert {s["id"] for s in ctx["sources"]} == {"care_plan_change:c-pip", "profile_edit:a-pip", "meal:l-pip"}
    text = json.dumps(ctx)
    assert "Juniper" not in text and "June" not in text and ctx["omitted"] == 0



@pytest.mark.parametrize("typed", ["June, Pip", "Pip\nJune", " june ,pip"])
def test_a_plan_naming_a_fenced_horse_in_typed_text_is_left_out(on, typed):
    # The pasture schedule's horse names are free text: split as every other reader splits them.
    db, _, client = setup()
    db.horses.rows[0]["removed_custodian_user_ids"] = ["mgr"]
    db.horses.rows.append({"id": "h2", "barn_id": "barn", "name": "Pip"})
    for event in db.backlog_audit_events.rows:
        for side in ("before", "after"):
            if "horse_names" in ((event.get(side) or {}).get("data") or {}):
                event[side]["data"]["horse_names"] = typed
    ctx = client.get(ROOT + "/context").json()
    assert "turnout_plan:e1" not in {s["id"] for s in ctx["sources"]}   # Pip's plan too: it names June
    assert "June" not in json.dumps(ctx) and "june" not in json.dumps(ctx)
