"""core/field_reliability.py — WS-D4 field reliability (FD-2026-09-20-06).

Rule: a field write is *never silently lost, never silently duplicated*.

Three server-side properties the joined routes share:

1. **Idempotency on a client-generated key.** A write carrying
   ``client_write_id`` is stored with it; a repeat with the same id (a retry
   after a lost response) returns the original record with ``duplicate: True``
   and writes nothing.
2. **Duplicate check on sync.** A *queued* write (one that also carries
   ``queued_at``, meaning it left the device after the fact) is compared with
   records for the same horse, the same item and the same administration
   window. A match under a *different* client id is not written as a second
   record: it is held as a ``sync_conflicts`` row carrying both ids and the
   names of the fields that differ (never the values), for staff review.
3. **A late change is held, not written over a newer edit.** FF-39-R006 D5
   replaces G1's "last write wins" for the daily check: a queued amendment
   made before the record's newer edit (the base it was made from, null for a
   record never amended, is not the record's current one; a client that sends
   no base is judged by its queued-at time) is held as a ``daily_check_amend``
   row for staff review and changes nothing; the row keeps the record's
   version, and applying it is refused once the record has changed since. A
   person's own changes, sent in the order they were made, still apply (a
   change a reviewer applied counts as the reviewer's); one that lands over a
   newer server stamp adds an audit row
   ``<record>.late_write`` with the client id, the queued-at time and the
   field names that changed, never the values.

Interactive (non-queued) writes keep their existing behaviour; only the
idempotent repeat applies to them when they choose to send a client id.
See docs/FIELD_RELIABILITY_D4_DESIGN.md.
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import audit

SYNC_CONFLICTS = "sync_conflicts"
SYNC_CONFLICT_KINDS = ("daily_check", "medication_log", "incident", "daily_check_amend")
SYNC_CONFLICT_DECISIONS = ("keep_existing", "write_incoming", "both_distinct")
# A held change to one record is kept out or applied to it: there is no second record for "both were real".
_KIND_DECISIONS = {"daily_check_amend": ("keep_existing", "write_incoming")}
DAILY_CHECK_WINDOW_MINUTES = 30
MEDICATION_WINDOW_MINUTES = 30
INCIDENT_WINDOW_MINUTES = 5


def _parse(ts: Any) -> Optional[datetime]:
    if not ts or not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def decisions_for(kind: str) -> Tuple[str, ...]:
    """The decisions a reviewer may make on a held write of this kind."""
    return _KIND_DECISIONS.get(kind, SYNC_CONFLICT_DECISIONS)


def is_queued_write(body: Dict[str, Any]) -> bool:
    """A queued write carries both the client id and the time it was queued."""
    return bool((body or {}).get("client_write_id")) and bool((body or {}).get("queued_at"))


def valid_client_write_id(value: Any) -> bool:
    return isinstance(value, str) and 6 <= len(value.strip()) <= 128


def window_bounds(ts: Any, minutes: int) -> Optional[Dict[str, str]]:
    """``{"$gte": lo, "$lte": hi}`` around ``ts`` (ISO), or None when unparseable."""
    dt = _parse(ts)
    if dt is None:
        return None
    delta = timedelta(minutes=minutes)
    return {"$gte": (dt - delta).isoformat(), "$lte": (dt + delta).isoformat()}


def field_differences(existing: Dict[str, Any], incoming: Dict[str, Any], keys: Iterable[str]) -> List[str]:
    """Names of the fields that differ between two payloads. Names only."""
    out = []
    for k in keys:
        if (existing or {}).get(k) != (incoming or {}).get(k):
            out.append(k)
    return sorted(out)


async def find_repeat(db, collection: str, barn_id: str, client_write_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """The record already written for this client id in this barn, if any."""
    if not client_write_id:
        return None
    return await db[collection].find_one({"barn_id": barn_id, "client_write_id": client_write_id}, {"_id": 0})


REPLAY_AUTHOR_MISMATCH = "client_write_id_in_use"


def require_replay_author(record: Dict[str, Any], author_field: str, user: Dict[str, Any]) -> None:
    """A repeat returns the stored record only to the person who wrote it.

    The idempotency key is barn-scoped, so without this anyone in the barn who
    presents the same client id would read the original record. A different
    person learns nothing about it and must start a new submission.
    """
    actor = (user or {}).get("id")
    if not actor or (record or {}).get(author_field) != actor:
        raise HTTPException(409, {"code": REPLAY_AUTHOR_MISMATCH,
                                  "message": "This submission id is already in use. Start a new submission."})


async def open_sync_conflict(
    db,
    *,
    kind: str,
    barn_id: str,
    horse_id: Optional[str],
    existing: Dict[str, Any],
    incoming: Dict[str, Any],
    client_write_id: str,
    queued_at: Optional[str],
    user: Dict[str, Any],
    compare_keys: Iterable[str],
    incoming_written_id: Optional[str] = None,
    item_label: Optional[str] = None,
) -> Dict[str, Any]:
    """Hold a queued write that matches an existing record for staff review.

    ``incoming`` is stored in full so a reviewer can choose ``write_incoming``
    later; it is the same payload the route would have written. For incidents
    (``incoming_written_id`` set) the record was written anyway, because a
    safety report is never dropped, and the row only flags a possible
    duplicate.
    """
    assert kind in SYNC_CONFLICT_KINDS, kind
    held = incoming_written_id is None
    if held:
        # A retry after a lost reply carries the same client id. The held write
        # was never stored, so the route's repeat lookup misses it; answer with
        # the conflict already opened for it instead of opening a second review
        # item. Only its author gets it back (same rule as the record repeat).
        earlier = await _held_conflict(db, kind=kind, barn_id=barn_id, client_write_id=client_write_id)
        if earlier:
            require_replay_author(earlier, "queued_by_user_id", user)
            return earlier
    doc = {
        "id": f"sc_{uuid.uuid4().hex[:24]}",
        "kind": kind,
        "status": "open",
        "barn_id": barn_id,
        "horse_id": horse_id,
        "item_label": item_label,
        "existing_id": existing.get("id"),
        "existing_client_write_id": existing.get("client_write_id"),
        "incoming_client_write_id": client_write_id,
        "incoming_written_id": incoming_written_id,
        "incoming": incoming,
        "differences": field_differences(existing, incoming, compare_keys),
        "queued_at": queued_at,
        "queued_by_user_id": user.get("id"),
        "created_at": now_iso(),
        "resolved_at": None,
        "resolved_by_user_id": None,
        "decision": None,
    }
    if kind == "daily_check_amend":
        # The check's version when the change was held: Apply refuses once the check has changed since, because the
        # reviewer never saw that edit (FF-39-R006 D5).
        doc["existing_amended_at"] = existing.get("amended_at")
    if held:
        # One row per held client id, even for two replays racing past the
        # lookup above: the second insert meets the first row's key.
        doc["_id"] = _held_key(barn_id, kind, client_write_id)
        try:
            await db[SYNC_CONFLICTS].insert_one(doc)
        except DuplicateKeyError:
            earlier = await db[SYNC_CONFLICTS].find_one({"_id": doc["_id"]}, {"_id": 0})
            require_replay_author(earlier, "queued_by_user_id", user)
            return earlier
    else:
        await db[SYNC_CONFLICTS].insert_one(doc)
    doc.pop("_id", None)
    await audit.record(
        action="sync_conflict.opened", user=user, barn_id=barn_id,
        resource_type="sync_conflict", resource_id=doc["id"],
        metadata={"kind": kind, "horse_id": horse_id, "existing_id": doc["existing_id"],
                  "differences": doc["differences"], "incoming_written": bool(incoming_written_id)},
    )
    return doc


def _held_key(barn_id: str, kind: str, client_write_id: str) -> str:
    return "held_" + hashlib.sha256(f"{barn_id}|{kind}|{client_write_id}".encode()).hexdigest()


async def _held_conflict(db, *, kind: str, barn_id: str, client_write_id: str) -> Optional[Dict[str, Any]]:
    # The oldest row wins if rows from before the one-row key exist.
    return await db[SYNC_CONFLICTS].find_one(
        {"barn_id": barn_id, "kind": kind, "incoming_client_write_id": client_write_id}, {"_id": 0},
        sort=[("created_at", 1)])


async def held_repeat(db, *, kind: str, barn_id: str, client_write_id: Optional[str],
                      user: Dict[str, Any]) -> Optional[Tuple[int, Dict[str, Any]]]:
    """The answer for a queued write whose earlier attempt was held for review.

    A held write is never stored, so the record repeat lookup misses it. Run
    this in the same repeat step, before any match logic, so a retry after a
    lost reply always meets its own conflict even if the original match has
    since changed. Only its author gets an answer. Returns (status, body) or
    None when no conflict was opened for this client id."""
    if not client_write_id:
        return None
    earlier = await _held_conflict(db, kind=kind, barn_id=barn_id, client_write_id=client_write_id)
    if not earlier:
        return None
    require_replay_author(earlier, "queued_by_user_id", user)
    if earlier.get("status") == "open":
        return 202, conflict_response(earlier)
    if earlier.get("decision") == "keep_existing":
        return 409, {"detail": {"code": "sync_conflict_resolved", "decision": "keep_existing",
                                "sync_conflict_id": earlier["id"],
                                "message": _KEPT_MESSAGE.get(earlier.get("kind"), _KEPT_MESSAGE[None])}}
    return 200, {"ok": True, "duplicate": True, "id": earlier.get("written_id"),
                 "sync_conflict_id": earlier["id"], "decision": earlier.get("decision")}


_KEPT_MESSAGE = {
    None: "Staff reviewed this entry and kept the existing record; it was not added.",
    "daily_check_amend": "Staff reviewed this change and kept the check as it was; the change was not applied.",
}
_HELD_MESSAGE = {
    None: "A matching record already exists for this horse and window. It is held for staff review; nothing was duplicated.",
    "daily_check_amend": "This change arrived after a newer edit to the same check. It is held for staff review and was not applied.",
}


def conflict_response(conflict: Dict[str, Any]) -> Dict[str, Any]:
    """The body a queued client receives instead of a second record, or instead of its change being applied."""
    return {
        "ok": False,
        "conflict": True,
        "code": "sync_conflict_review_required",
        "sync_conflict_id": conflict["id"],
        "kind": conflict["kind"],
        "existing_id": conflict.get("existing_id"),
        "differences": conflict.get("differences") or [],
        "message": _HELD_MESSAGE.get(conflict["kind"], _HELD_MESSAGE[None]),
    }


async def record_late_write(
    db,
    *,
    record: str,
    barn_id: str,
    resource_id: str,
    user: Dict[str, Any],
    client_write_id: Optional[str],
    queued_at: Optional[str],
    changed_fields: Iterable[str],
) -> None:
    """Audit a queued write that landed over newer server state. Names only."""
    await audit.record(
        action=f"{record}.late_write", user=user, barn_id=barn_id,
        resource_type=record, resource_id=resource_id,
        metadata={"client_write_id": client_write_id, "queued_at": queued_at,
                  "fields": sorted(set(changed_fields))},
    )


def landed_late(queued_at: Optional[str], server_stamp: Optional[str]) -> bool:
    """True when the write was queued before the server's record last changed."""
    q, s = _parse(queued_at), _parse(server_stamp)
    return bool(q and s and q < s)


def made_no_later(earlier: Optional[str], later: Optional[str]) -> bool:
    """True when ``earlier`` is a time at or before ``later``; False when either is missing or unreadable."""
    a, b = _parse(earlier), _parse(later)
    return bool(a and b and a <= b)
