"""Changing or ending a horse's versioned hay instruction (FF-08-R003, FF-08-R004).

A feeding is identified by its template and its time, and one slot holds one task whatever its status
(care_w1_occurrence_unique), so the new version's plan is laid over the feedings already there:

- a feeding before the change takes effect, or whose window has opened, stays as it is, and keeps its slot;
- a feeding still scheduled on the version being replaced, with no completion recorded, is updated in place when the
  new version keeps its time, and cancelled when it doesn't;
- a feeding this writer cancelled earlier is reopened when its time comes back;
- a feeding cancelled any other way, at a time the new version needs, holds the change;
- any other feeding (worked on, or changed meanwhile) stays as it is;
- a time the new version has and no feeding holds is a new feeding.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Set

CANCEL_REASON = "replaced by a changed hay instruction"


def _utc(value: str):
    from core.care_instruction_versions import utc
    return utc(value)


def replan(tasks: Iterable[Dict[str, Any]], new_instants: List[str], *, effective_from: str, now: str,
           old_version: str, completed: Set[Any]) -> Dict[str, List[Any]]:
    """{"keep", "update", "cancel", "reopen"}: the existing feedings, each in one; {"create", "hold"}: the new
    version's times that need a new feeding, or that a feeding cancelled another way occupies."""
    start, moment = _utc(effective_from), _utc(now)
    wanted = {_utc(i): i for i in new_instants}
    out: Dict[str, List[Any]] = {"keep": [], "update": [], "cancel": [], "reopen": [], "create": [], "hold": []}
    taken = set()
    for row in tasks:
        when = _utc(row["scheduled_at"])
        taken.add(when)
        opened = _utc(row["window_start"]) <= moment if row.get("window_start") else True
        untouched = row["_id"] not in completed
        if when < start or opened:
            out["keep"].append(row)
        elif row.get("status") == "scheduled" and row.get("instruction_version_id") == old_version and untouched:
            out["update" if when in wanted else "cancel"].append(row)
        elif row.get("status") == "cancelled" and when in wanted:
            if row.get("cancel_reason") == CANCEL_REASON and untouched:
                out["reopen"].append(row)
            else:
                out["keep"].append(row)
                out["hold"].append(wanted[when])
        else:
            out["keep"].append(row)
    out["create"] = [instant for when, instant in sorted(wanted.items()) if when not in taken]
    return out
