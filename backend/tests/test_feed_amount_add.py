"""FF-05-R002-A2 (words approved 27 Dec 2026, card Q29 A8 to A11): Add Amount on a meal saved without one.

A barn manager fills in a missing hay or grain amount on a saved setup meal. The amount reaches every horse's feed
template of the meal that names the same feed, and each feeding not yet due (its window not yet open) that has no
amount takes it where it is,
so it shows from the next feeding (A10) and anything else in a feeding is kept. A set amount is never changed here,
and a meal a care instruction manages is refused before anything is written (A11).
"""
from __future__ import annotations

import copy
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import care_recurrence  # noqa: E402
from core import feed_schedule as fs  # noqa: E402
from core.helpers import iso, now_utc  # noqa: E402
from task_engine import TaskEngine, parse_iso  # noqa: E402
from routes.horse_feed import build_router as build_feed_router  # noqa: E402
from routes.onboarding import build_router as build_onboarding_router  # noqa: E402
from tests.test_community_help import BARN, GROOM, MANAGER, TRAINER, _DB  # noqa: E402

A3_HAY = "Hay (lbs) must be more than 0. Leave it blank if you don't know the amount yet."
A11 = "A care instruction manages this meal for at least one horse, so its amount is changed there."
STALE = "The setup source changed while saving."
MARK = "amount_fill_pending"
REPLACES = "amount_fill_replaces"


def _db(**meal) -> _DB:
    db = _DB()
    db.seed("horses", [{"id": "horse-1", "barn_id": BARN, "name": "Comet"},
                       {"id": "horse-2", "barn_id": BARN, "name": "Dancer"}])
    db.seed("feed_templates", [{"id": "meal-am", "barn_id": BARN, "meal": "morning", "hay_type": "Timothy",
                                "hay_lbs": None, "grain_type": None, "grain_lbs": None, "supplements": None,
                                "med_timing": None, "instructions": None, "created_at": "2026-12-27T00:00:00Z",
                                **meal}])
    db.seed("task_templates", [])
    db.seed("tasks", [])
    db.seed("barns", [{"id": BARN, "timezone": "America/New_York"}])
    _sets_by_path(db.tasks)
    return db


def _sets_by_path(coll):
    """As Mongo does, a $set key with a dot sets that field inside the document. The shared fake sets the key as
    written, which would hide a fill that overwrote the rest of a feeding."""
    apply = coll._apply

    def run(row, update):
        dotted = {k: v for k, v in (update.get("$set") or {}).items() if "." in k}
        apply(row, {**update, "$set": {k: v for k, v in (update.get("$set") or {}).items() if k not in dotted}})
        for key, value in dotted.items():
            *path, last = key.split(".")
            cur = row
            for part in path:
                cur = cur.setdefault(part, {})
            cur[last] = copy.deepcopy(value)
    coll._apply = run


def _client(user, db) -> TestClient:
    async def get_current_user():
        return dict(user)

    def require_setup_role(who):
        if who.get("role") not in {"admin", "barn_manager", "barn_owner"}:
            raise HTTPException(403, "Setup role required")

    async def list_collection(name, filt, sort_field=None):
        return await getattr(db, name).find(filt).to_list(1000)

    app = FastAPI()
    app.include_router(build_feed_router(db=db, get_current_user=get_current_user), prefix="/api")
    app.include_router(build_onboarding_router(
        db=db, get_current_user=get_current_user, require_setup_role=require_setup_role,
        roles=["admin", "barn_manager", "barn_owner", "trainer", "groom"],
        list_collection=list_collection, clean=lambda d: {k: v for k, v in d.items() if k != "_id"},
        new_id=lambda: "unused"), prefix="/api")
    return TestClient(app)


def _no_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)


def _meal(db):
    return db.feed_templates.rows[0]


def _template(db, horse_id):
    return next(t for t in db.task_templates.rows if t["feed_horse_id"] == horse_id)


def _tasks(db, horse_id):
    return [t for t in db.tasks.rows if t.get("template_id") == _template(db, horse_id)["id"]]


def _on(client, horse_id):
    assert client.put(f"/api/horses/{horse_id}/feed/meal-am", json={"on": True}).status_code == 200


def _add(client, **amounts):
    return client.put("/api/feed-templates/meal-am/amounts", json=amounts)


def _message(response):
    detail = response.json()["detail"]
    return detail["message"] if isinstance(detail, dict) else detail


def test_the_amount_reaches_the_meal_every_horse_template_and_the_feedings_not_yet_due(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _on(client, "horse-2")
    assert client.put("/api/horses/horse-2/feed/meal-am", json={"on": False}).status_code == 200
    assert _template(db, "horse-1")["description"] == "Timothy, amount not set"
    past = {**copy.deepcopy(_tasks(db, "horse-1")[0]), "id": "fed-earlier", "scheduled_at": "2026-12-01T12:00:00+00:00",
            "window_start": "2026-12-01T10:00:00+00:00", "window_end": "2026-12-01T14:00:00+00:00"}
    db.tasks.rows.append(past)   # a feeding whose time has passed keeps what it was made with

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert response.json()["task_templates_updated"] == 2
    assert _meal(db)["hay_lbs"] == 5
    for horse_id in ("horse-1", "horse-2"):   # the switched-off horse too: switching it on again uses the amount
        assert _template(db, horse_id)["payload_defaults"]["hay_lbs"] == 5
        assert _template(db, horse_id)["description"] == "5 lb Timothy"
    now = iso(now_utc())
    upcoming = [t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)]
    assert upcoming and all(t["payload"]["hay_lbs"] == 5 for t in upcoming)
    earlier = [t for t in db.tasks.rows if t["id"] == "fed-earlier"]
    assert len(earlier) == 1 and earlier[0]["payload"]["hay_lbs"] is None
    assert [t for t in db.tasks.rows if t.get("template_id") == _template(db, "horse-2")["id"]
            and t["scheduled_at"] > now] == []   # a switched-off horse gets no feedings from this
    assert client.get("/api/horses/horse-1/feed").json()["meals"][0]["ration"] == "5 lb Timothy"


def test_a_meal_a_care_instruction_manages_is_refused_with_its_words_and_nothing_changes(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    db.task_templates.rows.append({"id": "care-tpl", "tenant_id": "default", "barn_id": BARN, "category": "feed",
                                   "feed_template_id": "meal-am", "feed_horse_id": "horse-2", "active": True,
                                   "care_instruction_binding_id": "binding-1", "payload_defaults": {}})
    before = [dict(t) for t in db.task_templates.rows]

    response = _add(client, hay_lbs=5)

    assert response.status_code == 409 and _message(response) == A11
    assert _meal(db)["hay_lbs"] is None and db.task_templates.rows == before


def test_a_set_amount_is_never_changed_here(monkeypatch):
    _no_audit(monkeypatch)
    db = _db(hay_lbs=4)
    response = _add(_client(MANAGER, db), hay_lbs=5)
    assert response.status_code == 409 and _message(response) == STALE
    assert _meal(db)["hay_lbs"] == 4


def test_an_amount_for_a_feed_the_meal_does_not_name_is_refused(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    response = _add(_client(MANAGER, db), grain_lbs=2)
    assert response.status_code == 422 and _message(response) == "This editor cannot change those fields."
    assert _meal(db)["grain_lbs"] is None


def test_an_amount_of_0_or_less_or_none_at_all_is_refused(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    for value in (0, -3):
        response = _add(client, hay_lbs=value)
        assert response.status_code == 422 and _message(response) == A3_HAY
    nothing = _add(client)
    assert nothing.status_code == 422 and _message(nothing) == "Review the required setup fields."
    assert _add(client, hay_lbs=5, meal="evening").status_code == 422   # only the amounts can be sent
    assert _meal(db)["hay_lbs"] is None and _meal(db)["meal"] == "morning"


def test_a_meal_stored_before_27_dec_with_its_amount_as_0_takes_one(monkeypatch):
    _no_audit(monkeypatch)
    db = _db(hay_lbs=0)
    response = _add(_client(MANAGER, db), hay_lbs=5)
    assert response.status_code == 200, response.text
    assert _meal(db)["hay_lbs"] == 5


def test_saving_the_same_amount_again_finishes_a_save_that_stopped_and_then_changes_nothing(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _meal(db)[MARK] = {"hay_lbs": 5}   # the meal was marked, then the save stopped before the horse's template

    finished = _add(client, hay_lbs=5)

    assert finished.status_code == 200, finished.text
    assert finished.json()["task_templates_updated"] == 1
    assert _meal(db)["hay_lbs"] == 5 and MARK not in _meal(db)
    assert _template(db, "horse-1")["payload_defaults"]["hay_lbs"] == 5
    now = iso(now_utc())
    ids = sorted(t["id"] for t in _tasks(db, "horse-1") if _not_yet_due(t, now))
    assert ids and all(t["payload"]["hay_lbs"] == 5 for t in _tasks(db, "horse-1") if _not_yet_due(t, now))

    again = _add(client, hay_lbs=5)

    assert again.status_code == 200, again.text
    assert (again.json()["task_templates_updated"], again.json()["feedings_filled"]) == (0, 0)
    assert sorted(t["id"] for t in _tasks(db, "horse-1") if _not_yet_due(t, now)) == ids


def test_feedings_left_from_a_save_that_stopped_after_the_template_take_the_amount(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _meal(db)[MARK] = {"hay_lbs": 5}   # the template was written, then the save stopped before the feedings
    _template(db, "horse-1")["payload_defaults"]["hay_lbs"] = 5
    now = iso(now_utc())
    upcoming = sorted((t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)), key=lambda t: t["scheduled_at"])
    upcoming[1]["payload"]["hay_lbs"] = 8   # then a person set an amount on one feeding
    ids = sorted(t["id"] for t in upcoming)

    finished = _add(client, hay_lbs=5)

    assert finished.status_code == 200, finished.text
    kept = {t["id"]: t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)}
    assert sorted(kept) == ids   # filled where they are, not re-made
    assert [kept[t["id"]]["payload"]["hay_lbs"] for t in upcoming] == [5, 8] + [5] * (len(upcoming) - 2)


def test_a_horse_template_with_its_own_amount_or_a_written_description_keeps_them(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _on(client, "horse-2")
    _template(db, "horse-1")["payload_defaults"]["hay_lbs"] = 7          # set for this horse on its own
    _template(db, "horse-1")["description"] = "7 lb Timothy"
    _template(db, "horse-2")["description"] = "Feed in the round pen"   # written by a person

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert response.json()["task_templates_updated"] == 1
    assert _template(db, "horse-1")["payload_defaults"]["hay_lbs"] == 7
    assert _template(db, "horse-1")["description"] == "7 lb Timothy"
    assert _template(db, "horse-2")["payload_defaults"]["hay_lbs"] == 5
    assert _template(db, "horse-2")["description"] == "Feed in the round pen"


def test_a_template_made_before_27_dec_has_its_own_ration_text_rewritten(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _template(db, "horse-1")["description"] = "Timothy"   # the text a missing amount gave before FF-05-R002-A

    assert _add(client, hay_lbs=5).status_code == 200
    assert _template(db, "horse-1")["description"] == "5 lb Timothy"


def test_only_barn_management_adds_an_amount(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    for user in (TRAINER, GROOM):
        assert _add(_client(user, db), hay_lbs=5).status_code == 403
    assert _meal(db)["hay_lbs"] is None
    other_barn = {**MANAGER, "id": "manager-9", "barn_id": "barn-9"}
    assert _add(_client(other_barn, db), hay_lbs=5).status_code == 404


def test_an_amount_set_while_this_save_was_reading_is_not_overwritten(monkeypatch):
    _no_audit(monkeypatch)
    db = _db(hay_lbs=4)   # set by someone else after this save read the meal as having none
    stored = db.feed_templates
    read = stored.find_one

    async def read_before_it_was_set(query, projection=None, **options):
        row = await read(query, projection, **options)
        return {**row, "hay_lbs": None} if row else row
    monkeypatch.setattr(stored, "find_one", read_before_it_was_set)

    response = _add(_client(MANAGER, db), hay_lbs=5)

    assert response.status_code == 409 and _message(response) == STALE
    assert stored.rows[0]["hay_lbs"] == 4


def test_a_horse_is_not_given_an_amount_the_meal_took_from_someone_else_while_this_save_was_reading(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    stored = db.feed_templates
    stored.rows[0]["hay_lbs"] = 4   # set by someone else after this save read the meal as having none
    read = stored.find_one

    async def read_before_it_was_set(query, projection=None, **options):
        row = await read(query, projection, **options)
        return {**row, "hay_lbs": None} if row else row
    monkeypatch.setattr(stored, "find_one", read_before_it_was_set)

    response = _add(client, hay_lbs=5)

    assert response.status_code == 409 and _message(response) == STALE
    assert stored.rows[0]["hay_lbs"] == 4 and stored.rows[0].get(MARK) is None
    assert _template(db, "horse-1")["payload_defaults"]["hay_lbs"] is None


def test_a_horse_template_changed_while_this_save_was_reading_it_is_read_again_and_keeps_its_amount(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    templates = db.task_templates
    find = templates.find

    def read_before_it_was_set(query=None, projection=None):
        cursor = find(query, projection)
        cursor.rows = [{**r, "payload_defaults": {**r["payload_defaults"], "hay_lbs": None}} for r in cursor.rows]
        return cursor
    _template(db, "horse-1")["payload_defaults"]["hay_lbs"] = 7   # set for this horse after this save read it
    monkeypatch.setattr(templates, "find", read_before_it_was_set)

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert templates.rows[0]["payload_defaults"]["hay_lbs"] == 7   # its own amount, read again, is kept
    assert _meal(db)["hay_lbs"] == 5 and MARK not in _meal(db)


def _recorded(monkeypatch):
    rows = []

    async def record(**kwargs):
        if kwargs.get("action") == "feed_template.amount_added":
            rows.append(kwargs)
    monkeypatch.setattr("core.audit.record", record)
    return rows


def test_a_save_that_stops_part_way_leaves_the_meal_not_set_and_marked_and_saving_again_finishes_it(monkeypatch):
    rows = _recorded(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    templates = db.task_templates
    write = templates.update_one

    async def stopped(query, update, **options):   # the horse's template changed meanwhile
        return type("R", (), {"matched_count": 0, "modified_count": 0})()
    monkeypatch.setattr(templates, "update_one", stopped)

    first = _add(client, hay_lbs=5)

    assert first.status_code == 409 and _message(first) == STALE
    assert _meal(db)["hay_lbs"] is None and _meal(db).get(MARK) == {"hay_lbs": 5}   # still "amount not set"
    listed = client.get("/api/feed-templates").json()[0]
    assert listed["hay_lbs"] is None and listed.get(MARK) == {"hay_lbs": 5}        # so the screen offers it again
    assert [(r["outcome"], r["metadata"]["finished"], r["metadata"]["claimed"], r["metadata"]["amounts"])
            for r in rows] == [("failed", False, True, {"hay_lbs": 5})]

    monkeypatch.setattr(templates, "update_one", write)
    again = _add(client, hay_lbs=5)

    assert again.status_code == 200, again.text
    assert _meal(db)["hay_lbs"] == 5 and MARK not in _meal(db)
    assert _template(db, "horse-1")["payload_defaults"]["hay_lbs"] == 5
    assert [(r["outcome"], r["metadata"]["finished"]) for r in rows[1:]] == [("success", True)]

    nothing = _add(client, hay_lbs=5)

    assert nothing.status_code == 200 and len(rows) == 2   # a save that finds nothing left to do writes no row


def _second_horse_stops(monkeypatch, db):
    """Each save that writes horse-2's template stops there, as when it changed meanwhile. `undo()` lets them
    through."""
    templates = db.task_templates
    write = templates.update_one

    async def stopped(query, update, **options):
        if query.get("id") == _template(db, "horse-2")["id"]:
            return type("R", (), {"matched_count": 0, "modified_count": 0})()
        return await write(query, update, **options)
    monkeypatch.setattr(templates, "update_one", stopped)
    return lambda: monkeypatch.setattr(templates, "update_one", write)


def test_another_amount_finishes_a_save_that_stopped_part_way_on_every_horse(monkeypatch):
    """G-174, card Q56 decision 4 (E6): the save of a typo, 50 for 5, stopped after one horse. Saving 5 finishes it:
    the horse given 50 takes 5, as does the one still without an amount, and the meal takes 5."""
    rows = _recorded(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _on(client, "horse-2")
    undo = _second_horse_stops(monkeypatch, db)
    assert _add(client, hay_lbs=50).status_code == 409
    assert _template(db, "horse-1")["payload_defaults"]["hay_lbs"] == 50
    assert _template(db, "horse-2")["payload_defaults"]["hay_lbs"] is None
    assert _meal(db)["hay_lbs"] is None and _meal(db)[MARK] == {"hay_lbs": 50}
    undo()

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert _meal(db)["hay_lbs"] == 5 and MARK not in _meal(db) and REPLACES not in _meal(db)
    now = iso(now_utc())
    for horse_id in ("horse-1", "horse-2"):
        assert _template(db, horse_id)["payload_defaults"]["hay_lbs"] == 5
        assert _template(db, horse_id)["description"] == "5 lb Timothy"
        upcoming = [t for t in _tasks(db, horse_id) if _not_yet_due(t, now)]
        assert upcoming and all(t["payload"]["hay_lbs"] == 5 for t in upcoming)
    assert [(r["outcome"], r["metadata"].get("replaced")) for r in rows] == [
        ("failed", None), ("success", {"hay_lbs": [50]})]


def test_a_chain_of_stopped_saves_is_finished_by_the_last_amount_saved(monkeypatch):
    """Card Q56 decision 4: 50 stopped after one horse, then 7 stopped before any; saving 5 gives every horse 5."""
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _on(client, "horse-2")
    undo = _second_horse_stops(monkeypatch, db)
    assert _add(client, hay_lbs=50).status_code == 409
    undo()
    templates = db.task_templates
    write = templates.update_one

    async def none_written(query, update, **options):
        return type("R", (), {"matched_count": 0, "modified_count": 0})()
    monkeypatch.setattr(templates, "update_one", none_written)
    assert _add(client, hay_lbs=7).status_code == 409
    assert _meal(db)[MARK] == {"hay_lbs": 7} and _meal(db)[REPLACES] == {"hay_lbs": [50]}
    monkeypatch.setattr(templates, "update_one", write)

    assert _add(client, hay_lbs=5).status_code == 200
    assert [_template(db, h)["payload_defaults"]["hay_lbs"] for h in ("horse-1", "horse-2")] == [5, 5]
    assert _meal(db)["hay_lbs"] == 5 and MARK not in _meal(db) and REPLACES not in _meal(db)


def test_a_horse_with_its_own_amount_keeps_it_when_a_stopped_save_is_finished_with_another(monkeypatch):
    _no_audit(monkeypatch)
    db = _db(**{MARK: {"hay_lbs": 50}})
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _on(client, "horse-2")
    _template(db, "horse-2")["payload_defaults"]["hay_lbs"] = 7   # this horse's own amount
    assert _template(db, "horse-1")["payload_defaults"]["hay_lbs"] == 50   # switched on, it took the amount carried

    assert _add(client, hay_lbs=5).status_code == 200
    assert [_template(db, h)["payload_defaults"]["hay_lbs"] for h in ("horse-1", "horse-2")] == [5, 7]


def test_a_feeding_a_person_changed_is_not_re_made_when_its_horse_keeps_its_own_amount(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _template(db, "horse-1")["payload_defaults"]["hay_lbs"] = 7   # this horse's own amount
    now = iso(now_utc())
    upcoming = sorted((t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)), key=lambda t: t["scheduled_at"])
    for task in upcoming:
        task["payload"]["hay_lbs"] = 7
    upcoming[0]["payload"]["hay_lbs"] = 8   # changed on that feeding by a person
    ids = sorted(t["id"] for t in upcoming)

    assert _add(client, hay_lbs=5).status_code == 200

    kept = {t["id"]: t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)}
    assert sorted(kept) == ids and kept[upcoming[0]["id"]]["payload"]["hay_lbs"] == 8


def test_a_horse_taken_off_the_feed_on_its_own_template_is_not_given_its_amount(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _on(client, "horse-2")
    _template(db, "horse-2")["payload_defaults"].update({"hay_type": None, "hay_lbs": None})

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert response.json()["task_templates_updated"] == 1
    assert _template(db, "horse-2")["payload_defaults"]["hay_lbs"] is None
    assert _template(db, "horse-1")["payload_defaults"]["hay_lbs"] == 5


def test_a_feeding_moved_on_its_own_takes_the_amount_where_it_is(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    now = iso(now_utc())
    moved = sorted((t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)), key=lambda t: t["scheduled_at"])[0]
    _move(moved, "2099-01-01T15:30:00+00:00")
    count = len(_tasks(db, "horse-1"))

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    kept = [t for t in db.tasks.rows if t["id"] == moved["id"]]
    assert len(kept) == 1 and kept[0]["payload"]["hay_lbs"] == 5
    assert (kept[0]["scheduled_at"], kept[0]["occurrence_exception"]) == ("2099-01-01T15:30:00+00:00", True)
    assert len(_tasks(db, "horse-1")) == count   # nothing made at the time it was moved from


def test_a_horse_template_whose_description_changed_while_this_save_was_reading_keeps_it_and_takes_the_amount(
        monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    templates = db.task_templates
    find = templates.find

    def read_before_it_was_written(query=None, projection=None):
        cursor = find(query, projection)
        cursor.rows = [{**r, "description": "Timothy, amount not set"} for r in cursor.rows]
        return cursor
    _template(db, "horse-1")["description"] = "Feed in the round pen"   # written by a person after the read
    monkeypatch.setattr(templates, "find", read_before_it_was_written)

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert templates.rows[0]["description"] == "Feed in the round pen"   # a person's words, read again, are kept
    assert templates.rows[0]["payload_defaults"]["hay_lbs"] == 5


def test_a_horse_template_a_care_instruction_took_while_this_save_was_reading_is_left_as_it_is(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    templates = db.task_templates
    find = templates.find

    def read_before_it_was_taken(query=None, projection=None):
        cursor = find(query, projection)
        cursor.rows = [{k: v for k, v in r.items() if k != "care_instruction_binding_id"} for r in cursor.rows]
        return cursor
    _template(db, "horse-1")["care_instruction_binding_id"] = "binding-1"   # bound after this save read it
    _template(db, "horse-1")["active"] = False   # so the hold at the start, which reads active ones, lets it by
    monkeypatch.setattr(templates, "find", read_before_it_was_taken)

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert templates.rows[0]["payload_defaults"]["hay_lbs"] is None   # read again, it is the care instruction's
    assert templates.rows[0]["care_instruction_binding_id"] == "binding-1"


def test_a_horse_template_that_changes_on_every_try_is_refused_as_changed_after_three(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    templates = db.task_templates
    write = templates.update_one
    tries = []

    async def changed_each_time(query, update, **options):
        if "payload_defaults" in query:   # the save's write, made only while the template is still as read
            tries.append(query["id"])
            return SimpleNamespace(matched_count=0, modified_count=0)
        return await write(query, update, **options)
    monkeypatch.setattr(templates, "update_one", changed_each_time)

    response = _add(client, hay_lbs=5)

    assert response.status_code == 409 and _message(response) == STALE
    assert len(tries) == 3
    assert _template(db, "horse-1")["payload_defaults"]["hay_lbs"] is None and _meal(db)["hay_lbs"] is None


def test_a_switched_off_template_a_care_instruction_manages_is_left_as_it_is(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    care = {"id": "care-tpl", "tenant_id": "default", "barn_id": BARN, "category": "feed",
            "feed_template_id": "meal-am", "feed_horse_id": "horse-2", "active": False,
            "care_instruction_binding_id": "binding-1", "payload_defaults": {"hay_type": "Timothy", "hay_lbs": None},
            "description": "Timothy, amount not set"}
    db.task_templates.rows.append(dict(care))

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert next(t for t in db.task_templates.rows if t["id"] == "care-tpl") == care
    assert _template(db, "horse-1")["payload_defaults"]["hay_lbs"] == 5


def test_each_horse_template_it_fills_is_a_new_revision_when_revisions_are_kept(monkeypatch):
    _no_audit(monkeypatch)
    from core import care_recurrence
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _template(db, "horse-1")["revision"] = 3
    monkeypatch.setattr(care_recurrence, "enabled", lambda: True)

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert _template(db, "horse-1")["revision"] == 4


def test_a_save_that_read_the_meal_before_another_save_marked_it_changes_nothing(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    stored = db.feed_templates
    stored.rows[0][MARK] = {"hay_lbs": 5}   # marked by another save after this one read the meal
    read = stored.find_one

    async def read_before_it_was_marked(query, projection=None, **options):
        row = await read(query, projection, **options)
        return {k: v for k, v in row.items() if k != MARK} if row else row
    monkeypatch.setattr(stored, "find_one", read_before_it_was_marked)

    response = _add(client, hay_lbs=6)

    assert response.status_code == 409 and _message(response) == STALE
    assert stored.rows[0].get(MARK) == {"hay_lbs": 5} and stored.rows[0]["hay_lbs"] is None
    assert _template(db, "horse-1")["payload_defaults"]["hay_lbs"] is None


def test_a_meal_whose_mark_changed_before_its_last_write_is_not_reported_as_saved(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    stored = db.feed_templates
    write = stored.update_one
    calls = []

    async def changed_before_the_last(query, update, **options):
        calls.append(update)
        if len(calls) == 2:   # another save changed the mark between this save's first and last write
            return type("R", (), {"matched_count": 0, "modified_count": 0})()
        return await write(query, update, **options)
    monkeypatch.setattr(stored, "update_one", changed_before_the_last)

    response = _add(client, hay_lbs=5)

    assert response.status_code == 409 and _message(response) == STALE
    assert len(calls) == 2 and stored.rows[0]["hay_lbs"] is None


def _just_before_the_fill(monkeypatch, db, change):
    """`change` reaches the feedings after this save has written the horse's template and before its fill does."""
    tasks = db.tasks
    write = tasks.update_many
    done = []

    async def changed_first(query, update, **options):
        if not done:
            done.append(True)
            change()
        return await write(query, update, **options)
    monkeypatch.setattr(tasks, "update_many", changed_first)


def test_a_feeding_changed_while_this_save_runs_keeps_the_change_and_the_save_finishes(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    now = iso(now_utc())
    upcoming = sorted((t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)), key=lambda t: t["scheduled_at"])
    _move(upcoming[0], "2099-01-01T15:30:00+00:00")

    def meanwhile():
        upcoming[0]["payload"]["hay_lbs"] = 9                     # a person's own amount on the moved feeding
        upcoming[1]["payload"]["supplements"] = "electrolytes"   # and another change to the next one
    _just_before_the_fill(monkeypatch, db, meanwhile)

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    after = {t["id"]: t["payload"] for t in _tasks(db, "horse-1")}
    assert after[upcoming[0]["id"]]["hay_lbs"] == 9
    assert (after[upcoming[1]["id"]]["hay_lbs"], after[upcoming[1]["id"]]["supplements"]) == (5, "electrolytes")
    assert all(after[t["id"]]["hay_lbs"] == 5 for t in upcoming[2:])
    assert _meal(db)["hay_lbs"] == 5 and MARK not in _meal(db)


def _not_yet_due(task, now):
    """As Today reads a feeding: due once its window opens, or, with no window, at its time."""
    return (task.get("window_start") or task["scheduled_at"]) > now


def _move(task, when):
    """As PATCH /tasks moves one occurrence: it keeps the time the series gave it as its key, and its window moves."""
    task[care_recurrence.KEY_FIELD] = task.get(care_recurrence.KEY_FIELD) or task["scheduled_at"]
    at = parse_iso(when)
    task.update({care_recurrence.EXCEPTION_FIELD: True, "scheduled_at": when,
                 "window_start": iso(at - timedelta(minutes=int(task.get("window_minutes_before", 30) or 30))),
                 "window_end": iso(at + timedelta(minutes=int(task.get("window_minutes_after", 120) or 120)))})


def test_a_feeding_done_while_this_save_runs_is_not_changed_and_the_save_finishes(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    now = iso(now_utc())
    upcoming = sorted((t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)), key=lambda t: t["scheduled_at"])

    def meanwhile():
        upcoming[0]["status"] = "completed"
    _just_before_the_fill(monkeypatch, db, meanwhile)

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    after = {t["id"]: t for t in _tasks(db, "horse-1")}
    assert (after[upcoming[0]["id"]]["status"], after[upcoming[0]["id"]]["payload"]["hay_lbs"]) == ("completed", None)
    assert all(after[t["id"]]["payload"]["hay_lbs"] == 5 for t in upcoming[1:])


def test_a_feeding_a_person_changed_keeps_its_change(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    now = iso(now_utc())
    upcoming = sorted((t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)), key=lambda t: t["scheduled_at"])
    upcoming[0]["payload"]["hay_lbs"] = 8              # set on that feeding by a person
    upcoming[1]["payload"]["hay_type"] = "Alfalfa"     # given another hay on that feeding by a person
    upcoming[1]["assignee_user_id"] = "groom-1"        # and its person

    assert _add(client, hay_lbs=5).status_code == 200

    kept = {t["id"]: t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)}
    assert sorted(kept) == sorted(t["id"] for t in upcoming)
    assert kept[upcoming[0]["id"]]["payload"]["hay_lbs"] == 8
    assert (kept[upcoming[1]["id"]]["payload"]["hay_lbs"], kept[upcoming[1]["id"]]["assignee_user_id"]) == (
        None, "groom-1")
    assert all(kept[t["id"]]["payload"]["hay_lbs"] == 5 for t in upcoming[2:])


def test_a_horse_template_that_names_another_hay_is_not_given_this_meals_amount(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _on(client, "horse-2")
    _template(db, "horse-2")["payload_defaults"]["hay_type"] = "Alfalfa"   # changed on this horse's own template
    _template(db, "horse-2")["description"] = "Alfalfa, amount not set"
    now = iso(now_utc())
    for task in _tasks(db, "horse-2"):
        task["payload"]["hay_type"] = "Alfalfa"

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert response.json()["task_templates_updated"] == 1
    assert (_template(db, "horse-2")["payload_defaults"]["hay_lbs"], _template(db, "horse-2")["description"]) == (
        None, "Alfalfa, amount not set")
    assert all(t["payload"]["hay_lbs"] is None for t in _tasks(db, "horse-2") if _not_yet_due(t, now))
    assert _template(db, "horse-1")["payload_defaults"]["hay_lbs"] == 5


def _seed_horse_3(db):
    db.horses.rows.append({"id": "horse-3", "barn_id": BARN, "name": "Ember"})
    return db.horses.rows[-1]


def test_a_horse_switched_on_after_this_save_read_the_meals_horses_is_given_the_amount(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    horse = _seed_horse_3(db)
    fill = fs._fill_horse
    switched, started = [], []

    async def switched_on_meanwhile(db_, row, **kw):
        await fill(db_, row, **kw)
        if not started:   # its switch read the meal before this save marked it, so its template has no amount
            started.append(True)
            unmarked = {k: v for k, v in _meal(db).items() if k != MARK}
            switched.append(await fs.set_horse_meal(db_, TaskEngine(db_), user=MANAGER, barn_id=BARN, horse=horse,
                                                    feed_template=unmarked, on=True))
    monkeypatch.setattr(fs, "_fill_horse", switched_on_meanwhile)

    async def stopped(*a, **kw):   # its switch stops before it reads the meal again: only this save can give it
        return None
    monkeypatch.setattr(fs, "_take_amount_added_meanwhile", stopped)

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert switched and switched[0]["changed"] is True
    assert _template(db, "horse-3")["payload_defaults"]["hay_lbs"] == 5
    now = iso(now_utc())
    upcoming = [t for t in _tasks(db, "horse-3") if _not_yet_due(t, now)]
    assert upcoming and all(t["payload"]["hay_lbs"] == 5 for t in upcoming)


def test_a_horse_switched_on_while_this_save_finishes_takes_the_amount_it_carries(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    horse = _seed_horse_3(db)
    stored = db.feed_templates
    write = stored.update_one
    calls = []

    async def switched_on_before_the_last_write(query, update, **options):
        calls.append(update)
        if len(calls) == 2:   # after every horse of the meal was read; its switch read the meal before the mark
            unmarked = {k: v for k, v in stored.rows[0].items() if k != MARK}
            await fs.set_horse_meal(db, TaskEngine(db), user=MANAGER, barn_id=BARN, horse=horse,
                                    feed_template=unmarked, on=True)
        return await write(query, update, **options)
    monkeypatch.setattr(stored, "update_one", switched_on_before_the_last_write)

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert len(calls) == 2
    assert _template(db, "horse-3")["payload_defaults"]["hay_lbs"] == 5
    assert _template(db, "horse-3")["description"] == "5 lb Timothy"
    now = iso(now_utc())
    upcoming = [t for t in _tasks(db, "horse-3") if _not_yet_due(t, now)]
    assert upcoming and all(t["payload"]["hay_lbs"] == 5 for t in upcoming)


@pytest.mark.parametrize("meanwhile, kept", [
    ({"hay_lbs": 4}, {"hay_lbs": 4, MARK: {"hay_lbs": 5}}),                                  # someone set the amount
    ({MARK: {"hay_lbs": 5, "grain_lbs": 2}}, {"hay_lbs": None, MARK: {"hay_lbs": 5, "grain_lbs": 2}}),   # another save
], ids=["an-amount-set", "another-save-marked-grain"])
def test_the_meal_takes_the_amount_only_while_it_is_as_this_save_left_it(monkeypatch, meanwhile, kept):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    fill = fs._fill_horse

    async def changed_meanwhile(db_, row, **kw):
        await fill(db_, row, **kw)
        _meal(db).update(meanwhile)
    monkeypatch.setattr(fs, "_fill_horse", changed_meanwhile)

    response = _add(client, hay_lbs=5)

    assert response.status_code == 409 and _message(response) == STALE
    assert {k: _meal(db).get(k) for k in kept} == kept


async def _save_hay_5(db):
    return await fs.add_meal_amounts(db, barn_id=BARN, feed_template_id="meal-am", amounts={"hay_lbs": 5})


def test_a_horse_switched_on_by_a_switch_that_read_the_meal_before_a_whole_save_takes_the_amount(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _seed_horse_3(db)
    real = fs.meal_dtstart
    saved = []

    async def whole_save_meanwhile(*args, **kwargs):   # after the switch read the meal, before it writes the template
        if not saved:
            saved.append("started")
            await _save_hay_5(db)
        return await real(*args, **kwargs)
    monkeypatch.setattr(fs, "meal_dtstart", whole_save_meanwhile)

    _on(client, "horse-3")

    assert saved and _meal(db)["hay_lbs"] == 5 and MARK not in _meal(db)
    assert _template(db, "horse-3")["payload_defaults"]["hay_lbs"] == 5
    assert _template(db, "horse-3")["description"] == "5 lb Timothy"
    now = iso(now_utc())
    upcoming = [t for t in _tasks(db, "horse-3") if _not_yet_due(t, now)]
    assert upcoming and all(t["payload"]["hay_lbs"] == 5 for t in upcoming)


def test_a_horse_switched_back_on_around_a_whole_save_makes_its_feedings_from_its_template_as_it_is(monkeypatch):
    _no_audit(monkeypatch)
    from core import care_lifecycle
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _on(client, "horse-2")
    assert client.put("/api/horses/horse-2/feed/meal-am", json={"on": False}).status_code == 200
    _template(db, "horse-2")["revision"] = 3
    monkeypatch.setattr(care_recurrence, "enabled", lambda: True)
    real = care_lifecycle.clear_plan_deleted_stamp
    saved = []

    async def whole_save_meanwhile(*args, **kwargs):   # after the switch read its template, before its feedings
        if not saved:
            saved.append("started")
            await _save_hay_5(db)
        return await real(*args, **kwargs)
    monkeypatch.setattr(care_lifecycle, "clear_plan_deleted_stamp", whole_save_meanwhile)

    _on(client, "horse-2")

    assert saved and _template(db, "horse-2")["payload_defaults"]["hay_lbs"] == 5
    assert _template(db, "horse-2")["revision"] == 4
    now = iso(now_utc())
    upcoming = [t for t in _tasks(db, "horse-2") if _not_yet_due(t, now)]
    assert upcoming and all((t["payload"]["hay_lbs"], t[care_recurrence.REVISION_FIELD]) == (5, 4) for t in upcoming)


def test_a_feeding_whose_window_has_opened_or_whose_time_has_passed_keeps_what_it_has(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    base, at = _tasks(db, "horse-1")[0], now_utc()
    db.tasks.rows.append({**copy.deepcopy(base), "id": "open-now", "scheduled_at": iso(at - timedelta(minutes=30)),
                          "window_start": iso(at - timedelta(minutes=90)),
                          "window_end": iso(at + timedelta(minutes=90))})
    db.tasks.rows.append({**copy.deepcopy(base), "id": "missed", "scheduled_at": iso(at - timedelta(hours=4)),
                          "window_start": iso(at - timedelta(hours=5)), "window_end": iso(at - timedelta(hours=2))})

    assert _add(client, hay_lbs=5).status_code == 200

    rows = {t["id"]: t for t in db.tasks.rows}
    assert rows["open-now"]["payload"]["hay_lbs"] is None   # due: someone may be giving it now
    assert rows["missed"]["payload"]["hay_lbs"] is None     # its time has passed: kept as it was made
    now = iso(now_utc())
    upcoming = [t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)]
    assert upcoming and all(t["payload"]["hay_lbs"] == 5 for t in upcoming)


def test_feedings_of_the_revision_it_replaces_take_the_new_one_and_one_kept_from_before_keeps_its_own(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _template(db, "horse-1")["revision"] = 3
    now = iso(now_utc())
    upcoming = sorted((t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)), key=lambda t: t["scheduled_at"])
    for task in upcoming:
        task[care_recurrence.REVISION_FIELD] = 3
    _move(upcoming[0], "2099-01-01T15:30:00+00:00")
    upcoming[0][care_recurrence.REVISION_FIELD] = 2   # moved on its own under an earlier revision, and kept since
    monkeypatch.setattr(care_recurrence, "enabled", lambda: True)

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert _template(db, "horse-1")["revision"] == 4
    after = {t["id"]: t for t in _tasks(db, "horse-1")}
    kept = after[upcoming[0]["id"]]
    assert (kept["payload"]["hay_lbs"], kept[care_recurrence.REVISION_FIELD]) == (5, 2)
    assert all((after[t["id"]]["payload"]["hay_lbs"], after[t["id"]][care_recurrence.REVISION_FIELD]) == (5, 4)
               for t in upcoming[1:])


def test_feedings_left_by_a_save_that_stopped_take_the_revision_the_template_has_now(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    monkeypatch.setattr(care_recurrence, "enabled", lambda: True)
    template = _template(db, "horse-1")
    template.update({"revision": 4, "payload_defaults": {**template["payload_defaults"], "hay_lbs": 5},
                     "description": "5 lb Timothy"})   # the save that stopped wrote it and made revision 4
    _meal(db)[MARK] = {"hay_lbs": 5}
    now = iso(now_utc())
    upcoming = [t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)]
    for task in upcoming:
        task[care_recurrence.REVISION_FIELD] = 3   # made from revision 3, before it stopped

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert _template(db, "horse-1")["revision"] == 4   # not written again
    assert all((t["payload"]["hay_lbs"], t[care_recurrence.REVISION_FIELD]) == (5, 4)
               for t in _tasks(db, "horse-1") if _not_yet_due(t, now))


def test_a_grain_amount_and_both_amounts_reach_each_feeding_one_amount_at_a_time(monkeypatch):
    _no_audit(monkeypatch)
    db = _db(grain_type="sweet feed")
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    now = iso(now_utc())
    upcoming = sorted((t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)), key=lambda t: t["scheduled_at"])
    upcoming[0]["payload"]["hay_lbs"] = 8   # a person set this feeding's hay only

    response = _add(client, hay_lbs=5, grain_lbs=3)

    assert response.status_code == 200, response.text
    assert (_meal(db)["hay_lbs"], _meal(db)["grain_lbs"]) == (5, 3)
    own = _template(db, "horse-1")["payload_defaults"]
    assert (own["hay_lbs"], own["grain_lbs"]) == (5, 3)
    assert _template(db, "horse-1")["description"] == "5 lb Timothy, 3 lb sweet feed"
    after = {t["id"]: t["payload"] for t in _tasks(db, "horse-1")}
    assert (after[upcoming[0]["id"]]["hay_lbs"], after[upcoming[0]["id"]]["grain_lbs"]) == (8, 3)
    assert all((after[t["id"]]["hay_lbs"], after[t["id"]]["grain_lbs"]) == (5, 3) for t in upcoming[1:])


def test_a_feeding_whose_window_opened_before_its_time_keeps_what_it_has(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    base, at = _tasks(db, "horse-1")[0], now_utc()
    db.tasks.rows.append({**copy.deepcopy(base), "id": "early", "scheduled_at": iso(at + timedelta(minutes=20)),
                          "window_start": iso(at - timedelta(minutes=10)),
                          "window_end": iso(at + timedelta(minutes=140))})   # Today shows it as due already

    assert _add(client, hay_lbs=5).status_code == 200

    assert next(t for t in db.tasks.rows if t["id"] == "early")["payload"]["hay_lbs"] is None


def test_a_feeding_with_no_window_is_due_at_its_time(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    base, at = _tasks(db, "horse-1")[0], now_utc()
    for tid, when in (("ahead", at + timedelta(minutes=20)), ("passed", at - timedelta(minutes=20))):
        row = {**copy.deepcopy(base), "id": tid, "scheduled_at": iso(when)}
        row.pop("window_start", None)
        row.pop("window_end", None)
        db.tasks.rows.append(row)

    assert _add(client, hay_lbs=5).status_code == 200

    rows = {t["id"]: t for t in db.tasks.rows}
    assert (rows["ahead"]["payload"]["hay_lbs"], rows["passed"]["payload"]["hay_lbs"]) == (5, None)


def _feeding(db, horse_id, tid, when):
    """One more feeding of the horse's template, at `when`, with its window, as the series makes one."""
    base = copy.deepcopy(_tasks(db, horse_id)[0])
    base.update({"id": tid, "scheduled_at": iso(when), "window_start": iso(when - timedelta(minutes=30)),
                 "window_end": iso(when + timedelta(minutes=120))})
    db.tasks.rows.append(base)
    return base


def test_a_feeding_moved_out_of_its_opened_window_to_a_later_time_takes_the_amount(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    at = now_utc()
    _move(_feeding(db, "horse-1", "later", at + timedelta(minutes=10)), iso(at + timedelta(hours=3)))

    assert _add(client, hay_lbs=5).status_code == 200

    assert next(t for t in db.tasks.rows if t["id"] == "later")["payload"]["hay_lbs"] == 5


def test_a_feeding_moved_into_an_opened_window_keeps_what_it_has(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    at = now_utc()
    _move(_feeding(db, "horse-1", "sooner", at + timedelta(hours=5)), iso(at + timedelta(minutes=10)))

    assert _add(client, hay_lbs=5).status_code == 200

    assert next(t for t in db.tasks.rows if t["id"] == "sooner")["payload"]["hay_lbs"] is None


def test_feedings_take_the_template_as_it_is_now_not_as_this_save_first_read_it(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    monkeypatch.setattr(care_recurrence, "enabled", lambda: True)
    template = _template(db, "horse-1")
    template.update({"revision": 4, "payload_defaults": {**template["payload_defaults"], "hay_lbs": 5},
                     "description": "5 lb Timothy"})   # a save that stopped wrote it; a later edit made revision 4
    _meal(db)[MARK] = {"hay_lbs": 5}
    templates, find = db.task_templates, db.task_templates.find

    def read_before_the_edit(query=None, projection=None):
        cursor = find(query, projection)
        cursor.rows = [{**r, "revision": 3} for r in cursor.rows]
        return cursor
    monkeypatch.setattr(templates, "find", read_before_the_edit)
    now = iso(now_utc())

    assert _add(client, hay_lbs=5).status_code == 200

    upcoming = [t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)]
    assert upcoming and all((t["payload"]["hay_lbs"], t[care_recurrence.REVISION_FIELD]) == (5, 4) for t in upcoming)


def test_a_horse_template_a_care_instruction_took_after_this_save_read_it_keeps_its_feedings(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    template = _template(db, "horse-1")
    template.update({"payload_defaults": {**template["payload_defaults"], "hay_lbs": 5}, "description": "5 lb Timothy",
                     "care_instruction_binding_id": "binding-1"})   # a save that stopped wrote it; then it was bound
    _meal(db)[MARK] = {"hay_lbs": 5}
    templates, find, find_one = db.task_templates, db.task_templates.find, db.task_templates.find_one

    def read_before_it_was_taken(query=None, projection=None):
        cursor = find(query, projection)
        cursor.rows = [{k: v for k, v in r.items() if k != "care_instruction_binding_id"} for r in cursor.rows]
        return cursor

    async def held_before_it_was_taken(query, projection=None, **options):
        if (query or {}).get("care_instruction_binding_id") == {"$exists": True}:
            return None   # the hold at the start read it before it was bound
        return await find_one(query, projection, **options)
    monkeypatch.setattr(templates, "find", read_before_it_was_taken)
    monkeypatch.setattr(templates, "find_one", held_before_it_was_taken)
    now = iso(now_utc())

    assert _add(client, hay_lbs=5).status_code == 200

    upcoming = [t for t in _tasks(db, "horse-1") if _not_yet_due(t, now)]
    assert upcoming and all(t["payload"]["hay_lbs"] is None for t in upcoming)


def test_a_horse_with_its_own_amount_keeps_its_feedings_as_they_were_made(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    template = _template(db, "horse-1")
    template["payload_defaults"]["hay_lbs"] = 7   # set for this horse on its own
    at = now_utc()
    _move(_feeding(db, "horse-1", "moved", at + timedelta(hours=5)), iso(at + timedelta(hours=7)))   # left as moved

    assert _add(client, hay_lbs=5).status_code == 200

    assert template["payload_defaults"]["hay_lbs"] == 7
    assert next(t for t in db.tasks.rows if t["id"] == "moved")["payload"]["hay_lbs"] is None


def test_a_horse_on_another_hay_with_the_same_amount_of_its_own_keeps_its_feedings_as_made(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    template = _template(db, "horse-1")
    template["payload_defaults"].update({"hay_type": "Alfalfa", "hay_lbs": 5})   # changed on this horse's own template
    at = now_utc()
    moved = _feeding(db, "horse-1", "moved", at + timedelta(hours=5))
    moved["payload"]["hay_type"] = "Alfalfa"
    _move(moved, iso(at + timedelta(hours=7)))   # left as moved, so not made again from the template

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert next(t for t in db.tasks.rows if t["id"] == "moved")["payload"]["hay_lbs"] is None
    assert response.json()["feedings_filled"] == 0


def test_a_save_that_leaves_another_amount_marked_sends_no_empty_unset(monkeypatch):
    """Review finding 6: MongoDB before 5.0 refuses an update whose $unset is empty. Saving hay while a stopped save's
    grain stays marked, with the amount it replaces, keeps both marks, so its last write has nothing to unset."""
    _no_audit(monkeypatch)
    db = _db(grain_type="sweet feed", **{MARK: {"grain_lbs": 7}, REPLACES: {"grain_lbs": [50]}})
    client = _client(MANAGER, db)
    meals, updates = db.feed_templates, []
    write = meals.update_one

    async def recorded(query, update, **options):
        updates.append(update)
        return await write(query, update, **options)
    monkeypatch.setattr(meals, "update_one", recorded)
    assert _add(client, hay_lbs=5).status_code == 200
    assert _meal(db)["hay_lbs"] == 5
    assert _meal(db).get(MARK) == {"grain_lbs": 7} and _meal(db).get(REPLACES) == {"grain_lbs": [50]}
    assert [u for u in updates if "$unset" in u and not u["$unset"]] == []
