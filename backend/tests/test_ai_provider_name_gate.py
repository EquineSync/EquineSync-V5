"""Founder B21: no young rider's name reaches the AI provider, by any lane. Every draft passes one route
(routes/ai_assistant._create_draft_job), so the name is withheld there; these tests read what the provider was
handed. Actual routes and parser with the in-memory DBs of the lane tests; no provider, network or Mongo."""
from pathlib import Path
import json
import re

import pytest
from fastapi.testclient import TestClient

import test_ai_day_plan as day_plan
import test_ai_shift_briefings as briefing
from core.ai_minor_names import withheld_draft
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_draft_pipeline import FakeDb, FakeExtractor, app_for

MINORS = [{"id": "r-mia", "barn_id": "barn", "full_name": "Mia Lowe", "age": 11},
          {"id": "r-k", "barn_id": "barn", "full_name": "Katherine Smythe", "age": 12}]
BACKEND = Path(__file__).resolve().parents[1]


def run(coroutine):
    import asyncio
    return asyncio.new_event_loop().run_until_complete(coroutine)


class Sent(FakeExtractor):
    def __init__(self):
        self.calls = []

    async def extract(self, **kwargs):
        self.calls.append(kwargs)
        return await super().extract(**kwargs)


def direct(source_type, **body):
    db, sent = FakeDb(), Sent()
    db.riders.rows = [dict(row) for row in MINORS]
    user = {"id": "u_1", "role": "barn_manager", "barn_id": "barn", "email": "manager@example.test"}
    with TestClient(app_for(db, user, extractor=sent)) as client:
        made = client.post("/api/ai/draft-jobs", json={"source_type": source_type, "requested_output": "draft_records", **body})
    return made, sent


@pytest.mark.parametrize("source_type", ["care_evidence", "invoice", "service_invoice", "ride_data", "lesson_schedule",
                                         "training_note", "health_observation", "voice_transcript"])
def test_text_typed_into_any_draft_reaches_the_provider_without_the_name(source_type):
    made, sent = direct(source_type, source_text="Mia Lowe rode Juniper; invoice to Katherine's mother.",
                        prompt="Note what Mia did.")
    assert made.status_code == 201, made.text
    seen = json.dumps(sent.calls[0], default=str)
    assert not re.search("Mia|Lowe|Katherine", seen)
    assert "rode Juniper" in seen


def test_the_stored_source_holds_what_was_sent_so_a_reread_cannot_find_the_name():
    made, sent = direct("care_evidence", source_text="Mia Lowe rode Juniper.")
    assert made.status_code == 201, made.text
    assert sent.calls[0]["text"] == "the rider rode Juniper."


def test_a_lane_that_sends_json_is_masked_inside_its_strings():
    db = FakeDb()
    db.riders.rows = [dict(row) for row in MINORS]
    user = {"id": "u_1", "role": "barn_manager", "barn_id": "barn"}
    source = json.dumps({"sources": [{"id": "Mia", "source_key": "Mia:1", "values": {"notes": "Hay first\nMia rides at noon"},
                                      "Lowe": "a key"}]}, ensure_ascii=False)
    words, _ = run(withheld_draft(db, user, source, None))
    row = json.loads(words)["sources"][0]
    assert row["values"]["notes"] == "Hay first\nthe rider rides at noon"     # the escaped newline hid this name
    assert row["id"] == "Mia" and row["source_key"] == "Mia:1"                # what a draft cites back
    assert "Lowe" not in row and row["the rider"] == "a key"


def test_a_source_with_nothing_to_withhold_is_kept_byte_for_byte():
    db = FakeDb()
    db.riders.rows = [dict(row) for row in MINORS]
    source = '{"b":  1, "a": "Hay first"}'
    assert run(withheld_draft(db, {"id": "u", "barn_id": "barn"}, source, "Be brief")) == (source, "Be brief")


def test_a_draft_too_long_once_withheld_is_refused_and_not_cut():
    from fastapi import HTTPException
    db = FakeDb()
    db.riders.rows = [dict(row) for row in MINORS]
    with pytest.raises(HTTPException) as refused:
        run(withheld_draft(db, {"id": "u", "barn_id": "barn"}, "Mia " * 4000, None))
    assert refused.value.status_code == 422 and refused.value.detail["code"] == "intake_too_long"


def test_only_the_draft_route_hands_anything_to_the_provider():
    """A new lane has to come through _create_draft_job, or this fails and the gate is moved or extended."""
    callers = [path.relative_to(BACKEND).as_posix() for folder in ("core", "routes", "services")
               for path in (BACKEND / folder).rglob("*.py") if re.search(r"\bextractor\.extract\(", path.read_text(encoding="utf-8"))]
    assert callers == ["routes/ai_assistant.py"]


def test_a_real_handoff_naming_a_young_rider_stays_out_of_the_day_plan(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_day_plan")
    db, extractor, client = day_plan.setup()
    db.riders.rows = [dict(row) for row in MINORS]
    row = db.shift_handoff_reports.rows[0]
    row["data"].update(summary="Mia Lowe left the gate open by the arena", open_items="Ask Katherine about the\nMia lesson")
    db.tasks.rows[0]["title"] = "Call Mia's mother"
    db.stall_rest_orders.rows[0]["reason"] = "Kicked out when Mia Lowe led him in"
    day_plan.prepare(client)
    sent = extractor.calls[0]["text"]
    assert not re.search("Mia|Lowe|Katherine", sent)
    assert "left the gate open by the arena" in sent


def test_a_day_plan_name_at_the_limit_leaves_no_fragment(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_day_plan")
    db, extractor, client = day_plan.setup()
    db.riders.rows = [dict(row) for row in MINORS]
    db.shift_handoff_reports.rows[0]["data"]["summary"] = "Hay first. " * 90 + "xxxxx Katherine rode today"   # 1000 falls in the name
    day_plan.prepare(client)
    assert "Kath" not in extractor.calls[0]["text"]


def test_a_real_handoff_naming_a_young_rider_stays_out_of_the_shift_briefing(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "shift_briefing")
    db, _, extractor, client = briefing.setup()
    db.riders.rows = [dict(row) for row in MINORS]
    db.shift_handoff_reports.rows[0]["data"].update(summary="Mia Lowe left the gate open", open_items="Ring Katherine")
    db.tasks.rows[0]["title"] = "Call Mia's mother"
    assert "Mia Lowe" in json.dumps(client.get(briefing.ROOT + "/context").json())   # the manager's screen is unchanged
    briefing.prepare(client)
    sent = extractor.calls[0]["text"]
    assert not re.search("Mia|Lowe|Katherine", sent)
    assert "left the gate open" in sent


def test_a_briefing_name_at_the_limit_leaves_no_fragment(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "shift_briefing")
    db, _, extractor, client = briefing.setup()
    db.riders.rows = [dict(row) for row in MINORS]
    db.shift_handoff_reports.rows[0]["data"]["summary"] = "x " * 996 + "Katherine rode"
    briefing.prepare(client)
    assert "Kath" not in extractor.calls[0]["text"]


def test_a_shift_change_section_is_masked_before_it_is_dumped():
    from core.ai_minor_names import redactor
    from core.ai_shift_changes import _render
    clean = redactor(MINORS)
    assert "Mia" not in _render({"notes": "Hay first\nMia rides at noon"}, clean)
    assert "Lowe" not in _render(["a\tLowe"], clean)
    assert _render("Mia rides", clean) == "the rider rides"
    assert _render(4, clean) == 4 and _render(None, clean) is None


@pytest.mark.parametrize("cap", ["core.ai_shift_briefings", "core.ai_equipment_comparison"])
def test_a_cap_before_masking_keeps_whole_words(cap):
    import importlib
    assert importlib.import_module(cap)._text("Hay first and Katherine rode", 21) == "Hay first and"
