"""What a horse's versioned hay instructions say, and what a new one would do (FF-08-R001/R003/R010, FF-21-R001/R008).

The two reads of core/care_hay_view.py and the Feed tab's held meal, over the shared fake database: every state, every
reason a new one cannot start, and every field a preview can refuse. The round trip through the real writer is in
test_care_w1_activation.py.
"""
from __future__ import annotations

import asyncio
import copy
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import care_hay_view as view  # noqa: E402
from core import care_instruction_versions as w1  # noqa: E402
from core import care_w1_activation as activation  # noqa: E402
from core import feed_schedule as fs  # noqa: E402
from core import onboarding_commands  # noqa: E402
from core.horse_ledger_grants import REMOVED_FIELD  # noqa: E402
from tests.test_community_help import BARN, GROOM, MANAGER, OWNER, TRAINER, _DB, _user  # noqa: E402

NOW = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)   # 9:00 AM in Chicago, a Monday
ZONE = "America/Chicago"
HORSE = {"id": "horse-1", "barn_id": BARN, "name": "Comet"}
LEAD = {**MANAGER, "home_barn_id": BARN, "home_role": MANAGER["role"]}
HAY = {"meal": "morning", "hay_type": "Timothy", "hay_lbs": 2}


def _meal(meal_id="meal-am", **changes):
    return {"id": meal_id, "barn_id": BARN,
            **w1._ProducerMeal.model_validate({**HAY, **changes}).model_dump()}


def _receipt(meal_id="meal-am", data=None, request_id="save-meal-am", **changes):
    return {"actor_id": "admin-1", "barn_id": BARN, "action": "feed_templates", "request_id": request_id,
            "state": "completed", "result": {"id": meal_id},
            "fingerprint": onboarding_commands.version({"data": data or HAY, "base_version": "new"}), **changes}


def _fake(*, meals=None, receipts=None, horse=None):
    db = _DB()
    db.seed("horses", [{**HORSE, **(horse or {})}, {"id": "horse-x", "barn_id": "other-barn", "name": "Far"}])
    db.seed("barns", [{"id": BARN, "timezone": ZONE}])
    db.seed("feed_templates", [_meal()] if meals is None else meals)
    db.seed("onboarding_command_receipts", [_receipt()] if receipts is None else receipts)
    db.seed("users", [{"id": "manager-1", "full_name": "Manager 1"}, {"id": "admin-1", "full_name": "Admin 1"}])
    return db


def _at(**delta):
    return w1.stamp(NOW + timedelta(**delta))


def _instruction(db, intervals, *, meal_id="meal-am", binding="bind-1", planned=None, content=None):
    """The records a saved assignment leaves: template, selection, one version per interval and its proof."""
    base = {"tenant_id": "default", "barn_id": BARN, "horse_id": "horse-1", w1.MARKER: binding}
    rows = []
    for number, (start, end) in enumerate(intervals, 1):
        version = f"{binding}-v{number}"
        rows.append({"from": start, "until": end, "version_id": version})
        db.seed("care_instruction_versions", [{
            **base, "id": version, "zone": ZONE, "local_time": "06:30", "created_at": _at(days=-9),
            "effective_from": start, "effective_until": end, "window_minutes_before": 30, "window_minutes_after": 120,
            **({"reason": f"Reason {number}"} if number > 1 else {}),
            "source": {"content": {**HAY, "hay_type": "Orchard", "hay_lbs": 3.5, **(content or {})}}}])
        db.seed("care_assignment_proofs", [{
            **base, "id": f"proof-{version}", "result": {"version_id": version},
            "operation": {"receipt_key": {"actor_id": "manager-1"}}}])
    db.seed("care_instruction_selections", [{**base, "intervals": rows}])
    db.seed("task_templates", [{**base, "id": f"template-{binding}", "category": "feed", "active": True,
                                "feed_horse_id": "horse-1", "feed_template_id": meal_id,
                                "materialized_until": planned or intervals[-1][1]}])


def _open(monkeypatch, db):
    """Create open and W1 bound for this database: what the change that opens it, plus activation, would leave."""
    monkeypatch.setattr(activation, "CREATE_OPEN", True)
    monkeypatch.setattr(activation, "active", lambda candidate: candidate is db)


def _read(db, user=LEAD, horse=None, now=NOW):
    return asyncio.run(view.instructions_view(db, user=user, horse={**HORSE, **(horse or {})}, now=now))


def _why(db, **asked):
    """The first meal's reason code, or None when it can start."""
    return (_read(db, **asked)["meals"][0]["reason"] or {}).get("code")


def _problems(db, **asked):
    return [(p["field"], p["code"], p["message"]) for p in _preview(db, **asked)["problems"]]


def _preview(db, *, user=LEAD, horse=None, now=NOW, meal_id="meal-am", **changes):
    asked = {"start": "2026-12-22", "end": "2026-12-24", "local_time": "07:00", "before": "30", "after": "120",
             **changes}
    return asyncio.run(view.preview(db, user=user, horse={**HORSE, **(horse or {})}, meal_id=meal_id, now=now, **asked))


def _client(db, user):
    async def get_current_user():
        return copy.deepcopy(user)
    app = FastAPI()
    app.include_router(activation.build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


READ = "/api/care/w1/horses/horse-1/instructions"
SOON = datetime.now(timezone.utc).date() + timedelta(days=2)   # the routes read the real clock
PREVIEW = f"{READ}/meal-am/preview?start={SOON}&end={SOON + timedelta(days=2)}&time=07:00"


# ---------------------------------------------------------------- what is in force

def test_an_interval_starts_on_its_first_instant_and_ends_before_its_last():
    interval = {"from": _at(), "until": _at(days=1)}
    assert w1.interval_state(interval, NOW - timedelta(microseconds=1)) == w1.SCHEDULED
    assert w1.interval_state(interval, NOW) == w1.CURRENT
    assert w1.interval_state(interval, NOW + timedelta(days=1, microseconds=-1)) == w1.CURRENT
    assert w1.interval_state(interval, NOW + timedelta(days=1)) == w1.ENDED


def test_the_one_in_force_wins_then_the_next_to_start_then_the_last_to_end():
    def row(name, start, end):
        return {"from": _at(days=start), "until": _at(days=end), "version_id": name}
    past, older, now, soon, later = (row("past", -4, -2), row("older", -9, -8), row("now", -1, 1), row("soon", 2, 3),
                                     row("later", 5, 6))
    assert w1.instruction_in_force([later, past, now, soon], NOW) == (w1.CURRENT, now)
    assert w1.instruction_in_force([later, past, soon], NOW) == (w1.SCHEDULED, soon)
    assert w1.instruction_in_force([past, older], NOW) == (w1.ENDED, past)


def test_no_interval_left_is_an_instruction_ended_before_it_started():
    """What an end from now leaves of one that had not started yet: ended, with no hay to show."""
    assert w1.instruction_in_force([], NOW) == (w1.ENDED, None)


@pytest.mark.parametrize("intervals", [
    None, {}, "", "text", [None], [{}], [{"from": "2026-12-20T00:00:00", "until": "2026-12-30T00:00:00"}],
    [{"from": "2026-12-30T00:00:00Z", "until": "2026-12-20T00:00:00Z"}],
    [{"from": "2026-12-20T00:00:00Z", "until": "2026-12-30T00:00:00Z"}] * 2,
])
def test_anything_unreadable_or_doubled_is_never_guessed(intervals):
    assert w1.instruction_in_force(intervals, NOW) == (w1.UNREADABLE, None)


# ---------------------------------------------------------------- the saved input

@pytest.mark.parametrize("sent", [HAY, {**HAY, "hay_lbs": 2.5}, {**HAY, "grain_lbs": 0}])
def test_the_saved_input_is_the_one_its_fingerprint_proves(sent):
    found = view.saved_input(_meal(**{k: v for k, v in sent.items() if k != "meal"}), _receipt(data=sent))
    assert found == sent and type(found["hay_lbs"]) is type(sent["hay_lbs"])


def test_an_unproved_input_is_none():
    assert view.saved_input(_meal(), None) is None
    assert view.saved_input(_meal(), _receipt(data={**HAY, "hay_type": "Alfalfa"})) is None
    assert view.saved_input(_meal(), _receipt(data={**HAY, "hay_lbs": 2.0})) is None   # no browser can send 2.0 back
    assert view.saved_input({**_meal(), "hay_lbs": None}, _receipt()) is None


# ---------------------------------------------------------------- can one start

def test_every_meal_says_new_instructions_are_not_available_while_create_is_closed(monkeypatch):
    db = _fake()
    monkeypatch.setattr(activation, "active", lambda candidate: True)
    assert activation.CREATE_OPEN is False
    body = _read(db)
    assert body["create_open"] is False and body["zone"] == ZONE and body["as_of"] == w1.stamp(NOW)
    assert body["meals"] == [{
        "meal_id": "meal-am", "meal": "morning", "state": "none", "current": None, "scheduled": [], "history": [],
        "open_feedings": [], "planned_until": None, "can_start": False,
        "reason": {"code": "create_not_open",
                   "message": "Versioned hay instructions are not available to start yet."}}]


def test_a_confirmed_hay_meal_can_start_once_create_is_open(monkeypatch):
    db = _fake()
    monkeypatch.setattr(activation, "CREATE_OPEN", True)
    assert _why(db) == "not_ready"   # open, but nothing bound here
    _open(monkeypatch, db)
    row = _read(db)["meals"][0]
    assert row["can_start"] is True and row["reason"] is None


@pytest.mark.parametrize("meal,code", [
    ({"grain_type": "Oats"}, "not_hay_only"), ({"grain_lbs": 1}, "not_hay_only"),
    ({"supplements": "Salt"}, "not_hay_only"), ({"med_timing": "With food"}, "not_hay_only"),
    ({"instructions": "Soak it"}, "not_hay_only"),
    ({"hay_type": None}, "hay_missing"), ({"hay_type": "  "}, "hay_missing"), ({"hay_lbs": 0}, "hay_missing"),
    ({"hay_lbs": None}, "hay_missing"),
])
def test_a_meal_a_hay_instruction_cannot_cover_says_which_part(monkeypatch, meal, code):
    db = _fake(meals=[_meal(**meal)])
    _open(monkeypatch, db)
    row = _read(db)["meals"][0]
    assert (row["can_start"], row["reason"]) == (False, {"code": code, "message": view.BLOCKS[code]})


@pytest.mark.parametrize("receipts", [
    [], [_receipt(state="pending")], [_receipt(barn_id="other-barn")], [_receipt(action="horses")],
    [_receipt(data={**HAY, "hay_lbs": 9})], [_receipt(), _receipt(request_id="save-again")],
])
def test_a_meal_with_no_single_proved_save_is_unconfirmed(monkeypatch, receipts):
    db = _fake(receipts=receipts)
    _open(monkeypatch, db)
    assert _why(db) == "meal_unconfirmed"


@pytest.mark.parametrize("active", [True, False])
def test_a_meal_on_the_ordinary_schedule_now_or_before_cannot_start(monkeypatch, active):
    db = _fake()
    db.seed("task_templates", [{"id": "tpl", "tenant_id": "default", "barn_id": BARN, "category": "feed",
                                "feed_horse_id": "horse-1", "feed_template_id": "meal-am", "active": active}])
    _open(monkeypatch, db)
    assert _read(db)["meals"][0]["state"] == "none" and _why(db) == "already_scheduled"


def test_a_merged_horse_and_a_visiting_lead_cannot_start(monkeypatch):
    db = _fake()
    _open(monkeypatch, db)
    assert _why(db, horse={"lifecycle_state": "merged"}) == "horse_merged"
    visiting = {**LEAD, "home_barn_id": "other-barn", "active_membership_id": "membership-1"}
    assert _why(db, user=visiting) == "not_home_barn"
    assert _why(db, user=MANAGER) == "not_home_barn"   # no home barn on the request


# ---------------------------------------------------------------- what is there

def test_a_current_instruction_shows_its_own_hay_dates_and_who_set_it(monkeypatch):
    db = _fake()
    _instruction(db, [(_at(days=-1), _at(days=3))])
    _open(monkeypatch, db)
    row = _read(db)["meals"][0]
    assert row["state"] == "current" and row["planned_until"] == _at(days=3)
    assert row["current"] == {
        "version_id": "bind-1-v1", "hay_type": "Orchard", "amount": 3.5, "unit": "lb", "hay": "3.5 lb Orchard",
        "effective_from": _at(days=-1), "effective_until": _at(days=3), "zone": ZONE, "local_time": "06:30",
        "window_minutes_before": 30, "window_minutes_after": 120, "change_reason": None,   # a first one has no reason
        "set_at": _at(days=-9), "set_by": {"id": "manager-1", "name": "Manager 1"},   # not who described the meal
        "owner_side": None}   # saved before owner notices were kept
    assert row["scheduled"] == row["history"] == []
    assert row["reason"]["code"] == "already_versioned"


def test_versions_are_kept_apart_by_when_they_apply():
    db = _fake()
    _instruction(db, [(_at(days=-8), _at(days=-6)), (_at(days=-6), _at(days=-1)), (_at(days=-1), _at(days=2)),
                      (_at(days=4), _at(days=5)), (_at(days=2), _at(days=4))])
    row = _read(db)["meals"][0]
    assert row["current"]["version_id"] == "bind-1-v3"
    assert [v["version_id"] for v in row["scheduled"]] == ["bind-1-v5", "bind-1-v4"]   # soonest first
    assert [v["version_id"] for v in row["history"]] == ["bind-1-v2", "bind-1-v1"]     # latest first
    assert [v["change_reason"] for v in (row["current"], *row["history"])] == ["Reason 3", "Reason 2", None]


def test_an_instruction_ended_before_it_started_reads_ended_and_shows_no_hay(monkeypatch):
    db = _fake()
    _instruction(db, [(_at(days=2), _at(days=5))], planned=_at())
    db.care_instruction_selections.rows[0]["intervals"] = []   # as the end leaves it
    row = _read(db)["meals"][0]
    assert (row["state"], row["current"], row["scheduled"], row["history"]) == ("ended", None, [], [])
    monkeypatch.setattr(fs, "now_utc", lambda: NOW)
    [tab] = asyncio.run(fs.horse_feed_view(db, barn_id=BARN, horse=HORSE))["meals"]
    assert (tab["ration"], tab["time"], tab["on_schedule"]) == (None, None, False)


@pytest.mark.parametrize("interval,state,where", [((1, 3), "scheduled", "scheduled"), ((-5, -1), "ended", "history")])
def test_a_later_or_ended_instruction_is_not_shown_as_current(interval, state, where):
    db = _fake()
    _instruction(db, [(_at(days=interval[0]), _at(days=interval[1]))])
    row = _read(db)["meals"][0]
    assert row["state"] == state and row["current"] is None and len(row[where]) == 1


def test_the_meals_are_in_the_order_of_the_day_as_on_the_feed_tab(monkeypatch):
    db = _fake(meals=[_meal("m-pm", meal="evening"), _meal("m-x", meal="late check"), _meal("m-am"),
                      _meal("m-noon", meal="midday")])
    monkeypatch.setattr(fs, "now_utc", lambda: NOW)
    tab = asyncio.run(fs.horse_feed_view(db, barn_id=BARN, horse=HORSE))["meals"]
    ids = [m["meal_id"] for m in _read(db)["meals"]]
    assert ids == [m["feed_template_id"] for m in tab] == ["m-am", "m-noon", "m-pm", "m-x"]


def test_a_barn_that_never_chose_its_time_zone_is_told_so():
    for zone, chosen, used in ((ZONE, True, ZONE), (None, False, "America/New_York"), ("Nowhere/None", False, "UTC")):
        db = _fake()
        db.barns.rows[0]["timezone"] = zone
        for body in (_read(db), _preview(db)):
            assert (body["zone"], body["zone_chosen"]) == (used, chosen)


def test_an_instruction_follows_its_meal_to_the_horse_a_merge_kept(monkeypatch):
    """A merge points the feed task template at the kept horse; the versions keep the horse they were set for."""
    db = _fake()
    _instruction(db, [(_at(days=-1), _at(days=3))])
    for name in ("care_instruction_versions", "care_instruction_selections", "care_assignment_proofs"):
        db[name].rows[0]["horse_id"] = "horse-merged-away"
    row = _read(db)["meals"][0]
    assert row["state"] == "current" and row["current"]["set_by"]["name"] == "Manager 1"
    assert _feed(db, monkeypatch)["ration"] == "3.5 lb Orchard"


@pytest.mark.parametrize("damage", [
    {"source": "text"}, {"source": {"content": "text"}}, {"source": {"content": {**HAY, "hay_lbs": "two"}}},
    {"source": {}}, {"source": {"content": {}}}, {"zone": None}, {"local_time": None},
    {"source": {"content": {**HAY, "hay_type": None}}}, {"source": {"content": {**HAY, "hay_lbs": None}}},
])
def test_a_badly_shaped_version_is_unreadable_and_never_an_error(monkeypatch, damage):
    db = _fake()
    _instruction(db, [(_at(days=-1), _at(days=3))])
    db.care_instruction_versions.rows[0].update(damage)
    assert _read(db)["meals"][0]["state"] == "unreadable"
    assert "care_instruction" not in _feed(db, monkeypatch)


def test_a_history_with_a_missing_version_is_unreadable_not_shorter():
    db = _fake()
    _instruction(db, [(_at(days=-5), _at(days=-1)), (_at(days=-1), _at(days=3))])
    db.care_instruction_versions.rows = db.care_instruction_versions.rows[1:]
    row = _read(db)["meals"][0]
    assert row["state"] == "unreadable" and row["current"] is None and row["scheduled"] == row["history"] == []
    db.care_instruction_selections.rows = []
    assert _read(db)["meals"][0]["state"] == "unreadable"


def test_open_feedings_are_soonest_first_with_the_status_today_shows():
    db = _fake()
    _instruction(db, [(_at(days=-1), _at(days=3))])

    def task(name, hours, status="scheduled"):
        when = NOW + timedelta(hours=hours)
        return {"id": name, "tenant_id": "default", "barn_id": BARN, "status": status, w1.MARKER: "bind-1",
                "template_id": "template-bind-1",
                "scheduled_at": w1.stamp(when), "window_start": w1.stamp(when - timedelta(minutes=30)),
                "window_end": w1.stamp(when + timedelta(hours=2)), "instruction_version_id": "bind-1-v1"}
    db.seed("tasks", [task("tomorrow", 24), task("late", -5), task("now", 0), task("done", -24, "completed"),
                      task("skipped", -48, "skipped"), task("cancelled", 48, "cancelled")])
    feedings = _read(db)["meals"][0]["open_feedings"]
    assert [(f["task_id"], f["status"]) for f in feedings] == [("late", "overdue"), ("now", "due"),
                                                               ("tomorrow", "scheduled")]
    assert feedings[0]["version_id"] == "bind-1-v1"


def test_an_instruction_whose_meal_is_no_longer_described_is_still_shown():
    db = _fake(meals=[])
    _instruction(db, [(_at(days=-1), _at(days=3))])
    assert [(r["meal_id"], r["meal"], r["state"]) for r in _read(db)["meals"]] == [("meal-am", None, "current")]


def test_a_version_of_another_meal_is_never_shown_as_this_ones(monkeypatch):
    db = _fake(meals=[_meal(), _meal("meal-pm", meal="evening")])
    _instruction(db, [(_at(days=-1), _at(days=3))])
    _instruction(db, [(_at(days=-1), _at(days=3))], meal_id="meal-pm", binding="bind-2")
    assert [m["state"] for m in _read(db)["meals"]] == ["current", "current"]
    db.care_instruction_selections.rows[0]["intervals"][0]["version_id"] = "bind-2-v1"
    assert [m["state"] for m in _read(db)["meals"]] == ["unreadable", "current"]
    held = _feed(db, monkeypatch)
    assert held["care_assignment_held"] is True and held["ration"] is None and "care_instruction" not in held


def test_another_horse_or_barn_never_lends_its_instruction():
    for change in ({}, {"feed_horse_id": "horse-2"}, {"barn_id": "other-barn"}):
        db = _fake()
        _instruction(db, [(_at(days=-1), _at(days=3))])
        db.task_templates.rows[0].update(change)
        assert _read(db)["meals"][0]["state"] == ("none" if change else "current")


# ---------------------------------------------------------------- the preview

def test_a_preview_lists_the_exact_feedings_and_no_command_while_closed():
    body = _preview(_fake())
    assert body["problems"] == [] and body["zone"] == ZONE
    assert body["instruction"] == {
        "hay_type": "Timothy", "amount": 2.0, "unit": "lb", "hay": "2 lb Timothy", "first_day": "2026-12-22",
        "last_day": "2026-12-24", "effective_from": "2026-12-22T06:00:00.000000Z",
        "effective_until": "2026-12-25T06:00:00.000000Z", "local_time": "07:00", "window_minutes_before": 30,
        "window_minutes_after": 120}
    assert body["feedings"][0] == {
        "scheduled_at": "2026-12-22T13:00:00.000000Z", "local": "2026-12-22T07:00:00-06:00",
        "window_start": "2026-12-22T12:30:00.000000Z", "window_end": "2026-12-22T15:00:00.000000Z"}
    assert [f["local"][:10] for f in body["feedings"]] == ["2026-12-22", "2026-12-23", "2026-12-24"]
    assert (body["can_start"], body["command"], body["reason"]["code"]) == (False, None, "create_not_open")


def test_only_the_hay_is_shown_as_what_the_instruction_says():
    mixed = _fake(meals=[_meal(grain_type="Oats", grain_lbs=1, supplements="Salt")])
    assert _preview(mixed)["instruction"]["hay"] == "2 lb Timothy"


def test_an_open_preview_returns_the_command_that_saves_exactly_it(monkeypatch):
    db = _fake()
    _open(monkeypatch, db)
    body = _preview(db)
    command = body["command"]
    assert body["can_start"] is True and body["reason"] is None
    assert (command["adapter"], command["action"], command["base_version"]) == (w1.ADAPTER, w1.ACTION, "new")
    assert command["context"] == {"subject_id": "horse-1", "record_id": "meal-am",
                                  "source_version": activation.SOURCE_VERSION}
    data = w1.HayAssignmentIn.model_validate(command["data"])
    assert w1.due_instants(data) == [f["scheduled_at"] for f in body["feedings"]]
    assert data.producer.model_dump() == {"actor_id": "admin-1", "request_id": "save-meal-am", "base_version": "new"}
    assert data.producer_input == HAY and data.as_of == body["as_of"] == w1.stamp(NOW)
    assert body["valid_until"] == w1.stamp(NOW + activation.AS_OF_TOLERANCE)


def test_starting_today_never_reaches_back_before_now():
    body = _preview(_fake(), start="2026-12-21", end="2026-12-22", local_time="17:00")
    assert body["instruction"]["effective_from"] == w1.stamp(NOW)
    assert [f["local"][:16] for f in body["feedings"]] == ["2026-12-21T17:00", "2026-12-22T17:00"]
    morning = _preview(_fake(), start="2026-12-21", end="2026-12-22")   # 7:00 AM today has passed
    assert [f["local"][:16] for f in morning["feedings"]] == ["2026-12-22T07:00"]


def test_every_field_is_answered_at_once():
    body = _preview(_fake(), start="", end="soon", local_time="7am", before="-1", after="1441")
    assert [(p["field"], p["code"]) for p in body["problems"]] == [
        ("start", "start_missing"), ("end", "end_missing"), ("time", "time_missing"),
        ("before", "before_unreadable"), ("after", "after_unreadable")]
    assert body["feedings"] == [] and body["instruction"] is None and body["command"] is None


@pytest.mark.parametrize("value", ["", "7:00", "24:00", "12:60", "07:00:00", "07:00\n", "0\uff17:00"])
def test_a_time_the_command_would_refuse_is_asked_for_again(value):
    assert _problems(_fake(), local_time=value) == [("time", "time_missing", "Choose the feeding time.")]


def test_a_first_day_past_the_limit_is_refused_as_well_as_the_last():
    late = "Choose Sunday, January 3, 2027 or earlier. An instruction can be planned 14 days ahead for now."
    assert _problems(_fake(), start="2027-01-04", end="2027-01-05") == [
        ("start", "start_too_late", late), ("end", "end_too_late", late)]


@pytest.mark.parametrize("start,code", [("", "start_missing"), ("2026-12-19", "start_past")])
def test_a_last_day_in_the_past_is_refused_whatever_the_first_day_says(start, code):
    found = _problems(_fake(), start=start, end="2026-12-20")
    assert [(field, why) for field, why, _says in found] == [("start", code), ("end", "end_past")]
    assert found[1][2] == "Choose today or a later day."


@pytest.mark.parametrize("asked,field,code,says", [
    ({"start": "2026-12-20"}, "start", "start_past", "Choose today or a later day."),
    ({"start": "2026-02-30"}, "start", "start_missing", "Choose the first day."),
    ({"end": "2026-12-21"}, "end", "end_before_start", "The last day cannot be before the first day."),
    ({"end": "2027-01-04"}, "end", "end_too_late", "Choose Sunday, January 3, 2027 or earlier. An instruction can be "
                                                   "planned 14 days ahead for now."),
    ({"start": "2026-12-21", "end": "2026-12-21"}, "time", "time_passed",
     "7:00 AM has already passed on Monday, December 21, 2026. Choose a later time or a later last day."),
])
def test_a_refused_field_says_what_to_choose(asked, field, code, says):
    assert _problems(_fake(), **asked) == [(field, code, says)]


@pytest.mark.parametrize("hour", range(0, 24, 3))
def test_the_last_day_offered_can_always_be_planned(hour):
    now = datetime(2026, 12, 21, hour, 7, tzinfo=ZoneInfo(ZONE)).astimezone(timezone.utc)
    body = _preview(_fake(), start="2026-12-21", end="2027-01-03", local_time="23:59", now=now)
    assert body["problems"] == [] and len(body["feedings"]) == 14
    assert _preview(_fake(), end="2027-01-04", now=now)["problems"][0]["code"] == "end_too_late"


@pytest.mark.parametrize("now,days,time,code,says,times", [
    (datetime(2027, 3, 10, 15, tzinfo=timezone.utc), ("2027-03-12", "2027-03-16"), "02:30", "time_skipped",
     "2:30 AM does not happen on Sunday, March 14, 2027, because the clocks go forward. Choose 1:59 AM or earlier, or "
     "3:00 AM or later.", ["01:59", "03:00"]),
    (datetime(2027, 11, 3, 15, tzinfo=timezone.utc), ("2027-11-05", "2027-11-09"), "01:30", "time_repeats",
     "1:30 AM happens twice on Sunday, November 7, 2027, because the clocks go back. Choose 12:59 AM or earlier, or "
     "2:00 AM or later.", ["00:59", "02:00"]),
])
def test_a_clock_change_names_the_day_and_times_that_work(now, days, time, code, says, times):
    asked = {"start": days[0], "end": days[1], "now": now}
    problems = _preview(_fake(), local_time=time, **asked)["problems"]
    change = {"time_skipped": "2027-03-14", "time_repeats": "2027-11-07"}[code]
    assert problems == [{"field": "time", "code": code, "date": change, "times": times, "message": says}]
    # The change on the only day planned is still found: both ends of the range are looked at.
    assert _problems(_fake(), local_time=time, now=now, start=change, end=change) == [("time", code, says)]
    # The day after the last one is not planned, so a change on it refuses nothing, here or in the writer.
    eve = str(datetime.fromisoformat(change).date() - timedelta(days=1))
    try:
        body = _preview(_fake(), local_time=time, now=now, start=days[0], end=eve)
    except w1.CareAssignmentHeld as refused:
        pytest.fail(f"the writer refused a plan that ends before the clocks change: {refused}")
    assert body["problems"] == [] and body["feedings"][-1]["local"][:16] == f"{eve}T{time}"
    for offered in times:
        body = _preview(_fake(), local_time=offered, **asked)
        assert body["problems"] == [] and len(body["feedings"]) == 5


# ---------------------------------------------------------------- who, and nothing written

@pytest.mark.parametrize("user", [GROOM, OWNER, _user("rider-9", "rider"), _user("vet-1", "provider")])
def test_only_barn_leads_read_or_preview(user):
    db = _fake()
    client = _client(db, user)
    assert client.get(READ).status_code == client.get(PREVIEW).status_code == 403
    assert db.written == set()


def test_leads_read_and_preview_without_writing_anything():
    db = _fake()
    _instruction(db, [(_at(days=-1), _at(days=3))])
    for user in (LEAD, TRAINER, _user("owner-9", "barn_owner")):
        client = _client(db, user)
        for path in (READ, PREVIEW):
            answer = client.get(path)
            assert answer.status_code == 200, answer.text
            assert answer.headers["cache-control"] == "no-store"
        body = answer.json()   # a screen that sends no window gets these
        assert body["problems"] == [] and len(body["feedings"]) == 3
        asked = body["instruction"]
        assert (asked["window_minutes_before"], asked["window_minutes_after"]) == (30, 120)
    assert db.written == set()


def test_a_time_that_ends_in_a_line_break_is_asked_for_again_not_an_error():
    answer = _client(_fake(), LEAD).get(f"{PREVIEW}%0A")
    assert answer.status_code == 200, answer.text
    assert [p["code"] for p in answer.json()["problems"]] == ["time_missing"]


def test_another_barns_horse_or_meal_is_not_found():
    db = _fake()
    db.seed("feed_templates", [{**_meal("meal-far"), "barn_id": "other-barn"}])
    client = _client(db, LEAD)
    assert client.get(READ.replace("horse-1", "horse-x")).status_code == 404
    assert client.get(PREVIEW.replace("horse-1", "horse-x")).status_code == 404
    assert client.get(PREVIEW.replace("meal-am", "meal-far")).status_code == 404


def test_a_lead_removed_from_a_horse_finds_neither_read():
    db = _fake()
    db.horses.rows[0][REMOVED_FIELD] = [LEAD["id"]]
    client = _client(db, LEAD)
    assert client.get(READ).status_code == client.get(PREVIEW).status_code == 404


# ---------------------------------------------------------------- the Feed tab's held meal

def _feed(db, monkeypatch, now=NOW):
    monkeypatch.setattr(fs, "now_utc", lambda: now)
    return asyncio.run(fs.horse_feed_view(db, barn_id=BARN, horse=HORSE))["meals"][0]


def test_the_feed_tab_shows_the_hay_and_time_the_instruction_says(monkeypatch):
    db = _fake()
    _instruction(db, [(_at(days=-1), _at(days=3))])
    assert _feed(db, monkeypatch) == {
        "feed_template_id": "meal-am", "meal": "morning", "time": "06:30", "ration": "3.5 lb Orchard",
        "instructions": None, "on_schedule": True, "task_template_id": "template-bind-1",
        "care_assignment_held": True, "care_instruction": {
            "state": "current", "version_id": "bind-1-v1", "effective_from": _at(days=-1),
            "effective_until": _at(days=3), "planned_until": _at(days=3), "zone": ZONE}}


def test_no_ration_is_shown_before_it_starts_or_once_it_ends(monkeypatch):
    db = _fake()
    _instruction(db, [(_at(days=1), _at(days=3))])
    before = _feed(db, monkeypatch)
    assert (before["ration"], before["on_schedule"], before["care_instruction"]["state"]) == (None, True, "scheduled")
    after = _feed(db, monkeypatch, NOW + timedelta(days=3))
    assert (after["ration"], after["on_schedule"], after["care_instruction"]["state"]) == (None, False, "ended")


def test_a_meal_whose_planned_feedings_ran_out_is_not_on_the_schedule(monkeypatch):
    db = _fake()
    _instruction(db, [(_at(days=-1), _at(days=30))], planned=_at(days=2))
    assert _feed(db, monkeypatch)["on_schedule"] is True
    later = _feed(db, monkeypatch, NOW + timedelta(days=2))
    assert later["on_schedule"] is False and later["care_instruction"]["planned_until"] == _at(days=2)
    assert later["care_instruction"]["state"] == "current" and later["ration"] == "3.5 lb Orchard"


def test_a_held_meal_with_unreadable_records_restates_nothing(monkeypatch):
    db = _fake()
    _instruction(db, [(_at(days=-1), _at(days=3))])
    db.care_instruction_versions.rows = []
    row = _feed(db, monkeypatch)
    assert row["ration"] is None and row["care_assignment_held"] is True and "care_instruction" not in row
    assert row["time"] is None and row["on_schedule"] is True   # not the meal's usual time, which is not the version's
    assert _feed(db, monkeypatch, NOW + timedelta(days=3))["on_schedule"] is False   # its planned feedings are over
