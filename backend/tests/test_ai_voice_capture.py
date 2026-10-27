"""FF-48-R002/R006: iOS on-device dictation offer and capture-origin provenance (AI_FEATURES=voice_capture).

Offline fake storage and extractor; no provider, network or Mongo. The audio
never reaches the server: only typed text with an origin label does.
"""
from unittest.mock import patch

from fastapi.testclient import TestClient

from test_ai_draft_pipeline import FakeDb, app_for

ON = {"AI_FEATURES": "voice_capture"}
OFF = {"AI_FEATURES": ""}


def client(role="barn_manager"):
    return TestClient(app_for(FakeDb(), {"id": f"{role}-1", "barn_id": "barn-v", "role": role, "email": f"{role}@example.test"}))


def create(c, **body):
    return c.post("/api/ai/draft-jobs", json={"source_type": "voice_transcript", "requested_output": "draft_extraction",
                                              "source_text": "Two bags of senior feed for the back barn.", **body})


def test_the_offer_is_not_found_while_the_switch_is_off():
    with patch.dict("os.environ", OFF):
        assert client().get("/api/ai/voice-capture").status_code == 404


def test_the_offer_says_on_device_only_and_names_its_one_destination():
    with patch.dict("os.environ", ON):
        offer = client().get("/api/ai/voice-capture")
        assert offer.status_code == 200
        body = offer.json()
        assert body["on_device_only"] is True and body["platforms"] == ["ios"]
        assert body["destination"] == "voice_transcript" and body["max_seconds"] == 300
        assert client("rider").get("/api/ai/voice-capture").status_code == 403


def test_a_dictated_transcript_records_its_origin_and_a_typed_one_does_not():
    with patch.dict("os.environ", ON):
        c = client()
        dictated = create(c, capture_origin="ios_on_device_dictation")
        assert dictated.status_code == 201, dictated.text
        assert dictated.json()["job"]["capture_origin"] == "ios_on_device_dictation"
        typed = create(c)
        assert typed.status_code == 201 and "capture_origin" not in typed.json()["job"]
        listed = {j["id"]: j for j in c.get("/api/ai/draft-jobs").json()["jobs"]}
        assert listed[dictated.json()["job"]["id"]]["capture_origin"] == "ios_on_device_dictation"


def test_an_origin_is_refused_off_switch_on_other_sources_or_unknown_values():
    with patch.dict("os.environ", OFF):
        assert create(client(), capture_origin="ios_on_device_dictation").status_code == 422
    with patch.dict("os.environ", ON):
        c = client()
        assert create(c, source_type="invoice", capture_origin="ios_on_device_dictation").status_code == 422
        assert create(c, capture_origin="server_recording").status_code == 422


def test_the_device_record_is_written_but_not_yet_run_on_a_device():
    from core import ai_lanes
    record = {row["id"]: row for row in ai_lanes.registry()["device_capabilities"]}["foreground_voice_capture"]
    assert record["state"] == "built_unverified" and "not yet built or run on a device" in record["missing"]


def test_a_replay_must_carry_the_same_origin_and_plain_creates_replay_as_before():
    with patch.dict("os.environ", ON):
        c = client()
        first = create(c, idempotency_key="dictated-create-1", capture_origin="ios_on_device_dictation")
        assert first.status_code == 201
        again = create(c, idempotency_key="dictated-create-1", capture_origin="ios_on_device_dictation")
        assert again.status_code in (200, 201) and again.json()["job"]["id"] == first.json()["job"]["id"]
        assert create(c, idempotency_key="dictated-create-1").status_code == 409
        plain = create(c, idempotency_key="plain-create-1")
        assert create(c, idempotency_key="plain-create-1").json()["job"]["id"] == plain.json()["job"]["id"]
