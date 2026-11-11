"""FF-38-R011, Trainer package T2: a training log drafted from the trainer's own words
(AI_FEATURES=assistant_training_log). Actual routes and parser with the in-memory DB of the
care checklist tests; no provider, network or Mongo."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import json

import pytest
from fastapi.testclient import TestClient

from core import ai_training_log
from core.horse_scope import REMOVED_FIELD
from services.ai_draft_extractor import normalize_draft_payload
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_day_plan import DB
from test_ai_draft_pipeline import app_for

ROOT = "/api/ai/training-log"
TODAY = datetime.now(timezone.utc).date()


class Extractor:
    def __init__(self, fields=None):
        self.calls, self.fields = [], fields

    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        fields = self.fields or {
            "date": (TODAY - timedelta(days=1)).isoformat(), "discipline": "Flatwork",
            "exercises": "Walk-trot transitions; leg yield", "notes": "40 minutes. Softer in the contact by the end.",
            "homework": "Hold the halt for three seconds",
            # Trainer judgements a model must never fill, and a horse it must never choose.
            "owner_visible": True, "rating": 5, "safety_stop": True, "suitability_status": "unsuitable", "horse_id": "h-far"}
        return normalize_draft_payload({"training_log": fields}, source_type="training_log")


def setup(role="trainer", extractor=None):
    db = DB()
    db.training.rows = []
    actor = {"id": "trainer", "barn_id": "barn", "role": role, "email_verified": True}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.horses.rows = [{"id": "h1", "barn_id": "barn", "name": "Juniper", "barn_name": "June"},
                      {"id": "h-fenced", "barn_id": "barn", "name": "Fenced", REMOVED_FIELD: ["trainer"]},
                      {"id": "h-far", "barn_id": "elsewhere", "name": "Far"}]
    db.riders.rows = [{"id": "r-mia", "barn_id": "barn", "full_name": "Mia Lowe", "age": 11},
                      {"id": "r-adult", "barn_id": "barn", "full_name": "Dana Adult", "minor_status": "adult", "birthdate": "1990-01-01"}]
    extractor = extractor or Extractor()
    return db, extractor, TestClient(app_for(db, actor, extractor=extractor))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_training_log")


WORDS = "Flatwork with Mia on June yesterday, 40 min, walk-trot transitions and leg yield. Homework: hold the halt."


def prepare(client, request_id="training-request-1", horse_id="h1", words=WORDS):
    return client.post(ROOT + "/prepare", json={"request_id": request_id, "horse_id": horse_id, "words": words})


def test_switch_off_is_not_found():
    _, _, client = setup()
    assert prepare(client).status_code == 404
    assert client.get(ROOT + "/capabilities", params={"horse_id": "h1"}).json()["enabled"] is False


@pytest.mark.parametrize("role", ["barn_manager", "groom", "horse_owner", "barn_owner"])
def test_only_trainers_may_draft(on, role):
    _, extractor, client = setup(role=role)
    assert prepare(client).status_code == 403 and extractor.calls == []


def _logging_rules(monkeypatch, may):
    """Founder 19d with the session-logging switch on: who may log is decided in core/training_log_authority, whose
    reads this in-memory store doesn't model, so its answer is given here and the draft route's use of it is tested."""
    from core import training_log_authority as rules
    monkeypatch.setenv("TRAINING_FEATURES", "session_logging_restricted")
    asked = []

    async def today(db, barn_id):
        return "2099-01-10"

    async def loggable(db, user, barn_id, day, today):
        asked.append((user["id"], barn_id, day))
        return {"h1"} if may else set()

    async def ask_whom(db, horse, day):
        return f"{rules.NOT_YOURS} Ask barn management to add you."
    monkeypatch.setattr(rules, "barn_today", today)
    monkeypatch.setattr(rules, "loggable", loggable)
    monkeypatch.setattr(rules, "ask_whom", ask_whom)
    return asked


def test_no_draft_for_a_horse_the_trainer_may_not_log_on(on, monkeypatch):
    asked = _logging_rules(monkeypatch, may=False)
    _, extractor, client = setup()
    refused = prepare(client)
    assert refused.status_code == 403 and extractor.calls == []
    assert refused.json()["detail"]["message"] == "You can log sessions only for horses you train here. Ask barn management to add you."
    assert asked == [("trainer", "barn", "2099-01-10")]


def test_a_draft_for_a_horse_the_trainer_may_log_on(on, monkeypatch):
    _logging_rules(monkeypatch, may=True)
    _, extractor, client = setup()
    assert prepare(client).status_code == 201 and len(extractor.calls) == 1


def test_the_capabilities_say_no_draft_where_prepare_would_refuse(on, monkeypatch):
    _logging_rules(monkeypatch, may=False)
    _, _, client = setup()
    assert client.get(ROOT + "/capabilities", params={"horse_id": "h1"}).json()["may_draft"] is False
    _logging_rules(monkeypatch, may=True)
    assert client.get(ROOT + "/capabilities", params={"horse_id": "h1"}).json()["may_draft"] is True


def test_a_draft_already_made_stays_readable_after_the_trainers_ground_ends(on, monkeypatch):
    # Only making a draft is checked; its save goes through POST /training, which checks again.
    _logging_rules(monkeypatch, may=True)
    _, _, client = setup()
    job_id = prepare(client).json()["job"]["id"]
    _logging_rules(monkeypatch, may=False)
    assert client.get(f"{ROOT}/jobs/{job_id}").status_code == 200


@pytest.mark.parametrize("horse_id", ["h-far", "h-fenced", "missing"])
def test_only_a_horse_the_trainer_may_read(on, horse_id):
    _, extractor, client = setup()
    assert prepare(client, horse_id=horse_id).status_code == 404 and extractor.calls == []


def test_the_draft_fills_only_the_forms_text_fields_and_saves_nothing(on):
    db, extractor, client = setup()
    made = prepare(client)
    assert made.status_code == 201, made.text
    body = made.json()
    assert body["draft"] == {"horse_id": "h1", "date": (TODAY - timedelta(days=1)).isoformat(), "discipline": "Flatwork",
                             "exercises": "Walk-trot transitions; leg yield", "notes": "40 minutes. Softer in the contact by the end.",
                             "homework": "Hold the halt for three seconds"}
    assert body["saved"] is False and body["owner_visible"] is False and body["effect"] == "form_prefill_only"
    assert not {"owner_visible", "rating", "safety_stop", "suitability_status"} & set(body["draft"])
    assert db.training.rows == []  # POST /training's collection: nothing is saved
    sent = extractor.calls[0]["text"]
    assert "Mia" not in sent and "the rider" in sent and "June" in sent  # a young rider's name is withheld; the horse is named
    replay = prepare(client)
    assert replay.status_code == 201 and replay.json()["job"]["id"] == body["job"]["id"] and len(extractor.calls) == 1
    receipt = client.get(f"{ROOT}/create-receipts/training-request-1")
    assert receipt.status_code == 200 and receipt.json()["draft"] == body["draft"]


def test_a_reused_request_id_with_other_words_is_refused(on):
    _, _, client = setup()
    assert prepare(client).status_code == 201
    assert prepare(client, words="Jumping grid, 30 min").status_code == 409


def drafted_date(monkeypatch, given):
    """The date a draft keeps, with the barn's today fixed at 10 Mar 2026: no clock here, in the route or in a test id."""
    async def fixed(db, barn_id):
        return date(2026, 3, 10)
    monkeypatch.setattr(ai_training_log, "_today", fixed)
    _, _, client = setup(extractor=Extractor({"date": given, "notes": "Twenty minutes on the lunge."}))
    draft = prepare(client).json()["draft"]
    assert draft["notes"] == "Twenty minutes on the lunge."
    return draft["date"]


@pytest.mark.parametrize("given", ["2026-03-11", "2026-01-08", "2026-02-30", "yesterday", "2026-1-5"])
def test_a_date_outside_the_window_or_malformed_is_left_empty(on, monkeypatch, given):
    assert drafted_date(monkeypatch, given) is None


@pytest.mark.parametrize("given", ["2026-03-10", "2026-01-09"])
def test_a_date_at_either_end_of_the_window_is_kept(on, monkeypatch, given):
    assert drafted_date(monkeypatch, given) == given


def test_a_draft_from_dictation_is_marked_as_such_for_the_model(on):
    _, extractor, client = setup()
    made = client.post(ROOT + "/prepare", json={"request_id": "training-request-2", "horse_id": "h1", "words": WORDS, "dictated": True})
    assert made.status_code == 201, made.text
    assert "on-device dictation" in extractor.calls[0]["text"]


def test_losing_the_horse_hides_the_draft(on):
    db, _, client = setup()
    job_id = prepare(client).json()["job"]["id"]
    db.horses.rows[0][REMOVED_FIELD] = ["trainer"]
    assert client.get(f"{ROOT}/jobs/{job_id}").status_code == 404


def test_the_generic_draft_route_cannot_create_one(on):
    _, extractor, client = setup()
    made = client.post("/api/ai/draft-jobs", json={"source_type": "training_log", "requested_output": "training_log_draft",
                                                   "source_text": WORDS})
    assert made.status_code == 403 and extractor.calls == []


def test_withholding_names_never_cuts_the_trainers_words(on):
    _, extractor, client = setup()
    words = "Mia and Mia Lowe on June. Homework for Mia: no stirrups 10 min"
    assert prepare(client, words=words).status_code == 201
    sent = json.loads(extractor.calls[0]["text"])["words"]
    assert sent.endswith("no stirrups 10 min") and "Mia" not in sent and "Lowe" not in sent


def test_one_character_names_side_by_side_are_never_cut(on):
    """Each one-character name becomes the nine-character "the rider", so no fixed multiple of the length holds."""
    db, extractor, client = setup()
    db.riders.rows.append({"id": "r-wang", "barn_id": "barn", "full_name": "王小明", "age": 10})
    assert prepare(client, words="王 王 王 王 王 王 王 王").status_code == 201
    assert json.loads(extractor.calls[0]["text"])["words"] == " ".join(["the rider"] * 8)


def test_no_hash_of_a_young_riders_name_is_stored(on):
    db, _, client = setup()
    prepare(client)
    from core.ai_training_log import digest
    stored = db.ai_draft_jobs.rows[0]["training_log_context"]["words_sha256"]
    assert stored != digest(WORDS) and stored == digest(WORDS.replace("Mia", "the rider"))
