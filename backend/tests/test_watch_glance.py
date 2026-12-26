"""FF-48-R004: Apple Watch glance and acknowledgement (AI_FEATURES=watch).

In-memory DB; no Mongo. The watch reaches these routes only through the iPhone.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import test_ai_day_plan as day_plan

_MISSING = object()


def _value(row, key):
    for part in key.split("."):
        if not isinstance(row, dict) or part not in row:
            return _MISSING
        row = row[part]
    return row


def _equals(actual, wanted):
    """Mongo's equality: None matches a missing field or a null; a scalar matches an array holding it."""
    if wanted is None:
        return actual is _MISSING or actual is None
    return wanted in actual if isinstance(actual, list) else actual == wanted


def _ranges(op, actual, bound):
    """Mongo's range operators compare values of one type only, so a null, a missing field or a number never matches
    a string bound."""
    if actual is _MISSING or type(actual) is not type(bound):
        return False
    return {"$lt": actual < bound, "$lte": actual <= bound, "$gt": actual > bound, "$gte": actual >= bound}[op]


def mongo_matches(row, query):
    """The query operators the glance's task reads use, as Mongo reads them (the shared day-plan matcher has no $ne,
    $lte or $gt, and reads no range inside an $or)."""
    for key, condition in query.items():
        if key in ("$or", "$and"):
            hits = [mongo_matches(row, part) for part in condition]
            if not (any(hits) if key == "$or" else all(hits)):
                return False
        elif isinstance(condition, dict) and condition and all(op.startswith("$") for op in condition):
            actual = _value(row, key)
            for op, arg in condition.items():
                if op in ("$lt", "$lte", "$gt", "$gte"):
                    ok = _ranges(op, actual, arg)
                elif op in ("$in", "$nin"):
                    ok = any(_equals(actual, one) for one in arg) == (op == "$in")
                elif op == "$ne":
                    ok = not _equals(actual, arg)
                else:
                    raise AssertionError(f"{op} is not modelled here")
                if not ok:
                    return False
        elif not _equals(_value(row, key), condition):
            return False
    return True


class Tasks(day_plan.Collection):
    def find(self, query, projection=None, **kwargs):
        return day_plan.Cursor([deepcopy(r) for r in self.rows if mongo_matches(r, query)])

    async def find_one(self, query, projection=None, **kwargs):
        return next((deepcopy(r) for r in self.rows if mongo_matches(r, query)), None)

    async def count_documents(self, query, **kwargs):
        return sum(1 for r in self.rows if mongo_matches(r, query))


class DB(day_plan.DB):
    """The day plan's in-memory DB, with the tasks read as Mongo reads them."""
    def __getitem__(self, name):
        if name == "tasks" and name not in self:
            self[name] = Tasks()
        return super().__getitem__(name)

NOW = datetime.now(timezone.utc)


def _clock():
    """The clock as each test builds its data, not as the module was imported:
    the CI gate reaches a test 20 to 30 minutes after collection."""
    global NOW
    NOW = datetime.now(timezone.utc)


def at(delta_hours):
    return (NOW + timedelta(hours=delta_hours)).isoformat()


def _noon_zone():
    """A fixed-offset barn zone in which it is about noon now, so the fixture tasks
    (from four hours before to one hour after now) all fall on the barn's same day,
    whatever time of day the test runs."""
    offset = 12 - NOW.hour  # hours to add to UTC to reach local noon, -11 to +12
    if offset == 0:
        return "UTC"
    return f"Etc/GMT{'-' if offset > 0 else '+'}{abs(offset)}"  # Etc/GMT-5 is UTC+5


def setup(role="barn_manager", user_id="reader"):
    _clock()
    db = DB()
    actor = {"id": user_id, "barn_id": "barn", "role": role, "email_verified": True}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": _noon_zone()}]
    base = {"tenant_id": "default", "barn_id": "barn", "status": "scheduled", "notes": "private note"}
    db.tasks.rows = [
        {**base, "id": "late", "title": "Hay row B", "scheduled_at": at(-3), "window_end": at(-2), "assignee_user_id": "reader"},
        {**base, "id": "now", "title": "Turn out June", "scheduled_at": at(-1), "window_start": at(-1), "window_end": at(1),
         "assignee_user_id": "other"},
        {**base, "id": "soon", "title": "Evening meds", "scheduled_at": at(0.5), "assignee_user_id": "reader"},
        {**base, "id": "done", "title": "Done", "scheduled_at": at(-4), "status": "completed", "assignee_user_id": "reader"},
        {**base, "id": "elsewhere", "barn_id": "other-barn", "title": "Other barn", "scheduled_at": at(-3)},
    ]
    db.tasks.rows.append({**base, "id": "info", "title": "Farrier visiting", "priority": "informational",
                          "scheduled_at": at(-2), "window_end": at(-1), "assignee_user_id": "reader"})
    db.horse_ledger_alerts.rows = [{"id": "a1", "barn_id": "barn", "status": "open", "horse_id": "h1", "detail": "colic signs"},
                                   {"id": "a2", "barn_id": "barn", "status": "resolved"}]
    from routes.watch import build_router

    async def current():
        return dict(actor)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    return db, TestClient(app)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "watch")


def test_switch_off_is_not_found():
    _, client = setup()
    assert client.get("/api/watch/glance").status_code == 404
    assert client.post("/api/watch/acknowledgements", json={"request_id": "ack-request-1", "target_kind": "task",
                                                             "target_id": "late"}).status_code == 404


def test_a_manager_glance_is_small_and_non_sensitive(on):
    _, client = setup()
    response = client.get("/api/watch/glance")
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    body = response.json()
    assert (body["overdue"], body["due_now"], body["alerts_open"]) == (1, 1, 1)
    assert body["next"]["id"] == "soon" and body["view"] == "whole_barn"
    text = response.text
    for hidden in ("private note", "colic", "Other barn", "h1", "assignee"):
        assert hidden not in text, hidden


def test_a_groom_sees_only_their_tasks_and_no_alerts(on):
    _, client = setup(role="groom")
    body = client.get("/api/watch/glance").json()
    assert (body["overdue"], body["due_now"]) == (1, 0) and "alerts_open" not in body and body["view"] == "assigned_tasks"


@pytest.mark.parametrize("role", ["horse_owner", "rider", "service_provider"])
def test_only_barn_staff(on, role):
    _, client = setup(role=role)
    assert client.get("/api/watch/glance").status_code == 403


def test_an_acknowledgement_is_seen_never_done_and_replays(on):
    db, client = setup()
    before = deepcopy([db.tasks.rows, db.horse_ledger_alerts.rows])
    body = {"request_id": "ack-request-1", "target_kind": "task", "target_id": "late"}
    first = client.post("/api/watch/acknowledgements", json=body)
    assert first.status_code == 201, first.text
    record = first.json()
    assert record["acknowledgement"]["meaning"] == "seen_on_watch" and record["completion"] is False and record["task_changed"] is False
    again = client.post("/api/watch/acknowledgements", json=body)
    assert again.json()["replayed"] is True and again.json()["acknowledgement"]["id"] == record["acknowledgement"]["id"]
    assert client.post("/api/watch/acknowledgements", json={**body, "target_id": "soon"}).status_code == 409
    alert = client.post("/api/watch/acknowledgements", json={"request_id": "ack-request-2", "target_kind": "alert", "target_id": "a1"})
    assert alert.status_code == 201
    assert [db.tasks.rows, db.horse_ledger_alerts.rows] == before  # nothing completed, nothing set to acknowledged
    assert len(db.watch_acknowledgements.rows) == 2


def test_acknowledgements_stay_within_what_the_person_can_see(on):
    _, groom = setup(role="groom")
    assert groom.post("/api/watch/acknowledgements", json={"request_id": "ack-request-3", "target_kind": "task",
                                                           "target_id": "now"}).status_code == 404  # someone else's task
    assert groom.post("/api/watch/acknowledgements", json={"request_id": "ack-request-4", "target_kind": "alert",
                                                           "target_id": "a1"}).status_code == 403
    _, manager = setup()
    assert manager.post("/api/watch/acknowledgements", json={"request_id": "ack-request-5", "target_kind": "task",
                                                             "target_id": "elsewhere"}).status_code == 404


def test_todays_due_and_next_tasks_count_past_a_thousand_open_tasks_from_earlier_days(on):
    """G-062: the glance read every open task before tonight, oldest first, up to 1000, and counted from that list.
    Past 1000, today's rows dropped first, so "due now" and "next" lost them. It now counts in the database."""
    db, client = setup()
    base = {"tenant_id": "default", "barn_id": "barn", "status": "scheduled", "assignee_user_id": "reader"}
    db.tasks.rows += [{**base, "id": f"old-{n:04d}", "title": "Old", "scheduled_at": at(-200 - n / 100),
                       "window_end": at(-199 - n / 100)} for n in range(1100)]
    body = client.get("/api/watch/glance").json()
    assert (body["overdue"], body["due_now"]) == (1101, 1)   # the fixture's "late" and "now" too
    assert body["next"]["id"] == "soon"


@pytest.mark.parametrize("shape", ["nin", "or", "and"])
def test_a_task_on_a_horse_whose_owner_removed_the_reader_counts_nowhere(on, monkeypatch, shape):
    """FD-27: the fence stands beside each whole query. Today it is one field's $nin; shaped as an $or or an $and it
    still holds, so neither the due read's own $or nor the next read's own $and can replace it."""
    db, client = setup()
    for row in db.tasks.rows:
        if row["id"] in ("late", "now", "soon"):
            row["linked_horse_ids"] = ["h-removed"]
    from core import horse_scope

    async def fence(_db, _actor, field, _barn_id):
        clause = {field: {"$nin": ["h-removed"]}}
        return {"nin": clause, "or": {"$or": [clause]}, "and": {"$and": [clause]}}[shape]
    monkeypatch.setattr(horse_scope, "fence_clause", fence)
    body = client.get("/api/watch/glance").json()
    assert (body["overdue"], body["due_now"], body["next"]) == (0, 0, None)


def _reference(db, body, groom):
    """What TaskEngine._derive_status gives over every task the glance may count, with no cap."""
    from zoneinfo import ZoneInfo
    from core.barn_clock import local_day_bounds
    from task_engine import TaskEngine
    now = datetime.fromisoformat(body["as_of"])
    tonight = local_day_bounds(now, ZoneInfo(db.barns.rows[0]["timezone"]))[1].isoformat()
    rows = sorted((t for t in db.tasks.rows if t["barn_id"] == "barn" and t.get("status") not in ("completed", "skipped",
                   "cancelled") and t["scheduled_at"] < tonight and t.get("priority") != "informational"
                   and (not groom or t.get("assignee_user_id") == "reader")), key=lambda t: (t["scheduled_at"], t["id"]))
    states = [(t, TaskEngine._derive_status(t, now)) for t in rows]
    upcoming = next((t["id"] for t, state in states if state == "scheduled" and t["scheduled_at"] >= body["as_of"]), None)
    return (sum(state == "overdue" for _, state in states), sum(state in ("due", "in_progress") for _, state in states),
            upcoming)


@pytest.mark.parametrize("role", ["barn_manager", "groom"])
@pytest.mark.parametrize("seed", range(4))
def test_the_glance_counts_every_task_as_the_task_engine_reads_it(on, role, seed):
    """G-062 parity: 3,600 tasks (about 1,200 open for the groom, 2,400 for the barn) with every shape of window the engine reads (none, empty, before, around or after
    now), every live status and priority, for two assignees. The glance's counts and its next task equal the engine's
    reading of every row."""
    import random
    pick = random.Random(seed)
    db, client = setup(role=role)
    for n in range(3600):
        start = at(pick.uniform(-300, 10))
        stamp = pick.choice([None, "", "missing", at(pick.uniform(-300, 12))])
        row = {"tenant_id": "default", "barn_id": "barn", "id": f"t{n:04d}", "title": f"Task {n}",
               "status": pick.choice(["scheduled", "scheduled", "pending", "in_progress", "completed", "skipped"]),
               "priority": pick.choice(["standard", "critical", "informational", None]),
               "assignee_user_id": pick.choice(["reader", "other"]), "scheduled_at": start}
        for field in ("window_start", "window_end"):
            value = pick.choice([None, "", "missing", at(pick.uniform(-300, 12)), stamp])
            if value != "missing":
                row[field] = value
        if row["priority"] is None:
            del row["priority"]
        db.tasks.rows.append(row)
    body = client.get("/api/watch/glance").json()
    assert (body["overdue"], body["due_now"], (body["next"] or {}).get("id")) == _reference(db, body, role == "groom")
