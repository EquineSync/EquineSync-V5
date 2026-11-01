"""Staff notes on a horse, kept outside care notes (owner transparency T3).

Founder, 31 Oct 2026 15:21Z: "If staff notes need to be held from owner they
need to occur outside of care notes." Every care item and its notes are the
owner's to read; a note the barn keeps from the owner is written here instead.

- Barn staff of the horse's barn read and write them. A trainer does so only on
  horses assigned to them (founder, 31 Oct 13:39Z: "Only horses they train").
- Staff who are also the horse's owner side (owner, linked owner record, a
  minor owner's verified guardian) or listed as its lessee are the people the
  notes are kept from, so they get the same 404. Barn management is not
  excluded: the barn's own horses are often in a barn owner's name.
- Only the note's author or barn management edits or archives a note. An edit
  says which version it changes, so two editors never overwrite each other.
- Each note keeps its own history (written, every edit with the text it
  replaced, archived), which nobody can change.
- Nothing else reads this collection: no owner, AI, digest, export or provider
  path (tests/test_care_staff_notes.py scans the backend for readers).

``request_id`` makes a resend a replay; the same id for a different note is
refused. Off unless ``CARE_STAFF_NOTES_ENABLED`` is true for the environment.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException

ENV = "CARE_STAFF_NOTES_ENABLED"
COLLECTION = "horse_staff_notes"
MAX_TEXT = 2000
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.:-]{6,128}$")


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _bad(message: str, code: str = "staff_note_invalid") -> HTTPException:
    return HTTPException(422, {"code": code, "message": message})


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _bad("A staff note needs its text.")
    value = value.strip()
    if len(value) > MAX_TEXT:
        raise _bad(f"A staff note must be at most {MAX_TEXT} characters.")
    return value


def _version(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _bad("version must be the note's current version number.", "staff_note_version_required")
    return value


def _actor(user: Dict[str, Any]) -> Dict[str, Any]:
    return {"user_id": user["id"], "name": user.get("full_name") or user.get("email"), "role": user.get("role")}


async def _horse(db, user: Dict[str, Any], barn_id: str, horse_id: str) -> Dict[str, Any]:
    """The horse, if this person is barn staff here and may work it; anyone else gets the same 404."""
    from core import barn_scope
    from core.care_owner_requests import horse_for
    from core.leasee_grants import is_assigned_trainer
    if not barn_scope.is_barn_staff(user) or user.get("barn_id") != barn_id:
        raise HTTPException(404, "Horse not found")
    horse = await horse_for(db, user, barn_id, horse_id)
    if barn_scope.role_of(user) == "trainer" and not is_assigned_trainer(user, horse):
        raise HTTPException(404, "Horse not found")
    if not barn_scope.is_barn_management(user) and await _kept_from(db, user, horse, barn_id):
        raise HTTPException(404, "Horse not found")
    return horse


async def _kept_from(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> bool:
    """A staff member who speaks for the horse, or is listed as leasing it (active or not), is who the notes are for
    keeping things from."""
    from core import leasee_grants
    from core.care_item_instructions import speaks_for_horse
    if user["id"] in (horse.get(leasee_grants.HORSE_FIELD) or []):
        return True
    return await speaks_for_horse(db, user, horse, barn_id)


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    keep = ("id", "horse_id", "text", "version", "written_by", "created_at", "updated_at", "archived", "history")
    return {k: row.get(k) for k in keep}


def _key(barn_id: str, user_id: str, horse_id: str, request_id: str) -> str:
    raw = json.dumps(["horse_staff_note", barn_id, user_id, horse_id, request_id])
    return "hsn_" + hashlib.sha256(raw.encode()).hexdigest()[:32]


async def list_for(db, *, user: Dict[str, Any], barn_id: str, horse_id: str,
                   include_archived: bool = False) -> List[Dict[str, Any]]:
    await _horse(db, user, barn_id, horse_id)
    q: Dict[str, Any] = {"barn_id": barn_id, "horse_id": horse_id}
    if not include_archived:
        q["archived"] = None
    rows = await db[COLLECTION].find(q, {"_id": 0}).sort("created_at", -1).to_list(200)
    return [view(r) for r in rows]


async def write(db, *, user: Dict[str, Any], barn_id: str, horse_id: str, body: Dict[str, Any],
                now: Optional[datetime] = None, _retried: bool = False) -> Dict[str, Any]:
    if not isinstance(body, dict):
        raise _bad("The note must be an object.")
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not _REQUEST_ID.match(request_id):
        raise _bad("request_id must be 6 to 128 letters, digits or . _ : -")
    await _horse(db, user, barn_id, horse_id)
    text = _text(body.get("text"))
    fingerprint = hashlib.sha256(json.dumps([horse_id, text]).encode()).hexdigest()
    key = _key(barn_id, user["id"], horse_id, request_id)
    prior = await db[COLLECTION].find_one({"_id": key})
    if prior is not None:
        if prior.get("fingerprint") != fingerprint:
            raise HTTPException(409, {"code": "staff_note_id_reused",
                                      "message": "That request id was already used for a different note."})
        return {"note": view(prior), "replayed": True}
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    actor = _actor(user)
    row = {"_id": key, "id": key, "barn_id": barn_id, "horse_id": horse_id, "text": text, "version": 1,
           "written_by": actor, "created_at": stamp, "updated_at": stamp, "archived": None,
           "request_id": request_id, "fingerprint": fingerprint,
           "history": [{"action": "written", "at": stamp, "by": actor, "version": 1}]}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:  # the same resend raced in: answer as a replay, once
        if _retried:
            raise
        return await write(db, user=user, barn_id=barn_id, horse_id=horse_id, body=body, now=now, _retried=True)
    return {"note": view(row), "replayed": False}


async def _own_note(db, user: Dict[str, Any], barn_id: str, horse_id: str, note_id: Any) -> Dict[str, Any]:
    from core import barn_scope
    await _horse(db, user, barn_id, horse_id)
    row = await db[COLLECTION].find_one({"id": note_id, "barn_id": barn_id, "horse_id": horse_id}) \
        if isinstance(note_id, str) else None
    if row is None:
        raise HTTPException(404, "Staff note not found")
    if (row.get("written_by") or {}).get("user_id") != user["id"] and not barn_scope.is_barn_management(user):
        raise HTTPException(403, {"code": "staff_note_not_yours",
                                  "message": "Only the note's author or barn management can change it."})
    if row.get("archived"):
        raise HTTPException(409, {"code": "staff_note_archived", "message": "This note was archived."})
    return row


async def _swap(db, row: Dict[str, Any], version: int, change: Dict[str, Any], event: Dict[str, Any]) -> Dict[str, Any]:
    """Applies the change only to the version the editor saw; anything newer is a conflict, never an overwrite."""
    if row.get("version") != version:
        raise HTTPException(409, {"code": "staff_note_changed",
                                  "message": "Someone changed this note since you opened it.",
                                  "note": view(row)})
    # The version match makes this the only writer of this version, so the history can be rewritten whole.
    history = list(row.get("history") or []) + [{**event, "version": version + 1}]
    done = await db[COLLECTION].update_one(
        {"_id": row["_id"], "version": version, "archived": None},
        {"$set": {**change, "version": version + 1, "history": history}})
    if not done.modified_count:
        latest = await db[COLLECTION].find_one({"_id": row["_id"]})
        raise HTTPException(409, {"code": "staff_note_changed",
                                  "message": "Someone changed this note since you opened it.",
                                  "note": view(latest) if latest else None})
    return view(await db[COLLECTION].find_one({"_id": row["_id"]}))


async def edit(db, *, user: Dict[str, Any], barn_id: str, horse_id: str, note_id: str, body: Dict[str, Any],
               now: Optional[datetime] = None) -> Dict[str, Any]:
    if not isinstance(body, dict):
        raise _bad("The change must be an object.")
    version = _version(body.get("version"))
    text = _text(body.get("text"))
    row = await _own_note(db, user, barn_id, horse_id, note_id)
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    event = {"action": "edited", "at": stamp, "by": _actor(user), "previous_text": row.get("text")}
    return {"note": await _swap(db, row, version, {"text": text, "updated_at": stamp}, event)}


async def archive(db, *, user: Dict[str, Any], barn_id: str, horse_id: str, note_id: str, body: Dict[str, Any],
                  now: Optional[datetime] = None) -> Dict[str, Any]:
    if not isinstance(body, dict):
        raise _bad("The change must be an object.")
    version = _version(body.get("version"))
    reason = body.get("reason")
    if reason is not None and (not isinstance(reason, str) or len(reason.strip()) > 500):
        raise _bad("reason must be text of at most 500 characters.")
    row = await _own_note(db, user, barn_id, horse_id, note_id)
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    actor = _actor(user)
    archived = {"at": stamp, "by": actor, "reason": (reason or "").strip() or None}
    event = {"action": "archived", "at": stamp, "by": actor, "reason": archived["reason"]}
    return {"note": await _swap(db, row, version, {"archived": archived, "updated_at": stamp}, event)}
