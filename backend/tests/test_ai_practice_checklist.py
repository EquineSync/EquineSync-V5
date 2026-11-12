"""FF-16-R003: draft practice checklist items (AI_FEATURES=assistant_practice_checklist, founder C88).

Actual routes and parser with an in-memory DB; no provider, network or Mongo. Saving a confirmed item, and the note
riders see, are in test_practice_assignments.py.
"""
import asyncio
from copy import deepcopy
import json

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from core import ai_practice_checklist as apc
from services.ai_draft_extractor import normalize_draft_payload
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_draft_pipeline import app_for
from test_ai_lesson_prep import DB, LESSON_AT

ROOT = "/api/ai/summaries/practice-checklist"
NOTES = "lesson_notes:l1"
EARLIER = "lesson_notes:old1"
GOALS = "rider_goals:r1"


class Extractor:
    def __init__(self, points=None):
        self.calls, self.points = [], points

    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        return normalize_draft_payload({"cited_summary": {"points": self.points or []}}, source_type="cited_summary")


def setup(*, role="trainer", rider_age=12, trainer="trainer-a", points=None):
    db = DB()
    actor = {"id": trainer, "barn_id": "barn", "role": role, "email_verified": True}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.horses.rows = [{"id": "h1", "barn_id": "barn", "name": "Juniper", "barn_name": "June"}]
    db.riders.rows = [{"id": "r1", "barn_id": "barn", "full_name": "Sam Rivera", "age": rider_age, "minor_status": "minor_13_to_17" if rider_age < 18 else "adult",
                       "goals": "Sam wants to show at the spring schooling show.", "trainer_id": "trainer-a"}]
    db.lessons.rows = [
        {"id": "l1", "barn_id": "barn", "rider_id": "r1", "horse_id": "h1", "trainer_id": "trainer-a", "start_time": LESSON_AT,
         "duration_min": 45, "focus": "Canter work", "notes": "Sam asked to try the small course.", "safety_stop": True, "suitability_status": "held"},
        {"id": "old1", "barn_id": "barn", "rider_id": "r1", "horse_id": "h1", "trainer_id": "trainer-a",
         "start_time": "2026-10-26T16:00:00+00:00", "focus": "Transitions", "notes": "Sam kept a steady rhythm."},
        {"id": "gone", "barn_id": "barn", "rider_id": "r1", "horse_id": "h1", "trainer_id": "trainer-a", "deleted_at": "2026-10-27",
         "start_time": "2026-10-20T16:00:00+00:00", "focus": "Deleted", "notes": "A deleted lesson's notes."},
        {"id": "b-old", "barn_id": "barn", "rider_id": "r1", "horse_id": "h1", "trainer_id": "trainer-b",
         "start_time": "2026-10-28T10:00:00+00:00", "focus": "Flatwork", "notes": "Trainer B's own notes."},
        {"id": "l-b", "barn_id": "barn", "rider_id": "r1", "horse_id": "h1", "trainer_id": "trainer-b", "start_time": LESSON_AT,
         "notes": "Trainer B's notes on the covered lesson."},
        {"id": "x1", "barn_id": "barn", "rider_id": "r2", "horse_id": "h1", "trainer_id": "trainer-a",
         "start_time": "2026-10-29T10:00:00+00:00", "notes": "Another rider's lesson."},
    ]
    db.stall_rest_orders.rows = [{"id": "sr1", "barn_id": "barn", "horse_id": "h1", "reason": "Abscess", "ended_at": None}]
    db.care_misses.rows = [{"id": "m1", "barn_id": "barn", "horse_ids": ["h1"], "task_title": "Evening hay", "acknowledged_at": None}]
    extractor = Extractor(points)
    return db, extractor, TestClient(app_for(db, actor, extractor=extractor))


def picked(client, *selected, subject="l1"):
    return client.get(ROOT + "/context", params={"subject": subject, "selected": list(selected)}).json()


def prepare(client, rid, *selected):
    ctx = picked(client, *selected)
    made = client.post(ROOT + "/prepare", json={"request_id": rid, "source_version": ctx["source_version"], "subject": "l1", "selected": list(selected)})
    assert made.status_code == 201, made.text
    return client.get(ROOT + "/create-receipts/" + rid).json()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_practice_checklist")
    monkeypatch.setenv("TRAINING_FEATURES", "practice")


def test_off_unless_both_switches_are_on(monkeypatch):
    _, _, client = setup()
    assert client.get(ROOT + "/offered").status_code == 404
    monkeypatch.setenv("AI_FEATURES", "assistant_practice_checklist")
    assert client.get(ROOT + "/offered").status_code == 404  # no practice list to save to
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    assert client.get(ROOT + "/offered").json()["offered"] is True


@pytest.mark.parametrize("role", ["barn_manager", "barn_owner", "groom", "horse_owner", "rider"])
def test_only_trainers_may_ask(on, role):
    _, _, client = setup(role=role)
    assert client.get(ROOT + "/offered").status_code == 403


def test_another_trainers_lesson_is_not_found(on):
    _, _, client = setup()
    assert client.get(ROOT + "/context?subject=l-b").status_code == 404


def test_a_trainer_who_cannot_keep_the_riders_list_is_refused_before_anything_is_sent(on, monkeypatch):
    from core import barn_grants
    db, extractor, client = setup()
    db.riders.rows[0]["trainer_id"] = "someone-else"
    db.lessons.rows = [row for row in db.lessons.rows if row["trainer_id"] == "trainer-b"]

    async def covers(db, reader):
        return ["trainer-b"]
    monkeypatch.setattr(barn_grants, "cover_grantor_ids", covers)
    assert client.get(ROOT + "/context?subject=l-b").status_code == 403
    assert extractor.calls == []


def test_a_replaced_trainer_cannot_draft_and_the_substitute_gets_facts_only(on):
    db, _, client = setup()
    db.lessons.rows[0]["substitute_trainer_id"] = "trainer-b"
    assert client.get(ROOT + "/context?subject=l1").status_code == 404
    db, _, client = setup(trainer="trainer-b")
    db.lessons.rows[0]["substitute_trainer_id"] = "trainer-b"
    ctx = client.get(ROOT + "/context?subject=l1").json()
    assert [s["id"] for s in ctx["sources"]] == ["lesson:l1"] and NOTES not in {c["id"] for c in ctx["choices"]}


def test_a_guardians_contact_restriction_stops_the_draft(on, monkeypatch):
    from fastapi import HTTPException
    from core import minor_contact_restrictions as mcr

    async def refused(*args, **kwargs):
        raise HTTPException(403, "Restricted.")
    monkeypatch.setattr(mcr, "enforce_for_sender", refused)
    db, _, client = setup(rider_age=12)
    db.riders.rows[0]["student_profile_id"] = "s1"
    assert client.get(ROOT + "/context?subject=l1").status_code == 403


def test_only_lesson_facts_are_sent_until_the_trainer_picks_more(on):
    _, extractor, client = setup(rider_age=34, points=[{"source_ids": ["lesson:l1"], "text": "Practise two-point at the walk."}])
    ctx = client.get(ROOT + "/context?subject=l1").json()
    assert [s["id"] for s in ctx["sources"]] == ["lesson:l1"]
    assert {c["id"] for c in ctx["choices"]} == {GOALS, NOTES, EARLIER}
    assert "the small course" not in json.dumps(ctx["sources"])
    assert "the small course" not in json.dumps(ctx["choices"])
    prepare(client, "chk-request-1")
    sent = extractor.calls[0]["text"]
    assert "Canter work" in sent
    for held in ("small course", "steady rhythm", "schooling show"):
        assert held not in sent


def test_the_picked_records_are_sent_and_rechecked_against_the_same_pick(on):
    db, extractor, client = setup(rider_age=34, points=[{"source_ids": [NOTES], "text": "Walk the small course first."}])
    view = prepare(client, "chk-request-2", NOTES)
    assert "small course" in extractor.calls[0]["text"] and "steady rhythm" not in extractor.calls[0]["text"]
    assert [p["text"] for p in view["summary"]["points"]] == ["Walk the small course first."]
    assert view["source_current"] is True
    # A record the trainer did not pick changing does not make this draft stale; a picked one does.
    db.lessons.rows[1]["notes"] = "Changed."
    assert client.get(ROOT + "/create-receipts/chk-request-2").json()["source_current"] is True
    db.lessons.rows[0]["notes"] = "Changed too."
    assert client.get(ROOT + "/create-receipts/chk-request-2").json()["source_current"] is False


def test_a_different_pick_does_not_match_the_version_shown(on):
    _, _, client = setup()
    ctx = picked(client)
    made = client.post(ROOT + "/prepare", json={"request_id": "chk-request-3", "source_version": ctx["source_version"], "subject": "l1", "selected": [NOTES]})
    assert made.status_code == 409


def test_nothing_private_or_anyone_elses_is_offered_or_sent(on):
    _, _, client = setup(rider_age=34)
    ctx = picked(client, GOALS, NOTES, EARLIER)
    text = json.dumps({k: ctx[k] for k in ("sources", "choices", "scope")})
    for hidden in ("Trainer B", "Another rider", "Deleted", "A deleted lesson", "Abscess", "Evening hay", "safety_stop", "suitability"):
        assert hidden not in text, hidden


def test_a_minors_goals_stay_out_and_their_name_is_withheld(on):
    _, extractor, client = setup(rider_age=12, points=[{"source_ids": ["lesson:l1"], "text": "Practise two-point at the walk."}])
    ctx = picked(client, GOALS, NOTES)
    assert GOALS not in {c["id"] for c in ctx["choices"]} and GOALS not in {s["id"] for s in ctx["sources"]}
    assert ctx["scope"]["rider"] == "the rider" and ctx["scope"]["rider_name_withheld"] is True
    assert "the rider asked to try the small course" in json.dumps(ctx["sources"])
    prepare(client, "chk-request-4", NOTES)
    assert "Sam" not in extractor.calls[0]["text"] and "Rivera" not in extractor.calls[0]["text"]


def test_a_substituted_lessons_focus_and_notes_go_to_nobody(on):
    # They were written at booking for the booked rider: the substitute didn't get them, and that rider didn't ride it.
    db, _, client = setup(rider_age=34)
    db.lessons.rows[1]["substitute_rider_id"] = "r2"
    db.lessons.rows.append({"id": "swap", "barn_id": "barn", "rider_id": "r2", "substitute_rider_id": "r1", "trainer_id": "trainer-a",
                            "start_time": "2026-10-25T16:00:00+00:00", "focus": "Booked for someone else", "notes": "About the booked rider."})
    db.lessons.rows.append({"id": "same", "barn_id": "barn", "rider_id": "r1", "substitute_rider_id": "r1", "trainer_id": "trainer-a",
                            "start_time": "2026-10-24T16:00:00+00:00", "notes": "The form re-saved the same rider."})
    ids = {c["id"] for c in picked(client)["choices"]}
    assert EARLIER not in ids and "lesson_notes:swap" not in ids and "lesson_notes:same" in ids
    ctx = picked(client, "lesson_notes:swap", subject="swap")
    assert [s["id"] for s in ctx["sources"]] == ["lesson:swap"] and ctx["sources"][0]["values"]["focus"] is None
    assert "lesson_notes:swap" not in {c["id"] for c in ctx["choices"]}
    assert "Booked for someone else" not in json.dumps(ctx) and "About the booked rider" not in json.dumps(ctx)


def test_a_stale_adult_label_with_a_typed_minor_age_still_withholds_the_name(on):
    db, extractor, client = setup(rider_age=15, points=[{"source_ids": ["lesson:l1"], "text": "Practise two-point at the walk."}])
    db.riders.rows[0]["minor_status"] = "adult"
    db.lessons.rows[0]["focus"] = "Sam's canter work"
    ctx = picked(client, NOTES)
    assert ctx["scope"]["rider_name_withheld"] is True
    assert "Sam" not in json.dumps(ctx["sources"]) and "Sam" not in json.dumps(ctx["scope"])
    prepare(client, "chk-request-7", NOTES)
    assert "Sam" not in extractor.calls[0]["text"] and "r1" not in json.dumps(ctx["scope"])


def test_a_barn_mate_with_a_stale_adult_label_is_not_named_either(on):
    db, _, client = setup(rider_age=34)
    db.riders.rows.append({"id": "r9", "barn_id": "barn", "full_name": "Mia Chen", "minor_status": "adult", "age": 15})
    db.lessons.rows[0]["notes"] = "Rode alongside Mia Chen."
    assert "Mia" not in json.dumps(picked(client, NOTES)["sources"])


def test_a_resend_with_a_pick_that_has_since_gone_returns_the_same_draft(on):
    db, extractor, client = setup(rider_age=34, points=[{"source_ids": ["lesson:l1"], "text": "Practise two-point at the walk."}])
    ctx = picked(client, NOTES)
    first = {"request_id": "chk-request-9", "source_version": ctx["source_version"], "subject": "l1", "selected": [NOTES]}
    assert client.post(ROOT + "/prepare", json=first).status_code == 201
    db.lessons.rows[0]["notes"] = ""
    assert client.post(ROOT + "/prepare", json=first).json()["replayed"] is True
    assert len(extractor.calls) == 1


def test_a_request_id_replayed_with_another_pick_is_refused(on):
    _, _, client = setup(rider_age=34, points=[{"source_ids": ["lesson:l1"], "text": "Practise two-point at the walk."}])
    prepare(client, "chk-request-8", NOTES)
    ctx = picked(client)
    replay = client.post(ROOT + "/prepare", json={"request_id": "chk-request-8", "source_version": ctx["source_version"], "subject": "l1"})
    assert replay.status_code == 409


def test_a_covered_lesson_gives_facts_only(on, monkeypatch):
    from core import barn_grants

    async def covers(db, reader):
        return ["trainer-b"]
    monkeypatch.setattr(barn_grants, "cover_grantor_ids", covers)
    _, _, client = setup(rider_age=34)
    ctx = picked(client, "lesson_notes:l-b", subject="l-b")
    assert [s["id"] for s in ctx["sources"]] == ["lesson:l-b"]
    assert "lesson_notes:l-b" not in {c["id"] for c in ctx["choices"]}
    assert "Trainer B" not in json.dumps(ctx["sources"])


def test_a_lesson_without_a_rider_has_nothing_to_draft(on):
    db, _, client = setup()
    db.lessons.rows[0].pop("rider_id")
    assert client.get(ROOT + "/context?subject=l1").status_code == 422


def test_at_most_eight_cited_items_and_uncited_or_judging_points_are_left_out(on):
    good = [{"source_ids": ["lesson:l1"], "text": f"Practise drill {n}."} for n in range(10)]
    bad = [{"source_ids": ["lesson:l1"], "text": "Sam is ready to jump alone."},
           {"source_ids": ["lesson:l1"], "text": "This course is safe for your level."},
           {"source_ids": [], "text": "Practise something uncited."},
           {"source_ids": ["lesson:elsewhere"], "text": "Practise something invented."}]
    _, _, client = setup(rider_age=34, points=bad + good)
    view = prepare(client, "chk-request-5")
    assert [p["text"] for p in view["summary"]["points"]] == [f"Practise drill {n}." for n in range(8)]
    assert all(p["sources"][0]["id"] == "lesson:l1" for p in view["summary"]["points"])
    assert view["summary"]["dropped_uncited_points"] == 2 and view["summary"]["left_out_points"] == 4
    assert view["effect"] == "private_review_only"


@pytest.mark.parametrize("text", [
    "You are ready to canter alone.", "Not safe yet.", "This horse is unsuitable for you.", "June is lame.", "Too much work this week.",
    "You are fit enough.", "Watch your workload.", "You should not jump yet.", "She was cleared to ride.", "That's too advanced.",
    "You shouldn't canter yet.", "You mustn\u2019t jump this week.", "This is too difficult for you.", "This course is beyond your ability.",
    "you're not prepared for canter", "Not appropriate at your level.", "That fence is hazardous.", "Don't push the horse, he is tired.",
    "Rest him; he is sore.", "You can't handle this horse yet.", "Too fast for your level.", "Make sure he does not get exhausted.",
    "You are unable to handle this horse yet.", "You could not manage the course.", "You can not jump yet.", "You may not canter yet.",
    "You are not able to ride this.", "This horse is unsuited to you.", "Ride unsafely", "Watch your work-load.", "Your capability is limited.",
    "That is too big for you.", "Too high for you.", "Too strong for you.", "He is too old.", "You are too green.", "You are strong enough to jump.",
    "He is injured.", "He has pain on the left."])
def test_judgements_are_recognised(text):
    assert apc.judges(text)


@pytest.mark.parametrize("text", [
    "Practise two-point for one lap.", "Count canter strides.", "Keep a clear line to the first fence.", "Already steady: keep the rhythm.",
    "Stretch your heels down in the warm-up.", "Ride a sound, even rhythm.", "Don't look down at the fence.", "Keep your hands level.",
    "Look beyond the fence, not down at it.", "Practise a prepared halt at X.", "Keep the horse from going too fast down the long side.",
    "Hold your position, don't let your leg go too early.", "Don't let your hands get too high.", "Hold it long enough to count three."])
def test_ordinary_items_pass(text):
    assert not apc.judges(text)


def _confirm(db, view, point, rider="r1"):
    return asyncio.run(apc.draft_reference(db, db.users.rows[0], rider, {"job_id": view["job"]["id"], "point": point}))


def test_a_saved_item_keeps_the_citations_of_its_own_place_in_the_list_shown(on):
    # The uncited and judging points before it are not counted: the position is the one the trainer saw.
    points = [{"source_ids": [], "text": "Practise something uncited."},
              {"source_ids": ["lesson:l1"], "text": "Sam is ready to jump alone."},
              {"source_ids": ["lesson:l1"], "text": "Practise two-point at the walk."},
              {"source_ids": ["lesson:l1", NOTES], "text": "Walk the small course first."}]
    db, _, client = setup(rider_age=34, points=points)
    view = prepare(client, "chk-request-10", NOTES)
    assert [p["text"] for p in view["summary"]["points"]] == ["Practise two-point at the walk.", "Walk the small course first."]
    first = _confirm(db, view, 0)
    second = _confirm(db, view, 1)
    assert first["ai_drafted"] is True and first["ai_draft_job_id"] == view["job"]["id"]
    assert [s["id"] for s in first["ai_sources"]] == ["lesson:l1"]
    assert second["ai_sources"] == [{"id": "lesson:l1", "label": "This lesson", "kind": "lesson"},
                                    {"id": NOTES, "label": "Notes on this lesson", "kind": "lesson_notes"}]


@pytest.mark.parametrize("point", [None, -1, 1, "0", True, 0.0])
def test_a_place_that_is_not_in_the_draft_is_refused(on, point):
    db, _, client = setup(rider_age=34, points=[{"source_ids": ["lesson:l1"], "text": "Practise two-point at the walk."}])
    view = prepare(client, "chk-request-11")
    with pytest.raises(HTTPException) as refused:
        _confirm(db, view, point)
    assert refused.value.status_code == 422


def test_citations_survive_the_cited_record_changing_afterwards(on):
    db, _, client = setup(rider_age=34, points=[{"source_ids": [NOTES], "text": "Walk the small course first."}])
    view = prepare(client, "chk-request-12", NOTES)
    db.lessons.rows[0]["notes"] = "Rewritten."
    assert [s["id"] for s in _confirm(db, view, 0)["ai_sources"]] == [NOTES]


def test_kinds_without_a_pick_are_unchanged(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_lesson_prep")
    _, _, client = setup(rider_age=34)
    ctx = client.get("/api/ai/summaries/lesson-prep/context?subject=l1").json()
    assert ctx["choices"] == [] and GOALS in {s["id"] for s in ctx["sources"]}
