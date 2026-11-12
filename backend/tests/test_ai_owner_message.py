"""FF-38-R011, Owner package O2: a message draft to the trainer or barn from the owner's own
words (AI_FEATURES=assistant_owner_message). Actual routes and parser with the in-memory DB
of the lesson-prep tests; no provider, network or Mongo."""
from copy import deepcopy
import json

import pytest
from fastapi.testclient import TestClient

from services.ai_draft_extractor import normalize_draft_payload
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_lesson_prep import DB  # supports the owner rule's $ne, as the O1 tests do
from test_ai_draft_pipeline import app_for

ROOT = "/api/ai/owner-message"


class Extractor:
    def __init__(self, fields=None):
        self.calls, self.fields = [], fields

    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        fields = self.fields or {
            "subject": "Moving June's lesson", "body": "Hi, could we move June's Saturday lesson to Sunday? Thanks.",
            # A model must never choose recipients or send.
            "recipients": ["barn-manager"], "selected_recipient_ids": ["u-1"], "visibility": "all_staff", "send": True,
            "horse_id": "h2"}
        return normalize_draft_payload({"owner_message": fields}, source_type="owner_message")


def setup(*, role="horse_owner", plan="individual_owner", status="active", extractor=None):
    db = DB()
    db.messages.rows = []
    actor = {"id": "owner-a", "barn_id": "barn", "role": role, "email_verified": True,
             "subscription_plan_code": plan, "subscription_status": status}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.horses.rows = [{"id": "h1", "barn_id": "barn", "name": "Juniper", "barn_name": "June", "owner_id": "owner-a"},
                      {"id": "h2", "barn_id": "barn", "name": "Not mine", "owner_id": "someone-else"},
                      {"id": "h-gone", "barn_id": "barn", "name": "Removed", "owner_id": "owner-a",
                       "removed_custodian_user_ids": ["owner-a"]}]
    db.riders.rows = [{"id": "r-mia", "barn_id": "barn", "full_name": "Mia Lowe", "age": 11}]
    extractor = extractor or Extractor()
    return db, extractor, TestClient(app_for(db, actor, extractor=extractor))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_owner_message")


WORDS = "ask Pat if Mia can move June's Saturday lesson to Sunday"


def prepare(client, request_id="message-request-1", horse_id="h1", words=WORDS):
    return client.post(ROOT + "/prepare", json={"request_id": request_id, "horse_id": horse_id, "words": words})


def test_switch_off_is_not_found():
    _, _, client = setup()
    assert prepare(client).status_code == 404
    assert client.get(ROOT + "/capabilities").json()["enabled"] is False


@pytest.mark.parametrize("role", ["groom", "trainer", "barn_manager"])
def test_only_horse_owners_may_draft(on, role):
    _, extractor, client = setup(role=role)
    assert prepare(client).status_code == 403 and extractor.calls == []


@pytest.mark.parametrize("plan,status", [(None, None), ("individual_owner", "canceled"), ("free_owner", "active")])
def test_paid_coverage_is_required_as_for_the_horse_week(on, plan, status):
    _, extractor, client = setup(plan=plan, status=status)
    assert prepare(client).status_code == 403 and extractor.calls == []


@pytest.mark.parametrize("horse_id", ["h2", "missing"])
def test_only_a_horse_the_owner_owns(on, horse_id):
    _, extractor, client = setup()
    assert prepare(client, horse_id=horse_id).status_code == 404 and extractor.calls == []


def test_an_owner_left_on_the_removed_list_keeps_their_horse(on):
    _, _, client = setup()
    assert prepare(client, horse_id="h-gone").status_code == 201   # FD-27: the list never fences an owner


def test_the_draft_fills_only_a_subject_and_body_and_sends_nothing(on):
    db, extractor, client = setup()
    made = prepare(client)
    assert made.status_code == 201, made.text
    body = made.json()
    assert body["draft"] == {"horse_id": "h1", "subject": "Moving June's lesson",
                             "body": "Hi, could we move June's Saturday lesson to Sunday? Thanks."}
    assert body["sent"] is False and body["recipients_drafted"] is False and body["effect"] == "form_prefill_only"
    assert db.messages.rows == []
    sent = json.loads(extractor.calls[0]["text"])
    assert "Mia" not in sent["words"] and "the rider" in sent["words"] and sent["horse"] == "June"
    replay = prepare(client)
    assert replay.status_code == 201 and replay.json()["job"]["id"] == body["job"]["id"] and len(extractor.calls) == 1


def test_a_draft_without_a_horse_names_none(on):
    _, extractor, client = setup()
    made = client.post(ROOT + "/prepare", json={"request_id": "message-request-2", "words": "Thank you for this week"})
    assert made.status_code == 201, made.text
    assert made.json()["draft"]["horse_id"] is None and json.loads(extractor.calls[0]["text"])["horse"] is None


def test_withholding_names_never_cuts_the_words(on):
    _, extractor, client = setup()
    words = "Mia and Mia Lowe both; Mia's lesson; ends here: thanks"
    assert prepare(client, words=words).status_code == 201
    sent = json.loads(extractor.calls[0]["text"])["words"]
    assert sent.endswith("thanks") and "Mia" not in sent and "Lowe" not in sent


def test_a_reused_request_id_with_other_words_is_refused(on):
    _, _, client = setup()
    assert prepare(client).status_code == 201
    assert prepare(client, words="Something else entirely").status_code == 409


def test_losing_coverage_hides_the_draft(on):
    db, _, client = setup()
    job_id = prepare(client).json()["job"]["id"]
    db.users.rows[0]["subscription_status"] = "canceled"
    assert client.get(f"{ROOT}/jobs/{job_id}").status_code == 403


def test_the_generic_draft_route_cannot_create_one(on):
    _, extractor, client = setup()
    made = client.post("/api/ai/draft-jobs", json={"source_type": "owner_message", "requested_output": "owner_message_draft",
                                                   "source_text": WORDS})
    assert made.status_code == 403 and extractor.calls == []


def test_a_one_letter_name_never_cuts_the_words(on):
    """Three one-letter names (5 characters) grow to 29: a cap of five times the length cut this to 25."""
    db, extractor, client = setup()
    db.riders.rows.append({"id": "r-j", "barn_id": "barn", "full_name": "Jo Small", "preferred_name": "J", "age": 9})
    assert prepare(client, words="J J J").status_code == 201
    assert json.loads(extractor.calls[0]["text"])["words"] == "the rider the rider the rider"
