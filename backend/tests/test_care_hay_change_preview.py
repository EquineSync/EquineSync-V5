"""What a change to a hay instruction, or its end, would do: the read behind its form (FF-08-R003, FF-08-R004).

core/care_hay_change_preview over a fake database holding exactly the rows a new instruction saves. That a save then
does what this shows is in test_care_hay_change_save.py, on a real one.
"""
from __future__ import annotations

import asyncio
import copy
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import care_hay_change as change  # noqa: E402
from core import care_hay_change_paths as paths  # noqa: E402
from core import care_hay_change_preview as preview  # noqa: E402
from core import care_instruction_versions as w1  # noqa: E402
from core import care_w1_activation as activation  # noqa: E402
from core import turnout_approvals  # noqa: E402
from tests.test_care_hay_change import BARN, HORSE_ROW, MEAL, NOW, ZONE, current, planned, saved, seven  # noqa: E402
from tests.test_community_help import _Coll, _DB  # noqa: E402

LEAD = {"id": "lead", "role": "barn_manager", "barn_id": BARN, "home_barn_id": BARN, "home_role": "barn_manager"}
ASKED = {"start": "2026-12-26", "end": "2026-12-30", "local_time": "07:00", "before": "30", "after": "120",
         "hay_type": "Alfalfa", "hay_lbs": "4", "ends": False}


class _Sessions(_Coll):
    """The shared fake's reads take no session; the planner's do."""
    def find(self, query=None, projection=None, session=None):
        return super().find(query, projection)


class _World(_DB):
    def __getitem__(self, name):
        colls = object.__getattribute__(self, "_colls")
        if name not in colls:
            colls[name] = _Sessions(name, self)
        return colls[name]


@pytest.fixture(autouse=True)
def _open(monkeypatch):
    """New saves open and W1 bound: what the change that opens them, plus activation, would leave."""
    monkeypatch.setattr(activation, "CREATE_OPEN", True)
    monkeypatch.setattr(activation, "active", lambda db: True)


def _db(state=None):
    state = state or saved()
    db = _World()
    db.seed("barns", [{"id": BARN, "timezone": ZONE}])
    db.seed("horses", [state["horse"]])
    db.seed("feed_templates", [state["meal"]])
    db.seed("task_templates", [state["template"]])
    db.seed("care_instruction_selections", [state["selection"]])
    db.seed("care_instruction_versions", list(state["versions"].values()))
    db.seed("tasks", state["tasks"])
    return db


def _ask(db, *, user=LEAD, horse=HORSE_ROW, meal_id=MEAL, now=NOW, **changes):
    before = copy.deepcopy({name: c.rows for name, c in object.__getattribute__(db, "_colls").items()})
    out = asyncio.run(preview.preview(db, user=user, horse=horse, meal_id=meal_id, now=now, **{**ASKED, **changes}))
    assert object.__getattribute__(db, "written") == set()   # a preview writes nothing
    assert {name: object.__getattribute__(db, "_colls")[name].rows for name in before} == before
    return out


def _why(answer):
    assert answer["command"] is None and answer["can_change"] is False
    return (answer["reason"] or {}).get("code")


def test_it_shows_the_hay_before_and_after_and_every_feeding_from_the_first_day():
    answer = _ask(_db())
    assert (answer["before"]["hay"], answer["before"]["local_time"]) == ("2 lb Timothy", "07:00")
    assert (answer["after"]["hay"], answer["after"]["first_day"], answer["after"]["last_day"]) == (
        "4 lb Alfalfa", "2026-12-26", "2026-12-30")
    assert [(f["scheduled_at"], f["what"]) for f in answer["feedings"]] == [
        (seven(day), "changed") for day in (26, 27, 28, 29, 30)]
    assert answer["feedings"][0]["local"] == "2026-12-26T07:00:00-06:00"
    assert answer["can_change"] is True and answer["reason"] is None and answer["problems"] == []


def test_its_command_plans_exactly_what_it_showed_and_asks_only_for_the_reason_and_the_urgent_mark():
    state = saved()
    command = _ask(_db(state), local_time="08:00")["command"]
    assert (command["action"], command["base_version"]) == ("change", current(state))
    assert not {"reason", "urgent"} & set(command["data"])
    data = {**command["data"], "reason": "Losing weight", "urgent": True}
    plan, _ = planned(state, data, base=command["base_version"])
    assert change.feedings_digest(plan, state) == command["data"]["feedings_digest"]
    assert set(data) == set(change.HayChangeIn.model_fields)
    assert data["hay_lbs"] == 4 and type(data["hay_lbs"]) is int   # as a browser sends a whole amount back


def test_new_and_cancelled_feedings_are_listed_by_the_day_they_fall_on():
    answer = _ask(_db(), local_time="08:00", start="2026-12-29")
    assert [(f["local"][8:16], f["what"]) for f in answer["feedings"]] == [
        ("29T07:00", "cancelled"), ("29T08:00", "new"), ("30T07:00", "cancelled"), ("30T08:00", "new")]


def test_a_feeding_that_stays_is_shown_as_kept_with_its_own_window():
    state = saved()
    state["tasks"][2].update(status="completed")
    kept = [f for f in _ask(_db(state))["feedings"] if f["what"] == "kept"]
    assert [(f["scheduled_at"], f["window_start"]) for f in kept] == [(seven(27), state["tasks"][2]["window_start"])]


def test_a_replaced_feeding_recorded_as_given_is_shown_on_the_day_it_leaves_with_no_new_one():
    """Its record is stored and its status not yet: the day would otherwise be missing one, with nothing to say why."""
    state = saved()
    state["tasks"][2].update(status="cancelled", cancel_reason=change.CANCEL_REASON)
    db = _db(state)
    assert [f["what"] for f in _ask(db, local_time="08:00")["feedings"] if f["local"][8:10] == "27"] == ["new"]
    db.seed("task_completions", [{"id": "done-1", "task_id": state["tasks"][2]["id"], "tenant_id": "default",
                                  "barn_id": BARN, "outcome": "done"}])
    assert [(f["scheduled_at"], f["what"]) for f in _ask(db, local_time="08:00")["feedings"]
            if f["local"][8:10] == "27"] == [(seven(27), "kept")]


def test_an_end_asks_only_for_its_first_day_and_shows_what_it_cancels():
    answer = _ask(_db(), ends=True, end="", local_time="", before="", after="", hay_type="", hay_lbs="")
    assert answer["after"] is None and [f["what"] for f in answer["feedings"]] == ["cancelled"] * 5
    data = answer["command"]["data"]
    assert data["ends"] is True and not {"hay_type", "hay_lbs", "effective_until", "local_time"} & set(data)
    assert change.HayChangeIn.model_validate({**data, "reason": "Sold"})


@pytest.mark.parametrize("changes,problem", [
    ({"hay_type": "  "}, ("hay_type", "hay_type_missing", "Enter the hay type.")),
    ({"hay_type": "x" * 201}, ("hay_type", "hay_type_too_long", "Keep the hay type to 200 characters.")),
    ({"hay_lbs": ""}, ("hay_lbs", "hay_lbs_missing", "Enter the hay in pounds, more than 0.")),
    ({"hay_lbs": "0"}, ("hay_lbs", "hay_lbs_missing", "Enter the hay in pounds, more than 0.")),
    ({"hay_lbs": "nan"}, ("hay_lbs", "hay_lbs_missing", "Enter the hay in pounds, more than 0.")),
    ({"hay_lbs": "-1"}, ("hay_lbs", "hay_lbs_missing", "Enter the hay in pounds, more than 0.")),
    ({"start": "2026-12-23"}, ("start", "start_past", "Choose today or a later day.")),
    ({"start": ""}, ("start", "start_missing", "Choose the first day.")),
    ({"hay_type": "Timothy", "hay_lbs": "2"}, ("start", "nothing_changes", "Nothing would change.")),
])
def test_each_field_that_needs_changing_says_so_and_offers_no_command(changes, problem):
    answer = _ask(_db(), **changes)
    assert [(p["field"], p["code"], p["message"]) for p in answer["problems"]] == [problem]
    assert answer["command"] is None and answer["can_change"] is False


def test_every_field_is_answered_at_once():
    answer = _ask(_db(), hay_type="", hay_lbs="", end="", local_time="7am", before="-1")
    assert [p["field"] for p in answer["problems"]] == ["end", "time", "before", "hay_type", "hay_lbs"]


@pytest.mark.parametrize("case,code", [
    ("closed", "create_not_open"), ("not_bound", "not_ready"), ("merged", "horse_merged"), ("visiting", "not_home_barn"),
    ("no_standing_permission", "owner_approval_needed")])
def test_a_person_who_cannot_save_it_still_sees_what_it_would_do_and_why_not(monkeypatch, case, code):
    db, user, horse = _db(), LEAD, HORSE_ROW
    if case == "closed":
        monkeypatch.setattr(activation, "CREATE_OPEN", False)
    elif case == "not_bound":
        monkeypatch.setattr(activation, "active", lambda db: False)
    elif case == "merged":
        horse = {**HORSE_ROW, "lifecycle_state": "merged"}
        db.horses.rows[0] = dict(horse)
    elif case == "visiting":
        user = {**LEAD, "home_barn_id": "barn-2"}
    else:
        db.seed(turnout_approvals.AUTHORITY, [{"barn_id": BARN, "horse_id": HORSE_ROW["id"], "granted": False}])
    answer = _ask(db, user=user, horse=horse)
    assert _why(answer) == code and len(answer["feedings"]) == 5
    if code == "owner_approval_needed":
        assert answer["reason"]["message"] == paths.REQUEST_REFUSAL


def test_a_trainer_needs_no_standing_permission():
    db = _db()
    db.seed(turnout_approvals.AUTHORITY, [{"barn_id": BARN, "horse_id": HORSE_ROW["id"], "granted": False}])
    assert _ask(db, user={**LEAD, "role": "trainer", "home_role": "trainer"})["can_change"] is True


@pytest.mark.parametrize("case,code", [("none", "none_to_change"), ("ordinary", "none_to_change"),
                                       ("ended", "already_ended"), ("ended_before_it_started", "already_ended"),
                                       ("unreadable", "unreadable"), ("version_missing", "unreadable")])
def test_an_instruction_there_is_nothing_to_change_on_says_which(case, code):
    db, now = _db(), NOW
    if case == "none":
        db.task_templates.rows.clear()
    elif case == "ordinary":
        db.task_templates.rows[0].pop(w1.MARKER)
    elif case == "ended":
        now = NOW.replace(year=2027)
    elif case == "ended_before_it_started":
        db.care_instruction_selections.rows[0]["intervals"] = []
    elif case == "unreadable":
        db.care_instruction_selections.rows.clear()
    else:
        db.care_instruction_versions.rows.clear()
    answer = _ask(db, now=now)
    assert _why(answer) == code and answer["feedings"] == []


def test_what_changes_while_it_is_read_asks_for_another_look():
    db = _db()
    db.horses.rows[0]["name"] = "Comet II"   # saved after the page's own read of the horse
    answer = _ask(db)
    assert _why(answer) == "changed_just_now" and answer["before"]["hay"] == "2 lb Timothy"


def test_a_meal_the_barn_does_not_have_is_not_found():
    with pytest.raises(HTTPException) as missing:
        _ask(_db(), meal_id="meal-elsewhere")
    assert missing.value.status_code == 404
