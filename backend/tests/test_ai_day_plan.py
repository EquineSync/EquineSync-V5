"""FF-38-R011, Barn Operations B1: the cited day plan (AI_FEATURES=assistant_day_plan).

Actual routes and parser with the in-memory DB used by the care checklist and
shift briefing tests; no provider, network or Mongo.
"""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import pytest
from fastapi.testclient import TestClient

from services.ai_draft_extractor import normalize_draft_payload
import test_ai_care_checklists as care_tests
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_draft_pipeline import app_for

ROOT = "/api/ai/summaries/day-plan"
NOW = datetime.now(timezone.utc)
TODAY = NOW.date().isoformat()
YESTERDAY = (NOW - timedelta(days=1)).date().isoformat()
TOMORROW = (NOW + timedelta(days=1)).date().isoformat()


def _clock():
    """The clock as each test builds its data, not as the module was imported:
    the CI gate reaches a test long after collection, possibly past midnight."""
    global NOW, TODAY, YESTERDAY, TOMORROW
    NOW = datetime.now(timezone.utc)
    TODAY = NOW.date().isoformat()
    YESTERDAY = (NOW - timedelta(days=1)).date().isoformat()
    TOMORROW = (NOW + timedelta(days=1)).date().isoformat()


def matches(row, query):
    """The shared matcher plus the range operators and the array match the day plan queries use."""
    plain = {}
    for key, value in query.items():
        if isinstance(value, dict) and set(value) & {"$lt", "$gte"}:
            actual = care_tests.field(row, key)
            rest = {k: v for k, v in value.items() if k not in ("$lt", "$gte")}
            if actual is None or ("$lt" in value and not actual < value["$lt"]) or ("$gte" in value and not actual >= value["$gte"]):
                return False
            if rest:
                plain[key] = rest
        elif not isinstance(value, (dict, list)) and isinstance(care_tests.field(row, key), list):
            if value not in care_tests.field(row, key):   # Mongo: a scalar matches an array holding it
                return False
        else:
            plain[key] = value
    return care_tests.matches(row, plain)


class Cursor:
    """Sorts on one key or a list of (key, direction) pairs, as Motor does."""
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
                if projection:
                    if any(v == 1 for v in projection.values()):
                        out = {k: v for k, v in out.items() if projection.get(k) == 1}
                    else:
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
        points = [{"source_ids": ["task:t-over"], "text": "June's row B hay from yesterday is still open."},
                  {"source_ids": ["miss:m1", "stall_rest:s1"], "text": "June missed evening hay and is on stall rest."},
                  {"source_ids": ["task:invented"], "text": "A task that does not exist."},
                  {"source_ids": [], "text": "Uncited advice to change June's feed."}]
        return normalize_draft_payload({"cited_summary": {"points": points, "tasks_changed": True, "message_sent": True,
                                                          "record_saved": True}}, source_type="cited_summary")


def task(task_id, day, hour, **extra):
    return {"id": task_id, "tenant_id": "default", "barn_id": "barn", "title": extra.pop("title", task_id), "category": "feed",
            "status": "pending", "priority": "standard", "scheduled_at": f"{day}T{hour}:00+00:00",
            "linked_horse_ids": ["h1"], "notes": "excluded note", **extra}


def setup(role="barn_manager", *, empty=False):
    _clock()
    db = DB()
    actor = {"id": "reader", "barn_id": "barn", "role": role, "email_verified": True}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.horses.rows = [{"id": "h1", "barn_id": "barn", "name": "Juniper", "barn_name": "June"},
                      {"id": "h9", "barn_id": "elsewhere", "name": "Other"}]
    if not empty:
        db.tasks.rows = [
            task("t-over", YESTERDAY, "18", title="Hay row B", assignee_user_id="reader",
                 window_end=f"{YESTERDAY}T19:00:00+00:00"),
            task("t-late", TODAY, "23", title="Night check", assignee_user_id="reader"),
            task("t-early", TODAY, "00", title="Breakfast", assignee_user_id="someone-else"),
            task("t-done", TODAY, "01", status="completed"),
            task("t-tomorrow", TOMORROW, "08"),
            {**task("t-other", TODAY, "09"), "barn_id": "elsewhere"},
        ]
        db.care_misses.rows = [
            {"id": "m1", "barn_id": "barn", "task_title": "Evening hay", "category": "feed", "horse_ids": ["h1"],
             "missed_at": f"{YESTERDAY}T21:00:00+00:00", "acknowledged_at": None},
            {"id": "m2", "barn_id": "barn", "task_title": "Old", "horse_ids": ["h1"], "missed_at": "x", "acknowledged_at": "done"},
        ]
        db.stall_rest_orders.rows = [
            {"id": "s1", "barn_id": "barn", "horse_id": "h1", "horse_name": "Juniper", "reason": "Abscess",
             "restrictions": {"turnout": "none", "notes": "excluded restriction note"}, "started_at": YESTERDAY, "ended_at": None},
            {"id": "s2", "barn_id": "barn", "horse_id": "h1", "reason": "Old", "ended_at": "2026-01-01"},
        ]
        db.shift_handoff_reports.rows = [
            {"id": "hand1", "barn_id": "barn", "data": {"shift_date": TODAY, "area": "Barn A", "summary": "Trough leaking",
                                                        "signoff_user_ids": "private-ids"}},
            {"id": "hand-old", "barn_id": "barn", "data": {"shift_date": YESTERDAY, "summary": "Old"}},
        ]
    extractor = Extractor()
    return db, extractor, TestClient(app_for(db, actor, extractor=extractor))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_day_plan")


def prepare(client, request_id="day-plan-request-1"):
    ctx = client.get(ROOT + "/context")
    assert ctx.status_code == 200, ctx.text
    made = client.post(ROOT + "/prepare", json={"request_id": request_id, "source_version": ctx.json()["source_version"]})
    assert made.status_code == 201, made.text
    view = client.get(ROOT + "/create-receipts/" + request_id)
    assert view.status_code == 200, view.text
    return made.json()["job"], view.json()


def test_switch_off_refuses_every_route():
    _, _, client = setup()
    assert client.get(ROOT + "/context").status_code == 404
    assert client.post(ROOT + "/prepare", json={"request_id": "day-plan-off-1", "source_version": "0" * 64}).status_code == 404
    assert client.get(ROOT + "/jobs").status_code == 404
    assert client.get(ROOT + "/create-receipts/day-plan-off-1").status_code == 404


def test_unknown_or_unbuilt_kinds_answer_not_found(on):
    _, _, client = setup()
    for kind in ("horse-week", "lesson-prep", "anything"):
        assert client.get(f"/api/ai/summaries/{kind}/context").status_code == 404


def test_a_manager_sees_the_whole_barn_from_the_records_its_routes_allow(on):
    _, _, client = setup()
    ctx = client.get(ROOT + "/context").json()
    assert [s["id"] for s in ctx["sources"]] == ["task:t-over", "task:t-early", "task:t-late", "miss:m1", "stall_rest:s1",
                                                 "handoff:hand1"]
    assert ctx["scope"]["view"] == "whole_barn" and ctx["scope"]["barn_day"] == TODAY
    first = ctx["sources"][0]["values"]
    assert first["overdue"] is True and first["status"] == "overdue" and first["earlier_day"] is True and first["horses"] == ["June"]
    assert ctx["omitted"] == 0
    text = json.dumps(ctx)
    for hidden in ("excluded", "private-ids", "Other", "t-done", "t-tomorrow", "t-other", "m2", "s2", "hand-old"):
        assert hidden not in text, hidden
    assert ctx["effect"] == "private_review_only"


def test_status_is_the_today_pages_own_derived_status(on):
    db, _, client = setup()
    soon = (NOW + timedelta(hours=2)).isoformat()
    db.tasks.rows = [task("t-window", TODAY, "00", window_start=(NOW - timedelta(minutes=5)).isoformat(), window_end=soon)]
    values = client.get(ROOT + "/context").json()["sources"][0]["values"]
    # Scheduled earlier today but its window is still open: due, not overdue.
    assert values["status"] == "due" and values["overdue"] is False


def test_earlier_open_work_cannot_crowd_out_today_and_every_cut_is_counted(on):
    db, _, client = setup()
    db.tasks.rows = [task(f"old{i:02d}", YESTERDAY, "05") for i in range(30)] + [task(f"now{i}", TODAY, "12") for i in range(3)]
    db.care_misses.rows = [{"id": f"m{i:02d}", "barn_id": "barn", "task_title": "Hay", "horse_ids": ["h1"],
                            "missed_at": f"{YESTERDAY}T21:{i:02d}:00+00:00", "acknowledged_at": None} for i in range(12)]
    ctx = client.get(ROOT + "/context").json()
    ids = [s["id"] for s in ctx["sources"]]
    assert {"task:now0", "task:now1", "task:now2"} <= set(ids)
    assert [i for i in ids if i.startswith("task:old")] == [f"task:old{i:02d}" for i in range(10)]  # the oldest stay in view
    assert sum(i.startswith("miss:") for i in ids) == 10
    assert ctx["omitted"] == 20 + 2


def test_a_busy_barn_is_trimmed_to_fit_and_can_still_be_prepared(on):
    db, extractor, client = setup()
    db.tasks.rows = [task(f"busy{i:02d}", TODAY, "12", title="Long title " * 30) for i in range(40)]
    db.shift_handoff_reports.rows = [{"id": f"h{i}", "barn_id": "barn", "data": {"shift_date": TODAY, "summary": "x" * 1000}} for i in range(8)]
    ctx = client.get(ROOT + "/context").json()
    assert ctx["omitted"] > 15  # 15 tasks beyond the slots, plus trailing sources dropped to fit
    job, view = prepare(client, "day-plan-busy-1")
    assert len(extractor.calls[0]["text"]) <= 16000 and view["omitted"] == ctx["omitted"]


def test_a_malformed_request_with_the_switch_off_is_still_not_found():
    _, _, client = setup()
    assert client.post(ROOT + "/prepare", json={"unexpected": True}).status_code == 404
    assert client.post(ROOT + "/prepare", content=b"{bad", headers={"content-type": "application/json"}).status_code == 404


def test_a_malformed_request_with_the_switch_on_is_refused(on):
    _, extractor, client = setup()
    assert client.post(ROOT + "/prepare", content=b"{bad", headers={"content-type": "application/json"}).status_code == 422
    assert client.post(ROOT + "/prepare", json={"request_id": "x"}).status_code == 422 and not extractor.calls


def test_tied_times_show_the_same_rows_on_every_read(on):
    db, _, client = setup()
    db.tasks.rows = [task(f"tie{i:02d}", TODAY, "06") for i in range(30)]
    first = client.get(ROOT + "/context").json()
    db.tasks.rows.reverse()
    again = client.get(ROOT + "/context").json()
    assert first["source_version"] == again["source_version"]
    assert [s["id"] for s in first["sources"]][:25] == [f"task:tie{i:02d}" for i in range(25)] and first["omitted"] == 5


def test_a_barn_owner_gets_the_care_lists_their_care_routes_now_admit(on):
    # C75 (founder, 3 Nov 2026): the barn owner reads, acknowledges and manages missed care and stall rest, so the
    # day plan, which includes a source only for readers its own route admits, includes both.
    _, _, client = setup("barn_owner")
    ids = [s["id"] for s in client.get(ROOT + "/context").json()["sources"]]
    assert ids == ["task:t-over", "task:t-early", "task:t-late", "miss:m1", "stall_rest:s1", "handoff:hand1"]


def test_a_removed_custodian_gets_nothing_about_that_horse(on):
    # FD-27 (lead, 3 Nov 2026): the owner removed the reader from Juniper (h1); every task, miss and stall-rest order
    # here names h1, so only the handoff is left, and a task naming no horse still shows.
    db, _, client = setup()
    db.horses.rows[0]["removed_custodian_user_ids"] = ["reader"]
    db.horses.rows.append({"id": "h2", "barn_id": "barn", "name": "Pip"})   # not fenced: everything about Pip stays
    db.tasks.rows += [task("t-yard", TODAY, "10", title="Sweep the yard", linked_horse_ids=[]),
                      task("t-pip", TODAY, "11", title="Pip's hay", linked_horse_ids=["h2"])]
    db.care_misses.rows.append({"id": "m-pip", "barn_id": "barn", "task_title": "Pip's water", "horse_ids": ["h2"],
                                "missed_at": f"{YESTERDAY}T20:00:00+00:00", "acknowledged_at": None})
    db.stall_rest_orders.rows.append({"id": "s-pip", "barn_id": "barn", "horse_id": "h2", "horse_name": "Pip",
                                      "reason": "Bruise", "restrictions": {"turnout": "none"}, "started_at": YESTERDAY,
                                      "ended_at": None})
    ctx = client.get(ROOT + "/context").json()
    assert [s["id"] for s in ctx["sources"]] == ["task:t-yard", "task:t-pip", "miss:m-pip", "stall_rest:s-pip", "handoff:hand1"]
    assert ctx["omitted"] == 0   # a fenced row is not even counted as left out


def test_a_groom_sees_only_tasks_assigned_to_them(on):
    _, _, client = setup("groom")
    ctx = client.get(ROOT + "/context").json()
    assert [s["id"] for s in ctx["sources"]] == ["task:t-over", "task:t-late"]
    assert ctx["scope"]["view"] == "assigned_tasks"


@pytest.mark.parametrize("role", ["trainer", "working_student", "horse_owner", "rider"])
def test_other_roles_may_not_ask(on, role):
    _, _, client = setup(role)
    assert client.get(ROOT + "/context").status_code == 403


def test_a_day_plan_cites_its_records_and_changes_nothing(on):
    db, extractor, client = setup()
    before = deepcopy([db.tasks.rows, db.care_misses.rows, db.stall_rest_orders.rows, db.shift_handoff_reports.rows])
    job, view = prepare(client)
    assert extractor.calls[0]["source_type"] == "cited_summary"
    original = json.loads(extractor.calls[0]["text"])
    assert original["kind"] == "day-plan" and len(original["sources"]) == 6
    summary = view["summary"]
    assert [p["text"] for p in summary["points"]] == ["June's row B hay from yesterday is still open.",
                                                      "June missed evening hay and is on stall rest."]
    assert summary["dropped_uncited_points"] == 2
    assert summary["tasks_changed"] is False and summary["message_sent"] is False and summary["record_saved"] is False
    assert [s["label"] for s in summary["points"][1]["sources"]] == ["Missed: Evening hay", "Stall rest: June"]
    assert view["source_current"] is True and view["effect"] == "private_review_only"
    assert [db.tasks.rows, db.care_misses.rows, db.stall_rest_orders.rows, db.shift_handoff_reports.rows] == before
    assert not db.notifications.rows
    read = client.get(ROOT + "/jobs/" + job["id"])
    assert read.headers["cache-control"] == "private, no-store"
    assert "does not exist" not in read.text and "change June's feed" not in read.text
    db.tasks.rows[0]["title"] = "Hay row B (moved)"
    assert client.get(ROOT + "/jobs/" + job["id"]).json()["source_current"] is False


def test_stale_versions_and_empty_days_are_refused(on):
    _, _, client = setup()
    stale = client.post(ROOT + "/prepare", json={"request_id": "day-plan-stale-1", "source_version": "0" * 64})
    assert stale.status_code == 409
    _, extractor, empty = setup(empty=True)
    version = empty.get(ROOT + "/context").json()["source_version"]
    nothing = empty.post(ROOT + "/prepare", json={"request_id": "day-plan-empty-1", "source_version": version})
    assert nothing.status_code == 422 and not extractor.calls


def test_a_resend_returns_the_first_summary_and_another_kind_cannot_reuse_it(on):
    db, extractor, client = setup()
    ctx = client.get(ROOT + "/context").json()
    body = {"request_id": "day-plan-resend-1", "source_version": ctx["source_version"]}
    first = client.post(ROOT + "/prepare", json=body)
    assert first.status_code == 201, first.text
    db.tasks.rows[0]["status"] = "in_progress"
    again = client.post(ROOT + "/prepare", json=body)
    assert again.status_code == 201 and again.json()["job"]["id"] == first.json()["job"]["id"] and len(extractor.calls) == 1


def test_the_generic_ai_routes_hide_summaries_and_refuse_direct_creation(on):
    db, _, client = setup()
    job, view = prepare(client)
    generic = "/api/ai/draft-jobs"
    listed = client.get(generic)
    assert listed.status_code == 200 and all(j["id"] != job["id"] for j in listed.json()["jobs"])
    version = view["job"]["output_version"]
    checks = [
        ("get", f"{generic}/{job['id']}", None),
        ("get", f"{generic}/create-receipts/day-plan-request-1", None),
        ("post", f"{generic}/{job['id']}/review", {"action": "approved_no_save", "expected_output_version": version}),
        ("post", f"{generic}/{job['id']}/official-save", {"expected_output_version": version, "idempotency_key": "no-summary-save",
                                                         "lane": "inventory_supply", "items": [{"name": "Feed", "quantity": 2, "unit": "bag",
                                                         "category": "Feed", "review_status": "reviewed"}]}),
        ("post", f"{generic}/{job['id']}/provider-file-cleanup", {"request_id": "cleanup-request-2"}),
    ]
    for method, path, body in checks:
        response = client.post(path, json=body) if method == "post" else client.get(path)
        assert response.status_code == 404, (path, response.status_code, response.text)
    assert not db.inventory.rows
    from core import input_recovery
    with pytest.raises(Exception):
        asyncio.run(input_recovery.authorize(db, db.users.rows[0], {"adapter": "ai_review", "record_id": job["id"], "source_version": version}))
    direct = client.post(generic, json={"source_type": "cited_summary", "requested_output": "private_cited_summary",
                                        "source_text": "{}", "prompt": "x"})
    assert direct.status_code == 403
    upload = client.post("/api/ai/draft-jobs/upload-intents", json={"source_type": "cited_summary", "filename": "x.txt", "mime_type": "text/plain", "byte_size": 10})
    assert upload.status_code == 403


def test_switching_off_after_a_summary_hides_it(on, monkeypatch):
    _, _, client = setup()
    job, _ = prepare(client)
    monkeypatch.setenv("AI_FEATURES", "")
    assert client.get(ROOT + "/jobs/" + job["id"]).status_code == 404
