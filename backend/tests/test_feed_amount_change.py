"""G-174 (words approved 28 Dec 2026, card Q56 E1 to E6): Change Amount on a setup meal whose amount is set.

A barn manager changes a meal's hay or grain amount, say a typo of 50 lb for 5. Each horse of the meal still on the old
amount takes the new one, and a horse with its own amount keeps it (decision 1). Each feeding not yet due that still
has the old amount takes the new one, and one already due, or that a person gave another amount, keeps it (decision
2). A blank, 0 or less is refused (E5; decision 3), only a fully saved meal changes (decision 5), a meal a care
instruction manages is refused (Q29 A11), and every change goes into the meal's history: who, when, old and new.
"""
from __future__ import annotations

import asyncio
import copy
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import feed_schedule as fs  # noqa: E402
from core.helpers import iso, now_utc  # noqa: E402
from tests.test_community_help import BARN, GROOM, MANAGER, TRAINER  # noqa: E402
from tests.test_feed_amount_add import (  # noqa: E402
    A11, MARK, STALE, _client, _db, _message, _no_audit, _not_yet_due, _on, _seed_horse_3, _tasks, _template)

CHANGE = "amount_change_pending"
HISTORY = "amount_history"
E5_HAY = "Hay (lbs) must be more than 0."
E5_GRAIN = "Grain (lbs) must be more than 0."
NOT_HERE = "This editor cannot change those fields."


def _meal(db):
    return db.feed_templates.rows[0]


def _change(client, shown=None, **amounts):
    """Change Amount as the screen sends it: with the amounts its form showed, read from the list unless given."""
    if shown is None:
        listed = client.get("/api/feed-templates")
        meal = next((m for m in listed.json() if m.get("id") == "meal-am"), {}) if listed.status_code == 200 else {}
        shown = {f: meal.get(f) for f in amounts if f in ("hay_lbs", "grain_lbs")}
    return client.put("/api/feed-templates/meal-am/amount-change", json={**amounts, "shown": shown})


def _recorded(monkeypatch):
    rows = []

    async def record(**kwargs):
        if kwargs.get("action") == "feed_template.amount_changed":
            rows.append(kwargs)
    monkeypatch.setattr("core.audit.record", record)
    return rows


def _fifty(monkeypatch, *horses):
    """A meal saved with 50 lb of Timothy, and these horses on it."""
    db = _db(hay_lbs=50)
    client = _client(MANAGER, db)
    for horse_id in horses:
        _on(client, horse_id)
    return db, client


def _upcoming(db, horse_id):
    now = iso(now_utc())
    return sorted((t for t in _tasks(db, horse_id) if _not_yet_due(t, now)), key=lambda t: t["scheduled_at"])


def _second_horse_stops(monkeypatch, db):
    templates = db.task_templates
    write = templates.update_one

    async def stopped(query, update, **options):   # horse-2's template changed meanwhile, each time it is written
        if query.get("id") == _template(db, "horse-2")["id"]:
            return type("R", (), {"matched_count": 0, "modified_count": 0})()
        return await write(query, update, **options)
    monkeypatch.setattr(templates, "update_one", stopped)
    return lambda: monkeypatch.setattr(templates, "update_one", write)


def test_the_new_amount_reaches_the_meal_its_horses_and_the_feedings_not_yet_due(monkeypatch):
    _no_audit(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1", "horse-2")
    assert client.put("/api/horses/horse-2/feed/meal-am", json={"on": False}).status_code == 200
    assert _template(db, "horse-1")["description"] == "50 lb Timothy"
    past = {**copy.deepcopy(_tasks(db, "horse-1")[0]), "id": "fed-earlier", "scheduled_at": "2026-12-01T12:00:00+00:00",
            "window_start": "2026-12-01T10:00:00+00:00", "window_end": "2026-12-01T14:00:00+00:00"}
    db.tasks.rows.append(past)   # a feeding already due keeps what it was made with

    response = _change(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert response.json()["task_templates_updated"] == 2
    assert _meal(db)["hay_lbs"] == 5 and CHANGE not in _meal(db)
    for horse_id in ("horse-1", "horse-2"):   # the switched-off horse too: switching it on again uses the new amount
        assert _template(db, horse_id)["payload_defaults"]["hay_lbs"] == 5
        assert _template(db, horse_id)["description"] == "5 lb Timothy"
    upcoming = _upcoming(db, "horse-1")
    assert upcoming and all(t["payload"]["hay_lbs"] == 5 for t in upcoming)
    assert next(t for t in db.tasks.rows if t["id"] == "fed-earlier")["payload"]["hay_lbs"] == 50
    assert client.get("/api/horses/horse-1/feed").json()["meals"][0]["ration"] == "5 lb Timothy"


def test_every_change_goes_into_the_meals_history_with_who_when_the_old_amount_and_the_new(monkeypatch):
    _no_audit(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1")
    db.feed_templates.rows[0].update({"grain_type": "Sweet feed", "grain_lbs": 2})

    assert _change(client, hay_lbs=5).status_code == 200
    assert _change(client, hay_lbs=6, grain_lbs=3).status_code == 200

    history = _meal(db).get(HISTORY, [])   # an absent history fails the assert below, not a KeyError
    assert [(h["field"], h["from"], h["to"], h["by"]) for h in history] == [
        ("hay_lbs", 50, 5, MANAGER["id"]), ("hay_lbs", 5, 6, MANAGER["id"]), ("grain_lbs", 2, 3, MANAGER["id"])]
    assert all(isinstance(h["at"], str) and h["at"] for h in history)


def test_a_horse_with_its_own_amount_keeps_it_and_its_feedings(monkeypatch):
    _no_audit(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1", "horse-2")
    _template(db, "horse-2")["payload_defaults"]["hay_lbs"] = 7   # this horse's own amount
    for task in _upcoming(db, "horse-2"):
        task["payload"]["hay_lbs"] = 7

    assert _change(client, hay_lbs=5).status_code == 200

    assert [_template(db, h)["payload_defaults"]["hay_lbs"] for h in ("horse-1", "horse-2")] == [5, 7]
    assert all(t["payload"]["hay_lbs"] == 7 for t in _upcoming(db, "horse-2"))
    assert all(t["payload"]["hay_lbs"] == 5 for t in _upcoming(db, "horse-1"))


def test_a_horse_without_an_amount_of_its_own_on_a_set_meal_keeps_none(monkeypatch):
    """Only the old amount changes: a horse whose template has no amount is not given one by a change."""
    _no_audit(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1", "horse-2")
    _template(db, "horse-2")["payload_defaults"]["hay_lbs"] = None

    assert _change(client, hay_lbs=5).status_code == 200
    assert _template(db, "horse-2")["payload_defaults"]["hay_lbs"] is None


def test_a_feeding_a_person_gave_another_amount_keeps_it(monkeypatch):
    _no_audit(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1")
    upcoming = _upcoming(db, "horse-1")
    upcoming[0]["payload"]["hay_lbs"] = 9                     # a person's own amount on this feeding
    upcoming[1]["payload"]["supplements"] = "electrolytes"   # and another change to the next one

    assert _change(client, hay_lbs=5).status_code == 200

    after = {t["id"]: t["payload"] for t in _tasks(db, "horse-1")}
    assert after[upcoming[0]["id"]]["hay_lbs"] == 9
    assert (after[upcoming[1]["id"]]["hay_lbs"], after[upcoming[1]["id"]]["supplements"]) == (5, "electrolytes")
    assert all(after[t["id"]]["hay_lbs"] == 5 for t in upcoming[2:])


def test_a_blank_a_zero_or_less_is_refused_with_e5_and_nothing_changes(monkeypatch):
    _no_audit(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1")
    db.feed_templates.rows[0].update({"grain_type": "Sweet feed", "grain_lbs": 2})
    before = copy.deepcopy((db.feed_templates.rows, db.task_templates.rows, db.tasks.rows))

    for body, words in (({"hay_lbs": None}, E5_HAY), ({"hay_lbs": 0}, E5_HAY), ({"hay_lbs": -1}, E5_HAY),
                        ({"grain_lbs": None}, E5_GRAIN), ({"hay_lbs": 5, "grain_lbs": 0}, E5_GRAIN)):
        response = _change(client, **body)
        assert response.status_code == 422 and _message(response) == words, body
    assert (db.feed_templates.rows, db.task_templates.rows, db.tasks.rows) == before


def test_a_body_with_no_amount_or_another_field_is_refused(monkeypatch):
    _no_audit(monkeypatch)
    db, client = _fifty(monkeypatch)
    assert _change(client).status_code == 422
    assert _change(client, hay_type="Alfalfa").status_code == 422
    assert _meal(db)["hay_lbs"] == 50 and _meal(db)["hay_type"] == "Timothy"


def test_an_amount_that_is_not_set_is_not_changed_here(monkeypatch):
    _no_audit(monkeypatch)
    db = _db(hay_lbs=None)
    client = _client(MANAGER, db)
    response = _change(client, hay_lbs=5)
    assert response.status_code == 422 and _message(response) == NOT_HERE   # Add Amount fills a missing amount
    assert _change(client, grain_lbs=5).status_code == 422                  # and this meal names no grain
    assert _meal(db)["hay_lbs"] is None and CHANGE not in _meal(db)


def test_a_meal_a_care_instruction_manages_is_refused_with_its_words_and_nothing_changes(monkeypatch):
    _no_audit(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1")
    db.task_templates.rows.append({"id": "care-tpl", "tenant_id": "default", "barn_id": BARN, "category": "feed",
                                   "feed_template_id": "meal-am", "feed_horse_id": "horse-2", "active": True,
                                   "care_instruction_binding_id": "binding-1", "payload_defaults": {}})
    before = copy.deepcopy((db.task_templates.rows, db.tasks.rows))

    response = _change(client, hay_lbs=5)

    assert response.status_code == 409 and _message(response) == A11
    assert _meal(db)["hay_lbs"] == 50 and CHANGE not in _meal(db)
    assert (db.task_templates.rows, db.tasks.rows) == before


def test_a_meal_an_add_amount_save_left_part_way_is_refused_until_it_is_finished_there(monkeypatch):
    """Card Q56 decision 5: a half-saved meal is finished from the Add Amount form, not changed."""
    _no_audit(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1")
    db.feed_templates.rows[0].update({"grain_type": "Sweet feed", "grain_lbs": None, MARK: {"grain_lbs": 3}})

    response = _change(client, hay_lbs=5)

    assert response.status_code == 409 and _message(response) == STALE
    assert _meal(db)["hay_lbs"] == 50 and CHANGE not in _meal(db)
    assert _template(db, "horse-1")["payload_defaults"]["hay_lbs"] == 50


def test_the_amount_as_it_is_changes_nothing_and_records_nothing(monkeypatch):
    rows = _recorded(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1")
    before = copy.deepcopy((db.task_templates.rows, db.tasks.rows))

    response = _change(client, hay_lbs=50)

    assert response.status_code == 200
    assert rows == [] and HISTORY not in _meal(db) and CHANGE not in _meal(db)
    assert (db.task_templates.rows, db.tasks.rows) == before


def test_only_barn_setup_roles_change_an_amount(monkeypatch):
    _no_audit(monkeypatch)
    db = _db(hay_lbs=50)
    for user in (GROOM, TRAINER):
        assert _change(_client(user, db), hay_lbs=5).status_code == 403
    assert _meal(db)["hay_lbs"] == 50


def test_a_change_that_stops_part_way_is_finished_by_saving_again_with_any_amount(monkeypatch):
    """The typo again: 500 reached horse-1 only. The meal still reads 50, so saving 5 gives both horses 5."""
    rows = _recorded(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1", "horse-2")
    undo = _second_horse_stops(monkeypatch, db)

    first = _change(client, hay_lbs=500)

    assert first.status_code == 409 and _message(first) == STALE
    assert _meal(db)["hay_lbs"] == 50
    assert _meal(db).get(CHANGE) == {"hay_lbs": {"from": 50, "to": 500, "replaces": [50]}}
    assert [_template(db, h)["payload_defaults"]["hay_lbs"] for h in ("horse-1", "horse-2")] == [500, 50]
    assert HISTORY not in _meal(db)   # the history has only changes that finished
    undo()

    again = _change(client, hay_lbs=5)

    assert again.status_code == 200, again.text
    assert [_template(db, h)["payload_defaults"]["hay_lbs"] for h in ("horse-1", "horse-2")] == [5, 5]
    for horse_id in ("horse-1", "horse-2"):
        assert all(t["payload"]["hay_lbs"] == 5 for t in _upcoming(db, horse_id))
    assert _meal(db)["hay_lbs"] == 5 and CHANGE not in _meal(db)
    assert [(h["from"], h["to"]) for h in _meal(db).get(HISTORY, [])] == [(50, 5)]
    assert [(r["outcome"], r["metadata"].get("finished"), r["metadata"].get("changed")) for r in rows] == [
        ("failed", False, {"hay_lbs": {"from": 50, "to": 500}}), ("success", True, {"hay_lbs": {"from": 50, "to": 5}})]


def test_a_change_that_stopped_part_way_can_be_saved_back_to_the_amount_shown(monkeypatch):
    _no_audit(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1", "horse-2")
    undo = _second_horse_stops(monkeypatch, db)
    assert _change(client, hay_lbs=500).status_code == 409
    undo()

    assert _change(client, hay_lbs=50).status_code == 200
    assert [_template(db, h)["payload_defaults"]["hay_lbs"] for h in ("horse-1", "horse-2")] == [50, 50]
    assert all(t["payload"]["hay_lbs"] == 50 for t in _upcoming(db, "horse-1"))
    assert _meal(db)["hay_lbs"] == 50 and CHANGE not in _meal(db)


def test_a_horse_switched_on_while_a_change_is_saving_takes_the_new_amount(monkeypatch):
    _no_audit(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1")
    db.feed_templates.rows[0][CHANGE] = {"hay_lbs": {"from": 50, "to": 5, "replaces": [50]}}
    _seed_horse_3(db)

    _on(client, "horse-3")

    assert _template(db, "horse-3")["payload_defaults"]["hay_lbs"] == 5
    assert all(t["payload"]["hay_lbs"] == 5 for t in _upcoming(db, "horse-3"))


def test_a_horse_switched_on_from_the_meal_as_it_was_before_a_change_finished_takes_the_new_amount(monkeypatch):
    """The switch read the meal at 50; the change finished before the switch wrote the horse's template."""
    _no_audit(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1")
    read = copy.deepcopy(_meal(db))
    _seed_horse_3(db)
    _on(client, "horse-3")
    _template(db, "horse-3")["payload_defaults"]["hay_lbs"] = 50   # as the switch wrote it, from the meal it read
    for task in _upcoming(db, "horse-3"):
        task["payload"]["hay_lbs"] = 50
    assert _change(client, hay_lbs=5).status_code == 200
    _template(db, "horse-3")["payload_defaults"]["hay_lbs"] = 50   # the switch's write landed after the change
    for task in _upcoming(db, "horse-3"):
        task["payload"]["hay_lbs"] = 50

    asyncio.run(fs._take_amount_added_meanwhile(db, barn_id=BARN, feed_template=read,
                                                task_template_id=_template(db, "horse-3")["id"]))

    assert _template(db, "horse-3")["payload_defaults"]["hay_lbs"] == 5
    assert all(t["payload"]["hay_lbs"] == 5 for t in _upcoming(db, "horse-3"))


def test_a_form_opened_before_another_change_is_refused_and_the_newer_amount_stays(monkeypatch):
    """Review finding 1: a change carries the amounts its form showed. A form opened at 50 before another manager
    changed the meal to 5 is refused with the conflict's words, whether it saves another amount or the meal's own, and
    5 stays on the meal and its horse, with one history entry and one audit row."""
    rows = _recorded(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1")
    assert _change(client, hay_lbs=5).status_code == 200
    for typed in (6, 5):
        response = _change(client, shown={"hay_lbs": 50}, hay_lbs=typed)
        assert response.status_code == 409 and _message(response) == STALE, typed
    assert _meal(db)["hay_lbs"] == 5 and _template(db, "horse-1")["payload_defaults"]["hay_lbs"] == 5
    assert [(h["from"], h["to"]) for h in _meal(db).get(HISTORY, [])] == [(50, 5)]
    assert CHANGE not in _meal(db) and len(rows) == 1


def test_a_change_without_the_amount_its_form_showed_is_refused_and_nothing_changes(monkeypatch):
    _no_audit(monkeypatch)
    db, client = _fifty(monkeypatch, "horse-1")
    before = copy.deepcopy((db.feed_templates.rows, db.task_templates.rows, db.tasks.rows))
    url = "/api/feed-templates/meal-am/amount-change"
    for body, status in (({"hay_lbs": 5}, 422), ({"hay_lbs": 5, "shown": {}}, 409),
                         ({"hay_lbs": 5, "shown": {"grain_lbs": 50}}, 409)):
        assert client.put(url, json=body).status_code == status, body
    assert (db.feed_templates.rows, db.task_templates.rows, db.tasks.rows) == before
