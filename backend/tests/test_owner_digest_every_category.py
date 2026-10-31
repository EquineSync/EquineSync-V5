"""Founder, 31 Oct 2026 15:21Z: every care item on the horse reaches its owner (owner transparency T1c).

The daily digest keeps its curated lines and counts the rest of the day's recorded care beside them: feeding,
turnout, bringing in, stall cleaning and other care. A count only: no titles, no notes. A partial is progress,
not a record; a voided record is not counted; the line joins a section and never makes one on its own.
Pure composition plus one fake-DB build. No network, no Mongo.
"""
import asyncio
from datetime import datetime, timedelta, timezone

from owner_digest import _recorded_care_phrase, build_digest_for_owner, compose_horse_section

HORSE = {"id": "h1", "name": "Halo"}


def ev(event_type, category, completion_id=None, **snap):
    snap = dict(snap)
    if completion_id:
        snap["completion_id"] = completion_id
    return {"event_type": event_type, "category": category, "subject_horse_ids": ["h1"], "payload_snapshot": snap}


def given(title="Bute"):
    return ev("task.completed", "medication", title=title)


def test_the_rest_of_the_days_care_is_counted_by_category_in_a_fixed_order():
    events = [ev("task.completed", "stall_clean", "c1"), ev("task.completed", "feed", "c2"),
              ev("task.completed", "feed", "c3"), ev("task.skipped", "turnout_out", "c4", outcome="refused"),
              ev("task.completed", "turnout_out", "c5"), ev("task.completed", "turnout_in", "c6"),
              ev("task.completed", "custom", "c7", title="PRIVATE lunge before Emma's lesson")]
    assert _recorded_care_phrase(events) == ("Also recorded today: feeding (2), turnout (2, 1 skipped or refused), "
                                             "bringing in (1), stall cleaning (1), other care (1).")


def test_titles_and_notes_never_reach_the_line():
    out = _recorded_care_phrase([ev("task.completed", "custom", "c1", title="PRIVATE title", notes="PRIVATE note"),
                                 ev("task.skipped", "feed", "c2", notes="PRIVATE refused grain")])
    assert "private" not in out.lower() and "emma" not in out.lower()


def test_a_voided_record_is_not_counted_and_a_partial_is_not_a_record():
    events = [ev("task.completed", "feed", "c1"), ev("task.completed", "feed", "c2"),
              ev("task.voided", "feed", voided_completion_id="c2", reason="PRIVATE wrong horse"),
              ev("task.partial_recorded", "feed", "c3", outcome="partial")]
    assert _recorded_care_phrase(events) == "Also recorded today: feeding (1)."
    assert _recorded_care_phrase(events[1:3]) is None  # only a withdrawn record


def test_categories_with_their_own_line_are_not_counted_twice():
    assert _recorded_care_phrase([given(), ev("task.completed", "vet", "c1"), ev("task.completed", "farrier", "c2"),
                                  ev("task.completed", "rehab", "c3")]) is None


def test_the_line_joins_a_section_beside_the_curated_lines():
    sec = compose_horse_section(HORSE, [given(), ev("task.completed", "turnout_out", "c1")], [], [])
    assert sec["lines"][-1] == "Also recorded today: turnout (1)."
    assert any("bute" in line.lower() for line in sec["lines"][:-1])


def test_routine_care_alone_still_sends_no_digest():
    assert compose_horse_section(HORSE, [ev("task.completed", "feed", "c1"), ev("task.completed", "stall_clean", "c2")],
                                 [], []) is None


# ---------------- the build reads every category, and voids ----------------

class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *a, **k):
        return self

    async def to_list(self, n):
        return self.rows[:n]


class _Events:
    def __init__(self, rows):
        self.rows, self.queries = rows, []

    def find(self, q, projection=None):
        self.queries.append(q)
        cats = (q.get("category") or {}).get("$in") if isinstance(q.get("category"), dict) else [q.get("category")]
        types = (q.get("event_type") or {}).get("$in") or []
        return _Cursor([r for r in self.rows if r["category"] in cats and r["event_type"] in types])


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def find(self, q, projection=None):
        return _Cursor(self.rows)


class _DB:
    def __init__(self, events):
        self.horses = _Rows([{"id": "h1", "name": "Halo", "barn_id": "barn-1"}])
        self.task_events = _Events(events)
        self.tasks = _Rows([])


def test_the_daily_build_counts_turnout_and_drops_a_voided_record():
    now = datetime(2026, 10, 31, 20, 0, tzinfo=timezone.utc)
    at = (now - timedelta(hours=2)).isoformat()
    rows = [dict(e, occurred_at=at) for e in (
        given(), ev("task.completed", "turnout_out", "c1"), ev("task.completed", "stall_clean", "c2"),
        ev("task.voided", "stall_clean", voided_completion_id="c2"))]
    db = _DB(rows)
    out = asyncio.run(build_digest_for_owner(db, "owner-1", now=now))
    lines = out["sections"][0]["lines"]
    assert lines[-1] == "Also recorded today: turnout (1)."
    curated, recorded = db.task_events.queries[0], db.task_events.queries[1]
    assert set(curated["category"]["$in"]) == {"medication", "farrier", "vet", "rehab", "feed"}  # unchanged
    assert "task.voided" not in curated["event_type"]["$in"]
    assert set(recorded["category"]["$in"]) == {"turnout_out", "turnout_in", "stall_clean", "custom", "feed"}
    assert "task.voided" in recorded["event_type"]["$in"]
