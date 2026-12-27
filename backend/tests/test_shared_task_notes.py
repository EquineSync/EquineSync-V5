"""What an owner reads of a task on several horses, when they may not read every one of them (core/task_event_scope).
The note, the reason and the visit's cost are the whole task's, so the timeline and the medication-given list say that
there is a note, and never what it says. A turnout is not held: each owner side reads its note and every horse on it,
as before, since the owners of horses out together are to know it.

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
from test_role_scoping_audit_batch3 import OLIVE, RIDER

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
    ("task.partial_recorded", "medication", {"notes": NOTE}), ("task.outcome_corrected", "feed", {"reason": NOTE}),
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


# ---------------- turnout, and a category nobody listed ----------------

def _out(eid="t", category="turnout_out", event_type="task.completed", horses=("h-olive", "h-willow"), **snap):
    event = _ev(eid, event_type, category, AT, title="PRIVATE Bella and Wren's mare", outcome="done", **snap)
    return {**event, "subject_horse_ids": list(horses)}


# What the Turnout screen writes when a turnout did not go as planned: its three answers, then the barn's own note.
COPIED = ("Determination: PRIVATE Willow is lame\nAction taken: PRIVATE kept in on bute\n"
          "Reason: PRIVATE vet's orders\nBoth fed by six")


@pytest.mark.parametrize("category", ["turnout_out", "turnout_in"])
@pytest.mark.parametrize("event_type,typed", [
    ("task.completed", {"notes": COPIED}),
    ("task.skipped", {"reason": "PRIVATE vet's orders", "notes": COPIED}),
    ("task.voided", {"reason": NOTE}),
])
def test_a_turnout_with_another_familys_horse_shows_its_note_and_both_horses_as_before(monkeypatch, released, category,
                                                                                      event_type, typed):
    """A turnout is not held: the owner side reads its note and every horse on it, as before this rule. Its title is
    not read, as for any category owners never saw."""
    seen = _timeline(monkeypatch, _world([_out(category=category, event_type=event_type, **typed)]), OLIVE, "h-olive",
                     notes=1)["t"]
    assert {k: seen["payload_snapshot"].get(k) for k in typed} == typed and "notes_state" not in seen
    assert seen["subject_horse_ids"] == ["h-olive", "h-willow"] and seen["payload_snapshot"]["title"] is None


def test_a_held_in_horses_copied_reason_reaches_each_owner_as_before(monkeypatch, released):
    """The record a turnout writes when one horse was held inside and the other went out (FF-09-R004): one event, the
    held horses on it, and the reason copied into its note. Each owner reads their own horse's result and the note, as
    before this rule: a turnout is not held."""
    event = {**_ev("t", "task.completed", "turnout_out", AT, title="PRIVATE Bella and Wren's mare", outcome="partial",
                   notes=COPIED, turnout_held_horse_ids=["h-willow"]), "subject_horse_ids": ["h-olive", "h-willow"]}
    db = _world([event])
    olive = _timeline(monkeypatch, db, OLIVE, "h-olive", notes=1)["t"]
    wren = _timeline(monkeypatch, db, WREN, "h-willow", notes=1)["t"]
    assert (olive["event_type"], olive["payload_snapshot"]["outcome"]) == ("task.completed", "done")
    assert (wren["event_type"], wren["payload_snapshot"]["outcome"]) == ("task.skipped", "skipped")
    for seen in (olive, wren):
        assert seen["payload_snapshot"].get("notes") == COPIED and "notes_state" not in seen
        assert seen["subject_horse_ids"] == ["h-olive", "h-willow"] and "turnout_held_horse_ids" not in str(seen)
        assert seen["payload_snapshot"]["title"] is None


def test_a_turnout_on_her_horse_alone_still_shows_its_note(monkeypatch, released):
    seen = _timeline(monkeypatch, _world([_out(event_type="task.skipped", horses=("h-olive",), notes=COPIED)]), OLIVE,
                     "h-olive", notes=1)["t"]
    assert seen["payload_snapshot"]["notes"] == COPIED and "notes_state" not in seen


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


PER_HORSE_MEDICINE = "Bute for Bella, PRIVATE Banamine for Willow"
PER_HORSE_SUPPLEMENTS = "MSM for Bella; PRIVATE Equioxx for Willow"
SHARED_DOSE = {"med_name": PER_HORSE_MEDICINE, "dose": 2, "unit": "g", "route": "oral"}


def test_the_given_list_holds_a_shared_doses_medicine_name_and_shows_its_dose(doses_on):
    """A shared task has one medicine line for every horse on it, which can name each horse's own treatment, so an
    owner side that may not read every horse reads "Medication" (the lead's hold of 24 Dec). The dose, unit and route
    stand, and the note is only said to be there."""
    db = dose_world()
    _shared_dose(db, "c1", notes=NOTE, payload=dict(SHARED_DOSE))
    row = _items(db, OWNER)["c1"]
    assert (row["medication"], row["dose"], row["unit"], row["route"]) == ("Medication", "2", "g", "oral")
    assert "notes" not in row and row["notes_state"] == SHARED and "PRIVATE" not in str(row)   # nor the title
    staff = _items(db, MANAGER)["c1"]
    assert staff["notes"] == NOTE and staff["medication"] == PER_HORSE_MEDICINE   # staff read it as before



NAMES = {"owner-1": "Olive Oakes", "mgr-1": "Mara Manager"}


def _given(by, reported_by=None, *, shared=True):
    """A dose given by ``by``, or reported by ``reported_by`` and approved by ``by`` (the reporter is who gave it),
    on Bella and Wren's Willow, or on Bella alone; Bella's owner reads the row."""
    db = dose_world()
    db.users.rows.append({**WREN, "full_name": "Wren Willowby"})
    for person in db.users.rows:
        if person["id"] in NAMES:
            person["full_name"] = NAMES[person["id"]]
    if shared:
        _shared_dose(db, "c1", by=by, payload=dict(SHARED_DOSE))
    else:
        _dose(db, "c1", by=by)
    if reported_by:
        db[care_dose_list.REPORTS_COLLECTION].rows.append({"id": "rep-1", "barn_id": "barn-1", "completion_id": "c1",
                                                           "status": "approved", "reported_by_user_id": reported_by})
    return db, _items(db, OWNER)["c1"]


@pytest.mark.parametrize("by, reported_by", [("wren", None), ("mgr-1", "wren")], ids=["gave", "reported"])
def test_the_given_list_never_names_the_other_family_who_gave_a_shared_dose(doses_on, by, reported_by):
    """Who gave a dose on a shared task can be the other horse's family, by a save of their own or by an accepted
    report. On that row only barn staff and the reader are named; anyone else is shown as someone the list cannot
    name is, with no name and no profile type."""
    _, row = _given(by, reported_by)
    assert row["given_by"] == {"name": None, "profile_type": None}
    assert "wren" not in str(row).lower()


@pytest.mark.parametrize("by, reported_by, name", [
    ("groom-1", None, "Gina Groom"), ("mgr-1", None, "Mara Manager"), ("owner-1", None, "Olive Oakes"),
    ("mgr-1", "owner-1", "Olive Oakes"),
], ids=["groom", "manager", "reader", "reader-reported"])
def test_the_given_list_still_names_barn_staff_and_the_reader_on_a_shared_dose(doses_on, by, reported_by, name):
    _, row = _given(by, reported_by)
    assert row["given_by"]["name"] == name


def test_a_dose_on_her_horse_alone_names_whoever_gave_it_as_before(doses_on):
    _, row = _given("wren", shared=False)
    assert row["given_by"] == {"name": "Wren Willowby", "profile_type": "Horse Owner"}


def _values(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _values(item)
    else:
        yield value


@pytest.mark.parametrize("by, reported_by", [("wren", None), ("mgr-1", "wren"), ("groom-1", None), ("owner-1", None)],
                         ids=["other-family", "other-family-reported", "groom", "reader"])
def test_a_held_given_row_carries_no_account_id(doses_on, by, reported_by):
    """Named or not, a shared dose's row carries no account id, neither as a key nor as a value."""
    db, row = _given(by, reported_by)
    ids = {person["id"] for person in db.users.rows}
    assert not ids & {v for v in _values(row) if isinstance(v, str)}, row

def test_the_given_list_never_falls_back_to_a_shared_tasks_title(doses_on):
    """With no medicine typed, a dose on one horse reads its task's title; a shared task's title can name the other
    horse, so it reads "Medication", and the dose still stands."""
    db = dose_world()
    _shared_dose(db, "c1", payload={"dose": 1})
    row = _items(db, OWNER)["c1"]
    assert (row["medication"], row["dose"]) == ("Medication", "1") and "PRIVATE" not in str(row)
    assert _items(db, MANAGER)["c1"]["medication"].startswith("PRIVATE")


def test_a_shared_feed_holds_its_supplements_line_even_when_given(doses_on):
    """A shared feed has one line of supplements for every horse on it, which can name each horse's own, so an owner
    side that may not read every horse reads "Supplements" on a given feed too (the lead's hold of 24 Dec). The meal
    stands, the note is only said to be there, and staff read the line as typed."""
    db = dose_world()
    _shared_dose(db, "c1", category="feed", notes=NOTE, payload={"supplements": PER_HORSE_SUPPLEMENTS, "meal": "AM"})
    row = _items(db, OWNER)["c1"]
    assert (row["medication"], row["with_feed"]) == ("Supplements", "am")
    assert "notes" not in row and row["notes_state"] == SHARED and "PRIVATE" not in str(row)
    assert _items(db, MANAGER)["c1"]["medication"] == PER_HORSE_SUPPLEMENTS


def test_a_shared_feed_not_given_reads_supplements_as_for_one_horse(doses_on):
    """On one horse or several, a feed that was not given reads "Supplements"."""
    db = dose_world()
    _shared_dose(db, "c1", category="feed", outcome="refused", payload={"supplements": "MSM", "meal": "AM"})
    assert _items(db, OWNER)["c1"]["medication"] == "Supplements"


def test_a_refused_shared_dose_waits_for_the_release_then_says_there_is_a_note(monkeypatch, doses_on):
    db = dose_world()
    _shared_dose(db, "c1", outcome="refused", notes=NOTE)
    assert "notes_state" not in _items(db, OWNER)["c1"]
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", "2026-11-01T00:00:00+00:00")
    row = _items(db, OWNER)["c1"]
    assert row["notes_state"] == SHARED and "PRIVATE" not in str(row)


@pytest.mark.parametrize("outcome, extra", [("refused", {}), ("skipped", {}),
                                            ("partial", {"event_type": "task.partial_recorded"}),
                                            ("done", {"corrected": True})])
def test_a_shared_dose_holds_its_medicine_name_and_shows_its_dose_whatever_the_outcome(
        monkeypatch, doses_on, outcome, extra):
    """On every row of the given list, not only a given dose: the medicine line reads "Medication" and the dose, unit
    and route stand. The note is still held, with the notes release on, so it is the shared task that holds it."""
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", "2026-11-01T00:00:00+00:00")
    db = dose_world()
    _shared_dose(db, "c1", outcome=outcome, notes=NOTE, payload=dict(SHARED_DOSE), **extra)
    row = _items(db, OWNER)["c1"]
    assert (row["medication"], row["dose"], row["unit"], row["route"]) == ("Medication", "2", "g", "oral")
    assert "notes" not in row and "PRIVATE" not in str(row)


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


def test_one_horse_an_owner_of_every_horse_and_staff_read_the_medicine_and_supplements_as_typed(doses_on):
    """The hold is only for a reader who may not read every horse on the task: on one horse, for an owner of every
    horse on it, and for staff, the medicine and a given feed's supplements read as typed."""
    db = dose_world()
    _dose(db, "one-dose", payload={"med_name": "Bute", "dose": 2, "unit": "g", "route": "oral"})
    _dose(db, "one-feed", category="feed", payload={"supplements": "MSM", "meal": "AM"})
    _shared_dose(db, "shared-dose", payload=dict(SHARED_DOSE))
    _shared_dose(db, "shared-feed", category="feed", payload={"supplements": PER_HORSE_SUPPLEMENTS, "meal": "AM"})
    _shared_dose(db, "shared-untyped", payload={"dose": 1}, title="Bute for both")   # no medicine typed: the title
    mine = _items(db, OWNER)
    assert (mine["one-dose"]["medication"], mine["one-feed"]["medication"]) == ("Bute", "MSM")
    assert mine["shared-untyped"]["medication"] == "Medication"
    staff = _items(db, MANAGER)
    typed = (PER_HORSE_MEDICINE, PER_HORSE_SUPPLEMENTS)
    assert (staff["shared-dose"]["medication"], staff["shared-feed"]["medication"]) == typed
    assert staff["shared-untyped"]["medication"] == "Bute for both"
    next(h for h in db.horses.rows if h["id"] == "h-willow")["primary_owner_id"] = OWNER["id"]   # both horses hers
    both = _items(db, OWNER)
    assert (both["shared-dose"]["medication"], both["shared-feed"]["medication"]) == typed
    assert both["shared-untyped"]["medication"] == "Bute for both"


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


# ---------------- after review: every reader, the horse list, the safe side ----------------

CORA = {"id": "cora", "role": "horse_owner", "barn_id": "barn-1", "email": "cora@x.test", "full_name": "Cora"}


GUARDIAN = {"id": "guardian-1", "role": "parent", "barn_id": "barn-1", "email": "g@x.test"}


def _as(db, kind, monkeypatch=None):
    """Someone other than Olive whose horse h-olive is too: a co-owner, a minor owner's verified guardian, a rider
    who only rides it, or its lessee."""
    bella = next(h for h in db.horses.rows if h["id"] == "h-olive")
    if kind == "guardian":   # as test_owner_sees_every_care_item sets one up
        bella["owner_id"] = bella["primary_owner_id"] = "minor-1"
        db.users.rows.append(dict(GUARDIAN))
        db.student_profiles.rows.append({"id": "sp-minor-1", "barn_id": "barn-1", "user_id": "minor-1"})
        db.guardian_links.rows.append({"id": "gl-1", "student_profile_id": "sp-minor-1", "barn_id": "barn-1",
                                       "guardian_user_id": "guardian-1", "status": "active",
                                       "authority_scopes": ["COMMUNICATION"]})

        async def resolve(db_, *, barn_id, user_ids):
            return ([{"user_id": "minor-1", "student_profile_id": "sp-minor-1", "guardian_user_ids": ["guardian-1"]}]
                    if "minor-1" in list(user_ids) else [])
        monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
        return GUARDIAN
    if kind == "co_owner":
        bella["secondary_owner_ids"] = ["cora"]
        db.users.rows.append(dict(CORA))
        return CORA
    if kind == "rider":
        bella["rider_user_id"] = "rider-acct"
        return RIDER
    _leased(db, "h-olive")
    return LESSEE


@pytest.mark.parametrize("kind", ["co_owner", "guardian", "rider", "lessee"])
def test_every_owner_side_reader_of_one_horse_is_told_only_that_there_is_a_note(monkeypatch, released, kind):
    db = _world([{**_ev("done", "task.completed", "feed", AT, title="PRIVATE for both", notes=NOTE),
                  "subject_horse_ids": ["h-olive", "h-willow"]}])
    seen = _timeline(monkeypatch, db, _as(db, kind, monkeypatch), "h-olive", notes=1)["done"]
    assert seen["notes_state"] == SHARED and "PRIVATE" not in str(seen)
    assert seen["subject_horse_ids"] == ["h-olive"] and "h-willow" not in str(seen)


def test_a_co_owner_of_every_horse_on_the_task_still_reads_its_note(monkeypatch, released):
    db = _world([{**_ev("done", "task.completed", "feed", AT, title="AM feed", notes="Both ate up"),
                  "subject_horse_ids": ["h-olive", "h-willow"]}], willow="olive")
    next(h for h in db.horses.rows if h["id"] == "h-willow")["secondary_owner_ids"] = ["cora"]
    seen = _timeline(monkeypatch, db, _as(db, "co_owner"), "h-olive", notes=1)["done"]
    assert seen["payload_snapshot"]["notes"] == "Both ate up" and seen["subject_horse_ids"] == ["h-olive", "h-willow"]


@pytest.mark.parametrize("event_type", ["task.completed", "task.skipped", "task.reassigned"])
def test_an_event_names_only_the_readers_own_horses(monkeypatch, released, event_type):
    seen = _read(monkeypatch, _ev("e", event_type, "feed", AT, title="PRIVATE", notes=NOTE), notes=1)["e"]
    assert seen["subject_horse_ids"] == ["h-olive"] and "h-willow" not in str(seen)


@pytest.mark.parametrize("odd", [7, None, "", {"id": "h-olive"}, ["h-olive"]], ids=repr)
def test_a_horse_id_that_is_not_a_horse_id_holds_the_note(monkeypatch, released, odd):
    db = _world([{**_ev("done", "task.completed", "feed", AT, title="PRIVATE", notes=NOTE),
                  "subject_horse_ids": ["h-olive", odd]}])
    seen = _timeline(monkeypatch, db, OLIVE, "h-olive", notes=1)["done"]
    assert seen["notes_state"] == SHARED and "PRIVATE" not in str(seen) and seen["subject_horse_ids"] == ["h-olive"]


@pytest.mark.parametrize("named, part", [(None, False), ([], False), (["h-olive"], False), (["h-olive", "h-x"], True),
                                         ("h-olive", True), ({"h-olive": 1}, True), (["h-olive", 7], True)], ids=repr)
def test_in_part_takes_anything_that_is_not_a_list_of_horse_ids_as_another_horse(named, part):
    from core import task_event_scope
    assert task_event_scope.in_part({"h": named}, {"h-olive"}, horse_field="h") is part


def test_a_completed_shared_note_moved_to_a_staff_note_says_nothing(monkeypatch, released):
    moved = {**_ev("m", "task.completed", "vet", AT, title="PRIVATE", notes=NOTE),
             care_note_release.REVIEW_FIELD: {"state": "moved"}}
    seen = _read(monkeypatch, moved)["m"]
    assert "notes_state" not in seen and "PRIVATE" not in str(seen)


@pytest.mark.parametrize("category", sorted(set(task_engine.CATEGORIES) - {"turnout_out", "turnout_in"}))
def test_every_category_the_timeline_serves_holds_a_shared_note(monkeypatch, released, category):
    """Through the route, for every category it reads but turnout (above); one it doesn't read is held by the view
    itself (above)."""
    seen = _read(monkeypatch, _ev("e", "task.skipped", category, AT, title="PRIVATE", notes=NOTE), notes=1)["e"]
    assert seen["notes_state"] == SHARED and "PRIVATE" not in str(seen)


def test_the_given_list_reads_every_note_for_an_owner_of_every_horse(doses_on):
    db = dose_world()
    db.horses.rows.append({"id": "h-willow", "barn_id": "barn-1", "name": "Willow", "primary_owner_id": OWNER["id"]})
    _shared_dose(db, "c1", notes="Both took it", title="Bute for both")
    row = _items(db, OWNER)["c1"]
    assert row["notes"] == "Both took it" and row["medication"] == "Bute" and "notes_state" not in row


# ---------------- the dose-error notice (G-067, S1) ----------------

def _dose_error_titles(monkeypatch, linked, *, owners, vets=None):
    """The title of the dose-error notice each person is sent, with who is told about which horse given directly."""
    import asyncio
    from types import SimpleNamespace
    from core import account_memberships, barn_members, care_dose_outcomes, turnout_approvals
    horses = [{"id": "h-bella", "barn_id": "barn-1", "name": "Bella"},
              {"id": "h-willow", "barn_id": "barn-1", "name": "Willow"}]

    class _Found:
        def __init__(self, rows):
            self.rows = rows

        async def to_list(self, n):
            return self.rows[:n]

    class _Horses:
        def find(self, query, projection=None):
            return _Found([dict(h) for h in horses if h["id"] in query["id"]["$in"] and h["barn_id"] == query["barn_id"]])

    titles = {}

    async def _members(db, barn_id, roles):
        return ["mgr-1"]

    async def _owner_side(db, barn_id, horse):
        return list(owners.get(horse["id"], ()))

    async def _vets(db, horse):
        return list((vets or {}).get(horse["id"], ()))

    async def _current(db, ids):
        return list(ids)

    async def _removed(db, found):
        return set()

    async def _notify(db, uid, **kw):
        titles[uid] = kw["title"]

    monkeypatch.setattr(barn_members, "member_ids", _members)
    monkeypatch.setattr(turnout_approvals, "owner_side_recipients", _owner_side)
    monkeypatch.setattr(account_memberships, "without_terminated_principals", _current)
    monkeypatch.setattr(care_dose_outcomes, "_vets_with_a_grant", _vets)
    monkeypatch.setattr(care_dose_outcomes, "_removed", _removed)
    monkeypatch.setattr(care_dose_outcomes, "_notify", _notify)
    task = {"id": "t-1", "barn_id": "barn-1", "linked_horse_ids": list(linked), "category": "medication",
            "payload": {"med_name": PER_HORSE_MEDICINE, "dose": 2, "unit": "g"}}
    completion = {"id": "c-1", "barn_id": "barn-1", "outcome": "issue", "server_received_at": "2026-12-24T10:00:00Z"}
    asyncio.run(care_dose_outcomes._tell(SimpleNamespace(horses=_Horses()), task, completion,
                                         {"id": "groom-1", "full_name": "Gus"}))
    return titles


def test_the_dose_error_notice_holds_a_shared_doses_medicine_from_anyone_not_told_about_every_horse(monkeypatch):
    """The notice names the task's one typed medicine only to barn management and to anyone told about every horse
    on it. Each family's owner side, and a vet whose grant covers some of the horses, reads "a medication"."""
    titles = _dose_error_titles(monkeypatch, ["h-bella", "h-willow"],
                                owners={"h-bella": ["owner-1", "both-1"], "h-willow": ["wren-1", "both-1"]},
                                vets={"h-bella": ["vet-1"]})
    assert titles == {
        "mgr-1": f"Medication error recorded: {PER_HORSE_MEDICINE} for Bella, Willow",
        "both-1": f"Medication error recorded: {PER_HORSE_MEDICINE} for Bella, Willow",
        "owner-1": "Medication error recorded: a medication for Bella",
        "wren-1": "Medication error recorded: a medication for Willow",
        "vet-1": "Medication error recorded: a medication for Bella",
    }


def test_the_dose_error_notice_holds_the_medicine_when_a_linked_horse_is_not_at_the_barn(monkeypatch):
    """A horse on the task that is not at this barn is still on it: its owner side is not told here, so the medicine
    may be its treatment. Barn management keeps the name."""
    titles = _dose_error_titles(monkeypatch, ["h-bella", "h-gone"], owners={"h-bella": ["owner-1"]})
    assert titles["owner-1"] == "Medication error recorded: a medication for Bella"
    assert titles["mgr-1"] == f"Medication error recorded: {PER_HORSE_MEDICINE} for Bella"


def test_the_dose_error_notice_for_one_horse_names_its_medicine_as_before(monkeypatch):
    titles = _dose_error_titles(monkeypatch, ["h-bella"], owners={"h-bella": ["owner-1"]}, vets={"h-bella": ["vet-1"]})
    assert set(titles.values()) == {f"Medication error recorded: {PER_HORSE_MEDICINE} for Bella"}


# ---------------- who did it and who recorded it, on a shared task ----------------
# The horse's history names the person who did each thing and who recorded it (FF-06-R003). On a task that names
# another family's horse, either can be of that family: there the item names only barn staff and the reader, and
# carries no account id.

@pytest.fixture
def named_history(monkeypatch):
    from core import hlc_features
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.HISTORICAL_ATTRIBUTION)


def _done_by(actor, *, reported_by=None, horses=("h-olive", "h-willow"), category="feed"):
    """A feed (or ``category``) done on Bella (and Willow), saved by ``actor``; with ``reported_by``, from that
    member's accepted report, which makes the member the one who did it and ``actor`` the one who recorded it."""
    snap = {"title": "AM feed", "outcome": "done", **({"completion_id": "c-shared"} if reported_by else {})}
    db = _world([{**_ev("done", "task.completed", category, AT, **snap), "actor_user_id": actor,
                  "subject_horse_ids": list(horses)}])
    next(u for u in db.users.rows if u["id"] == "wren")["full_name"] = "Wren Willowby"
    db.users.rows += [{**MANAGER, "full_name": "Mara Manager"}, {**OLIVE, "full_name": "Olive Oakes"}]
    if reported_by:
        db.community_help_reports.rows.append({"id": "rep-shared", "barn_id": "barn-1", "completion_id": "c-shared",
                                               "status": "approved", "reported_by_user_id": reported_by})
    return db


def test_a_shared_task_never_names_the_other_family_who_recorded_it(monkeypatch, named_history):
    seen = _timeline(monkeypatch, _done_by("wren"), OLIVE, "h-olive")["done"]
    assert "people" not in seen and "actor_user_id" not in seen
    assert "wren" not in str(seen).lower()


def test_a_shared_task_never_names_the_other_family_who_did_it_by_report(monkeypatch, named_history):
    seen = _timeline(monkeypatch, _done_by("mgr-1", reported_by="wren"), OLIVE, "h-olive")["done"]
    assert seen["people"] == {"recorded_by": "Mara Manager"} and "actor_user_id" not in seen
    assert "wren" not in str(seen).lower()


@pytest.mark.parametrize("actor, reported_by, people", [
    ("mgr-1", None, {"by": "Mara Manager"}),
    ("olive", None, {"by": "Olive Oakes"}),
    ("mgr-1", "olive", {"done_by": "Olive Oakes", "recorded_by": "Mara Manager"}),
])
def test_a_shared_task_still_names_barn_staff_and_the_reader(monkeypatch, named_history, actor, reported_by, people):
    seen = _timeline(monkeypatch, _done_by(actor, reported_by=reported_by), OLIVE, "h-olive")["done"]
    assert seen["people"] == people and "actor_user_id" not in seen


def test_a_task_on_her_horse_alone_names_whoever_did_it_as_before(monkeypatch, named_history):
    seen = _timeline(monkeypatch, _done_by("wren", horses=("h-olive",)), OLIVE, "h-olive")["done"]
    assert seen["people"] == {"by": "Wren Willowby"} and seen["actor_user_id"] == "wren"


TURNOUTS = ["turnout_out", "turnout_in"]


@pytest.mark.parametrize("category", TURNOUTS)
def test_a_shared_turnout_never_names_the_other_familys_member_who_did_it(monkeypatch, named_history, category):
    """G-067 part B: a turnout is not held (its note and horses read as before), but who did it can be the other
    family: a member's accepted report. Only the barn staff who recorded it are named, and no account id is given.
    This replaces a test that pinned the member's name and the account id as main gave them. Fails on main, which
    names the member."""
    seen = _timeline(monkeypatch, _done_by("mgr-1", reported_by="wren", category=category), OLIVE, "h-olive")["done"]
    assert seen.get("people") == {"recorded_by": "Mara Manager"} and "actor_user_id" not in seen
    assert "wren" not in str(seen).lower() and seen["subject_horse_ids"] == ["h-olive", "h-willow"]


@pytest.mark.parametrize("category", TURNOUTS)
@pytest.mark.parametrize("reported_by, people", [
    (None, {"by": "Mara Manager"}),
    ("olive", {"done_by": "Olive Oakes", "recorded_by": "Mara Manager"}),
])
def test_a_shared_turnout_still_names_barn_staff_and_the_reader_with_no_account_id(monkeypatch, named_history, category,
                                                                                     reported_by, people):
    """Current barn staff and the reader are named on a shared turnout, as on any shared task, and the item carries
    no account id. Fails on main, which gives the account id."""
    seen = _timeline(monkeypatch, _done_by("mgr-1", reported_by=reported_by, category=category), OLIVE,
                     "h-olive")["done"]
    assert seen.get("people") == people and "actor_user_id" not in seen


@pytest.mark.parametrize("category", TURNOUTS)
def test_a_shared_turnout_never_names_staff_who_are_no_longer_current(monkeypatch, named_history, category):
    """Staff are named only while current: a manager suspended since they recorded a shared turnout goes unnamed,
    as on any shared task. Fails on main, which names them."""
    db = _done_by("mgr-1", category=category)
    next(u for u in db.users.rows if u["id"] == "mgr-1")["role_status"] = "suspended"
    seen = _timeline(monkeypatch, db, OLIVE, "h-olive")["done"]
    assert "people" not in seen and "actor_user_id" not in seen and "mara" not in str(seen).lower()


@pytest.mark.parametrize("category", TURNOUTS)
def test_a_lessee_reads_no_account_id_on_a_shared_turnout(monkeypatch, named_history, category):
    """A lessee reads no names, and on a shared turnout no account id either. Fails on main, which gives it."""
    db = _done_by("mgr-1", category=category)
    seen = _timeline(monkeypatch, db, _as(db, "lessee"), "h-olive")["done"]
    assert "people" not in seen and "actor_user_id" not in seen


@pytest.mark.parametrize("category", TURNOUTS)
def test_a_turnout_on_her_horse_alone_names_whoever_did_it_as_before(monkeypatch, named_history, category):
    """Guard, passes on main: a turnout on the reader's horse alone names its member and keeps its account id, as
    before. It catches a fix that strips people from every turnout instead of shared ones."""
    db = _done_by("mgr-1", reported_by="wren", horses=("h-olive",), category=category)
    seen = _timeline(monkeypatch, db, OLIVE, "h-olive")["done"]
    assert seen["people"] == {"done_by": "Wren Willowby", "recorded_by": "Mara Manager"}
    assert seen["actor_user_id"] == "mgr-1"


@pytest.mark.parametrize("category", TURNOUTS)
def test_a_turnout_on_two_horses_both_hers_names_whoever_did_it_as_before(monkeypatch, named_history, category):
    """Guard, passes on main: a two-horse turnout whose horses are both the reader's is not shared with another
    family, so its member is named and its account id kept, as before. It catches a fix that filters every turnout
    with more than one horse."""
    db = _done_by("mgr-1", reported_by="wren", category=category)
    willow = next(h for h in db.horses.rows if h["id"] == "h-willow")
    willow["owner_id"] = willow["primary_owner_id"] = "olive"
    seen = _timeline(monkeypatch, db, OLIVE, "h-olive")["done"]
    assert seen["people"] == {"done_by": "Wren Willowby", "recorded_by": "Mara Manager"}
    assert seen["actor_user_id"] == "mgr-1" and seen["subject_horse_ids"] == ["h-olive", "h-willow"]


def test_a_lessee_reads_no_names_and_no_account_id_on_a_shared_task(monkeypatch, named_history):
    db = _done_by("mgr-1")
    seen = _timeline(monkeypatch, db, _as(db, "lessee"), "h-olive")["done"]
    assert "people" not in seen and "actor_user_id" not in seen
