"""core/history_people.py — who did each thing in a horse's Activity & History, and who recorded it (FF-06-R003).

The performer is the person the record says did the work; the recorder is the account that saved it. Today they differ
only for an accepted member report (core/community_help): the member did it and the reviewer who accepted it recorded
the completion, as a dose's giver is found (core/care_dose_list.giver_id). An entry with no person on record (made by
the system) names nobody.

Who reads the names (FF-06-R003 Q6, ruled 24 Dec): barn staff, and the owner side (core/authorship.reads_as_owner:
an owner in their own right, or a guardian for a minor owner) while historical attribution is on, as with who recorded
a clinical entry (founder 14d). A lessee or a rider reads neither. A deleted account reads as "Deleted User", never the
name it had.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

# A completion the member reported: the member did it, the reviewer recorded it. A correction or a void is the work
# of the person who made it, so it is never credited to the report.
REPORTED_WORK = ("task.completed", "task.partial_recorded", "task.skipped")


def _person(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value.strip() else None


def performer_and_recorder(item: Dict[str, Any], reporters: Dict[str, str]) -> tuple:
    """The two account ids for one item, either or both None. ``reporters``: completion id to the member whose accepted
    report it was (core/care_dose_list._reporters)."""
    recorder = _person(item.get("actor_user_id"))
    performer = recorder
    if item.get("event_type") in REPORTED_WORK:
        completion = (item.get("payload_snapshot") or {}).get("completion_id")
        reported = _person(reporters.get(completion)) if isinstance(completion, str) else None
        if reported:
            performer = reported
    return performer, recorder


def people_for(item: Dict[str, Any], reporters: Dict[str, str], names: Dict[str, str]) -> Optional[Dict[str, str]]:
    """{"by": A} when one person did and recorded it, {"done_by": A, "recorded_by": B} when two did, None when no
    person is on record or no name can be read for the one who is."""
    performer, recorder = performer_and_recorder(item, reporters)
    done, saved = names.get(performer) if performer else None, names.get(recorder) if recorder else None
    if performer and recorder and performer != recorder:
        if done and saved:
            return {"done_by": done, "recorded_by": saved}
        return {"by": done} if done else ({"recorded_by": saved} if saved else None)
    one = done or saved
    return {"by": one} if one else None


async def _names(db, ids: Iterable[str]) -> Dict[str, str]:
    from core.account_lifecycle import DELETED_NAME
    wanted = sorted({i for i in ids if i})
    if not wanted:
        return {}
    out: Dict[str, str] = {}
    rows = await db.users.find({"id": {"$in": wanted}}, {"_id": 0, "id": 1, "full_name": 1, "account_status": 1}).to_list(None)
    for row in rows:
        if not isinstance(row.get("id"), str):
            continue
        if row.get("account_status") == "deleted":
            out[row["id"]] = DELETED_NAME   # the account's tombstone, even before its name is scrubbed
        elif isinstance(row.get("full_name"), str) and row["full_name"].strip():
            out[row["id"]] = row["full_name"].strip()
    return out


async def attach(db, items: List[Dict[str, Any]], *, barn_id: str, kinds: Iterable[str]) -> List[Dict[str, Any]]:
    """Each item, with ``people`` where a person is on record and named. The caller decides the reader may read
    names (``reads_names``). ``kinds``: the categories of the history's own records (its task categories and identity);
    any other row on the list, such as a notice, is returned as it was and nobody on it is looked up."""
    from core.care_dose_list import _reporters
    kinds = set(kinds)
    records = [i for i in items if i.get("category") in kinds]
    completions = sorted({c for c in ((i.get("payload_snapshot") or {}).get("completion_id") for i in records
                                      if i.get("event_type") in REPORTED_WORK) if isinstance(c, str) and c})
    reporters = await _reporters(db, barn_id, completions)
    ids = set()
    for item in records:
        ids.update(i for i in performer_and_recorder(item, reporters) if i)
    names = await _names(db, ids)
    out = []
    for item in items:
        people = people_for(item, reporters, names) if item.get("category") in kinds else None
        out.append({**item, "people": people} if people else item)
    return out


async def reads_names(db, user: Dict[str, Any], horse: Optional[Dict[str, Any]], *, staff: bool) -> bool:
    """Q6: staff read the names; the owner side reads them while historical attribution is on; nobody else does."""
    if staff:
        return True
    if not horse:
        return False
    from core import authorship
    return authorship.historical_attribution_on() and await authorship.reads_as_owner(db, user, horse)
