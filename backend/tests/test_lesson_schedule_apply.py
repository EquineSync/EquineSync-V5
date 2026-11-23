"""FF-38-R007 (AI package T4): the lesson's own trainer applies a held schedule proposal.

Actual operations router (the scheduling route's own write), synthetic DB; behind
AI_FEATURES=assistant_lesson_schedule.
"""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from types import SimpleNamespace

from routes.operations import build_router
import test_ai_care_checklists as care_tests


_MISSING = object()


def _get(row, path):
    for part in path.split("."):
        if isinstance(row, list) and part.isdigit():
            row = row[int(part)] if int(part) < len(row) else _MISSING
        elif isinstance(row, dict):
            row = row.get(part, _MISSING)
        else:
            return _MISSING
    return row


def matches(row, query):
    """The shared matcher plus ranges and list-index paths (the openings' reads use both)."""
    for key, want in query.items():
        if key == "$or":
            if not any(matches(row, q) for q in want):
                return False
            continue
        got = _get(row, key)
        if isinstance(want, dict) and want and all(k.startswith("$") for k in want):
            for op, value in want.items():
                if op == "$not":
                    if matches(row, {key: value}):
                        return False
                    continue
                if op == "$regex":
                    if not (isinstance(got, str) and re.search(value, got)):
                        return False
                    continue
                ok = {"$in": lambda: got in value, "$nin": lambda: got not in value,
                      "$ne": lambda: (None if got is _MISSING else got) != value,
                      "$exists": lambda: (got is not _MISSING and got is not None) == value,
                      "$gte": lambda: got is not _MISSING and got is not None and got >= value,
                      "$gt": lambda: got is not _MISSING and got is not None and got > value,
                      "$lt": lambda: got is not _MISSING and got is not None and got < value,
                      "$lte": lambda: got is not _MISSING and got is not None and got <= value}[op]()
                if not ok:
                    return False
        elif (None if got is _MISSING else got) != want:
            return False
    return True


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, key, direction=1):
        keys = key if isinstance(key, list) else [(key, direction)]
        for name, way in reversed(keys):
            self.rows.sort(key=lambda r: str(r.get(name)), reverse=way == -1)
        return self

    def limit(self, n):
        self.rows = self.rows[:n] if n else self.rows
        return self

    async def to_list(self, n=None):
        return self.rows[:n] if n else self.rows

    def __aiter__(self):
        async def rows():
            for row in self.rows:
                yield row
        return rows()


class Collection(care_tests.Collection):
    """The shared fake, with one matcher for every read and write (the move's compare-and-set
    guard uses $exists and $or; the openings' reads use ranges)."""
    async def find_one(self, query, projection=None, **kwargs):
        for row in self.rows:
            if matches(row, query):
                out = deepcopy(row)
                if projection and any(v == 1 for v in projection.values()):
                    return {k: v for k, v in out.items() if projection.get(k) == 1}
                return {k: v for k, v in out.items() if not projection or projection.get(k) != 0}

    def find(self, query, projection=None, **kwargs):
        return Cursor([{k: v for k, v in deepcopy(r).items() if k != "_id"} for r in self.rows if matches(r, query)])

    async def update_one(self, query, update, upsert=False, **kwargs):
        for row in self.rows:
            if matches(row, query):
                row.update(update.get("$set", {}))
                for key in update.get("$unset", {}):
                    row.pop(key, None)
                for key, step in update.get("$inc", {}).items():  # the subject fences' revision
                    row[key] = row.get(key, 0) + step
                return SimpleNamespace(matched_count=1, modified_count=1)
        if upsert:  # a fence seeded before its booking's transaction (core/schedule_fences.py)
            self.rows.append({**{k: v for k, v in query.items() if not k.startswith("$")},
                              **update.get("$setOnInsert", {}), **update.get("$set", {})})
            return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=query.get("_id"))
        return SimpleNamespace(matched_count=0, modified_count=0)


class DB(care_tests.DB):
    def __getitem__(self, name):
        if name not in self:
            self[name] = Collection()
        return dict.__getitem__(self, name)

ROOT = "/api/lesson-change-proposals"
DAY = (date.today() + timedelta(days=3)).isoformat()  # always ahead: a passed time is refused


def setup(role="trainer", *, minor=False, trainer_id="trainer"):
    db = DB()
    actor = {"id": "trainer", "barn_id": "barn", "role": role, "email_verified": True}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.lessons.rows = [{"id": "lesson", "barn_id": "barn", "trainer_id": trainer_id, "rider_id": "rider", "horse_id": "horse",
                        "start_time": f"{DAY}T10:00:00+00:00", "duration_min": 30, "status": "scheduled", "updated_at": "v1"}]
    db.riders.rows = [{"id": "rider", "barn_id": "barn", "full_name": "Synthetic rider",
                       **({"birthdate": "2014-01-01", "minor_status": "under_13"} if minor else
                          {"birthdate": "1990-01-01", "minor_status": "adult"})}]
    db.ai_draft_sources.rows = [{"id": "source", "user_id": "trainer", "barn_id": "barn", "source_type": "lesson_schedule",
                                 "sha256": "a" * 64, "status": "uploaded"}]
    db.ai_draft_jobs.rows = [{"id": "job", "user_id": "trainer", "barn_id": "barn", "source_type": "lesson_schedule", "source_id": "source",
                              "source_sha256": "a" * 64, "status": "draft_ready",
                              "draft_result": {"draft_schedule_candidates": [{"date": DAY, "start_time": "11:15", "duration": 45}]}}]

    async def current():
        return deepcopy(actor)

    async def lists(*args, **kwargs):
        return []
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current, list_collection=lists, clean=lambda x: x,
                                    new_id=lambda: "event-id"), prefix="/api")
    return db, actor, TestClient(app)


SELECTION = {"job_id": "job", "lesson_id": "lesson", "candidate_index": 0, "proposed_date": DAY,
             "proposed_time": "11:15", "duration_min": 45, "arena_name": "Indoor", "reason": "Rider asked for later."}


def held(client):
    view = client.post(ROOT + "/context", json=SELECTION).json()
    made = client.post(ROOT + "/confirm", json={**SELECTION, "request_id": "request-one", "confirm_review": True,
                                                "expected_output_version": view["output_version"], "context_version": view["context_version"]})
    assert made.status_code == 201 and made.json()["state"] == "held_for_agreement", made.text
    return made.json()["id"]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_lesson_schedule")


def test_switch_off_hides_apply(monkeypatch):
    _, _, client = setup()
    pid = held(client)
    assert client.get(f"{ROOT}/{pid}/apply").status_code == 404
    assert client.post(f"{ROOT}/{pid}/apply", json={"context_version": "0" * 64, "confirm_apply": True}).status_code == 404


def test_the_trainer_applies_once_through_the_scheduling_write_and_it_is_recorded_as_ai_proposed(on):
    db, _, client = setup()
    pid = held(client)
    view = client.get(f"{ROOT}/{pid}/apply").json()
    assert view["can_apply"] is True and view["blockers"] == [] and view["arena_booking_moved"] is False
    applied = client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert body["lesson"]["start_time"] == f"{DAY}T11:15:00+00:00" and body["lesson"]["duration_min"] == 45
    assert body["proposal"]["state"] == "applied" and body["messages_sent"] is False
    lesson = db.lessons.rows[0]
    entry = lesson["reschedule_history"][-1]
    assert entry["from"] == f"{DAY}T10:00:00+00:00" and entry["provenance"]["basis"] == "ai_proposed_trainer_applied"
    assert entry["provenance"]["proposal_id"] == pid
    event = db.lesson_training_events.rows[-1]
    assert event["event_type"] == "lesson.rescheduled" and event["metadata"]["provenance"]["basis"] == "ai_proposed_trainer_applied"
    again = client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert len(db.lessons.rows[0]["reschedule_history"]) == 1  # moved exactly once


def test_a_guardian_rule_blocks_the_move_with_no_override(on):
    db, _, client = setup(minor=True)
    pid = held(client)
    before = deepcopy(db.lessons.rows)
    view = client.get(f"{ROOT}/{pid}/apply").json()
    assert view["can_apply"] is False and "guardian_agreement_required" in view["blockers"]
    refused = client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "schedule_conflict_review_required"
    assert db.lessons.rows == before
    assert client.get(f"{ROOT}/receipts/request-one").json()["state"] == "held_for_agreement"


def test_an_arena_conflict_blocks_the_move(on):
    db, _, client = setup()
    db.arena_schedule_blocks.rows = [{"id": "block", "barn_id": "barn", "data": {"date": DAY, "arena_name": "Indoor",
                                      "start_time": "11:00", "end_time": "12:00", "status": "approved", "title": "Other"}}]
    pid = held(client)
    before = deepcopy(db.lessons.rows)
    view = client.get(f"{ROOT}/{pid}/apply").json()
    refused = client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert refused.status_code == 409 and "arena_agreement_required" in refused.json()["detail"]["blockers"]
    assert db.lessons.rows == before


def test_one_confirmation_against_the_current_context_is_required(on):
    db, _, client = setup()
    pid = held(client)
    before = deepcopy(db.lessons.rows)
    view = client.get(f"{ROOT}/{pid}/apply").json()
    assert client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": False}).status_code == 422
    db.lessons.rows[0]["updated_at"] = "v2"  # the lesson changed after the trainer looked
    stale = client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert stale.status_code == 409
    assert db.lessons.rows[0]["start_time"] == before[0]["start_time"]


def test_never_another_trainers_lesson_and_only_trainers_apply(on):
    _, _, manager = setup(role="barn_manager")
    pid = held(manager)
    assert manager.get(f"{ROOT}/{pid}/apply").status_code == 403
    db, _, client = setup()
    pid = held(client)
    db.lessons.rows[0]["substitute_trainer_id"] = "someone-else"  # another trainer now teaches it
    db.lessons.rows[0]["substitution_state"] = "active"
    assert client.get(f"{ROOT}/{pid}/apply").status_code == 404


# ---------------------------------------------------------------- options from the trainer's own openings

from datetime import date as _date, timedelta as _td

TODAY = _date.today()


def _opening(oid, day, start="09:00", *, trainer="trainer", duration=60, **extra):
    return {"id": oid, "barn_id": "barn", "trainer_user_id": trainer, "status": "active", "weekday": day.weekday(),
            "start": start, "duration_min": duration, "valid_from": TODAY.isoformat(), "notice_hours": 0, "horizon_days": 28,
            "audience": {"kind": "all_riders"}, **extra}


def test_options_come_only_from_the_trainers_clear_openings_and_send_nothing(on):
    db, _, client = setup()
    pid = held(client)
    d2, d3, d4, d5, d6 = (TODAY + _td(days=n) for n in (2, 3, 4, 5, 6))
    db.lesson_openings.rows = [
        _opening("o-clear", d2), _opening("o-blackout", d3, blackout_dates=[d3.isoformat()]),
        _opening("o-held", d4), _opening("o-arena", d5, "14:00"), _opening("o-other-trainer", d6, trainer="someone-else"),
        _opening("o-short", d6, duration=30)]
    db.lesson_standing_commitments.rows = [{"id": "c", "barn_id": "barn", "opening_id": "o-held", "rider_id": "other-rider",
                                            "starts_on": TODAY.isoformat(), "ends_on": None, "status": "active"}]
    db.arena_schedule_blocks.rows = [{"id": "block", "barn_id": "barn", "data": {"date": d5.isoformat(), "arena_name": "Indoor",
                                      "start_time": "13:30", "end_time": "15:00", "status": "approved", "title": "Clinic"}}]
    before = deepcopy(db.lessons.rows)
    view = client.get(f"{ROOT}/{pid}/options")
    assert view.status_code == 200, view.text
    body = view.json()
    offered = {(o["opening_id"], o["selection"]["proposed_date"]) for o in body["options"]}
    assert ("o-clear", d2.isoformat()) in offered
    # The blackout and the arena clinic block one date each; a commitment holds every week; the rest never qualify.
    assert not offered & {("o-blackout", d3.isoformat()), ("o-arena", d5.isoformat())}
    assert not {o for o, _ in offered} & {"o-held", "o-other-trainer", "o-short"}
    assert len(body["options"]) <= 3 and body["checked"] <= 12
    assert body["communications"]["send_allowed"] is False and body["calendar_changed"] is False
    assert body["message_suggestion"].startswith("Could we move the lesson")
    assert db.lessons.rows == before and not db.messages.rows



@pytest.mark.parametrize("groups_on", [False, True])
def test_private_move_options_exclude_groups_before_the_opening_limit(on, monkeypatch, groups_on):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,group_lessons" if groups_on else "lessons")
    db, _, client = setup()
    pid = held(client)
    day = TODAY + _td(days=2)
    # These sort before the private opening and would consume the entire read cap.
    db.lesson_openings.rows = [
        _opening(f"a-group-{n:03}", day, group=True, capacity=2, eligible=[], audience={"kind": "group"})
        for n in range(100)
    ] + [_opening("z-private", day)]
    before = deepcopy(db.lessons.rows)
    view = client.get(f"{ROOT}/{pid}/options")
    assert view.status_code == 200, view.text
    body = view.json()
    assert ("z-private", day.isoformat()) in {
        (option["opening_id"], option["selection"]["proposed_date"]) for option in body["options"]
    }
    assert {option["opening_id"] for option in body["options"]} == {"z-private"}
    assert len(body["options"]) <= 3 and body["checked"] <= 12
    assert body["communications"]["send_allowed"] is False and body["calendar_changed"] is False
    assert db.lessons.rows == before and not db.messages.rows


def test_an_option_is_confirmed_and_applied_through_the_same_checks(on):
    db, _, client = setup()
    pid = held(client)
    db.lesson_openings.rows = [_opening("o-clear", TODAY + _td(days=2), "15:00")]
    option = client.get(f"{ROOT}/{pid}/options").json()["options"][0]["selection"]
    view = client.post(ROOT + "/context", json=option).json()
    made = client.post(ROOT + "/confirm", json={**option, "request_id": "request-two", "confirm_review": True,
                                                "expected_output_version": view["output_version"], "context_version": view["context_version"]})
    assert made.status_code == 201 and made.json()["state"] == "held_for_agreement", made.text
    second = made.json()["id"]
    ready = client.get(f"{ROOT}/{second}/apply").json()
    applied = client.post(f"{ROOT}/{second}/apply", json={"context_version": ready["context_version"], "confirm_apply": True})
    assert applied.status_code == 200, applied.text
    assert applied.json()["lesson"]["start_time"] == f"{(TODAY + _td(days=2)).isoformat()}T15:00:00+00:00"


def test_options_are_hidden_while_the_switch_is_off_and_from_other_roles(monkeypatch):
    _, _, client = setup()
    pid = held(client)
    assert client.get(f"{ROOT}/{pid}/options").status_code == 404
    monkeypatch.setenv("AI_FEATURES", "assistant_lesson_schedule")
    _, _, manager = setup(role="barn_manager")
    assert manager.get(f"{ROOT}/{held(manager)}/options").status_code == 403



# ---------------------------------------------------------------- interrupted applies, passed times, clock changes

def test_a_failure_after_the_lesson_moved_never_reopens_the_proposal(on, monkeypatch):
    db, _, client = setup()
    pid = held(client)
    view = client.get(f"{ROOT}/{pid}/apply").json()

    async def broken(*args, **kwargs):
        raise RuntimeError("event store unavailable")
    monkeypatch.setattr(db.lesson_training_events, "insert_one", broken)
    with pytest.raises(RuntimeError):
        client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert db.lessons.rows[0]["start_time"] == f"{DAY}T11:15:00+00:00"
    assert client.get(f"{ROOT}/receipts/request-one").json()["state"] == "applied"
    again = client.get(f"{ROOT}/{pid}/apply").json()
    assert again["state"] == "applied" and again["can_apply"] is False
    assert len(db.lessons.rows[0]["reschedule_history"]) == 1


def test_an_interrupted_claim_is_finished_if_the_lesson_moved_and_released_if_stale(on):
    db, _, client = setup()
    pid = held(client)
    row = db.lesson_change_proposals.rows[0]
    row.update({"state": "applying", "applying_at": datetime.now(timezone.utc).isoformat()})
    assert client.get(f"{ROOT}/{pid}/apply").json()["can_apply"] is False  # a fresh claim is left alone
    row["applying_at"] = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    released = client.get(f"{ROOT}/{pid}/apply").json()
    assert released["state"] == "held_for_agreement" and released["can_apply"] is True
    row.update({"state": "applying", "applying_at": datetime.now(timezone.utc).isoformat(), "applying_context_version": "c" * 64})
    db.lessons.rows[0]["reschedule_history"] = [{"from": "x", "to": "y", "provenance": {"proposal_id": pid}}]
    finished = client.get(f"{ROOT}/{pid}/apply").json()
    assert finished["state"] == "applied" and finished["can_apply"] is False


def test_a_proposal_whose_time_has_passed_cannot_be_applied(on, monkeypatch):
    db, _, client = setup()
    pid = held(client)
    view = client.get(f"{ROOT}/{pid}/apply").json()
    import core.schedule_change_proposals as module

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days=10)
    monkeypatch.setattr(module, "datetime", Later)
    late = client.get(f"{ROOT}/{pid}/apply").json()
    assert late["can_apply"] is False and "proposed_time_passed" in late["blockers"]
    refused = client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert refused.status_code == 409 and "proposed_time_passed" in refused.json()["detail"]["blockers"]
    assert db.lessons.rows[0]["start_time"] == f"{DAY}T10:00:00+00:00"


def _spring_forward():
    """The next US spring-forward Sunday (the second Sunday of March), when 02:30 does not exist."""
    year = date.today().year + 1
    first = date(year, 3, 1)
    return (first + timedelta(days=(6 - first.weekday()) % 7 + 7)).isoformat()


def test_a_local_time_that_does_not_exist_is_refused(on):
    db, _, client = setup()
    db.barns.rows[0]["timezone"] = "America/New_York"
    gap = _spring_forward()
    db.lessons.rows[0]["start_time"] = f"{gap}T12:00:00+00:00"
    selection = {**SELECTION, "proposed_date": gap, "proposed_time": "02:30"}
    view = client.post(ROOT + "/context", json=selection).json()
    made = client.post(ROOT + "/confirm", json={**selection, "request_id": "request-gap", "confirm_review": True,
                                                "expected_output_version": view["output_version"], "context_version": view["context_version"]})
    assert made.status_code == 201, made.text
    assert client.get(f"{ROOT}/{made.json()['id']}/apply").status_code == 422


def test_the_barn_time_zone_converts_the_applied_time(on):
    db, _, client = setup()
    db.barns.rows[0]["timezone"] = "America/New_York"
    pid = held(client)
    view = client.get(f"{ROOT}/{pid}/apply").json()
    applied = client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert applied.status_code == 200, applied.text
    local = datetime.fromisoformat(applied.json()["lesson"]["start_time"]).astimezone(__import__("zoneinfo").ZoneInfo("America/New_York"))
    assert local.strftime("%Y-%m-%d %H:%M") == f"{DAY} 11:15"


def test_options_are_one_per_time_and_only_for_a_held_proposal(on):
    db, _, client = setup()
    pid = held(client)
    day = TODAY + _td(days=2)
    db.lesson_openings.rows = [_opening("o-a", day, "15:00"), _opening("o-b", day, "15:00")]
    options = client.get(f"{ROOT}/{pid}/options").json()["options"]
    times = [(o["selection"]["proposed_date"], o["selection"]["proposed_time"]) for o in options]
    assert len(times) == len(set(times)) and {o["opening_id"] for o in options} == {"o-a"}  # the twin never repeats a time
    db.lesson_change_proposals.rows[0]["state"] = "rejected"
    assert client.get(f"{ROOT}/{pid}/options").status_code == 409


def test_a_changed_ai_output_shows_as_a_blocker_not_a_loop(on):
    db, _, client = setup()
    pid = held(client)
    db.ai_draft_jobs.rows[0]["draft_result"]["draft_schedule_candidates"][0]["start_time"] = "12:00"  # the output changed
    view = client.get(f"{ROOT}/{pid}/apply").json()
    assert view["can_apply"] is False and "current_review_required" in view["blockers"]
    refused = client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert refused.status_code == 409 and "current_review_required" in refused.json()["detail"]["blockers"]


def test_a_twin_opening_is_tried_when_the_first_at_that_time_is_held(on):
    db, _, client = setup()
    pid = held(client)
    day = TODAY + _td(days=2)
    db.lesson_openings.rows = [_opening("o-a", day, "15:00"), _opening("o-b", day, "15:00")]
    db.lesson_standing_commitments.rows = [{"id": "c", "barn_id": "barn", "opening_id": "o-a", "rider_id": "other-rider",
                                            "starts_on": TODAY.isoformat(), "ends_on": None, "status": "active"}]
    offered = {(o["opening_id"], o["selection"]["proposed_date"]) for o in client.get(f"{ROOT}/{pid}/options").json()["options"]}
    assert ("o-b", day.isoformat()) in offered


def test_the_lessons_own_booking_never_conflicts_with_its_move_but_a_stale_link_does(on):
    db, _, client = setup()
    own = {"id": "own", "barn_id": "barn", "data": {"date": DAY, "arena_name": "Indoor", "start_time": "10:00", "end_time": "11:30",
                                                    "status": "lesson", "title": "This lesson", "lesson_id": "lesson",
                                                    "lesson_start": f"{DAY}T10:00:00+00:00"}}
    db.arena_schedule_blocks.rows = [own]
    pid = held(client)
    view = client.get(f"{ROOT}/{pid}/apply").json()
    assert view["can_apply"] is True and "arena_agreement_required" not in view["blockers"]
    own["data"]["lesson_start"] = f"{DAY}T09:00:00+00:00"  # linked at another start: no longer provably this lesson's
    assert "arena_agreement_required" in client.get(f"{ROOT}/{pid}/apply").json()["blockers"]


@pytest.mark.parametrize("change", [{"status": "maintenance", "title": "Resurfacing"},  # linked, but not a booking that holds it
                                    {"start_time": "11:00", "end_time": "12:00"}])  # linked, but not at the lesson's time
def test_a_linked_block_that_is_not_the_lessons_own_booking_still_blocks(on, change):
    db, _, client = setup()
    db.arena_schedule_blocks.rows = [{"id": "linked", "barn_id": "barn", "data": {
        "date": DAY, "arena_name": "Indoor", "start_time": "10:00", "end_time": "11:30", "status": "lesson",
        "lesson_id": "lesson", "lesson_start": f"{DAY}T10:00:00+00:00", **change}}]
    pid = held(client)
    view = client.get(f"{ROOT}/{pid}/apply").json()
    assert view["can_apply"] is False and "arena_agreement_required" in view["blockers"], change
