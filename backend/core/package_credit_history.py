"""FF-14-R007 (a): the lesson each lesson package credit was used on, and the credits given back.

Completing a lesson that spends a package credit appends ``{id, lesson_id, completed_at, restored: False}`` to the
purchase's ``lesson_credit_events``, and reopening that lesson marks the entry ``restored`` with ``restored_at``
(routes/operations.py, lesson completion and undo). This reads that record for the two purchase lists. It adds each
lesson's own start time, read only from the purchase's barn, because ``completed_at`` is when the lesson was marked
delivered, which a trainer may have corrected or recorded later.

A reopened lesson gives its credit back to the balance only before the purchase's expiry was applied. After that,
``trainer_package_expiry.returned_credit`` sends it to ``credit_forfeits`` or ``refund_due`` instead, in an entry with
the lesson's id whose ``at`` is the event's ``restored_at``. Each use says which (``returned_to``), so a credit that
was forfeited or is owed as a refund is never shown as returned.

Each use says what used the credit (``kind``), read before anything else: ``late_cancel`` for a family's late cancel
(FF-14-R007 part b), whose ``completed_at`` is the cancel's time and which only the trainer gives back, else ``lesson``.

Each purchase also lists ``credit_removals``: credits its trainer removed, with the reason the buyer reads
(FF-14-R007 b, core/package_credit_removal).

Shown while TRAINING_FEATURES names ``packages``. Read only. A failed read raises, so no list shows a history with
lessons missing from it.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple


def on() -> bool:
    from core import training_features as tf
    return tf.enabled(tf.PACKAGES)


def _returned_to(row: Dict[str, Any], entry: Dict[str, Any]) -> Optional[str]:
    if entry.get("restored") is not True:
        return None
    at, lesson_id = entry.get("restored_at"), entry["lesson_id"]
    for field, where in (("credit_forfeits", "forfeited"), ("refund_due", "refund_due")):
        held = row.get(field)
        if at and isinstance(held, list) and any(isinstance(e, dict) and e.get("lesson_id") == lesson_id and e.get("at") == at
                                                 for e in held):
            return where
    return "balance"


def _entries(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    events = row.get("lesson_credit_events")
    return [e for e in events if isinstance(e, dict) and isinstance(e.get("lesson_id"), str) and e["lesson_id"]] \
        if isinstance(events, list) else []


async def with_credit_uses(db, rows: List[Dict[str, Any]], *, zones: bool = False) -> List[Dict[str, Any]]:
    """Each purchase with ``credit_uses``, oldest use first. With ``zones``, each also gets its own barn's
    ``barn_timezone``, for a list that spans barns (a trainer's)."""
    if not on():
        return rows
    from core import barn_clock, package_credit_removal
    wanted: Dict[Optional[str], set] = {}
    for row in rows:
        for entry in _entries(row):
            wanted.setdefault(row.get("barn_id"), set()).add(entry["lesson_id"])
    starts: Dict[Tuple[Optional[str], str], Any] = {}
    for barn_id, ids in wanted.items():
        found = await db.lessons.find({"barn_id": barn_id, "id": {"$in": sorted(ids)}},
                                      {"_id": 0, "id": 1, "start_time": 1}).to_list(length=None)
        starts.update({(barn_id, lesson["id"]): lesson.get("start_time") for lesson in found})
    names: Dict[Optional[str], Optional[str]] = {}
    if zones:
        for barn_id in {row.get("barn_id") for row in rows}:
            names[barn_id] = getattr(await barn_clock.barn_zone(db, barn_id), "key", None)
    out = []
    for row in rows:
        uses = [{"lesson_id": e["lesson_id"], "kind": "late_cancel" if e.get("kind") == "late_cancel" else "lesson",
                 "lesson_start": starts.get((row.get("barn_id"), e["lesson_id"])),
                 "used_at": e.get("completed_at"), "returned": e.get("restored") is True,
                 "returned_at": e.get("restored_at") if e.get("restored") is True else None,
                 "returned_to": _returned_to(row, e)} for e in _entries(row)]
        uses.sort(key=lambda use: str(use["used_at"] or ""))
        out.append({**row, "credit_uses": uses, "credit_removals": package_credit_removal.removals(row), **({"barn_timezone": names[row.get("barn_id")]} if zones else {})})
    return out
