"""FF-06-R003 (ordering): Activity & History in the order things happened, ties broken by entry time then the stable
id; an item whose time cannot be read is kept, labelled unknown and ordered after the others by entry. Pure: the
same ordering the horse timeline route applies (task_engine.timeline_order)."""
from __future__ import annotations

from task_engine import owner_timeline_view, timeline_order


def _ev(i, entered, completed=None, performed=None):
    snap = {k: v for k, v in (("completed_at", completed), ("performed_at", performed)) if v}
    return {"id": i, "occurred_at": entered, "payload_snapshot": snap}


def test_order_is_happened_then_entered_then_id_and_unknown_times_come_last():
    items = [
        _ev("e1", "2026-11-02T09:00:00Z"),                                   # entered and happened 2 Nov 09:00
        _ev("e2", "2026-11-02T10:00:00Z", completed="2026-10-30T07:00:00Z"),  # recorded late: happened 30 Oct
        _ev("e3", "2026-11-01T08:00:00Z", performed="2026-11-01T06:00:00+00:00"),
        _ev("e4", "2026-11-02T09:00:00Z"),                                   # same instants as e1: the id decides
        _ev("e5", "not a time"),                                              # unreadable: unknown
        _ev("e6", None),
        _ev("e7", "2026-11-02T09:00:00Z", completed="garbled"),               # bad device time: the entry stands
    ]
    ordered = timeline_order(items)
    assert [r["id"] for r in ordered] == ["e7", "e4", "e1", "e3", "e2", "e6", "e5"]
    late = next(r for r in ordered if r["id"] == "e2")
    assert (late["happened_at"], late["entered_at"], late["time_known"]) == (
        "2026-10-30T07:00:00+00:00", "2026-11-02T10:00:00Z", True)
    lost = next(r for r in ordered if r["id"] == "e5")
    assert (lost["happened_at"], lost["entered_at"], lost["time_known"]) == (None, None, False)


def test_a_time_without_an_offset_is_not_trusted():
    [row] = timeline_order([_ev("n", "2026-11-02T09:00:00")])
    assert row["time_known"] is False



def test_a_reported_time_is_believed_only_within_a_window_before_its_entry():
    entered = "2026-11-02T10:00:00Z"
    ahead, typo, week_old, too_old = (
        _ev("ahead", entered, completed="2026-11-03T10:00:00Z"),        # a fast clock: after the entry
        _ev("typo", entered, completed="2099-01-01T00:00:00Z"),
        _ev("week", entered, completed="2026-10-26T08:00:00Z"),          # synced a week late: believed
        _ev("old", entered, completed="1970-01-01T00:00:00Z"))           # far older than any late sync
    rows = {r["id"]: r for r in timeline_order([ahead, typo, week_old, too_old])}
    assert rows["ahead"]["happened_at"] == rows["typo"]["happened_at"] == rows["old"]["happened_at"] == "2026-11-02T10:00:00+00:00"
    assert rows["week"]["happened_at"] == "2026-10-26T08:00:00+00:00"



def test_the_owner_view_never_gets_a_time_typed_on_an_event_owners_did_not_see():
    """T4: a skipped turnout's device time is not shown to owners; their order uses the entry instead."""
    skipped = {"id": "s1", "event_type": "task.skipped", "category": "turnout_out", "occurred_at": "2026-11-02T10:00:00Z",
               "payload_snapshot": {"title": "AM turnout", "completed_at": "2026-11-01T09:00:00Z", "notes": "kept back"}}
    [row] = timeline_order([owner_timeline_view(skipped)])
    assert row["happened_at"] == "2026-11-02T10:00:00+00:00"
    assert "completed_at" not in row["payload_snapshot"]
    [staff] = timeline_order([skipped])
    assert staff["happened_at"] == "2026-11-01T09:00:00+00:00"



def test_a_reported_time_without_a_server_entry_time_is_not_believed():
    [row] = timeline_order([_ev("orphan", None, completed="2099-01-01T00:00:00Z")])
    assert (row["happened_at"], row["time_known"]) == (None, False)
