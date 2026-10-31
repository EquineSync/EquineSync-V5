"""FF-38-R011, Trainer package T3: an owner update drafted from the week's shared training
(AI_FEATURES=assistant_owner_update). Actual routes and parser with the in-memory DB of the
day-plan tests; no provider, network or Mongo."""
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

ROOT = "/api/ai/summaries/owner-update"
TODAY = datetime.now(timezone.utc).date()


def day(n):
    return (TODAY - timedelta(days=n)).isoformat()


class Extractor:
    def __init__(self):
        self.calls = []

    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        points = [{"source_ids": ["training:t-shared"], "text": "June worked well on transitions this week."},
                  {"source_ids": [], "text": "June seems sound."}]
        return normalize_draft_payload({"cited_summary": {"points": points}}, source_type="cited_summary")


def session(sid, **extra):
    return {"id": sid, "barn_id": "barn", "horse_id": "h1", "trainer_id": "trainer", "date": day(1), "owner_visible": True,
            "discipline": "Flatwork", "exercises": "Transitions", "homework": "Halts", "notes": "Private: slight heat left fore",
            "rating": 4, "safety_stop": False, "suitability_status": "suitable", "trainer_name": "Taylor Trainer", **extra}


def setup(role="trainer"):
    db = DB()
    actor = {"id": "trainer", "barn_id": "barn", "role": role, "email_verified": True}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.horses.rows = [{"id": "h1", "barn_id": "barn", "name": "Juniper", "barn_name": "June"},
                      {"id": "h-far", "barn_id": "elsewhere", "name": "Far"}]
    db.riders.rows = [{"id": "r-mia", "barn_id": "barn", "full_name": "Mia Lowe", "age": 11}]
    db.training.rows = [
        session("t-shared", exercises="Transitions with Mia"),
        session("t-private", owner_visible=False, exercises="Unshared grid work"),
        session("t-old", date=day(9), exercises="Old work"),
        session("t-future", date=day(-2), exercises="Booked ahead"),
        session("t-other-trainer", trainer_id="someone-else", exercises="Another trainer's work"),
        session("t-other-horse", horse_id="h2", exercises="Other horse"),
        session("t-cancelled", status="cancelled", exercises="Cancelled work"),
    ]
    db.lessons.rows = [{"id": "l1", "barn_id": "barn", "horse_id": "h1", "trainer_id": "trainer", "start_time": day(1) + "T10:00:00+00:00",
                        "notes": "Lesson notes the owner never sees"}]
    extractor = Extractor()
    return db, extractor, TestClient(app_for(db, actor, extractor=extractor))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_owner_update")


def test_switch_off_is_not_found():
    _, _, client = setup()
    assert client.get(ROOT + "/context", params={"subject": "h1"}).status_code == 404


@pytest.mark.parametrize("role", ["groom", "horse_owner", "barn_owner", "working_student"])
def test_only_trainers_may_ask(on, role):
    _, _, client = setup(role=role)
    assert client.get(ROOT + "/context", params={"subject": "h1"}).status_code == 403


@pytest.mark.parametrize("subject", ["h-far", "missing"])
def test_only_a_horse_the_trainer_may_read(on, subject):
    _, _, client = setup()
    assert client.get(ROOT + "/context", params={"subject": subject}).status_code == 404


def test_only_this_weeks_shared_training_and_only_what_the_owner_sees(on):
    db, _, client = setup()
    ctx = client.get(ROOT + "/context", params={"subject": "h1"}).json()
    assert [s["id"] for s in ctx["sources"]] == ["training:t-shared"]
    values = ctx["sources"][0]["values"]
    assert set(values) <= {"date", "discipline", "exercises", "homework", "trainer_name"}
    text = json.dumps(ctx)
    for hidden in ("Unshared grid work", "Old work", "Booked ahead", "Another trainer's work", "Other horse", "Cancelled work",
                   "slight heat", "Lesson notes", "suitable", "Mia"):
        assert hidden not in text, hidden  # unshared, outside the week, not this trainer's, private fields, lessons, minors


def test_a_draft_cites_shared_logs_and_writes_nothing(on):
    db, extractor, client = setup()
    before = deepcopy([db.training.rows, db.owner_updates.rows if "owner_updates" in db else []])
    ctx = client.get(ROOT + "/context", params={"subject": "h1"}).json()
    made = client.post(ROOT + "/prepare", json={"request_id": "owner-update-1", "source_version": ctx["source_version"], "subject": "h1"})
    assert made.status_code == 201, made.text
    view = client.get(ROOT + "/create-receipts/owner-update-1").json()
    assert [p["text"] for p in view["summary"]["points"]] == ["June worked well on transitions this week."]
    assert view["summary"]["dropped_uncited_points"] == 1
    assert "Mia" not in extractor.calls[0]["text"] and "heat" not in extractor.calls[0]["text"]
    assert [db.training.rows, db.owner_updates.rows if "owner_updates" in db else []] == before


def test_a_covered_trainers_shared_sessions_count_and_losing_the_horse_hides_them(on, monkeypatch):
    db, _, client = setup()

    async def covers(db_, reader):
        return ["someone-else"]
    monkeypatch.setattr("core.barn_grants.cover_grantor_ids", covers)
    ids = [s["id"] for s in client.get(ROOT + "/context", params={"subject": "h1"}).json()["sources"]]
    assert "training:t-other-trainer" in ids
    db.horses.rows[0][REMOVED_FIELD] = ["trainer"]
    assert client.get(ROOT + "/context", params={"subject": "h1"}).status_code == 404


def test_a_session_this_horse_only_substituted_in_is_never_shared_with_this_owner(on):
    db, _, client = setup()
    db.training.rows += [session("t-sub", horse_id="h2", substitute_horse_id="h1", exercises="Alice's private goal: regionals"),
                         session("t-swapped", substitute_horse_id="h3", exercises="Work another horse did")]
    text = json.dumps(client.get(ROOT + "/context", params={"subject": "h1"}).json())
    assert "regionals" not in text and "t-sub" not in text and "Work another horse did" not in text
    assert "training:t-shared" in text
