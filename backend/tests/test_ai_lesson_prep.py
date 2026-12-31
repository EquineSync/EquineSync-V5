"""FF-38-R011, Trainer T1: the cited lesson prep note (AI_FEATURES=assistant_lesson_prep).

Actual routes and parser with an in-memory DB; no provider, network or Mongo.
"""
from copy import deepcopy
import json

import pytest
from fastapi.testclient import TestClient

from services.ai_draft_extractor import normalize_draft_payload
import test_ai_care_checklists as care_tests
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_draft_pipeline import app_for

ROOT = "/api/ai/summaries/lesson-prep"
LESSON_AT = "2026-11-02T16:00:00+00:00"


def matches(row, query):
    """The operators the lesson prep reads use, including array membership."""
    for key, want in query.items():
        if key == "$and":
            if not all(matches(row, part) for part in want):
                return False
            continue
        if key == "$or":
            if not any(matches(row, part) for part in want):
                return False
            continue
        actual = care_tests.field(row, key)
        if isinstance(want, dict) and want and all(op.startswith("$") for op in want):
            for op, arg in want.items():
                values = actual if isinstance(actual, list) else [actual]
                ok = {"$in": lambda: any(v in arg for v in values), "$nin": lambda: not any(v in arg for v in values),
                      "$ne": lambda: arg not in values, "$lt": lambda: actual is not None and actual < arg,
                      "$lte": lambda: actual is not None and actual <= arg, "$gt": lambda: actual is not None and actual > arg,
                      "$gte": lambda: actual is not None and actual >= arg,
                      "$exists": lambda: (actual is not None) == arg}[op]()
                if not ok:
                    return False
        elif isinstance(actual, list) and not isinstance(want, list):
            if want not in actual:
                return False
        elif actual != want:
            return False
    return True


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, key, direction=1):
        for name, way in reversed(key if isinstance(key, list) else [(key, direction)]):
            self.rows = sorted(self.rows, key=lambda row: str(care_tests.field(row, name) or ""), reverse=way < 0)
        return self

    def limit(self, limit):
        self.rows = self.rows[:limit]
        return self

    async def to_list(self, length):
        return self.rows[:length]


class Collection(care_tests.Collection):
    async def find_one(self, query, projection=None, **kwargs):
        for row in self.rows:
            if matches(row, query):
                out = deepcopy(row)
                if projection and any(v == 1 for v in projection.values()):
                    out = {k: v for k, v in out.items() if projection.get(k) == 1}
                elif projection:
                    for k, v in projection.items():
                        if v == 0:
                            out.pop(k, None)
                return out
        return None

    def find(self, query, projection=None, **kwargs):
        return Cursor([deepcopy(r) for r in self.rows if matches(r, query)])

    async def count_documents(self, query, **kwargs):
        return sum(1 for r in self.rows if matches(r, query))


class DB(care_tests.DB):
    def __getitem__(self, name):
        if name not in self:
            self[name] = Collection()
        return dict.__getitem__(self, name)


class Extractor:
    def __init__(self):
        self.calls = []

    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        points = [{"source_ids": ["stall_rest:sr1"], "text": "June is on stall rest for an abscess; turnout none."},
                  {"source_ids": ["rider_goals:r1", "past_lesson:old1"], "text": "The rider is working toward a first show; last time was canter transitions."},
                  {"source_ids": ["lesson:other"], "text": "Invented lesson."},
                  {"source_ids": [], "text": "June looks fit to jump today."}]
        return normalize_draft_payload({"cited_summary": {"points": points}}, source_type="cited_summary")


def setup(*, role="trainer", rider_age=12, trainer="trainer-a"):
    db = DB()
    actor = {"id": trainer, "barn_id": "barn", "role": role, "email_verified": True}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.horses.rows = [{"id": "h1", "barn_id": "barn", "name": "Juniper", "barn_name": "June"}]
    db.riders.rows = [{"id": "r1", "barn_id": "barn", "full_name": "Sam Rivera", "age": rider_age,
                       "goals": "Sam wants to show at the spring schooling show."}]
    db.lessons.rows = [
        {"id": "l1", "barn_id": "barn", "rider_id": "r1", "horse_id": "h1", "trainer_id": "trainer-a", "start_time": LESSON_AT,
         "duration_min": 45, "focus": "Canter work", "notes": "Sam asked to try the small course."},
        {"id": "old1", "barn_id": "barn", "rider_id": "r1", "horse_id": "h1", "trainer_id": "trainer-a",
         "start_time": "2026-10-26T16:00:00+00:00", "focus": "Canter transitions", "notes": "Sam kept a steady rhythm.", "completed": True},
        {"id": "other", "barn_id": "barn", "rider_id": "r2", "horse_id": "h1", "trainer_id": "trainer-b",
         "start_time": "2026-10-28T10:00:00+00:00", "focus": "Flatwork", "notes": "Private notes about another rider, Alex."},
        {"id": "l-b", "barn_id": "barn", "rider_id": "r2", "horse_id": "h1", "trainer_id": "trainer-b", "start_time": LESSON_AT},
    ]
    db.training.rows = [{"id": "t1", "barn_id": "barn", "horse_id": "h1", "trainer_id": "trainer-a", "date": "2026-10-30",
                         "discipline": "jumping", "exercises": "Grid work", "notes": "Sam's horse was fresh.", "rating": 4},
                        {"id": "t-b", "barn_id": "barn", "horse_id": "h1", "trainer_id": "trainer-b", "date": "2026-10-31",
                         "notes": "Trainer B's private session with Alex."}]
    db.stall_rest_orders.rows = [{"id": "sr1", "barn_id": "barn", "horse_id": "h1", "reason": "Abscess",
                                  "restrictions": {"turnout": "none", "notes": "excluded"}, "ended_at": None}]
    db.care_misses.rows = [{"id": "m1", "barn_id": "barn", "horse_ids": ["h1"], "task_title": "Evening hay", "acknowledged_at": None}]
    extractor = Extractor()
    return db, extractor, TestClient(app_for(db, actor, extractor=extractor))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_lesson_prep")


def test_switch_off_refuses_every_route():
    _, _, client = setup()
    for path in ("/offered", "/context?subject=l1", "/jobs"):
        assert client.get(ROOT + path).status_code == 404
    assert client.post(ROOT + "/prepare", content=b"{bad", headers={"content-type": "application/json"}).status_code == 404


def test_offered_and_the_subject_is_required(on):
    _, _, client = setup()
    assert client.get(ROOT + "/offered").json()["offered"] is True
    assert client.get(ROOT + "/context").status_code == 422
    assert client.get(ROOT + "/context?subject=bad%20id").status_code == 422
    # The day plan is not about one record.
    assert client.get("/api/ai/summaries/day-plan/context?subject=l1").status_code in (404, 422)


@pytest.mark.parametrize("role", ["barn_manager", "barn_owner", "groom", "horse_owner", "rider"])
def test_only_trainers_may_ask(on, role):
    _, _, client = setup(role=role)
    assert client.get(ROOT + "/offered").status_code == 403


def test_another_trainers_lesson_is_not_found(on):
    _, _, client = setup()
    assert client.get(ROOT + "/context?subject=l-b").status_code == 404
    assert client.get(ROOT + "/context?subject=missing").status_code == 404


def test_a_minor_riders_name_never_reaches_the_provider(on):
    _, extractor, client = setup(rider_age=12)
    ctx = client.get(ROOT + "/context?subject=l1").json()
    ids = [s["id"] for s in ctx["sources"]]
    assert ids[:4] == ["lesson:l1", "stall_rest:sr1", "miss:m1", "rider_goals:r1"]
    assert {"past_lesson:old1", "training:t1", "horse_lesson:other"} <= set(ids)
    assert ctx["scope"]["rider"] == "the rider" and ctx["scope"]["rider_name_withheld"] is True
    text = json.dumps(ctx)
    for hidden in ("Sam", "Rivera", "Alex", "Private notes", "excluded", '"rating"', "l-b", "t-b", "Trainer B"):
        assert hidden not in text, hidden
    assert "the rider wants to show" in text and "the rider kept a steady rhythm" in text
    other = next(s for s in ctx["sources"] if s["id"] == "horse_lesson:other")
    assert set(other["values"]) == {"start_time", "focus"}
    made = client.post(ROOT + "/prepare", json={"request_id": "prep-request-1", "source_version": ctx["source_version"], "subject": "l1"})
    assert made.status_code == 201, made.text
    assert "Sam" not in extractor.calls[0]["text"] and "Rivera" not in extractor.calls[0]["text"]


def test_an_adult_rider_is_named(on):
    _, _, client = setup(rider_age=34)
    ctx = client.get(ROOT + "/context?subject=l1").json()
    assert ctx["scope"]["rider"] == "Sam Rivera" and ctx["scope"]["rider_name_withheld"] is False
    assert "Sam wants to show" in json.dumps(ctx)


def test_a_prep_note_cites_records_judges_no_fitness_and_changes_nothing(on):
    db, extractor, client = setup()
    before = deepcopy([db.lessons.rows, db.training.rows, db.stall_rest_orders.rows])
    ctx = client.get(ROOT + "/context?subject=l1").json()
    made = client.post(ROOT + "/prepare", json={"request_id": "prep-request-2", "source_version": ctx["source_version"], "subject": "l1"})
    assert made.status_code == 201, made.text
    view = client.get(ROOT + "/create-receipts/prep-request-2").json()
    assert [p["text"] for p in view["summary"]["points"]] == [
        "June is on stall rest for an abscess; turnout none.",
        "The rider is working toward a first show; last time was canter transitions."]
    assert view["summary"]["dropped_uncited_points"] == 2 and "fit to jump" not in json.dumps(view)
    assert view["subject"] == "l1" and view["notice"].startswith("A private note")
    assert [db.lessons.rows, db.training.rows, db.stall_rest_orders.rows] == before
    # Another lesson's request id cannot replay this one.
    other = client.post(ROOT + "/prepare", json={"request_id": "prep-request-2", "source_version": ctx["source_version"], "subject": "old1"})
    assert other.status_code == 409
    # The lesson changes: the stored note says it is no longer current.
    db.lessons.rows[0]["focus"] = "Jumping"
    assert client.get(ROOT + "/jobs/" + made.json()["job"]["id"]).json()["source_current"] is False
    listed = client.get(ROOT + "/jobs?subject=l1").json()["jobs"]
    assert [j["id"] for j in listed] == [made.json()["job"]["id"]]


def test_a_cancelled_lesson_is_refused(on):
    db, _, client = setup()
    db.lessons.rows[0]["cancelled"] = True
    assert client.get(ROOT + "/context?subject=l1").status_code == 409


def test_names_are_withheld_through_hyphens_accents_cuts_and_substitutions(on):
    db, _, client = setup(rider_age=12)
    db.riders.rows[0]["full_name"] = "José Rivera-Cruz"
    db.riders.rows.append({"id": "r9", "barn_id": "barn", "full_name": "Mary-Anne O'Neil", "age": 10})
    lesson = db.lessons.rows[0]
    lesson.update(substitute_rider_id="r1", rider_id="r9",
                  notes="Jose and Cruz swapped in for Mary; Neil's pony is lame. " + "x" * 990 + " José")
    text = json.dumps(client.get(ROOT + "/context?subject=l1").json())
    for leaked in ("Jose", "José", "Cruz", "Rivera", "Mary", "Anne", "Neil"):
        assert leaked not in text, leaked


def test_the_substitute_horse_is_the_one_summarised_and_cancelled_lessons_are_not_history(on):
    db, _, client = setup()
    db.horses.rows.append({"id": "h2", "barn_id": "barn", "name": "Comet"})
    db.lessons.rows[0]["substitute_horse_id"] = "h2"
    db.lessons.rows.append({"id": "c-old", "barn_id": "barn", "rider_id": "r1", "horse_id": "h2", "trainer_id": "trainer-a",
                            "start_time": "2026-10-20T10:00:00+00:00", "focus": "Cancelled focus", "cancelled": True})
    db.lessons.rows.append({"id": "h2-old", "barn_id": "barn", "rider_id": "r3", "horse_id": "h2", "trainer_id": "trainer-a",
                            "start_time": "2026-10-21T10:00:00+00:00", "focus": "Comet flatwork"})
    ctx = client.get(ROOT + "/context?subject=l1").json()
    ids = [s["id"] for s in ctx["sources"]]
    assert ctx["scope"]["horse"] == "Comet"
    assert "stall_rest:sr1" not in ids and "training:t1" not in ids  # June's records, not Comet's
    assert "horse_lesson:h2-old" in ids and "past_lesson:c-old" not in ids and "horse_lesson:c-old" not in ids


def test_no_minors_name_anywhere_in_the_barn_reaches_the_provider(on):
    db, _, client = setup(rider_age=34)  # this lesson's rider is an adult and is named
    db.riders.rows += [{"id": "r-mia", "barn_id": "barn", "full_name": "Mia Søren", "age": 11},
                       {"id": "r-luk", "barn_id": "barn", "full_name": "Łukasz Nowak", "age": 9}]
    db.training.rows[0]["notes"] = "Mia struggled with the grid; Soren cheered; Lukasz watched."
    db.stall_rest_orders.rows[0]["reason"] = "Kicked by Mia's pony"
    db.care_misses.rows[0]["task_title"] = "Lukasz's evening hay"
    text = json.dumps(client.get(ROOT + "/context?subject=l1").json())
    for leaked in ("Mia", "Søren", "Soren", "Łukasz", "Lukasz", "Nowak"):
        assert leaked not in text, leaked
    assert "Sam Rivera" in text  # an adult rider is still named


def test_training_follows_the_ridden_horse_and_skips_cancelled_sessions(on):
    db, _, client = setup()
    db.horses.rows.append({"id": "h2", "barn_id": "barn", "name": "Comet"})
    db.lessons.rows[0]["substitute_horse_id"] = "h2"
    db.training.rows += [
        {"id": "t-sub", "barn_id": "barn", "horse_id": "h1", "substitute_horse_id": "h2", "trainer_id": "trainer-a", "date": "2026-10-29"},
        {"id": "t-cancel", "barn_id": "barn", "horse_id": "h2", "trainer_id": "trainer-a", "date": "2026-10-28", "cancelled": True},
    ]
    ids = [s["id"] for s in client.get(ROOT + "/context?subject=l1").json()["sources"]]
    assert "training:t-sub" in ids and "training:t-cancel" not in ids and "training:t1" not in ids


def test_free_text_in_date_and_name_fields_is_withheld_too(on):
    db, extractor, client = setup(rider_age=34)
    db.riders.rows.append({"id": "r-mia", "barn_id": "barn", "full_name": "Mia Lowe", "age": 11})
    db.stall_rest_orders.rows[0]["review_date"] = "after Mia's lesson"
    db.horses.rows[0]["barn_name"] = "Mia's June"
    ctx = client.get(ROOT + "/context?subject=l1").json()
    # The trainer's own screen names the horse as its record does; nothing else there, and nothing sent, holds the name.
    assert ctx.pop("shown") == {"horse": "Mia's June"}
    assert "Mia" not in json.dumps(ctx)
    made = client.post(ROOT + "/prepare", json={"request_id": "prep-names-1", "source_version": ctx["source_version"], "subject": "l1"})
    assert made.status_code == 201, made.text
    assert "Mia" not in extractor.calls[0]["text"] and "the horse" in extractor.calls[0]["text"]


def test_too_many_riders_to_check_fails_closed(on, monkeypatch):
    from core import ai_lesson_prep
    db, _, client = setup()
    monkeypatch.setattr(ai_lesson_prep, "MAX_RIDERS", 1)
    db.riders.rows.append({"id": "r-x", "barn_id": "barn", "full_name": "Extra Rider", "age": 30})
    assert client.get(ROOT + "/context?subject=l1").status_code == 422
