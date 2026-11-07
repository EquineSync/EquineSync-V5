"""The move off gpt-4.1-mini (shut down 14 Jan 2027): each model gets the request it accepts, so one setting moves a
service forward or back. No provider, network or Mongo."""
import asyncio
import json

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


def sent_by_every_path(monkeypatch, model):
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
    run(extractor._extract_text(source_type="care_evidence", prompt="Task", text="Hay first"))
    run(extractor._extract_image(source_type="care_evidence", prompt="Task", file_bytes=b"synthetic", mime_type="image/png"))
    run(extractor._extract_pdf_images(source_type="care_evidence", prompt="Task", page_image_urls=["data:image/png;base64,AA"]))
    run(extractor._extract_pdf_file(source_type="care_evidence", prompt="Task", file_bytes=b"%PDF", filename="source.pdf"))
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


def test_another_provider_is_a_shape_and_a_class(monkeypatch):
    class Other:
        def __init__(self, *, model):
            self.model = model
    monkeypatch.setitem(SHAPES, "other-model", ModelShape("other", 2600, "high"))
    monkeypatch.setitem(extractors.EXTRACTORS, "other", Other)
    assert isinstance(build_extractor("other-model"), Other)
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
    from services.ai_usage_estimator import GPT_41_MINI as OLD, GPT_6_LUNA as LUNA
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


def test_the_daily_budget_follows_the_configured_model():
    from routes.ai_assistant import AI_OUTPUT_TOKEN_BUDGET
    assert AI_OUTPUT_TOKEN_BUDGET == shape_for(extractors.DEFAULT_MODEL).max_output_tokens == 1800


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
