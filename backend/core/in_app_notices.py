"""The one way an in-app notification row is created (founder C47, PR 2).

"Any communication with minor must always have guardian attached regardless of
sender." Every writer of a ``notifications`` row (the bell) calls one of the
three functions here instead of the collection, and a source scan
(tests/test_in_app_notice_chokepoint.py) refuses any other creation.

They mirror the Mongo calls the writers already made, take the same arguments
and return the same result, so with C47 off (core.minor_sender_policy.in_effect)
nothing changes. With it on, a row for someone the recipient rules treat as a
minor (core.minor_communication.resolve_minor_recipients) is routed by the same
rule as a message:

- 13 to 17 with a current guardian: the minor keeps the row and each guardian
  gets a copy;
- under 13 or unknown age: the guardians get it instead (guardian-only);
- no guardian who may receive it (none current, or withheld under HLF-115):
  nothing is written, never the minor alone.

A guardian's copy is the same row for that guardian, with its own stable id
(``<id>:guardian:<guardian id>``, written once), ``guardian_copy_for`` naming the
minor and the title prefixed with the minor's first name. Marking a row read and
other updates are not creation and stay where they are.

Every row rerouted or held while C47 is on leaves one ids-free audit row
(``minor_communication.in_app_notice_routed``: the event type, what happened and
how many guardian copies), so a notice a minor did not get is visible.
"""
from __future__ import annotations

import copy
import logging
from typing import Any, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

COLLECTION = "notifications"


class _Result:
    """What a write returns when the minor's own row was not written."""

    acknowledged = True

    def __init__(self, inserted_id: Any = None, upserted_id: Any = None, inserted_ids: Optional[List[Any]] = None):
        self.inserted_id = inserted_id
        self.upserted_id = upserted_id
        self.inserted_ids = inserted_ids or []
        self.matched_count = 0
        self.modified_count = 0


def _collection(db):
    return db.notifications


def _in_effect() -> bool:
    from core.minor_sender_policy import in_effect  # call time: harnesses stub core modules
    return in_effect()


async def _first_name(db, user_id: str) -> str:
    row = await db.users.find_one({"id": user_id}, {"_id": 0, "full_name": 1})
    name = str((row or {}).get("full_name") or "").strip()
    return name.split()[0] if name else "your rider"


def _copy_id(base: Any, guardian_id: str) -> str:
    return f"{base}:guardian:{guardian_id}"


async def _note(db, doc: Mapping[str, Any], keep: bool, copies: List[Dict[str, Any]]) -> None:
    """One ids-free audit row for a row C47 changed (fail-open, like every audit write)."""
    from core import audit  # call time: harnesses stub core modules
    outcome = "held_no_guardian" if not keep and not copies else ("guardian_only" if not keep else "guardian_copied")
    await audit.record(action="minor_communication.in_app_notice_routed", user=None, request=None,
                       barn_id=doc.get("barn_id"), resource_type="notification", resource_id=None,
                       metadata={"event_type": doc.get("event_type"), "outcome": outcome, "guardian_copies": len(copies)},
                       _db=db)


async def _route(db, doc: Mapping[str, Any]) -> Tuple[bool, List[Dict[str, Any]]]:
    """(keep the row for its own reader, guardian copies to write); a changed row is audited."""
    keep, copies = await _decide(db, doc)
    if not keep or copies:
        await _note(db, doc, keep, copies)
    return keep, copies


async def _decide(db, doc: Mapping[str, Any]) -> Tuple[bool, List[Dict[str, Any]]]:
    uid = str(doc.get("user_id") or "").strip()
    if not uid:
        return True, []
    from core.minor_communication import RULE_GUARDIAN_COPY, resolve_minor_recipients
    resolved = await resolve_minor_recipients(db, barn_id=str(doc.get("barn_id") or "primary"), user_ids=[uid])
    if not resolved:
        return True, []
    item = resolved[0]
    guardians = [str(g) for g in item.get("guardian_user_ids") or [] if g and str(g) != uid]
    keep = item.get("rule") == RULE_GUARDIAN_COPY and bool(guardians)
    if not guardians:
        logger.info("in-app notice held: no guardian may receive it (event_type=%s)", doc.get("event_type"))
        return False, []
    name = await _first_name(db, uid)
    base = doc.get("id") or doc.get("_id")
    copies = []
    for gid in guardians:
        row = copy.deepcopy(dict(doc))
        row.update({"user_id": gid, "guardian_copy_for": uid,
                    "title": f"For {name}: {row.get('title') or ''}".strip()[:200]})
        new_id = _copy_id(base, gid) if base else None
        if new_id:
            row["id"] = new_id
            if "_id" in row:
                row["_id"] = new_id
        else:
            row.pop("_id", None)
        copies.append(row)
    return keep, copies


async def _write_copies(db, copies: List[Dict[str, Any]], **kwargs) -> Any:
    last = None
    for row in copies:
        key = row.get("_id") or row.get("id")
        if key is not None:
            row.setdefault("_id", key)
            last = await _collection(db).update_one({"_id": key}, {"$setOnInsert": row}, upsert=True, **kwargs)
        else:
            last = await _collection(db).insert_one(row, **kwargs)
    return last


async def insert_one(db, doc: Dict[str, Any], **kwargs) -> Any:
    """``db.notifications.insert_one(doc, **kwargs)``, routed for a minor reader while C47 is on."""
    if not _in_effect():
        return await _collection(db).insert_one(doc, **kwargs)
    keep, copies = await _route(db, doc)
    result = await _collection(db).insert_one(doc, **kwargs) if keep else None
    copied = await _write_copies(db, copies, **kwargs)
    if result is not None:
        return result
    return _Result(inserted_id=getattr(copied, "upserted_id", None) or getattr(copied, "inserted_id", None))


async def insert_many(db, docs: List[Dict[str, Any]], **kwargs) -> Any:
    """``db.notifications.insert_many(docs, **kwargs)``, each row routed while C47 is on."""
    if not _in_effect():
        return await _collection(db).insert_many(docs, **kwargs)
    kept, copies = [], []
    for doc in docs:
        keep, extra = await _route(db, doc)
        if keep:
            kept.append(doc)
        copies.extend(extra)
    result = await _collection(db).insert_many(kept, **kwargs) if kept else _Result()
    await _write_copies(db, copies, **kwargs)
    return result


async def update_one(db, filter: Dict[str, Any], update: Dict[str, Any], *, upsert: bool = False, **kwargs) -> Any:
    """An upsert that creates a row (``{"$setOnInsert": row}``, ``upsert=True``), routed while C47 is on.
    Any other update is passed through unchanged."""
    row = (update or {}).get("$setOnInsert")
    if not _in_effect() or not upsert or not isinstance(row, dict) or set(update) != {"$setOnInsert"}:
        return await _collection(db).update_one(filter, update, upsert=upsert, **kwargs)
    keep, copies = await _route(db, row)
    result = await _collection(db).update_one(filter, update, upsert=True, **kwargs) if keep else None
    copied = await _write_copies(db, copies, **kwargs)
    if result is not None:
        return result
    return _Result(upserted_id=getattr(copied, "upserted_id", None))
