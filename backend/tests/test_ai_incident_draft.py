"""FF-38-R011, Barn Operations package B3: an incident report drafted from the person's
description (AI_FEATURES=assistant_incident_draft). Actual routes and parser with the
in-memory DB of the day-plan tests; no provider, network or Mongo."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import pytest
from fastapi.testclient import TestClient

from core.horse_scope import REMOVED_FIELD
from services.ai_draft_extractor import normalize_draft_payload
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_day_plan import DB
from test_ai_draft_pipeline import app_for

ROOT = "/api/ai/incident-draft"


def local(**delta):
    return (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M")


class Extractor:
    def __init__(self, fields=None):
        self.calls, self.fields = [], fields
        self.when = local(hours=1)  # fixed once, so an assertion never races the minute

    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        fields = self.fields or {
            "type": "kick", "title": "Kick in the north paddock", "occurred_at": self.when,
            "description": "June kicked out at the gate in the north paddock; the rider was holding the lead and stepped back.",
            # Judgements a model must never fill, and a horse it must never choose.
            "severity": "severe", "follow_up": "Call the vet", "escalations": ["owner"], "horse_id": "h-far",
            "loose_horse": {"last_seen_location": "road"}}
        return normalize_draft_payload({"incident_report": fields}, source_type="incident_report")


def setup(role="groom", extractor=None):
    db = DB()
    db.incidents.rows = []
    actor = {"id": "staff", "barn_id": "barn", "role": role, "email_verified": True}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.horses.rows = [{"id": "h1", "barn_id": "barn", "name": "Juniper", "barn_name": "June"},
                      {"id": "h-fenced", "barn_id": "barn", "name": "Fenced", REMOVED_FIELD: ["staff"]},
                      {"id": "h-far", "barn_id": "elsewhere", "name": "Far"}]
    db.riders.rows = [{"id": "r-mia", "barn_id": "barn", "full_name": "Mia Lowe", "age": 11}]
    extractor = extractor or Extractor()
    return db, extractor, TestClient(app_for(db, actor, extractor=extractor))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_incident_draft")


WORDS = "Mia was leading June through the north paddock gate and June kicked out; Mia stepped back, no one hurt."


def prepare(client, request_id="incident-request-1", horse_id="h1", words=WORDS):
    return client.post(ROOT + "/prepare", json={"request_id": request_id, "horse_id": horse_id, "words": words, "now_local": local()})


def test_switch_off_is_not_found():
    _, _, client = setup()
    assert prepare(client).status_code == 404
    assert client.get(ROOT + "/capabilities").json()["enabled"] is False


@pytest.mark.parametrize("role", ["horse_owner", "parent", "rider"])
def test_only_barn_staff_may_draft(on, role):
    _, extractor, client = setup(role=role)
    assert prepare(client).status_code == 403 and extractor.calls == []


@pytest.mark.parametrize("horse_id", ["h-far", "h-fenced", "missing"])
def test_only_a_horse_the_person_may_read(on, horse_id):
    _, extractor, client = setup()
    assert prepare(client, horse_id=horse_id).status_code == 404 and extractor.calls == []


def test_the_draft_fills_only_what_where_when_and_who_and_saves_or_notifies_nothing(on):
    db, extractor, client = setup()
    made = prepare(client)
    assert made.status_code == 201, made.text
    body = made.json()
    draft = body["draft"]
    assert set(draft) == {"horse_id", "type", "title", "occurred_at", "description"}
    assert draft["horse_id"] == "h1" and draft["type"] == "kick" and draft["title"] == "Kick in the north paddock"
    assert draft["occurred_at"] == extractor.when and "north paddock" in draft["description"]
    assert body["saved"] is False and body["notified"] is False and body["severity_drafted"] is False
    assert body["effect"] == "form_prefill_only" and db.incidents.rows == []
    sent = json.loads(extractor.calls[0]["text"])
    assert "Mia" not in sent["words"] and "the rider" in sent["words"] and sent["horse"] == "June"
    replay = prepare(client)
    assert replay.status_code == 201 and replay.json()["job"]["id"] == body["job"]["id"] and len(extractor.calls) == 1


def test_a_draft_without_a_horse_names_none(on):
    _, extractor, client = setup()
    made = client.post(ROOT + "/prepare", json={"request_id": "incident-request-2", "words": "The arena fence rail is down by the gate.",
                                                    "now_local": local()})
    assert made.status_code == 201, made.text
    assert made.json()["draft"]["horse_id"] is None and json.loads(extractor.calls[0]["text"])["horse"] is None


# Each time is made when the test runs, not when it is collected, so the test ids stay the same between
# the CI gate's collection and its run (a clock in the id changed it from one minute to the next).
@pytest.mark.parametrize("given", [lambda: local(hours=-2), lambda: local(days=8), lambda: "2026-02-30T10:00",
                                   lambda: "yesterday", lambda: local(hours=1)[:10], lambda: local(hours=1)[:11] + "9:05",
                                   lambda: local(hours=1)[:14] + "5"],
                         ids=["future", "over-a-week-ago", "no-such-date", "words", "date-only", "one-digit-hour",
                              "one-digit-minute"])
def test_a_time_outside_the_week_in_the_future_or_malformed_is_left_empty(on, given):
    _, _, client = setup(extractor=Extractor({"type": "fall", "occurred_at": given(), "description": "Rider fell at the oxer."}))
    draft = prepare(client).json()["draft"]
    assert draft["occurred_at"] is None and draft["description"] == "Rider fell at the oxer."


def test_a_type_not_on_the_form_is_left_empty(on):
    _, _, client = setup(extractor=Extractor({"type": "catastrophe", "description": "Something happened."}))
    assert prepare(client).json()["draft"]["type"] is None


def test_withholding_names_never_cuts_the_description(on):
    _, extractor, client = setup()
    words = "Mia and Mia Lowe at the gate. Mia's pony spooked; ends here: rail down"
    assert prepare(client, words=words).status_code == 201
    sent = json.loads(extractor.calls[0]["text"])["words"]
    assert sent.endswith("rail down") and "Mia" not in sent and "Lowe" not in sent


def test_one_character_names_side_by_side_are_never_cut(on):
    """Each one-character name becomes the nine-character "the rider", so no fixed multiple of the length holds."""
    db, extractor, client = setup()
    db.riders.rows.append({"id": "r-wang", "barn_id": "barn", "full_name": "王小明", "age": 10})
    assert prepare(client, words="王 王 王 王 王 王 王 王").status_code == 201
    assert json.loads(extractor.calls[0]["text"])["words"] == " ".join(["the rider"] * 8)


def test_a_reused_request_id_with_other_words_is_refused(on):
    _, _, client = setup()
    assert prepare(client).status_code == 201
    assert prepare(client, words="A different incident entirely").status_code == 409


def test_losing_the_horse_hides_the_draft(on):
    db, _, client = setup()
    job_id = prepare(client).json()["job"]["id"]
    db.horses.rows[0][REMOVED_FIELD] = ["staff"]
    assert client.get(f"{ROOT}/jobs/{job_id}").status_code == 404


def test_the_generic_draft_route_cannot_create_one(on):
    _, extractor, client = setup()
    made = client.post("/api/ai/draft-jobs", json={"source_type": "incident_report", "requested_output": "incident_report_draft",
                                                   "source_text": WORDS})
    assert made.status_code == 403 and extractor.calls == []


@pytest.mark.parametrize("kind", ["medication_error", "loose_horse"])
def test_a_type_that_needs_its_own_facts_is_suggested_never_filled(on, kind):
    _, _, client = setup(extractor=Extractor({"type": kind, "description": "Something about it."}))
    body = prepare(client).json()
    assert body["draft"]["type"] is None and body["suggested_type"] == kind


def test_the_window_is_the_devices_clock_not_the_barns(on):
    """A device three hours behind UTC (and the barn): "20 minutes ago" there is kept, and that device's
    now is the upper bound, so a time later than the device's clock is dropped."""
    device, earlier = local(hours=3), local(hours=3, minutes=20)
    _, _, client = setup(extractor=Extractor({"type": "fall", "occurred_at": earlier, "description": "Fall."}))
    made = client.post(ROOT + "/prepare", json={"request_id": "incident-request-3", "horse_id": "h1", "words": WORDS, "now_local": device})
    assert made.json()["draft"]["occurred_at"] == earlier
    _, _, ahead = setup(extractor=Extractor({"type": "fall", "occurred_at": local(hours=1), "description": "Fall."}))
    late = ahead.post(ROOT + "/prepare", json={"request_id": "incident-request-4", "horse_id": "h1", "words": WORDS, "now_local": device})
    assert late.json()["draft"]["occurred_at"] is None


@pytest.mark.parametrize("now_local", ["2020-01-01T00:00", "tomorrow"])
def test_a_device_clock_that_is_not_now_anywhere_is_refused(on, now_local):
    _, extractor, client = setup()
    made = client.post(ROOT + "/prepare", json={"request_id": "incident-request-5", "horse_id": "h1", "words": WORDS, "now_local": now_local})
    assert made.status_code == 422 and extractor.calls == []


def test_the_device_clock_reaches_the_prompt_and_a_late_replay_still_answers(on):
    _, extractor, client = setup()
    now = local()
    first = client.post(ROOT + "/prepare", json={"request_id": "incident-request-1", "horse_id": "h1", "words": WORDS, "now_local": now})
    assert json.loads(extractor.calls[0]["text"])["now_local"] == now
    stale = client.post(ROOT + "/prepare", json={"request_id": "incident-request-1", "horse_id": "h1", "words": WORDS,
                                                 "now_local": "2020-01-01T00:00"})  # a retry long after the first press
    assert stale.status_code == 201 and stale.json()["job"]["id"] == first.json()["job"]["id"] and len(extractor.calls) == 1
