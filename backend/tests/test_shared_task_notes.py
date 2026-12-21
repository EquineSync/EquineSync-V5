"""What an owner reads of a task on several horses, when they may not read every one of them. Two rules, by category
(core/task_event_scope):

- turned out or brought in together: every horse on it is named, and the barn's note is each owner's to read;
- only on the same chore list (every other category): the note, the reason and the visit's cost are the whole task's,
  so the timeline and the medication-given list say that there is a note, and never what it says.

Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import pytest

import notifications
import task_engine
from core import care_dose_list, care_note_release
from test_care_owner_dose_list import _dose, _items, _world as dose_world
from test_owner_sees_every_care_item import _ev, timeline_client, timeline_db
from test_owner_sees_everything import MANAGER, OWNER
from test_owner_side_lessee import LESSEE, _leased
from test_role_scoping_audit_batch3 import OLIVE

AT = "2026-11-02T09:00:00+00:00"
NOTE = "PRIVATE Willow colicky, her owner is Wren"
SHARED = "shared_task"
FIVE = ["feed", "medication", "vet", "farrier", "rehab"]


def _read(monkeypatch, *events, shared=True, owns_both=False, **params):
    """Olive owns h-olive. The other horse on the task is Willow, Wren's, or Olive's too."""
    db = timeline_db()
    db.horses.rows.append({"id": "h-willow", "barn_id": "barn-1", "name": "Willow",
                           "owner_id": "olive" if owns_both else "wren",
                           "primary_owner_id": "olive" if owns_both else "wren"})
    for event in events:
        db.task_events.rows.append({**event, "subject_horse_ids": ["h-olive", "h-willow"] if shared else ["h-olive"]})
    r = timeline_client(db, OLIVE, monkeypatch).get("/api/horses/h-olive/timeline", params=params)
    assert r.status_code == 200, r.text
    return {e["id"]: e for e in r.json()["items"]}


WREN = {"id": "wren", "role": "horse_owner", "barn_id": "barn-1", "email": "wren@x.test"}


def _world(events, willow="wren"):
    """Olive's Bella (h-olive) and Willow, who is Wren's unless said otherwise."""
    db = timeline_db()
    db.users.rows.append(dict(WREN))
    db.horses.rows.append({"id": "h-willow", "barn_id": "barn-1", "name": "Willow", "owner_id": willow,
                           "primary_owner_id": willow})
    db.task_events.rows += events
    return db


def _timeline(monkeypatch, db, user, horse, **params):
    r = timeline_client(db, user, monkeypatch).get(f"/api/horses/{horse}/timeline", params=params)
    assert r.status_code == 200, r.text
    return {e["id"]: e for e in r.json()["items"]}


@pytest.fixture
def held(monkeypatch):
    monkeypatch.delenv("CARE_NOTES_RELEASE_FROM", raising=False)


@pytest.fixture
def released(monkeypatch):
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", "2026-11-01T00:00:00+00:00")


# ---------------- the horse timeline ----------------

@pytest.mark.parametrize("category", FIVE)
def test_a_completed_shared_task_says_there_is_a_note_and_not_what_it_says(monkeypatch, held, category):
    """These five were always shown whole, with no switch and no tap."""
    seen = _read(monkeypatch, _ev("done", "task.completed", category, AT, title="PRIVATE for both", notes=NOTE))["done"]
    assert "PRIVATE" not in str(seen)
    assert seen["notes_state"] == SHARED


def test_a_completed_shared_visit_passes_only_named_facts(monkeypatch, held):
    """The cost is the whole visit's, so it tells one family what the other's horse cost. A key nobody listed is
    held."""
    extra = {"cost": 480.0, "vet_name": "Dr. Lee", "completed_at": "2026-11-02T08:30:00+00:00",
             "media_ids": ["PRIVATE"], "vet_record_id": "vr-1", "follow_up_task_id": "t-2", "typed_later": "PRIVATE",
             "payload": {"for": "PRIVATE"}}
    seen = _read(monkeypatch, _ev("done", "task.completed", "vet", AT, title="PRIVATE", **extra))["done"]
    snap = seen["payload_snapshot"]
    assert snap["vet_name"] == "Dr. Lee" and snap["completed_at"] == "2026-11-02T08:30:00+00:00"
    assert seen["happened_at"] == "2026-11-02T08:30:00+00:00"   # still dated by when it was done
    assert "PRIVATE" not in str(seen)
    assert not {"cost", "vet_record_id", "follow_up_task_id"} & set(snap)
    assert "notes_state" not in seen   # nothing was typed, so nothing is said


def test_a_time_that_is_not_a_time_does_not_pass(monkeypatch, held):
    seen = _read(monkeypatch, _ev("done", "task.completed", "feed", AT, title="AM", completed_at="PRIVATE at nine"))
    assert "PRIVATE" not in str(seen)


@pytest.mark.parametrize("event_type,category,typed", [
    ("task.completed", "custom", {"notes": NOTE}), ("task.skipped", "medication", {"notes": NOTE}),
    ("task.voided", "feed", {"reason": NOTE}), ("task.reassigned", "stall_clean", {"reason": NOTE}),
])
def test_show_notes_says_there_is_a_note_on_a_shared_task(monkeypatch, released, event_type, category, typed):
    event = _ev("e", event_type, category, AT, title="PRIVATE for both", **typed)
    seen = _read(monkeypatch, event, notes=1)["e"]
    assert "PRIVATE" not in str(seen) and seen["notes_state"] == SHARED
    assert "notes_state" not in _read(monkeypatch, event)["e"]   # not tapped: as any other held note


def test_a_shared_note_follows_the_release_rules_first(monkeypatch):
    """Nothing is said of a note the reader could not have read anyway: the release off, or moved to a staff note."""
    skip = _ev("e", "task.skipped", "stall_clean", AT, title="Stall", notes=NOTE)
    moved = {**skip, "id": "m", care_note_release.REVIEW_FIELD: {"state": "moved"}}
    monkeypatch.delenv("CARE_NOTES_RELEASE_FROM", raising=False)
    assert "notes_state" not in _read(monkeypatch, skip, notes=1)["e"]
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", "2026-11-03T00:00:00+00:00")   # typed before it: under review
    seen = _read(monkeypatch, skip, moved, notes=1)
    assert seen["e"]["notes_state"] == care_note_release.UNDER_REVIEW
    assert "notes_state" not in seen["m"] and "PRIVATE" not in str(seen)


# ---------------- turned out or brought in together ----------------

TOGETHER = [("turnout_out", "Turnout task"), ("turnout_in", "Bring-in task")]


def _out(eid="t", category="turnout_out", event_type="task.completed", horses=("h-olive", "h-willow"), **snap):
    event = _ev(eid, event_type, category, AT, title="PRIVATE Bella and Wren's mare", outcome="done", **snap)
    return {**event, "subject_horse_ids": list(horses)}


@pytest.mark.parametrize("category,words", TOGETHER)
def test_horses_out_together_are_named_and_the_note_is_each_owners(monkeypatch, released, category, words):
    db = _world([_out(category=category, notes="Willow kicked out at the gate, both sound")])
    for user, horse in ((OLIVE, "h-olive"), (WREN, "h-willow")):
        seen = _timeline(monkeypatch, db, user, horse, notes=1)["t"]
        assert seen["payload_snapshot"]["title"] == f"{words} for Bella and Willow"
        assert seen["payload_snapshot"]["notes"] == "Willow kicked out at the gate, both sound"
        assert "notes_state" not in seen and "PRIVATE" not in str(seen)


def test_the_horses_are_named_before_the_note_is_asked_for(monkeypatch, released):
    seen = _timeline(monkeypatch, _world([_out(notes=NOTE)]), OLIVE, "h-olive")["t"]
    assert seen["payload_snapshot"]["title"] == "Turnout task for Bella and Willow"
    assert "PRIVATE" not in str(seen)   # "Show notes" not tapped, as for any note on a turnout


def test_a_turnout_passes_only_named_facts(monkeypatch, released):
    """Money, medicine and anything a later writer adds stay with the barn, together or not."""
    extra = {"cost": 480.0, "medication": "PRIVATE Bute", "typed_later": "PRIVATE", "payload": {"gear": "PRIVATE"},
             "media_ids": ["PRIVATE"]}
    seen = _timeline(monkeypatch, _world([_out(**extra)]), OLIVE, "h-olive", notes=1)["t"]
    assert "PRIVATE" not in str(seen) and "cost" not in seen["payload_snapshot"]
    assert seen["payload_snapshot"]["outcome"] == "done" and "notes_state" not in seen


@pytest.mark.parametrize("typed,notes_shown", [
    ({"reason": NOTE}, False), ({"reason": NOTE, "notes": "Both in by six"}, True),
])
def test_a_typed_reason_on_a_turnout_is_not_the_note(monkeypatch, released, typed, notes_shown):
    """Why one horse stayed in can be its treatment. The barn's note is what each owner reads."""
    seen = _timeline(monkeypatch, _world([_out(event_type="task.voided", **typed)]), OLIVE, "h-olive", notes=1)["t"]
    assert "PRIVATE" not in str(seen)
    if notes_shown:
        assert seen["payload_snapshot"]["notes"] == "Both in by six" and "notes_state" not in seen
    else:
        assert seen["notes_state"] == SHARED


def test_a_turnout_note_follows_the_release_rules_first(monkeypatch):
    moved = {**_out("m", notes=NOTE), care_note_release.REVIEW_FIELD: {"state": "moved"}}
    db = _world([_out(notes=NOTE), moved])
    monkeypatch.delenv("CARE_NOTES_RELEASE_FROM", raising=False)
    assert "PRIVATE" not in str(_timeline(monkeypatch, db, OLIVE, "h-olive", notes=1))
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", "2026-11-03T00:00:00+00:00")
    seen = _timeline(monkeypatch, db, OLIVE, "h-olive", notes=1)
    assert seen["t"]["notes_state"] == care_note_release.UNDER_REVIEW and "notes_state" not in seen["m"]
    assert "PRIVATE" not in str(seen)


def test_the_other_horse_goes_by_its_barn_name(monkeypatch, released):
    db = _world([_out()])
    next(h for h in db.horses.rows if h["id"] == "h-willow").update(name="Weeping Willow II", barn_name="Willow")
    seen = _timeline(monkeypatch, db, OLIVE, "h-olive")["t"]
    assert seen["payload_snapshot"]["title"] == "Turnout task for Bella and Willow"


@pytest.mark.parametrize("gone,words", [
    (["h-willow"], "Bella and another horse"), (["h-willow", "h-3"], "Bella and 2 other horses"),
])
def test_a_horse_that_has_left_the_barn_is_counted_and_not_named(monkeypatch, released, gone, words):
    """Its record is another barn's now, so its name is not read there. That there was another horse is never hidden."""
    db = _world([_out(horses=["h-olive", *gone])])
    next(h for h in db.horses.rows if h["id"] == "h-willow").update(barn_id="barn-2", name="PRIVATE renamed")
    seen = _timeline(monkeypatch, db, OLIVE, "h-olive")["t"]
    assert seen["payload_snapshot"]["title"] == f"Turnout task for {words}" and "PRIVATE" not in str(seen)


def test_an_owner_of_both_horses_reads_who_was_out_together(monkeypatch, released):
    seen = _timeline(monkeypatch, _world([_out(notes="Both sound")], willow="olive"), OLIVE, "h-olive", notes=1)["t"]
    assert seen["payload_snapshot"]["title"] == "Turnout task for Bella and Willow"
    assert seen["payload_snapshot"]["notes"] == "Both sound"


def test_a_horse_out_alone_reads_as_before(monkeypatch, released):
    event = _out(horses=["h-olive"], notes="Rolled, sound")
    seen = _timeline(monkeypatch, _world([event]), OLIVE, "h-olive", notes=1)["t"]
    assert seen["payload_snapshot"]["title"] is None and seen["payload_snapshot"]["notes"] == "Rolled, sound"


def test_an_active_lessee_reads_it_as_the_owner_does_and_a_lapsed_one_reads_nothing(monkeypatch, released):
    db = _leased(_world([_out(notes="Both sound")]), "h-olive")
    seen = _timeline(monkeypatch, db, LESSEE, "h-olive", notes=1)["t"]
    assert seen["payload_snapshot"]["title"] == "Turnout task for Bella and Willow"
    assert seen["payload_snapshot"]["notes"] == "Both sound"
    ended = _leased(_world([_out(notes="Both sound")]), "h-olive", status="revoked")
    r = timeline_client(ended, LESSEE, monkeypatch).get("/api/horses/h-olive/timeline", params={"notes": 1})
    assert r.status_code == 404 and "Willow" not in r.text


def test_a_rider_who_only_rides_is_not_told_who_was_out_together(monkeypatch, released):
    db = _world([_out(notes="Both sound")])
    next(h for h in db.horses.rows if h["id"] == "h-olive")["rider_user_ids"] = ["rider-9"]
    rider = {"id": "rider-9", "role": "rider", "barn_id": "barn-1", "email": "r9@x.test"}
    assert "t" not in _timeline(monkeypatch, db, rider, "h-olive", notes=1)


def test_a_category_nobody_listed_is_a_chore_list(monkeypatch, released):
    """The safe side for a category added later: the note is only said to be there."""
    event = _out(category="hydro_walk", notes=NOTE)
    seen = task_engine.owner_timeline_view(event, show_notes=True, in_part=True)
    assert seen["notes_state"] == SHARED and "PRIVATE" not in str(seen)


# ---------------- the medication-given list ----------------

def _shared_dose(db, cid, title="PRIVATE Bute for Bella and Willow", **dose):
    if not any(h["id"] == "h-willow" for h in db.horses.rows):
        db.horses.rows.append({"id": "h-willow", "barn_id": "barn-1", "name": "Willow", "primary_owner_id": "wren"})
    _dose(db, cid, **dose)
    db.task_events.rows[-1]["subject_horse_ids"] = ["h-bella", "h-willow"]
    db.task_events.rows[-1]["payload_snapshot"]["title"] = title


@pytest.fixture
def doses_on(monkeypatch):
    monkeypatch.setenv(care_dose_list.ENV, "1")
    monkeypatch.delenv("CARE_NOTES_RELEASE_FROM", raising=False)


def test_the_given_list_says_there_is_a_note_and_keeps_the_medicine(doses_on):
    db = dose_world()
    _shared_dose(db, "c1", notes=NOTE)
    row = _items(db, OWNER)["c1"]
    assert "PRIVATE" not in str(row) and "notes" not in row and row["notes_state"] == SHARED
    assert (row["medication"], row["dose"], row["unit"], row["route"]) == ("Bute", "2", "g", "oral")
    assert _items(db, MANAGER)["c1"]["notes"] == NOTE   # staff read it as before


def test_the_given_list_never_falls_back_to_a_shared_tasks_title(doses_on):
    db = dose_world()
    _shared_dose(db, "c1", payload={"dose": 1})
    row = _items(db, OWNER)["c1"]
    assert row["medication"] is None and row["dose"] == "1" and "PRIVATE" not in str(row)
    assert _items(db, MANAGER)["c1"]["medication"].startswith("PRIVATE")


def test_a_shared_feeds_supplements_are_not_named(doses_on):
    """One line typed for the whole feed: "PRIVATE Willow: Regumate, Bella: MSM"."""
    db = dose_world()
    _shared_dose(db, "c1", category="feed", payload={"supplements": "PRIVATE Willow: Regumate", "meal": "AM"})
    row = _items(db, OWNER)["c1"]
    assert row["medication"] == "Supplements" and row["with_feed"] == "am" and "PRIVATE" not in str(row)


def test_a_refused_shared_dose_waits_for_the_release_then_says_there_is_a_note(monkeypatch, doses_on):
    db = dose_world()
    _shared_dose(db, "c1", outcome="refused", notes=NOTE)
    assert "notes_state" not in _items(db, OWNER)["c1"]
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", "2026-11-01T00:00:00+00:00")
    row = _items(db, OWNER)["c1"]
    assert row["notes_state"] == SHARED and "PRIVATE" not in str(row)


# ---------------- controls: what must stay ----------------

def test_a_task_on_her_horse_alone_still_shows_its_note(monkeypatch, released):
    done = _ev("done", "task.completed", "vet", AT, title="Exam", notes="Sound", cost=120.0)
    skip = _ev("skip", "task.skipped", "stall_clean", AT, title="Stall", notes="Shavings late")
    seen = _read(monkeypatch, done, skip, shared=False, notes=1)
    assert seen["done"]["payload_snapshot"]["notes"] == "Sound" and seen["done"]["payload_snapshot"]["cost"] == 120.0
    assert seen["skip"]["payload_snapshot"]["notes"] == "Shavings late"
    assert not any("notes_state" in e for e in seen.values())


def test_an_owner_of_every_horse_on_the_task_still_reads_its_note(monkeypatch, released):
    done = _ev("done", "task.completed", "feed", AT, title="AM feed", notes="Both ate up")
    seen = _read(monkeypatch, done, owns_both=True, notes=1)["done"]
    assert seen["payload_snapshot"]["notes"] == "Both ate up" and seen["payload_snapshot"]["title"] == "AM feed"
    assert "notes_state" not in seen


def test_a_dose_on_her_horse_alone_still_shows_its_note_and_title(doses_on):
    db = dose_world()
    _dose(db, "c1", payload={"dose": 1}, notes="Took it in applesauce")
    row = _items(db, OWNER)["c1"]
    assert row["medication"] == "Evening bute" and row["notes"] == "Took it in applesauce" and "notes_state" not in row


@pytest.mark.parametrize("event_type", ["task.completed", "task.skipped", "task.voided", "task.created",
                                        "task.reassigned", "task.partial_recorded", "task.outcome_corrected"])
def test_the_bell_and_email_words_never_carry_a_note(event_type):
    for outcome in (None, *task_engine.OUTCOMES):
        words = notifications._summarize({"event_type": event_type, "payload_snapshot": {
            "title": "AM feed", "outcome": outcome, "notes": NOTE, "reason": NOTE}})
        assert "PRIVATE" not in words
