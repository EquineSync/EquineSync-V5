"""G-123: an owner timeline item carries only the keys the owner's screen and the route read, and its task and horses.

A send adds its delivery bookkeeping to the stored task event (``notifications._dispatch_event``), as an owner update's
email and the digest do (``core.owner_update_email``). Owner timeline items no longer carry it, nor any key a writer
adds to the row later.
"""
from __future__ import annotations

import pytest

from core import care_dose_list, care_dose_outcomes, hlc_features
from test_care_owner_dose_list import _items as dose_items, _world as dose_world
from test_owner_sees_every_care_item import _ev, timeline_client
from test_owner_sees_everything import OWNER
from test_role_scoping_audit_batch3 import OLIVE
from test_shared_task_notes import _world

AT = "2026-11-02T09:00:00+00:00"

# The keys a send, an owner update's email and the digest add to a stored task event.
DELIVERY = {
    "delivery_recipient_policy": {"delivered_user_ids": ["wren"], "held": [{"user_id": "otto"}]},
    "recipient_count": 3, "channel_outcomes": {"email": {"sent": 2, "held": 1}},
    "dispatched_at": "2026-11-02T09:00:05+00:00", "dispatched_channels": ["email"], "held_channels": ["email"],
    "hold_until": None, "held_until": "2026-11-02T10:00:00+00:00", "dispatch_attempts": 0,
    "dispatch_claim": {"by": "worker-1"}, "inbox_delivered_at": "2026-11-02T09:00:04+00:00",
    "last_attempt_at": "2026-11-02T09:00:03+00:00",
    "each_email_user_ids": ["wren"], "digest_user_ids": ["otto"],
}
# Every key an owner timeline item may carry: what the owner's screen reads (CuratedTimeline, and the ledger's record
# links), what the route reads and adds after the item is built (names, the order and the day), and its task and
# horses.
OWNER_ITEM_KEYS = {"id", "event_type", "category", "task_id", "occurred_at", "subject_horse_ids", "actor_user_id",
                   "payload_snapshot", "outcome_word", "notes_state", "people", "entered_at", "happened_at",
                   "time_known"}
ITEMS = ["given", "missed", "out", "shared"]


def _stored(eid, event_type, category, horses=("h-olive",), **snap):
    """A task event as a send leaves it: its delivery record, its task's id and place, and a key written later."""
    return {**_ev(eid, event_type, category, AT, **snap), **DELIVERY, "task_id": f"task-{eid}",
            "subject_horse_ids": list(horses), "location_id": "loc-1", "written_later": "anything"}


def _get(item, *keys):
    return tuple(item.get(k) for k in keys)


def _read(monkeypatch, **params):
    """Olive's timeline for Bella: a given dose, a missed one, a turnout, and a feed for Bella and Wren's Willow."""
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.HISTORICAL_ATTRIBUTION)
    monkeypatch.setenv(care_dose_outcomes.ENV, "1")
    db = _world([
        _stored("given", "task.completed", "medication", title="Bute", outcome="done", notes="Took it in feed"),
        _stored("missed", "task.skipped", "medication", title="Bute", outcome="skipped"),
        _stored("out", "task.completed", "turnout_out", title="Out", outcome="done"),
        _stored("shared", "task.completed", "feed", horses=("h-olive", "h-willow"), title="AM feed", outcome="done"),
    ])
    db.users.rows.append({"id": "groom-1", "role": "groom", "barn_id": "barn-1", "full_name": "Gil Groom"})
    r = timeline_client(db, OLIVE, monkeypatch).get("/api/horses/h-olive/timeline", params=params)
    assert r.status_code == 200, r.text
    rows = r.json()["items"]
    assert rows and all(isinstance(e.get("id"), str) and e["id"] for e in rows), rows   # the screen needs each id
    return {e["id"]: e for e in rows}


@pytest.mark.parametrize("notes", [False, True])
@pytest.mark.parametrize("eid", ITEMS)
def test_an_owner_timeline_item_carries_no_delivery_record(monkeypatch, eid, notes):
    item = _read(monkeypatch, notes=notes)[eid]
    assert not set(DELIVERY) & set(item), sorted(set(DELIVERY) & set(item))


@pytest.mark.parametrize("eid", ITEMS)
def test_an_owner_timeline_item_carries_only_the_keys_the_screen_and_the_route_read(monkeypatch, eid):
    """A key written onto the stored event later is left off too, as are the barn's own ids for the row."""
    item = _read(monkeypatch)[eid]
    assert set(item) <= OWNER_ITEM_KEYS, sorted(set(item) - OWNER_ITEM_KEYS)


def test_an_owner_timeline_item_still_carries_what_the_owners_screen_reads(monkeypatch):
    """Guard, passes on main: the dose's words, note, name and day, a task's id and an item's horses (each read also
    asserts every item has its id). It catches a list of keys that leaves out one the screen reads or the route needs
    to name and date the item."""
    items = _read(monkeypatch, notes=True)
    given, missed, out, shared = (items.get(eid) or {} for eid in ITEMS)
    snap = given.get("payload_snapshot") or {}
    assert _get(given, "event_type", "category", "task_id", "occurred_at") == (
        "task.completed", "medication", "task-given", AT)
    assert (snap.get("title"), snap.get("notes")) == ("Bute", "Took it in feed")
    assert _get(given, "outcome_word") + _get(missed, "outcome_word") == ("administered", "not given")
    assert _get(given, "people", "actor_user_id") == ({"by": "Gil Groom"}, "groom-1")
    assert _get(given, "time_known", "happened_at", "entered_at") == (True, AT, AT)
    assert _get(out, "category", "subject_horse_ids") + ((out.get("payload_snapshot") or {}).get("outcome"),) == (
        "turnout_out", ["h-olive"], "done")
    assert _get(shared, "task_id", "subject_horse_ids") == ("task-shared", ["h-olive"])


def test_an_owners_dose_row_carries_no_delivery_record(monkeypatch):
    """Guard, passes on main: the owner's dose list builds each row field by field (core/care_dose_list), so nothing
    the send wrote onto the event reaches it. It catches a row built from the stored event."""
    monkeypatch.setenv(care_dose_list.ENV, "1")
    row = dose_items(dose_world("c1", **DELIVERY), OWNER)["c1"]
    assert not set(DELIVERY) & set(row), sorted(set(DELIVERY) & set(row))
