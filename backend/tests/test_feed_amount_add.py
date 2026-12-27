"""FF-05-R002-A2 (words approved 27 Dec 2026, card Q29 A8 to A11): Add Amount on a meal saved without one.

A barn manager fills in a missing hay or grain amount on a saved setup meal. The amount reaches every horse's feed
template of the meal, and the feedings not yet due are re-made with it, so it shows from the next feeding (A10). A set
amount is never changed here, and a meal a care instruction manages is refused before anything is written (A11).
"""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core.helpers import iso, now_utc  # noqa: E402
from routes.horse_feed import build_router as build_feed_router  # noqa: E402
from routes.onboarding import build_router as build_onboarding_router  # noqa: E402
from tests.test_community_help import BARN, GROOM, MANAGER, TRAINER, _DB  # noqa: E402

A3_HAY = "Hay (lbs) must be more than 0. Leave it blank if you don't know the amount yet."
A11 = "A care instruction manages this meal for at least one horse, so its amount is changed there."
STALE = "The setup source changed while saving."
MARK = "amount_fill_pending"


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
    return db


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
    past = {**_tasks(db, "horse-1")[0], "id": "fed-earlier", "scheduled_at": "2026-12-01T12:00:00+00:00"}
    db.tasks.rows.append(past)   # a feeding already due keeps what it was made with

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert response.json()["task_templates_updated"] == 2
    assert _meal(db)["hay_lbs"] == 5
    for horse_id in ("horse-1", "horse-2"):   # the switched-off horse too: switching it on again uses the amount
        assert _template(db, horse_id)["payload_defaults"]["hay_lbs"] == 5
        assert _template(db, horse_id)["description"] == "5 lb Timothy"
    now = iso(now_utc())
    upcoming = [t for t in _tasks(db, "horse-1") if t["scheduled_at"] > now]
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
    ids = sorted(t["id"] for t in _tasks(db, "horse-1") if t["scheduled_at"] > now)
    assert ids and all(t["payload"]["hay_lbs"] == 5 for t in _tasks(db, "horse-1") if t["scheduled_at"] > now)

    again = _add(client, hay_lbs=5)

    assert again.status_code == 200, again.text
    assert (again.json()["task_templates_updated"], again.json()["rematerialized"]) == (0, 0)
    assert sorted(t["id"] for t in _tasks(db, "horse-1") if t["scheduled_at"] > now) == ids


def test_feedings_left_from_a_save_that_stopped_after_the_template_are_re_made(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _meal(db)[MARK] = {"hay_lbs": 5}   # the template was written, then the save stopped before the feedings
    _template(db, "horse-1")["payload_defaults"]["hay_lbs"] = 5

    finished = _add(client, hay_lbs=5)

    assert finished.status_code == 200, finished.text
    now = iso(now_utc())
    upcoming = [t for t in _tasks(db, "horse-1") if t["scheduled_at"] > now]
    assert upcoming and all(t["payload"]["hay_lbs"] == 5 for t in upcoming)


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


def test_a_horse_template_changed_while_this_save_was_reading_it_is_not_overwritten(monkeypatch):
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

    assert response.status_code == 409 and _message(response) == STALE
    assert templates.rows[0]["payload_defaults"]["hay_lbs"] == 7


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
    assert [(r["outcome"], r["metadata"]["finished"], r["metadata"]["claimed"]) for r in rows] == [
        ("failed", False, True)]

    monkeypatch.setattr(templates, "update_one", write)
    again = _add(client, hay_lbs=5)

    assert again.status_code == 200, again.text
    assert _meal(db)["hay_lbs"] == 5 and MARK not in _meal(db)
    assert _template(db, "horse-1")["payload_defaults"]["hay_lbs"] == 5
    assert [(r["outcome"], r["metadata"]["finished"]) for r in rows[1:]] == [("success", True)]

    nothing = _add(client, hay_lbs=5)

    assert nothing.status_code == 200 and len(rows) == 2   # a save that finds nothing left to do writes no row


def test_another_amount_while_a_save_is_carrying_one_is_refused(monkeypatch):
    _no_audit(monkeypatch)
    db = _db(**{MARK: {"hay_lbs": 5}})
    response = _add(_client(MANAGER, db), hay_lbs=6)
    assert response.status_code == 409 and _message(response) == STALE
    assert _meal(db)["hay_lbs"] is None and _meal(db).get(MARK) == {"hay_lbs": 5}


def test_a_feeding_a_person_changed_is_not_re_made_when_its_horse_keeps_its_own_amount(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    _template(db, "horse-1")["payload_defaults"]["hay_lbs"] = 7   # this horse's own amount
    now = iso(now_utc())
    upcoming = sorted((t for t in _tasks(db, "horse-1") if t["scheduled_at"] > now), key=lambda t: t["scheduled_at"])
    for task in upcoming:
        task["payload"]["hay_lbs"] = 7
    upcoming[0]["payload"]["hay_lbs"] = 8   # changed on that feeding by a person
    ids = sorted(t["id"] for t in upcoming)

    assert _add(client, hay_lbs=5).status_code == 200

    kept = {t["id"]: t for t in _tasks(db, "horse-1") if t["scheduled_at"] > now}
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
    moved = sorted((t for t in _tasks(db, "horse-1") if t["scheduled_at"] > now), key=lambda t: t["scheduled_at"])[0]
    moved.update({"occurrence_exception": True, "scheduled_at": "2099-01-01T15:30:00+00:00"})

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert response.json()["moved_feedings_filled"] == 1
    kept = [t for t in db.tasks.rows if t["id"] == moved["id"]]
    assert len(kept) == 1 and kept[0]["payload"]["hay_lbs"] == 5
    assert (kept[0]["scheduled_at"], kept[0]["occurrence_exception"]) == ("2099-01-01T15:30:00+00:00", True)


def test_a_horse_template_whose_description_changed_while_this_save_was_reading_is_not_overwritten(monkeypatch):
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

    assert response.status_code == 409 and _message(response) == STALE
    assert templates.rows[0]["description"] == "Feed in the round pen"
    assert templates.rows[0]["payload_defaults"]["hay_lbs"] is None


def test_a_horse_template_a_care_instruction_took_while_this_save_was_reading_is_not_changed(monkeypatch):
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

    assert response.status_code == 409 and _message(response) == STALE
    assert templates.rows[0]["payload_defaults"]["hay_lbs"] is None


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
    db = _db(**{MARK: {"hay_lbs": 5}})   # marked by another save after this one read the meal
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    stored = db.feed_templates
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


def test_a_moved_feeding_changed_while_this_save_was_reading_it_keeps_its_change(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    _on(client, "horse-1")
    now = iso(now_utc())
    moved = sorted((t for t in _tasks(db, "horse-1") if t["scheduled_at"] > now), key=lambda t: t["scheduled_at"])[0]
    moved.update({"occurrence_exception": True, "scheduled_at": "2099-01-01T15:30:00+00:00"})
    stale = {**moved, "payload": dict(moved["payload"])}
    moved["payload"] = {**moved["payload"], "hay_lbs": 9}   # set on that feeding after this save read it
    tasks = db.tasks
    find = tasks.find

    def read_before_it_was_set(query=None, projection=None):
        cursor = find(query, projection)
        if (query or {}).get("occurrence_exception") is True:
            cursor.rows = [stale]
        return cursor
    monkeypatch.setattr(tasks, "find", read_before_it_was_set)

    response = _add(client, hay_lbs=5)

    assert response.status_code == 200, response.text
    assert response.json()["moved_feedings_filled"] == 0
    kept = [t for t in tasks.rows if t["id"] == moved["id"]]
    assert len(kept) == 1 and kept[0]["payload"]["hay_lbs"] == 9
