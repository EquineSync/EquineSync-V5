"""Founder B21: no young rider's name reaches the AI provider, by any lane. Every draft passes one route
(routes/ai_assistant._create_draft_job). It withholds names from everything typed or uploaded as text, and the lanes
in LANE_MASKED mask their own fields. These tests read what the provider was handed. Actual routes and parser with the
in-memory DBs of the lane tests; no provider, network or Mongo."""
from pathlib import Path
import json
import re

import pytest
from fastapi.testclient import TestClient

import test_ai_day_plan as day_plan
import test_ai_shift_briefings as briefing
from core.ai_minor_names import LANE_MASKED, THE_RIDER, redactor, scrub, withheld_draft, withheld_fields, withheld_upload
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_draft_pipeline import FakeDb, FakeExtractor, FakeStorage, app_for

MINORS = [{"id": "r-mia", "barn_id": "barn", "full_name": "Mia Lowe", "age": 11},
          {"id": "r-k", "barn_id": "barn", "full_name": "Katherine Smythe", "age": 12}]
USER = {"id": "u_1", "role": "barn_manager", "barn_id": "barn", "email": "manager@example.test"}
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
    with TestClient(app_for(db, USER, extractor=sent)) as client:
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
    db, sent = FakeDb(), Sent()
    db.riders.rows = [dict(row) for row in MINORS]
    with TestClient(app_for(db, USER, extractor=sent)) as client:
        made = client.post("/api/ai/draft-jobs", json={"source_type": "care_evidence", "source_text": "Mia Lowe rode Juniper.",
                                                       "requested_output": "draft_records"})
    assert made.status_code == 201, made.text
    assert sent.calls[0]["text"] == "the rider rode Juniper."
    assert "Mia" not in json.dumps(db["ai_draft_jobs"].rows, default=str)


@pytest.mark.parametrize("mime,raw", [("text/plain", b"Mia Lowe rode Juniper"), ("text/csv", b"rider,horse\nMia Lowe,Juniper\n"),
                                      ("application/json", b'{"note": "Hay first\\nMia rode"}'), ("text/markdown", b"# Mia Lowe")],
                         ids=["text", "csv", "json", "markdown"])
def test_an_uploaded_text_file_is_masked_and_the_stored_file_is_not(mime, raw):
    db, sent, storage = FakeDb(), Sent(), FakeStorage()
    db.riders.rows = [dict(row) for row in MINORS]
    with TestClient(app_for(db, USER, storage=storage, extractor=sent)) as client:
        intent = client.post("/api/ai/draft-jobs/upload-intents",
                             json={"source_type": "care_evidence", "filename": "note.txt", "mime_type": mime, "byte_size": len(raw)})
        assert intent.status_code == 201, intent.text
        source = intent.json()["source"]
        key = next(iter(storage.objects))
        storage.objects[key] = raw
        done = client.post(f"/api/ai/draft-jobs/upload-intents/{source['id']}/confirm",
                           json={"source_id": source["id"], "sha256": "a" * 64, "byte_size": len(raw)})
        assert done.status_code == 200, done.text
        made = client.post("/api/ai/draft-jobs", json={"source_type": "care_evidence", "source_id": source["id"],
                                                       "requested_output": "draft_records", "prompt": "Note Mia Lowe"})
    assert made.status_code == 201, made.text
    call = sent.calls[0]
    assert not re.search(b"Mia|Lowe", call["file_bytes"]) and b"rider" in call["file_bytes"]
    assert "Mia" not in call["prompt"]
    assert storage.objects[key] == raw


@pytest.mark.parametrize("raw", ["Mia Lowe rode Juniper".encode("utf-16"), "Mia Lowe rode".encode("utf-32"), "Mia Lowe rode".encode("utf-16-le"),
                                 "\ufeff{\"note\": \"Hay\\nMia rode\"}".encode("utf-8"), "Jos\u00e9 \u00d1\u00fa\u00f1ez rode".encode("cp1252"),
                                 b'{"note":"Hay\\nMia rode"}\n{"note":"ok"}\n', b'"Hay\\nMia",x\n',
                                 "Jos\u00e9 \u00d1\u00fa\u00f1ez rode ".encode("utf-8") + b"caf\xe9",
                                 b"\xef\xbb\xbf" + "Jos\u00e9 \u00d1\u00fa\u00f1ez rode ".encode("utf-8") + b"caf\xe9"],
                         ids=["utf-16", "utf-32", "utf-16 with no mark", "utf-8 with a mark", "cp1252", "json lines", "csv cell",
                              "one stray byte", "a mark and a stray byte"])
def test_an_uploaded_text_file_is_read_in_its_own_encoding(raw):
    db = FakeDb()
    db.riders.rows = [dict(row) for row in MINORS] + [{"id": "r-j", "barn_id": "barn", "full_name": "Jos\u00e9 \u00d1\u00fa\u00f1ez", "age": 10}]
    sent = run(withheld_upload(db, USER, raw)).decode("utf-8")
    assert not re.search("Mia|Lowe|Jos", sent) and "the rider" in sent and "\x00" not in sent


@pytest.mark.parametrize("source_type", ["care_evidence", "voice_transcript"])
def test_the_wanted_output_is_masked_on_every_typed_path(source_type):
    made, sent = direct(source_type, source_text="Hay first.", requested_output="Note what Mia Lowe did")
    assert made.status_code == 201, made.text
    assert sent.calls[0]["prompt"] == "Note what the rider did"


def test_a_photo_is_sent_as_it_is():
    db = FakeDb()
    db.riders.rows = [dict(row) for row in MINORS]
    assert run(withheld_upload(db, USER, b"Mia")) == b"the rider"          # text only: the route never calls this for a photo
    route = (BACKEND / "routes" / "ai_assistant.py").read_text(encoding="utf-8")
    assert "if file_bytes is not None and mime_type in AI_TEXT_MIME else file_bytes" in route


@pytest.mark.parametrize("typed", ['{"id": "Mia Lowe went home"}', '{"kind": "Mia Lowe"}', '{"rider_key": "Mia Lowe"}', '{"notes_id": {"a": "Mia Lowe"}}',
                                   '{"x_ids": ["Mia Lowe"]}', '{"sha256": "Mia Lowe"}', '{"note": "Mia Lowe", "note": "ok"}', '"Hay\\nMia rides"',
                                   '{"a": "Hay\\nMia rides"}', '{"Mia": 1}', '{"\\u004dia": 1}'],
                         ids=["id", "kind", "key", "nested", "list", "hash", "duplicate", "bare string", "escape", "a key", "escaped key"])
def test_json_someone_typed_gets_no_exemption(typed):
    db = FakeDb()
    db.riders.rows = [dict(row) for row in MINORS]
    words, _, _ = run(withheld_draft(db, USER, typed, None, None))
    assert not re.search("Mia|Lowe", words) and not re.search("Mia|Lowe", json.dumps(json.loads(words)))


def test_a_lane_source_keeps_its_references_and_masks_the_rest():
    clean = redactor(MINORS)
    row = {"id": "Mia", "subject": "Mia", "source_key": "Mia:1", "horse_id": "Mia", "values": {"notes": "Hay first\nMia rides at noon"}}
    masked = withheld_fields(row, clean)
    assert masked["values"]["notes"] == "Hay first\nthe rider rides at noon"
    assert {key: masked[key] for key in ("id", "subject", "source_key", "horse_id")} == {"id": "Mia", "subject": "Mia", "source_key": "Mia:1", "horse_id": "Mia"}
    assert withheld_fields({"Mia": "Mia"}, clean) == {"Mia": "the rider"}     # a lane's keys are its own field names


def test_scrub_leaves_a_record_id_in_any_reference_field():
    clean = redactor([{"full_name": "Ed Lowe"}])
    assert scrub({"horse_id": "ed", "subject": "ed", "note": "ed"}, clean) == {"horse_id": "ed", "subject": "ed", "note": THE_RIDER}


def test_a_source_with_nothing_to_withhold_is_kept_byte_for_byte():
    db = FakeDb()
    db.riders.rows = [dict(row) for row in MINORS]
    source = '{"b":  1, "a": "Hay first"}'
    assert run(withheld_draft(db, USER, source, "Be brief", "draft_records")) == (source, "Be brief", "draft_records")


def test_a_lone_surrogate_in_typed_json_does_not_break_the_route():
    made, sent = direct("care_evidence", source_text='{"a": "\\ud83d Mia"}')
    assert made.status_code == 201, made.text
    assert "Mia" not in sent.calls[0]["text"]


def test_a_draft_too_long_once_withheld_is_refused_and_not_cut():
    from fastapi import HTTPException
    db = FakeDb()
    db.riders.rows = [dict(row) for row in MINORS]
    with pytest.raises(HTTPException) as refused:
        run(withheld_draft(db, USER, "Mia " * 4000, None, None))
    assert refused.value.status_code == 422 and refused.value.detail["code"] == "intake_too_long"


def test_only_the_draft_route_hands_anything_to_the_provider():
    """A new lane has to come through _create_draft_job, or this fails and the withholding is moved or extended."""
    callers = [path.relative_to(BACKEND).as_posix() for folder in ("core", "routes", "services")
               for path in (BACKEND / folder).rglob("*.py") if re.search(r"\.extract\(", path.read_text(encoding="utf-8"))]
    assert callers == ["routes/ai_assistant.py"]


@pytest.mark.parametrize("source_type", sorted(LANE_MASKED))
def test_nothing_typed_can_claim_a_lane_that_masks_its_own_fields(source_type):
    db, sent = day_plan.DB(), Sent()
    db.users.rows, db.barns.rows = [dict(USER)], [{"id": "barn", "status": "active"}]
    with TestClient(app_for(db, USER, extractor=sent)) as client:
        made = client.post("/api/ai/draft-jobs", json={"source_type": source_type, "source_text": "Mia Lowe rode", "requested_output": "x"})
    assert made.status_code == 403 and not sent.calls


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
    briefing.prepare(client, supplied_details="Mia's mother rang")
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


def test_a_long_run_cut_before_masking_leaves_no_fragment_in_the_briefing(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "shift_briefing")
    db, _, extractor, client = briefing.setup()
    db.riders.rows = [dict(row) for row in MINORS]
    db.shift_handoff_reports.rows[0]["data"]["summary"] = "Hay," * 497 + "Hayyy,Katherine,Tom"
    briefing.prepare(client)
    assert "Kath" not in extractor.calls[0]["text"]


def test_a_lanes_fixed_instructions_are_not_masked(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "shift_briefing")
    db, _, extractor, client = briefing.setup()
    db.riders.rows = [{"id": "r", "barn_id": "barn", "full_name": "Do An", "age": 11}]
    briefing.prepare(client)
    assert "Do not invent work" in extractor.calls[0]["prompt"]


def test_the_equipment_lane_masks_what_it_sends_and_keeps_its_screen_and_read_back(monkeypatch):
    import test_ai_equipment_comparison as equipment
    monkeypatch.setenv("FACILITY_FEATURES", "equipment_comparison,tack_setups")
    db, _, extractor, client = equipment.setup()
    db.riders.rows = [dict(row) for row in MINORS]
    db.equipment_items.rows[0]["data"]["notes"] = "Mia Lowe's saddle"
    assert "Mia Lowe" in json.dumps(client.get(equipment.ROOT + "/context", params={"horse_id": "h1"}).json())
    _, view = equipment.prepare(client, need="Fit for Katherine")
    assert not re.search("Mia|Lowe|Katherine", extractor.calls[0]["text"])
    assert view["source_current"] is True
    assert [point["source_ids"] for point in view["comparison"]["points"]] == [["item:eq_jump", "item:eq_gp"]]


def test_the_agreement_lane_keeps_the_word_will_and_reads_back(monkeypatch):
    import base64
    from core import agreement_explanations as lane
    from services.ai_draft_extractor import normalize_draft_payload
    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
    monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", "test-only-not-production-authority")
    monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "k1")
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"k1": base64.b64encode(bytes(range(32))).decode()}))
    monkeypatch.setenv("AI_FEATURES", "agreement_explanation")
    words = "Will Lowe signs below.\n\nThe barn will end this agreement with 30 days notice.\n\nThe rider will lowe is a minor."
    row = {"id": "v1", "template_id": "t", "version": 1, "sha256": "a" * 64, "text": words, "document_type": "waiver"}

    async def stored(db, actor, version_id):
        return row

    async def same(db, user, *_):
        return user
    monkeypatch.setattr(lane, "stored_version", stored)
    monkeypatch.setattr(lane, "current_explanation_actor", same)
    monkeypatch.setattr(lane, "current_actor", same)

    class Explainer:
        calls = []

        async def extract(self, **kwargs):
            self.calls.append(kwargs)
            return normalize_draft_payload({"agreement_explanation": {"points": [{"paragraph_ids": ["p1", "p2", "p3"], "text": "t"}]}},
                                           source_type="agreement_explanation")
    db = day_plan.DB()
    user = {**USER, "email_verified": True}
    db.users.rows, db.barns.rows = [dict(user)], [{"id": "barn", "status": "active"}]
    db.riders.rows = [{"id": "r", "barn_id": "barn", "full_name": "Will Lowe", "age": 11}]
    with TestClient(app_for(db, user, extractor=Explainer())) as client:
        made = client.post("/api/ai/agreement-explanations/prepare", json={
            "request_id": "explain-request-1", "version_id": "v1", "sha256": "a" * 64, "question": "What can Will Lowe do?"})
        assert made.status_code == 201, made.text
        view = client.get("/api/ai/agreement-explanations/create-receipts/explain-request-1")
    sent = json.loads(Explainer.calls[0]["text"])
    assert sent["paragraphs"][0]["text"] == "the rider signs below."
    assert sent["paragraphs"][1]["text"].startswith("The barn will end")     # the word, not the rider
    assert sent["paragraphs"][2]["text"] == "The rider the rider is a minor."
    assert "Will" not in sent["question"] and "Lowe" not in sent["question"]
    assert view.status_code == 200, view.text
    assert "Will Lowe signs below." in view.text                              # the stored words are quoted


@pytest.mark.parametrize("name", ["Ann Horse", "Ann Care", "Job Lowe"])
def test_a_rider_named_like_a_care_field_breaks_nothing(monkeypatch, name):
    import test_ai_care_checklists as care
    monkeypatch.setenv("AI_FEATURES", "care_checklists")
    db, _, _, client = care.setup()
    db.riders.rows = [{"id": "r", "barn_id": "barn", "full_name": name, "age": 11}]
    _, view, _ = care.prepare(client)
    assert view["original"]["schema"] and view["original"]["horse_context"]["id"]


def test_the_care_lane_masks_the_horse_the_details_and_the_photo(monkeypatch):
    import test_ai_care_checklists as care
    from routes.ai_assistant import _output_version
    monkeypatch.setenv("AI_FEATURES", "care_checklists")
    db, user, extractor, client = care.setup()
    db.riders.rows = [dict(row) for row in MINORS]
    db.horses.rows[0]["name"] = "Mia's Cedar"
    photo = {"id": "photojob", "user_id": user["id"], "barn_id": "barn", "source_id": "photo", "source_sha256": "a" * 64, "source_type": "care_evidence",
             "status": "draft_ready", "draft_result": {"care_evidence": {"observations": [{"text": "Lowe wrote: 2 scoops"}]}}}
    db.ai_draft_jobs.rows = [photo]
    db.ai_draft_sources.rows = [{"id": "photo", "user_id": user["id"], "barn_id": "barn", "source_type": "care_evidence", "sha256": "a" * 64,
                                 "status": "uploaded", "mime_type": "image/jpeg"}]
    care.prepare(client, photo_job_id="photojob", photo_output_version=_output_version(photo), supplied_details="Katherine feeds him")
    sent = extractor.calls[0]["text"]
    assert not re.search("Mia|Lowe|Katherine", sent)
    assert "2 scoops" in sent and "feeds him" in sent


def test_a_care_review_shows_the_exact_record_while_it_is_current(monkeypatch):
    import test_ai_care_checklists as care
    monkeypatch.setenv("AI_FEATURES", "care_checklists")
    db, _, extractor, client = care.setup()
    db.riders.rows = [{"id": "r", "barn_id": "barn", "full_name": "Will Lowe", "age": 11}]
    db.horses.rows[0]["feed_plan"] = "Legacy: Will said 2 scoops"
    _, view, _ = care.prepare(client)
    assert "Will" not in extractor.calls[0]["text"]
    assert "Will said 2 scoops" in json.dumps(view["proposal"])


def test_the_follow_up_masks_the_earlier_answer_before_cutting_it():
    from core import ai_migration_followup as lane
    from routes import ai_assistant as route
    job = {"id": "j", "workflow_id": "w", "workflow_source_slot_id": "s", "source_type": "care_evidence", "status": "draft_ready",
           "source_id": "o", "source_sha256": "h", "user_id": "u", "barn_id": "barn",
           "draft_result": {"review_summary": "x" * 10 + "\nMia took the bucket. " + "y " * 146 + "Katherine rode"}}

    class One:
        def __init__(self, row):
            self.row = row

        async def find_one(self, query, session=None):
            return self.row

    class Db(FakeDb):
        pass
    db = Db()
    db.riders.rows = [dict(row) for row in MINORS]
    db["ai_draft_jobs"], db["ai_draft_sources"] = One(job), One({"id": "o", "source_type": "care_evidence", "sha256": "h", "status": "uploaded"})
    db.ai_draft_jobs, db.ai_draft_sources = db["ai_draft_jobs"], db["ai_draft_sources"]
    body, turn = run(lane.prepare(db, {"user_id": "u", "barn_id": "barn", "id": "w"}, {"id": "s", "source_type": "care_evidence", "state": "ready"},
                                  {"clarification": "Add detail", "expected_output_version": route._output_version(job)}, None))
    assert not re.search("Mia|Kath", turn["context_excerpt"]) and not re.search("Mia|Kath", body.prompt)


def test_a_briefing_naming_a_young_rider_still_reads_as_current_and_keeps_its_points(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "shift_briefing")
    db, _, _, client = briefing.setup()
    db.riders.rows = [dict(row) for row in MINORS]
    db.shift_handoff_reports.rows[0]["data"]["summary"] = "Mia Lowe left the gate open"
    _, view = briefing.prepare(client)
    assert view["source_current"] is True
    assert [point["source_ids"] for point in view["briefing"]["points"]] == [["handoff:h1", "task:t1"]]
    assert [row["id"] for row in view["original"]["sources"]] == ["handoff:h1", "task:t1"]
    assert "Mia" not in json.dumps(view["original"])


def test_a_stray_byte_costs_a_utf8_file_nothing_else():
    db = FakeDb()
    assert run(withheld_upload(db, USER, "caf\u00e9 ".encode("utf-8") + b"caf\xe9")).decode("utf-8") == "caf\u00e9 caf\u00e9"
    assert run(withheld_upload(db, USER, b'\xef\xbb\xbf{"a": 1}')) == b'{"a": 1}'    # a mark would stop it reading as JSON

