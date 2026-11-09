"""Source-grounded ride times (FF-17-R003), behind ``TRAINING_FEATURES=events``.

Ride times come from the show's own schedule. Staff paste its rows (parsed in
the browser from the show's file or page) with the source's name and version,
for example "Prize list v2, posted 12 Nov 10:00". The import is kept as an
immutable record of exactly those rows.

Each row is matched to one entered pair by rider, horse and division names:

* ``matched``      exactly one entered entry, and no other row claims it;
* ``unmatched``    no entered entry fits;
* ``conflicting``  several entries fit, or several rows claim the same entry;
* ``invalid``      the time or a name could not be read.

Only matched rows can be applied, and only the ones staff select. Applying
names the import's version, runs in one transaction on the event fence, and
shows beforehand what each entry's ride time changes from and to. A source
time never overrides a later import silently: each entry's ride time keeps its
source import and version. Re-applying the same request returns the same
outcome; nothing is applied twice.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

MATCHED, UNMATCHED, CONFLICTING, INVALID = "matched", "unmatched", "conflicting", "invalid"
IMPORTS = "training_event_ride_time_imports"
MAX_ROWS = 300
_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")


def _norm(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split()).strip().lower()
    return text or None


def clean_rows(rows: Any) -> List[Dict[str, Any]]:
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        raise HTTPException(422, f"Paste 1 to {MAX_ROWS} ride-time rows.")
    out = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) - {"rider_name", "horse_name", "division_name", "ride_time", "ring"}:
            raise HTTPException(422, "Each row has rider_name, horse_name, division_name, ride_time and ring only.")
        cleaned = {"row": index + 1}
        for key in ("rider_name", "horse_name", "division_name", "ring"):
            value = row.get(key)
            if value is not None and (not isinstance(value, str) or len(value) > 200):
                raise HTTPException(422, f"Row {index + 1}: {key} must be text of at most 200 characters.")
            cleaned[key] = value.strip() if isinstance(value, str) else None
        cleaned["ride_time"] = row.get("ride_time") if isinstance(row.get("ride_time"), str) else None
        out.append(cleaned)
    return out


def _valid_time(value: Optional[str]) -> bool:
    if not value or not _TIME.match(value):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


NO_HORSE = "\x00no-horse"        # an entry or row without a horse
UNREADABLE = "\x00unreadable"     # an entry whose rider or horse name is gone: never matched


def _in_window(value: str, event: Dict[str, Any]) -> bool:
    start, end = event.get("start_date"), event.get("end_date") or event.get("start_date")
    if not start:
        return True
    return start <= value[:10] <= end


def match_rows(rows: List[Dict[str, Any]], entries: List[Dict[str, Any]], divisions: Dict[str, str],
               names: Dict[str, Dict[str, str]], event: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Pure: one result per row. ``entries`` are the event's active entries.

    A row matches only an entered pair, and only when no other active entry
    (entered or not) has the same rider, horse and division names. ``names``
    holds every entry's recorded names, so that holds whoever is reading; a row
    touching a horse in ``names["fenced"]`` reads as unmatched to this person.
    """
    from core.training_events import ENTERED
    fenced = names.get("fenced") or ()
    keyed: Dict[tuple, List[Dict[str, Any]]] = {}
    for entry in entries:
        rider = _norm(names["riders"].get(entry["rider_id"])) or UNREADABLE
        horse = (_norm(names["horses"].get(entry["horse_id"])) or UNREADABLE) if entry.get("horse_id") else NO_HORSE
        key = (rider, horse, _norm(divisions.get(entry["division_id"])))
        keyed.setdefault(key, []).append(entry)
    results = []
    for row in rows:
        if (not _valid_time(row["ride_time"]) or not _norm(row["rider_name"]) or not _norm(row["division_name"])
                or (event is not None and not _in_window(row["ride_time"], event))):
            results.append({**row, "state": INVALID, "entry_id": None})
            continue
        candidates = keyed.get((_norm(row["rider_name"]), _norm(row["horse_name"]) or NO_HORSE, _norm(row["division_name"])), [])
        entered = [c for c in candidates if c.get("state") == ENTERED]
        if not entered or any(c.get("horse_id") in fenced for c in candidates):
            results.append({**row, "state": UNMATCHED, "entry_id": None})
        elif len(candidates) > 1:
            results.append({**row, "state": CONFLICTING, "entry_id": None, "candidates": len(candidates)})
        else:
            results.append({**row, "state": MATCHED, "entry_id": entered[0]["id"]})
    claimed: Dict[str, int] = {}
    for result in results:
        if result["state"] == MATCHED:
            claimed[result["entry_id"]] = claimed.get(result["entry_id"], 0) + 1
    for result in results:
        if result["state"] == MATCHED and claimed[result["entry_id"]] > 1:
            result["state"], result["entry_id"] = CONFLICTING, None
    return results


def change_preview(results: List[Dict[str, Any]], entries_by_id: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """For each matched row: the entry's current ride time and what it would become."""
    out = []
    for result in results:
        if result["state"] != MATCHED:
            continue
        current = (entries_by_id.get(result["entry_id"]) or {}).get("ride_time") or {}
        out.append({"row": result["row"], "entry_id": result["entry_id"],
                    "from": {"at": current.get("at"), "ring": current.get("ring"), "source_version": current.get("source_version")},
                    "to": {"at": result["ride_time"], "ring": result["ring"]},
                    "changes": current.get("at") != result["ride_time"] or current.get("ring") != result["ring"]})
    return out


def new_import_id() -> str:
    return f"trt_{uuid.uuid4().hex[:24]}"


# ------------------------------------------------------------------ service

async def _ensure_indexes(db) -> None:
    await db[IMPORTS].create_index([("barn_id", 1), ("create_request_id", 1), ("created_by_user_id", 1)],
                                   unique=True, name="ride_time_imports_create_request")


async def _context(db, user, event, session=None):
    from core import training_events as te
    entries = await db[te.ENTRIES].find({"event_id": event["id"], "barn_id": event["barn_id"], "active": True}, {"_id": 0},
                                        session=session).to_list(5000)
    # The same-name guard runs on what is recorded, so a fenced entry still holds a row; hiding it would let a row match
    # the other entry. Only the outcome is fenced, and no name leaves here.
    names = await te._subject_names(db, user, entries, as_recorded=True)
    shown = await te._subject_names(db, user, entries)
    names["fenced"] = set(names["horses"]) - set(shown["horses"])
    divisions = {d["id"]: d["name"] for d in event.get("divisions") or []}
    return entries, names, divisions


def _view(record, event, entries, names, divisions) -> Dict[str, Any]:
    from core import training_events as te
    results = match_rows(record["rows"], entries, divisions, names, event)
    by_id = {e["id"]: e for e in entries}
    # The version covers what the review showed, including which entry each
    # row matched, so a rename that would move a row makes it stale.
    version = te._digest([record["id"], record["rows_digest"], event.get("version"), event.get("status"),
                          sorted((e["id"], e.get("version"), e["state"]) for e in entries),
                          [(r["row"], r["state"], r["entry_id"]) for r in results]])
    return {"id": record["id"], "event_id": record["event_id"], "status": record["status"],
            "source_name": record["source_name"], "source_version": record["source_version"],
            "import_version": version, "rows": results,
            "counts": {state: sum(1 for r in results if r["state"] == state) for state in (MATCHED, UNMATCHED, CONFLICTING, INVALID)},
            "changes": change_preview(results, by_id),
            "applied_rows": record.get("applied_rows") or [], "created_at": record.get("created_at")}


async def create_import(db, user, event_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    from core import training_events as te
    from core.permissions import require_permission
    from core.tenancy import resolve_barn_id
    from pymongo.errors import DuplicateKeyError
    require_permission(user, "training:write")
    request_id = te.request_id_of(body.get("request_id"))
    source_name = te._text(body.get("source_name"), "source_name", 200, required=True)
    source_version = te._text(body.get("source_version"), "source_version", 200, required=True)
    rows = clean_rows(body.get("rows"))
    event = await te._event(db, user, te._id(event_id, "event_id"))
    body_hash = te._digest(["ride_time_import", event["id"], source_name, source_version, rows])
    prior = await db[IMPORTS].find_one({"barn_id": resolve_barn_id(user), "create_request_id": request_id,
                                        "created_by_user_id": user.get("id")}, {"_id": 0})
    if prior:
        if prior.get("create_body_hash") != body_hash:
            raise te._changed("request_id_reused", "That request id was already used for a different import.")
        return await import_view(db, user, prior["event_id"], prior["id"])
    record = {"id": new_import_id(), "barn_id": resolve_barn_id(user), "event_id": event["id"], "status": "review",
              "source_name": source_name, "source_version": source_version, "rows": rows, "rows_digest": te._digest(rows),
              "created_by_user_id": user.get("id"), "created_at": te._now(), "create_request_id": request_id,
              "create_body_hash": body_hash}
    await _ensure_indexes(db)
    try:
        await db[IMPORTS].insert_one(dict(record))
    except DuplicateKeyError:
        return await create_import(db, user, event_id, body)
    return await import_view(db, user, event["id"], record["id"])


async def _record(db, user, event_id: str, import_id: str, session=None) -> Dict[str, Any]:
    from core import training_events as te
    from core.tenancy import barn_filter
    record = await db[IMPORTS].find_one(barn_filter(user, {"id": te._id(import_id, "import_id"), "event_id": event_id}),
                                        {"_id": 0}, session=session)
    if not record:
        raise HTTPException(404, "Import not found")
    return record


async def import_view(db, user, event_id: str, import_id: str) -> Dict[str, Any]:
    from core import training_events as te
    from core.permissions import require_permission
    require_permission(user, "training:write")
    event = await te._event(db, user, te._id(event_id, "event_id"))
    record = await _record(db, user, event["id"], import_id)
    entries, names, divisions = await _context(db, user, event)
    return _view(record, event, entries, names, divisions)


async def apply_import(db, user, event_id: str, import_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Apply the selected matched rows exactly as reviewed, once."""
    from core import training_events as te
    from core.permissions import require_permission
    require_permission(user, "training:write")
    request_id = te.request_id_of(body.get("request_id"))
    import_version = body.get("import_version")
    selected = body.get("rows")
    if not isinstance(import_version, str):
        raise HTTPException(422, "import_version is required: review the import first.")
    if not isinstance(selected, list) or not selected or any(type(n) is not int for n in selected) or len(set(selected)) != len(selected):
        raise HTTPException(422, "Choose the matched rows to apply, by row number.")
    selected = sorted(selected)
    body_hash = te._digest(["ride_time_apply", import_version, selected])
    event = await te._event(db, user, te._id(event_id, "event_id"))
    record = await _record(db, user, event["id"], import_id)
    applied = record.get("applied") or {}
    if applied.get("request_id") == request_id:
        if applied.get("body_hash") != body_hash:
            raise te._changed("request_id_reused", "That request id was already used for a different apply.")
        return await import_view(db, user, event["id"], record["id"])
    if record["status"] != "review":
        raise te._changed("import_already_applied", "This import was already applied. Paste a new import to change ride times again.")

    async def apply(session):
        current_event = await te._fence(db, user, event["id"], session)
        if current_event["status"] not in (te.OPEN, te.CLOSED):
            raise te._changed("event_not_active", "Ride times can be applied only to an open or closed event.")
        current = await _record(db, user, event["id"], import_id, session=session)
        if current["status"] != "review":
            raise te._changed("import_already_applied", "This import was already applied.")
        entries, names, divisions = await _context(db, user, current_event, session=session)
        # The fence bumped admission_revision only, not the event version, so
        # this view's version is comparable with the one reviewed.
        view = _view(current, current_event, entries, names, divisions)
        if view["import_version"] != import_version:
            raise te._changed("import_changed", "The event's entries changed since this import was reviewed. Review it again.", view)
        by_row = {r["row"]: r for r in view["rows"]}
        by_id = {e["id"]: e for e in entries}
        now = te._now()
        for number in selected:
            row = by_row.get(number)
            if not row or row["state"] != MATCHED:
                raise te._changed("row_not_matched", f"Row {number} is not a matched row and cannot be applied.")
            entry = by_id[row["entry_id"]]
            result = await db[te.ENTRIES].update_one(
                {"id": entry["id"], "barn_id": current_event["barn_id"], "version": entry["version"]},
                {"$set": {"ride_time": {"at": row["ride_time"], "ring": row["ring"], "source_import_id": current["id"],
                                        "source_name": current["source_name"], "source_version": current["source_version"],
                                        "applied_by_user_id": user.get("id"), "applied_at": now},
                          "updated_at": now, "updated_by_user_id": user.get("id")},
                 "$inc": {"version": 1}, "$push": te._push_log(te._log_entry(request_id, "ride_time_apply", user, body_hash))},
                session=session)
            if result.modified_count != 1:
                raise te._changed("import_changed", "An entry changed while applying. Review the import again.")
        await db[IMPORTS].update_one({"id": current["id"], "status": "review"},
                                     {"$set": {"status": "applied", "applied_rows": sorted(selected),
                                               "applied": {"request_id": request_id, "body_hash": body_hash,
                                                           "by_user_id": user.get("id"), "at": now}}}, session=session)

    await te._transaction(db, apply)
    return await import_view(db, user, event["id"], record["id"])
