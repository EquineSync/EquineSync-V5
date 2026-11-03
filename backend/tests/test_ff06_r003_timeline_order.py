"""FF-06-R003 (ordering): Activity & History in the order things happened, ties broken by entry time then the stable
id; an item whose time cannot be read is kept, labelled unknown and ordered after the others by entry. Pure: the
same ordering the horse timeline route applies (task_engine.timeline_order)."""
from __future__ import annotations

from task_engine import timeline_order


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
