"""The move off gpt-4.1-mini (shut down 14 Jan 2027): each model gets the request it accepts, so one setting moves a
service forward or back. No provider, network or Mongo."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from services import ai_draft_extractor as extractors
from services.ai_draft_extractor import AI_SOURCE_TYPES, VET_NAME_QUESTION, OpenAIDraftExtractor, build_extractor, normalize_draft_payload, output_schema_hint
from services.ai_model_shapes import GPT_41_MINI, GPT_6_LUNA, SHAPES, ModelShape, shape_for
from services.ai_output_schema import schema_for
from services.ai_usage_estimator import estimate_image_usage, image_input_tokens, supports_image_estimate
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_draft_pipeline import FakeDb, app_for

MODELS = ["gpt-4.1-mini", "gpt-4.1-mini-2025-04-14", "gpt-6-luna"]


class Response:
    def __init__(self, body):
        self.body = body
        self.status_code = 200

    def json(self):
        return self.body


def sent_by_every_path(monkeypatch, model, source_type="care_evidence"):
    """The body each of the four request sites hands the provider."""
    extractor = OpenAIDraftExtractor(api_key="synthetic-offline", model=model)
    bodies = {}

    async def respond(payload):
        bodies.setdefault("next", []).append(payload)
        return {"output_text": '{"source_category":"care_evidence"}'}
    extractor._responses = respond

    async def post(client, url, *, operation, model=None, **kwargs):
        if operation == "file_upload":
            return Response({"id": "file-1"})
        bodies["pdf"] = kwargs["json"]
        return Response({"output_text": '{"source_category":"care_evidence"}'})

    async def nothing(*_, **__):
        return "deleted"
    monkeypatch.setattr(extractors, "_provider_post", post)
    monkeypatch.setattr(extractors, "_provider_response_json", lambda response: response.json())
    monkeypatch.setattr(extractor, "_delete_openai_file", nothing)
    run = asyncio.run
    run(extractor._extract_text(source_type=source_type, prompt="Task", text="Hay first"))
    run(extractor._extract_image(source_type=source_type, prompt="Task", file_bytes=b"synthetic", mime_type="image/png"))
    run(extractor._extract_pdf_images(source_type=source_type, prompt="Task", page_image_urls=["data:image/png;base64,AA"]))
    run(extractor._extract_pdf_file(source_type=source_type, prompt="Task", file_bytes=b"%PDF", filename="source.pdf"))
    text, image, pages = bodies.pop("next")
    return {"text": text, "image": image, "pages": pages, "pdf": bodies["pdf"]}


@pytest.mark.parametrize("path", ["text", "image", "pages", "pdf"])
def test_gpt_41_mini_is_asked_exactly_as_it_always_was(monkeypatch, path):
    body = sent_by_every_path(monkeypatch, "gpt-4.1-mini")[path]
    assert (body["temperature"], body["max_output_tokens"], body["store"], body["model"]) == (0.1, 1800, False, "gpt-4.1-mini")
    assert "reasoning" not in body and "text" not in body
    assert sorted(body) == ["input", "max_output_tokens", "model", "store", "temperature"]


@pytest.mark.parametrize("path", ["text", "image", "pages", "pdf"])
def test_luna_is_asked_what_it_accepts_on_every_path(monkeypatch, path):
    body = sent_by_every_path(monkeypatch, "gpt-6-luna")[path]
    assert "temperature" not in body                         # 400 "Unsupported parameter" on every call, seen 4 Nov
    assert (body["max_output_tokens"], body["store"], body["reasoning"]) == (2600, False, {"effort": "low"})
    assert body["text"]["format"]["type"] == "json_schema" and body["text"]["format"]["strict"] is True
    assert body["text"]["format"]["name"] == "care_evidence_draft"
    assert body["text"]["format"]["schema"] == schema_for(output_schema_hint("care_evidence"))


@pytest.mark.parametrize("model,detail", [("gpt-4.1-mini", "low"), ("gpt-6-luna", "high")])
@pytest.mark.parametrize("path", ["image", "pages"])
def test_an_image_goes_at_the_models_own_detail(monkeypatch, model, detail, path):
    content = sent_by_every_path(monkeypatch, model)[path]["input"][0]["content"]
    assert [part["detail"] for part in content if part["type"] == "input_image"] == [detail]


def test_a_shape_for_a_model_is_the_only_thing_that_differs():
    assert shape_for("gpt-4.1-mini") is GPT_41_MINI and shape_for("gpt-4.1-mini-2025-04-14") is GPT_41_MINI
    assert shape_for("gpt-6-luna") is GPT_6_LUNA
    assert shape_for("gpt-4.1") is None and shape_for(None) is None


def test_a_model_with_no_shape_reads_as_not_configured_and_nothing_is_sent():
    extractor = OpenAIDraftExtractor(api_key="synthetic-offline", model="gpt-typo")
    assert not extractor.configured() and OpenAIDraftExtractor(api_key="synthetic-offline").configured()
    with TestClient(app_for(FakeDb(), {"id": "u", "role": "barn_manager", "barn_id": "barn"}, extractor=extractor)) as client:
        made = client.post("/api/ai/draft-jobs", json={"source_type": "care_evidence", "source_text": "Hay", "requested_output": "x"})
    assert made.status_code == 503 and made.json()["detail"]["code"] == "ai_provider_not_configured"


LUNA_BODY = {"id": "resp_1", "object": "response", "status": "completed", "model": "gpt-6-luna", "incomplete_details": None, "error": None,
             "output": [{"id": "rs_1", "type": "reasoning", "summary": [], "status": None},
                        {"id": "msg_1", "type": "message", "role": "assistant", "status": "completed",
                         "content": [{"type": "output_text", "text": '{"care_evidence": {"observations": [{"text": "Two scoops"}]}, "review_questions": ["Which horse?"]}',
                                      "annotations": []}]}],
             "usage": {"input_tokens": 700, "output_tokens": 300, "output_tokens_details": {"reasoning_tokens": 120}}}


@pytest.mark.parametrize("status", [None, "completed"], ids=["null", "completed"])
def test_a_reasoning_item_does_not_stop_a_finished_draft(status):
    body = json.loads(json.dumps(LUNA_BODY))
    body["output"][0]["status"] = status
    parsed = OpenAIDraftExtractor(api_key="synthetic-offline", model="gpt-6-luna")._parse_output(body, source_type="care_evidence")
    assert parsed["care_evidence"]["observations"][0]["text"] == "Two scoops" and parsed["review_questions"] == ["Which horse?"]


def test_a_reasoning_item_with_no_status_key_is_read_too():
    body = json.loads(json.dumps(LUNA_BODY))
    del body["output"][0]["status"]
    assert OpenAIDraftExtractor(api_key="x", model="gpt-6-luna")._parse_output(body, source_type="care_evidence")["review_questions"]


def test_an_unfinished_item_still_stops_the_draft():
    from services.ai_draft_extractor import AIProviderResultNotReady
    body = json.loads(json.dumps(LUNA_BODY))
    body["output"][1]["status"] = "in_progress"
    with pytest.raises(AIProviderResultNotReady):
        OpenAIDraftExtractor(api_key="x", model="gpt-6-luna")._parse_output(body, source_type="care_evidence")


def strict_instance(schema):
    """The smallest value a strict schema allows: what a model is held to."""
    if "anyOf" in schema:
        return None
    if schema.get("type") == "object":
        return {key: strict_instance(value) for key, value in schema["properties"].items()}
    return {"array": [], "string": "x", "number": 1, "boolean": False}[schema["type"]]


@pytest.mark.parametrize("source_type", sorted(AI_SOURCE_TYPES))
def test_output_a_strict_schema_allows_survives_the_normaliser_and_can_ask_a_question(source_type):
    schema = schema_for(output_schema_hint(source_type))
    assert schema["properties"]["review_questions"] == {"type": "array", "items": {"type": "string"}}
    assert "review_questions" in schema["required"]
    output = strict_instance(schema)
    output["review_questions"] = ["Which horse?"]
    assert "Which horse?" in normalize_draft_payload(output, source_type=source_type)["review_questions"]


def test_a_photo_region_is_allowed_by_the_schema_and_kept():
    candidate = schema_for(output_schema_hint("photo_inventory"))["properties"]["draft_inventory_candidates"]["items"]["properties"]
    region = candidate["source_reference"]["properties"]["region_xywh"]
    assert {"type": "array", "items": {"type": "number"}} in region["anyOf"] and {"type": "null"} in region["anyOf"]
    assert {"type": "boolean"} in candidate["reorder_candidate"]["anyOf"]
    kept = normalize_draft_payload({"draft_inventory_candidates": [{"name": "Hay", "source_reference": {"region_xywh": [0.1, 0.2, 0.3, 0.4], "description": None}}]},
                                   source_type="photo_inventory")
    assert kept["draft_inventory_candidates"][0]["source_reference"]["region_xywh"] == [0.1, 0.2, 0.3, 0.4]


def test_the_certificate_type_is_a_closed_choice_in_the_schema():
    certificate = schema_for(output_schema_hint("care_evidence"))["properties"]["care_evidence"]["properties"]["certificate"]
    assert certificate["properties"]["type"]["anyOf"][0]["enum"] == ["coggins", "health_certificate"]


def test_a_manual_review_payload_holds_no_example_certificate():
    payload = OpenAIDraftExtractor(api_key="x")._manual_pdf_review_payload(source_type="care_evidence", attempted_methods=["openai_file"])
    assert "certificate" not in payload["care_evidence"]


def test_a_bad_model_name_stops_drafts_and_not_file_cleanup():
    extractor = OpenAIDraftExtractor(api_key="synthetic-offline", model="gpt-typo")
    assert not extractor.configured() and extractor.can_delete()
    assert not OpenAIDraftExtractor(api_key="", model="gpt-6-luna").can_delete()
    from services.ai_draft_extractor import ai_live_extraction_verification_snapshot as snapshot
    env = {"OPENAI_API_KEY": "sk-synthetic", "RUN_AI_LIVE_EXTRACTION_PROOF": "1", "OPENAI_EXTRACTION_MODEL": "gpt-typo"}
    assert snapshot(env=env)["ready_to_run_live_proof"] is False
    assert snapshot(env={**env, "OPENAI_EXTRACTION_MODEL": "gpt-6-luna"})["ready_to_run_live_proof"] is True


def test_every_model_with_a_shape_can_estimate_an_image():
    assert all(supports_image_estimate(model=model, mime_type="image/jpeg") for model in SHAPES)


def test_another_provider_is_a_shape_and_a_class(monkeypatch):
    class Other:
        def __init__(self, *, model):
            self.model = model
    monkeypatch.setitem(SHAPES, "other-model", ModelShape("other", 2600, "high", GPT_6_LUNA.image_rule))
    monkeypatch.setitem(SHAPES, "no-class-model", ModelShape("nobody", 2600, "high", GPT_6_LUNA.image_rule))
    monkeypatch.setitem(extractors.EXTRACTORS, "other", Other)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-offline")
    assert isinstance(build_extractor("other-model"), Other)
    assert not build_extractor("no-class-model").configured()               # never sent to the wrong provider
    assert isinstance(build_extractor("gpt-6-luna"), OpenAIDraftExtractor)
    assert isinstance(build_extractor("gpt-typo"), OpenAIDraftExtractor) and not build_extractor("gpt-typo").configured()


def strict(schema, path="$"):
    """OpenAI's strict mode: every object closed, with every key required."""
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            assert schema["additionalProperties"] is False, path
            assert sorted(schema["required"]) == sorted(schema["properties"]), path
        for key, value in schema.items():
            strict(value, f"{path}.{key}")
    elif isinstance(schema, list):
        for value in schema:
            strict(value, path)


@pytest.mark.parametrize("source_type", sorted(AI_SOURCE_TYPES))
def test_every_source_type_has_a_strict_schema(source_type):
    strict(schema_for(output_schema_hint(source_type)))


def test_the_care_evidence_schema_carries_the_certificate():
    fields = schema_for(output_schema_hint("care_evidence"))["properties"]["care_evidence"]["properties"]["certificate"]["properties"]
    assert sorted(fields) == ["type", "veterinarian_name", "veterinarian_name_clear"]
    assert fields["veterinarian_name_clear"] == {"type": "boolean"}


def test_luna_has_its_own_image_rule_and_the_old_one_is_unchanged():
    assert all(supports_image_estimate(model=model, mime_type="image/png") for model in MODELS)
    assert not supports_image_estimate(model="gpt-6-luna", mime_type="image/png", detail="low")
    assert supports_image_estimate(model="gpt-6-luna", mime_type="image/png", detail="high")
    OLD, LUNA = GPT_41_MINI.image_rule, GPT_6_LUNA.image_rule
    assert image_input_tokens(320, 320, OLD) == 162 and image_input_tokens(320, 320) == 162
    assert image_input_tokens(320, 320, LUNA) == 120
    assert image_input_tokens(2048, 2048, LUNA) == 3000                 # 4096 patches, held to 2500
    assert image_input_tokens(2048, 2048, OLD) == 6636


def test_a_luna_estimate_names_its_own_rule(monkeypatch):
    from io import BytesIO
    from PIL import Image
    data = BytesIO()
    Image.new("RGB", (64, 64)).save(data, "PNG")
    estimate = estimate_image_usage(file_bytes=data.getvalue(), mime_type="image/png", model="gpt-6-luna", request_text="x", output_token_budget=2600)
    assert estimate["detail"] == "high" and estimate["estimator_version"].startswith("gpt-6-luna")
    assert estimate["estimated_image_input_tokens"] == 5 and estimate["estimated_output_tokens"] == 2600


@pytest.mark.parametrize("model,budget", [("gpt-4.1-mini", 1800), ("gpt-6-luna", 2600), ("gpt-typo", 1800)])
def test_the_daily_budget_follows_the_configured_model(model, budget):
    backend = Path(__file__).resolve().parents[1]
    env = {**os.environ, "OPENAI_EXTRACTION_MODEL": model, "PYTHONPATH": str(backend), "MONGO_URL": "mongodb://127.0.0.1:1", "DB_NAME": "x", "JWT_SECRET": "x"}
    code = "from routes.ai_assistant import AI_OUTPUT_TOKEN_BUDGET as b, _ai_budget_config as c; print(b, c()['per_request_output_token_budget'])"
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120)
    assert done.stdout.split()[-2:] == [str(budget), str(budget)], done.stderr[-400:]


def draft(certificate=None, *observations):
    care = {"observations": [{"text": text} for text in observations]}
    if certificate is not None:
        care["certificate"] = certificate
    return normalize_draft_payload({"care_evidence": care}, source_type="care_evidence")


@pytest.mark.parametrize("certificate", [
    {"type": "coggins", "veterinarian_name": None, "veterinarian_name_clear": False},
    {"type": "coggins", "veterinarian_name": "  ", "veterinarian_name_clear": True},
    {"type": "health_certificate", "veterinarian_name": "Dr. P?ll", "veterinarian_name_clear": False},
    {"type": "health_certificate", "veterinarian_name": None, "veterinarian_name_clear": True},
    {"type": "coggins", "veterinarian_name": "Dr. Pell", "veterinarian_name_clear": "yes"},
], ids=["no name", "blank", "unclear", "clear with no name", "not a real yes"])
def test_a_certificate_without_a_clear_vet_name_asks_the_user(certificate):
    result = draft(certificate, "EIA negative, Juniper")
    assert VET_NAME_QUESTION in result["review_questions"]
    assert result["care_evidence"]["certificate"]["veterinarian_name_clear"] is False


def test_a_clear_read_is_not_asked_about():
    result = draft({"type": "coggins", "veterinarian_name": "Dr. Pell", "veterinarian_name_clear": True}, "EIA negative")
    assert VET_NAME_QUESTION not in result["review_questions"]
    assert result["care_evidence"]["certificate"] == {"type": "coggins", "veterinarian_name": "Dr. Pell", "veterinarian_name_clear": True}


@pytest.mark.parametrize("words,kind", [("Coggins test for Juniper", "coggins"), ("Equine Infectious Anemia negative", "coggins"), ("EIA negative", "coggins"),
                                        ("Equine infectious anaemia", "coggins"), ("Health certificate for travel", "health_certificate"),
                                        ("Certificate of Veterinary Inspection", "health_certificate"), ("CVI 44-120", "health_certificate")])
def test_a_certificate_the_model_did_not_mark_is_caught_by_its_words(words, kind):
    result = draft(None, words)
    assert result["care_evidence"]["certificate"]["type"] == kind and VET_NAME_QUESTION in result["review_questions"]


@pytest.mark.parametrize("certificate", [None, {"type": None}, {"type": "invoice", "veterinarian_name": "Dr. Pell"}, "coggins"])
def test_an_ordinary_note_gets_no_question_and_no_new_field(certificate):
    result = draft(certificate, "Two scoops each morning; vet visit Tuesday")
    assert VET_NAME_QUESTION not in result["review_questions"]
    assert "certificate" not in result["care_evidence"]


@pytest.mark.parametrize("words", ["Coggins due in March for Juniper", "Need Coggins and health certificate pulled for the show",
                                   "Dr. Coggins left bute for Juniper", "Coggins Farm hay, 2 flakes", "Pull EIA for Juniper Friday", "Stall CVI hay net"])
def test_the_models_neither_stands_when_a_note_only_mentions_the_words(words):
    result = draft({"type": None, "veterinarian_name": None, "veterinarian_name_clear": False}, words)
    assert VET_NAME_QUESTION not in result["review_questions"] and "certificate" not in result["care_evidence"]


@pytest.mark.parametrize("given,kind", [("Coggins", "coggins"), ("COGGINS", "coggins"), ("Coggins test", "coggins"), ("health certificate", "health_certificate"),
                                        ("health_certificate", "health_certificate"), ("CVI", "health_certificate"), ("ICVI", "health_certificate")])
def test_the_model_may_name_the_certificate_loosely(given, kind):
    assert draft({"type": given})["care_evidence"]["certificate"]["type"] == kind


@pytest.mark.parametrize("given", [["coggins"], {"a": 1}, 7, True, "coggins, health_certificate, or null if this document is neither",
                                   "Not a Coggins or health certificate", "no coggins", "neither", "none", "", "n/a"])
def test_only_a_plain_answer_counts_as_a_certificate(given):
    result = draft({"type": given, "veterinarian_name": None, "veterinarian_name_clear": False}, "Two scoops each morning")
    assert "certificate" not in result["care_evidence"] and VET_NAME_QUESTION not in result["review_questions"]


@pytest.mark.parametrize("given", [None, "", "unknown", ["coggins"]])
@pytest.mark.parametrize("words,kind", [("EQUINE INFECTIOUS ANEMIA LABORATORY TEST, VS Form 10-11", "coggins"), ("AGID negative", "coggins"),
                                        ("Certificate of Veterinary Inspection", "health_certificate"), ("ICVI 44-120", "health_certificate")])
def test_a_document_naming_itself_beats_the_models_neither(given, words, kind):
    result = draft({"type": given, "veterinarian_name": None, "veterinarian_name_clear": False}, words)
    assert result["care_evidence"]["certificate"]["type"] == kind and VET_NAME_QUESTION in result["review_questions"]


@pytest.mark.parametrize("given,words,kind", [("Coggins report", "Coggins negative, Dr. P?ll", "coggins"), ("EIA/Coggins", "Coggins negative", "coggins"),
                                               ("Coggins (EIA)", "Coggins negative", "coggins"), ("Official Health Certificate", "Health certificate for Juniper", "health_certificate"),
                                               ("unknown", "Coggins negative", "coggins"), (["coggins"], "Coggins negative", "coggins")])
def test_only_a_real_neither_stops_the_words_standing_in(given, words, kind):
    result = draft({"type": given, "veterinarian_name": None, "veterinarian_name_clear": False}, words)
    assert result["care_evidence"]["certificate"]["type"] == kind and VET_NAME_QUESTION in result["review_questions"]


@pytest.mark.parametrize("words,kind", [("EIA LABORATORY TEST REPORT, Juniper", "coggins"), ("EIA Laboratory Report, accession 4471", "coggins"), ("Coggins Test Report, negative", "coggins"),
                                        ("Coggins form for Juniper", "coggins"), ("VS Form 10-11, negative", "coggins"),
                                        ("Certificate of Veterinary Inspection. EIA test: AGID negative", "health_certificate")])
def test_a_certificates_own_title_counts_as_the_document(words, kind):
    result = draft({"type": None, "veterinarian_name": None, "veterinarian_name_clear": False}, words)
    assert result["care_evidence"]["certificate"]["type"] == kind


@pytest.mark.parametrize("words", ["EIA test is due in March", "Coggins due in March", "Book the EIA test for Friday"])
def test_a_title_phrase_does_not_catch_a_mention(words):
    assert "certificate" not in draft({"type": None}, words)["care_evidence"]


def test_a_name_the_model_read_is_kept_when_the_document_names_itself():
    certificate = draft({"type": None, "veterinarian_name": "Dr. Pell", "veterinarian_name_clear": True}, "ICVI 44-120")["care_evidence"]["certificate"]
    assert certificate == {"type": "health_certificate", "veterinarian_name": "Dr. Pell", "veterinarian_name_clear": True}


@pytest.mark.parametrize("words", ["ICVI 44-120", "Coggin test", "Coggin's test", "Health cert for Juniper", "VS Form 10-11 AGID negative",
                                   "Certificate of Health Examination", "Certificate of\nVeterinary Inspection", "Equine  Infectious Anemia"])
def test_the_words_catch_what_people_write_when_the_model_gave_no_answer(words):
    assert "certificate" in draft(None, words)["care_evidence"]


def test_the_example_text_is_not_a_vet_name():
    name = draft({"type": "coggins", "veterinarian_name": "As written, or null", "veterinarian_name_clear": True}, "x")["care_evidence"]["certificate"]
    assert name == {"type": "coggins", "veterinarian_name": None, "veterinarian_name_clear": False}


def test_the_question_is_asked_once_and_nothing_else_is_lost():
    payload = {"review_questions": ["Which horse?", VET_NAME_QUESTION], "care_evidence": {"observations": [{"text": "Coggins"}]}}
    result = normalize_draft_payload(payload, source_type="care_evidence")
    assert result["review_questions"] == ["Which horse?", VET_NAME_QUESTION]
    assert result["care_evidence"]["selected_horse"] is None and result["care_evidence"]["care_performed"] is False


def test_a_long_name_is_kept_to_a_sensible_length():
    name = draft({"type": "coggins", "veterinarian_name": "D" * 500, "veterinarian_name_clear": True})["care_evidence"]["certificate"]["veterinarian_name"]
    assert len(name) == 200


def test_another_source_type_is_left_alone():
    assert json.dumps(normalize_draft_payload({"draft_tasks": []}, source_type="voice_transcript")).count("certificate") == 0


# 7 Nov staging: a health certificate printing "Dr. Ama Okafor, DVM" came back with no vet name on gpt-6-luna. The app
# asked for the name only through the JSON shape, under the rule not to identify private people, with a task that was
# the screen's generic prompt or, from the API, "draft_extraction". The rule now rides with care_evidence on every path.
@pytest.mark.parametrize("path", ["text", "image", "pages", "pdf"])
@pytest.mark.parametrize("model", ["gpt-4.1-mini", "gpt-6-luna"])
def test_every_care_evidence_request_asks_for_the_certifying_vets_name(monkeypatch, model, path):
    content = sent_by_every_path(monkeypatch, model)[path]["input"][0]["content"]
    text = next(part["text"] for part in content if part["type"] == "input_text")
    assert text.count(extractors.CERTIFICATE_RULES) == 1
    assert text.index("\nTask: Task\n") < text.index(extractors.CERTIFICATE_RULES) < text.index("Required JSON shape:")


def test_the_rule_names_the_field_and_keeps_the_rider_rule_for_everyone_else():
    rule = extractors.CERTIFICATE_RULES
    assert "care_evidence.certificate.veterinarian_name" in rule and "veterinarian_name_clear" in rule
    assert "does not cover their name; it still covers everyone else" in rule
    # The rider rule is untouched and still comes first.
    text = extractors.draft_request_text("care_evidence", "draft_extraction")
    assert text.startswith(extractors.draft_system_instruction()) and 'write "the rider" instead' in text


def _as_it_was(source_type, prompt, *, image):
    rules = f"{extractors.PHOTO_INVENTORY_RULES}\n" if image and source_type == "photo_inventory" else ""
    return (f"{extractors.draft_system_instruction()}\nTask: {prompt}\n{rules}"
            f"Required JSON shape: {output_schema_hint(source_type)}")


@pytest.mark.parametrize("source_type", sorted(set(AI_SOURCE_TYPES) - {"care_evidence"}))
def test_every_other_source_type_is_asked_exactly_as_before(monkeypatch, source_type):
    # Through the four real request sites, not just the builder: each must send the old text byte for byte.
    sent = sent_by_every_path(monkeypatch, "gpt-6-luna", source_type)
    text = {path: next(part["text"] for part in body["input"][0]["content"] if part["type"] == "input_text")
            for path, body in sent.items()}
    assert text["text"] == f"{_as_it_was(source_type, 'Task', image=False)}\nSource text:\nHay first"
    assert text["image"] == _as_it_was(source_type, "Task", image=True)
    assert text["pages"] == text["pdf"] == _as_it_was(source_type, "Task", image=False)


def test_the_image_estimate_counts_the_rule():
    # Admission accounting prices image_request_text, so the added words are budgeted, not slipped past the cap.
    assert extractors.CERTIFICATE_RULES in extractors.image_request_text("care_evidence", "draft_extraction")
